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
from housefm.audio import CHUNK, Mixer, Source, output_command  # noqa: E402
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

srv = serve("127.0.0.1", 0)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{port}"


def api(what, body=None):
    req = urllib.request.Request(base + "/api/" + what, data=json.dumps(body or {}).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"}, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


code, st = api("state")
check("the app's page and state are served", code == 200 and urllib.request.urlopen(base + "/").status == 200
      and st["zones"][0]["name"] == "Inside" and st["source"]["kind"] == "duskfm", st)
events = []


def listen():
    with urllib.request.urlopen(base + "/api/events", timeout=30) as r:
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
check("a zone switched on, its volume set; every phone hears of it",
      st["zones"][1]["on"] and st["zones"][1]["volume"] == 35 and any(e["zones"][1]["on"] for e in events[-3:]))
code, st = api("source", {"preset": "synthwave"})
check("a preset moves the dials", abs(st["source"]["style"] - 0.92) < 0.01)
code, st = api("test", {"channel": 4})
check("a chime on a channel, while it lasts", st["testing"] == 4)
time.sleep(3.2)
check("the chime ends by itself (played at a real-time pace)", api("state")[1]["testing"] is None)
code, err = api("zone", {"id": "nope", "on": True})
check("a bad request is refused with a reason", code == 400 and "no such zone" in err["error"], err)
saved = json.load(open(os.environ["HOUSEFM_CONFIG"]))
check("settings are kept for next time", saved["zones"][1]["volume"] == 35 and saved["playing"] is True)
code, st = api("play", {"playing": False})
check("pause", not st["playing"])
srv.shutdown()

print("FAILED" if failed else "ALL PASSED")
sys.exit(1 if failed else 0)
