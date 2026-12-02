""""AI decides" or "Custom" (studio/automode.py): new streamers and videos start on "AI decides", streamers saved
before it existed stay on "Custom", bad values become "Custom", copying settings carries the mode, the look and
posting choices are the person's own in both modes. Live: a made-up stream of scores (the judges are stand-ins) shows
that "AI decides" ignores the stored counts and scores, makes nothing from a quiet or steady stream, clips the clear
spikes, spaces clips out and writes why in plain words. Admins can raise an account's video clip limit.
No AI, no network, nothing is rendered."""
import json
import os
import sys
import tempfile
import time

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-clipmode-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_AI_MODELS="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", GOOGLE_CLIENT_ID="",
                  GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="", SYNOFEX_STT_PROVIDER="", SYNOFEX_STT_KEY="",
                  SYNOFEX_STT_KEY_FILE="", SYNOFEX_CREDITS="", SYNOFEX_WORKERS="inline")
sys.path.insert(0, ".")
import numpy as np  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from studio import automode, brain, creators, ctx, db, jobs, live, plans, profiles, recipe, server  # noqa: E402

db.init()
profiles.refresh = lambda *a, **k: None          # channel lookups would reach the internet
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}
SR = live.SR


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def signup(email):
    c = TestClient(server.app, base_url=BASE, follow_redirects=False)
    r = __import__("_signup").signup(c, {"email": email, "password": "test-pass-123", "name": "Sam Jones"}, ORIGIN)
    assert r.status_code == 200, r.text
    uid = r.json()["user"]["id"]
    pass  # (everyone has every feature now: no plan to put them on)
    return c, uid


a, ua = signup("mode-ann@example.com")
b, ub = signup("mode-bob@example.com")
check("there is no admin route for the clip limit", a.put(f"/api/admin/users/{ua}/clip-limit", json={"max_clips": 55}, headers=ORIGIN).status_code, 404)
plans.set_clip_limit(ua, 55)                     # set on the server only (studio/plans.py)
with ctx.as_user(ua):
    check("the setup uses the account's higher limit", recipe.view()["limits"]["max_clips"], [1, 55])
    j = jobs.create({"type": "file", "name": "Over limit"}, {"clip_mode": "custom", "max_clips": 95}, enqueue=False)
    check("job creation enforces the effective limit", j["options"]["max_clips"], 55)
    jobs.delete(j["id"], force=True)
plans.set_clip_limit(ua, None)
check("clearing the override returns to the usual 20", plans.clip_limit(ua), 20)

def studio(name, **extra):
    r = a.post("/api/creators", json={"name": name, **extra}, headers=ORIGIN)
    assert r.status_code == 200, r.text
    return r.json()


# ================================================================ defaults and cleaning
new = studio("Fresh streamer")
check("a new streamer starts on AI decides", new["clip_mode"], "ai")
check("...and its stored custom numbers are still there for when they switch", (new["max_clips"], new["min_score"]), (6, 80))
with ctx.as_user(ua):
    old_dir = creators._root() / "old-timer"
    (old_dir / "videos").mkdir(parents=True)
    (old_dir / "live").mkdir()
    (old_dir / "creator.json").write_text(json.dumps({"id": "old-timer", "name": "Old timer", "min_score": 70,
                                                      "live_per_hour": 2}), encoding="utf-8")
    creators.forget(ua)
    old = creators.get("old-timer")
check("a streamer saved before the choice existed counts as Custom", old["clip_mode"], "custom")
check("...with its own numbers unchanged", (old["min_score"], old["live_per_hour"]), (70, 2))
with ctx.as_user(ua):
    check("...and the setup page opens their videos on Custom too", recipe.view("old-timer")["options"]["clip_mode"], "custom")

cid = new["id"]
for bad in ("banana", "", 7, None, "AIX"):
    r = a.put(f"/api/creators/{cid}", json={"clip_mode": bad}, headers=ORIGIN)
    if bad is None:                       # None is "not sent": the saved choice stays
        continue
    check(f"the server turns {bad!r} into Custom", r.json().get("clip_mode"), "custom")
r = a.put(f"/api/creators/{cid}", json={"clip_mode": " AI "}, headers=ORIGIN)
check('"AI" in any case is AI decides', r.json()["clip_mode"], "ai")
check("a video's option is cleaned the same way", [jobs.clean_options({"clip_mode": v}).get("clip_mode") for v in ("ai", "Ai", "x", "custom")],
      ["ai", "ai", "custom", "custom"])
check("a studio created with a bad value is Custom", studio("Odd one", clip_mode="maybe")["clip_mode"], "custom")

# ================================================================ the look and posting stay the person's own in AI mode
LOOK = {"clip_mode": "ai", "style": "impact", "layout": "crop", "music": "hype", "color": "vivid", "sfx": True,
        "transitions": True, "bleep": False, "trigger_words": "clip this", "live_lang": "ur", "autopost": True,
        "privacy": "unlisted"}
r = a.put(f"/api/creators/{cid}", json=LOOK, headers=ORIGIN)
got = r.json()
check("AI mode keeps the streamer's framing, caption style, music and other look and posting choices",
      {k: got[k] for k in LOOK}, LOOK)
with ctx.as_user(ua):
    v = recipe.view(cid)["options"]
    check("...the setup page opens with them and with AI decides", (v["clip_mode"], v["style"], v["layout"], v["music"]),
          ("ai", "impact", "crop", "hype"))
    j = jobs.create({"type": "url", "url": "https://www.youtube.com/watch?v=bcdefghijkl", "name": "x"},
                    {"style": "impact", "layout": "crop", "music": "chill", "quality": 1080, "reel": 45, "sfx": True},
                    enqueue=False, creator=cid)
    o = j["options"]
    check("...a streamer's video in AI mode keeps the chosen framing, caption style, music, quality and reel",
          (o["clip_mode"], o["style"], o["layout"], o["music"], o["quality"], o["reel"], o["sfx"]),
          ("ai", "impact", "crop", "chill", 1080, 45, True))

# ================================================================ a video's mode and its numbers
LINK = {"type": "url", "url": "https://www.youtube.com/watch?v=abcdefghijk", "name": "x"}

def video_options(options, creator=None):
    job = jobs.create(LINK, options, enqueue=False, creator=creator)
    jobs._set(job, status="done")
    return job["options"]


with ctx.as_user(ua):
    o = video_options({"style": "impact", "layout": "crop"})
    check("a new video starts on AI decides", o["clip_mode"], "ai")
    check("...up to the limit (20), each clip 15 to 90 seconds", (o["max_clips"], o["min_len"], o["max_len"]),
          (20, 15, 90))
    check("...with the chosen look", (o["style"], o["layout"]), ("impact", "crop"))
    o = video_options({"clip_mode": "custom", "max_clips": 4, "min_len": 20, "max_len": 40})
    check("Custom gets exactly its numbers", (o["clip_mode"], o["max_clips"], o["min_len"], o["max_len"]), ("custom", 4, 20, 40))
    o = video_options({"clip_mode": "ai", "max_clips": 4, "min_len": 20, "max_len": 40})
    check("AI decides ignores the custom numbers sent with it", (o["max_clips"], o["min_len"], o["max_len"]), (20, 15, 90))
    o = video_options({"clip_mode": "ai", "ai_max_len": 45})
    check("AI decides with 'Longest clip: 45 s': every clip 15 to 45 seconds", (o["min_len"], o["max_len"]), (15, 45))
    o = video_options({"clip_mode": "ai", "ai_max_len": 30})
    check("...30 s: 15 to 30", (o["min_len"], o["max_len"]), (15, 30))
    o = video_options({"clip_mode": "ai", "ai_max_len": 500})
    check("...a number too big is kept to the 90 s top", o["max_len"], 90)
    o = video_options({"clip_mode": "custom", "ai_max_len": 30, "max_len": 120})
    check("...and Custom keeps its own longest clip", o["max_len"], 120)
    o = video_options({"max_clips": 4})
    check("an older caller (the API) that sends its own count, and no mode, gets exactly that", (o["clip_mode"], o["max_clips"]),
          ("custom", 4))
    o = video_options({"max_clips": 2}, creator=cid)
    check("...the same in an AI-decides streamer's video", (o["clip_mode"], o["max_clips"]), ("custom", 2))
    o = video_options({}, creator="old-timer")
    check("an old streamer's video stays Custom with the streamer's numbers", (o["clip_mode"], o["max_clips"]), ("custom", 6))
    check("the setup page remembers the mode", recipe.save({"clip_mode": "custom", "max_clips": 5})["clip_mode"], "custom")
    check("...and a first video's page opens on AI decides", recipe._base()["clip_mode"], "ai")

# ================================================================ live: a made-up stream
brain.ask_ai = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no AI in tests"))
JUDGE = {"cands": [], "sig": []}
brain.judge_transcript = lambda *a, **k: ([dict(c) for c in JUDGE["cands"]], 10)
brain.judge_signals = lambda *a, **k: (list(JUDGE["sig"]), 10)
rng = np.random.default_rng(5)
HOUR = 3600
CHECK = 120               # one review every two minutes


def make_session(mode, **over):
    with ctx.as_user(ua):
        job = jobs.create({"type": "live", "url": "https://twitch.tv/x", "name": "Stream"}, {}, enqueue=False, kind="live")
    st = {**creators.DEFAULTS, "clip_mode": mode, "min_score": 100, "reaction_min": 100, "live_per_hour": 1,
          "min_gap_min": 60, "decide_mode": "both", "must_clip_min": 0, **over}
    s = live.Session(job, st)
    s.db = list(-30.0 + rng.normal(0, 1.0, HOUR))
    s.chat_on, s.chat_total = True, HOUR
    for t in range(HOUR):
        s.chat[t] = 1
    s.samples, s.t_done = HOUR * SR, float(HOUR)
    s.words = [{"w": f"w{i}", "s": float(t), "e": t + 0.5} for i, t in enumerate(range(0, HOUR, 2))]
    s.added = []
    s._add_clip = lambda c: (c.update(made_at=time.time()), s.added.append(c), s.job["clips"].append(c))
    s._out_of_credits = lambda: False
    s._too_much_swearing = lambda *a, **k: False
    s._still_picture = lambda *a: False
    return s


def spike(s, t):
    """Something happens at stream second t: much louder and chat six times busier for twenty seconds."""
    for x in range(t - 25, t - 5):
        s.db[x] = -12.0
        s.chat[x] = 6


def run_stream(s, words_score, spikes=(), spike_words=90):
    for t in range(CHECK * 2, HOUR + 1, CHECK):
        hot = next((p for p in spikes if t - CHECK < p <= t), None)
        score = spike_words if hot else words_score(t)
        at = hot or t - 5                 # the words judge puts the moment where it happened (the AI's own start and end)
        JUDGE["cands"] = [{"start": at - 35.0, "end": float(at), "score": score, "ai_score": score, "reason": "the AI's note",
                           "title": "t", "hook": "h"}]
        JUDGE["sig"] = [{"start": at - 30, "end": at - 5, "score": 90, "reason": "Big reaction"}] if hot else []
        with ctx.as_user(ua):
            s._ai_check_inner((t - CHECK, t), None)
    return s.added


quiet = make_session("ai")
got = run_stream(quiet, lambda t: int(48 + rng.integers(-5, 6)))
check("AI decides, a quiet stream with no standout moments: nothing is clipped", len(got), 0)
check("...and the activity says so in plain words", quiet.verdicts[-1]["result"], lambda r: r.startswith("Not clipped: scored"))

steady = make_session("ai")
got = run_stream(steady, lambda t: int(80 + rng.integers(-3, 4)))
check("a steady stream where every moment scores about 80: nothing stands out from its own usual, nothing clipped", len(got), 0)

SPIKES = (900, 2100, 3300)
spiky = make_session("ai")
for p in SPIKES:
    spike(spiky, p)
got = run_stream(spiky, lambda t: int(48 + rng.integers(-5, 6)), SPIKES)
check("a stream with clear spikes: exactly the spikes are clipped", [round(c["end"]) for c in got], list(SPIKES))
check("...although the stored settings ask for scores of 100, one clip an hour and an hour between clips",
      (spiky.settings["min_score"], spiky.settings["live_per_hour"], spiky.settings["min_gap_min"]), (100, 1, 60))
check("...the reason says why in plain words", got[0]["reason"] if got else "",
      lambda r: r.startswith("Chat ") and "x its normal speed" in r and "a big jump in loudness" in r and r.endswith("the AI's note"))
check("...and the judges' note says AI decides, with the moment's score and this stream's bar",
      (got[0].get("judges") or {}).get("why") if got else None, "AI decides")
check("...the AI's own start and end are kept (inside 15-90 s)", [round(c["end"] - c["start"]) for c in got], [35, 35, 35])

custom = make_session("custom")
for p in SPIKES:
    spike(custom, p)
got = run_stream(custom, lambda t: int(48 + rng.integers(-5, 6)), SPIKES)
check("Custom with the same stored settings (scores of 100 needed): the same spikes make nothing", len(got), 0)

chaotic = make_session("ai")
for t in range(0, HOUR, 7):                      # loud and busy all the time
    chaotic.db[t] = -14.0
got = run_stream(chaotic, lambda t: int(70 + rng.integers(-4, 5)), (1500,), spike_words=97)
check("a chaotic stream: its everyday noise is its normal level; only the real spike is clipped", len(got), 1)

# ---- "clip that" and a huge chat burst come first
said = make_session("ai")
JUDGE["cands"] = [{"start": 1700.0, "end": 1730.0, "score": 72, "ai_score": 72, "reason": "", "title": "t", "hook": "h"}]
JUDGE["sig"] = []
for t in range(60):
    said.auto.combined.add(55)
with ctx.as_user(ua):
    said._ai_check_inner((1680, 1740), 'Someone said "clip"')
check('someone saying "clip that" lowers the bar to the floor', [c["reason"].split(".")[0] for c in said.added],
      ['Someone said "clip that" and what was said scored 72'])

dead = make_session("ai")
JUDGE["cands"] = [{"start": 1700.0, "end": 1730.0, "score": 30, "ai_score": 30, "reason": "", "title": "t", "hook": "h"}]
with ctx.as_user(ua):
    dead._ai_check_inner((1680, 1740), 'Someone said "clip"')
check('..."clip that" over a dull moment is still not clipped (the floor stays)', dead.added, [])


# ---- the sleeping-stream checks still apply in AI decides
def silent_session(base_db, peak_db, still):
    s = make_session("ai")
    s.db = list(base_db + rng.normal(0, 1.0, HOUR))
    s.db[1000:1003] = [peak_db] * 3
    s.chat_on, s.chat_total = False, 0
    s.chat.clear()
    s.words = []
    s._still_picture = lambda *a: still
    JUDGE["sig"] = [{"start": 995, "end": 1005, "score": 99, "reason": "x"}]
    with ctx.as_user(ua):
        s._ai_check_inner((960, 1020), "Jump")
    return s


s = silent_session(-60, -45, False)
check("AI decides: a small sound in a quiet room (someone asleep) is not clipped",
      (s.added, s.verdicts[-1]["result"]), ([], "Not clipped: only a small sound in a quiet stream"))
s = silent_session(-30, -10, True)
check("AI decides: loud, but nobody spoke and nothing moved on screen: not clipped",
      (s.added, s.verdicts[-1]["result"]), ([], "Not clipped: loud, but nobody spoke and nothing moved on screen"))
s = silent_session(-30, -10, False)
check("...while a real reaction on a moving picture is, with its reason", (len(s.added), s.added[0]["reason"][:40] if s.added else ""),
      (1, "A big jump in loudness. Picked by reacti"))

# ---- spacing
check("spacing starts at half an even share of the hour (10 an hour: 3 minutes)", automode.gap(0, 10), 180.0)
check("...widens as the hour fills", [automode.gap(n, 10) for n in (0, 5, 9)], [180.0, 360.0, 504.0])
check('..."clip that" or a huge chat burst needs half as long', automode.gap(5, 10, strong=True), 180.0)
check("...never under 45 seconds or over 15 minutes", (automode.gap(0, 100), automode.gap(50, 2)), (45.0, 900.0))
check("the hourly cap follows the plan's clip limit, kept sensible", [automode.hour_cap(x) for x in (3, 10, 20, None)], [3, 10, 12, 12])
close = make_session("ai")
spike(close, 900)
spike(close, 1000)
JUDGE["sig"] = [{"start": 870, "end": 895, "score": 90, "reason": "x"}]
JUDGE["cands"] = [{"start": 860.0, "end": 895.0, "score": 92, "ai_score": 92, "reason": "", "title": "t", "hook": "h"}]
with ctx.as_user(ua):
    close._ai_check_inner((840, 900), None)
    JUDGE["sig"] = [{"start": 970, "end": 995, "score": 90, "reason": "x"}]
    JUDGE["cands"] = [{"start": 960.0, "end": 995.0, "score": 92, "ai_score": 92, "reason": "", "title": "t", "hook": "h"}]
    close._ai_check_inner((940, 1000), None)
check("a second spike 100 s after a clip is too close", (len(close.added), close.verdicts[-1]["result"]),
      (1, "Too close to the last clip"))
check("live reviews come sooner on a lively stream", (automode.check_every(0), automode.check_every(3)), (3, 2))

# ---- baseline maths
tr = automode.Track()
for x in [50, 52, 48, 51, 49, 50, 53]:
    tr.add(x)
check("the rolling baseline: median and spread of this stream's own scores", (tr.median(), round(tr.spread(), 1)), (50, 1.5))
check("...a moment must clear the usual by at least 10 (or 2 spreads), and the floor", tr.bar(), 60.0)

# ================================================================ copying settings carries the mode
src = studio("Source", clip_mode="ai")["id"]
dst = studio("Target", clip_mode="custom")["id"]
r = a.post(f"/api/creators/{src}/copy", json={"to": [dst]}, headers=ORIGIN)
check("copy settings carries the mode", (r.status_code, a.get("/api/creators", headers=ORIGIN).json() and
                                         next(c for c in a.get("/api/creators", headers=ORIGIN).json() if c["id"] == dst)["clip_mode"]),
      (200, "ai"))
check("the mode is one of the copied settings", "clip_mode" in creators.DEFAULTS and "clip_mode" not in creators.COPY_SKIP, True)
r = a.put(f"/api/creators/{cid}", json={"ai_max_len": 60}, headers=ORIGIN)
check("a streamer's 'Longest clip' for AI mode is saved", (r.status_code, r.json().get("ai_max_len")), (200, 60))
with ctx.as_user(ua):
    o = video_options({}, creator=cid)
check("...and their AI-mode videos use it", (o["clip_mode"], o["max_len"]), ("ai", 60))
check("...live streams in AI mode too", automode.lengths(60), (15, 60))

print("ALL PASSED" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
