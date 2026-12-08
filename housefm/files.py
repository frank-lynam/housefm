"""A folder of music (and videos: their sound) as a source: browse it, play a folder or a file as the queue.

It's the YouTube source's queue (repeat, pause and resume, previous, clear) over local files: a track's `videoId`
is its path under the root, ffmpeg decodes anything it knows (mp3, flac, m4a, ogg, wav, mp4, mkv, webm...), and
ffprobe tells how long a track is when it starts. Paths never leave the root.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from .youtube import YouTubeSource

AUDIO = {".mp3", ".flac", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".wav", ".wma", ".aiff", ".aif", ".alac", ".ape", ".mka"}
VIDEO = {".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi", ".wmv", ".flv", ".mpg", ".mpeg", ".ts", ".3gp"}
MEDIA = AUDIO | VIDEO
MAX_FOLDER = 1000                     # tracks a folder (and its folders) can queue at once


def natural(name: str):
    """Sort "2 b" before "10 a"."""
    import re
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", name)]


class Library:
    """The folder: what's in it, and which files are playable. `rel` paths are relative to the root, '/'-separated."""

    def __init__(self, root: str | os.PathLike):
        self.root = Path(root)

    def path(self, rel: str) -> Path:
        p = (self.root / (rel or "").lstrip("/")).resolve()
        root = self.root.resolve()
        if p != root and root not in p.parents:
            raise ValueError("that's outside the music folder")
        return p

    def rel(self, p: Path) -> str:
        return p.resolve().relative_to(self.root.resolve()).as_posix()

    def browse(self, rel: str = "") -> dict:
        """{path, up, dirs: [{name, path}], files: [{name, path, video}]} for one folder; hidden and system folders left out."""
        d = self.path(rel)
        if not d.is_dir():
            raise ValueError("no such folder")
        dirs, files = [], []
        try:
            entries = list(os.scandir(d))
        except OSError as e:
            raise ValueError(f"can't open that folder: {e.strerror}")
        for e in entries:
            if e.name.startswith((".", "$")) or e.name in ("System Volume Information",):
                continue
            try:
                if e.is_dir():
                    dirs.append({"name": e.name, "path": self.rel(Path(e.path))})
                elif Path(e.name).suffix.lower() in MEDIA:
                    files.append({"name": e.name, "path": self.rel(Path(e.path)), "video": Path(e.name).suffix.lower() in VIDEO})
            except OSError:
                continue
        dirs.sort(key=lambda x: natural(x["name"]))
        files.sort(key=lambda x: natural(x["name"]))
        here = self.rel(d) if d != self.root.resolve() else ""
        return {"path": here, "up": None if not here else (here.rsplit("/", 1)[0] if "/" in here else ""),
                "name": d.name if here else "", "dirs": dirs, "files": files}

    def track(self, p: Path) -> dict:
        return {"videoId": self.rel(p), "title": p.stem, "artist": p.parent.name if p.parent != self.root.resolve() else "",
                "duration": 0, "thumb": "", "video": p.suffix.lower() in VIDEO}

    def tracks(self, kind: str, rel: str) -> list[dict]:
        """A file, or every playable file in a folder and the folders inside it (in order)."""
        p = self.path(rel)
        if kind == "file":
            if not p.is_file() or p.suffix.lower() not in MEDIA:
                raise ValueError("that isn't a file housefm can play")
            return [self.track(p)]
        if not p.is_dir():
            raise ValueError("no such folder")
        out = []
        for here, dirs, names in os.walk(p):
            dirs[:] = sorted((x for x in dirs if not x.startswith((".", "$"))), key=natural)
            for n in sorted(names, key=natural):
                if Path(n).suffix.lower() in MEDIA:
                    out.append(self.track(Path(here) / n))
                    if len(out) >= MAX_FOLDER:
                        return out
        return out

    # what YouTubeSource asks of its "music"
    def stream(self, rel: str) -> tuple[str, dict]:
        p = self.path(rel)
        if not p.is_file():
            raise ValueError("the file is gone")
        return str(p), {}

    def radio(self, vid: str, skip: set) -> list[dict]:
        return []


def duration(path: str) -> int:
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", path],
                             capture_output=True, text=True, timeout=10).stdout
        return int(float(json.loads(out)["format"]["duration"]))
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        return 0


class FileSource(YouTubeSource):
    """The YouTube queue over a folder: no radio, local files through ffmpeg."""
    name = "files"

    def __init__(self, root: str | os.PathLike = "/mount/files", decoder=None):
        super().__init__(music=Library(root), decoder=decoder)
        self.radio = False

    def ffmpeg(self, url: str, headers: dict, seek: float = 0.0):
        from .youtube import GAIN_DB, SR
        return subprocess.Popen(["ffmpeg", "-loglevel", "error", *(["-ss", f"{seek:.2f}"] if seek > 0 else []), "-i", url,
                                 "-vn", "-af", f"volume={GAIN_DB}dB", "-f", "s16le", "-ac", "2", "-ar", str(SR), "-"],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def resolve(self, vid: str) -> tuple[str, dict]:
        url, hdr = self.music.stream(vid)
        t = self.current
        if t and t["videoId"] == vid and not t.get("duration"):
            t["duration"] = duration(url)                  # for the progress bar
        return url, hdr

    def prefetch(self, i: int):                            # nothing to look up ahead: it's on the disk
        pass

    def change(self, op=None, items=None, **kw):
        if op == "play":                                   # a folder or a file becomes the queue
            with self.lock:
                self.queue, self.index, self.loop_from = [], -1, 0
        super().change(op=op, items=items, **kw)
        self.radio = False
