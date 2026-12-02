"""The highlight reel: which moments are chosen and in what order, what the routes allow, and that a reel never
breaks the clips it was made from. No video is rendered here."""
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-reel-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", GOOGLE_CLIENT_ID="",
                  GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="", SYNOFEX_CREDITS="")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import ctx, db, jobs, reel, server  # noqa: E402

db.init()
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


a, ua = signup("ann@example.com")
b, ub = signup("bob@example.com")


def say(t0, text):
    """Words spoken from t0 on, two a second."""
    return [{"w": w, "s": round(t0 + i * 0.5, 2), "e": round(t0 + i * 0.5 + 0.4, 2)} for i, w in enumerate(text.split())]


words = (say(100, "So we were just setting up the camera here. Wait what the secret is 5000 dollars? No way that is crazy! "
                  "Then we went home and it was fine and nothing else happened at all today.")
         + say(300, "This part is quiet and slow. Nothing much. Okay.") + say(500, "Here is why you should never do this. It cost me 200 dollars! Unbelievable.")
         + say(700, "And the final one. How to win every time? Watch this trick. It works!") + say(900, "Fifth clip words go here for the test. They are fine. Really fine."))


def clip(n, start, end, score):
    return {"id": f"clip{n:02d}", "status": "done", "file": f"clip{n:02d}.mp4", "cover": f"clip{n:02d}.jpg", "title": f"Clip {n}",
            "hook": f"HOOK {n}", "score": score, "start": float(start), "end": float(end), "style": "neon", "layout": "face", "version": 1}


with ctx.as_user(ua["id"]):
    job = jobs.create({"type": "url", "url": "https://www.youtube.com/watch?v=abc", "name": "A talk"}, {}, enqueue=False)
    job.update(duration=1000.0, width=1920, height=1080, status="done", title="A talk")
    job["clips"] += [clip(1, 100, 118, 70), clip(2, 300, 306, 40), clip(3, 500, 508, 90), clip(4, 700, 708, 80), clip(5, 900, 907, 60)]
    jobs.save(job)
    (Path(job["dir"]) / "words.json").write_text(json.dumps(words), encoding="utf-8")
jid = job["id"]
queued = []
jobs._q.put = lambda item, **k: queued.append(item)           # nothing is rendered in this test

# ---- choosing and ordering
s, e, strength, text = reel.best_stretch(job["clips"][0], words, 7.5)
check("the strongest stretch of a long clip is its punchy part, not its start", ("5000" in text, s >= 103, e - s <= 9.5), (True, True, True))
check("...and it starts and ends on whole sentences", (text.split()[0], text.rstrip()[-1] in ".?!"), ("Wait", True))
check("a short clip is used whole", reel.best_stretch(job["clips"][1], words, 7.5)[:2], (300.0, 306.0))
check("a clip nobody speaks in gives its opening seconds", reel.best_stretch({"start": 10.0, "end": 60.0}, [], 8)[:2], (10.0, 18.0))
parts = reel.plan(job, words, 30)
check("30 seconds takes the 4 best clips, never the weakest", sorted(p["clip"] for p in parts), ["clip01", "clip03", "clip04", "clip05"])
check("the strongest moment opens the reel", parts[0]["clip"], "clip03")
check("the middle plays in the order it happened", [p["clip"] for p in parts[1:-1]] == sorted(p["clip"] for p in parts[1:-1]), True)
check("every moment is 5 to 15 seconds", all(4.0 <= p["end"] - p["start"] <= 15.5 for p in parts), True)
check("60 seconds uses every clip there is", len(reel.plan(job, words, 60)), 5)

# ---- the routes
r = a.post(f"/api/jobs/{jid}/reel", json={"length": 30}, headers=ORIGIN)
c = r.json()["clips"][0]
check("a reel is added in front of the clips and queued", (r.status_code, c["id"], c["kind"], c["status"], c["parts"], queued[-1]),
      (200, "reel01", "reel", "queued", 4, ("reel", jid, "reel01")))
check("its length is the sum of its moments", abs((c["end"] - c["start"]) - 30) < 8, True)
check("it takes the look of the strongest clip", (c["style"], c["layout"]), ("neon", "face"))
check("a second reel waits for the first", a.post(f"/api/jobs/{jid}/reel", json={"length": 45}, headers=ORIGIN).status_code, 409)
check("another person cannot make one", b.post(f"/api/jobs/{jid}/reel", json={"length": 30}, headers=ORIGIN).status_code, 404)
rc = job["clips"][0]
rc.update(status="done", hook="BEST MOMENTS", title="Best moments: A talk", named=True)
r = a.post(f"/api/jobs/{jid}/clips/reel01/render", json={"hook": "NEW HEADING", "style": "podcast", "start": 1, "end": 2, "caption_edits": {"1": "x"}}, headers=ORIGIN)
check("saving a reel changes its heading and look, never its moments",
      (r.status_code, rc["hook"], rc["style"], rc["status"], len(rc["parts"]), "caption_edits" in rc, queued[-1][0]),
      (200, "NEW HEADING", "podcast", "queued", 4, False, "reel"))
rc["status"] = "done"
e = a.get(f"/api/jobs/{jid}/clips/reel01/editor").json()
check("the editor opens a reel without a live preview", (e["video"], e["words"]), (None, []))
r = a.post(f"/api/jobs/{jid}/reel", json={"length": 60}, headers=ORIGIN)
check("a reel is never made out of another reel", (r.status_code, [p["clip"] for p in job["clips"][0]["parts"] if p["clip"].startswith("reel")]), (200, []))
with ctx.as_user(ua["id"]):
    small = jobs.create({"type": "url", "url": "https://www.youtube.com/watch?v=one", "name": "One clip"}, {}, enqueue=False)
    small.update(status="done", duration=100.0)
    small["clips"].append(clip(1, 10, 30, 70))
    jobs.save(small)
check("one clip is not enough for a reel", a.post(f"/api/jobs/{small['id']}/reel", json={}, headers=ORIGIN).status_code, 409)

# ---- the automatic reel option
check("a whole video asks for a 30 second reel by default", jobs.clean_options({}) == {} and jobs.DEFAULTS["reel"] == 30, True)
check("the reel option takes 0, 30, 45 or 60 only", (jobs.clean_options({"reel": 45})["reel"], jobs.clean_options({"reel": 0})["reel"], jobs.clean_options({"reel": 999})["reel"]), (45, 0, 30))

# ---- nothing is left half-made
bad = job["clips"][0]
bad["status"] = "queued"
for p in bad["parts"]:
    p["clip"] = "gone"
with ctx.as_user(ua["id"]):
    reel.build(job, bad)
check("a reel whose clips were deleted says so, and nothing else is touched",
      (bad["status"], "gone" in bad["error"], [c["status"] for c in job["clips"] if c.get("kind") != "reel"]), ("error", True, ["done"] * 5))

print(f"\n{len(fails)} failed" if fails else "\nall passed")
sys.exit(1 if fails else 0)
