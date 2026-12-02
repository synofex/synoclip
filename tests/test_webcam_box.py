"""Drawing the webcam box by hand for the Facecam split: a still picture of the streamer's newest wide video (JPEG,
owner only), "Find it for me", saving the box on the streamer and on one video, the drawn box winning in the render
plan over a found one and over the streamer's own, the video's split clips made again, and anyone else refused.
Makes one tiny test video with ffmpeg; no network."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-webcam-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", GOOGLE_CLIENT_ID="",
                  GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="", SYNOFEX_CREDITS="", SYNOFEX_FACE_FETCH="0")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import ctx, db, facecam, facetrack, jobs, profiles, server  # noqa: E402

db.init()
profiles.refresh = lambda *a, **k: None          # channel lookups would reach the internet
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


a, ua = signup("cam-ann@example.com")
b, ub = signup("cam-bob@example.com")
cid = a.post("/api/creators", json={"name": "Sample stream"}, headers=ORIGIN).json()["id"]

# ---- no video yet: no picture, and the page offers a screenshot upload instead
r = a.get(f"/api/creators/{cid}/frame")
check("no wide video yet: no picture (the page then asks for a screenshot)", r.status_code, 404)

# ---- one wide test video for this streamer
src = Path(tempfile.mkdtemp(prefix="pc-webcam-src-")) / "wide.mp4"
subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=10:duration=4",
                "-pix_fmt", "yuv420p", str(src)], check=True, timeout=120)
with ctx.as_user(ua["id"]):
    job = jobs.create({"type": "file", "name": "Sample match"}, {"layout": "split"}, enqueue=False, creator=cid)
with jobs._lock:
    job.update(source_path=str(src), width=640, height=360, duration=4.0, status="done", progress=1.0,
               clips=[{"id": "c1", "start": 0.0, "end": 3.5, "layout": "blur", "status": "done", "score": 80,
                       "layout_note": "No steady webcam was found in this video, so this clip uses Soft fill instead of Facecam split."},
                      {"id": "c2", "start": 0.0, "end": 3.5, "layout": "crop", "status": "done", "score": 70}])
jobs.save(job)

r = a.get(f"/api/creators/{cid}/frame")
check("the streamer's still picture is a JPEG", (r.status_code, r.headers.get("content-type"), r.content[:2]),
      (200, "image/jpeg", b"\xff\xd8"))
check("...kept only a short while, and only in the person's own browser", r.headers.get("cache-control", ""),
      lambda v: "private" in v and "max-age" in v)
check("another person can't see it", b.get(f"/api/creators/{cid}/frame").status_code, 404)
check("the video's own still picture is a JPEG too", a.get(f"/api/jobs/{job['id']}/frame").content[:2], b"\xff\xd8")
check("...and another person can't see that either", b.get(f"/api/jobs/{job['id']}/frame").status_code, 404)

# ---- "Find it for me" (the face finder itself is covered in tests/test_facecam.py)
facetrack.available = lambda: True
jobs.look_for_webcam = lambda src_, dur, w, h: [0.7, 0.05, 0.25, 0.25]
r = a.post(f"/api/creators/{cid}/find-webcam", headers=ORIGIN)
check("Find it for me answers the box it found, without saving it", (r.status_code, r.json().get("cam")), (200, [0.7, 0.05, 0.25, 0.25]))
check("...and nothing was saved on the streamer", a.get("/api/creators").json() and
      next(x for x in a.get("/api/creators").json() if x["id"] == cid).get("facecam_cam"), None)
check("another person can't search in it", b.post(f"/api/creators/{cid}/find-webcam", headers=ORIGIN).status_code, 404)

# ---- saving the drawn box on the streamer (the existing settings route)
r = a.put(f"/api/creators/{cid}", json={"facecam_cam": [0.02, 0.6, 0.22, 0.3], "facecam_game": [0.3, 0.0, 0.5, 1.0]}, headers=ORIGIN)
check("a drawn box is saved on the streamer as shares of the frame",
      (r.status_code, r.json().get("facecam_cam"), r.json().get("facecam_game")), (200, [0.02, 0.6, 0.22, 0.3], [0.3, 0.0, 0.5, 1.0]))
check("Clear removes it again", a.put(f"/api/creators/{cid}", json={"facecam_cam": None, "facecam_game": None},
                                      headers=ORIGIN).json().get("facecam_cam"), None)
a.put(f"/api/creators/{cid}", json={"facecam_cam": [0.02, 0.6, 0.22, 0.3]}, headers=ORIGIN)
check("another person can't change it", b.put(f"/api/creators/{cid}", json={"facecam_cam": [0, 0, 0.2, 0.2]},
                                               headers=ORIGIN).status_code, 404)

# ---- the render plan: the streamer's saved box wins over a found one, no search
facecam.find = lambda *a_, **k: (_ for _ in ()).throw(AssertionError("looked for a webcam although one was drawn"))
found = {"cam": [0.5, 0.5, 0.2, 0.2], "how": "found"}
with ctx.as_user(ua["id"]):
    plan = facecam.choose(src, 0, 3, 640, 360, jobs.facecam_for(job), found)
check("the streamer's saved box wins over a found one", (plan["cam"], plan["how"]), ([0.02, 0.6, 0.22, 0.3], "saved"))

# ---- a box drawn on one video
calls = []
real_render = jobs.request_render
jobs.request_render = lambda jid, c_id, changes: calls.append((c_id, changes))
r = a.put(f"/api/jobs/{job['id']}/webcam", json={"cam": [0.74, 0.04, 0.24, 0.26]}, headers=ORIGIN)
check("a box drawn on one video is saved on it", (r.status_code, r.json().get("webcam")),
      (200, {"cam": [0.74, 0.04, 0.24, 0.26], "game": None, "how": "drawn"}))
check("...and its Facecam split clips are made again with it (the one that fell back to Soft fill too), others left alone",
      (r.json().get("remade"), calls), (1, [("c1", {"layout": "split"})]))
with ctx.as_user(ua["id"]):
    fc = jobs.facecam_for(job)
    plan = facecam.choose(src, 0, 3, 640, 360, fc, found)
check("the drawn box wins in the render plan over a found one and over the streamer's own", (plan["cam"], plan["how"]),
      ([0.74, 0.04, 0.24, 0.26], "drawn"))
check("...and the editor's live preview uses it", a.get(f"/api/jobs/{job['id']}/clips/c1/editor").json().get("split") is not None, True)
check("a box off the picture is refused", a.put(f"/api/jobs/{job['id']}/webcam", json={"cam": [0.9, 0.9, 0.3, 0.3]},
                                                headers=ORIGIN).status_code, 400)
check("another person can't draw on this video", b.put(f"/api/jobs/{job['id']}/webcam", json={"cam": [0.1, 0.1, 0.2, 0.2]},
                                                        headers=ORIGIN).status_code, 404)
check("...nor search in it", b.post(f"/api/jobs/{job['id']}/find-webcam", headers=ORIGIN).status_code, 404)
check("...and the box is unchanged", jobs._jobs[job["id"]]["webcam"]["cam"], [0.74, 0.04, 0.24, 0.26])
calls.clear()
r = a.put(f"/api/jobs/{job['id']}/webcam", json={"cam": None, "remake": False}, headers=ORIGIN)
check("clearing forgets it (looked for again next time), and nothing is re-made when asked not to",
      (r.json().get("webcam"), "webcam" in jobs._jobs[job["id"]], calls), (None, False, []))
with ctx.as_user(ua["id"]):
    check("after clearing, the streamer's box is used again", jobs.facecam_for(job).get("cam"), [0.02, 0.6, 0.22, 0.3])
jobs.request_render = real_render

with jobs._lock:
    job.update(width=360, height=640)
check("a vertical video can't get a webcam box", a.put(f"/api/jobs/{job['id']}/webcam", json={"cam": [0.1, 0.1, 0.2, 0.2]},
                                                       headers=ORIGIN).status_code, 400)

print("ALL PASSED" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
