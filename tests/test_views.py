"""Views analytics (studio/views.py, /api/views): views add up per clip across its accounts, then per studio, live
stream and video, platform and posting day; only this person's posted clips count; the range picks what is shown.
Runs on its own data folder; no platform is called."""
import os
import sys
import tempfile
import time

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-views-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import creators, ctx, db, jobs, posting, server  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
O = {"Origin": BASE}


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def signup(email):
    cl = TestClient(server.app, base_url=BASE, follow_redirects=False)
    r = __import__("_signup").signup(cl, {"email": email, "password": "test-pass-123", "name": email.split("@")[0]}, O)
    assert r.status_code == 200, r.text
    return cl, r.json()["user"]["id"]


ann, ua = signup("ann@example.com")
eve, ue = signup("eve@example.com")
now = time.time()
with ctx.as_user(ua):
    sa, sb = creators.create({"name": "Speedy"}), creators.create({"name": "Calm"})
    live = jobs.create({"type": "file", "path": "", "name": "Big stream"}, {}, enqueue=False)
    live.update(status="done", kind="live", title="Big stream", creator=sa["id"],
                clips=[{"id": "c1", "status": "done", "title": "Huge moment", "cover": "c1.jpg"}, {"id": "c2", "status": "done", "title": "Small one"}])
    vid = jobs.create({"type": "file", "path": "", "name": "Podcast"}, {}, enqueue=False)
    vid.update(status="done", title="Podcast", creator=sb["id"], clips=[{"id": "c1", "status": "done", "title": "Good point"}])
    jobs.save(live)
    jobs.save(vid)


def post(user, job, clip, creator, platform, views, ago_days=1, status="posted"):
    posting._posts.append({"id": f"p{len(posting._posts)}", "user": user, "job": job, "clip": clip, "creator": creator,
                           "account": "a-" + platform, "account_name": platform.title(), "platform": platform, "status": status,
                           "due_at": now, "posted_at": now - ago_days * 86400, "views": views, "url": "", "title": "x"})


post(ua, live["id"], "c1", sa["id"], "youtube", 9000)
post(ua, live["id"], "c1", sa["id"], "instagram", 1000)
post(ua, live["id"], "c1", sa["id"], "tiktok", None)                 # TikTok doesn't share views
post(ua, live["id"], "c2", sa["id"], "youtube", 500)
post(ua, vid["id"], "c1", sb["id"], "facebook", 2000, ago_days=3)
post(ua, vid["id"], "c1", sb["id"], "youtube", 100, ago_days=60)     # outside 30 days
post(ua, vid["id"], "c1", sb["id"], "youtube", 777, status="failed")  # never posted
post(ue, "other", "c9", "x", "youtube", 123456)                       # someone else's

r = ann.get("/api/views?days=30").json()
t = r["totals"]
check("totals over 30 days: views, posts, clips", (t["views"], t["posts"], t["clips"]), (12500, 5, 3))
check("...split between live streams and videos", (t["live_views"], t["upload_views"]), (10500, 2000))
check("another person's posts, failed posts and older posts are left out", 123456 not in [c["views"] for c in r["top_clips"]], True)
top = r["top_clips"][0]
check("top clip adds up its views from every account it went to", (top["title"], top["views"], len(top["posts"])), ("Huge moment", 10000, 3))
check("...shows which studio, that it came from a live stream, and its cover", (top["studio"], top["live"], top["cover"].endswith("c1.jpg")), ("Speedy", True, True))
check("top studios, most views first, with views per clip", [(s["name"], s["views"], s["per_clip"]) for s in r["studios"]],
      [("Speedy", 10500, 5250), ("Calm", 2000, 2000)])
check("top live streams and top videos are listed apart", ([s["name"] for s in r["streams"]], [v["name"] for v in r["videos"]]), (["Big stream"], ["Podcast"]))
plat = {p["platform"]: p for p in r["platforms"]}
check("by platform", (plat["youtube"]["views"], plat["instagram"]["views"], plat["facebook"]["views"]), (9500, 1000, 2000))
check("...TikTok is shown as not sharing its views", (plat["tiktok"]["posts"], plat["tiktok"]["counted"]), (1, False))
check("one bar per day in the range, views on the day each post went out",
      (len(r["daily"]), sum(d["views"] for d in r["daily"])), (30, 12500))
r90 = ann.get("/api/views?days=90").json()
check("a longer range takes the older post in", r90["totals"]["views"], 12600)
check("an odd range falls back to 30 days", ann.get("/api/views?days=13").json()["days"], 30)
r = eve.get("/api/views").json()
check("someone else sees only their own", (r["totals"]["views"], r["studios"][0]["name"] if r["studios"] else ""), (123456, "No studio"))
check("signed out: refused", TestClient(server.app, base_url=BASE).get("/api/views").status_code in (401, 403), True)

print("ALL PASSED" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
