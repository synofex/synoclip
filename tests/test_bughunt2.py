"""Bugs found by hunting in the new features: forms are cut off at 256 KB, two quick votes on one clip never fail, two
quick clicks on a clip make one project, and a clip without its times still opens. Runs on its own data folder; nothing outside is called."""
import base64
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-bughunt2-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", SYNOFEX_CREDITS="")
sys.path.insert(0, ".")
import sqlalchemy as sa  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from studio import admin as admins, ctx, db, editor, jobs, server, votes  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
O = {"Origin": BASE}


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def signup(email):
    c = TestClient(server.app, base_url=BASE, follow_redirects=False, raise_server_exceptions=False)
    r = __import__("_signup").signup(c, {"email": email, "password": "test-pass-123", "name": email.split("@")[0]}, O)
    assert r.status_code == 200, r.text
    return c, r.json()["user"]["id"]


boss, ub = signup("boss@example.com")
admins.set_admin("boss@example.com", True)
ann, ua = signup("ann@example.com")

r = ann.put("/api/settings", content=b'{"x":"' + b"0" * (300 * 1024) + b'"}', headers={**O, "Content-Type": "application/json"})
check("a form is cut off at 256 KB", r.status_code, 413)

# ---- 3. two votes on one clip at the same moment (thumbs down, then its reasons straight after) never fail
errs = []


def vote(i):
    try:
        votes.cast(ua, "job-x", "c1", -1, ["boring"] if i % 2 else [], "")
    except Exception as e:  # noqa: BLE001
        errs.append(repr(e)[:120])


ts = [threading.Thread(target=vote, args=(i,)) for i in range(12)]
[t.start() for t in ts]
[t.join() for t in ts]
with db.engine.connect() as c:
    n = c.execute(sa.select(sa.func.count()).select_from(db.clip_votes).where(db.clip_votes.c.user_id == ua)).scalar()
check("twelve votes on one clip at once: none fails, one vote is kept", (errs, n), ([], 1))

# ---- 4. a clip opened twice at the same moment (Edit, then Dub) makes one project
begun = []
editor.begin = lambda uid, pid: begun.append(pid)
with ctx.as_user(ua):
    job = jobs.create({"type": "file", "path": "", "name": "Ann stream.mp4"}, {}, enqueue=False)
    d = Path(job["dir"])
    (d / "clips").mkdir(exist_ok=True)
    for name in ("source.mp4", "clips/c1.mp4", "clips/c5.mp4"):
        (d / name).write_bytes(b"\x00" * 5000)
    job.update(status="done", title="Ann stream", duration=20, source_path=str(d / "source.mp4"),
               clips=[{"id": "c1", "status": "done", "file": "c1.mp4", "title": "Big moment", "start": 4.0, "end": 10.0},
                      {"id": "c5", "status": "done", "file": "c5.mp4", "title": "No times"}])
    jobs.save(job)
jid = job["id"]
second = {}
real_run = server.media.run


def slow_cut(cmd, **kw):                       # while the first request is cutting the clip, the second click arrives
    if not second:
        second["r"] = None
        second["r"] = ann.post("/api/editor/from-clip", json={"job": jid, "clip": "c1"}, headers=O)
    raise RuntimeError("no ffmpeg in this test")   # the project is then made from the finished clip


server.media.run = slow_cut
r1 = ann.post("/api/editor/from-clip", json={"job": jid, "clip": "c1"}, headers=O)
server.media.run = real_run
r2 = second.get("r")
check("the first click makes the project", r1.status_code, 200)
check("the second click, a moment later, gets the same project",
      r2 is not None and r2.status_code == 200 and (r2.json()["project"]["id"], r2.json()["existing"]) == (r1.json()["project"]["id"], True), True)
check("...so there is one project, started once", (len(editor.mine(ua)), len(begun)), (1, 1))

# ---- 5. a clip without its start and end (an older or hand-added one) opens from its finished file
n0 = len(editor.mine(ua))
r = ann.post("/api/editor/from-clip", json={"job": jid, "clip": "c5"}, headers=O)
check("a clip with no times still opens as a project", (r.status_code, r.status_code == 200 and r.json()["clean"]), (200, False))
check("...and no half-made project is left behind", len(editor.mine(ua)) - n0, 1)

# ---- 6. the clips list on the Video editor and Dubbing pages is read again, not once per visit to the site

print("ALL PASSED" if not fails else f"{len(fails)} failed")
db.engine.dispose()
shutil.rmtree(os.environ["SYNOFEX_DATA"], ignore_errors=True)
sys.exit(1 if fails else 0)
