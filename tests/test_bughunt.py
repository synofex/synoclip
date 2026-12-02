"""Bugs found by hunting: posts never posted twice or given up early, the clip card shows a waiting post, reconnects
wake every account they bring back, a published Facebook reel is never sent again, and an announced stream is still
recorded after a restart. The platforms are replaced by stand-ins, so nothing leaves this machine."""
import json, os, sys, tempfile, time
os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-bughunt-")
os.environ.update(DATABASE_URL="", SYNOFEX_PUBLIC_URL="https://clips.example.com",                   SYNOFEX_AI_KEY="")
sys.path.insert(0, ".")
from pathlib import Path
import httpx
from post_fixture import send_reviewed_fixture
from studio import accounts, auth, config, ctx, db, jobs, live, posting
db.init()
REAL_FB_UPLOAD = accounts.facebook_upload
fails = []
def check(n, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}")); ok or fails.append(n)

alice, _ = auth._create("alice@example.com", "alice", password_hash="x")
bob, _ = auth._create("bob@example.com", "bob", password_hash="x")
JOB = {alice.id: "job-hunt0001", bob.id: "job-hunt0002"}
for u in (alice, bob):
    accounts._put({"id": "fb_555", "platform": "facebook", "name": "Shared Page", "page_id": "555", "token": "EAA-page-" + u.id,
                   "token_time": time.time(), "owner": u.id, "app": "server", "added": time.time()})
    jd = config.user_dir(u.id) / "jobs" / JOB[u.id]
    (jd / "clips").mkdir(parents=True)
    (jd / "job.json").write_text(json.dumps({"id": JOB[u.id], "user": u.id, "dir": str(jd), "status": "done", "creator": None,
                                             "created": time.time(), "options": {}, "source": {"type": "file"},
                                             "clips": [{"id": "c1", "status": "done", "file": "c1.mp4", "title": "A clip"}]}), encoding="utf-8")
    (jd / "clips" / "c1.mp4").write_bytes(b"\x00" * 1000)
    jobs.load_user(u.id)

def upload_raising(err):
    def boom(*x, **k):
        raise err
    accounts.facebook_upload = boom

def fresh_post(uid=alice.id):
    with ctx.as_user(uid):
        posting._posts[:] = [p for p in posting._posts if p["user"] != uid]
        job = jobs.get(JOB[uid])
        return posting.enqueue(job, job["clips"][0], ["fb_555"], now=True)[0]

def run(p, uid=alice.id):
    p["status"] = "posting"
    with ctx.as_user(uid):
        send_reviewed_fixture(p)

# ---- 1. a cancelled (or failed) post retried after the clip was posted again to the same account: posted twice
p1 = fresh_post()
with ctx.as_user(alice.id):
    posting.cancel(p1["id"])
    job = jobs.get("job-hunt0001")
    p2 = posting.enqueue(job, job["clips"][0], ["fb_555"], now=True)[0]
    p2.update(status="posted", posted_at=time.time(), url="https://www.facebook.com/reel/1")
    try:
        posting.retry(p1["id"])
        got = p1["status"]
    except ValueError as e:
        got = "refused: " + str(e)
check("retrying a cancelled post whose clip was posted to that account since is refused (no double post)",
      got.startswith("refused") and p1["status"] == "cancelled", True)
p2["status"] = "failed"
with ctx.as_user(alice.id):
    posting.retry(p1["id"])
check("...but with nothing else posted or waiting it is retried as before", p1["status"], "scheduled")

# ---- 2. the clip card shows a waiting post as waiting (its pill reads p.waiting / p.needs_action)
upload_raising(ValueError("Publishing on Facebook: (#200) Requires pages_manage_posts permission to manage the object"))
p = fresh_post()
run(p)
with ctx.as_user(alice.id):
    card = jobs.get("job-hunt0001")["clips"][0]["posts"][p["id"]]
check("a post waiting for a fix is shown as waiting on the clip card", (card.get("waiting"), card.get("needs_action")), (True, True))

# ---- 3. the owner's rule: a refused post is tried 3 times in all, 24 hours apart, then fails with its reason
check("after its first refusal it waits 24 hours for try 2", (p["status"], p["tries"], 23 * 3600 < p["due_at"] - time.time() <= 24 * 3600 + 60),
      ("scheduled", 1, True))
run(p)
check("...after the second, 24 hours more for the last try", (p["status"], p["tries"]), ("scheduled", 2))
run(p)
check("...after the third it is failed, the reason kept for the clip card", (p["status"], p["tries"], bool(p.get("error") or p.get("problem"))),
      ("failed", 3, True))

# ---- 4. waking an account only wakes its owner's posts (two people can connect the same Page)
upload_raising(ValueError("Publishing on Facebook: (#200) Requires pages_manage_posts permission to manage the object"))
pa, pb = fresh_post(alice.id), fresh_post(bob.id)
run(pa, alice.id); run(pb, bob.id)
due_b = pb["due_at"]
accounts.save_test(accounts.get("fb_555", uid=alice.id), {"ok": True, "at": time.time()})
check("Alice's Test connection passing wakes Alice's waiting post", pa["due_at"] - time.time() <= 31, True)
check("...but not Bob's post on the same Page with his own (still broken) sign-in", pb["due_at"], due_b)

# ---- 5. a reconnect wakes every account it brings back, not only the first one (which is the one tested)
for pid in ("601", "602"):
    accounts._put({"id": f"fb_{pid}", "platform": "facebook", "name": f"Page {pid}", "page_id": pid, "token": "old",
                   "token_time": 0, "owner": alice.id, "app": "server", "app_id": "app1", "added": 0})
with ctx.as_user(alice.id):
    posting._posts[:] = [x for x in posting._posts if x["user"] != alice.id]
    job = jobs.get("job-hunt0001")
    waits = posting.enqueue(job, job["clips"][0], ["fb_601", "fb_602"], now=True)
for w in waits:
    w.update(waiting=True, needs_action=True, due_at=time.time() + 6 * 3600)
def fake_finish(code, keys, app):
    first = None
    for pid in ("601", "602"):
        acc = {"id": f"fb_{pid}", "platform": "facebook", "name": f"Page {pid}", "page_id": pid, "token": "new",
               "token_time": time.time(), "added": time.time(), **app}
        accounts._put(acc)
        first = first or acc
    return first
accounts._facebook_finish = fake_finish
accounts.keys_for = lambda uid, pf, which: ("app1", "secret1")
with ctx.as_user(alice.id):
    st = accounts._new_state("facebook", "server", "app1")
    accounts.connect_finish("facebook", "code", st)
check("connecting two Pages again tries the waiting posts of both within a minute",
      [w["due_at"] - time.time() <= 31 for w in waits], [True, True])

# ---- 6. a Facebook reel already published is never sent again because checking it was slow or the line dropped
class R:
    def __init__(self, code, data):
        self.status_code, self._d, self.text, self.headers = code, data, json.dumps(data), {}
    def json(self):
        return self._d
real_get, real_post, real_steps = httpx.get, httpx.post, accounts._wait_steps
mode = {}
def fb_post(url, data=None, **kw):
    if (data or {}).get("upload_phase") == "start":
        return R(200, {"video_id": "v9", "upload_url": "https://rupload.facebook.com/video-upload/v9"})
    return R(200, {"success": True})
def fb_get(url, params=None, **kw):
    if url.endswith("/v9") and (params or {}).get("fields") == "status":
        if mode["m"] == "drop":
            raise httpx.ConnectError("connection reset")
        return R(200, {"status": {"video_status": "processing", "processing_phase": {"status": "in_progress"}}})
    if url.endswith("/v9"):
        return R(200, {"permalink_url": "/reel/v9"})
    return R(404, {"error": {"message": "not in the stand-in"}})
httpx.get, httpx.post = fb_get, fb_post
accounts.facebook_upload = REAL_FB_UPLOAD
accounts._wait_steps = lambda total=900: iter([0, 0, 0])
clipf = Path(tempfile.mkdtemp()) / "c.mp4"; clipf.write_bytes(b"x" * 100)
acc = {"id": "fb_9", "platform": "facebook", "page_id": "9", "token": "EAA-page-9-token", "name": "P"}
for m in ("slow", "drop"):
    mode["m"] = m
    try:
        got = accounts.facebook_upload(acc, clipf, "caption")
    except Exception as e:  # noqa: BLE001
        got = ("raised", str(e)[:100])
    check(f"a published reel whose status check is {'slow' if m == 'slow' else 'cut off'} counts as posted, not retried",
          got, ("v9", "https://www.facebook.com/reel/v9"))
def fb_get_err(url, params=None, **kw):
    return R(200, {"status": {"video_status": "error", "processing_phase": {"status": "error", "error": {"message": "bad file"}}}})
httpx.get = fb_get_err
try:
    accounts.facebook_upload(acc, clipf, "caption"); got = "posted"
except RuntimeError as e:
    got = str(e)
check("...while a reel Facebook rejects is still a failure", "rejected" in got, True)
httpx.get, httpx.post, accounts._wait_steps = real_get, real_post, real_steps

# ---- 7. an announced stream being waited for when the server restarted is waited for again
started = []
live.resolve = lambda url: (_ for _ in ()).throw(live.NotLive("@chan: This live event will begin in a few moments."))
live.start_session = lambda c, url: started.append(url)
live.creators.get = lambda cid: {"id": cid, "name": "S"}
live.active_for = lambda cid: False
live.creators.log = lambda *a, **k: None
live.time.sleep = lambda s: None
live._resume_recordings([(alice.id, "cr1", "https://www.youtube.com/@chan/live")])
check("after a restart, a recording waiting for an announced stream starts waiting again", len(started), 1)
started.clear()
live.resolve = lambda url: (_ for _ in ()).throw(live.NotLive("@chan: The channel is not currently live"))
live._resume_recordings([(alice.id, "cr1", "https://www.youtube.com/@chan/live")])
check("...while a stream that ended meanwhile is not recorded again", started, [])

print("ALL PASSED" if not fails else f"{len(fails)} failed")
import shutil; db.engine.dispose(); shutil.rmtree(os.environ["SYNOFEX_DATA"], ignore_errors=True)
sys.exit(1 if fails else 0)
