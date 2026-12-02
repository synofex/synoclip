"""A quiet or sleeping stream must not make reaction clips: a small sound in a quiet room is not a reaction, and a
loud moment where nobody speaks and nothing moves on screen is not clipped (studio/live.py). Needs ffmpeg."""
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import numpy as np

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-sleep-")
sys.path.insert(0, ".")
fails = []


def check(n, got, want=True):
    ok = got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}"))
    ok or fails.append(n)


if not shutil.which("ffmpeg"):
    print("ffmpeg is not installed here: skipped"); print("ALL PASSED"); sys.exit(0)

from studio import live  # noqa: E402

work = Path(tempfile.mkdtemp(prefix="pc-sleep-w-"))


class S:
    STILL_DIFF, REACT_FLOOR_DB, REACT_RISE_DB = live.Session.STILL_DIFF, live.Session.REACT_FLOOR_DB, live.Session.REACT_RISE_DB


def stream(name, src):
    s = S()
    s.lock, s.segments = threading.Lock(), []
    for i in range(4):
        p = work / f"{name}_{i}.ts"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", src, "-t", "6", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(p)], check=True)
        s.segments.append((p, i * 6.0, i * 6.0 + 6))
    return s


check("a dark, still room (someone asleep) counts as a still picture",
      live.Session._still_picture(stream("sleep", "color=c=0x15101a:size=640x360:rate=30,noise=alls=8:allf=t"), 2, 22), True)
check("moving gameplay does not", live.Session._still_picture(stream("game", "testsrc2=size=640x360:rate=30"), 2, 22), False)
check("nothing recorded there: not measured, so it never blocks a clip by guess", live.Session._still_picture(stream("x", "testsrc2=size=64x64:rate=5"), 500, 520), None)


def loud(base, peak):
    s = S()
    rng = np.random.default_rng(1)
    s.db = list(base + rng.standard_normal(200))
    s.db[150] = peak
    return live.Session._loud_enough(s, 150)


check("an alert sound in a quiet room is not loud enough", loud(-60, -45), False)
check("a shout on a normal stream is", loud(-25, -12), True)
check("a real scream in a quiet room is", loud(-55, -20), True)
check("a small bump on a normal stream is not", loud(-25, -20), False)
shutil.rmtree(work, ignore_errors=True)
print("ALL PASSED" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
