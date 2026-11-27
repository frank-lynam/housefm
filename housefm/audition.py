"""Audition: every duskfm instrument and effect alone, one after another, named on the phone as it plays, to pick out
the one that sounds wrong."""
from __future__ import annotations

import numpy as np

from .audio import CHUNK, SR, Source


def old_keys(f, dur, vel):
    """duskfm 0.3.1's FM electric piano (its tremolo and tine sweep were the "trill" and "spring"), for comparing."""
    from duskfm import synth
    t = synth.t_axis(dur + 1.2)
    idx = (0.7 + 0.8 * vel) * np.exp(-t * 3.5)
    bell = 0.45 * np.exp(-t * 22)
    tone = np.sin(2 * np.pi * f * t + idx * np.sin(2 * np.pi * f * t) + bell * np.sin(2 * np.pi * f * 14 * t))
    tone *= 1 + 0.08 * np.sin(2 * np.pi * 4.5 * t)
    return tone * synth.adsr(len(t), 0.004, 1.4, 0.35, 0.45, int(dur * SR)) * np.exp(-t * 0.35) * vel * 0.5


def compare_keys() -> list[tuple[str, np.ndarray]]:
    from duskfm import synth
    from duskfm.compose import midi_hz
    beat = 60 / 80
    prog = [(57, 60, 64, 67), (55, 59, 62, 65), (53, 57, 60, 64), (52, 55, 59, 62)]

    def chords(play):
        out = np.zeros(int((16 * beat + 1.5) * SR))
        for bar, ch in enumerate(prog):
            for k, n in enumerate(ch):
                x = play(n)
                i = int((bar * 4 * beat + k * 0.018) * SR)
                out[i:i + len(x)] += x[: len(out) - i]
        return out
    old = chords(lambda n: old_keys(midi_hz(n), 3.8 * beat, 0.6))
    new = chords(lambda n: synth.render("keys", n, 3.8 * beat, 0.6, 0.3))
    phrase = new.copy()
    for bar, root in enumerate((45, 43, 41, 40)):
        for b, n, ln in ((0, root, 2.5), (2.5, root + 7, 0.9)):
            x = synth.render("bass", n, ln * beat, 0.85, 0.0)
            i = int((bar * 4 + b) * beat * SR)
            phrase[i:i + len(x)] += x[: len(phrase) - i]
    for k, n in enumerate((76, 74, 72, None, 74, 72, 69, None, 72, 69, 67, None, 69, 67, 64, None)):
        if n:
            x = synth.render("keys", n, 0.9 * beat, 0.5, 0.3)
            i = int(k * beat * SR)
            phrase[i:i + len(x)] += x[: len(phrase) - i] * 0.8
    return [("electric piano: old (the trill)", old), ("electric piano: new", new), ("new, in a little lo-fi phrase", phrase)]


def load_old(path: str):
    """An older duskfm synth.py, loaded beside the current one, for old-versus-new comparisons."""
    import types
    mod = types.ModuleType("duskfm_old_synth")
    src = open(path).read().replace("from .compose import midi_hz", "from duskfm.compose import midi_hz")
    exec(compile(src, path, "exec"), mod.__dict__)
    return mod


def compare_all(old_path: str) -> list[tuple[str, np.ndarray]]:
    """Each instrument twice, the old (from old_path) and then the new: a short phrase in its own register."""
    from duskfm import synth as new
    old = load_old(old_path)
    beat = 60 / 85

    def phrase(render, inst, seq, length, vel, style, chord=False):
        out = np.zeros(int((8 * beat + 1.8) * SR))
        hits = [(bar * 4 + k * 0.02 / beat, n, 3.8) for bar in (0, 1) for k, n in enumerate(seq)] if chord else \
               [(k, n, length) for k, n in enumerate(seq) if n]
        for b, n, ln in hits:
            x = render(inst, n, ln * beat, vel, style)
            i = int(b * beat * SR)
            out[i:i + len(x)] += x[: len(out) - i]
        return out
    tune = [64, 67, 69, 67, 64, 62, 60, None]
    items = [("guitar", [45, 60, 64, 67, 45, 64, 60, 67], 1.4, 0.6, 0.3, False),
             ("eguitar", tune, 0.9, 0.65, 0.5, False), ("kalimba", tune, 0.9, 0.65, 0.3, False),
             ("vibes", tune, 0.9, 0.65, 0.3, False), ("bell", tune, 0.9, 0.65, 0.5, False),
             ("ooh", (57, 60, 64, 67), 3.8, 0.5, 0.5, True), ("pad", (57, 60, 64, 67), 3.8, 0.5, 0.5, True),
             ("poly", (57, 60, 64, 67), 3.8, 0.5, 0.9, True),
             ("arp", [57, 60, 64, 67, 69, 67, 64, 60], 0.45, 0.4, 0.9, False),
             ("lead", tune, 0.95, 0.6, 0.9, False), ("bass", [36, None, 43, None, 41, None, 43, 38], 1.6, 0.85, 0.0, False),
             ("bass", [36, 36, 36, 48, 43, 43, 43, 55], 0.45, 0.8, 1.0, False)]
    from duskfm.compose import NAMES
    names = {**NAMES, "ooh": "voices", "pad": "pad", "bass": "bass"}
    out = []
    for inst, seq, ln, vel, style, chord in items:
        label = names.get(inst, inst) + (" (synthwave)" if inst == "bass" and style > 0.5 else "")
        out.append((f"{label}: old", phrase(old.render, inst, seq, ln, vel, style, chord)))
        out.append((f"{label}: new", phrase(new.render, inst, seq, ln, vel, style, chord)))
    return out


def candidates(insts=("felt", "organ")) -> list[tuple[str, np.ndarray]]:
    """Instruments being tried out: each on chords, then in a little lo-fi phrase (with bass and a melody)."""
    from duskfm import synth
    from duskfm.compose import NAMES
    beat = 60 / 80
    prog = [(57, 60, 64, 67), (55, 59, 62, 65), (53, 57, 60, 64), (52, 55, 59, 62)]

    def lay(out, x, at):
        i = int(at * SR)
        out[i:i + len(x)] += x[: len(out) - i]

    items = []
    for inst in insts:
        chords = np.zeros(int((16 * beat + 1.8) * SR))
        for bar, ch in enumerate(prog):
            for k, n in enumerate(ch):
                lay(chords, synth.render(inst, n, 3.8 * beat, 0.55, 0.3), (bar * 4 * beat + k * 0.018))
        phrase = chords * 0.8
        for bar, root in enumerate((45, 43, 41, 40)):
            for b, n, ln in ((0, root, 2.5), (2.5, root + 7, 0.9)):
                lay(phrase, synth.render("bass", n, ln * beat, 0.85, 0.0), (bar * 4 + b) * beat)
        for k, n in enumerate((76, 74, 72, None, 74, 72, 69, None, 72, 69, 67, None, 69, 67, 64, None)):
            if n:
                lay(phrase, synth.render("felt" if inst == "organ" else inst, n, 0.9 * beat, 0.5, 0.3) * 0.9, k * beat)
        items += [(f"{NAMES[inst]}: chords", chords), (f"{NAMES[inst]}: in a lo-fi phrase", phrase)]
    return items


def basses() -> list[tuple[str, np.ndarray]]:
    """The same felt-piano phrase with each bass: the current one, an upright, a fingered electric."""
    from duskfm import synth
    beat = 60 / 80
    prog = [(57, 60, 64, 67), (55, 59, 62, 65), (53, 57, 60, 64), (52, 55, 59, 62)]

    def lay(out, x, at):
        i = int(at * SR)
        out[i:i + len(x)] += x[: len(out) - i]
    base = np.zeros(int((16 * beat + 1.8) * SR))
    for bar, ch in enumerate(prog):
        for k, n in enumerate(ch):
            lay(base, synth.render("felt", n, 3.8 * beat, 0.5, 0.3) * 0.75, bar * 4 * beat + k * 0.018)
    for k, n in enumerate((76, 74, 72, None, 74, 72, 69, None, 72, 69, 67, None, 69, 67, 64, None)):
        if n:
            lay(base, synth.render("felt", n, 0.9 * beat, 0.5, 0.3) * 0.8, k * beat)
    out = []
    for name, inst in (("bass: the current one", "bass"), ("bass: upright", "upright"), ("bass: fingered electric", "ebass")):
        x = base.copy()
        for bar, root in enumerate((45, 43, 41, 40)):
            for b, n, ln in ((0, root - 12, 2.5), (2.5, root - 5, 0.9)):
                lay(x, synth.render(inst, n, ln * beat, 0.85, 0.0) * 1.2, (bar * 4 + b) * beat)
        out.append((name, x))
    return out


def clips(which: str | None = None, old: str | None = None) -> list[tuple[str, np.ndarray]]:
    if which == "keys":
        return level(compare_keys())
    if which == "compare" and old:
        return level(compare_all(old))
    if which == "candidates":
        return level(candidates())
    if which == "basses":
        return level(basses())
    from duskfm import synth
    from duskfm.fx import Chorus, Dust, Rain, Reverb, Tape
    rng = np.random.default_rng(7)
    beat = 60 / 85

    def place(n_beats: float, hits) -> np.ndarray:
        """(beat, mono sound) hits laid on a timeline n_beats long."""
        out = np.zeros(int((n_beats * beat + 1.5) * SR))
        for b, x in hits:
            i = int(b * beat * SR)
            out[i:i + len(x)] += x[: len(out) - i]
        return out

    def notes(inst, seq, length=0.9, vel=0.65):
        return place(len(seq) + 1, [(k, synth.render(inst, n, length * beat, vel, 0.3)) for k, n in enumerate(seq) if n])

    def chord(inst, ch=(57, 60, 64, 67), roll=0.02, vel=0.55):
        return place(8, [(bar * 4 + k * roll / beat, synth.render(inst, n, 3.8 * beat, vel, 0.3))
                         for bar in (0, 1) for k, n in enumerate(ch)])

    def drum(fn, style, beats, vel=0.8):
        return place(8, [(b, fn(vel, style)) for bar in (0, 4) for b in (x + bar for x in beats)])

    def old_kick(vel, style):                         # the kick housefm has been playing (0.3.1)
        t = synth.t_axis(0.55)
        f = 45 + (110 + style * 60) * np.exp(-t * 28)
        body = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * (7 - style * 2))
        click = synth.highpass(synth.noise(len(t)), 2000) * np.exp(-t * 300) * (0.15 + style * 0.25)
        return np.tanh((body + click) * (1.2 + style)) * vel * 0.9

    tune = [64, 67, 69, 67, 64, 62, 60, None]
    picked = [45, 60, 64, 67, 45, 64, 60, 67]
    strum = place(8, [(b + k * 0.012 / beat, synth.render("guitar", n, 1.2 * beat, 0.4, 0.3))
                      for b in (0, 1.5, 2.5, 3, 4, 5.5, 6.5, 7) for k, n in enumerate((45, 57, 60, 64, 67))])
    bassline = notes("bass", [36, None, 43, None, 41, None, 43, 38], length=1.6, vel=0.85)
    arp = place(8, [(k * 0.25, synth.render("arp", (57, 60, 64, 67, 69, 67, 64, 60)[k % 8], 0.2 * beat, 0.35, 0.8))
                    for k in range(32)])
    held = synth.render("keys", 64, 6 * beat, 0.6, 0.3)

    def through(fx, x, *a):                           # an effect on a mono sound, as a stream
        st = np.stack([x, x], axis=1)
        return np.concatenate([fx(st[i:i + 4096], *a) for i in range(0, len(st), 4096)])[:, 0]

    room = np.concatenate([held, np.zeros(SR * 2)])
    out = [
        ("electric piano", chord("keys")), ("guitar, fingerpicked", notes("guitar", picked, length=1.4)),
        ("guitar, strummed", strum), ("electric guitar", notes("eguitar", tune)), ("kalimba", notes("kalimba", tune)),
        ("vibraphone", notes("vibes", tune)), ("bell", notes("bell", tune)), ("voices (ooh)", chord("ooh", roll=0.05)),
        ("pad", chord("pad", roll=0)), ("polysynth", chord("poly", roll=0.004)), ("arpeggio", arp),
        ("synth lead", notes("lead", tune, length=0.95)), ("bass", bassline),
        ("kick (old: what's been playing)", drum(old_kick, 0.0, (0, 1.75, 2.5))),
        ("kick (new)", drum(synth.kick, 0.0, (0, 1.75, 2.5))),
        ("snare (lo-fi)", drum(synth.snare, 0.0, (1, 3), 0.7)), ("snare (synthwave, gated)", drum(synth.snare, 1.0, (1, 3), 0.85)),
        ("hi-hats", drum(synth.hat, 0.0, [k * 0.5 for k in range(8)], 0.5)), ("rim", drum(synth.rim, 0.5, (1, 3), 0.5)),
        ("shaker", drum(synth.shaker, 0.5, [k * 0.25 for k in range(16)], 0.3)),
        ("record crackle", Dust(rng)(SR * 6, 1.0)[:, 0] * 2.5), ("rain", Rain(rng)(SR * 6, 1.0)[:, 0] * 2.5),
        ("the room (reverb) on one piano note", room + Reverb(rng)(np.stack([room, room], axis=1))[:, 0] * 0.6),
        ("tape wobble on a held piano note", through(Tape(rng), held, 1.0)),
        ("chorus on a pad chord", through(Chorus(), chord("pad", roll=0), 0.8)),
    ]
    return level(out)


def level(items):
    """About equally loud, so nothing hides."""
    return [(name, np.clip(x * (0.12 / (np.sqrt((x ** 2).mean()) + 1e-9)), -0.9, 0.9)) for name, x in items]


class Audition(Source):
    """Plays the clips in order with a gap between, its label naming the one playing ("3 of 25 · kalimba")."""
    name = "audition"

    def __init__(self, then: Source | None = None, which: str | None = None, old: str | None = None):
        self.items = clips(which, old)
        self.i, self.pos, self.gap, self.then = 0, 0, 0, then
        self.done = False

    @property
    def label(self):
        if self.done:
            return "audition done"
        return f"{self.i + 1} of {len(self.items)} · {self.items[self.i][0]}"

    def settings(self):
        return {"index": self.i, "count": len(self.items), "now": None if self.done else self.items[self.i][0]}

    def block(self):
        if self.done:
            return np.zeros((CHUNK, 2))
        if self.gap > 0:                              # 1.5 s of quiet between clips
            self.gap -= CHUNK
            return np.zeros((CHUNK, 2))
        name, x = self.items[self.i]
        piece = x[self.pos:self.pos + CHUNK * 8]
        self.pos += CHUNK * 8
        if self.pos >= len(x):
            self.i, self.pos, self.gap = self.i + 1, 0, int(1.5 * SR)
            if self.i >= len(self.items):
                self.i, self.done = len(self.items) - 1, True
        return np.stack([piece, piece], axis=1)
