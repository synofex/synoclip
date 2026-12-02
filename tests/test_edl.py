"""Auto edit: pauses are cut out of a clip only where nobody speaks AND the sound is quiet, the clip can play a
little faster, and picture, sound and captions stay in step. A real clip is rendered from a made-up video."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-edl-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", GOOGLE_CLIENT_ID="",
                  GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="", SYNOFEX_CREDITS="", SYNOFEX_ENCODER="cpu")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import db, edl, media, render, server  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def near(x, tol=0.12):
    return lambda got: abs(got - x) <= tol


def raises(f):
    try:
        f()
    except ValueError:
        return True
    return False


# ---- the plan, on paper
words = [{"s": 0.2, "e": 0.9}, {"s": 1.0, "e": 1.8}, {"s": 4.1, "e": 4.9}, {"s": 5.0, "e": 5.6}]
segs = edl.tighten(words + [{"s": 7.2, "e": 11.5}], 12.0, [(1.9, 4.0), (5.7, 7.1)])
check("a long pause between sentences is cut, with a breath kept each side", segs[:2],
      lambda s: near(2.04, .02)(s[0][1]) and near(3.86, .02)(s[1][0]))
check("...and so is the next one", (segs[1][1], segs[2][0]), lambda g: near(5.84, .02)(g[0]) and near(6.96, .02)(g[1]))
check("dead air after the last word is cut too", edl.tighten(words, 8.0, [(5.7, 8.0)])[-1][1], near(5.84, .02))
check("a short pause is left alone", edl.tighten(words, 6.0, [(1.85, 2.2)]), [[0.0, 6.0]])
check("quiet that words are spoken over is never cut",
      edl.tighten([{"s": 0.0, "e": 3.0}, {"s": 3.05, "e": 6.0}], 6.0, [(1.0, 5.0)]), [[0.0, 6.0]])
check("a clip that measures as mostly pauses is not touched", edl.tighten([{"s": 0.1, "e": 0.5}], 10.0, [(0.7, 10.0)]), [[0.0, 10.0]])
tl = edl.Timeline([[0.0, 2.0], [4.0, 6.0]], 1.0)
check("a word after a cut moves earlier by the cut", (tl.at(4.5), tl.dur), (2.5, 4.0))
check("a moment inside the cut lands on the cut", tl.at(3.0), 2.0)
check("faster playback shortens everything", edl.Timeline([[0.0, 11.0]], 1.1).dur, near(10.0, .01))
check("words that were cut away leave the captions",
      len(tl.words([{"w": "a", "s": 1.0, "e": 1.5}, {"w": "gone", "s": 2.5, "e": 3.5}, {"w": "b", "s": 4.2, "e": 4.8}])), 2)
check("settings: an unknown speed is refused", raises(lambda: edl.clean({"speed": 3})), True)

# ---- a real clip: talk 0-3 s, silence 3-5.5, a LOUD stretch with no words 5.5-7 (a laugh), silence 7-9, talk 9-12
work = Path(tempfile.mkdtemp(prefix="pc-edl-v-"))
src = work / "src.mp4"
tone = "if(lt(t,3)+between(t,5.5,7)+gte(t,9),0.4*sin(2*PI*220*t),0)"
subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=12", "-f", "lavfi",
                "-i", f"aevalsrc='{tone}':s=48000:d=12", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", str(src)], check=True)
meta = media.probe(src)
said = [{"w": w, "s": s, "e": e} for w, s, e in (("one", 0.2, 0.9), ("two", 1.0, 1.9), ("three", 2.0, 2.9),
                                                 ("four", 9.1, 9.9), ("five", 10.0, 10.9), ("six", 11.0, 11.8))]
clip = {"start": 0.0, "end": 12.0, "hook": "A TEST", "style": "bounce", "layout": "blur", "highlight_words": []}


def length(f, stream="v:0"):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", stream, "-show_entries", "stream=duration", "-of",
                          "csv=p=0", str(f)], capture_output=True, text=True).stdout
    return float(out.strip() or 0)


plain = render.render_clip(src, work / "a", "plain", clip, said, meta["width"], meta["height"])
check("with no edit settings a clip is made exactly as before", (plain["cut"], round(length(work / "a" / "plain.mp4"))), (None, 12))
tight = render.render_clip(src, work / "b", "tight", dict(clip, _edit={"tight": True, "speed": 1.0}), said, meta["width"], meta["height"])
kept = sum(b - a for a, b in tight["cut"]["segments"]) if tight["cut"] else 12
check("the two silences are cut, the loud wordless stretch is kept", (tight["cut"] and len(tight["cut"]["segments"]), kept),
      lambda g: g[0] == 3 and 7.6 <= g[1] <= 8.6)
check("the finished file is as long as the plan says", length(work / "b" / "tight.mp4"), near(kept, 0.15))
check("picture and sound end together", abs(length(work / "b" / "tight.mp4") - length(work / "b" / "tight.mp4", "a:0")), lambda d: d < 0.1)
ass = (work / "b" / "tight.ass").read_text(encoding="utf-8")
four = re.findall(r"Dialogue: 2,(\d+):(\d+):([\d.]+),[^\n]*FOUR", ass)
t_four = int(four[0][1]) * 60 + float(four[0][2]) if four else -1
check("the captions moved with the cuts: \"four\" shows when it is now said", t_four, near(9.1 - (12 - kept), 0.2))
fast = render.render_clip(src, work / "c", "fast", dict(clip, _edit={"tight": True, "speed": 1.1}), said, meta["width"], meta["height"])
check("10% faster on top", length(work / "c" / "fast.mp4"), near(kept / 1.1, 0.15))
check("...and the clip says how much time was saved", fast["cut"]["saved"], near(12 - kept / 1.1, 0.1))
check("...picture and sound still end together", abs(length(work / "c" / "fast.mp4") - length(work / "c" / "fast.mp4", "a:0")), lambda d: d < 0.1)

# a clip that follows the speaker: the camera path is timed on the uncut clip, so it is framed first and cut after
track = {"w": 202, "h": 360, "x": "if(lt(t,6),0,200+20*(t-6))"}
w2 = Path(tempfile.mkdtemp(prefix="pk"))
(work / "d").mkdir()
render._render_in(w2, src, work / "d", "face", 0.0, 12.0, "face", 0, ass, track, tight["cut"])
check("a speaker-following clip is cut the same way", length(work / "d" / "face.mp4"), near(kept, 0.15))

# ---- the Auto edit page's settings
c = TestClient(server.app, base_url=BASE, follow_redirects=False)
__import__("_signup").signup(c, {"email": "ed@example.com", "password": "test-pass-123", "name": "Ed"}, ORIGIN)
check("pauses are removed by default, at normal speed", c.get("/api/edit").json()["edit"], {"tight": True, "speed": 1.0})
check("a person can change it", c.put("/api/edit", json={"speed": 1.1, "tight": False}, headers=ORIGIN).json()["edit"], {"tight": False, "speed": 1.1})
check("and it is remembered", c.get("/api/edit").json()["edit"], {"tight": False, "speed": 1.1})
check("a silly speed is refused", c.put("/api/edit", json={"speed": 5}, headers=ORIGIN).status_code, 400)
check("signed out: no settings", TestClient(server.app, base_url=BASE).get("/api/edit").status_code, 401)

print("\nALL PASSED" if not fails else f"\n{len(fails)} failed")
sys.exit(1 if fails else 0)
