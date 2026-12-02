"""Finished clips listed on the Video editor and Dubbing pages, and opened there as projects.

A clip becomes a project made from its own stretch of the original video (no burnt-in captions) when the original is
still there, else from the finished clip. Asking twice gives the same project. Needs ffmpeg; skipped without it.
Runs on its own data folder; nothing outside this machine is called."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
    print("ffmpeg is not installed here: skipped"); print("ALL PASSED"); sys.exit(0)

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-clipproj-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", SYNOFEX_CREDITS="", SYNOFEX_ENCODER="cpu")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import ctx, db, editor, jobs, server  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
O = {"Origin": BASE}
begun = []
editor.begin = lambda uid, pid: begun.append(pid)          # no fetching or speech-to-text in this test


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def signup(email):
    c = TestClient(server.app, base_url=BASE, follow_redirects=False)
    r = __import__("_signup").signup(c, {"email": email, "password": "test-pass-123", "name": email.split("@")[0]}, O)
    assert r.status_code == 200, r.text
    return c, r.json()["user"]["id"]


def make_video(path: Path, seconds):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc=size=320x180:rate=15:duration={seconds}",
                    "-f", "lavfi", "-i", f"sine=duration={seconds}", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    "-shortest", str(path)], check=True, timeout=120)


def seconds(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
                         capture_output=True, text=True).stdout
    return float(json.loads(out)["format"]["duration"])


ann, ua = signup("ann@example.com")
eve, ue = signup("eve@example.com")

with ctx.as_user(ua):
    job = jobs.create({"type": "file", "path": "", "name": "Ann stream.mp4"}, {}, enqueue=False)
    d = Path(job["dir"])
    (d / "clips").mkdir(exist_ok=True)
    make_video(d / "source.mp4", 20)
    make_video(d / "clips" / "c1.mp4", 6)
    make_video(d / "clips" / "c2.mp4", 3)
    job.update(status="done", title="Ann stream", duration=20, source_path=str(d / "source.mp4"), width=320, height=180,
               clips=[{"id": "c1", "status": "done", "file": "c1.mp4", "cover": "c1.jpg", "title": "Big moment", "score": 91, "start": 4.0, "end": 10.0},
                      {"id": "c2", "status": "done", "file": "c2.mp4", "title": "Reel", "kind": "reel", "start": 0, "end": 3.0},
                      {"id": "c3", "status": "rendering", "file": "c3.mp4", "title": "Not ready", "start": 1.0, "end": 5.0},
                      {"id": "c4", "status": "done", "file": "..\\\\..\\\\..\\\\synofex.db", "title": "Planted path", "start": 0, "end": 2}])
    jobs.save(job)
jid = job["id"]

r = ann.get("/api/clips").json()
got = {c["clip"]: c for c in r["clips"]}
check("the list has the finished clips only", sorted(got), ["c1", "c2", "c4"])
check("...with title, length, score and cover", (got["c1"]["title"], got["c1"]["length"], got["c1"]["score"], got["c1"]["cover"].startswith(f"/media/{jid}/c1.jpg")), ("Big moment", 6.0, 91, True))
check("...no server paths in it", "source_path" in json.dumps(r) or str(d) in json.dumps(r), False)
check("another user's list is empty", eve.get("/api/clips").json()["clips"], [])

r = ann.post("/api/editor/from-clip", json={"job": jid, "clip": "c1"}, headers=O)
check("a clip opens as a project", r.status_code, 200)
p1 = r.json()
pid = p1["project"]["id"]
src = editor.folder(ua, pid) / "source.mp4"
check("...made from the clip's own 6 seconds of the original", (p1["clean"], abs(seconds(src) - 6.0) < 0.5), (True, True))
check("...and it starts by itself", begun, [pid])
check("...the browser is not told where files are", "file" in p1["project"] or "user" in p1["project"], False)
r2 = ann.post("/api/editor/from-clip", json={"job": jid, "clip": "c1"}, headers=O).json()
check("asking again gives the same project, not a second one", (r2["project"]["id"], r2["existing"], len(begun)), (pid, True, 1))
check("the list now points at the project", {c["clip"]: c["project"] for c in ann.get("/api/clips").json()["clips"]}["c1"], pid)

r = ann.post("/api/editor/from-clip", json={"job": jid, "clip": "c2"}, headers=O).json()
check("a highlight reel opens from its finished file", (r["clean"], abs(seconds(editor.folder(ua, r["project"]["id"]) / "source.mp4") - 3.0) < 0.5), (False, True))
check("a clip still being made is refused", ann.post("/api/editor/from-clip", json={"job": jid, "clip": "c3"}, headers=O).status_code, 409)
check("a clip whose file name points outside its folder is refused", ann.post("/api/editor/from-clip", json={"job": jid, "clip": "c4"}, headers=O).status_code, 404)
check("an unknown clip", ann.post("/api/editor/from-clip", json={"job": jid, "clip": "nope"}, headers=O).status_code, 404)
check("another user cannot open Ann's clip", eve.post("/api/editor/from-clip", json={"job": jid, "clip": "c1"}, headers=O).status_code, 404)
check("...and got no project", editor.mine(ue), [])


print("ALL PASSED" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
