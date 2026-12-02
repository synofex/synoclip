"""Bad words in the Library: each clip says how many words it beeps or that it has swearing (counted from the words,
no AI), many clips beeped or un-beeped at once (only the owner's, a few at a time, with limits), a video's own
bad-word settings saved and used by every later re-make, and new videos from a link beeping by default. No AI, no
network, nothing is really rendered: the clips are only put in line."""
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-libbleep-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", GOOGLE_CLIENT_ID="",
                  GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="", SYNOFEX_CREDITS="", SYNOFEX_WORKERS="inline")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import ctx, db, jobs, profanity as P, server  # noqa: E402

db.init()
jobs._feeder["on"] = True          # the beep line is fed by hand here, so every step can be checked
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


def W(*texts, start=0.0, step=0.5):
    return [{"w": t, "s": round(start + i * step, 3), "e": round(start + i * step + 0.4, 3)} for i, t in enumerate(texts)]


SWEAR = W("this", "is", "fucking", "great", "you", "bhenchod", "noob", "ok")          # two bad words, "noob" only with own words
CLEAN = W("a", "nice", "calm", "talk", "about", "cooking", "today", "friends")


def video(uid, clips, creator=None, options=None):
    """A finished video with its words and clips (nothing rendered)."""
    with ctx.as_user(uid):
        j = jobs.create({"type": "url", "url": "https://www.youtube.com/watch?v=abcdefghijk", "name": "v"}, options or {},
                        enqueue=False, creator=creator)
    words, out = [], []
    for i, (ws, extra) in enumerate(clips):
        t0 = i * 20.0
        words += [dict(w, s=w["s"] + t0, e=w["e"] + t0) for w in ws]
        out.append({"id": f"clip{i + 1:02d}", "status": "done", "start": t0, "end": t0 + 10, "version": 1, "file": f"clip{i + 1:02d}.mp4",
                    "cover": f"clip{i + 1:02d}.jpg", "style": "bounce", "layout": "crop", "title": f"Clip {i + 1}", **extra})
    (Path(j["dir"]) / "words.json").write_text(json.dumps(words), encoding="utf-8")
    j.update(status="done", duration=len(clips) * 20.0, width=1280, height=720, clips=out)
    jobs.save(j)
    return j


def pub_clip(client, jid, cid):
    return next(c for c in client.get(f"/api/jobs/{jid}").json()["clips"] if c["id"] == cid)


a, ua = signup("lib-ann@example.com")
b, ub = signup("lib-bob@example.com")

# ---- the counts on each clip card
j1 = video(ua["id"], [(SWEAR, {"bleeps": 2}), (SWEAR, {}), (CLEAN, {})])
for c in j1["clips"]:                # clip02 and clip03 as made before the counts existed
    c.pop("swear", None)
first = a.get(f"/api/jobs/{j1['id']}").json()
check("the list answers at once, before any count is made", [c.get("swear") for c in first["clips"]], [None, None, None])
for _ in range(50):                  # counted in the background
    got = [pub_clip(a, j1["id"], c) for c in ("clip01", "clip02", "clip03")]
    if all("swear" in c for c in got):
        break
    time.sleep(0.1)
check("counts in the clip JSON: beeped, swearing not beeped, clean",
      [(c.get("swear"), c.get("bleeps", 0)) for c in got], [(2, 2), (2, 0), (0, 0)])
check("the count is kept on the clip, so it is made once", all("swear" in c for c in jobs._jobs[j1["id"]]["clips"]))

# ---- only the owner's clips
pairs = [[j1["id"], "clip01"], [j1["id"], "clip02"], [j1["id"], "clip03"]]
r = b.post("/api/bulk/bleep", json={"on": True, "clips": pairs, "videos": [j1["id"]]}, headers=ORIGIN)
check("someone else's clips are not found, and nothing of mine changes",
      (r.status_code, [c["status"] for c in jobs._jobs[j1["id"]]["clips"]]), (404, ["done", "done", "done"]))
check("a wrong switch is refused", a.post("/api/bulk/bleep", json={"on": "yes", "clips": pairs}, headers=ORIGIN).status_code, 400)

# ---- beeping several clips: no-bad-words clips skipped, with the right words
r = a.post("/api/bulk/bleep", json={"on": True, "clips": pairs}, headers=ORIGIN).json()
check("beep on: one put in line, one already beeped, one had no bad words", (r["queued"], r["same"], r["none"]), (1, 1, 1))
check("the message says how many had no bad words", "1 clip had no bad words." in r["message"], True)
c2 = jobs._jobs[j1["id"]]["clips"][1]
check("the clip waits in its owner's beep line, shown as waiting", (c2["status"], c2.get("bleep"), bool(c2.get("batch")), c2.get("bleep_job")),
      ("queued", True, True, "on"))
check("the card shows it waiting for beeps (the line itself stays private)",
      (pub_clip(a, j1["id"], "clip02").get("bleep_job"), "batch" in pub_clip(a, j1["id"], "clip02")), ("on", False))
check("asked twice: the waiting clip is left alone", a.post("/api/bulk/bleep", json={"on": True, "clips": pairs[1:2]}, headers=ORIGIN).json()["busy"], 1)

# ---- a few at a time
quick = lambda: [x for x in jobs._q.quick if x[0] == "clip"]          # noqa: E731
jobs._q.quick.clear()
n1 = jobs.feed_bleeps()
check("let into the render line", (n1, quick(), c2.get("batch")), (1, [("clip", j1["id"], "clip02")], None))
j2 = video(ua["id"], [(SWEAR, {}) for _ in range(6)])
r = a.post("/api/bulk/bleep", json={"on": True, "videos": [j2["id"]]}, headers=ORIGIN).json()
check("a whole video: all six put in line", r["queued"], 6)
n2 = jobs.feed_bleeps()
check(f"at most {jobs.BLEEP_AT_ONCE} of one person's clips are made at a time (one was already going)",
      (n2, len(quick()), sum(1 for c in jobs._jobs[j2["id"]]["clips"] if c.get("batch"))), (jobs.BLEEP_AT_ONCE - 1, jobs.BLEEP_AT_ONCE, 6 - (jobs.BLEEP_AT_ONCE - 1)))
check("nothing more while those are being made", jobs.feed_bleeps(), 0)
c2.update(status="done", bleeps=2)
c2.pop("bleep_job", None)
check("one finished: the next one goes", jobs.feed_bleeps(), 1)
j3 = video(ub["id"], [(SWEAR, {}) for _ in range(3)])
b.post("/api/bulk/bleep", json={"on": True, "videos": [j3["id"]]}, headers=ORIGIN)
check("someone else's beeps take their own turns, not behind mine", jobs.feed_bleeps(), jobs.BLEEP_AT_ONCE)

# ---- restart: clips waiting for beeps keep waiting in the line (not all started at once)
held = [c["id"] for c in jobs._jobs[j2["id"]]["clips"] if c.get("batch")]
going = [c["id"] for c in jobs._jobs[j2["id"]]["clips"] if c["status"] == "queued" and not c.get("batch")]
jobs.save(jobs._jobs[j2["id"]])
f = Path(jobs._jobs[j2["id"]]["dir"]) / "job.json"
saved = jobs._jobs.pop(j2["id"])
jobs._by_user[ua["id"]].pop(j2["id"], None)
jobs._batch_jobs.discard(j2["id"])
jobs._load_file(f, ua["id"])
again = jobs._jobs[j2["id"]]
check("after a restart the waiting clips still wait their turn; only those already let in are made again at once",
      ([c["id"] for c in again["clips"] if c.get("batch")], again.get("remake"), j2["id"] in jobs._batch_jobs), (held, going, True))

# ---- limits
old = jobs.BLEEP_WAITING_MOST
jobs.BLEEP_WAITING_MOST = jobs.waiting_bleeps(ua["id"]) + 2
j4 = video(ua["id"], [(SWEAR, {}) for _ in range(4)])
r = a.post("/api/bulk/bleep", json={"on": True, "videos": [j4["id"]]}, headers=ORIGIN).json()
check("only so many may wait at once: the rest are not started, and said so", (r["queued"], r["later"], "not started" in r["message"]), (2, 2, True))
r = a.post("/api/bulk/bleep", json={"on": True, "videos": [j4["id"]]}, headers=ORIGIN)
check("...and when the line is full, a plain refusal", r.status_code, 429)
jobs.BLEEP_WAITING_MOST = old
codes = [b.post("/api/bulk/bleep", json={"on": False, "clips": [["nope-nope-1", "clip01"]]}, headers=ORIGIN).status_code for _ in range(25)]
check("asking too often is refused (rate limit)", codes[-1] == 429 and 404 in codes, True)

# ---- stop beeping
j5 = video(ua["id"], [(SWEAR, {"bleeps": 2}), (SWEAR, {}), (CLEAN, {})])
r = a.post("/api/bulk/bleep", json={"on": False, "videos": [j5["id"]]}, headers=ORIGIN).json()
c51, c52 = jobs._jobs[j5["id"]]["clips"][:2]
check("stop beeping: only the beeped clip is made again; the others just stop beeping later re-makes",
      (r["queued"], r["same"], c51["status"], c51.get("bleep"), c52["status"], c52.get("bleep")), (1, 2, "queued", False, "done", False))

# ---- a video's own settings
j6 = video(ua["id"], [(SWEAR, {"bleeps": 2}), (W("hey", "noob", "hey"), {}), (CLEAN, {})])
g = a.get(f"/api/jobs/{j6['id']}/bleep").json()
check("the pop-up gets the video's settings and counts", (g["from"], g["settings"]["on"], g["clips"]), ("video", True, 3))
r = a.put(f"/api/jobs/{j6['id']}/bleep", json={"on": True, "sound": "silence", "caps": "hide", "extra": "noob"}, headers=ORIGIN)
st = jobs._jobs[j6["id"]]["bleep"]
check("saved on the video (skip kept)", (r.status_code, st["sound"], st["caps"], st["extra"], st["skip"]), (200, "silence", "hide", ["noob"], 40))
check("its own words count on the cards straight away", [c.get("swear") for c in jobs._jobs[j6["id"]]["clips"]], [3, 1, 0])
check("a wrong choice is refused", a.put(f"/api/jobs/{j6['id']}/bleep", json={"caps": "blur"}, headers=ORIGIN).status_code, 400)
check("someone else cannot read or change them", (b.get(f"/api/jobs/{j6['id']}/bleep").status_code,
      b.put(f"/api/jobs/{j6['id']}/bleep", json={"on": False}, headers=ORIGIN).status_code), (404, 404))
job6 = jobs._jobs[j6["id"]]
words6 = jobs.read_words(job6)
cl = job6["clips"][1]
plan, shown = jobs.bleep_for(job6, cl, words6, [dict(w) for w in words6 if cl["start"] <= w["s"] < cl["end"]])
check("a later re-make uses them: silence, hidden in the captions, own words beeped",
      (plan and plan["sound"], plan and plan["caps"], [w["w"] for w in shown]), ("silence", "hide", ["hey", "hey"]))
r = a.put(f"/api/jobs/{j6['id']}/bleep", json={"on": True, "sound": "beep", "caps": "mask", "apply": True}, headers=ORIGIN).json()
check("apply to all: clips with bad words made again (the beeped one too, for the new sound), the clean one skipped",
      (r["queued"], r["none"], [c["status"] for c in job6["clips"]], [c.get("bleep") for c in job6["clips"]], "1 clip had no bad words." in r["message"]),
      (2, 1, ["queued", "queued", "done"], [None, None, None], True))

# ---- videos inside a studio start from the studio's settings
cid = a.post("/api/creators", json={"name": "Quiet studio"}, headers=ORIGIN).json()["id"]
a.put(f"/api/creators/{cid}", json={"bleep_sound": "silence", "bleep_caps": "show", "bleep_extra": "dang"}, headers=ORIGIN)
j7 = video(ua["id"], [(SWEAR, {})], creator=cid)
check("a new video in a studio keeps the studio's settings", (j7["bleep"]["sound"], j7["bleep"]["caps"], j7["bleep"]["extra"]), ("silence", "show", ["dang"]))
j7.pop("bleep")                                       # as made before beeps existed
g = a.get(f"/api/jobs/{j7['id']}/bleep").json()
check("an older video in a studio: the pop-up starts from the studio's settings", (g["from"], g["settings"]["sound"], g["settings"]["caps"]),
      ("studio", "silence", "show"))

# ---- videos from a link beep by default, and every clip added later follows the video
with ctx.as_user(ua["id"]):
    d1 = jobs.create({"type": "url", "url": "https://www.youtube.com/watch?v=abcdefghijk", "name": "x"}, {}, enqueue=False)
    d2 = jobs.create({"type": "url", "url": "https://www.youtube.com/watch?v=bcdefghijkl", "name": "x"}, {"bleep": True}, enqueue=False)
    d3 = jobs.create({"type": "url", "url": "https://www.youtube.com/watch?v=cdefghijklm", "name": "x"}, {"bleep": False}, enqueue=False)
check("a link video: beep on by default, the choice saved on the video either way",
      (d1["bleep"]["on"], d2["bleep"]["on"], d3["bleep"]["on"], json.loads((Path(d3["dir"]) / "job.json").read_text())["bleep"]["on"]),
      (True, True, False, False))
late = {"id": "clip09", "start": 0.0, "end": 4.0, "status": "queued"}           # a clip added by hand later
lw = W("oh", "fuck", "this")
check("a clip added later is beeped by its video's setting", (jobs.bleep_for(d1, late, lw, list(lw))[0] is not None,
      jobs.bleep_for(d3, late, lw, list(lw))[0]), (True, None))

# ---- the note under a video when moments were skipped for too much swearing
j1["ai"] = {"note": P.skipped_note(52) + "."}
check("the job card gets the skipped-moment note", a.get(f"/api/jobs/{j1['id']}").json()["ai"]["note"],
      "Skipped 1 moment: too much swearing (52% of the clip).")

shutil.rmtree(os.environ["SYNOFEX_DATA"], ignore_errors=True)
print("ALL PASSED" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
