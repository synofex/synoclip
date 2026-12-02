"""Sound effects (studio/sfx.py): where they go (a pop on the title, a whoosh on cuts, never crowded), the library
(made once with ElevenLabs, or sounds the admin uploads; trimmed and levelled; reused, never fetched per clip), and a
real clip made with them. ElevenLabs is not called: a stand-in answers. Needs ffmpeg; skipped without it."""
import io
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-sfx-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", SYNOFEX_ELEVENLABS_KEY="")
sys.path.insert(0, ".")
fails = []


def check(n, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}"))
    ok or fails.append(n)


if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
    print("ffmpeg is not installed here: skipped"); print("ALL PASSED"); sys.exit(0)

import numpy as np  # noqa: E402

from studio import dub, render, sfx, timing  # noqa: E402

# ---- where effects go
p = sfx.plan(20.0, True, [(4.0, 1.12, "punch"), (4.6, 1.15, "push"), (9.0, 1.15, "push")], [4.0, 12.0])
check("a pop when the title appears", p[0], (0.05, "pop"))
check("a whoosh just before a zoom punch, so its peak lands on the cut", (round(4.0 - timing.WHOOSH_LEAD, 3), "whoosh") in p, True)
check("never two effects closer than the minimum gap", all(b[0] - a[0] >= timing.SFX_MIN_GAP for a, b in zip(p, p[1:])), True)
check("a jump cut without a zoom still gets its whoosh", (round(12.0 - timing.WHOOSH_LEAD, 3), "whoosh") in p, True)
busy = sfx.plan(10.0, True, [(t, 1.15, "push") for t in (1.6, 3.2, 4.8, 6.4, 8.0)], [])
check("never a sound-effect soup: a busy clip gets only a few", len(busy) <= 4 and all(
    sum(1 for u, _ in busy if abs(t - u) < 5) <= sfx.MAX_PER_10S for t, _ in busy), True)
check("nothing in the last moment of the clip", all(t <= 20.0 - 0.4 for t, _ in p), True)
check("no title, no cuts, no zooms: no effects", sfx.plan(20.0, False, [], []), [])

# ---- the library: uploads are checked, trimmed and levelled
work = Path(tempfile.mkdtemp(prefix="pc-sfx-w-"))


def tone(path, hz, secs, pad=0.3):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=mono:d={pad}", "-f", "lavfi",
                    "-i", f"sine=frequency={hz}:sample_rate=48000:duration={secs}", "-filter_complex", "[0][1][0]concat=n=3:v=0:a=1",
                    str(path)], check=True)
    return path.read_bytes()


check("the library starts empty: clips are made without effects", (sfx.ready(), sfx.inputs([(1.0, "pop")])), (False, []))
st = sfx.add("pop", tone(work / "pop.wav", 1000, 0.25))
check("an uploaded pop is kept as pop 1", st["files"]["pop"], [1])
kept = sfx.folder() / "pop-1.wav"
dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(kept)],
                           capture_output=True, text=True).stdout)
check("...with the silence around it trimmed off", dur < 0.4, True)
for bad, why in ((b"#EXTM3U\nhttp://x/a.ts", "a playlist pretending to be a sound"), (b"hello", "not a sound at all")):
    try:
        sfx.add("pop", bad)
        check(f"{why} is refused", False, True)
    except ValueError:
        check(f"{why} is refused", True, True)
try:
    sfx.add("pop", tone(work / "long.wav", 300, 6.0))
    check("a long sound is refused (effects are short)", False, True)
except ValueError:
    check("a long sound is refused (effects are short)", True, True)
try:
    sfx.add("nonsense", b"x")
    check("an unknown kind is refused", False, True)
except ValueError:
    check("an unknown kind is refused", True, True)
check("still not ready with only a pop", sfx.ready(), False)

# ---- made with ElevenLabs once (a stand-in answers), only what is missing
calls = []


class Resp:
    def __init__(self, content):
        self.content = content


def fake_http(method, path, key=None, timeout=30, **kw):
    calls.append((method, path, kw.get("json", {}).get("text", "")[:20]))
    return Resp(tone(work / f"gen{len(calls)}.wav", 600 + 50 * len(calls), 0.3))


real_http, dub._http = dub._http, fake_http
sfx.make(key="test-key-not-real")
for _ in range(600):
    if not sfx.status()["making"]:
        break
    time.sleep(0.1)
st = sfx.status()
check("making asks ElevenLabs's sound endpoint", {c[1] for c in calls}, {"/sound-generation"})
check("...only for what is missing (pop already had one)", len(calls), len(sfx.LIBRARY) * sfx.VARIANTS - 1)
check("...and the library is ready, every kind filled", (st["ready"], all(n >= 1 for n in st["have"].values()), st["error"]), (True, True, None))
n = len(calls)
sfx.make(key="test-key-not-real")
for _ in range(100):
    if not sfx.status()["making"]:
        break
    time.sleep(0.05)
check("pressing it again asks for nothing: sounds are kept and reused", len(calls), n)
dub._http = real_http
check("the same kind alternates between its versions in one clip",
      [f.name for _, f in sfx.inputs([(1, "whoosh"), (3, "whoosh"), (5, "whoosh")])], ["whoosh-1.wav", "whoosh-2.wav", "whoosh-3.wav"])

# ---- a real clip with effects
src = work / "talk.mp4"
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=12",
                "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000:duration=12", "-c:v", "libx264", "-g", "30",
                "-c:a", "aac", str(src)], check=True)
ws = [{"s": 2.0 + i * 0.5, "e": 2.45 + i * 0.5, "w": w} for i, w in enumerate("this is how you make real money fast today".split())]
out = work / "out"
out.mkdir()
base = {"start": 1.0, "end": 9.0, "layout": "blur", "style": "bounce", "hook": "Watch this", "title": "", "highlight_words": ["money"]}
with_fx = render.render_clip(src, out, "fx", dict(base, _sfx=True, _zoom=True), ws, 640, 360)
without = render.render_clip(src, out, "plain", dict(base), ws, 640, 360)


def pcm(f):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(out / f), "-ac", "1", "-ar", "16000", "-f", "s16le", "-"], capture_output=True).stdout
    return np.frombuffer(raw, np.int16).astype(np.float32)


a, b = pcm(with_fx["file"]), pcm(without["file"])
lens = [float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(out / x["file"])],
                             capture_output=True, text=True).stdout) for x in (with_fx, without)]
check("a clip with effects comes out the same length as without", abs(lens[0] - lens[1]) < 0.05, True)
first = slice(0, int(0.35 * 16000))
check("the title's pop is heard at the start", float(np.abs(a[first] - b[first]).mean()) > 50, True)
quiet = slice(int(5.5 * 16000), int(6.0 * 16000))
rms = lambda x: float(np.sqrt((x ** 2).mean()))  # noqa: E731
check("away from the effects the voice is exactly as loud as without (no 3 dB loss in the mix)",
      abs(20 * np.log10(rms(a[quiet]) / rms(b[quiet]))) < 0.3, True)

# ---- only admins reach the library
from fastapi.testclient import TestClient  # noqa: E402

from studio import admin as admins, db, server  # noqa: E402

db.init()
BASE, O = "http://127.0.0.1:8765", {"Origin": "http://127.0.0.1:8765"}


def signup(email):
    cl = TestClient(server.app, base_url=BASE, follow_redirects=False)
    r = __import__("_signup").signup(cl, {"email": email, "password": "test-pass-123", "name": email.split("@")[0]}, O)
    assert r.status_code == 200, r.text
    return cl


boss, ann = signup("boss@example.com"), signup("ann@example.com")
admins.set_admin("boss@example.com", True)
check("someone who is not an admin can't see or change the library (it isn't even there for them)",
      {ann.get("/api/setup/sfx").status_code, ann.post("/api/setup/sfx/make", headers=O).status_code,
       ann.delete("/api/setup/sfx/pop/1", headers=O).status_code} <= {403, 404}, True)
r = boss.get("/api/setup/sfx")
check("the admin sees the library", (r.status_code, r.json()["ready"], len(r.json()["kinds"])), (200, True, len(sfx.LIBRARY)))
r = boss.post("/api/setup/sfx/ding", files={"file": ("my ding.mp3", io.BytesIO(tone(work / "d.wav", 1500, 0.3)), "audio/wav")}, headers=O)
check("the admin uploads a sound they picked", (r.status_code, r.json()["have"]["ding"]), (200, sfx.VARIANTS + 1))
check("...and can play it", boss.get("/api/setup/sfx/ding/1").status_code, 200)
check("an odd name never reaches the disk", boss.get("/api/setup/sfx/..%2f..%2fx/1").status_code in (403, 404, 422), True)

shutil.rmtree(work, ignore_errors=True)
print("ALL PASSED" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
