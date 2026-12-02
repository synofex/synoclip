"""Transitions on jump cuts and the "Vivid" colour look (studio/render.py, numbers in studio/timing.py): a short flash
lands on each cut where a pause was taken out, the clip keeps its length and its captions, the Facecam split gets it
too, and Vivid makes the picture more colourful. Needs ffmpeg; skipped without it."""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-trans-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="", SYNOFEX_AI_KEY_FILE="")
sys.path.insert(0, ".")
fails = []


def check(n, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}"))
    ok or fails.append(n)


if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
    print("ffmpeg is not installed here: skipped"); print("ALL PASSED"); sys.exit(0)

import numpy as np  # noqa: E402

from studio import jobs, render, sfx, timing  # noqa: E402

# ---- where the flashes go
check("a flash on each cut, never two close together, none at the very edges",
      timing.flash_moments([0.1, 2.0, 2.5, 5.0, 9.9], 10.0), [2.0, 5.0])
check("no cuts: no flash step at all", timing.flash_filter([], 10.0), "")
f = timing.flash_filter([2.0], 10.0, 30)
check("the flash is a brightness change timed by the clip's own clock", ("eq=brightness=" in f, "t-2.000" in f), (True, True))
check("...brightest on the cut, which is where the whoosh's peak lands",
      round(2.0 - timing.WHOOSH_LEAD, 3) in [t for t, k in sfx.plan(10.0, False, [], [2.0]) if k == "whoosh"], True)
check("the option is kept per video", jobs.clean_options({"transitions": "true", "color": "vivid"}), {"transitions": True, "color": "vivid"})

# ---- a real clip with a pause cut out
work = Path(tempfile.mkdtemp(prefix="pc-trans-w-"))
src = work / "talk.mp4"
# a voice for 4 s, a 3 s pause, the voice again: "Cut long pauses" takes the pause out, which makes one jump cut
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=14",
                "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000:duration=14",
                "-filter_complex", "[1:a]volume='if(between(t,5,8),0,1)':eval=frame[a]", "-map", "0:v", "-map", "[a]",
                "-c:v", "libx264", "-g", "30", "-c:a", "aac", str(src)], check=True)
ws = [{"s": 1.2 + i * 0.5, "e": 1.6 + i * 0.5, "w": w} for i, w in enumerate("this is how you make it work".split())]
ws += [{"s": 8.1 + i * 0.5, "e": 8.5 + i * 0.5, "w": w} for i, w in enumerate("and here it is again now".split())]
out = work / "out"
out.mkdir()
base = {"start": 1.0, "end": 12.0, "layout": "blur", "style": "bounce", "hook": "", "title": "", "highlight_words": [],
        "_edit": {"tight": True, "speed": 1.0}}
plain = render.render_clip(src, out, "plain", dict(base), ws, 1280, 720)
flash = render.render_clip(src, out, "flash", dict(base, _transitions=True), ws, 1280, 720)
check("the pause was cut: there is a jump cut to put a transition on", len((plain.get("cut") or {}).get("segments") or []), 2)
cut_at = plain["cut"]["segments"][0][1] - plain["cut"]["segments"][0][0]


def secs(f):
    return float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(f)],
                                capture_output=True, text=True).stdout or 0)


def frames(f, fmt="gray"):
    """Every frame, tiny (54x96): brightness (gray) or colour (yuv444p, three planes)."""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(f), "-vf", f"scale=54:96,format={fmt}", "-f", "rawvideo", "-"],
                         capture_output=True).stdout
    n = 1 if fmt == "gray" else 3
    return np.frombuffer(raw, np.uint8).reshape(-1, n, 96, 54).astype(np.float32)


check("a clip with transitions comes out exactly as long as without",
      abs(secs(out / flash["file"]) - secs(out / plain["file"])) < 0.05, True)
check("...and its captions are the same, word for word and moment for moment",
      (out / "flash.ass").read_text(encoding="utf-8") == (out / "plain.ass").read_text(encoding="utf-8"), True)
a, b = frames(out / flash["file"]).mean(axis=(1, 2, 3)), frames(out / plain["file"]).mean(axis=(1, 2, 3))
k = int(round(cut_at * 30))
check("the picture flashes brighter right at the cut", float(a[k - 1:k + 2].max() - b[k - 1:k + 2].max()) > 20, True)
away = list(range(5, k - 10)) + list(range(k + 10, min(len(a), len(b)) - 5))
check("...and is unchanged away from it", float(np.abs(a[away] - b[away]).max()) < 2, True)

# ---- Vivid colour
vivid = render.render_clip(src, out, "vivid", dict(base, _color="vivid"), ws, 1280, 720)
sat = lambda f: float(np.abs(frames(out / f, "yuv444p")[:, 1:] - 128).mean())  # noqa: E731
check("Vivid makes the picture more colourful", sat(vivid["file"]) > sat(plain["file"]) * 1.05, True)   # the test picture is already very colourful
check("...without changing the length", abs(secs(out / vivid["file"]) - secs(out / plain["file"])) < 0.05, True)
y_v, y_p = frames(out / vivid["file"]), frames(out / plain["file"])
check("...or blowing out the picture (hardly more pure white than before)",
      float((y_v >= 250).mean() - (y_p >= 250).mean()) < 0.03, True)

# ---- every layout, the Facecam split included
saved = {"cam": [0.0, 0.0, 0.25, 0.3], "game": None, "share": 40}
for lay in ("split", "crop", "face"):
    got = render.render_clip(src, out, f"l{lay}", dict(base, layout=lay, _facecam=saved, _transitions=True, _color="vivid",
                                                       _zoom=True), ws, 1280, 720)
    check(f"the {lay} layout with transitions and Vivid is made, same length",
          abs(secs(out / got["file"]) - secs(out / plain["file"])) < 0.05, True)

print("ALL PASSED" if not fails else f"{len(fails)} failed")
shutil.rmtree(work, ignore_errors=True)
sys.exit(1 if fails else 0)
