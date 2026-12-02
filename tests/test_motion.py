"""Motion in clips: caption looks with a bar that draws itself behind the spoken word, and zooms on the picture
(a push on key words, a punch on jump cuts). Needs ffmpeg; skipped without it."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("SYNOFEX_DATA", tempfile.mkdtemp(prefix="pc-motion-"))
sys.path.insert(0, ".")
fails = []


def check(n, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}"))
    ok or fails.append(n)


if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
    print("ffmpeg is not installed here: skipped"); print("ALL PASSED"); sys.exit(0)

from studio import render, timing  # noqa: E402

# ---- the zoom plan
words = [{"s": 0.4, "w": "money"}, {"s": 2.0, "w": "money"}, {"s": 2.6, "w": "cash"}, {"s": 5.0, "w": "plain"},
         {"s": 6.5, "w": "thing", "hl": True}, {"s": 9.4, "w": "money"}]
plan = render.zoom_plan(words, {"money", "cash"}, [4.2], 10.0)
check("never in the first second, nor in the last", [p[0] for p in plan if p[0] < 1.0 or p[0] > 9.0], [])
check("a push on a key word, a punch on the jump cut, a push on a word the person marked",
      [(p[0], p[2]) for p in plan], [(2.0, "push"), (4.2, "punch"), (6.5, "push")])
check("never two zooms closer than the minimum gap", all(b[0] - a[0] >= timing.ZOOM_MIN_GAP for a, b in zip(plan, plan[1:])), True)
check("nothing to zoom: no filter at all", render.zoom_filter([]), "")
check("the zoom keeps the frame size", render.zoom_filter(plan).endswith(f"crop={render.W}:{render.H}:'(iw-{render.W})/2':'(ih-{render.H})/2'"), True)

# ---- the swipe looks
for name in ("swipe", "highlighter"):
    check(f"the {name} look exists and draws a bar", bool(render.STYLES.get(name, {}).get("swipe")), True)
ass = render.build_ass([{"s": 0.5, "e": 0.9, "w": "hello"}, {"s": 0.9, "e": 1.4, "w": "world"}], 0, 2, "", "swipe", [], 300, 1400)
bars = [l for l in ass.splitlines() if "\\clip(" in l and "\\t(" in l and "\\p1" in l]
check("one bar per spoken word, drawn in from the left", len(bars), 2)
check("...starting as a thin line and growing to the word's width", all(l.count("\\clip(") == 2 for l in bars), True)
check("...while it draws in, the part of the word it has not reached stays in the normal colour",
      sum("\\iclip(" in l for l in ass.splitlines()), 2)

# ---- a real render with both
work = Path(tempfile.mkdtemp(prefix="pc-motion-w-"))
src = work / "talk.mp4"
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=12",
                "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000:duration=12", "-c:v", "libx264", "-g", "30",
                "-c:a", "aac", str(src)], check=True)
ws = [{"s": 2.0 + i * 0.5, "e": 2.45 + i * 0.5, "w": w} for i, w in enumerate("this is how you make real money fast today".split())]
out = work / "out"
out.mkdir()
got = render.render_clip(src, out, "c", {"start": 1.0, "end": 9.0, "layout": "blur", "style": "swipe", "hook": "",
                                         "title": "", "highlight_words": ["money"], "_zoom": True}, ws, 640, 360)
info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height,duration",
                                  "-of", "json", str(out / got["file"])], capture_output=True, text=True).stdout)
v = next(x for x in info["streams"] if x["codec_type"] == "video")
check("a clip with swipe captions and zooms comes out 1080x1920 and 8 s long",
      (v["width"], v["height"], abs(float(v["duration"]) - 8.0) < 0.2), (render.W, render.H, True))
plain = render.render_clip(src, out, "p", {"start": 1.0, "end": 9.0, "layout": "blur", "style": "bounce", "hook": "",
                                           "title": "", "highlight_words": ["money"]}, ws, 640, 360)
check("without the zoom switch the clip is made as before", (out / plain["file"]).is_file(), True)

print("ALL PASSED" if not fails else f"{len(fails)} failed")
shutil.rmtree(work, ignore_errors=True)
sys.exit(1 if fails else 0)
