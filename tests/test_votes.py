"""Thumbs up / down on clips: one vote per person per clip, reasons with a thumbs down, and what admins see.

Runs on its own data folder; nothing outside this machine is called."""
import os
import sys
import tempfile

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-votes-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import admin as admins, ctx, db, jobs, server  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
O = {"Origin": BASE}


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def signup(email):
    c = TestClient(server.app, base_url=BASE, follow_redirects=False)
    r = __import__("_signup").signup(c, {"email": email, "password": "test-pass-123", "name": email.split("@")[0]}, O)
    assert r.status_code == 200, r.text
    return c, r.json()["user"]["id"]


boss, ub = signup("boss@example.com")
admins.set_admin("boss@example.com", True)
ann, ua = signup("ann@example.com")
eve, ue = signup("eve@example.com")

with ctx.as_user(ua):
    job = jobs.create({"type": "file", "path": "", "name": "Ann stream.mp4"}, {}, enqueue=False)
    job.update(status="done", title="Ann stream", duration=60,
               clips=[{"id": "c1", "status": "done", "file": "c1.mp4", "title": "Big moment", "score": 91, "start": 1.0, "end": 31.0},
                      {"id": "c2", "status": "done", "file": "c2.mp4", "title": "Slow part", "score": 72, "start": 31.0, "end": 60.0}])
    jobs.save(job)
jid = job["id"]
vote = lambda who, cid, body, j=jid: who.put(f"/api/jobs/{j}/clips/{cid}/vote", json=body, headers=O)

r = ann.get("/api/votes").json()
check("no votes at the start, and the reasons to choose from", (r["votes"], "captions" in r["reasons"], len(r["reasons"])), ({}, True, 10))
check("thumbs up", vote(ann, "c1", {"vote": 1}).json(), {"vote": 1, "reasons": [], "note": ""})
check("...reasons sent with a thumbs up are dropped", vote(ann, "c1", {"vote": 1, "reasons": ["boring"], "note": "x"}).json(), {"vote": 1, "reasons": [], "note": ""})
r = vote(ann, "c2", {"vote": -1, "reasons": ["boring", "late", "made-up", "late"], "note": "  starts in the middle  "}).json()
check("thumbs down with reasons and a note (unknown and repeated reasons dropped)", r, {"vote": -1, "reasons": ["boring", "late"], "note": "starts in the middle"})
mine = ann.get("/api/votes").json()["votes"]
check("my votes come back by clip", (mine[f"{jid}:c1"]["vote"], mine[f"{jid}:c2"]["reasons"]), (1, ["boring", "late"]))
check("changing the vote replaces it", vote(ann, "c1", {"vote": -1, "reasons": ["sync"]}).json()["reasons"], ["sync"])
with db.engine.connect() as c:
    n = len(c.execute(db.clip_votes.select().where(db.clip_votes.c.user_id == ua)).all())
check("...still one row per clip", n, 2)
check("taking a vote back", vote(ann, "c1", {"vote": 0}).json()["vote"], 0)
check("...it is gone", f"{jid}:c1" in ann.get("/api/votes").json()["votes"], False)

for body in ({"vote": 2}, {"vote": "1"}, {"vote": True}, {}, {"vote": None}):
    check(f"a vote that is not 1, -1 or 0 is refused: {body}", vote(ann, "c1", body).status_code, 400)
check("a clip that does not exist", vote(ann, "nope", {"vote": 1}).status_code, 404)
check("another user cannot vote on Ann's clip", vote(eve, "c2", {"vote": 1}).status_code, 404)
check("...and sees none of her votes", eve.get("/api/votes").json()["votes"], {})
check("a very long note is cut", len(vote(ann, "c2", {"vote": -1, "reasons": ["other"], "note": "x" * 5000}).json()["note"]), 1000)
vote(ann, "c1", {"vote": 1})

from studio import account  # noqa: E402
account.delete_account(ua)
with db.engine.connect() as c:
    left = len(c.execute(db.clip_votes.select()).all())
check("deleting the account removes its votes", left, 0)

from studio import brain  # noqa: E402
check("speech that was not understood is never a heading or a title",
      [brain._gibberish(t) for t in ("I I I I I", "I i i i i i i i i", "WAIT FOR IT", "Abhi jo hai dost", "ha ha", "")],
      [True, True, False, False, False, False])
print("ALL PASSED" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
