"""The web side: the phone app, a small JSON API, and a live event stream so every phone in the house stays in sync.

Local only, on purpose: it answers anyone on the LAN (like a stereo's remote), and nothing goes out to the internet.
Settings and zones are kept in ~/.config/housefm/config.json.
"""
from __future__ import annotations

import copy
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path

from . import __version__
from urllib.parse import parse_qs, urlparse

from .audio import CHANNEL_NAMES, DuskSource, Mixer, Tone, alsa_cards
from .youtube import YouTubeSource

CONFIG = Path(os.environ.get("HOUSEFM_CONFIG", Path.home() / ".config" / "housefm" / "config.json"))

DEFAULTS = {
    "backend": "alsa", "card": "CMI8738", "channels": 6, "device": "", "target": "",
    "master": 80, "playing": False,
    "zones": [
        {"id": "inside", "name": "Inside", "channels": [0, 1], "on": True, "volume": 60},
        {"id": "outside", "name": "Outside", "channels": [4, 5], "on": False, "volume": 60},
    ],
    "source": {"kind": "duskfm", "style": 0.0, "energy": 0.45, "drift": False, "boost": 0.0, "rain": 0.0, "mood": None},
    "youtube": {"queue": [], "index": -1, "radio": True},
}


class House:
    """Everything the app knows: the config (saved), the mixer, and a version number the event stream waits on."""

    def __init__(self):
        self.cfg = copy.deepcopy(DEFAULTS)
        try:
            self.cfg.update(json.loads(CONFIG.read_text()))
        except (OSError, ValueError):
            pass
        self.lock = threading.Lock()
        self.changed = threading.Condition()
        self.version = 0
        self.mixer = Mixer(self.cfg, on_change=self.bump)
        s, y = self.cfg["source"], self.cfg["youtube"]
        self.sources = {"duskfm": DuskSource(style=s["style"], energy=s["energy"], drift=s["drift"], boost=s["boost"],
                                             rain=s["rain"], mood=s.get("mood")),
                        "youtube": YouTubeSource()}
        yt = self.sources["youtube"]
        yt.queue, yt.index, yt.radio = list(y.get("queue") or []), int(y.get("index", -1)), bool(y.get("radio", True))
        self.mixer.set_source(self.sources.get(s.get("kind"), self.sources["duskfm"]))
        self.mixer.playing = self.cfg["playing"]
        self.mixer.start()
        threading.Thread(target=self.watch_label, daemon=True).start()

    def bump(self):
        with self.changed:
            self.version += 1
            self.changed.notify_all()

    def save(self):
        with self.lock:
            src = self.sources["duskfm"].settings()
            self.cfg["source"].update({k: src[k] for k in ("style", "energy", "drift", "boost", "rain", "mood")})
            if self.kind in self.sources:                # an audition isn't somewhere to come back to
                self.cfg["source"]["kind"] = self.kind
            yt = self.sources["youtube"]
            self.cfg["youtube"] = {"queue": yt.queue[-200:], "index": yt.index - max(0, len(yt.queue) - 200), "radio": yt.radio}
            self.cfg["playing"] = self.mixer.playing
            CONFIG.parent.mkdir(parents=True, exist_ok=True)
            tmp = CONFIG.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.cfg, indent=2))
            tmp.replace(CONFIG)
        self.bump()

    @property
    def kind(self) -> str:
        return next((k for k, v in self.sources.items() if v is self.mixer.source), "audition")

    def use(self, kind: str):
        if self.sources[kind] is not self.mixer.source:
            self.mixer.set_source(self.sources[kind])

    def watch_label(self):
        """What's playing changes on its own (a new key, a new style): tell the phones."""
        last = None
        while True:
            time.sleep(1)
            now = (self.mixer.label, self.mixer.error, self.sources["youtube"].error, self.sources["youtube"].index)
            if now != last:
                last = now
                self.bump()

    def state(self) -> dict:
        c = self.cfg
        return {"version": self.version, "app": __version__, "playing": self.mixer.playing,
                "nowPlaying": self.mixer.label if self.mixer.playing else "",
                "error": self.mixer.error or (self.sources["youtube"].error if self.kind == "youtube" else None),
                "master": c["master"], "zones": c["zones"],
                "source": {"kind": self.kind, "duskfm": self.sources["duskfm"].settings(),
                           "youtube": self.sources["youtube"].settings()},
                "output": {k: c[k] for k in ("backend", "card", "channels", "device", "target")},
                "channelNames": CHANNEL_NAMES.get(int(c["channels"]), [f"channel {i + 1}" for i in range(int(c["channels"]))]),
                "cards": alsa_cards(), "testing": self.mixer.test[0] if self.mixer.test else None}

    # --- actions (from the API)
    def act(self, what: str, body: dict) -> dict:
        m, c = self.mixer, self.cfg
        if what == "play":
            m.playing = bool(body.get("playing", not m.playing))
            if not m.playing:
                m.flush()
        elif what == "master":
            c["master"] = int(max(0, min(100, int(body["volume"]))))
        elif what == "zone":
            z = next((z for z in c["zones"] if z["id"] == body.get("id")), None)
            if z is None:
                raise ValueError("no such zone")
            if "on" in body:
                z["on"] = bool(body["on"])
            if "volume" in body:
                z["volume"] = int(max(0, min(100, int(body["volume"]))))
            if "name" in body:
                z["name"] = str(body["name"]).strip()[:40] or z["name"]
            if "channels" in body:
                z["channels"] = sorted({int(x) for x in body["channels"] if 0 <= int(x) < int(c["channels"])})
        elif what == "addzone":
            n = len(c["zones"]) + 1
            c["zones"].append({"id": f"zone{int(time.time())}", "name": f"Zone {n}", "channels": [], "on": False, "volume": 60})
        elif what == "removezone":
            c["zones"] = [z for z in c["zones"] if z["id"] != body.get("id")]
        elif what == "source":
            if body.get("kind") in self.sources:
                self.use(body["kind"])
            dusk = self.sources["duskfm"]
            dusk.change(**{k: v for k, v in body.items() if k in ("style", "energy", "drift", "boost", "rain", "preset", "next", "mood")})
            if (body.get("preset") or body.get("next") or "mood" in body) and m.source is dusk:
                m.flush()                                    # a new section now, not after what's already queued
        elif what == "youtube":
            yt, op = self.sources["youtube"], body.get("op")
            if op in ("play", "add"):
                items = self.sources["youtube"].music.tracks(body["kind"], body["id"])
                if not items:
                    raise ValueError("nothing playable there")
                yt.change(op=op, items=items)
                if op == "play" or not m.playing:
                    self.use("youtube")
                    m.playing = True
            else:
                yt.change(op=op, index=body.get("index"), radio=body.get("radio"))
            if m.source is yt and op in ("play", "next", "jump", "remove"):
                m.flush()
        elif what == "audition":                        # every instrument alone, named on the phone as it plays
            from .audition import Audition
            if body.get("stop"):
                self.use(self.cfg["source"].get("kind", "duskfm") if self.cfg["source"].get("kind") in self.sources else "duskfm")
            else:
                old = os.path.expanduser("~/.local/share/housefm/old_synth.py")   # saved before a round of changes
                m.set_source(Audition(which=body.get("which"), old=old if os.path.exists(old) else None))
                m.playing = True
        elif what == "test":
            ch = int(body["channel"])
            if not 0 <= ch < int(c["channels"]):
                raise ValueError("no such channel")
            m.test = (ch, Tone())
        elif what == "output":
            for k in ("backend", "card", "device", "target"):
                if k in body:
                    c[k] = str(body[k])
            if "channels" in body:
                c["channels"] = int(body["channels"]) if int(body["channels"]) in (2, 6, 8) else 6
            m.reopen = True                                  # the writer reopens with the new output
        else:
            raise ValueError(f"no action {what!r}")
        self.save()
        return self.state()


class Handler(BaseHTTPRequestHandler):
    house: House = None
    server_version = f"housefm/{__version__}"

    def log_message(self, fmt, *args):                       # quiet: one line per change, not per poll
        if self.command == "POST":
            print(f"{self.address_string()} {self.path} {args[1] if len(args) > 1 else ''}", flush=True)

    def send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, obj, code=200):
        self.send(code, json.dumps(obj).encode(), "application/json")

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            self.send(200, resources.files("housefm").joinpath("ui.html").read_bytes(), "text/html; charset=utf-8")
        elif path == "/manifest.json":
            self.json({"name": "housefm", "short_name": "housefm", "start_url": ".", "display": "standalone",
                       "background_color": "#14111c", "theme_color": "#14111c",
                       "icons": [{"src": "icon.svg", "sizes": "any", "type": "image/svg+xml"}]})
        elif path == "/icon.svg":
            self.send(200, ICON.encode(), "image/svg+xml")
        elif path == "/api/state":
            self.json(self.house.state())
        elif path == "/api/events":
            self.events()
        elif path == "/api/search":
            q = parse_qs(urlparse(self.path).query)
            try:
                self.json({"results": self.house.sources["youtube"].music.search((q.get("q") or [""])[0][:200],
                                                                                  (q.get("kind") or ["songs"])[0])})
            except Exception as e:                       # YouTube didn't answer: say so, in the app
                self.json({"error": f"search failed: {e}"}, 502)
        else:
            self.json({"error": "not found"}, 404)

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if not path.startswith("/api/"):
            return self.json({"error": "not found"}, 404)
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}") if n else {}
            self.json(self.house.act(path[5:], body))
        except (ValueError, KeyError, TypeError) as e:
            self.json({"error": str(e)}, 400)
        except Exception as e:                            # YouTube (or the network) failing: tell the app why
            self.json({"error": f"{type(e).__name__}: {str(e)[:200]}"}, 502)

    def events(self):
        """Server-sent events: the whole state whenever it changes (and a heartbeat), for every open phone."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        seen = -1
        try:
            while True:
                with self.house.changed:
                    if self.house.version == seen:
                        self.house.changed.wait(15)
                seen = self.house.version
                self.wfile.write(b"data: " + json.dumps(self.house.state()).encode() + b"\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            return


ICON = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" fill="#14111c"/>'
        '<path d="M14 34 L32 18 L50 34" fill="none" stroke="#ff9a6b" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/>'
        '<path d="M22 46 q10 -10 20 0" fill="none" stroke="#b99cff" stroke-width="4" stroke-linecap="round"/>'
        '<circle cx="32" cy="47" r="3" fill="#b99cff"/></svg>')


def serve(host: str = "0.0.0.0", port: int = 8050) -> ThreadingHTTPServer:
    Handler.house = House()
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.daemon_threads = True
    return srv
