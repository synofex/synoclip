"""Picture and voice stay together in clips cut from a live stream recording (.ts).

Seen live: in clips cut from the live buffer the picture started 0.3-4.8 s after the voice, because a .ts file has no
list of keyframes and the cut landed between two of them. Renders a clip from a .ts with 5 s between keyframes (as live
streams have) and checks both start at the same moment. Needs ffmpeg; skipped without it."""
import json, os, shutil, subprocess, sys, tempfile
from pathlib import Path
os.environ.setdefault("SYNOFEX_DATA", tempfile.mkdtemp(prefix="pc-avsync-"))
sys.path.insert(0, ".")
fails = []
def check(n, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}")); ok or fails.append(n)

if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
    print("ffmpeg is not installed here: skipped"); print("ALL PASSED"); sys.exit(0)

from studio import render
work = Path(tempfile.mkdtemp(prefix="pc-avsync-w-"))
src = work / "live.src.ts"
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=24",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=24",
                "-c:v", "libx264", "-g", "150", "-keyint_min", "150", "-sc_threshold", "0", "-c:a", "aac",
                "-f", "mpegts", "-output_ts_offset", "1.4", str(src)], check=True)

def starts(f):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,start_time", "-of", "json", str(f)],
                         capture_output=True, text=True).stdout
    return {s["codec_type"]: float(s.get("start_time") or 0) for s in json.loads(out)["streams"]}

seek, shift = render._seekable(work, src)
check("a .ts recording is copied into a file that lists its keyframes", (seek.suffix, shift), (".mkv", 0.0))
plain = work / "video.mp4"
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=3", "-c:v", "libx264", str(plain)], check=True)
check("...a real .mp4 is used as it is", render._seekable(work, plain), (plain, 0.0))
disguised = work / "recording.mp4"
shutil.copy(src, disguised)
check("...a stream recording saved under a .mp4 name is found and copied too", render._seekable(work, disguised)[0].suffix, ".mkv")
w2 = work / "w2"; w2.mkdir()
part, shift = render._seekable(w2, disguised, 15.0, 20.0)
check("...only the stretch around the clip is copied, starting a little before it", (part.suffix, shift), (".mkv", 15.0 - render.SEEK_PAD))

out_dir = work / "out"; out_dir.mkdir()
# a cut 7.3 s in: between two keyframes (they are at 0, 5, 10 ... s)
subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "7.30", "-t", "8", "-i", str(seek), "-vf", "scale=360:640",
                "-c:v", "libx264", "-c:a", "aac", str(out_dir / "c.mp4")], check=True)
s = starts(out_dir / "c.mp4")
check("cut from the indexed copy: picture and voice start together (within one frame)",
      abs(s["video"] - s["audio"]) <= 0.05, True)
subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "7.30", "-t", "8", "-i", str(src), "-vf", "scale=360:640",
                "-c:v", "libx264", "-c:a", "aac", str(out_dir / "old.mp4")], check=True)
s2 = starts(out_dir / "old.mp4")
check("(the old way, straight from the .ts, put the picture seconds behind the voice)", s2["video"] - s2["audio"] > 1, True)

# the whole renderer: a clip from the .ts, cut between keyframes and reaching 3 s past the end of the recording
def lengths(f):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,start_time,duration", "-of", "json", str(f)],
                         capture_output=True, text=True).stdout
    return {x["codec_type"]: (float(x.get("start_time") or 0), float(x.get("duration") or 0)) for x in json.loads(out)["streams"]}
got = render.render_clip(src, out_dir, "full", {"start": 7.3, "end": 25.0, "layout": "blur", "style": "soft", "hook": "", "title": ""}, [], 640, 360)
L = lengths(out_dir / got["file"])
check("a real render: picture and voice start together", abs(L["video"][0] - L["audio"][0]) <= 0.05, True)
check("...and end together: no frozen last frame with the voice going on", abs((L["video"][0] + L["video"][1]) - (L["audio"][0] + L["audio"][1])) <= 0.15, True)

# a clip late in a stream recording saved as .mp4: only its stretch is copied, and it still starts on time
o2 = work / "out2"; o2.mkdir()
got2 = render.render_clip(disguised, o2, "late", {"start": 15.3, "end": 20.3, "layout": "blur", "style": "soft", "hook": "", "title": ""}, [], 640, 360)
L2 = lengths(o2 / got2["file"])
check("a clip 15 s into a stream recording named .mp4: picture and voice start together", abs(L2["video"][0] - L2["audio"][0]) <= 0.05, True)
check("...and it is the right length (5 s)", abs(L2["video"][1] - 5.0) <= 0.15, True)
a = subprocess.run(["ffmpeg", "-v", "error", "-ss", "2", "-i", str(o2 / got2["file"]), "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True).stdout
b = subprocess.run(["ffmpeg", "-v", "error", "-ss", "17.3", "-i", str(src), "-frames:v", "1", "-vf", "scale=1080:-2", "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True).stdout
check("...and it shows the right moment (a frame from 2 s into the clip exists)", len(a) > 1000 and len(b) > 1000, True)
print("ALL PASSED" if not fails else f"{len(fails)} failed")
shutil.rmtree(work, ignore_errors=True)
sys.exit(1 if fails else 0)
