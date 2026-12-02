"""Posting paused, then switched on again: the posts that fell due during the pause are spaced out again with each
account's gap and daily limit, never sent in one burst (studio/posting.py respace_all)."""
import os
import sys
import tempfile
import time

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-resume-")
os.environ.update(DATABASE_URL="")
sys.path.insert(0, ".")
fails = []


def check(n, got, want=True):
    ok = got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}"))
    ok or fails.append(n)


from studio import accounts, ctx, db, posting  # noqa: E402

db.init()
posting._save = lambda: None
posting._mirror = lambda p: None
from studio import auth  # noqa: E402
uid = auth.local_user().id
now = time.time()
with ctx.as_user(uid):
    posting._posts[:] = [{"id": f"p{i}", "user": ctx.uid(), "account": "a1", "platform": "youtube", "status": "scheduled",
                          "due_at": now - 7200 + i * 600, "gap": 45, "cap": 6, "created": now - 9000 + i, "score": 80 + i,
                          "job": "j", "clip": f"c{i}"} for i in range(8)]
    posting._posts.append({"id": "own", "user": ctx.uid(), "account": "a2", "platform": "tiktok", "status": "scheduled",
                           "due_at": now + 3 * 3600, "fixed": True, "gap": 45, "cap": 6, "created": now, "job": "j", "clip": "x"})
    accounts.save_settings({"paused": True})
    accounts.save_settings({"paused": False})
    for _ in range(50):
        time.sleep(0.1)
        if min(p["due_at"] for p in posting._posts if p["account"] == "a1") >= now - 5:
            break
    a1 = sorted(p["due_at"] for p in posting._posts if p["account"] == "a1")
    check("after resuming nothing waiting is in the past", min(a1) >= now - 5)
    check("...they go out one gap (45 min) apart", all(round(b - a) >= 45 * 60 - 1 for a, b in zip(a1, a1[1:])), True)
    check("...at most the daily limit on one day", max(sum(1 for t in a1 if posting._day(t) == posting._day(x)) for x in a1) <= 6)
    check("a post given a future time by hand keeps it", next(p for p in posting._posts if p["id"] == "own")["due_at"], now + 3 * 3600)
print("ALL PASSED" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
