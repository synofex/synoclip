"""Live speech and reaction clips: every live stream is heard by the cloud speech service (the server has no speech
model of its own), its language is found from what the service hears, a failure loses no audio, captions come out in
Roman letters, and a big reaction can make a clip on its own. The speech service and the AI are replaced by
stand-ins: nothing outside this machine is touched."""
import os
import sys
import tempfile
import time

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-livespeech-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="", SYNOFEX_AI_KEY_FILE="", SYNOFEX_AI_MODELS="",
                  SYNOFEX_STT_PROVIDER="", SYNOFEX_STT_KEY="", SYNOFEX_STT_KEY_FILE="", SYNOFEX_CREDITS="",
                  SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765")
sys.path.insert(0, ".")
import numpy as np  # noqa: E402

from studio import auth, brain, cloud_asr, creators, credits, ctx, db, jobs, live, render, roman, transcribe  # noqa: E402

db.init()
fails = []
SR = 16000


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


# ================================================================ language names from the speech service
check("language names become short codes", [cloud_asr.lang_code(x) for x in ("Hindi", "urdu", "english", "Punjabi", "hi", "hi-IN", "EN", "", None, "klingon")],
      ["hi", "ur", "en", "pa", "hi", "hi", "en", "", "", ""])
check("with no language in the answer, the letters decide", [cloud_asr.guess_lang([{"w": w}]) for w in ("नमस्ते", "یار", "hello", "123")],
      ["hi", "ur", "en", ""])

# ================================================================ stand-ins
SENT = []          # seconds of audio sent to the cloud, one entry per request
LOCAL = []         # seconds of audio heard any other way (there must be none)
SAY = {"lang": "english", "fail": False, "script": "hello"}


def fake_encode(samples):
    return int(len(samples)).to_bytes(8, "little")       # the stand-in service only needs to know how long it was


def fake_send(body, c, tries=None):
    secs = int.from_bytes(body, "little") / SR
    SENT.append(secs)
    if SAY["fail"]:
        raise cloud_asr.CloudError("HTTP 503: down for a test")
    return {"language": SAY["lang"], "duration": secs,
            "words": [{"word": SAY["script"], "start": i + 0.1, "end": i + 0.6} for i in range(int(secs))]}


def fake_local(audio, on_progress=None, cloud=True):
    LOCAL.append(len(audio) / SR)
    return [{"w": "local", "s": i + 0.1, "e": i + 0.6} for i in range(int(len(audio) / SR))]


cloud_asr.encode = fake_encode
cloud_asr._send = fake_send
transcribe.transcribe = fake_local
NOTES = []
live.alerts.notify = lambda text, *a, **k: NOTES.append(text)
real_out = credits.out

ME = auth.local_user().id
cloud_asr.save("groq", "whisper-large-v3-turbo", "", "gsk_test_key_123456789")
check("cloud speech is set up for the test", cloud_asr.enabled(), True)

rng = np.random.default_rng(7)


def noise(seconds):
    """Talking-loud sound with a quiet dip every 5 s, so pieces can be cut between words."""
    x = rng.normal(0, 3000, int(seconds * SR))
    for t in range(0, int(seconds), 5):
        x[t * SR: t * SR + SR // 5] *= 0.02
    return np.clip(x, -32768, 32767).astype(np.int16)


def session(**over):
    with ctx.as_user(ME):
        job = jobs.create({"type": "live", "url": "https://twitch.tv/x", "name": "GTA RP live"}, {}, enqueue=False, kind="live")
    s = live.Session(job, {**creators.DEFAULTS, **over})
    s.PICK_EVERY = 0           # decide afresh on every piece (the real one waits a few seconds between looks)
    return s


def feed(s, seconds):
    data = noise(seconds).tobytes()
    with s.lock:
        s.pending += data
        s.samples += len(data) // 2


def drain(s, rounds=400):
    """Run the transcription step the way the live loop does, until nothing more can be done right now."""
    idle = 0
    for _ in range(rounds):
        if s._transcribe_step():
            idle = 0
        elif s._cloud is None:
            idle += 1
            if idle >= 2:
                return
    raise AssertionError("transcription never settled")


def run(s, fn):
    with ctx.as_user(ME):
        return fn()


# ================================================================ English: heard by the cloud, piece after piece
SENT.clear(); LOCAL.clear(); SAY.update(lang="english", fail=False, script="hello")
s = session()
feed(s, 90)
run(s, lambda: drain(s))
check("an English stream is heard by the cloud", (s.lang, s.job["lang"], s.speech), ("en", "en", "cloud"))
check("...piece after piece, about 25 seconds each", len(SENT) >= 3 and all(20 <= x <= 28 for x in SENT), True)
check("...with nothing heard any other way", LOCAL, [])
s._publish()
check("the live card says which language and which engine", (s.job["live"]["speech"], s.job["live"]["lang"]), ("cloud", "en"))
s = session(live_speech="local")
SENT.clear(); LOCAL.clear()
feed(s, 60)
run(s, lambda: drain(s))
check("an old 'this computer' setting is heard by the cloud too", (len(SENT) >= 2, LOCAL, s.speech), (True, [], "cloud"))

# ================================================================ auto: Hindi stays in the cloud
SENT.clear(); LOCAL.clear(); SAY.update(lang="Hindi", script="नमस्ते")
s = session()
feed(s, 100)
run(s, lambda: drain(s))
check("auto: a Hindi stream stays in the cloud", (s.lang, s.job["lang"], s.speech), ("hi", "hi", "cloud"))
check("...in pieces of about 25 seconds", bool(SENT) and all(20 <= x <= 28 for x in SENT), True)
check("...with nothing heard on this computer", LOCAL, [])
check("...and the words keep their own script for the AI judge", roman.needs_roman(s.words[0]["w"]), True)
s.ended = True
run(s, lambda: drain(s))
check("at the end of the stream every second is written down", round(s.t_done, 2), 100.0)
check("...all of it by the cloud", round(sum(SENT), 2), 100.0)
s._publish()
check("the card shows Hindi and cloud speech", (s.job["live"]["speech"], s.job["live"]["lang"]), ("cloud", "hi"))

# ================================================================ a cloud failure loses no audio
SENT.clear(); LOCAL.clear(); SAY.update(lang="english", fail=True)
s = session()
feed(s, 60)
with s.lock:
    had = len(s.pending)
run(s, lambda: drain(s))
with s.lock:
    kept = len(s.pending)
check("the cloud fails: the audio is kept to be sent again", (kept, LOCAL, s._cloud_retry > 0), (had, [], True))
SAY.update(fail=False)
s._cloud_retry = 0
run(s, lambda: drain(s))
with s.lock:
    left = len(s.pending)
check("...and it is heard as soon as the service answers again", (left < had, bool(s.words)), (True, True))
cloud_asr._down.clear()

# ================================================================ no cloud speech set up, or out of credits: nothing heard
LOGGED = []
real_log = creators.log
creators.log = lambda cid, text, *a, **k: LOGGED.append(text)
cloud_asr.disable()
SENT.clear(); LOCAL.clear()
s = session()
feed(s, 60)
run(s, lambda: drain(s))
with s.lock:
    left = len(s.pending)
check("no cloud speech set up: nothing is sent, the audio is let go, and the studio's log says why once",
      (SENT, LOCAL, left < SR * 2 * 8, len([t for t in LOGGED if "No speech-to-text" in t]), s.speech), ([], [], True, 1, "off"))
cloud_asr.save("groq", "whisper-large-v3-turbo", "", None)

credits.out = lambda uid, ai=True: True
LOGGED.clear()
s = session()
SENT.clear()
feed(s, 60)
run(s, lambda: drain(s))
with s.lock:
    left = len(s.pending)
check("out of credits: nothing is sent, the audio is let go, and the studio's log says why once",
      (SENT, left < SR * 2 * 8, len([t for t in LOGGED if "No speech-to-text" in t]), s.speech), ([], True, 1, "off"))
creators.log = real_log
JUDGED, SIGNALS = [], []
brain.judge_transcript = lambda *a, **k: (JUDGED.append(1), ([], 0))[1]
brain.judge_signals = lambda *a, **k: (SIGNALS.append(1), ([{"start": 0, "end": 1, "score": 99, "reason": "x"}], 0))[1]
s.db = [-30.0] * 300
s.db[250:253] = [-3.0] * 3
s.samples = 300 * SR
s.words = [{"w": "word", "s": float(i), "e": i + 0.5} for i in range(200, 300)]
s.t_done = 300.0
run(s, lambda: s._ai_check_inner((220, 270), "Jump"))
check("out of credits: neither judge is asked", (JUDGED, SIGNALS, s.verdicts[-1]["result"]), ([], [], "Paused"))
credits.out = real_out

# ================================================================ captions for Hindi and Urdu come out in Roman letters
DRAWN = {}


def fake_render(src, out_dir, cid, clip, words, w, h):
    DRAWN.update(words=words, hook=clip.get("hook"))
    return {"file": "x.mp4"}


render.render_clip = fake_render
brain.ask_ai = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("The AI is not set up on this server."))
for lang, said in (("hi", "अरे भाई ये क्या हुआ यार"), ("ur", "یار یہ کیا ہے بھائی")):
    s = session()
    s.job.update(lang=lang, width=1280, height=720)
    words = [{"w": w, "s": 10 + i * 0.5, "e": 10.4 + i * 0.5} for i, w in enumerate(said.split())]
    clip = {"id": "clip001", "start": 9.0, "end": 14.0, "src": str(s.dir / "clips" / "x.ts"), "src_offset": 0.0,
            "hook": said.split()[0] + " " + said.split()[1], "title": "t", "description": "", "hashtags": [], "score": 90,
            "version": 0}
    s.job["clips"].append(clip)
    run(s, lambda: jobs.render_one(s.job, clip, words))
    check(f"{lang}: the live clip rendered", clip.get("status"), "done")
    check(f"{lang}: every caption word is in Roman letters", [w["w"] for w in DRAWN["words"] if roman.needs_roman(w["w"])], [])
    check(f"{lang}: ...and none were dropped", len(DRAWN["words"]), len(words))
    check(f"{lang}: the hook is in Roman letters", roman.needs_roman(DRAWN["hook"]), False)

# AI answers that keep the script are still spelled out
brain.ask_ai = lambda prompt, schema=None, purpose="": ([x for x in prompt.split("\n") if ": " in x and x[0].isdigit()] and
                                                        [x.split(": ", 1)[1] for x in prompt.split("\n") if x[:1].isdigit() and ": " in x], "m", 5)
words = [{"w": w, "s": i * 0.5, "e": i * 0.5 + 0.4} for i, w in enumerate("अरे भाई ये क्या हुआ".split())]
out = brain.english_captions(words, "hi", "")
check("hi: an AI that leaves Devanagari is overruled", [w["w"] for w in out if roman.needs_roman(w["w"])], [])

# ================================================================ reaction-led clips
brain.ask_ai = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("The AI is not set up on this server."))
SIG = {"moments": [], "calls": 0}


def fake_signals(z, chat, start, now):
    SIG["calls"] += 1
    SIG["z"] = (len(z), start)
    return list(SIG["moments"]), 10


brain.judge_signals = fake_signals
WORDS_JUDGE = {"cands": []}
brain.judge_transcript = lambda *a, **k: (list(WORDS_JUDGE["cands"]), 10)


def reaction_session(peak_db=-3.0, words=True, **over):
    s = session(**over)
    s.db = list(-30.0 + rng.normal(0, 1.0, 400))
    if peak_db is not None:
        s.db[250:253] = [peak_db] * 3
    s.samples = 400 * SR
    s.t_done = 400.0
    s.words = [{"w": "yo", "s": 225.0 + i * 3, "e": 225.4 + i * 3} for i in range(4)] if not words else \
        [{"w": f"w{i}", "s": 200.0 + i, "e": 200.5 + i} for i in range(0, 100, 2)]
    s.added = []
    s._add_clip = lambda c: (s.added.append(c), s.job["clips"].append(c))
    return s


SIG["moments"] = [{"start": 248, "end": 256, "score": 91, "reason": "Screaming"}]
s = reaction_session(words=False)
run(s, lambda: s._ai_check_inner((220, 270), "Jump: loudness +300%"))
c = s.added[0] if s.added else {}
check("a big reaction with few words makes a clip", (len(s.added), s.verdicts[-1]["result"]), (1, "Clipped: strong reaction 91"))
check("...ending a few seconds after the peak, starting about 20 s before it", (c.get("end"), c.get("start")),
      lambda x: 255 <= x[0] <= 259 and 228 <= x[1] <= 236 and 15 <= x[0] - x[1] <= 60)
check("...marked as picked by the reaction", (c.get("judges"), c.get("reason")),
      ({"words": None, "reaction": 91, "why": "Strong reaction"}, "Picked by reaction: Screaming"))
check("...with a hook and a title even without words", (c.get("hook"), c.get("category"), bool(c.get("title"))), ("WAIT FOR IT", "shock", True))
check("...and the reaction judge saw the window", SIG["z"], (51, 220))

SIG["calls"] = 0
WORDS_JUDGE["cands"] = [{"start": 210, "end": 240, "score": 55, "ai_score": 55, "reason": "game dialogue", "title": "x", "hook": "x"}]
s = reaction_session(words=True)
run(s, lambda: s._ai_check_inner((200, 300), "Jump"))
c = s.added[0] if s.added else {}
check("when the words judge says no, a strong reaction still clips", (len(s.added), (c.get("judges") or {}).get("words")), (1, 55))
check("...with clean edges: starting just before a word and ending just after one, never inside a word",
      (c.get("start"), c.get("end")), lambda x: any(0 < w["s"] - x[0] <= 0.15 for w in s.words)
      and any(0 < x[1] - w["e"] <= 0.31 for w in s.words) and not any(w["s"] < t < w["e"] for w in s.words for t in x))
WORDS_JUDGE["cands"] = []

SIG["moments"] = [{"start": 248, "end": 256, "score": 70, "reason": "Loud"}]
s = reaction_session(words=False)
run(s, lambda: s._ai_check_inner((220, 270), "Jump"))
check("below the reaction strength needed: no clip", (s.added, s.verdicts[-1]["result"]), ([], "Not clipped: reaction 70 (needs 85)"))
s = reaction_session(words=False, reaction_min=60)
run(s, lambda: s._ai_check_inner((220, 270), "Jump"))
check("...but it is with a lower setting", len(s.added), 1)

SIG["moments"] = [{"start": 248, "end": 256, "score": 95, "reason": "Loud"}]
SIG["calls"] = 0
s = reaction_session(words=False, reaction_clips=False)
run(s, lambda: s._ai_check_inner((220, 270), "Jump"))
check("with Clip big reactions off: no reaction clip and no reaction judge", (s.added, SIG["calls"]), ([], 0))

s = reaction_session(peak_db=None, words=False)
run(s, lambda: s._ai_check_inner((220, 270), "Jump"))
check("no strong jump in the stretch: the reaction judge is not asked", (s.added, SIG["calls"], s.verdicts[-1]["result"]),
      ([], 0, "Skipped: nobody talking"))

s = reaction_session(words=False)
s.job["clips"].append({"start": 200.0, "made_at": time.time() - 7200, "score": 80})
run(s, lambda: s._ai_check_inner((220, 270), "Jump"))
check("a reaction clip keeps the minimum gap between clips", (s.added, s.verdicts[-1]["result"]), ([], "Too close to the last clip"))

s = reaction_session(words=False, live_per_hour=1)
s.job["clips"].append({"start": 10.0, "made_at": time.time(), "score": 80})
SIG["calls"] = 0
run(s, lambda: s._ai_check_inner((220, 270), "Jump"))
check("...and the most clips per hour", (s.added, SIG["calls"]), ([], 0))

# the clip window on its own: a peak right at the end of what was recorded, and the studio's lengths
s = reaction_session(words=False, min_len=30, max_len=40)
s.samples = 254 * SR
run(s, lambda: s._ai_check_inner((220, 270), "Jump"))
c = s.added[0] if s.added else {}
check("the clip never ends after the recording, and keeps the shortest length", (c.get("end"), round(c.get("end", 0) - c.get("start", 0), 2)),
      lambda x: x[0] <= 254 and x[1] >= 30)

print("\n" + ("FAILED: " + ", ".join(fails) if fails else "all live speech checks passed"))
sys.exit(1 if fails else 0)
