"""The audio core: a source makes stereo music, the mixer places it on each zone's channels at that zone's volume,
and the output plays the multichannel stream on one card (each amplifier wired to a different jack).

Zones are channels, not mixer switches: the inside speakers might be the front pair and the outside the center/LFE
pair. So every zone gets its own smooth volume, and later each zone can have its own source.
"""
from __future__ import annotations

import queue
import shutil
import subprocess
import threading
import time

import numpy as np

SR = 44100
CHUNK = 1024                      # frames per write: ~23 ms, so volume answers at once

CHANNEL_NAMES = {6: ["front left", "front right", "rear left", "rear right", "center", "LFE"],
                 8: ["front left", "front right", "rear left", "rear right", "center", "LFE", "side left", "side right"],
                 2: ["left", "right"]}


# --- sources: anything that can hand over stereo float blocks

class Source:
    name = "silence"
    label = ""

    def block(self) -> np.ndarray:
        return np.zeros((CHUNK, 2))

    def settings(self) -> dict:
        return {}

    def change(self, **kw):
        pass


class DuskSource(Source):
    """duskfm: endless lo-fi to synthwave (its JavaScript engine, run under Node). Its dials, presets, mood, boost and
    rain are live settings."""
    name = "duskfm"

    def __init__(self, style=0.0, energy=0.45, drift=False, boost=0.0, rain=0.0, seed=None, mood=None, sheen=0.0, breath=0.0):
        from duskfm import Station, info
        self.info = info()
        self.st = Station(seed=seed, style=style, energy=energy, drift=drift, boost=boost, rain=rain, sheen=sheen, breath=breath,
                          mood=mood if mood in self.info["moods"] else None, format="f32")

    @property
    def label(self):
        return self.st.label or "tuning in…"

    def block(self):
        return np.frombuffer(self.st.bar(), "<f4").reshape(-1, 2).astype(float)

    def settings(self):
        st = self.st
        return {"style": round(st.style, 2), "energy": round(st.energy, 2), "sheen": round(st.sheen, 2), "breath": round(st.breath, 2), "drift": st.drift, "boost": st.boost,
                "rain": st.rain, "presets": list(self.info["presets"]), "seed": st.seed, "mood": st.mood,
                "moods": list(self.info["moods"])}

    def change(self, style=None, energy=None, drift=None, boost=None, rain=None, preset=None, next=None, lift=None, mood=None, sheen=None, breath=None, **_):
        """mood: a season's name, or "" for none; a new mood starts a new song in it at once."""
        kw = {}
        if mood is not None and (mood or None) != self.st.mood and (mood in self.info["moods"] or mood == ""):
            kw["mood"] = mood
        if preset in self.info["presets"]:
            kw["preset"] = preset
        for k, v, hi in (("style", style, 1), ("energy", energy, 1), ("sheen", sheen, 1), ("breath", breath, 1), ("boost", boost, 18), ("rain", rain, 1)):
            if v is not None:
                kw[k] = float(np.clip(float(v), 0, hi))
        if drift is not None:
            kw["drift"] = bool(drift)
        if next:
            kw["next"] = True
        if lift:
            kw["lift"] = True          # a build, then the lift drops
        if kw:
            self.st.set(**kw)


class Tone(Source):
    """A short chime for finding which speakers a channel feeds (setup's test button)."""
    name = "tone"

    def __init__(self, seconds=2.5):
        t = np.arange(int(seconds * SR)) / SR
        env = np.minimum(t / 0.02, 1) * np.exp(-t * 1.6)
        bell = (np.sin(2 * np.pi * 660 * t) + 0.5 * np.sin(2 * np.pi * 990 * t)) * env * 0.35
        self.buf = np.stack([bell, bell], axis=1)

    def block(self):
        out, self.buf = self.buf[:CHUNK], self.buf[CHUNK:]
        return out if len(out) else np.zeros((0, 2))


# --- outputs: a command that takes raw interleaved 16-bit audio on stdin

def alsa_cards() -> list[dict]:
    """The sound cards the kernel knows: [{index, id, name}] from /proc/asound/cards (readable by anyone)."""
    out = []
    try:
        lines = open("/proc/asound/cards").read().splitlines()
    except OSError:
        return out
    for line in lines:
        if line[:3].strip().isdigit() and "[" in line:
            idx = int(line[:3])
            cid = line.split("[", 1)[1].split("]", 1)[0].strip()
            out.append({"index": idx, "id": cid, "name": line.split("]:", 1)[-1].strip()})
    return out


def output_command(cfg: dict) -> list[str]:
    ch = int(cfg.get("channels", 6))
    if cfg.get("backend") == "pipewire":
        cmd = ["pw-cat", "--playback", f"--rate={SR}", f"--channels={ch}", "--format=s16"]
        if cfg.get("target"):
            cmd.append(f"--target={cfg['target']}")
        return cmd + ["-"]
    if cfg.get("backend") == "null":
        return ["sh", "-c", "cat > /dev/null"]
    device = cfg.get("device") or f"{'surround71' if ch == 8 else 'surround51' if ch == 6 else 'plughw'}:CARD={cfg.get('card', 'CMI8738')},DEV=0"
    return ["aplay", "-q", "-D", device, "-t", "raw", "-f", "S16_LE", "-r", str(SR), "-c", str(ch), "-"]


class Mixer:
    """Pulls stereo from the source, spreads it over the zones' channels at their volumes, and writes it out.
    Volumes glide (no clicks); a test tone can go to one channel while everything else keeps playing."""

    def __init__(self, cfg: dict, on_change=None):
        self.cfg = cfg
        self.source: Source = Source()
        self.playing = False
        self.error: str | None = None
        self.on_change = on_change or (lambda: None)
        self.gains = None                               # what each channel is playing at now (glides to the target)
        self.test: tuple[int, Tone] | None = None
        self.q: queue.Queue = queue.Queue(maxsize=48)   # ~1 s of audio ready
        self.stop = threading.Event()
        self.proc = None
        self.label = ""
        self.gen = 0                                    # bumped by flush(): the renderer drops the rest of an old bar

    # --- what each channel should play at
    def targets(self) -> np.ndarray:
        """Per channel: (gain from left, gain from right). A zone on two channels gets stereo; on one, both mixed."""
        ch = int(self.cfg.get("channels", 6))
        t = np.zeros((ch, 2))
        master = self.cfg.get("master", 80) / 100
        for z in self.cfg["zones"]:
            if not z.get("on"):
                continue
            g = master * (z.get("volume", 70) / 100) ** 2 * 1.0        # a squared curve: the slider feels even
            chans = [c for c in z["channels"] if 0 <= c < ch]
            if len(chans) == 1:
                t[chans[0]] += (g * 0.5, g * 0.5)
            elif chans:
                t[chans[0]] += (g, 0)
                t[chans[1]] += (0, g)
                for c in chans[2:]:
                    t[c] += (g * 0.5, g * 0.5)
        return t

    def start(self):
        threading.Thread(target=self.render, daemon=True, name="render").start()
        threading.Thread(target=self.write, daemon=True, name="write").start()

    def render(self):
        """Keeps about a second of the source ready, in CHUNK pieces."""
        while not self.stop.is_set():
            if not self.playing:
                time.sleep(0.05)
                continue
            gen = self.gen
            try:
                block = self.source.block()
                self.label = self.source.label
            except Exception as e:                       # a source failing never takes the server down
                self.error = f"the source stopped: {e}"
                self.playing = False
                self.on_change()
                continue
            for i in range(0, len(block), CHUNK):
                if self.gen != gen:
                    break
                piece = block[i:i + CHUNK]
                while not self.stop.is_set():
                    try:
                        self.q.put(piece, timeout=0.2)
                        break
                    except queue.Full:
                        if not self.playing:
                            break

    def flush(self):
        """Drop what's queued (and the rest of the bar being queued): a change is heard within a chunk or two."""
        self.gen += 1
        while True:
            try:
                self.q.get_nowait()
            except queue.Empty:
                return

    def chunk(self) -> np.ndarray:
        ch = int(self.cfg.get("channels", 6))
        stereo = np.zeros((CHUNK, 2))
        if self.playing:
            try:
                x = self.q.get(timeout=0.5)
                stereo[: len(x)] = x
            except queue.Empty:
                pass
        target = self.targets()
        if self.gains is None or self.gains.shape != target.shape:
            self.gains = target.copy()
        ramp = np.linspace(0, 1, CHUNK)[:, None, None]
        g = self.gains[None] + (target - self.gains)[None] * np.minimum(ramp * 4, 1)    # glide over ~6 ms
        self.gains = target
        out = (stereo[:, None, :] * g).sum(axis=2)          # (frames, channels)
        if self.test:
            c, tone = self.test
            t = tone.block()
            if len(t) and c < ch:
                out[: len(t), c] += t[:, 0]
            if len(t) < CHUNK:
                self.test = None
                self.on_change()
        return out

    def write(self):
        """Opens the output and feeds it; if it fails (no card, no permission), says why and tries again later."""
        while not self.stop.is_set():
            cmd = output_command(self.cfg)
            if not shutil.which(cmd[0]):
                self.fail(f"{cmd[0]} isn't installed")
                continue
            self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
            opened, ok = time.time(), True
            try:
                sent = 0
                while not self.stop.is_set() and not self.reopen:
                    pcm = (np.clip(self.chunk(), -1, 1) * 32767).astype("<i2").tobytes()
                    self.proc.stdin.write(pcm)
                    sent += CHUNK
                    if self.cfg.get("backend") == "null":         # no card to set the pace: keep to real time
                        ahead = sent / SR - (time.time() - opened)
                        if ahead > 0.2:
                            time.sleep(ahead - 0.2)
                    if self.error and time.time() - opened > 1:
                        self.error = None
                        self.on_change()
            except (BrokenPipeError, OSError):
                ok = False
            self.reopen = False
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            self.proc.terminate()
            if not ok:
                err = self.proc.stderr.read().decode(errors="replace").strip().splitlines()
                self.fail(err[-1] if err else "the output closed")

    reopen = False

    def fail(self, why: str):
        hint = ""
        if "denied" in why.lower() or "no such" in why.lower() or "cannot" in why.lower():
            hint = " (is this user in the audio group, and is no other sound server holding the card?)"
        self.error = why + hint
        self.on_change()
        self.stop.wait(5)                                   # try again in a bit

    def set_source(self, src: Source):
        self.source = src
        self.flush()

    def close(self):
        self.stop.set()
        if self.proc:
            self.proc.terminate()
