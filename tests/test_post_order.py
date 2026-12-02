"""Auto-posting for any video (studio/posting.py): a video's own posting choices (setup page) or its streamer's; best
clips first (an uploaded or linked video waits until all its clips are made, then posts the best first, spaced by the
gap and the daily limit; a live stream re-orders its waiting posts as clips arrive); the minimum score; "Publish now"
is never moved; a video that fails still releases what waited. Nothing is really posted: no platform is called."""
import os
import sys
import tempfile
import time

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-postorder-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import accounts, creators, ctx, db, jobs, plans, posting, recipe, server  # noqa: E402

db.init()
fails = []
BASE, O = "http://127.0.0.1:8765", {"Origin": "http://127.0.0.1:8765"}


def check(n, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}"))
    ok or fails.append(n)


cl = TestClient(server.app, base_url=BASE, follow_redirects=False)
r = __import__("_signup").signup(cl, {"email": "ann@example.com", "password": "test-pass-123", "name": "Ann"}, O)
uid = r.json()["user"]["id"]
ACC = {"a1": {"id": "a1", "name": "Ann YT", "platform": "youtube"}, "a2": {"id": "a2", "name": "@ann", "platform": "instagram"}}
accounts.get = lambda aid, uid=None: ACC.get(aid)
plans.limits_for = (lambda real: (lambda u: dict(real(u), auto_publish=True)))(plans.limits_for)
posting._save = lambda: None                    # nothing written to the shared posts file
posting._mirror = lambda p: None

check("a video's own posting choices are checked",
      jobs.clean_post({"autopost": True, "accounts": ["a1", 5], "post_order": "odd", "post_min_score": 500, "post_gap_min": "1", "daily_cap": "x"}),
      {"autopost": True, "accounts": ["a1"], "post_order": "made", "post_min_score": 100, "post_gap_min": 5, "daily_cap": 6})


def video(kind="file", post=None, creator=""):
    with ctx.as_user(uid):
        j = jobs.create({"type": "file", "path": "", "name": "Long video.mp4"}, {}, enqueue=False)
        j.update(status="running", kind=kind, creator=creator, clips=[])
        if post is not None:
            j["options"]["post"] = jobs.clean_post(post)
        jobs.save(j)
    return j


def ready(j, cid, score, **fields):
    c = {"id": cid, "status": "done", "score": score, "title": cid, **fields}
    j["clips"].append(c)
    with ctx.as_user(uid):
        posting.on_clip_ready(j, c)


def posts(j):
    with ctx.as_user(uid):
        return sorted((p for p in posting._mine() if p["job"] == j["id"] and p["status"] == "scheduled"), key=lambda p: (p["account"], p["due_at"]))


# ---- a long uploaded video with no streamer: its own choices, best first
PLAN = {"autopost": True, "accounts": ["a1", "a2"], "post_order": "best", "post_min_score": 50, "post_gap_min": 60, "daily_cap": 6}
j = video(post=PLAN)
for cid, score in (("c1", 62), ("c2", 91), ("c3", 40), ("c4", 77), ("c5", 85)):
    ready(j, cid, score)
held = posts(j)
check("a video with no streamer posts by itself when its own setting says so", len(held), 8)
check("...a clip under the minimum score is never queued", any(p["clip"] == "c3" for p in held), False)
check("...while the video is still being made, nothing goes out (best first waits for the whole video)",
      all(p.get("hold") and p["due_at"] > time.time() + 300 * 86400 for p in held), True)
j["status"] = "done"
with ctx.as_user(uid):
    posting.on_video_done(j)
out = posts(j)
order = [p["clip"] for p in out if p["account"] == "a1"]
check("when the video is done: the best clips first", order, ["c2", "c5", "c4", "c1"])
times = [p["due_at"] for p in out if p["account"] == "a1"]
check("...the first goes out now, the rest an hour apart (the chosen gap)",
      abs(times[0] - time.time()) < 5 and all(abs((b - a) - 3600) < 2 for a, b in zip(times, times[1:])), True)
check("...on every account ticked", [p["clip"] for p in out if p["account"] == "a2"], ["c2", "c5", "c4", "c1"])

# ---- the daily limit
k = video(post=dict(PLAN, accounts=["a1"], daily_cap=2, post_gap_min=30))
with ctx.as_user(uid):                                   # this account already has its earlier posts lined up
    for p in posting._mine():
        if p["account"] == "a1":
            p["status"] = "posted"
            p["posted_at"] = time.time() - 86400 * 3
for cid, score in (("d1", 70), ("d2", 80), ("d3", 90)):
    ready(k, cid, score)
k["status"] = "done"
with ctx.as_user(uid):
    posting.on_video_done(k)
ts = [p["due_at"] for p in posts(k)]
check("with two a day, the third waits for the next day", (time.strftime("%Y%m%d", time.localtime(ts[1])) == time.strftime("%Y%m%d"),
                                                           time.strftime("%Y%m%d", time.localtime(ts[2])) > time.strftime("%Y%m%d")), (True, True))

# ---- in the order made: no waiting, no re-ordering
m = video(post=dict(PLAN, accounts=["a2"], post_order="made"))
with ctx.as_user(uid):
    for p in posting._mine():
        if p["account"] == "a2":
            p["status"] = "posted"
            p["posted_at"] = time.time() - 86400 * 3
for cid, score in (("m1", 60), ("m2", 95)):
    ready(m, cid, score)
got = posts(m)
check("in the order made: queued at once, first made goes first", ([p["clip"] for p in got], any(p.get("hold") for p in got)), (["m1", "m2"], False))

# ---- a live stream (a streamer's settings): copyright warnings do not stop auto-posting
with ctx.as_user(uid):
    st = creators.create({"name": "Speedy"})
    creators.update(st["id"], {"autopost": True, "accounts": ["a1"], "post_min_score": 50, "post_gap_min": 45, "post_order": "best"})
lv = video(kind="live", creator=st["id"])
with ctx.as_user(uid):
    for p in posting._mine():
        if p["account"] == "a1" and p["status"] == "scheduled":
            p["status"] = "cancelled"
for cid, score in (("l1", 65), ("l2", 92), ("l3", 70)):
    ready(lv, cid, score, copyright_risk={"risk": True, "why": "Embedded sports broadcast", "version": 0})
got = posts(lv)
check("a live stream: its streamer's settings, nothing held", (len(got), any(p.get("hold") for p in got)), (3, False))
check("...and the waiting posts are re-ordered best first as clips arrive", [p["clip"] for p in got], ["l2", "l3", "l1"])

# ---- a video added under a streamer, the setup page left as the streamer says
u = video(creator=st["id"])
ready(u, "u1", 80)
check("a video under a streamer follows the streamer's posting (and waits for the whole video, best first)",
      [(p["account"], bool(p.get("hold"))) for p in posts(u)], [("a1", True)])
v = video(creator=st["id"], post=dict(PLAN, autopost=False))
ready(v, "v1", 99)
check("...unless this video was set not to post by itself", posts(v), [])

# ---- Publish now is never moved by re-ordering
with ctx.as_user(uid):
    now = posting.enqueue(lv, {"id": "l9", "score": 10, "title": "x"}, ["a1"], now=True)
    ready(lv, "l4", 99)
    p9 = next(p for p in posting._mine() if p["clip"] == "l9")
check("'Publish now' keeps its moment when best-first re-orders the rest", (p9.get("fixed"), abs(p9["due_at"] - time.time()) < 5), (True, True))

# ---- a video that fails part way still releases what waited
f = video(post=PLAN)
ready(f, "f1", 88)
f["status"] = "error"
with ctx.as_user(uid):
    jobs.save(f)
posting._release_stuck()
check("a video that stops with an error: its waiting posts are released", [bool(p.get("hold")) for p in posts(f)], [False, False])

# ---- the setup page opens with posting filled in
with ctx.as_user(uid):
    mine = recipe.view()["options"]["post"]
    theirs = recipe.view(st["id"])["options"]["post"]
check("the setup page: posting off by default for a video with no streamer", (mine["autopost"], mine["post_order"]), (False, "best"))
check("...and the streamer's own posting settings for a video under a streamer", (theirs["autopost"], theirs["accounts"]), (True, ["a1"]))

print("ALL PASSED" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
