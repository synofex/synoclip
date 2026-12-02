"""The clip finder never comes back empty-handed from a real video: a strict AI or a strict second editor can lower
a clip's score, but the best moments are still kept (honestly labelled as weaker picks), and the cost of each
video's AI and speech is counted in dollars."""
import os
import sys
import tempfile

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-find-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="", SYNOFEX_AI_KEY_FILE="")
sys.path.insert(0, ".")
import numpy as np  # noqa: E402

from studio import auth, brain, credits, ctx, db, usage  # noqa: E402

db.init()
fails = []


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


words = [{"w": f"word{i}", "s": i * 0.5, "e": i * 0.5 + 0.4} for i in range(1200)]     # ten minutes of speech
db_ = np.zeros(600)


def moment(start, score, parts=7):
    return {"start": start, "end": start + 30, "score": score, "hook": "WOW", "title": "t", "description": "d",
            "hashtags": ["a"], "category": "funny", "reason": "r", "highlight_words": [], "hook_strength": parts,
            "emotion": parts, "payoff": parts, "shareability": parts, "standalone": parts}


def fake(first, review):
    def ask(prompt, schema=None, purpose=""):
        usage.record(900, 100, purpose, "m")
        if "final editor" in prompt:
            return review(prompt), "m", 1000
        return first, "m", 1000
    return ask


u, _ = auth._create("find@example.com", "F", password_hash="x")
with ctx.as_user(u.id):
    # 1. a harsh editor that rejects everything no longer leaves the video empty
    brain.ask_ai = fake([moment(10, 70), moment(100, 68), moment(200, 66), moment(300, 64)],
                        lambda p: [{"n": i, "keep": 0, "score": 40, "why": "meh"} for i in range(p.count("<clip "))])
    clips, info = brain.find_clips(words, db_, 600.0, "T", "U", max_clips=6)
    check("a harsh editor no longer empties the video: the best three are kept", len(clips), 3)
    check("...and they are labelled as weaker picks", all(c.get("weak") and c["reason"].startswith("Weaker pick") for c in clips), True)
    check("...and the note says so", "weaker" in info["note"], True)

    # 2. the editor only throws out what is clearly broken
    brain.ask_ai = fake([moment(10, 80, 8), moment(100, 78, 8), moment(200, 76, 8)],
                        lambda p: [{"n": 0, "keep": 1, "score": 85, "why": "great"}, {"n": 1, "keep": 0, "score": 20, "why": "broken"},
                                   {"n": 2, "keep": 1, "score": 75, "why": "good"}])
    clips, info = brain.find_clips(words, db_, 600.0, "T", "U", max_clips=6)
    starts = sorted(int(c["start"]) for c in clips)
    check("a clip the editor finds broken is dropped, good ones stay strong", (len([c for c in clips if not c.get("weak")]), 100 in starts), (2, False))

    # 3. the AI finds nothing at all in a real video: the liveliest parts, marked weaker
    brain.ask_ai = fake([], lambda p: [])
    clips, info = brain.find_clips(words, db_, 600.0, "T", "U", max_clips=6)
    check("an AI that finds nothing still leaves the liveliest parts", (len(clips) >= 1, all(c.get("weak") for c in clips)), (True, True))

    clips, _ = brain.find_clips(words, db_, 600.0, "T", "U", max_clips=20, quality_only=True)
    check("AI decides does not add fallback clips to fill a quota", clips, [])
    brain.ask_ai = fake([moment(15 + i * 58, 80, 9) for i in range(9)],
                        lambda p: [{"n": i, "keep": 1, "score": 80, "why": "clear payoff"} for i in range(p.count("<clip "))])
    clips, _ = brain.find_clips(words, db_, 600.0, "T", "U", max_clips=20, quality_only=True)
    check("AI decides keeps more than three equally strong clips", len(clips), 9)
    check("quality-only clips contain no weaker picks", any(c.get("weak") for c in clips), False)

    # 4. what a video costs
    credits.save_settings({"default_in": 1.0, "default_out": 2.0, "stt_usd_per_min": 0.006})
    usage.set_context(None, "A video", "job-cost-1")
    usage.record(1_000_000, 500_000, "Video: finding clips", "m")
    usage.speech_used(600)
    c = usage.job_cost("job-cost-1")
    check("a video's AI and speech cost are counted in dollars", (c["tokens_in"], c["ai_usd"], c["speech_min"], c["speech_usd"], c["usd"]),
          (1_000_000, 2.0, 10.0, 0.06, 2.06))
    check("and the tally is cleared once read", usage.job_cost("job-cost-1"), {})


# ---- 5. what people see, and whether a long video may start
from studio import plans  # noqa: E402
credits.save_settings({"enabled": True, "markup": 2.0, "usd_per_credit": 0.01, "stt_usd_per_min": 0.006})
from studio import config  # noqa: E402
config.ACCOUNTS = True
p, _ = auth._create("plain@example.com", "P", password_hash="x")
with ctx.as_user(p.id):
    b = usage.brief()
    check("a normal user sees SynoClips AI, never the service or model", (b["provider"], b["model"]), ("SynoClips AI", ""))
    check("charges use plain words", (credits.friendly("Speech to text (cloud)"), credits.friendly("Video: editor review")),
          ("Processing the video", "Finding the best moments"))
with db.engine.begin() as c:
    c.execute(db.users.update().where(db.users.c.id == p.id).values(is_admin=True))
with ctx.as_user(p.id):
    usage._brief.clear()
    check("an admin still sees the real service", usage.brief()["provider"] != "SynoClips AI", True)
    check("an admin is never stopped", credits.check_video(p.id, 300 * 60), None)


# ---- 6. no plans: every account has this server's own limits, and nobody brings their own key
from studio import ai, cloud_asr, jobs  # noqa: E402
free_u, _ = auth._create("free@example.com", "F", password_hash="x")
lim = plans.limits_for(free_u.id)
check("every account: the same limits, the server's own", (lim["max_video_min"], lim["max_clips"], lim["auto_publish"], lim["storage_gb"]),
      (600, 20, True, None))
with ctx.as_user(free_u.id):
    j = jobs.create({"type": "url", "url": "https://www.youtube.com/watch?v=x", "name": "v"}, {"max_clips": 12}, enqueue=False)
check("the clips asked for are made (up to 20)", j["options"]["max_clips"], 12)
own_u, _ = auth._create("own@example.com", "O", password_hash="x")
cloud_asr.save("groq", "", "", "server-key-123456789")          # the server's own speech key, under no account
with ctx.as_user(own_u.id):
    check("every account uses the server's speech key (own keys were removed)", cloud_asr.current()["key"], "server-key-123456789")
    check("...and the server's AI", ai.own_user(), None)

print("ALL PASSED" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
