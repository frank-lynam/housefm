"""housefm's checks, with no sound card: the zone routing, the API, the live event stream, and the chime.

    python3 tests/test_housefm.py
"""
import json
import os
import sys
import tempfile
import threading
import time
import urllib.request

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ["HOUSEFM_CONFIG"] = os.path.join(tempfile.mkdtemp(), "config.json")
with open(os.environ["HOUSEFM_CONFIG"], "w") as f:
    json.dump({"backend": "null"}, f)
from housefm.audio import CHUNK, SR, Mixer, Source, output_command  # noqa: E402
from housefm.server import serve  # noqa: E402

failed = False


def check(name, cond, info=""):
    global failed
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  {info}"))
    failed |= not cond


class LR(Source):                    # left 0.5, right -0.25: easy to follow through the mixer
    def block(self):
        return np.tile([[0.5, -0.25]], (CHUNK * 2, 1))


cfg = {"channels": 6, "master": 100, "backend": "null",
       "zones": [{"id": "in", "channels": [0, 1], "on": True, "volume": 100},
                 {"id": "out", "channels": [4, 5], "on": False, "volume": 100},
                 {"id": "mono", "channels": [2], "on": True, "volume": 50}]}
m = Mixer(cfg)
m.set_source(LR())
m.playing = True
for i in range(0, CHUNK * 2, CHUNK):
    m.q.put(m.source.block()[i:i + CHUNK])
m.chunk()
x = m.chunk()[-1]
check("a zone on two channels gets stereo; one that's off gets nothing; a one-channel zone gets both, at its volume",
      np.allclose(x, [0.5, -0.25, 0.03125, 0, 0, 0]), x)
cfg["zones"][1]["on"] = True
m.q.put(m.source.block()[:CHUNK])
first = m.chunk()
check("switching a zone on glides in (no click) and lands on its channels",
      abs(first[0, 4]) < 0.05 and np.isclose(first[-1, 4], 0.5) and np.isclose(first[-1, 5], -0.25), first[[0, -1], 4:])
check("ALSA output: the card's 5.1 device, six channels",
      output_command({"card": "CMI8738", "channels": 6})[:4] == ["aplay", "-q", "-D", "surround51:CARD=CMI8738,DEV=0"]
      and "6" in output_command({"card": "CMI8738", "channels": 6}))
check("PipeWire output, with a target", output_command({"backend": "pipewire", "channels": 6, "target": "amp"})[:2] == ["pw-cat", "--playback"]
      and "--target=amp" in output_command({"backend": "pipewire", "channels": 6, "target": "amp"}))

# --- YouTube Music, offline: a fake YouTube, and a fake decoder that "plays" a short tone per track
import subprocess  # noqa: E402

from housefm.youtube import YouTubeSource, parse_link, track  # noqa: E402


class FakeMusic:
    def __init__(self):
        self.radio_calls = 0

    def stream(self, vid):
        return f"tone:{vid}", {}

    def radio(self, vid, skip):
        self.radio_calls += 1
        return [{"videoId": f"r{self.radio_calls}{i}", "title": f"radio {i}", "artist": "x", "duration": 1, "thumb": ""}
                for i in range(3)]


seeks = []


def fake_decoder(url, headers, seek=0.0):           # a quarter second of audio, then the end of the "track"
    seeks.append((url, seek))
    return subprocess.Popen([sys.executable, "-c", "import sys; sys.stdout.buffer.write(bytes(44100 * 4 // 4))"],
                            stdout=subprocess.PIPE)


songs = [{"videoId": v, "title": v, "artist": "a", "duration": 1, "thumb": ""} for v in ("s1", "s2", "s3")]
yt = YouTubeSource(music=FakeMusic(), decoder=fake_decoder)
yt.change(op="play", items=songs[:1])
yt.change(op="add", items=songs[1:])
order = []
for _ in range(40):
    b = yt.block()
    if yt.current and (not order or order[-1] != yt.current["videoId"]) and len(b):
        order.append(yt.current["videoId"])
    if len(order) >= 5:
        break
check("the queue plays in order, then radio carries on with more", order[:3] == ["s1", "s2", "s3"] and order[3].startswith("r1"),
      order)
yt.change(op="jump", index=0)
yt.block()
check("jump goes back to a track", yt.current["videoId"] == "s1")
yt.change(op="play", items=[{"videoId": "now", "title": "now", "artist": "", "duration": 1, "thumb": ""}])
check("play now goes right after the current track, the rest kept",
      [q["videoId"] for q in yt.queue[:3]] == ["s1", "now", "s2"] and yt.current["videoId"] == "now",
      [q["videoId"] for q in yt.queue[:4]])
def plays(src, n):                                   # the next n songs heard, by videoId
    heard = []
    for _ in range(n * 6):
        b = src.block()
        if len(b) and src.current and (not heard or heard[-1] != src.current["videoId"] or src.frames <= len(b)):
            heard.append(src.current["videoId"])
        if len(heard) >= n:
            break
    return heard


loop = YouTubeSource(music=FakeMusic(), decoder=fake_decoder)
loop.change(op="play", items=songs[:1])
loop.block(); loop.block()
loop.change(op="play", items=songs[1:])            # an "album": s2, s3, played after s1
loop.change(repeat="all", op="repeat")
check("repeat all loops what was last played (the album), not the song before it",
      plays(loop, 5) == ["s2", "s3", "s2", "s3", "s2"] and loop.radio, plays(loop, 0))
loop.change(repeat="one", op="repeat")
first = loop.current["videoId"]
check("repeat one plays the same song again", plays(loop, 3) == [first] * 3)
loop.change(repeat="off", op="repeat")
loop.radio = False
for _ in range(30):
    loop.block()
ended = loop.current is None
loop.resume()
check("at the end of the queue (no radio), play starts again from what was last played",
      ended and loop.current["videoId"] == "s2", [ended, loop.current])
loop.change(op="next"); loop.block()
loop.frames = 0
loop.change(op="prev")
check("previous goes back a song (or to the start of this one, once it's a few seconds in)", loop.current["videoId"] == "s2")
loop.block()
loop.frames = int(SR * 30.5)
loop.pause(buffered=0.5)
check("pause stops the stream (YouTube drops idle ones) and remembers where it was", loop.proc is None and loop.resume_at == (loop.index, 30.0))
seeks.clear()
loop.resume(); loop.block()
check("resume reopens the song from there", seeks and seeks[-1][1] == 30.0 and loop.frames >= int(SR * 30), seeks)
loop.change(op="clear")
check("clear up next keeps only the song playing", [q["videoId"] for q in loop.queue] == [loop.current["videoId"]] and loop.index == 0)

import tempfile  # noqa: E402

from housefm.files import FileSource  # noqa: E402

lib_root = tempfile.mkdtemp()
for rel in ("Xmas/2 Jingle.mp3", "Xmas/10 Holly.flac", "Xmas/deep/Synth Noel.mp4", "Xmas/notes.txt", "Other/a.wav"):
    f = os.path.join(lib_root, rel); os.makedirs(os.path.dirname(f), exist_ok=True); open(f, "wb").close()
fs = FileSource(lib_root, decoder=fake_decoder)
top, xmas = fs.music.browse(""), fs.music.browse("Xmas")
check("the music folder: folders, then playable files in natural order (videos too); other files left out",
      [d["name"] for d in top["dirs"]] == ["Other", "Xmas"] and [f["name"] for f in xmas["files"]] == ["2 Jingle.mp3", "10 Holly.flac"]
      and xmas["dirs"][0]["name"] == "deep" and xmas["up"] == "", [top, xmas])
try:
    fs.music.browse("../..")
    escaped = True
except ValueError:
    escaped = False
check("paths can't leave the music folder", not escaped)
fs.change(op="play", items=fs.music.tracks("folder", "Xmas"))
check("a folder plays as the queue, its folders' files too (a video's sound included)",
      [q["videoId"] for q in fs.queue] == ["Xmas/2 Jingle.mp3", "Xmas/10 Holly.flac", "Xmas/deep/Synth Noel.mp4"] and fs.index == 0)
fs.change(op="play", items=fs.music.tracks("file", "Xmas/deep/Synth Noel.mp4"))
fs.change(op="repeat", repeat="one")
check("a file plays as the whole queue; repeat one plays it over and over (Bubl\u00e9 season)",
      [q["videoId"] for q in fs.queue] == ["Xmas/deep/Synth Noel.mp4"] and plays(fs, 3) == ["Xmas/deep/Synth Noel.mp4"] * 3
      and seeks[-1][0].endswith("Synth Noel.mp4"))
check("pasted links: a song, a short link, a playlist; text isn't a link",
      parse_link("https://music.youtube.com/watch?v=aBhrEv5Z7uc&si=x")["id"] == "aBhrEv5Z7uc"
      and parse_link("https://youtu.be/aBhrEv5Z7uc")["id"] == "aBhrEv5Z7uc"
      and parse_link("https://music.youtube.com/playlist?list=PLabc123")["kind"] == "playlist"
      and parse_link("HOME Resonance") is None)
check("watch data's thumbnail is found too (it's spelled differently there)",
      track({"videoId": "v", "title": "t", "thumbnail": [{"url": "a", "width": 60}, {"url": "b", "width": 226}]})["thumb"] == "b")

srv = serve("127.0.0.1", 0)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{port}"
TOKEN = ""


def api(what, body=None, token=None):
    req = urllib.request.Request(base + "/api/" + what, data=json.dumps(body or {}).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + (TOKEN if token is None else token)},
                                 method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


from housefm.server import password_file  # noqa: E402

pw = password_file().read_text().strip()
check("a password is made on first start: long, random, readable by its owner only",
      len(pw) >= 40 and oct(password_file().stat().st_mode & 0o777) == "0o600")
code, _ = api("state", token="")
code2, _ = api("play", {"playing": True}, token="nope")
check("without signing in, the API answers nobody (reading or changing)", code == 401 and code2 == 401)
t0 = time.time()
code, bad = api("login", {"password": "hunter2"}, token="")
check("a wrong password is refused, slowly", code == 403 and time.time() - t0 >= 1.9)
code, ok = api("login", {"password": pw}, token="")
TOKEN = ok.get("token", "")
check("the right password gives this phone a token (not the password)", code == 200 and len(TOKEN) == 64 and pw not in TOKEN)
code, st = api("state")
check("the app's page and state are served", code == 200 and urllib.request.urlopen(base + "/").status == 200
      and st["zones"][0]["name"] == "Inside" and st["source"]["kind"] == "duskfm", st)

mani = json.loads(urllib.request.urlopen(base + "/manifest.json").read())
png = urllib.request.urlopen(base + "/icon-192.png").read()
check("installable on a phone: PNG icons, maskable (an SVG alone gets a favicon in a white circle)",
      png.startswith(b"\x89PNG") and any(i["type"] == "image/png" and "maskable" in i.get("purpose", "") for i in mani["icons"]), mani["icons"])
check("YouTube Music is there too, with an empty queue and radio on",
      st["source"]["youtube"]["queue"] == [] and st["source"]["youtube"]["radio"] is True)
events = []


def listen():
    with urllib.request.urlopen(urllib.request.Request(base + "/api/events", headers={"Authorization": "Bearer " + TOKEN}), timeout=30) as r:
        for line in r:
            if line.startswith(b"data: "):
                events.append(json.loads(line[6:]))


threading.Thread(target=listen, daemon=True).start()
time.sleep(0.5)
code, st = api("play", {"playing": True})
deadline = time.time() + 15
while time.time() < deadline and not (events and "BPM" in events[-1]["nowPlaying"]):
    time.sleep(0.2)
check("play: the music starts, and the event stream says what's playing", st["playing"] and events
      and "BPM" in events[-1]["nowPlaying"], events[-1:] if events else None)
code, st = api("zone", {"id": "outside", "on": True, "volume": 35})
time.sleep(0.5)                                     # the event stream carries it to every phone
check("a zone switched on, its volume set; every phone hears of it",
      st["zones"][1]["on"] and st["zones"][1]["volume"] == 35 and any(e["zones"][1]["on"] for e in events[-3:]))
code, st = api("source", {"preset": "synthwave"})
check("a preset moves the dials", abs(st["source"]["duskfm"]["style"] - 0.92) < 0.01)
code, st = api("source", {"sheen": 0.6})
check("duskfm's sheen is a dial too", st["source"]["duskfm"]["sheen"] == 0.6)
code, st = api("source", {"mood": "winter"})
code, bad = api("source", {"mood": "monsoon"})
check("a season is laid over the dials, named among the choices; an unknown one is ignored",
      st["source"]["duskfm"]["mood"] == "winter" and "spring" in st["source"]["duskfm"]["moods"]
      and bad["source"]["duskfm"]["mood"] == "winter")
code, st = api("test", {"channel": 4})
check("a chime on a channel, while it lasts", st["testing"] == 4)
time.sleep(3.2)
check("the chime ends by itself (played at a real-time pace)", api("state")[1]["testing"] is None)
code, err = api("zone", {"id": "nope", "on": True})
check("a bad request is refused with a reason", code == 400 and "no such zone" in err["error"], err)
saved = json.load(open(os.environ["HOUSEFM_CONFIG"]))
check("settings are kept for next time (the season too)", saved["zones"][1]["volume"] == 35 and saved["playing"] is True
      and saved["source"]["mood"] == "winter")
code, st = api("play", {"playing": False})
check("pause", not st["playing"])
srv.shutdown()

print("FAILED" if failed else "ALL PASSED")
sys.exit(1 if failed else 0)
