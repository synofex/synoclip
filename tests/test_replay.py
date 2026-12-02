"""Stream highlights: the live buffer's old pieces are held, the dull ones let go of, the best 30 minutes kept as
mp4s for 7 days and then deleted (clips made from them stay); a timeline marks the hype, emotional, story and calm
parts; any part inside a highlight becomes a real clip. Needs ffmpeg."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-replay-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_AI_MODELS="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", SYNOFEX_CREDITS="0")
sys.path.insert(0, ".")
fails = []


def check(n, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}"))
    ok or fails.append(n)


from studio import replay  # noqa: E402

# ---------------------------------------------------------------- the timeline
db = [-35.0] * 600
for t in range(200, 240):
    db[t] = -8.0
for t in range(500, 520):
    db[t] = -12.0
chat = {t: 6 for t in range(205, 235)}
words = ([{"w": w, "s": 300 + i * 0.5} for i, w in enumerate("i love you all thank you so much i feel so grateful".split())]
         + [{"w": w, "s": 420 + i * 0.4} for i, w in enumerate(("so basically one time when i was a kid and then he said we should go "
                                                               "and then we went there and so then it happened").split())])
tl = replay.build(db, chat, words)
k = tl["k"]
check("one stretch per 10 seconds", (tl["bucket"], len(tl["e"]), len(k)), (10, 60, 60))
check("the loud burst is hype", set(k[20:24]), {"h"})
check("the thank-you part is emotional", "e" in k[30:32], True)
check("the 'and then he said' part is a story", "s" in k[42:44], True)
check("the rest is calm", k[:15].count("c") >= 13, True)

# ---------------------------------------------------------------- choosing the best parts
w = replay.windows(tl, 4 * 60)
check("the best stretches, with time around them, fit the budget", sum(b - a for a, b in w) <= 240, True)
check("...the loud burst is in them", any(a <= 210 and b >= 230 for a, b in w), True)
check("...the quiet start is not", any(a < 60 for a, b in w), False)
check("only stretches that pass the score are kept", all(max(tl["e"][int(a // 10):int(b // 10) + 1]) >= replay.PASS_SCORE for a, b in w), True)
check("a dull stream keeps nothing", replay.windows({"bucket": 10, "e": [30] * 360, "k": "c" * 360}, 1800), [])
five_hours = {"bucket": 10, "e": [((i * 37) % 100) for i in range(1800)], "k": "c" * 1800}
five_w = replay.windows(five_hours, replay.KEEP_MIN * 60)
check("a 5-hour stream keeps 30 minutes at most", 0 < sum(b - a for a, b in five_w) <= 1800, True)
check("...and every kept stretch passed", all(any(five_hours["e"][i] >= replay.PASS_SCORE for i in range(int(a // 10), min(1800, int(b // 10) + 1))) for a, b in five_w), True)

if not shutil.which("ffmpeg"):
    print("ffmpeg is not installed here: the rest is skipped")
    sys.exit(1 if fails else 0)

from fastapi.testclient import TestClient  # noqa: E402

from studio import ctx, db as _db, housekeep, jobs, server  # noqa: E402

_db.init()
threading.Thread(target=jobs._live_worker, daemon=True).start()   # the live clip worker (started with the server)
BASE, ORIGIN = "http://127.0.0.1:8765", {"Origin": "http://127.0.0.1:8765"}
c = TestClient(server.app, base_url=BASE, follow_redirects=False)
r = __import__("_signup").signup(c, {"email": "streamer@example.com", "password": "test-pass-123", "name": "S"}, ORIGIN)
uid = r.json()["user"]["id"]
with ctx.as_user(uid):
    job = jobs.create({"type": "live", "url": "https://www.twitch.tv/x", "name": "X live"}, {}, enqueue=False, kind="live")
jobs._set(job, status="done", width=1280, height=720, title="X live")
buf = Path(tempfile.mkdtemp(prefix="pc-buf-"))
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=120",
                "-f", "lavfi", "-i", "sine=frequency=300:sample_rate=48000:duration=120", "-c:v", "libx264", "-preset", "ultrafast",
                "-g", "30", "-c:a", "aac", "-f", "segment", "-segment_time", "6", "-segment_format", "mpegts",
                str(buf / "p_%05d.ts")], check=True)
pieces = sorted(buf.glob("p_*.ts"))
check("twenty 6-second pieces were recorded", len(pieces), 20)


class FakeSession:                                   # just what replay.finish reads from a live session
    def __init__(self):
        self.job, self.lock, self.clock_fix = job, threading.Lock(), 0.0
        self.db = [-35.0] * 120
        for t in list(range(20, 32)) + list(range(80, 92)):
            self.db[t] = -6.0                        # two exciting moments: 0:20 and 1:20
        self.chat, self.words = {}, [{"w": "wow", "s": 25.0}]
        self.replay = replay.Keeper(job)
        self.segments = []


s = FakeSession()
for i, p in enumerate(pieces[:16]):                  # the buffer lets go of the first 16 pieces...
    s.replay.take(p, i * 6.0, i * 6.0 + 6)
check("pieces the buffer lets go of are held, not deleted", (len(s.replay.pieces), pieces[0].exists()), (16, False))
s.segments = [(p, (16 + i) * 6.0, (17 + i) * 6.0) for i, p in enumerate(pieces[16:])]
replay.PAD = 10                                      # a short stream: a small margin around each moment
replay.KEEP_MIN = 1.6                                # ...and a 96-second budget: both moments fit, the dull rest goes
out = replay.finish(s)
parts = out["parts"]
check("the end: the exciting parts are kept as their own mp4s", (len(parts), all((replay.folder(job) / p["file"]).is_file() for p in parts)), (2, True))
check("...around 0:20 and 1:20, within the budget", ([p["start"] <= 20 and p["end"] >= 32 for p in parts if p["start"] < 60] == [True],
                                                     [p["start"] <= 80 and p["end"] >= 92 for p in parts if p["start"] >= 60] == [True], out["kept_sec"] <= 102), (True, True, True))
check("...the dull pieces are gone, nothing is left over", (replay.folder(job) / "parts").exists(), False)
check("...deleted in 7 days, and the video knows when", (round((out["expires_at"] - time.time()) / 86400), job.get("replay_until") == out["expires_at"]), (7, True))

# ---------------------------------------------------------------- the page
r = c.get(f"/api/jobs/{job['id']}/replay")
check("the info: ready, two parts, the delete date", (r.status_code, r.json()["ready"], len(r.json()["parts"]), bool(r.json()["expires_at"])), (200, True, 2, True))
f = parts[0]["file"]
r = c.get(f"/media/{job['id']}/replay/{f}", headers={"Range": "bytes=0-99"})
check("a highlight can be sought (part of it is sent)", (r.status_code, len(r.content)), (206, 100))
check("only highlight files are served", c.get(f"/media/{job['id']}/replay/timeline.json").status_code, 404)
other = TestClient(server.app, base_url=BASE, follow_redirects=False)
__import__("_signup").signup(other, {"email": "other@example.com", "password": "test-pass-123", "name": "O"}, ORIGIN)
check("someone else cannot see them", (other.get(f"/api/jobs/{job['id']}/replay").status_code,
                                       other.get(f"/media/{job['id']}/replay/{f}").status_code), (404, 404))

# ---------------------------------------------------------------- a clip from a highlight
p0 = parts[0]
check("a part outside the highlights is refused", c.post(f"/api/jobs/{job['id']}/replay/clip", json={"start": parts[0]["end"] + 1, "end": parts[1]["start"] - 1}, headers=ORIGIN).status_code, 400)
r = c.post(f"/api/jobs/{job['id']}/replay/clip", json={"start": p0["start"] + 2, "end": p0["start"] + 12}, headers=ORIGIN)
check("a part inside one becomes a clip", r.status_code, 200)
clip = next(x for x in job["clips"] if x["id"] == r.json()["clip"]["id"])
deadline = time.time() + 240
while clip.get("status") not in ("done", "error") and time.time() < deadline:
    time.sleep(1)
check("...rendered like the stream's own clips", (clip.get("status"), clip.get("error")), ("done", None))
cf = Path(job["dir"]) / "clips" / (clip.get("file") or "")
dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(cf)],
                           capture_output=True, text=True).stdout.strip() or 0) if cf.is_file() else 0
check("...10 seconds long", abs(dur - 10) < 1.5, True)

# ---------------------------------------------------------------- 7 days later
check("before 7 days nothing is deleted", replay.expire(time.time() + 6 * 86400), 0)
check("after 7 days the highlights are deleted", replay.expire(time.time() + 7 * 86400 + 60), 1)
info = c.get(f"/api/jobs/{job['id']}/replay").json()
check("...the page says when; the timeline stays", (info["ready"], bool(info["deleted_at"]), len(info["timeline"]["e"]) > 0), (False, True, True))
check("...no mp4 is left in the highlights folder", list(replay.folder(job).glob("*.mp4")), [])
check("...the clip made from them stays, with its own copy of the source", (cf.is_file(), Path(clip["src"]).is_file()), (True, True))
check("hourly tidying runs it", "highlights" in housekeep.run_once(), True)

# ---------------------------------------------------------------- the admin's numbers
from studio import admin as _adm  # noqa: E402
with _db.engine.begin() as cn:
    cn.execute(_db.users.update().where(_db.users.c.id == uid).values(is_admin=True))
r = c.put("/api/setup/highlights", json={"pass_score": 75, "keep_min": 20, "keep_days": 3}, headers=ORIGIN)
check("the admin sets the pass score, minutes and days", (r.status_code, r.json()), (200, {"pass_score": 75, "keep_min": 20.0, "keep_days": 3.0}))
check("...and they are used", (replay.settings()["pass_score"], replay.windows({"bucket": 10, "e": [70] * 30, "k": "h" * 30}, 1800)), (75, []))
check("...a pass score out of range is refused", c.put("/api/setup/highlights", json={"pass_score": 5}, headers=ORIGIN).status_code, 400)
check("...not by anyone else", other.put("/api/setup/highlights", json={"pass_score": 40}, headers=ORIGIN).status_code, 404)

print("ALL PASSED" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
