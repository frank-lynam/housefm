"""YouTube Music as a source: search, a queue, and radio that keeps going with similar songs.

ytmusicapi searches (no account needed); yt-dlp finds each track's audio stream (it needs a JavaScript runtime for
YouTube: node or deno); ffmpeg decodes it to the mixer's format, a little quieter so it sits at duskfm's level.
The next track is looked up while this one plays, so songs follow each other without a long gap.

When YouTube changes something and tracks stop resolving, the fix is nearly always `pip install -U yt-dlp`: the
error says so.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import threading
import time

import numpy as np

from .audio import CHUNK, SR, Source

GAIN_DB = -8          # YouTube's masters are loud; this brings them to duskfm's level
READ = CHUNK * 16     # frames per block handed to the mixer (~0.4 s)


def thumb(item: dict) -> str:
    """The smallest thumbnail at least 120 px wide (they come smallest first)."""
    ts = item.get("thumbnails") or item.get("thumbnail") or []           # search says thumbnails; watch data, thumbnail
    for t in ts:
        if (t.get("width") or 0) >= 120:
            return t["url"]
    return ts[-1]["url"] if ts else ""


def track(item: dict) -> dict | None:
    """A playable track from any of ytmusicapi's shapes (a search hit, an album or playlist track, a watch item)."""
    vid = item.get("videoId")
    if not vid:
        return None
    artists = item.get("artists") or ([{"name": item["author"]}] if item.get("author") else [])
    dur = item.get("duration_seconds") or item.get("length") or item.get("duration") or 0
    if isinstance(dur, str):
        parts = [int(p) for p in dur.split(":") if p.isdigit()]
        dur = sum(p * 60 ** i for i, p in enumerate(reversed(parts)))
    return {"videoId": vid, "title": item.get("title") or "?", "artist": ", ".join(a["name"] for a in artists if a.get("name")),
            "duration": int(dur or 0), "thumb": thumb(item)}


class Music:
    """Talking to YouTube: search, albums, playlists, radio, and a track's audio stream."""

    def __init__(self):
        self._yt = None

    @property
    def yt(self):
        if self._yt is None:
            from ytmusicapi import YTMusic
            self._yt = YTMusic()
        return self._yt

    def search(self, q: str, kind: str = "songs") -> list[dict]:
        """[{kind, id, title, subtitle, thumb}] for songs, albums or playlists; a pasted link is played as it is."""
        link = parse_link(q)
        if link:
            return [link]
        filt = {"songs": "songs", "albums": "albums", "playlists": "playlists", "videos": "videos"}.get(kind, "songs")
        out = []
        for r in self.yt.search(q, filter=filt, limit=20):
            if filt in ("songs", "videos") and r.get("videoId"):
                t = track(r)
                out.append({"kind": "song", "id": t["videoId"], "title": t["title"],
                            "subtitle": " · ".join(x for x in (t["artist"], r.get("duration") or "") if x), "thumb": t["thumb"], "track": t})
            elif filt == "albums" and r.get("browseId"):
                arts = ", ".join(a["name"] for a in r.get("artists") or [] if a.get("name"))
                out.append({"kind": "album", "id": r["browseId"], "title": r.get("title") or "?",
                            "subtitle": " · ".join(x for x in ("Album", arts, str(r.get("year") or "")) if x), "thumb": thumb(r)})
            elif filt == "playlists" and r.get("browseId"):
                out.append({"kind": "playlist", "id": r["browseId"], "title": r.get("title") or "?",
                            "subtitle": " · ".join(x for x in ("Playlist", r.get("author") or "", str(r.get("itemCount") or "")) if x),
                            "thumb": thumb(r)})
        return out

    def tracks(self, kind: str, ident: str) -> list[dict]:
        """The tracks of a search hit or a pasted link."""
        if kind == "song":
            return [self.song(ident)]
        if kind == "album":
            return [t for t in (track({**x, "thumbnails": x.get("thumbnails") or a.get("thumbnails")})
                                for a in [self.yt.get_album(ident)] for x in a.get("tracks") or []) if t]
        if kind == "playlist":
            pid = ident[2:] if ident.startswith("VL") else ident
            return [t for t in (track(x) for x in self.yt.get_playlist(pid, limit=300).get("tracks") or []) if t]
        raise ValueError(f"can't play a {kind}")

    def song(self, vid: str) -> dict:
        w = self.yt.get_watch_playlist(videoId=vid, limit=1).get("tracks") or []
        return track(w[0]) if w and w[0].get("videoId") == vid else {"videoId": vid, "title": vid, "artist": "", "duration": 0, "thumb": ""}

    def radio(self, vid: str, skip: set) -> list[dict]:
        """Songs like this one, for when the queue runs out."""
        w = self.yt.get_watch_playlist(videoId=vid, radio=True, limit=25).get("tracks") or []
        return [t for t in (track(x) for x in w) if t and t["videoId"] not in skip]

    def stream(self, vid: str) -> tuple[str, dict]:
        """The audio stream's URL and the headers to fetch it with."""
        import yt_dlp
        opts = {"format": "bestaudio/best", "quiet": True, "no_warnings": True, "noplaylist": True}
        runtime = next((r for r in ("node", "deno") if shutil.which(r)), None)
        if runtime:
            opts["js_runtimes"] = {runtime: {}}
        with yt_dlp.YoutubeDL(opts) as y:
            info = y.extract_info(f"https://music.youtube.com/watch?v={vid}", download=False)
        return info["url"], info.get("http_headers") or {}


def parse_link(text: str) -> dict | None:
    """A pasted YouTube or YouTube Music link: a song (v=), a playlist or album (list=), or a youtu.be short link."""
    text = text.strip()
    if not re.match(r"https?://", text):
        return None
    m = re.search(r"[?&]list=([\w-]+)", text)
    if m and "v=" not in text:
        kind = "album" if m.group(1).startswith("OLAK5uy_") else "playlist"
        return {"kind": "playlist", "id": m.group(1), "title": "the playlist you pasted", "subtitle": kind, "thumb": ""}
    m = re.search(r"(?:v=|youtu\.be/|/shorts/)([\w-]{11})", text)
    if m:
        return {"kind": "song", "id": m.group(1), "title": "the song you pasted", "subtitle": "link", "thumb": ""}
    return None


class YouTubeSource(Source):
    """A queue of tracks, played one after another through ffmpeg; radio carries on when it runs out."""
    name = "youtube"

    def __init__(self, music: Music | None = None, decoder=None):
        self.music = music or Music()
        self.decoder = decoder or self.ffmpeg
        self.queue: list[dict] = []
        self.index = -1                  # the track playing (or about to)
        self.radio = True
        self.repeat = "off"              # "off", "one" (this song again) or "all" (loop from loop_from to the end)
        self.loop_from = 0               # where "all" goes back to: the start of what was last played
        self.resume_at = None            # (queue position, seconds): where a pause left off
        self.lock = threading.Lock()
        self.proc = None
        self.playing_id = None           # the queue position the decoder is on
        self.frames = 0                  # how far into the track, in frames handed over
        self.started = 0.0
        self.error = None
        self.failures = 0
        self.cache: dict[str, tuple[str, dict, float]] = {}

    # --- what the app shows
    @property
    def current(self) -> dict | None:
        return self.queue[self.index] if 0 <= self.index < len(self.queue) else None

    @property
    def label(self):
        t = self.current
        return f"{t['title']} · {t['artist']}" if t and t["artist"] else (t["title"] if t else "")

    def settings(self):
        t = self.current
        return {"queue": self.queue, "index": self.index, "radio": self.radio, "repeat": self.repeat, "loopFrom": self.loop_from,
                "error": self.error,
                "track": {**t, "pos": round(self.frames / SR, 1)} if t else None}

    # --- controls (from the app)
    def change(self, op=None, items=None, index=None, radio=None, repeat=None, **_):
        with self.lock:
            if radio is not None:
                self.radio = bool(radio)
            if repeat in ("off", "one", "all"):
                self.repeat = repeat
            if op == "play":                       # play now: these, then whatever was after the current one
                rest = self.queue[self.index + 1:] if 0 <= self.index < len(self.queue) else []
                done = self.queue[: min(self.index + 1, len(self.queue))] if self.index >= 0 else []
                self.queue = done + list(items or []) + rest
                self.index = self.loop_from = len(done)  # looping loops this (and what's queued after it)
                self.skip()
            elif op == "add":
                self.queue += list(items or [])
                if self.index < 0 or self.index >= len(self.queue) - len(items or []):
                    self.index = max(self.index, len(self.queue) - len(items or []))
                    self.skip()
            elif op == "next":
                self.index += 1
                if self.index >= len(self.queue) and self.repeat == "all" and self.queue:
                    self.index = min(self.loop_from, len(self.queue) - 1)
                self.skip()
            elif op == "prev":                     # back a song (or to the start of this one, a few seconds in)
                if self.frames / SR > 4 or self.index <= 0:
                    self.index = max(self.index, 0)
                else:
                    self.index = min(self.index, len(self.queue)) - 1
                self.skip()
            elif op == "jump" and index is not None and 0 <= int(index) < len(self.queue):
                self.index = int(index)
                self.loop_from = min(self.loop_from, self.index)
                self.skip()
            elif op == "remove" and index is not None and 0 <= int(index) < len(self.queue):
                i = int(index)
                self.queue.pop(i)
                if i < self.loop_from:
                    self.loop_from -= 1
                if i < self.index:
                    self.index -= 1
                elif i == self.index:
                    self.skip()
            elif op == "clear":                    # everything but the song playing
                self.queue = self.queue[self.index:self.index + 1] if self.current else []
                self.index = 0 if self.queue else -1
                self.loop_from = 0
            self.loop_from = max(0, min(self.loop_from, len(self.queue) - 1))

    def pause(self, buffered: float = 0.0):
        """Stop decoding and remember where we were (less what the mixer had buffered and dropped): a stream left
        idle is dropped by YouTube, so resuming reopens it from here rather than reading a dead connection."""
        with self.lock:
            if self.current and self.playing_id == self.index:
                self.resume_at = (self.index, max(0.0, self.frames / SR - buffered))
            self.playing_id = None
            if self.proc:
                self.proc.kill()
                self.proc = None

    def resume(self):
        """Play again: from where it paused; after the end of the queue, from the start of what was last played."""
        with self.lock:
            if self.queue and not self.current:
                self.index = min(self.loop_from, len(self.queue) - 1)
                self.failures = 0
                self.error = None

    def skip(self):
        """Stop the track being decoded: the next block starts whatever `index` now points at."""
        self.playing_id = None
        self.resume_at = None
        self.error = None
        if self.proc:
            self.proc.kill()

    # --- audio
    def ffmpeg(self, url: str, headers: dict, seek: float = 0.0):
        hdr = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
        return subprocess.Popen(["ffmpeg", "-loglevel", "error", "-reconnect", "1", "-reconnect_streamed", "1",
                                 *(["-ss", f"{seek:.2f}"] if seek > 0 else []), "-headers", hdr, "-i", url, "-vn", "-af", f"volume={GAIN_DB}dB",
                                 "-f", "s16le", "-ac", "2", "-ar", str(SR), "-"],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def resolve(self, vid: str) -> tuple[str, dict]:
        hit = self.cache.get(vid)
        if hit and time.time() - hit[2] < 3600:            # stream links last a few hours: an hour is safe
            return hit[0], hit[1]
        url, hdr = self.music.stream(vid)
        self.cache[vid] = (url, hdr, time.time())
        return url, hdr

    def prefetch(self, i: int):
        if 0 <= i < len(self.queue) and self.queue[i]["videoId"] not in self.cache:
            vid = self.queue[i]["videoId"]
            threading.Thread(target=self.quiet_resolve, args=(vid,), daemon=True).start()

    def quiet_resolve(self, vid: str):
        try:
            self.resolve(vid)
        except Exception:                                  # it's tried again (and reported) when its turn comes
            pass

    def start(self) -> bool:
        """Start the track at `index`; at the end of the queue, radio adds more. False when there's nothing to play."""
        with self.lock:
            if self.index >= len(self.queue) and self.repeat == "all" and self.queue:
                self.index = min(self.loop_from, len(self.queue) - 1)
            if self.index >= len(self.queue) and self.radio and self.queue:
                try:
                    seen = {t["videoId"] for t in self.queue}
                    self.queue += self.music.radio(self.queue[-1]["videoId"], seen)
                except Exception as e:
                    self.error = f"radio didn't answer: {e}"
            t = self.current
            if not t:
                return False
            pos = self.index
        try:
            url, hdr = self.resolve(t["videoId"])
        except Exception as e:
            self.failures += 1
            self.error = (f"couldn't play {t['title']}: {str(e).splitlines()[0][:160]}"
                          + (" (YouTube may have changed: pip install -U yt-dlp)" if self.failures >= 2 else ""))
            with self.lock:
                if self.index == pos:
                    self.index += 1 if self.failures < 3 else 0
                    if self.failures >= 3:
                        self.index = len(self.queue)          # three in a row: stop, rather than burn through the queue
            return False
        with self.lock:
            if self.index != pos:                             # skipped while we looked it up
                return False
            seek = self.resume_at[1] if self.resume_at and self.resume_at[0] == pos else 0.0
            self.resume_at = None
            self.proc = self.decoder(url, hdr, seek) if seek else self.decoder(url, hdr)
            self.playing_id, self.frames, self.started, self.failures = pos, int(seek * SR), time.time(), 0
        self.prefetch(pos + 1)
        return True

    def block(self) -> np.ndarray:
        if self.playing_id is None or self.playing_id != self.index or self.proc is None:
            if self.proc:
                self.proc.kill()
                self.proc = None
            if not self.start():
                time.sleep(0.2)
                return np.zeros((CHUNK, 2))
        proc = self.proc
        data = proc.stdout.read(READ * 4)
        if len(data) < 4:                                     # the track ended (or was skipped)
            with self.lock:
                if self.proc is proc and self.playing_id == self.index:
                    if self.repeat != "one":                  # one: the same song again
                        self.index += 1
                    self.playing_id = None
                self.proc = None if self.proc is proc else self.proc
            return np.zeros((0, 2))
        data = data[: len(data) // 4 * 4]
        a = np.frombuffer(data, "<i2").reshape(-1, 2) / 32768.0
        self.frames += len(a)
        return a

    def close(self):
        if self.proc:
            self.proc.kill()
