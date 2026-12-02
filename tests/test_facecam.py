"""Facecam split: the streamer's webcam box on top, the middle of the game below, captions on the line between.
Covers the layout's numbers, the ffmpeg steps, finding the webcam box (on made-up frames and on a made-up video
with a still, bordered box over a moving picture), the boxes a studio saves, the fallback when no steady webcam is
found, and real renders. The face finder is replaced by a stand-in, so no face model is needed. Needs ffmpeg for the
video parts; those are skipped without it."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("SYNOFEX_DATA", tempfile.mkdtemp(prefix="pc-facecam-"))
sys.path.insert(0, ".")
fails = []


def check(n, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}"))
    ok or fails.append(n)


import numpy as np  # noqa: E402

from studio import creators, facecam, render  # noqa: E402

W, H = render.W, render.H

# ---- where things go in the frame
lay, top_h, hook_y, cap_y = render.geometry(1920, 1080, "split")
check("split is a layout people can pick", "split" in render.LAYOUTS, True)
check("the webcam part is about 40% of the frame", (lay, top_h), ("split", int(round(H * 0.40 / 2)) * 2))
check("captions sit on the line between the two parts", cap_y, top_h)
check("the heading is at the top of the webcam part, clear of the captions and of the game", 100 <= hook_y <= top_h - 150, True)
check("a 50/50 split", render.geometry(1920, 1080, "split", 50)[1], H // 2)
check("a 35/65 split", render.geometry(1920, 1080, "split", 35)[1], int(round(H * 0.35 / 2)) * 2)
check("an odd share is brought back to the nearest allowed one", render.geometry(1920, 1080, "split", 90)[1],
      render.geometry(1920, 1080, "split", 50)[1])
check("a vertical video is not split (it already fills the screen)", render.geometry(1080, 1920, "split")[0], "crop")
lay, bot_h, hook_b, cap_b = render.geometry(1920, 1080, "split", 40, "bottom")
check("webcam at the bottom: same size, captions on the line above it", (bot_h, cap_b), (top_h, H - top_h))
check("...and the heading at the top of the webcam part, below the game", H - top_h + 100 <= hook_b <= H - 150, True)

# ---- boxes: checked, as shares of the frame
check("a box as shares of the frame", facecam.clean_box([0.7, 0.05, 0.25, 0.25]), [0.7, 0.05, 0.25, 0.25])
check("a box typed as percentages", facecam.clean_box("70, 5, 25, 25"), [0.7, 0.05, 0.25, 0.25])
check("an empty box means 'find it'", (facecam.clean_box(""), facecam.clean_box(None), facecam.clean_box([])), (None, None, None))
for bad in ("70, 5, 25", "a, b, c, d", [0.9, 0.0, 0.3, 0.2], [0.1, 0.1, 0.01, 0.2], "-5, 0, 20, 20", [0.1, 0.1, float("nan"), 0.2]):
    try:
        facecam.clean_box(bad)
        check(f"a bad box is refused: {bad!r}", False)
    except ValueError:
        check(f"a bad box is refused: {bad!r}", True)

# ---- a studio saves its boxes once
c = creators._clean({"facecam_cam": "2, 60, 25, 30", "facecam_game": "", "facecam_share": "35"})
check("the studio keeps the webcam box as shares", c["facecam_cam"], [0.02, 0.6, 0.25, 0.3])
check("...no game box: the middle of the game is used", c["facecam_game"], None)
check("...and the split", c["facecam_share"], 35)
check("an unknown split falls back to 40", creators._clean({"facecam_share": "77"})["facecam_share"], 40)
try:
    creators._clean({"facecam_cam": "200, 0, 10, 10"})
    check("a studio box off the frame is refused", False)
except ValueError:
    check("a studio box off the frame is refused", True)
check("a webcam box is not copied to other studios (each streamer's is in another place)",
      all(k in creators.COPY_SKIP for k in ("facecam_cam", "facecam_game")), True)
st = facecam.settings({"facecam_cam": [0.02, 0.6, 0.25, 0.3], "facecam_game": None, "facecam_share": 35})
check("the settings handed to the render", st, {"cam": [0.02, 0.6, 0.25, 0.3], "game": None, "share": 35, "pos": "top", "sync": 0})
check("a studio with nothing saved", facecam.settings({}), {"cam": None, "game": None, "share": 40, "pos": "top", "sync": 0})

from studio import jobs  # noqa: E402
check("a video outside any studio has no saved boxes", jobs.facecam_for({"creator": None}), {})

# ---- boxes into pixels
px = facecam.pixels({"cam": [0.0, 0.6, 0.2, 0.3]}, 1920, 1080, W, top_h, H - top_h)
evens = all(v % 2 == 0 for b in (px["cam"], px["game"]) for v in b)
check("pixel boxes are even numbers (ffmpeg needs that for the colour planes)", evens, True)
gx, gy, gw, gh = px["game"]
check("the game box keeps the bottom part's shape", abs(gw / gh - W / (H - top_h)) < 0.02, True)
check("the game box is inside the frame", gx >= 0 and gy >= 0 and gx + gw <= 1920 and gy + gh <= 1080, True)
check("the game box is the middle of the picture when the webcam is out of the way", abs(gx + gw / 2 - 960) <= 2, True)
px3 = facecam.pixels({"cam": [0.02, 0.6, 0.25, 0.3]}, 1920, 1080, W, top_h, H - top_h)
check("a webcam just touching the middle: the game slides aside, same size",
      (px3["game"][0] >= px3["cam"][0] + px3["cam"][2], px3["game"][2] == px["game"][2]), (True, True))
px2 = facecam.pixels({"cam": [0.35, 0.0, 0.2, 0.25]}, 1920, 1080, W, top_h, H - top_h)
cx, cy, cw, ch = px2["cam"]
gx, gy, gw, gh = px2["game"]
check("a webcam inside the middle: the game box moves aside so the face is not shown twice",
      gx >= cx + cw or gx + gw <= cx, True)

# ---- the ffmpeg steps
f = render._filter("split", top_h, None, "0:v", split=px)
check("one pass: both parts cut from one input, joined top over bottom", ("split=2" in f, "vstack=inputs=2" in f, f.endswith("[v0];")), (True, True, True))
check("the webcam is cut out, enlarged to the top part and sharpened",
      f"crop={px['cam'][2]}:{px['cam'][3]}:{px['cam'][0]}:{px['cam'][1]}" in f and f"crop={W}:{top_h}" in f and "unsharp" in f, True)
check("the game is cut out and fills the bottom part", f"crop={px['game'][2]}:{px['game'][3]}:{px['game'][0]}:{px['game'][1]}" in f
      and f"crop={W}:{H - top_h}" in f, True)
check("a thin line between the parts when asked", "drawbox" in render._filter("split", top_h, None, "0:v", split=dict(px, line=True)), True)
check("...and none by default", "drawbox" in f, False)

# ---- finding the webcam box on made-up frames
rng = np.random.default_rng(7)
FW, FH = 320, 180


def frames_with_box(box, n=16, still=True):
    out = []
    x, y, w, h = box
    for i in range(n):
        g = rng.integers(0, 255, (FH, FW)).astype(np.float32)          # the game: changes all over, every frame
        if still or i % 2 == 0:
            g[y:y + h, x:x + w] = 90.0                                   # the webcam's room: still
            g[y:y + h, x:x + 2] = g[y:y + h, x + w - 2:x + w] = 250.0    # a border
            g[y:y + 2, x:x + w] = g[y + h - 2:y + h, x:x + w] = 250.0
            fx, fy = x + w // 2, y + h // 2                              # the face moves a little
            g[fy - 12 + i % 3:fy + 12 + i % 3, fx - 9:fx + 9] = rng.integers(0, 255, (24, 18))
        out.append(g)
    return out


def face_at(box, n=16, wobble=0.0):
    x, y, w, h = box
    return [[{"x": (x + w / 2) / FW + (wobble * (i % 2)), "y": (y + h / 2) / FH, "size": 18 / FW}] for i in range(n)]


corners = {"top left": (0, 0, 80, 60), "top right": (FW - 80, 0, 80, 60), "bottom left": (0, FH - 60, 80, 60),
           "bottom right": (FW - 80, FH - 60, 80, 60), "floating": (30, 100, 70, 50)}
for name, box in corners.items():
    got = facecam.locate(frames_with_box(box), face_at(box))
    want = [box[0] / FW, box[1] / FH, box[2] / FW, box[3] / FH]
    check(f"webcam {name}: found within 2% of its real place", got is not None and max(abs(a - b) for a, b in zip(got, want)) <= 0.02, True)
box = corners["bottom left"]
check("no face at all: no webcam", facecam.locate(frames_with_box(box), [[] for _ in range(16)]), None)
check("a face that jumps around (the webcam moved): no webcam", facecam.locate(frames_with_box(box), face_at(box, wobble=0.3)), None)
check("a face seen only now and then: no webcam",
      facecam.locate(frames_with_box(box), [f if i % 4 == 0 else [] for i, f in enumerate(face_at(box))]), None)
calm = [np.full((FH, FW), 80, np.float32) for _ in range(16)]
check("a picture that hardly changes (a talking head, a menu): not a webcam box", facecam.locate(calm, face_at(box)), None)

# ---- which boxes a clip uses
called = []
real_find = facecam.find
facecam.find = lambda *a, **k: called.append(1) or [0.7, 0.05, 0.25, 0.25]
got = facecam.choose("x.mp4", 0, 10, 1920, 1080, {"cam": [0.0, 0.6, 0.2, 0.3], "game": None, "share": 40}, None)
check("a saved webcam box is used and nothing is looked for", (got["cam"], got["how"], called), ([0.0, 0.6, 0.2, 0.3], "saved", []))
got = facecam.choose("x.mp4", 0, 10, 1920, 1080, {}, {"cam": [0.1, 0.1, 0.2, 0.2], "how": "found"})
check("a box found for this clip before is used again", (got["cam"], called), ([0.1, 0.1, 0.2, 0.2], []))
got = facecam.choose("x.mp4", 0, 10, 1920, 1080, {}, None)
check("otherwise it is looked for once", (got["cam"], got["how"], len(called)), ([0.7, 0.05, 0.25, 0.25], "found", 1))
facecam.find = lambda *a, **k: None
check("nothing found: no boxes (the clip falls back)", facecam.choose("x.mp4", 0, 10, 1920, 1080, {}, None), None)
facecam.find = real_find

if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
    print("ffmpeg is not installed here: the video parts are skipped")
    print("ALL PASSED" if not fails else f"{len(fails)} failed")
    sys.exit(1 if fails else 0)

# ---- a made-up stream: moving noise, a still bordered webcam box bottom-left with a red room behind the face
work = Path(tempfile.mkdtemp(prefix="pc-facecam-w-"))
src = work / "stream.mp4"
BX, BY, BW, BH = 32, 440, 320, 240
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0x406080:s=1280x720:rate=30:duration=12",
                "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000:duration=12",
                "-vf", f"noise=alls=90:allf=t+u,drawbox=x={BX}:y={BY}:w={BW}:h={BH}:color=0xE01010:t=fill,"
                       f"drawbox=x={BX}:y={BY}:w={BW}:h={BH}:color=white:t=6",
                "-c:v", "libx264", "-g", "30", "-c:a", "aac", str(src)], check=True)
fake = lambda img: [{"x": (BX + BW / 2) / 1280, "y": (BY + BH / 2) / 720, "size": 0.05}]   # noqa: E731
got = facecam.find(src, 1.0, 11.0, 1280, 720, faces=fake)
want = [BX / 1280, BY / 720, BW / 1280, BH / 720]
check("a real video: the still webcam box is found within 2%", got is not None and max(abs(a - b) for a, b in zip(got, want)) <= 0.02, True)
check("a real video without a face in it: nothing found", facecam.find(src, 1.0, 11.0, 1280, 720, faces=lambda img: []), None)


def probe(p):
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height,duration",
                                      "-of", "json", str(p)], capture_output=True, text=True).stdout)
    return next(x for x in info["streams"] if x["codec_type"] == "video")


def pixel(p, x, y, t=1.0):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(t), "-i", str(p), "-frames:v", "1", "-vf", f"crop=8:8:{x}:{y}",
                          "-pix_fmt", "rgb24", "-f", "rawvideo", "-"], capture_output=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, 3).mean(axis=0)


ws = [{"s": 2.0 + i * 0.5, "e": 2.45 + i * 0.5, "w": w} for i, w in enumerate("our job is to land this plane right now".split())]
out = work / "out"
out.mkdir()
saved = {"cam": [round(BX / 1280, 4), round(BY / 720, 4), round(BW / 1280, 4), round(BH / 720, 4)], "game": None, "share": 40}
got = render.render_clip(src, out, "s", {"start": 1.0, "end": 9.0, "layout": "split", "style": "bounce", "hook": "Watch this",
                                         "title": "", "highlight_words": ["plane"], "_facecam": saved, "_zoom": True}, ws, 1280, 720)
v = probe(out / got["file"])
check("a split clip with a saved webcam box comes out 1080x1920 and 8 s long",
      (got["layout"], v["width"], v["height"], abs(float(v["duration"]) - 8.0) < 0.2), ("split", W, H, True))
r, g, b = pixel(out / got["file"], 200, 520)          # below the heading, above the captions
check("the top part shows the webcam (its red room)", r > 150 and g < 90 and b < 90, True)
r, g, b = pixel(out / got["file"], 540, 1500)
check("the bottom part shows the game, not the webcam", r < 150, True)
check("a saved box is not kept on the clip as a found one", got.get("facecam"), None)
low = render.render_clip(src, out, "b", {"start": 1.0, "end": 5.0, "layout": "split", "style": "bounce", "hook": "",
                                         "title": "", "_facecam": dict(saved, pos="bottom")}, ws, 1280, 720)
r, g, b = pixel(out / low["file"], 200, H - top_h + 300)
check("webcam chosen at the bottom: the bottom part shows the webcam", r > 150 and g < 90 and b < 90, True)
r, g, b = pixel(out / low["file"], 540, 500)
check("...and the top part the game", r < 150, True)
from studio import creators, jobs  # noqa: E402
check("the studio setting is checked", (creators._clean({"facecam_pos": "bottom"}), creators._clean({"facecam_pos": "x"})),
      ({"facecam_pos": "bottom"}, {"facecam_pos": "top"}))
# a box that is only the face (it could not grow to the webcam's edges) is not a webcam: blown up, it looks zoomed
tiny = (60, 60, 20, 18)
check("a 'webcam' barely wider than the face is turned down", facecam.locate(frames_with_box(tiny), face_at(tiny)), None)

# a still overlay touching the webcam: the box is pulled back to the webcam's own border
import numpy as np  # noqa: E402

mean = np.full((90, 160), 60.0)
mean[20:60, 10:70] = 140.0                # the webcam, brighter than what is around it
mean[60:66, 10:70] = 135.0                # a counter strip right under it, about as bright...
mean[60, 10:70] = 20.0                    # ...behind the webcam's dark bottom border
check("a box that grew into a strip under the webcam is pulled back to the webcam's border", facecam._snap(mean, 10, 20, 70, 66), (10, 20, 70, 60))
check("a box with no border inside it is left alone", facecam._snap(np.full((90, 160), 100.0), 10, 20, 70, 66), (10, 20, 70, 66))
room = np.full((90, 160), 100.0)
room[38, 10:70] = 0.0                     # a straight line in the middle of the room is not the border
check("a line through the middle of the webcam does not cut it in half", facecam._snap(room, 10, 20, 70, 66), (10, 20, 70, 66))
check("boxes from several stretches: the middle value of each side",
      facecam.together([[0.0, 0.43, 0.2, 0.22], [0.0, 0.43, 0.2, 0.245], None, [0.0, 0.43, 0.2, 0.22]]), [0.0, 0.43, 0.2, 0.22])
check("no stretch found a webcam: none", facecam.together([None, None]), None)

# webcam sync: only the webcam picture is shifted
px_s = dict(facecam.pixels({"cam": saved["cam"]}, 1280, 720, W, top_h, H - top_h))
later, earlier, none = (render._filter("split", top_h, None, "0:v", dict(px_s, sync=ms)) for ms in (300, -200, 0))
check("webcam later: its first frame is held for that long", "tpad=start_duration=0.300:start_mode=clone" in later, True)
check("webcam earlier: its start is dropped and its last frame held", "trim=start=0.200" in earlier and "stop_duration=0.200" in earlier, True)
check("as recorded: nothing is shifted", "tpad" in none or "trim=" in none, False)
check("the game part is never shifted", later.split("[fga]crop")[1].count("tpad"), 0)
check("the sync is kept inside half a second, and nonsense is no shift",
      (facecam.clean_sync(9000), facecam.clean_sync(-9000), facecam.clean_sync("x"), facecam.clean_sync("150")), (500, -500, 0, 150))
check("the setup page's webcam timing is checked", jobs.clean_options({"facecam_sync": 0, "facecam_pos": "top"}), {"facecam_sync": 0, "facecam_pos": "top"})
check("the split downloads a sharper picture when there is one; other framings what was asked for",
      (jobs.fetch_height({"quality": 720, "layout": "split"}), jobs.fetch_height({"quality": 1080, "layout": "blur"})), (1440, 1080))
check("the setup page's choice is checked", (jobs.clean_options({"facecam_pos": "bottom"}), jobs.clean_options({"facecam_pos": "sideways"})),
      ({"facecam_pos": "bottom"}, {"facecam_pos": "top"}))

# with the edit plan (here: played a little faster), the split still comes out in one pass
cut = render.render_clip(src, out, "e", {"start": 1.0, "end": 9.0, "layout": "split", "style": "bounce", "hook": "",
                                         "title": "", "_facecam": saved, "_edit": {"speed": 1.2}}, ws, 1280, 720)
check("a faster split clip comes out split and shorter",
      (cut["layout"], abs(float(probe(out / cut["file"])["duration"]) - 8.0 / 1.2) < 0.3), ("split", True))

# no saved box and no face found: the blurred fill, never an empty box
facecam.find = lambda *a, **k: None
fb = render.render_clip(src, out, "f", {"start": 1.0, "end": 5.0, "layout": "split", "style": "bounce", "hook": "",
                                        "title": ""}, ws, 1280, 720)
check("no steady webcam: the clip falls back to the blurred fill", (fb["layout"], probe(out / fb["file"])["height"]), ("blur", H))
facecam.find = lambda *a, **k: list(saved["cam"])
fd = render.render_clip(src, out, "d", {"start": 1.0, "end": 5.0, "layout": "split", "style": "bounce", "hook": "",
                                        "title": ""}, ws, 1280, 720)
check("a box found for the clip is kept on it, so the next version does not look again",
      (fd["layout"], (fd.get("facecam") or {}).get("cam"), (fd.get("facecam") or {}).get("how")), ("split", saved["cam"], "found"))
facecam.find = real_find


# ---- the webcam looked for once across a whole video, so its first clips get it too
from studio import jobs as _jobs  # noqa: E402
_saves, _calls = [], []
_real_find, _real_save = facecam.find, _jobs.save
facecam.find = lambda src, a, b, w, h, faces=None: (_calls.append((round(a), round(b))), [0.0, 0.43, 0.2, 0.22] if len(_calls) == 2 else None)[1]
_jobs.save = lambda j: _saves.append(1)
vj = {"duration": 900.0, "width": 1280, "height": 720, "clips": []}
got = _jobs._video_webcam(vj, {"layout": "split"}, Path("x.mp4"))
check("whole video: several stretches are looked at, and a webcam seen in only one of them is still found",
      (got and got["cam"], len(_calls)), ([0.0, 0.43, 0.2, 0.22], 4))
check("...and the answer is kept on the video, not looked for again", (_jobs._video_webcam(vj, {"layout": "split"}, Path("x.mp4"))["cam"], len(_calls)), ([0.0, 0.43, 0.2, 0.22], 4))
check("...only for the split layout", _jobs._video_webcam({"duration": 900.0, "width": 1, "height": 1, "clips": []}, {"layout": "blur"}, Path("x.mp4")), None)
check("...a live piece (its own file) is left to its own look", _jobs._video_webcam({"duration": 900.0, "width": 1, "height": 1, "clips": []}, {"layout": "split", "src": "p.ts"}, Path("x.mp4")), None)
nj = {"duration": 900.0, "width": 1280, "height": 720, "clips": []}
_calls.clear(); facecam.find = lambda *a, **k: (_calls.append(1), None)[1]
check("no webcam anywhere: none, and it is not looked for again", (_jobs._video_webcam(nj, {"layout": "split"}, Path("x.mp4")), _jobs._video_webcam(nj, {"layout": "split"}, Path("x.mp4")), len(_calls)), (None, None, 4))
facecam.find, _jobs.save = _real_find, _real_save

print("ALL PASSED" if not fails else f"{len(fails)} failed")
shutil.rmtree(work, ignore_errors=True)
sys.exit(1 if fails else 0)
