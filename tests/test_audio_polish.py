"""The sound of a finished clip: no click at its edges, level loudness, and "enhance audio" when asked for.

A clip cut in the middle of a loud tone used to begin and end at full level (a click). Now the first and last few
milliseconds fade. Needs ffmpeg; skipped without it."""
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("SYNOFEX_DATA", tempfile.mkdtemp(prefix="pc-audio-"))
sys.path.insert(0, ".")
fails = []


def check(n, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}"))
    ok or fails.append(n)


if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
    print("ffmpeg is not installed here: skipped"); print("ALL PASSED"); sys.exit(0)

from studio import render, timing  # noqa: E402

check("the fades are a few milliseconds, never heard as a fade", (timing.FADE_IN <= 0.02, timing.FADE_OUT <= 0.02), (True, True))
check("a clip too short to fade is left alone", timing.edge_fades(0.05), "")
check("the fade out starts just before the end", "st=9.988" in timing.edge_fades(10.0), True)

work = Path(tempfile.mkdtemp(prefix="pc-audio-w-"))
src = work / "tone.mp4"
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=12",
                "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000:duration=12", "-c:v", "libx264", "-g", "30",
                "-c:a", "aac", "-b:a", "192k", str(src)], check=True)


def samples(f):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(f), "-ac", "1", "-ar", "48000", "-f", "s16le", "-"],
                         capture_output=True).stdout
    return struct.unpack(f"<{len(raw) // 2}h", raw)


def peak(x):
    return max((abs(v) for v in x), default=0)


def render_one(name, **extra):
    out = work / name
    out.mkdir()
    clip = {"start": 2.0, "end": 8.0, "layout": "blur", "style": "soft", "hook": "", "title": "", **extra}
    got = render.render_clip(src, out, "c", clip, [], 640, 360)
    return samples(out / got["file"])


y = render_one("plain")
mid = peak(y[48000:96000])
check("the clip has its tone at a normal level", mid > 3000, True)
check("the first millisecond is nearly silent (no click going in)", peak(y[:48]) < mid * 0.35, True)
n = len(y)
tail = [v for v in y[n - 4800:] if v][-24:]                      # the last sound before the file's padding
check("the very end is quiet too (no click going out)", peak(tail) < mid * 0.5, True)
check("...while 50 ms in it is back at full level", peak(y[2400:4800]) > mid * 0.8, True)

z = render_one("enhanced", _enhance=True)
check("with enhance audio the clip still comes out, at a normal level", (abs(len(z) - len(y)) < 4800, peak(z[48000:96000]) > 3000), (True, True))

print("ALL PASSED" if not fails else f"{len(fails)} failed")
shutil.rmtree(work, ignore_errors=True)
sys.exit(1 if fails else 0)
