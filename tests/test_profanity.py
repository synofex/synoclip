"""Bad words: finding them (English, Hindi and Urdu, spelling tricks, whole words only), how much of a clip they
take up, a moment with too much swearing skipped for the next best one (videos and live), masked captions, the
beep's ffmpeg steps (and, when ffmpeg is here, a real beep over a real clip), and the settings. No AI, no network."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-bleep-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", GOOGLE_CLIENT_ID="",
                  GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="", SYNOFEX_CREDITS="")
sys.path.insert(0, ".")
import numpy as np  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from studio import brain, creators, ctx, db, editor, jobs, live, profanity as P, render, server  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def W(*texts, start=0.0, step=0.5, length=0.4):
    return [{"w": t, "s": round(start + i * step, 3), "e": round(start + i * step + length, 3)} for i, t in enumerate(texts)]


bad = lambda t: P.is_bad(t)                                                       # noqa: E731

# ---- matching
check("English: plain, capitals, punctuation around it", [bad(x) for x in ("fuck", "Shit", "BITCH!", "asshole,", "motherfucker.")], [True] * 5)
check("letters said longer: fuuuuck, shiiit, chutiyaaa, gaaaandu", [bad(x) for x in ("fuuuuck", "shiiit", "shiit", "chutiyaaa", "gaaaandu")], [True] * 5)
check("spelling tricks: f*ck, f**k, s**t, sh!t, a$$hole, 5hit, f***ing", [bad(x) for x in ("f*ck", "f**k", "s**t", "sh!t", "a$$hole", "5hit", "f***ing")], [True] * 7)
check("YouTube's own blanked-out word [ __ ]", (bad("[ __ ]"), bad("__")), (True, True))
check("whole words only: class, assume, Scunthorpe, pussycat, cocktail, assassin, hello, shiitake",
      [bad(x) for x in ("class", "assume", "Scunthorpe", "pussycat", "cocktail", "assassin", "hello", "shiitake", "classic", "grass")], [False] * 10)
check("Roman Hindi and Urdu: bc, mc, bkl, chutiya, chutiye, bhenchod, behenchod, bhanchod, madarchod, gandu, harami, bsdk, kanjar",
      [bad(x) for x in ("bc", "MC", "bkl", "chutiya", "chutiye", "bhenchod", "behenchod", "bhanchod", "madarchod", "gandu", "harami", "bsdk", "kanjar")], [True] * 13)
check("everyday words that only sound close are left alone: chod (leave), chhut, kutta (dog), sala, land, laura, kutte",
      [bad(x) for x in ("chod", "chhut", "kutta", "sala", "land", "laura", "kutte", "kutti", "maa", "teri")], [False] * 10)
check("kutiya (used as abuse) is caught", bad("kutiya"), True)
check("short English words are only caught as written: faag (a Holi song), nigaah (a look) are fine", (bad("faag"), bad("nigaah"), bad("fag")), (False, False, True))
check("Devanagari: चूतिया, भोसड़ीके (with and without the dot), मादरचोद, लंड, गांडू",
      [bad(x) for x in ("चूतिया", "भोसड़ीके", "भोसडीके", "मादरचोद", "लंड", "गांडू", "हरामी।")], [True] * 7)
check("Urdu letters: چوتیا, حرامی, مادرچود, گانڈو, کنجر", [bad(x) for x in ("چوتیا", "حرامی", "مادرچود", "گانڈو", "کنجر")], [True] * 5)
check("ordinary Hindi and Urdu words are not caught", [bad(x) for x in ("नमस्ते", "भाई", "यार", "کیا", "ہے", "दोस्त")], [False] * 6)
got = P.find(W("arre", "teri", "maa", "ki", "yaar"))
check("phrase: teri maa ki (all three words)", [s["word"] for s in got], ["teri", "maa", "ki"])
check("the same words apart are not the phrase", P.find(W("teri", "baat", "maa", "ki", "yaad")), [])
check("phrase in Devanagari: तेरी माँ की", len(P.find(W("तेरी", "माँ", "की"))), 3)
check("phrase split in two: bahan chod; chod do (leave it) is fine", (len(P.find(W("bahan", "chod"))), P.find(W("chod", "do", "yaar"))), (2, []))
check("a word with a space in it (merged in the editor) is still checked", len(P.find(W("bhen chod"))), 1)
sp = P.find(W("hello", "this", "fucking", "game"))
check("find gives each bad word's place and time", sp, [{"i": 2, "start": 1.0, "end": 1.4, "word": "fucking"}])
check("the studio's own words are beeped too (and phrases)",
      ([s["word"] for s in P.find(W("so", "noob", "dummy", "head"), extra=["noob", "dummy head"])], bad("noob")), (["noob", "dummy", "head"], False))
check("own words: a typed line, cleaned, at most 100", (P.clean_extra(" Noob , ,DUMMY  head,noob"), len(P.clean_extra([f"w{i}" for i in range(150)]))),
      (["noob", "dummy head"], 100))
check("a word with no timing is skipped, never an error", P.find([{"w": "fuck"}, {"w": "shit", "s": 1, "e": 1.2}])[0]["word"], "shit")

# ---- how much of a clip is swearing
s1 = [{"start": 10.0, "end": 10.1}]
check("a short word counts as 0.3 s", round(P.share(s1, 0, 10.3 + 0.0) * 10.3, 3), 0.3)
check("overlapping words are counted once", round(P.share([{"start": 1, "end": 2}, {"start": 1.5, "end": 2.5}], 0, 10), 3), 0.15)
check("only the part inside the clip counts", round(P.share([{"start": -1, "end": 1}, {"start": 9.5, "end": 12}], 0, 10), 3), 0.15)
check("an empty or zero-length clip is 0", (P.share([], 0, 10), P.share(s1, 5, 5)), (0.0, 0.0))
many = [{"start": i * 0.5, "end": i * 0.5 + 0.3} for i in range(200)]
check("150 words of 0.3 s in a 100 s clip: 45%, over 40", (round(P.share(many[:150], 0, 100) * 100), P.too_much(many[:150], 0, 100, 40)), (45, 45))
check("at 40% or under it is kept; a limit of 0 never skips", (P.too_much(many[:130], 0, 100, 40), P.too_much(many, 0, 100, 0)), (0, 0))
check("the note is plain words", P.skipped_note(52), "Skipped 1 moment: too much swearing (52% of the clip)")

# ---- the 40% rule when clips are picked: the next best moment takes the place
sw = ["fuck", "chutiya", "shit", "bhenchod", "madarchod", "bitch", "harami", "gandu", "bc", "fucking"]
clean = ["this", "round", "was", "honestly", "the", "best", "one", "we", "played", "today"]
words = []
for k in range(30):                       # 10-word sentences, 0.4 s a word: 0..40 s swearing, 40..120 s clean
    pool = sw if k < 10 else clean
    for i, t in enumerate(pool):
        s = round((k * 10 + i) * 0.4, 2)
        words.append({"w": t + ("." if i == 9 else ""), "s": s, "e": round(s + 0.35, 2)})
cands = [{"start": 0.0, "end": 39.9, "score": 96, "hook": "WOW", "title": "Swear storm", "reason": "r", "category": "funny"},
         {"start": 40.0, "end": 79.9, "score": 90, "hook": "BEST", "title": "Clean one", "reason": "r", "category": "funny"},
         {"start": 80.0, "end": 119.9, "score": 85, "hook": "MORE", "title": "Clean two", "reason": "r", "category": "funny"}]
saved = brain.ask_ai, brain.review_clips, brain.weak_because
brain.ask_ai = lambda prompt, schema=None, purpose="": (json.loads(json.dumps(cands)), "test-model", 10)
brain.review_clips = lambda pool, *a, **k: (pool, 0)
brain.weak_because = lambda *a, **k: ""
told = []
try:
    job = {"bleep": P.job_settings()}
    got, _ai = brain.find_clips(words, np.zeros(130, dtype=np.float32), 120.0, "t", "u", 1, 15, 60, print,
                                reject=jobs.swear_check(job, words, told.append))
    check("the best moment is mostly swearing: skipped, the next best is made instead", [c["title"] for c in got], ["Clean one"])
    check("...and the activity says so once, in plain words", (len(told), told and told[0].startswith("Skipped 1 moment: too much swearing (")
                                                                and told[0].endswith("% of the clip)")), (1, True))
    got2, _ = brain.find_clips(words, np.zeros(130, dtype=np.float32), 120.0, "t", "u", 1, 15, 60, print,
                               reject=jobs.swear_check({"bleep": dict(P.job_settings(), skip=0)}, words, told.append))
    check("a limit of 0 never skips", [c["title"] for c in got2], ["Swear storm"])
    check("a video made before this (no settings) never skips", jobs.swear_check({}, words, told.append), None)
finally:
    brain.ask_ai, brain.review_clips, brain.weak_because = saved

s = live.Session.__new__(live.Session)
s.job, s.words, s.verdicts = {"bleep": P.job_settings(), "creator": None}, words, []
v = {}
check("live: a stretch with too much swearing is not clipped, and the card says why",
      (s._too_much_swearing(0.0, 39.9, v), s._too_much_swearing(40.0, 79.9, v), s.verdicts[-1]["result"].startswith("Skipped 1 moment")),
      (True, False, True))

# ---- captions
spans = P.find(W("what", "the", "fuck", "chutiya", "bro"))
check("masked: first letter and stars, punctuation kept", (P.mask("chutiya"), P.mask("fuck!"), P.mask("Shit,"), P.mask("a")), ("c******", "f***!", "S***,", "a*"))
cw = P.caption_words(W("what", "the", "fuck", "CHUTIYA", "bro"), spans, "mask")
check("captions: mask (default)", [w["w"] for w in cw], ["what", "the", "f***", "C******", "bro"])
check("captions: hide leaves the word out", [w["w"] for w in P.caption_words(W("what", "the", "fuck", "chutiya", "bro"), spans, "hide")], ["what", "the", "bro"])
check("captions: show leaves them as said", [w["w"] for w in P.caption_words(W("what", "the", "fuck", "chutiya", "bro"), spans, "show")],
      ["what", "the", "fuck", "chutiya", "bro"])
heard = W("kya", "चूतिया", "hai", start=10)               # heard in Devanagari, captioned in Roman letters
shown = W("kya", "chutiya", "hai", start=10)
pl, cap = jobs.bleep_for({"bleep": P.job_settings()}, {"start": 9.0, "end": 20.0}, heard, [dict(w, s=w["s"] - 9, e=w["e"] - 9) for w in shown], off=9.0)
check("a clip: the word heard in Hindi letters is beeped, the Roman caption is masked",
      (pl and [(round(x["start"], 2), x["word"]) for x in pl["spans"]][:1], [w["w"] for w in cap]), ([(1.5, "चूतिया")], ["kya", "c******", "hai"]))
pl2, cap2 = jobs.bleep_for({"bleep": P.job_settings()}, {"start": 9.0, "end": 20.0, "bleep": False}, heard, shown, off=9.0)
check("the clip's own switch turns it off", (pl2, cap2 is shown), (None, True))
pl3, _ = jobs.bleep_for({"bleep": P.job_settings()}, {"start": 9.0, "end": 20.0, "bleep_edits": {"10.50": False, "11.00": True}}, heard, [], off=9.0)
check("single words: un-beep one, beep another", [round(x["start"], 2) for x in pl3["spans"]], [2.0])
check("a video made before this is left as it was", jobs.bleep_for({}, {"start": 0, "end": 5}, heard, shown), (None, shown))
check("beep choices are kept by a word's start, 2 decimals", P.clean_marks({"1.234": True, "5": False}), {"1.23": True, "5.00": False})


def raises(fn):
    try:
        fn()
    except (ValueError, Exception):  # noqa: BLE001
        return True
    return False


check("beep choices: bad keys or values are refused", [raises(lambda v=v: P.clean_marks(v)) for v in ({"x": True}, {"1": "yes"}, {"-1": True}, [1])], [True] * 4)

# ---- the beep's sound steps
parts = P.beeps([(1.0, 1.05), (1.1, 1.3), (2.0, 2.9), (5.0, 5.5)], 5.2)
check("near words get one beep; a beep is 0.12 to 0.45 s, never past the clip's end",
      parts, [(1.0, 1.3, 0.3), (2.0, 2.9, 0.45), (5.0, 5.2, 0.2)])
check("a tiny word still gets a 0.12 s beep", P.beeps([(1.0, 1.04)], 10)[0][2], 0.12)
g, extra = P.audio_graph([(1.0, 1.3), (2.0, 2.2)], 3.0, "beep", "al", "a")
check("a few words: one filter graph, no extra files", (extra, g.count("sine="), "amix=inputs=3" in g, "normalize=0" in g, "eval=frame" in g,
                                                          "afade=t=in" in g and "afade=t=out" in g, g.endswith("[a]")), ([], 2, True, True, True, True, True))
check("the voice fades over 15 ms around the word (no clicks)", "*66.67,0,1)" in g, True)
check("silence only: no beep", ("sine=" in P.audio_graph([(1.0, 1.3)], 3.0, "silence", "al", "a")[0]), False)
tmpw = Path(tempfile.mkdtemp(prefix="pc-bl-"))
old = P.FILTER_MOST
P.FILTER_MOST = 60
lots = [(i * 0.5, i * 0.5 + 0.2) for i in range(80)]
g2, extra2 = P.audio_graph(lots, 41.0, "beep", "al", "a", tmpw, 1)
check("many words: a small sound file carries the beeps, the command stays short",
      (extra2, (tmpw / "bleep.wav").is_file(), len(g2) < 800, "amultiply" in g2), (["-i", "bleep.wav"], True, True, True))
import wave  # noqa: E402
with wave.open(str(tmpw / "bleep.wav")) as f:
    info = (f.getnchannels(), f.getframerate(), round(f.getnframes() / f.getframerate()))
    fr = np.frombuffer(f.readframes(f.getnframes()), dtype=np.int16).reshape(-1, 2)
check("the file: 2 channels, 1000 values a second, the whole clip", info, (2, 1000, 42))
check("...the voice is 0 inside a word and 1 outside, the beep the other way",
      (int(fr[100, 0]), int(fr[300, 0]), int(fr[100, 1]), int(fr[300, 1])), (0, 32767, 32767, 0))
check("mono sound stays mono (no quieter spread over two channels)", ("channel_layouts=mono" in P.audio_graph([(1, 1.2)], 3, "beep", "a0", "a", channels=1)[0]), True)


# ---- a real beep, when ffmpeg is here
def pcm(path, ch):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-f", "f32le", "-ac", str(ch), "-ar", "48000", "-"], capture_output=True).stdout
    return np.frombuffer(raw, dtype=np.float32)[0::ch]


def peak_hz(x, a, b):
    seg = x[int(a * 48000):int(b * 48000)]
    return float(np.fft.rfftfreq(len(seg), 1 / 48000)[np.abs(np.fft.rfft(seg)).argmax()]) if len(seg) else 0.0


rms = lambda x, a, b: float(np.sqrt((x[int(a * 48000):int(b * 48000)] ** 2).mean()))    # noqa: E731
if shutil.which("ffmpeg") and shutil.which("ffprobe"):
    work = Path(tempfile.mkdtemp(prefix="pc-blr-"))
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=300:sample_rate=48000:duration=2",
                    "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-filter_complex", "[0][1]concat=n=2:v=0:a=1,atrim=0:3[a]",
                    "-map", "[a]", "-ac", "2", str(work / "in.wav")], check=True)
    ok = True
    for many_words in (False, True):
        P.FILTER_MOST = 0 if many_words else 60
        g, extra = P.audio_graph([(1.0, 1.3)], 3.0, "beep", "a0", "a", work, 1, channels=2)
        p = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", "in.wav", *extra, "-filter_complex", "[0:a]anull[a0];" + g,
                            "-map", "[a]", "out.wav"], cwd=work, capture_output=True, text=True)
        x, x0 = pcm(work / "out.wav", 2), pcm(work / "in.wav", 2)
        how = "a small sound file" if many_words else "filters"
        check(f"3 s of tone and silence, one beep ({how}): it plays, and is exactly as long as before",
              (p.returncode, round(len(x) / 48000, 2)), (0, round(len(x0) / 48000, 2)))
        if p.returncode:
            print(p.stderr[-600:])
            continue
        check(f"...the word is replaced by a 1000 Hz beep, about -19 dB ({how})",
              (round(peak_hz(x, 1.05, 1.25)), round(20 * np.log10(rms(x, 1.05, 1.25)))), (1000, -19))
        check(f"...the rest is unchanged: same level before and after the word, silence stays silent ({how})",
              (abs(rms(x, 0.2, 0.9) - rms(x0, 0.2, 0.9)) < 1e-3, abs(rms(x, 1.4, 1.9) - rms(x0, 1.4, 1.9)) < 1e-3, rms(x, 2.2, 2.9) < 1e-4), (True, True, True))
    P.FILTER_MOST = 60
    # a whole clip through render_clip: picture, captions masked, sound beeped, same length
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=3",
                    "-f", "lavfi", "-i", "sine=frequency=300:sample_rate=48000:duration=3", "-shortest", "-c:v", "libx264",
                    "-preset", "ultrafast", "-c:a", "aac", "-ac", "2", str(work / "src.mp4")], check=True)
    render.install_fonts()
    ws = W("what", "the", "fuck", "man", start=0.4, step=0.6, length=0.35)
    plan = P.plan(ws, 0.0, 3.0, P.job_settings())
    clip = {"start": 0.0, "end": 3.0, "layout": "crop", "style": "bounce", "hook": "", "_bleep": plan}
    out = render.render_clip(work / "src.mp4", work / "out", "c1", clip, P.caption_words(ws, plan["spans"], "mask"), 640, 360)
    y = pcm(work / "out" / out["file"], 2)
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                str(work / "out" / out["file"])], capture_output=True, text=True).stdout.strip() or 0)
    check("a clip made with render_clip: 3 s long, one beep where the word is", (round(dur, 1), out["bleeps"], round(peak_hz(y, 1.65, 1.85))), (3.0, 1, 1000))
    check("...the words around it keep their sound", (round(peak_hz(y, 0.3, 1.4)), round(peak_hz(y, 2.2, 2.9))), (300, 300))
    ass = (work / "out" / "c1.ass").read_text(encoding="utf-8")
    check("...and its captions show f***", ("f***" in ass or "F***" in ass, "fuck" in ass.lower()), (True, False))
    shutil.rmtree(work, ignore_errors=True)
else:
    print("ffmpeg is not installed here: the real-sound checks are skipped")

# ---- settings
check("defaults: on, beep, masked, skip over 40%, no own words", P.job_settings(),
      {"on": True, "sound": "beep", "caps": "mask", "skip": 40, "extra": []})
check("checked: a limit over 100 becomes 100, under 0 becomes 0", (P.clean_settings({"bleep_skip": "150"}), P.clean_settings({"bleep_skip": -5})),
      ({"bleep_skip": 100}, {"bleep_skip": 0}))
check("unknown sound or caption choice is refused", (raises(lambda: P.clean_settings({"bleep_sound": "loud"})), raises(lambda: P.clean_settings({"bleep_caps": "x"}))), (True, True))
check("jobs: the per-video switch", (jobs.clean_options({"bleep": False}), jobs.clean_options({"bleep": "true"}), jobs.clean_options({})),
      ({"bleep": False}, {"bleep": True}, {}))


def signup(email):
    c = TestClient(server.app, base_url=BASE, follow_redirects=False)
    r = __import__("_signup").signup(c, {"email": email, "password": "test-pass-123", "name": "Sam Jones"}, ORIGIN)
    assert r.status_code == 200, r.text
    return c, r.json()["user"]


a, ua = signup("bleep-ann@example.com")
cid = a.post("/api/creators", json={"name": "Ann swears"}, headers=ORIGIN).json()["id"]
c0 = a.get("/api/creators").json()
c0 = next(x for x in (c0 if isinstance(c0, list) else c0.get("creators", [])) if x["id"] == cid)
check("a new studio: beep on, beep sound, masked, 40%", (c0["bleep"], c0["bleep_sound"], c0["bleep_caps"], c0["bleep_skip"], c0["bleep_extra"]),
      (True, "beep", "mask", 40, []))
r = a.put(f"/api/creators/{cid}", json={"bleep": False, "bleep_sound": "silence", "bleep_caps": "hide", "bleep_skip": "55",
                                       "bleep_extra": "Noob, dummy head, " + ", ".join(f"w{i}" for i in range(120))}, headers=ORIGIN)
c1 = r.json()
check("studio settings saved and cleaned", (r.status_code, c1["bleep"], c1["bleep_sound"], c1["bleep_caps"], c1["bleep_skip"], c1["bleep_extra"][:2], len(c1["bleep_extra"])),
      (200, False, "silence", "hide", 55, ["noob", "dummy head"], 100))
check("a wrong choice is refused with a plain message", (a.put(f"/api/creators/{cid}", json={"bleep_sound": "air horn"}, headers=ORIGIN).status_code), 400)
with ctx.as_user(ua["id"]):
    j1 = jobs.create({"type": "url", "url": "https://www.youtube.com/watch?v=abc", "name": "A"}, {}, enqueue=False, creator=cid)
    j2 = jobs.create({"type": "url", "url": "https://www.youtube.com/watch?v=abd", "name": "B"}, {"bleep": True}, enqueue=False, creator=cid)
    j3 = jobs.create({"type": "url", "url": "https://www.youtube.com/watch?v=abe", "name": "C"}, {}, enqueue=False)
check("a video keeps its studio's choices; the video's own switch wins; no studio: the defaults",
      (j1["bleep"]["on"], j1["bleep"]["sound"], j1["bleep"]["skip"], j2["bleep"]["on"], j3["bleep"]),
      (False, "silence", 55, True, P.job_settings()))
with ctx.as_user(ua["id"]):
    j1.update(status="done", duration=60.0, width=1280, height=720)
    j1["clips"].append({"id": "clip01", "status": "done", "start": 1.0, "end": 20.0, "version": 1, "style": "bounce", "layout": "crop"})
    jobs.save(j1)
info = a.get(f"/api/jobs/{j1['id']}/clips/clip01/editor").json()
check("the clip editor gets the clip's beep switch", (info.get("bleep"), info.get("bleep_edits")), (False, {}))
try:
    jobs.request_render(j1["id"], "clip01", {"bleep": "yes"})
    r1 = False
except ValueError:
    r1 = True
try:
    jobs.request_render(j1["id"], "clip01", {"bleep_edits": {"abc": True}})
    r2 = False
except ValueError:
    r2 = True
check("re-making a clip: a wrong beep switch or beep choice is refused", (r1, r2), (True, True))

# ---- the video editor: the switch, single words, masked captions in the export
uid = ua["id"]
pid = "e0123456789"
d = editor.folder(uid, pid)
d.mkdir(parents=True, exist_ok=True)
(d / "words.json").write_text(json.dumps(W("ye", "kya", "bakwas", "hai", "bhenchod", "yaar", start=1.0)), encoding="utf-8")
p = {"id": pid, "user": uid, "status": "ready", "duration": 10.0, "source": {"type": "file", "name": "x.mp4"}, "title": "t",
     "edit": editor._new_edit()}
editor._fill(p)
check("a new project beeps bad words; one made before keeps its sound", (p["edit"]["captions"]["bleep"], editor._fill(
    {"edit": {"captions": {"on": True}}}) or None), (True, None))
oldp = {"edit": {"captions": {"on": True}}}
editor._fill(oldp)
check("...an older project is off until switched on", oldp["edit"]["captions"]["bleep"], False)
check("the export's captions are masked", [w["w"] for w in editor.final_words(p)], ["ye", "kya", "bakwas", "hai", "b*******", "yaar"])
check("the page learns which words are bad", editor.public(p, full=True)["bleep_auto"], ["3.00"])
editor._apply(p, {"edit": {"captions": {"bleep_words": {"3.00": False, "2.00": True}}}}, uid)
check("single words: bhenchod un-beeped, bakwas beeped", [w["w"] for w in editor.final_words(p)], ["ye", "kya", "b*****", "hai", "bhenchod", "yaar"])
editor._apply(p, {"edit": {"captions": {"bleep": False}}}, uid)
check("switched off: nothing is beeped", (editor.bleep_spans(p), [w["w"] for w in editor.final_words(p)][2]), ([], "bakwas"))
check("the editor refuses a wrong switch or wrong word choices",
      [raises(lambda v=v: editor._apply(p, {"edit": {"captions": v}}, uid)) for v in ({"bleep": "on"}, {"bleep_words": {"x": True}}, {"bleep_words": {"1": 2}})],
      [True] * 3)

P.FILTER_MOST = old
sys.exit(1 if fails else 0)
