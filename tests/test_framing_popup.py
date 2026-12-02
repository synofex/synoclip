"""One framing choice everywhere: picking Facecam split asks for the webcam box ("Mark the webcam" pop-up), on a real
picture of the video, before anything is made. Covers the server side of it:
- a pasted link: a short piece is fetched (a stand-in downloader here, no network), a still picture of it, "Find it
  for me" in it, kept briefly per person, throttled, refused plainly (live, vertical, download refused);
- the person's own file: "Find it for me" on a few frames the page sends;
- the box marked on the setup page goes with the new video (link, upload, upload in pieces) and wins in the first
  render's plan, with no search;
- the video editor's Facecam split shape: picture, Find it for me, box marked by hand;
- the plan's ticks: no Facecam split or no drawing means no pop-up routes and no box kept;
- everything only for the person who asked.
Makes tiny test videos with ffmpeg (lavfi); no network."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-framing-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", GOOGLE_CLIENT_ID="",
                  GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="", SYNOFEX_CREDITS="", SYNOFEX_FACE_FETCH="0")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import ctx, db, editor, facecam, facetrack, jobs, media, peek, plans, profiles, server  # noqa: E402

db.init()
profiles.refresh = lambda *a, **k: None          # channel lookups would reach the internet
jobs._put = lambda *a, **k: None                  # nothing is really processed: only what the new video keeps
server._job_slots = lambda: None                  # many test videos "in progress" at once (the limits have their own tests)
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def signup(email):
    c = TestClient(server.app, base_url=BASE, follow_redirects=False)
    r = __import__("_signup").signup(c, {"email": email, "password": "test-pass-123", "name": "Sam Jones"}, ORIGIN)
    assert r.status_code == 200, r.text
    return c, r.json()["user"]


def video(path, size="640x360", secs=4):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc=size={size}:rate=10:duration={secs}",
                    "-f", "lavfi", "-i", f"sine=frequency=440:duration={secs}", "-shortest",
                    "-pix_fmt", "yuv420p", str(path)], check=True, timeout=120)
    return path


a, ua = signup("frame-ann@example.com")
b, ub = signup("frame-bob@example.com")
tmp = Path(tempfile.mkdtemp(prefix="pc-framing-src-"))
wide, tall = video(tmp / "wide.mp4"), video(tmp / "tall.mp4", "360x640")

# ---- a pasted link: a stand-in downloader gives a short piece of a test video
URL, TALL_URL, LIVE_URL, BAD_URL = ("https://www.youtube.com/watch?v=aaaaaaaaaaa", "https://www.youtube.com/watch?v=bbbbbbbbbbb",
                                    "https://www.youtube.com/watch?v=ccccccccccc", "https://www.youtube.com/watch?v=ddddddddddd")
for u, live in ((URL, False), (TALL_URL, False), (LIVE_URL, True), (BAD_URL, False)):
    media._PREVIEWS[u] = {"title": "Test match", "uploader": "Test", "duration": 600.0, "is_live": live, "thumb": ""}
fetched = []


def fake_section(url, out_dir, stem, start, end, height=720, max_minutes=None):
    fetched.append((url, start, end, height))
    if url == BAD_URL:
        raise RuntimeError("ERROR: Private video. Sign in if you've been granted access")
    out = Path(out_dir) / (stem + ".mp4")
    shutil.copy(tall if url == TALL_URL else wide, out)
    return out


media.download_section = fake_section
r = a.post("/api/setup/frame", json={"url": URL}, headers=ORIGIN)
check("a pasted link: one still picture (JPEG) before the video starts", (r.status_code, r.headers.get("content-type"), r.content[:2]),
      (200, "image/jpeg", b"\xff\xd8"))
check("...from a short piece about a third of the way in, at 720p at most",
      fetched and (fetched[0][1], fetched[0][2] - fetched[0][1], fetched[0][3]), (180.0, peek.SECONDS, 720))
r = a.post("/api/setup/frame", json={"url": URL}, headers=ORIGIN)
check("...opening it again reuses the piece (nothing fetched twice)", (r.status_code, len(fetched)), (200, 1))
check("...another person gets their own piece, never this one", peek.cached(ub["id"], URL), None)

facetrack.available = lambda: True
looked = []
jobs.look_for_webcam = lambda src, dur, w, h: looked.append((Path(src).name, w, h)) or [0.7, 0.05, 0.25, 0.25]
r = a.post("/api/setup/find-webcam", json={"url": URL}, headers=ORIGIN)
check("Find it for me looks in the link's piece and answers the box", (r.status_code, r.json().get("cam"), looked[-1]),
      (200, [0.7, 0.05, 0.25, 0.25], ("piece.mp4", 640, 360)))

r = a.post("/api/setup/frame", json={"url": LIVE_URL}, headers=ORIGIN)
check("a live stream: refused plainly", (r.status_code, "live stream" in r.json().get("detail", "")), (422, True))
r = a.post("/api/setup/frame", json={"url": BAD_URL}, headers=ORIGIN)
check("a private or refused video: a plain answer that offers the other ways",
      (r.status_code, "Upload a screenshot" in r.json().get("detail", ""), "Private" in r.json().get("detail", "")), (422, True, False))
check("...and the failed piece leaves nothing behind", [d for d in peek._root().iterdir() if not any(
    str(d) == str(v["dir"]) for v in peek._pieces.values())], [])
r = a.post("/api/setup/frame", json={"url": TALL_URL}, headers=ORIGIN)
check("a vertical video: refused with the usual plain words", (r.status_code, "already vertical" in r.json().get("detail", "")), (400, True))
check("only YouTube, Twitch, Kick or Bilibili links", a.post("/api/setup/frame", json={"url": "http://127.0.0.1/x"}, headers=ORIGIN).status_code, 400)

real_throttle = server._throttle
seen_keys = []
server._throttle = lambda key, *a_, **k: seen_keys.append(key) or real_throttle(key, *a_, **k)
a.post("/api/setup/frame", json={"url": URL}, headers=ORIGIN)
check("a piece already kept costs nothing against the limit", [k for k in seen_keys if k.startswith("peek:")], [])
for i in range(server.PEEK_LIMIT[0] + 1):
    u = f"https://www.youtube.com/watch?v=t{i:010d}"
    media._PREVIEWS[u] = {"title": "T", "uploader": "", "duration": 60.0, "is_live": False, "thumb": ""}
    last = b.post("/api/setup/frame", json={"url": u}, headers=ORIGIN)
check("fetching pieces of many links in a short time is throttled", last.status_code, 429)
server._throttle = real_throttle

# ---- the person's own file: Find it for me on a few frames the page sends
frames = []
for i in range(6):
    p = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(i * 0.5), "-i", str(wide), "-frames:v", "1", "-f", "image2",
                        "-c:v", "mjpeg", "pipe:1"], capture_output=True, check=True)
    frames.append(("frames", (f"f{i}.jpg", p.stdout, "image/jpeg")))
got = {}
facetrack._faces = lambda img: [{"x": 0.8, "y": 0.15, "size": 0.05}]
real_locate = facecam.locate
facecam.locate = lambda fr, faces: got.update(n=len(fr), shapes={f.shape for f in fr}) or [0.72, 0.04, 0.24, 0.26]
r = a.post("/api/setup/find-webcam-frames", files=frames, headers=ORIGIN)
check("own file: Find it for me looks in the frames the page sent", (r.status_code, r.json().get("cam"), got.get("n"), len(got.get("shapes", ()))),
      (200, [0.72, 0.04, 0.24, 0.26], 6, 1))
check("...too few frames are refused", a.post("/api/setup/find-webcam-frames", files=frames[:2], headers=ORIGIN).status_code, 400)
check("...and anything that isn't a picture", a.post("/api/setup/find-webcam-frames", files=[("frames", (f"x{i}.jpg", b"not a picture", "image/jpeg"))
                                                                                          for i in range(5)], headers=ORIGIN).status_code, 400)
facecam.locate = real_locate

# ---- the box marked on the setup page goes with the new video
BOX = {"cam": [0.74, 0.04, 0.24, 0.26], "game": [0.0, 0.0, 0.7, 1.0]}
r = a.post("/api/jobs", json={"url": URL, "options": {"layout": "split"}, "webcam": BOX}, headers=ORIGIN)
check("a link started with a marked box", r.status_code, 200)
job = jobs._jobs[r.json()["id"]]
check("...keeps it on the video as drawn by hand", job.get("webcam"), {**BOX, "how": "drawn"})
facecam.find = lambda *a_, **k: (_ for _ in ()).throw(AssertionError("looked for a webcam although one was marked"))
with ctx.as_user(ua["id"]):
    plan = facecam.choose(wide, 0, 3, 640, 360, jobs.facecam_for(job), None)
check("...and the first clip's render plan uses it, with no search", (plan["cam"], plan["game"], plan["how"]), (BOX["cam"], BOX["game"], "drawn"))
check("a box outside the picture is refused before anything starts",
      a.post("/api/jobs", json={"url": URL, "options": {}, "webcam": {"cam": [0.9, 0.9, 0.3, 0.3]}}, headers=ORIGIN).status_code, 400)
check("cancel the first link job before testing it again",
      a.post(f"/api/jobs/{job['id']}/cancel", headers=ORIGIN).status_code, 200)

with wide.open("rb") as fh:
    r = a.post("/api/upload", files={"file": ("match.mp4", fh, "video/mp4")},
               data={"options": json.dumps({"layout": "split"}), "webcam": json.dumps(BOX)}, headers=ORIGIN)
check("an uploaded file started with a marked box keeps it", (r.status_code, jobs._jobs[r.json()["id"]].get("webcam")),
      (200, {**BOX, "how": "drawn"}))
uploaded = r.json()["id"]
with wide.open("rb") as fh:
    r = a.post("/api/upload", files={"file": ("match.mp4", fh, "video/mp4")}, data={"webcam": "{nonsense"}, headers=ORIGIN)
check("...a broken box is refused before the file is kept", r.status_code, 400)
check("cancel the first upload before sending the same file in pieces",
      a.post(f"/api/jobs/{uploaded}/cancel", headers=ORIGIN).status_code, 200)
data = wide.read_bytes()
s = a.post("/api/upload/start", json={"name": "big.mp4", "size": len(data), "options": {"layout": "split"}, "webcam": BOX}, headers=ORIGIN).json()
for i in range(s["parts"]):
    a.put(f"/api/upload/{s['id']}/{i}", content=data[i * s["part"]:(i + 1) * s["part"]], headers=ORIGIN)
r = a.post(f"/api/upload/{s['id']}/finish", headers=ORIGIN)
check("a file sent in pieces keeps its marked box too", (r.status_code, jobs._jobs[r.json()["id"]].get("webcam")), (200, {**BOX, "how": "drawn"}))
check("...and a bad box is refused when the upload starts, not after the whole file",
      a.post("/api/upload/start", json={"name": "big.mp4", "size": 1000, "webcam": {"cam": [2, 2, 1, 1]}}, headers=ORIGIN).status_code, 400)

# ---- the video editor's Facecam split shape
with ctx.as_user(ua["id"]):
    proj = editor.create(ua["id"], {"type": "file", "name": "m.mp4"}, title="m", file="source.mp4")
pid = proj["id"]
shutil.copy(wide, editor.folder(ua["id"], pid) / "source.mp4")
editor.update(ua["id"], pid, lambda x: x.update(width=640, height=360, duration=4.0, status="ready", file="source.mp4"))
r = a.get(f"/api/editor/{pid}/frame")
check("video editor: a still picture of the project's video", (r.status_code, r.content[:2]), (200, b"\xff\xd8"))
check("...not for anyone else", b.get(f"/api/editor/{pid}/frame").status_code, 404)
check("...Find it for me looks in it", a.post(f"/api/editor/{pid}/find-webcam", headers=ORIGIN).json().get("cam"), [0.7, 0.05, 0.25, 0.25])
r = a.put(f"/api/editor/{pid}/webcam", json=BOX, headers=ORIGIN)
check("...a marked box is kept on the project and used by the split", (r.status_code, r.json().get("webcam"), editor.split_boxes(
    {**editor.load(ua["id"], pid), "edit": {**editor.load(ua["id"], pid)["edit"], "crop": {"aspect": "split"}}}) is not None),
      (200, {**BOX, "how": "drawn"}, True))
check("...another person can't mark it", b.put(f"/api/editor/{pid}/webcam", json=BOX, headers=ORIGIN).status_code, 404)

# ---- a streamer with a linked channel and nothing made yet: the picture comes from their newest stream by itself
CH, NEWEST = "https://www.youtube.com/@framechan", "https://www.youtube.com/watch?v=eeeeeeeeeee"
media._PREVIEWS[NEWEST] = {"title": "Old stream", "uploader": "Test", "duration": 600.0, "is_live": False, "thumb": ""}
asked = []
media.newest_video = lambda ch: asked.append(ch) or (NEWEST if ch == CH else "")
r = a.post("/api/creators", json={"name": "Frame Chan", "channel": CH}, headers=ORIGIN)
cid = r.json()["id"]
r = a.get(f"/api/creators/{cid}/frame")
check("a linked channel, no video made here yet: the picture comes from their newest stream",
      (r.status_code, r.headers.get("content-type"), asked[-1:], fetched[-1][0]), (200, "image/jpeg", [CH], NEWEST))
r = a.post(f"/api/creators/{cid}/find-webcam", headers=ORIGIN)
check("...and Find it for me looks in that stream too", (r.status_code, r.json().get("cam")), (200, [0.7, 0.05, 0.25, 0.25]))
r = a.post("/api/creators", json={"name": "No Chan"}, headers=ORIGIN)
r = a.get(f"/api/creators/{r.json()['id']}/frame")
check("...no channel and nothing made: the usual plain answer", (r.status_code, "Upload a screenshot" in r.json().get("detail", "")), (404, True))
check("...another person can't get a picture of this streamer", b.get(f"/api/creators/{cid}/frame").status_code, 404)

print("ALL PASSED" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
