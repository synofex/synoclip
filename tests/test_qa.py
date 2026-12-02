"""The quality check before posting: every finished clip is looked over with ffprobe and ffmpeg.

Small clips are made with ffmpeg that are good, silent, too quiet, black, frozen, out of sync, the wrong length, the
wrong kind of file and damaged, and each must get the right plain-language problem (and the good one none). Then:
a clip that is too quiet is levelled, a clip a re-make can fix is made again once, a clip that still fails is held
back from auto-posting with the reason on the post (publishing by hand still works), a broken check never stops a
clip, and a real render passes with nothing to report. Needs ffmpeg; skipped without it."""
import json, os, shutil, subprocess, sys, tempfile, time
from pathlib import Path
os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-qa-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="")
sys.path.insert(0, ".")
fails = []
def check(n, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}")); ok or fails.append(n)

if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
    print("ffmpeg is not installed here: skipped"); print("ALL PASSED"); sys.exit(0)

from studio import qa, timing
work = Path(tempfile.mkdtemp(prefix="pc-qa-w-"))
W, H, FPS = 360, 640, 30
PLAN = {"w": W, "h": H, "fps": FPS, "length": 6.0}


def make(name, video="testsrc2=size=360x640:rate=30", audio="sine=frequency=330:sample_rate=48000", dur=6.0,
         level="loudnorm=I=-14:TP=-2", vcodec=("libx264", "-pix_fmt", "yuv420p"), extra_in=(), adur=None, vf=None):
    """A small clip made the way render.py makes them (h264 + aac in mp4), with one thing changed on purpose."""
    f = work / f"{name}.mp4"
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-t", f"{dur}", "-i", video, *extra_in,
           "-f", "lavfi", "-t", f"{adur if adur is not None else dur}", "-i", audio]
    if vf:
        cmd += ["-vf", vf]
    if level:
        cmd += ["-af", level + ",aresample=48000"]
    cmd += ["-map", "0:v", "-map", "1:a", "-c:v", vcodec[0], *vcodec[1:], "-c:a", "aac", "-b:a", "160k",
            "-movflags", "+faststart", str(f)]
    subprocess.run(cmd, check=True)
    return f


def codes(r):
    return sorted(p["code"] for p in r["found"])


# ---- 1. each kind of bad clip gets its own plain problem; the good one gets none
good = make("good")
r = qa.check(good, PLAN)
check("a good clip: checked and nothing found", (r["checked"], r["ok"], r["problems"]), (True, True, []))
check("...its loudness was measured near -14 LUFS", abs(r["measured"]["lufs"] - (-14)) <= 1.0, True)

r = qa.check(make("silent", audio="anullsrc=r=48000:cl=stereo", level=""), PLAN)
check("a silent clip: 'there is no sound'", codes(r), ["silent"])
check("...said in plain words", r["problems"][0].lower().startswith("there is no sound"), True)

r = qa.check(make("quiet", level="loudnorm=I=-26:TP=-2"), PLAN)
check("a clip at -26 LUFS: 'the sound is too quiet'", codes(r), ["quiet"])
check("...with the number in it", "-26" in r["problems"][0] or "-25" in r["problems"][0], True)

r = qa.check(make("loud", level="loudnorm=I=-14:TP=-2,volume=14dB"), PLAN)
check("a clip much too loud and peaking at full scale: too loud and too peaky", codes(r), ["loud", "peak"])

r = qa.check(make("black", vf="drawbox=c=black:t=fill:enable='between(t,1,3.5)'"), PLAN)
check("2.5 s of black in the middle: 'the picture goes black'", codes(r), ["black"])
check("...and says when", "1.0" in r["problems"][0] or "1 s" in r["problems"][0], True)
r = qa.check(make("blink", vf="drawbox=c=black:t=fill:enable='between(t,1,1.5)'"), PLAN)
check("half a second of black (a blink) is fine", codes(r), [])

r = qa.check(make("frozen", video="color=c=0x406080:size=360x640:rate=30", dur=8.0), dict(PLAN, length=8.0))
check("8 s of a picture that never moves: 'the picture is frozen'", codes(r), ["frozen"])

r = qa.check(make("late", extra_in=(), audio="sine=frequency=330:sample_rate=48000"), PLAN)
check("(the good-sync control)", codes(r), [])
late = work / "late2.mp4"
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-t", "6", "-i", "testsrc2=size=360x640:rate=30",
                "-itsoffset", "0.3", "-f", "lavfi", "-t", "5.7", "-i", "sine=frequency=330:sample_rate=48000",
                "-af", "loudnorm=I=-14:TP=-2,aresample=48000", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                "-movflags", "+faststart", str(late)], check=True)
r = qa.check(late, PLAN)
check("voice starting 0.3 s after the picture: 'picture and voice are not together'", codes(r), ["sync"])

r = qa.check(make("short_voice", adur=4.5), PLAN)
check("voice stopping 1.5 s before the picture: out of step too", codes(r), ["sync"])

r = qa.check(good, dict(PLAN, length=8.0))
check("a 6 s file where 8 s was planned: 'the clip is shorter than planned'", codes(r), ["length"])
check("...in plain words", "shorter" in r["problems"][0], True)
r = qa.check(good, dict(PLAN, length=6.15))
check("...0.15 s off is within the allowed 0.2 s", codes(r), [])

r = qa.check(good, dict(PLAN, w=1080, h=1920))
check("the wrong size: 'the picture is 360x640, not 1080x1920'", (codes(r), "1080x1920" in r["problems"][0]), (["size"], True))
r = qa.check(good, dict(PLAN, fps=25))
check("the wrong speed: frames per second", codes(r), ["fps"])
r = qa.check(make("mpeg4", vcodec=("mpeg4", "-q:v", "5")), PLAN)
check("not H.264 picture: 'the picture is not in the H.264 format'", codes(r), ["codec"])

cut = work / "cut.mp4"
data = good.read_bytes()
cut.write_bytes(data[: len(data) // 2])
r = qa.check(cut, PLAN)
check("a file cut off half way (damaged): found, not crashed", "damaged" in codes(r) or "length" in codes(r), True)
r = qa.check(work / "nothing-here.mp4", PLAN)
check("a missing file: 'the clip file is missing'", codes(r), ["missing"])

# ---- 2. ending mid-word, when word timings are known
words = [{"w": "so", "s": 4.0, "e": 4.3}, {"w": "important", "s": 5.6, "e": 6.4}]
r = qa.check(good, dict(PLAN, words=words, end=6.0))
check("the last word runs 0.4 s past the end: 'the clip ends in the middle of a word'", codes(r), ["midword"])
check("...and names the word", "important" in r["problems"][0], True)
r = qa.check(good, dict(PLAN, words=words, end=6.45))
check("the clip ends after the word: fine", "midword" in codes(r), False)
r = qa.check(good, dict(PLAN, words=[{"w": "ok", "s": 5.5, "e": 6.05}], end=6.0))
check("only 50 ms of the last word cut: fine (under 80 ms)", "midword" in codes(r), False)

# ---- 3. what a re-make can fix, and what it cannot
check("too quiet is fixed by levelling the sound", qa.fixable([{"code": "quiet"}]), "level")
check("out of step is fixed by making the clip again", qa.fixable([{"code": "sync"}]), "remake")
check("silent, black, frozen and mid-word are not fixed by making it again",
      [qa.fixable([{"code": c}]) for c in ("silent", "black", "frozen", "midword")], [None] * 4)

quiet = make("quiet2", level="loudnorm=I=-24:TP=-2")
remakes = []
res = qa.gate(quiet, PLAN, remake=lambda: remakes.append(1))
check("gate: a clip at -24 LUFS is levelled and then passes", (res["ok"], res["fixed"], remakes), (True, ["level"], []))
check("...it is now near -14 LUFS with the peak under -1 dBTP",
      abs(res["measured"]["lufs"] + 14) <= 1.0 and res["measured"]["peak"] <= timing.QA_TRUE_PEAK_MAX_DB, True)
check("...and the picture was not touched (still plays the same length)", abs(res["measured"]["length"] - 6.0) < 0.1, True)

short_tail = make("quiet_short_tail", adur=5.97, level="loudnorm=I=-24:TP=-2")
res = qa.gate(short_tail, PLAN)
check("levelling keeps an already in-sync clip's audio through the final video frame",
      (res["ok"], res["fixed"], abs(res["measured"]["sync_end"]) < 0.02), (True, ["level"], True))

bad = work / "remake_me.mp4"
shutil.copy(late, bad)
res = qa.gate(bad, PLAN, remake=lambda: shutil.copy(good, bad))
check("gate: an out-of-step clip is made again once and then passes", (res["ok"], res["fixed"]), (True, ["remake"]))

bad2 = work / "still_bad.mp4"
shutil.copy(late, bad2)
n = []
res = qa.gate(bad2, PLAN, remake=lambda: n.append(1))
check("gate: when the re-make does not help it is tried only once and the clip is held",
      (res["ok"], len(n), res["fixed"]), (False, 1, ["remake"]))
check("...held, with the reason", res["held"], lambda h: isinstance(h, str) and h.startswith("Held back: "))

silent = make("silent2", audio="anullsrc=r=48000:cl=stereo", level="")
n = []
res = qa.gate(silent, PLAN, remake=lambda: n.append(1))
check("gate: a silent clip is not made again (it would not help), it is held", (n, res["ok"]), ([], False))
check("...'Held back: there is no sound'", res["held"].startswith("Held back: there is no sound"), True)

# ---- 4. the check can never stop a clip
real_probe = qa._probe
qa._probe = lambda *a, **k: 1 / 0
res = qa.gate(good, PLAN, remake=lambda: n.append("x"))
check("a check that breaks: 'not checked', nothing held, no re-make", (res["checked"], res["ok"], res.get("held"), "x" in n),
      (False, None, None, False))
qa._probe = real_probe
res = qa.gate(good, PLAN, remake=lambda: 1 / 0)
check("a re-make that breaks never escapes either", res["checked"] in (True, False), True)
check("held_reason: nothing for a clip that was not checked or passed",
      (qa.held_reason({}), qa.held_reason({"qa": {"checked": False}}), qa.held_reason({"qa": {"checked": True, "ok": True}})),
      (None, None, None))
check("...the reason for a held one", qa.held_reason({"qa": {"checked": True, "ok": False, "held": "Held back: x"}}), "Held back: x")

# ---- 5. a real render passes with nothing found, and what the check costs
from studio import render
src = work / "talk.mp4"
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=14",
                "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000:duration=14", "-af", "volume=-18dB",
                "-c:v", "libx264", "-c:a", "aac", str(src)], check=True)
out_dir = work / "out"
got = render.render_clip(src, out_dir, "c", {"start": 2.0, "end": 12.0, "layout": "blur", "style": "soft", "hook": "", "title": ""},
                         [], 640, 360)
res = qa.check(out_dir / got["file"], qa.plan_for(got, end=12.0))
check("a real 10 s render: checked and nothing found", (res["checked"], res["problems"]), (True, []))
print(f"(the check took {res['secs']:.2f} s of wall time and {res.get('cpu', 0):.2f} s of ffmpeg CPU on a 10 s 1080x1920 clip)")
check("...and is cheap: under 8 s of wall time for a 10 s clip", res["secs"] < 8, True)

# ---- 6. auto-posting skips a held clip, the post says why, and publishing by hand still works
from studio import accounts, auth, config, creators, ctx, db, jobs, plans, posting
plans.limits_for = lambda uid: dict(plans.LIMITS, auto_publish=True)   # auto-posting on this test account's plan
db.init()
alice, _ = auth._create("alice@example.com", "alice", password_hash="x")
with ctx.as_user(alice.id):
    accounts._put({"id": "yt_1", "platform": "youtube", "name": "My channel", "token": "t", "token_time": time.time(),
                   "owner": alice.id, "app": "server", "added": time.time()})
    jd = config.user_dir(alice.id) / "jobs" / "job-qa000001"
    (jd / "clips").mkdir(parents=True)
    held = {"id": "c1", "status": "done", "file": "c1.mp4", "title": "A clip", "score": 90,
            "qa": {"checked": True, "ok": False, "problems": ["the sound is too quiet"], "held": "Held back: the sound is too quiet"}}
    fine = {"id": "c2", "status": "done", "file": "c2.mp4", "title": "B clip", "score": 90, "qa": {"checked": True, "ok": True}}
    unchecked = {"id": "c3", "status": "done", "file": "c3.mp4", "title": "C clip", "score": 90, "qa": {"checked": False}}
    (jd / "job.json").write_text(json.dumps({"id": "job-qa000001", "user": alice.id, "dir": str(jd), "status": "done",
                                             "creator": "cr1", "created": time.time(), "options": {}, "source": {"type": "file"},
                                             "clips": [held, fine, unchecked]}), encoding="utf-8")
    jobs.load_user(alice.id)
    job = jobs.get("job-qa000001")
    real_get, real_log = creators.get, creators.log
    logs = []
    creators.get = lambda cid: dict(creators.DEFAULTS, id=cid, name="S", autopost=True, accounts=["yt_1"], post_min_score=0)
    creators.log = lambda cid, m: logs.append(m)
    for c in job["clips"]:
        posting.on_clip_ready(job, c)
    mine = {p["clip"]: p for p in posting._posts if p["user"] == alice.id}
    check("a held clip is not lined up to post", mine["c1"]["status"], "held")
    check("...the post says why", mine["c1"]["error"], "Held back: the sound is too quiet")
    check("...the clip card shows it (the post is copied onto the clip)",
          next(iter(jobs.get("job-qa000001")["clips"][0]["posts"].values()))["error"], "Held back: the sound is too quiet")
    check("...and the creator's log says so", any("Held back" in m for m in logs), True)
    check("a clip that passed is lined up as before", mine["c2"]["status"], "scheduled")
    check("a clip that was not checked is lined up as before (a broken check never blocks posting)", mine["c3"]["status"], "scheduled")
    posting.on_clip_ready(job, job["clips"][0])
    check("a held clip is held only once per account", sum(1 for p in posting._posts if p["clip"] == "c1"), 1)
    made = posting.enqueue(job, job["clips"][0], ["yt_1"], now=True)
    check("publishing a held clip by hand still works", [p["status"] for p in made], ["scheduled"])
    check("...the held post is replaced, not left beside it", mine["c1"]["status"], "cancelled")
    check("...and a warning is there to show", posting.qa_warning(job["clips"][0]), lambda w: w and "too quiet" in w)
    check("no warning for a clip that passed", posting.qa_warning(job["clips"][1]), None)
    creators.get, creators.log = real_get, real_log

# ---- 7. the pipeline: every clip made is checked, a clip that came out wrong is made again once, a broken check is not an error
with ctx.as_user(alice.id):
    j = jobs.create({"type": "file", "path": "", "name": "t"}, {}, enqueue=False)
    with jobs._lock:
        j.update(status="done", source_path=str(src), duration=14.0, width=640, height=360, creator=None,
                 clips=[{"id": "p1", "status": "queued", "start": 2.0, "end": 8.0, "layout": "blur", "style": "soft", "hook": "", "score": 50},
                        {"id": "p2", "status": "queued", "start": 2.0, "end": 8.0, "layout": "blur", "style": "soft", "hook": "", "score": 50},
                        {"id": "p3", "status": "queued", "start": 2.0, "end": 8.0, "layout": "blur", "style": "soft", "hook": "", "score": 50}])
    creators.log = lambda cid, m: None
    jobs.render_one(j, j["clips"][0], [])
    c = j["clips"][0]
    check("a clip made by the pipeline is checked and passes", (c["status"], c["qa"]["checked"], c["qa"]["ok"], c["qa"]["fixed"]),
          ("done", True, True, []))
    check("...with what was measured kept on the clip", abs(c["qa"]["measured"]["lufs"] + 14) <= 2, True)
    real_render = render.render_clip
    calls = []
    def first_bad(src_, out_dir, name, *a):
        calls.append(name)
        got = real_render(src_, out_dir, name, *a)
        if len(calls) == 1:                     # the first try comes out half as long as planned
            f = Path(out_dir) / got["file"]
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(f), "-t", "3", "-c", "copy", str(f) + ".t.mp4"], check=True)
            os.replace(str(f) + ".t.mp4", f)
        return got
    render.render_clip = first_bad
    jobs.render_one(j, j["clips"][1], [])
    c = j["clips"][1]
    check("a clip that came out the wrong length is made again once and then passes",
          (len(calls), c["status"], c["qa"]["ok"], c["qa"]["fixed"]), (2, "done", True, ["remake"]))
    render.render_clip = real_render
    real_gate = qa.gate
    qa.gate = lambda *a, **k: 1 / 0
    jobs.render_one(j, j["clips"][2], [])
    c = j["clips"][2]
    check("a check that breaks: the clip is still done, marked not checked", (c["status"], c["qa"]["checked"]), ("done", False))
    check("...and so it is not held back", qa.held_reason(c), None)
    qa.gate = real_gate
    creators.log = real_log

print("ALL PASSED" if not fails else f"{len(fails)} failed")
shutil.rmtree(work, ignore_errors=True)
sys.exit(1 if fails else 0)
