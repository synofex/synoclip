"""Clean clip edges (plan R1): a clip starts at the end of the pause before its first word and stops inside a real
pause after a finished sentence, never in the middle of a word and never on a question nobody answered.

The speech here is made up: words are short tones with known pauses between them, so where every pause is (and where
a cut may go) is known exactly. The pauses are measured in the sound the way ffmpeg's silencedetect does it, and the
same sound is also checked with ffmpeg itself when it is installed."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-edges-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="", SYNOFEX_AI_KEY_FILE="", SYNOFEX_AI_MODELS="")
sys.path.insert(0, ".")
import numpy as np  # noqa: E402

from studio import auth, brain, ctx, db, edges, media, timing  # noqa: E402

db.init()
fails = []
SR = 16000
WORD, GAP = 0.3, 0.08          # every word is 0.3 s long; words in a sentence are 0.08 s apart (not a pause)


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def speak(parts, lead=0.5, shift=0.0):
    """Made-up speech. `parts`: sentences (text) and pauses (seconds after the sentence before). A pause written as
    ("loud", seconds) has no words in it but is not quiet either (music, laughter). Returns (words, audio, quiet
    spans). `shift` moves the word times against the sound, the way speech-to-text is often a little off."""
    words, spans, t, gap = [], [], lead, None
    for p in parts:
        if isinstance(p, (int, float)):
            t += p - GAP
            spans.append(("quiet", t - p, t))
            continue
        if isinstance(p, tuple):
            t += p[1] - GAP
            spans.append(("loud", t - p[1], t))
            continue
        for w in p.split():
            words.append({"w": w, "s": round(t, 3), "e": round(t + WORD, 3)})
            t += WORD + GAP
    total = t + 1.0
    rng = np.random.default_rng(7)
    x = rng.normal(0, 0.0008, int(total * SR)).astype(np.float32)           # a quiet room: about -60 dB
    for w in words:
        a, b = int(w["s"] * SR), int(w["e"] * SR)
        n = np.arange(b - a) / SR
        x[a:b] += 0.3 * np.sin(2 * np.pi * 180 * n) + 0.1 * np.sin(2 * np.pi * 540 * n)
    for kind, a, b in spans:
        if kind == "loud":
            x[int(a * SR):int(b * SR)] += 0.2 * np.sin(2 * np.pi * 300 * np.arange(int(b * SR) - int(a * SR)) / SR)
    audio = (np.clip(x, -1, 1) * 32767).astype(np.int16)
    for w in words:
        w["s"], w["e"] = round(w["s"] + shift, 3), round(w["e"] + shift, 3)
    return words, audio, [(a, b) for kind, a, b in spans if kind == "quiet"]


def find(words, text):
    """The index of the word `text` (exact, punctuation included)."""
    return next(i for i, w in enumerate(words) if w["w"] == text)


def in_word(t, words):
    return any(w["s"] + 0.02 < t < w["e"] - 0.02 for w in words)


def filler(k, pause=0.3):
    return [f"Point {k} is about the thing we covered.", pause]


# ================================================================ measuring pauses
words, audio, quiet = speak(["Hello there friends.", 1.0, "Now we start.", 0.25, "Short one here.", 0.6, "End now."])
got = edges.find_pauses(audio)
inner = [g for g in got if 0.3 < g[0] < len(audio) / SR - 1.2]             # leave out the quiet before and after
check("every scripted pause is measured, to a frame or two", [(round(a, 2), round(b, 2)) for a, b in inner],
      lambda g: len(g) == 3 and all(abs(a - qa) <= 0.03 and abs(b - qb) <= 0.03 for (a, b), (qa, qb) in zip(g, quiet)))
check("the short gaps between words are not pauses", all(b - a >= timing.EDGE_SILENCE_MIN for a, b in got), True)

if shutil.which("ffmpeg"):
    import soundfile as sf
    wav = Path(tempfile.mkdtemp(prefix="pc-edges-w-")) / "speech.wav"
    sf.write(str(wav), audio, SR, subtype="PCM_16")
    log = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(wav), "-af",
                          f"silencedetect=noise={timing.EDGE_SILENCE_DB:g}dB:d={timing.EDGE_SILENCE_MIN:g}", "-f", "null", "-"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace").stderr
    starts = [float(m) for m in re.findall(r"silence_start: ([\d.]+)", log)]
    ends = [float(m) for m in re.findall(r"silence_end: ([\d.]+)", log)]
    theirs = list(zip(starts, ends + [len(audio) / SR] * (len(starts) - len(ends))))
    check("the same pauses as ffmpeg's silencedetect (noise=-32dB, d=0.2)", (len(theirs), len(got)),
          lambda n: n[0] == n[1] and all(abs(a - c) <= 0.03 and abs(b - d) <= 0.03 for (a, b), (c, d) in zip(got, theirs)))
else:
    print("ffmpeg is not installed here: the silencedetect comparison is skipped")

track = edges.QuietTrack()
for i in range(0, len(audio), 7919):                 # a live recording arrives in pieces of any size
    track.add(audio[i:i + 7919])
check("a live recording measured piece by piece finds the same pauses",
      [(round(a, 2), round(b, 2)) for a, b in track.pauses(0, len(audio) / SR)], [(round(a, 2), round(b, 2)) for a, b in got])
check("...and can be asked about any stretch of it", [round(a, 1) for a, b in track.pauses(2.0, 5.0)],
      lambda g: all(2.0 <= a <= 5.0 for a in g) and len(g) >= 1)

# ================================================================ the start
parts = ["Hello there friends.", 1.0, "Now the main point starts here and it goes on for a while.", 0.6]
for k in range(8):
    parts += filler(k, 0.6)
words, audio, quiet = speak(parts)
pauses = edges.find_pauses(audio)
dur = len(audio) / SR
now, main, prev = words[find(words, "Now")], words[find(words, "main")], words[find(words, "friends.")]
for name, start in (("on its first word", now["s"] - 0.15), ("in the middle of a sentence", main["s"] + 0.1)):
    s, e = edges.clean(start, start + 20, words, pauses, 10, 40, dur)
    check(f"a start {name} moves to the end of the pause before the sentence", s,
          lambda t: now["s"] - timing.EDGE_LEAD_IN - 0.03 <= t <= now["s"] and t > prev["e"])
check("the start keeps a little lead-in, inside the quiet", s, lambda t: now["s"] - t >= 0.05)

# ================================================================ the end
parts = ["Hello there friends.", 1.0, "We begin with a story that takes some time to tell you all.", 0.3]
for k in range(4):
    parts += filler(k, 0.3)
parts += ["This sentence runs on and then it finally finishes here.", 0.7, "Another one follows right after this.", 0.3]
for k in range(5, 12):
    parts += filler(k, 0.3)
words, audio, quiet = speak(parts)
pauses, dur = edges.find_pauses(audio), len(audio) / SR
s0 = words[find(words, "We")]["s"] - 0.15
mid = words[find(words, "runs")]
fin, after = words[find(words, "here.")], words[find(words, "Another")]
s, e = edges.clean(s0, mid["e"] + 0.35, words, pauses, 10, 60, dur)
check("an end in the middle of a sentence moves on to where the sentence finishes", e,
      lambda t: fin["e"] < t <= fin["e"] + timing.EDGE_TAIL + 0.01 and t < after["s"])
check("...inside the measured pause", any(a <= e <= b for a, b in pauses), True)

# speech-to-text times a little late: the measured quiet decides, not the word times
late, audio2, _ = speak(parts, shift=0.12)
s, e = edges.clean(s0 + 0.12, late[find(late, "runs")]["e"] + 0.35, late, edges.find_pauses(audio2), 10, 60, dur)
check("word times a little off: the end still lands inside the real pause", any(a + 0.01 <= e <= b for a, b in edges.find_pauses(audio2)), True)

# a breath of 0.5 s or more is preferred over a short pause
parts = ["Hello there friends.", 1.0, "We begin with a story that takes some time to tell.", 0.3]
for k in range(4):
    parts += filler(k, 0.3)
parts += ["Here is a sentence end.", 0.25, "And one more right here.", 0.7, "Then it all goes on.", 0.3]
for k in range(5, 12):
    parts += filler(k, 0.3)
words, audio, _ = speak(parts)
pauses, dur = edges.find_pauses(audio), len(audio) / SR
short_end, breath_end = words[find(words, "end.")], words[find(words, "here.")]
s, e = edges.clean(s0, short_end["e"] + 0.35, words, pauses, 10, 60, dur)
check("a sentence end with only a short pause moves on to the next one with a real breath", e,
      lambda t: breath_end["e"] < t <= breath_end["e"] + timing.EDGE_TAIL + 0.01)


def paragraph(gap_sentences):
    parts = ["Hello there friends.", 1.0, "We begin with a story that takes some time to tell.", 0.3]
    for k in range(4):
        parts += filler(k, 0.3)
    parts += ["This is where it ends.", 0.6] + gap_sentences + ["The passage is over now.", 1.6, "New topic begins.", 0.3]
    for k in range(5, 12):
        parts += filler(k, 0.3)
    return speak(parts)


words, audio, _ = paragraph(["One more thing.", 0.3])
pauses, dur = edges.find_pauses(audio), len(audio) / SR
over = words[find(words, "now.")]
s, e = edges.clean(s0, words[find(words, "ends.")]["e"] + 0.35, words, pauses, 10, 60, dur)
check("a passage that ends in a long pause (1.2 s or more) within 4 s is kept whole", e,
      lambda t: over["e"] < t <= over["e"] + timing.EDGE_TAIL + 0.01)
words, audio, _ = paragraph(["One more thing to say here.", 0.3, "And another one after that.", 0.3])
pauses, dur = edges.find_pauses(audio), len(audio) / SR
ends = words[find(words, "ends.")]
s, e = edges.clean(s0, ends["e"] + 0.35, words, pauses, 10, 60, dur)
check("...but not when that long pause is further away", e, lambda t: ends["e"] < t <= ends["e"] + timing.EDGE_TAIL + 0.01)

# ================================================================ a question at the end
parts = ["Hello there friends.", 1.0, "We begin with a story that takes some time to tell.", 0.3]
for k in range(4):
    parts += filler(k, 0.3)
parts += ["And that is the point made.", 0.6, "What do you think about that?", 0.4, "Well yes.", 1.5]
for k in range(5, 12):
    parts += filler(k, 0.3)
words, audio, _ = speak(parts)
pauses, dur = edges.find_pauses(audio), len(audio) / SR
made, yes = words[find(words, "made.")], words[find(words, "yes.")]
s, e = edges.clean(s0, yes["e"] + 0.35, words, pauses, 10, 60, dur)
check("a question with almost no answer after it is cut off: the clip ends on the point before it", e,
      lambda t: made["e"] < t <= made["e"] + timing.EDGE_TAIL + 0.01)

parts = ["Hello there friends.", 1.0, "We begin with a story that takes some time to tell.", 0.3]
for k in range(3):
    parts += filler(k, 0.3)
parts += ["What do you think about that?", 0.4]
for k in range(3, 9):                 # about 15 s of answer
    parts += filler(k, 0.3)
parts += ["So that is my answer.", 0.8]
for k in range(9, 14):
    parts += filler(k, 0.3)
words, audio, _ = speak(parts)
pauses, dur = edges.find_pauses(audio), len(audio) / SR
answer = words[find(words, "answer.")]
s, e = edges.clean(s0, answer["e"] + 0.35, words, pauses, 10, 60, dur)
check("a question that gets a real answer stays", e, lambda t: answer["e"] < t <= answer["e"] + timing.EDGE_TAIL + 0.01)

# ================================================================ the studio's lengths
parts = ["Hello there friends.", 1.0]
for k in range(30):
    parts += filler(k, 0.6)
words, audio, _ = speak(parts)
pauses, dur = edges.find_pauses(audio), len(audio) / SR
st = words[find(words, "Point")]["s"] - 0.15
s, e = edges.clean(st, st + 29.0, words, pauses, 10, 20, dur)
check("an end past the longest length comes back to a sentence end inside it", (round(e - s, 2), in_word(e, words), any(a <= e <= b for a, b in pauses)),
      lambda x: x[0] <= 20 and not x[1] and x[2])
s, e = edges.clean(st, st + 4.0, words, pauses, 10, 20, dur)
check("an end before the shortest length moves out to a sentence end after it", (round(e - s, 2), any(a <= e <= b for a, b in pauses)),
      lambda x: 10 <= x[0] <= 20 and x[1])
gap_at = words[find(words, "covered.")]["e"] + 0.05            # inside the pause after the first sentence
s, e = edges.clean(gap_at, gap_at + 10, words, pauses, 10, 20, gap_at + 10)   # and the recording ends 10 s later
check("near the end of what was recorded, the start never moves so late that the clip gets too short",
      (round(e - s, 2) >= 10, in_word(s, words), e <= gap_at + 10), (True, False, True))
s, e = edges.clean(st, st + 13.0, words, None, 10, 20, dur)
check("without measured sound the word gaps are used", (in_word(e, words), in_word(s, words), 10 <= e - s <= 20), (False, False, True))

# ================================================================ neighbouring clips
point = [w for w in words if w["w"] == "Point"]
a_clip = {"start": point[0]["s"] - 0.15, "end": point[5]["s"] + 1.0, "score": 90}       # ends inside sentence 5
b_clip = {"start": point[5]["s"] - 0.15, "end": point[10]["e"], "score": 60}            # starts on sentence 5
out = edges.tidy([b_clip, a_clip], words, pauses, 10, 40, dur)
out.sort(key=lambda c: c["start"])
check("two clips that would both reach into the same sentence no longer overlap", (len(out), out[0]["end"] <= out[1]["start"]), (2, True))
check("...and both still start and end in pauses", all(not in_word(t, words) for c in out for t in (c["start"], c["end"])), True)
out = edges.tidy([{"start": point[6]["s"] - 0.15, "end": point[9]["e"], "score": 70}], words, pauses, 10, 40, dur,
                 taken=[(point[0]["s"] - 0.2, point[6]["s"] + 2.0)])
check("a clip already made keeps its span: a new one starts after it", out and out[0]["start"] >= point[6]["s"] + 2.0, True)
check("a clip with no room left between its neighbours is dropped rather than overlap",
      edges.tidy([{"start": point[3]["s"], "end": point[6]["e"], "score": 50}], words, pauses, 10, 40, dur,
                 taken=[(point[0]["s"], point[4]["s"]), (point[5]["s"], point[9]["s"])]), [])

# ================================================================ measured quiet beats the word gaps
parts = ["Hello there friends.", 1.0, "We begin with a story that takes some time to tell.", 0.3]
for k in range(4):
    parts += filler(k, 0.3)
parts += ["The crowd laughs here.", ("loud", 0.6), "And then it calms down.", 0.6, "More talk follows on.", 0.3]
for k in range(5, 12):
    parts += filler(k, 0.3)
words, audio, _ = speak(parts)
pauses, dur = edges.find_pauses(audio), len(audio) / SR
calm = words[find(words, "down.")]
s, e = edges.clean(s0, words[find(words, "here.")]["e"] + 0.35, words, pauses, 10, 60, dur)
check("a gap full of laughter is not a pause: the end moves to the real quiet after the next sentence", e,
      lambda t: calm["e"] < t <= calm["e"] + timing.EDGE_TAIL + 0.01)

# ================================================================ the whole finder: no AI, and AI picks
parts = ["Hello there friends.", 1.0]
for k in range(40):
    # mostly short pauses: the old fixed 0.35 s after the last word ran straight into the next word
    parts += [f"Here is the secret number {k} that nobody tells you about money.", 0.25 if k % 3 else 1.3]
words, audio, _ = speak(parts)
pauses, dur = edges.find_pauses(audio), len(audio) / SR
loud = media.loudness_per_second(audio)
u, _ = auth._create("edges@example.com", "E", password_hash="x")


def clean_clip(c):
    return (not in_word(c["start"], words) and not in_word(c["end"], words)
            and any(a - 0.01 <= c["end"] <= b for a, b in pauses))


with ctx.as_user(u.id):
    clips, info = brain.find_clips(words, loud, dur, "T", "U", 4, 15, 40, print, pauses=pauses)
    check("no AI: clips are still found", len(clips) >= 1 and info["model"] is None, True)
    check("no AI: every clip starts and ends in a pause, never in a word", [clean_clip(c) for c in clips], lambda g: g and all(g))
    check("no AI: no two clips overlap", all(a["end"] <= b["start"] for a, b in zip(clips, clips[1:])), True)
    check("no AI: the studio's lengths are kept", [round(c["end"] - c["start"], 1) for c in clips], lambda g: all(15 <= x <= 40 for x in g))

    secret = [w for w in words if w["w"] == "secret"]

    def fake(prompt, schema=None, purpose=""):
        if "final editor" in prompt:
            return [{"n": i, "keep": 1, "score": 85, "why": "good"} for i in range(prompt.count("<clip "))], "m", 10
        pick = {"score": 85, "hook": "WOW", "title": "t", "description": "d", "hashtags": ["a"], "category": "funny",
                "reason": "r", "highlight_words": [], "hook_strength": 8, "emotion": 8, "payoff": 8, "shareability": 8,
                "standalone": 8}
        return [dict(pick, start=secret[2]["s"], end=secret[6]["e"]),          # starts and ends mid-sentence
                dict(pick, start=secret[6]["s"], end=secret[11]["s"], score=80)], "m", 10

    real_ask = brain.ask_ai
    brain.ask_ai = fake
    clips, info = brain.find_clips(words, loud, dur, "T", "U", 4, 15, 40, print, pauses=pauses)
    check("AI picks: both clips are made", (len(clips), info["model"]), (2, "m"))
    check("AI picks: every clip starts and ends in a pause, never in a word", [clean_clip(c) for c in clips], [True, True])
    check("AI picks: they do not overlap", clips[0]["end"] <= clips[1]["start"], True)

    # the second look turns every pick down: the AI's own picks stay, as weaker picks, not the no-AI guesses
    def fake_none(prompt, schema=None, purpose=""):
        if "final editor" in prompt:
            return [{"n": i, "keep": 0, "score": 30, "why": "meh"} for i in range(prompt.count("<clip "))], "m", 10
        return fake(prompt, schema, purpose)
    brain.ask_ai = fake_none
    clips, info = brain.find_clips(words, loud, dur, "T", "U", 4, 15, 40, print, pauses=pauses)
    check("every pick turned down: the AI's own picks are kept as weaker picks",
          (len(clips) >= 1, all(c.get("weak") for c in clips), any("without AI" in c.get("reason", "") for c in clips)),
          (True, True, False))

    # live: the words judge's pick is cleaned too, and stays clear of a clip already made
    existing = [{"start": secret[0]["s"] - 0.2, "end": secret[3]["s"] + 1.0, "score": 70}]
    brain.ask_ai = lambda prompt, schema=None, purpose="": ([{
        "start": secret[3]["s"], "end": secret[8]["s"] + 1.0, "score": 85, "hook": "WOW", "title": "t", "description": "d",
        "hashtags": ["a"], "category": "funny", "reason": "r", "highlight_words": [], "hook_strength": 8, "emotion": 8,
        "payoff": 8, "shareability": 8, "standalone": 8}], "m", 10)
    live_clips, _tok = brain.judge_transcript(words, 0, dur, "T", "U", 15, 40, existing, pauses=pauses)
    check("live: the pick starts and ends in a pause", [clean_clip(c) for c in live_clips], [True])
    check("live: it starts after the clip already made", live_clips and live_clips[0]["start"] >= existing[0]["end"], True)
    brain.ask_ai = real_ask

print("\nALL PASSED" if not fails else f"\n{len(fails)} failed")
sys.exit(1 if fails else 0)
