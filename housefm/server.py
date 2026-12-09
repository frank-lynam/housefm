"""The web side: the phone app, a small JSON API, and a live event stream so every phone in the house stays in sync.

Local only, on purpose: it answers anyone on the LAN (like a stereo's remote), and nothing goes out to the internet.
Settings and zones are kept in ~/.config/housefm/config.json.
"""
from __future__ import annotations

import copy
import hashlib
import hmac
import json
import math
import os
import secrets
import struct
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path

from . import __version__
from urllib.parse import parse_qs, urlparse

from .audio import CHANNEL_NAMES, CHUNK, SR, DuskSource, Mixer, Tone, alsa_cards
from .files import FileSource
from .youtube import YouTubeSource

CONFIG = Path(os.environ.get("HOUSEFM_CONFIG", Path.home() / ".config" / "housefm" / "config.json"))


def password_file() -> Path:
    return CONFIG.parent / "password"


def password() -> str:
    """The house's password: made once (long and random), kept beside the config, readable by its owner only.
    Change it by editing (or deleting) the file and restarting: every phone signs in again."""
    f = password_file()
    try:
        pw = f.read_text().strip()
        if pw:
            return pw
    except OSError:
        pass
    f.parent.mkdir(parents=True, exist_ok=True)
    pw = secrets.token_urlsafe(32)
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as out:
        out.write(pw + "\n")
    return pw


def token_for(pw: str) -> str:
    """What a signed-in phone keeps (never the password itself): new password, new token."""
    return hmac.new(pw.encode(), b"housefm session", hashlib.sha256).hexdigest()

DEFAULTS = {
    "backend": "alsa", "card": "CMI8738", "channels": 6, "device": "", "target": "",
    "master": 80, "playing": False,
    "zones": [
        {"id": "inside", "name": "Inside", "channels": [0, 1], "on": True, "volume": 60},
        {"id": "outside", "name": "Outside", "channels": [4, 5], "on": False, "volume": 60},
    ],
    "source": {"kind": "duskfm", "style": 0.0, "energy": 0.45, "drift": False, "boost": 0.0, "rain": 0.0, "mood": None, "sheen": 0.5, "breath": 0.0},
    "youtube": {"queue": [], "index": -1, "radio": True, "repeat": "off", "loop_from": 0},
    "files": {"root": "/mount/files", "queue": [], "index": -1, "repeat": "off", "loop_from": 0},
}
QUEUES = ("youtube", "files")                       # the sources that are a queue of tracks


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
                                             rain=s["rain"], mood=s.get("mood"), sheen=s.get("sheen", 0.0), breath=s.get("breath", 0.0)),
                        "youtube": YouTubeSource(),
                        "files": FileSource(self.cfg["files"].get("root") or "/mount/files")}
        for k in QUEUES:
            q, c = self.sources[k], {**DEFAULTS[k], **self.cfg.get(k, {})}
            q.queue, q.index = list(c.get("queue") or []), int(c.get("index", -1))
            q.radio = bool(c.get("radio", False)) if k == "youtube" else False
            q.repeat, q.loop_from = c.get("repeat", "off"), int(c.get("loop_from", 0))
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
            self.cfg["source"].update({k: src[k] for k in ("style", "energy", "drift", "boost", "rain", "mood", "sheen", "breath")})
            self.cfg["source"]["kind"] = self.kind
            for k in QUEUES:
                q, keep = self.sources[k], 200 if k == "youtube" else 1000
                cut = max(0, len(q.queue) - keep)
                self.cfg[k] = {**self.cfg.get(k, {}), "queue": q.queue[-keep:], "index": q.index - cut, "radio": q.radio,
                               "repeat": q.repeat, "loop_from": max(0, q.loop_from - cut)}
            self.cfg["playing"] = self.mixer.playing
            CONFIG.parent.mkdir(parents=True, exist_ok=True)
            tmp = CONFIG.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.cfg, indent=2))
            tmp.replace(CONFIG)
        self.bump()

    @property
    def kind(self) -> str:
        return next((k for k, v in self.sources.items() if v is self.mixer.source), "duskfm")

    def use(self, kind: str):
        if self.sources[kind] is not self.mixer.source:
            self.mixer.set_source(self.sources[kind])

    def watch_label(self):
        """What's playing changes on its own (a new key, a new style): tell the phones."""
        last = None
        while True:
            time.sleep(1)
            now = (self.mixer.label, self.mixer.error, *((q.error, q.index) for q in (self.sources[k] for k in QUEUES)))
            if now != last:
                last = now
                self.bump()

    def state(self) -> dict:
        c = self.cfg
        return {"version": self.version, "app": __version__, "playing": self.mixer.playing,
                "nowPlaying": self.mixer.label if self.mixer.playing else "",
                "error": self.mixer.error or (self.sources[self.kind].error if self.kind in QUEUES else None),
                "master": c["master"], "zones": c["zones"],
                "source": {"kind": self.kind, "duskfm": self.sources["duskfm"].settings(),
                           "youtube": self.sources["youtube"].settings(), "files": self.sources["files"].settings()},
                "output": {k: c[k] for k in ("backend", "card", "channels", "device", "target")},
                "channelNames": CHANNEL_NAMES.get(int(c["channels"]), [f"channel {i + 1}" for i in range(int(c["channels"]))]),
                "cards": alsa_cards(), "testing": self.mixer.test[0] if self.mixer.test else None}

    # --- actions (from the API)
    def act(self, what: str, body: dict) -> dict:
        m, c = self.mixer, self.cfg
        if what == "play":
            was, m.playing = m.playing, bool(body.get("playing", not m.playing))
            q = m.source if self.kind in QUEUES else None
            if not m.playing:
                buffered = m.q.qsize() * CHUNK / SR               # heard by nobody: resume from before it
                m.flush()
                if q and was:
                    q.pause(buffered)
            elif q:
                q.resume()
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
            dusk.change(**{k: v for k, v in body.items() if k in ("style", "energy", "drift", "boost", "rain", "preset", "next", "lift", "mood", "sheen", "breath")})
            if (body.get("preset") or body.get("next") or body.get("lift") or "mood" in body) and m.source is dusk:
                m.flush()                                    # a new section now, not after what's already queued
        elif what in QUEUES:                                 # youtube: {kind, id}; files: {kind: file|folder, path}
            yt, op = self.sources[what], body.get("op")
            if op in ("play", "add"):
                items = yt.music.tracks(body["kind"], body["id"] if what == "youtube" else body.get("path", ""))
                if not items:
                    raise ValueError("nothing playable there")
                yt.change(op=op, items=items)
                if op == "play" or not m.playing:
                    self.use(what)
                    m.playing = True
            else:
                yt.change(op=op, index=body.get("index"), radio=body.get("radio") if what == "youtube" else None,
                          repeat=body.get("repeat"))
                if op == "jump" and m.source is not yt:     # tapping a song in the queue plays it
                    self.use(what)
                    m.playing = True
            if m.source is yt and op in ("play", "next", "prev", "jump", "remove"):
                m.flush()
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
    secret = token = ""
    fail_lock = threading.Lock()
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

    def authorized(self) -> bool:
        """Every API call carries the token as Authorization: Bearer (it travels through the portal's /house/ too)."""
        got = self.headers.get("Authorization", "")
        return got.startswith("Bearer ") and hmac.compare_digest(got[7:].strip().encode(), Handler.token.encode())

    def login(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            pw = str(json.loads(self.rfile.read(min(n, 4096)) or b"{}").get("password", ""))
        except ValueError:
            pw = ""
        if hmac.compare_digest(pw.strip().encode(), Handler.secret.encode()):
            return self.json({"token": Handler.token})
        with Handler.fail_lock:                             # guessing is slow: each wrong try waits its turn, 2 s
            time.sleep(2)
        self.json({"error": "that's not the password"}, 403)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/") and not self.authorized():
            return self.json({"error": "sign in first", "login": True}, 401)
        if path in ("/", "/index.html"):
            self.send(200, resources.files("housefm").joinpath("ui.html").read_bytes(), "text/html; charset=utf-8")
        elif path == "/manifest.json":
            self.json({"name": "housefm", "short_name": "housefm", "start_url": ".", "display": "standalone",
                       "background_color": "#14111c", "theme_color": "#14111c",
                       "icons": [{"src": "icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
                                 {"src": "icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
                                 {"src": "icon.svg", "sizes": "any", "type": "image/svg+xml"}]})
        elif path == "/icon.svg":
            self.send(200, ICON.encode(), "image/svg+xml")
        elif path in ("/icon-192.png", "/icon-512.png"):
            self.send(200, icon_png(int(path[6:9])), "image/png")
        elif path == "/api/state":
            self.json(self.house.state())
        elif path == "/api/events":
            self.events()
        elif path == "/api/files":
            q = parse_qs(urlparse(self.path).query)
            try:
                self.json(self.house.sources["files"].music.browse((q.get("path") or [""])[0]))
            except ValueError as e:
                self.json({"error": str(e)}, 400)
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
        if path == "/api/login":
            return self.login()
        if not self.authorized():
            return self.json({"error": "sign in first", "login": True}, 401)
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
        '<path d="M27.02 45.82 A6.5 6.5 0 0 1 36.98 45.82 M22.42 41.96 A12.5 12.5 0 0 1 41.58 41.96" fill="none" stroke="#b99cff" stroke-width="3.8" stroke-linecap="round"/>'
        '<circle cx="32" cy="50" r="3" fill="#b99cff"/></svg>')

_PNGS: dict[int, bytes] = {}


def icon_png(n: int) -> bytes:
    """The icon as a PNG (an installed app on Android needs one: it can't use the SVG), drawn by code: the roof and the
    sound under it, on the background to the edges ("maskable": Android shapes it, rather than shrinking it into a
    white circle), everything inside the safe circle. Antialiased by distance."""
    if n in _PNGS:
        return _PNGS[n]
    k = n / 64

    def seg(x, y, ax, ay, bx, by):                   # distance to a line segment
        dx, dy = bx - ax, by - ay
        t = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy)))
        return ((x - ax - t * dx) ** 2 + (y - ay - t * dy) ** 2) ** 0.5

    def cover(d, half):                              # how much of a pixel a stroke of half-width `half` covers
        return max(0.0, min(1.0, (half - d) * k + 0.5))

    def wave(x, y, r):                               # a sound wave over the dot: an arc 50° either side of up, round ends
        th, end = math.atan2(x - 32, 50 - y), math.radians(50)
        if abs(th) <= end:
            return abs(((x - 32) ** 2 + (y - 50) ** 2) ** 0.5 - r)
        ex, ey = 32 + r * math.sin(math.copysign(end, th)), 50 - r * math.cos(end)
        return ((x - ex) ** 2 + (y - ey) ** 2) ** 0.5

    bg, roof, sound = (20, 17, 28), (255, 154, 107), (185, 156, 255)
    rows = bytearray()
    for py in range(n):
        rows.append(0)
        for px in range(n):
            x, y = (px + 0.5) / k, (py + 0.5) / k
            glow = max(0.0, 1 - ((x - 32) ** 2 + (y - 30) ** 2) ** 0.5 / 34) * 0.35     # a soft light behind
            c = [b + (r - b) * glow * 0.25 for b, r in zip(bg, sound)]
            a = cover(min(seg(x, y, 14, 34, 32, 18), seg(x, y, 32, 18, 50, 34)), 2.5)
            c = [cc + (r - cc) * a for cc, r in zip(c, roof)]
            a = max(cover(wave(x, y, 6.5), 1.9), cover(wave(x, y, 12.5), 1.9), cover(((x - 32) ** 2 + (y - 50) ** 2) ** 0.5, 3.0))
            c = [cc + (r - cc) * a for cc, r in zip(c, sound)]
            rows += bytes(int(v) for v in c)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b""))
    _PNGS[n] = png
    return png


def serve(host: str = "0.0.0.0", port: int = 8050) -> ThreadingHTTPServer:
    Handler.house = House()
    Handler.secret = password()
    Handler.token = token_for(Handler.secret)
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.daemon_threads = True
    return srv
