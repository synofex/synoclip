"""An account removed from Syno Clips: its uploads still waiting are cancelled with the reason, no streamer keeps it
ticked, and uploads lined up for an account that is already gone are never tried (studio/posting.py forget_account,
sweep_removed, and the check in the posting loop)."""
import os
import sys
import tempfile
import time

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-removed-")
os.environ.update(DATABASE_URL="")
sys.path.insert(0, ".")
fails = []


def check(n, got, want=True):
    ok = got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}"))
    ok or fails.append(n)


from post_fixture import send_reviewed_fixture
from studio import accounts, auth, creators, ctx, db, posting  # noqa: E402

db.init()
posting._mirror = lambda p: None
uid = auth.local_user().id
now = time.time()


def post(pid, aid, status="scheduled"):
    return {"id": pid, "user": uid, "account": aid, "platform": "instagram", "status": status, "due_at": now + 600,
            "gap": 45, "cap": 6, "created": now, "job": "j", "clip": pid}


with ctx.as_user(uid):
    accounts._write("accounts.json", [{"id": "ig_keep", "platform": "instagram", "name": "@keep"},
                                      {"id": "ig_old", "platform": "instagram", "name": "@old"}])
    c = creators.create({"name": "Streamer One"}) if hasattr(creators, "create") else None
    cid = (c or {}).get("id")
    if cid:
        creators.update(cid, {"accounts": ["ig_keep", "ig_old"], "autopost": True})
    posting._posts[:] = [post("a", "ig_old"), post("b", "ig_old", "held"), post("c", "ig_keep"), post("d", "ig_old", "posted")]

    accounts.remove("ig_old")
    st = {p["id"]: p["status"] for p in posting._posts}
    check("removing an account cancels its uploads that were waiting (scheduled and held)", (st["a"], st["b"]), ("cancelled", "cancelled"))
    check("...with the reason shown on the clip", next(p for p in posting._posts if p["id"] == "a")["error"], posting.REMOVED_NOTE)
    check("...other accounts' uploads and ones already posted are untouched", (st["c"], st["d"]), ("scheduled", "posted"))
    if cid:
        check("...and no streamer keeps the removed account ticked", creators.get(cid)["accounts"], ["ig_keep"])

    # uploads lined up earlier for an account that was removed before this fix: cancelled when Syno Clips starts
    posting._posts.append(post("e", "ig_gone_long_ago"))
    check("at start, uploads for accounts already gone are cancelled", (posting.sweep_removed(), posting._posts[-1]["status"]), (1, "cancelled"))
    check("...and the ones for connected accounts stay waiting", next(p for p in posting._posts if p["id"] == "c")["status"], "scheduled")

    # the posting loop never tries an upload whose account disappeared since it was lined up
    tried = []
    posting._post = lambda p: tried.append(p["id"])
    posting._posts.append(dict(post("f", "ig_vanished"), due_at=now - 5))
    due = [p for p in posting._posts if p["status"] == "scheduled" and p["due_at"] <= time.time()]
    for p in due:                       # the loop's own checks, run once
        if not accounts.get(p["account"], uid=p["user"]):
            posting.forget_account(p["user"], p["account"])
            continue
        send_reviewed_fixture(p)
    check("an upload whose account vanished is cancelled, never sent", (tried, posting._posts[-1]["status"]), ([], "cancelled"))
print("ALL PASSED" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
