"""Live recordings keep the picture and the sound together.

Two faults made the voice drift from the picture in live clips, both found on a real YouTube live:
1. A stream that sends the picture and the sound separately: they rarely start at the same moment, but ffmpeg starts
   every input at zero on its own, so they were joined as if they began together (seen: the sound 2.0 s early).
2. The recorded pieces were joined back with ffmpeg's list join, which slipped the sound about 0.065 s behind at
   every 6-second joint: half a second over a one-minute clip.
Here a picture stream and a sound stream with a flash and a beep at the same true moments (the sound starting 2 s
later) go through the recorder's own command and the clip maker's own joining. Needs ffmpeg; skipped without it."""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

os.environ.setdefault("SYNOFEX_DATA", tempfile.mkdtemp(prefix="pc-liveav-"))
sys.path.insert(0, ".")
fails = []


def check(n, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}"))
    ok or fails.append(n)


if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
    print("ffmpeg is not installed here: skipped"); print("ALL PASSED"); sys.exit(0)

from studio import live  # noqa: E402

check("no gap, unreadable or silly gaps: nothing is moved",
      [live.av_offset(x) for x in ([10.0, 10.0], [10.0, None], [None, 1.0], [0.0, 40.0], [5.0])], [0.0] * 5)
check("the sound starting 2.02 s later is held back by 2.02 s", live.av_offset([74773.967, 74775.986]), 2.019)
check("...and starting earlier, the picture is held back instead", live.av_offset([100.5, 100.0]), -0.5)

# true moments, irregular over a minute so no shift can hide behind a repeat
TIMES = [3.3, 9.8, 15.1, 21.7, 27.2, 33.9, 41.4, 48.2, 55.6]
EV = "+".join(f"between(T,{t},{t + 0.06})" for t in TIMES)
EVA = "+".join(f"between(t,{t - 2},{t - 2 + 0.06})" for t in TIMES)
work = Path(tempfile.mkdtemp(prefix="pc-liveav-w-"))
v, a = work / "v.ts", work / "a.ts"
subprocess.run(["ffmpeg", "-v", "error", "-y", "-filter_complex",
                "color=c=black:s=320x180:r=30:d=60[b];color=c=white:s=320x180:r=30:d=60[w];"
                f"[b][w]blend=all_expr='if({EV},B,A)'[vo]", "-map", "[vo]",
                "-c:v", "libx264", "-g", "60", "-f", "mpegts", "-output_ts_offset", "100", str(v)], check=True)
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"aevalsrc='if({EVA},sin(2*PI*1000*t),0)':s=48000:d=58",
                "-c:a", "aac", "-f", "mpegts", "-output_ts_offset", "102", str(a)], check=True)


def start_of(f, kind):
    """When a file's picture or sound starts on the file's own clock (decoding one alone starts it at zero, which
    would hide exactly the gap that keeps the two together)."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", kind, "-show_entries", "stream=start_time",
                          "-of", "csv=p=0", str(f)], capture_output=True, text=True).stdout.split()
    return float(out[0]) if out and out[0] != "N/A" else 0.0


def beeps(samples, rate):
    env, out, i = np.abs(samples), [], 0
    while i < len(env):
        if env[i] > 3000:
            out.append(i / rate)
            i += rate // 4
        else:
            i += 1
    return out


def flashes(f):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(f), "-vf", "fps=30,scale=8:8,format=gray", "-f", "rawvideo", "-"],
                         capture_output=True).stdout
    lum = np.frombuffer(raw, np.uint8).reshape(-1, 64).mean(1)
    v0 = start_of(f, "v:0")
    return [v0 + i / 30 for i in range(1, len(lum)) if lum[i] > 128 and lum[i - 1] <= 128]


def sound_beeps(f):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(f), "-ac", "1", "-ar", "48000", "-f", "s16le", "-"],
                         capture_output=True).stdout
    a0 = start_of(f, "a:0")
    return [a0 + t for t in beeps(np.frombuffer(raw, np.int16).astype(float), 48000)]


def gaps(f):
    fl, bp = flashes(f), sound_beeps(f)
    return [round(b - min(fl, key=lambda x: abs(x - b)), 3) for b in bp] if fl else []


starts = live._starts([str(v), str(a)])
off = live.av_offset(starts)
check("the two streams' start moments are read, the sound starting about 2 s after the picture", abs(off - 2.0) < 0.1, True)

buf = work / "buf"
buf.mkdir()
pcm = subprocess.run(live.record_cmd([str(v), str(a)], None, off, "p01", reconnect=False), cwd=buf, capture_output=True).stdout
pieces = sorted(buf.glob("p01_*.ts"))
check("the recording comes out in pieces", len(pieces) >= 8, True)
check("the pieces are on one running clock, so they are joined byte for byte", live._continuous(pieces), True)
joined = work / "joined.ts"
live.join_pieces(pieces, joined)
g = gaps(joined)
print("   gaps between each beep and its flash:", g)
check("a whole minute across many joints: every beep lands on its flash (within 2 frames)",
      len(g) == len(TIMES) and max(abs(x) for x in g) <= 0.07, True)
stt = beeps(np.frombuffer(pcm, np.int16).astype(float), live.SR)
fl = flashes(joined)
v0 = start_of(joined, "v:0")
check("the speech-to-text sound is on the pieces' clock (each beep at its flash, counted from the picture's start)",
      len(stt) == len(TIMES) and all(abs((v0 + t) - f) <= 0.07 for t, f in zip(stt, fl)), True)

# how it was: the streams joined as if they began together, the pieces each restarting their clock, list join
buf2 = work / "old"
buf2.mkdir()
old = live.record_cmd([str(v), str(a)], None, 0.0, "p02", reconnect=False)
seg = old.index("-segment_format")
old[seg:seg] = ["-reset_timestamps", "1"]
subprocess.run(old, cwd=buf2, capture_output=True)
older = sorted(buf2.glob("p02_*.ts"))
check("pieces recorded the old way are not joined byte for byte", live._continuous(older), False)
live.join_pieces(older, work / "older.ts")
g2 = gaps(work / "older.ts")
print("   the old way, for comparison:", g2)
check("(the old way put the sound about 2 s early and drifted further at every joint)",
      bool(g2) and abs(g2[0] + 2.0) < 0.1 and g2[-1] < g2[0] - 0.2, True)

print("ALL PASSED" if not fails else f"{len(fails)} failed")
shutil.rmtree(work, ignore_errors=True)
sys.exit(1 if fails else 0)
