"""Speech to text keeps one language and one script per video. Whisper often names Urdu "Hindi"; the letters decide:
Urdu letters are Urdu. The first piece pins the language for the rest; a piece that still comes back in another
script (Devanagari or Gurmukhi inside an Urdu video) is asked for once more with the language set, and Gurmukhi that
stays is put into Devanagari so the Roman captions can spell it. A video that is already consistent costs nothing
extra. Nothing real is called: the speech service is a stand-in."""
import os
import sys
import tempfile

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-stt-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="", SYNOFEX_AI_KEY_FILE="", SYNOFEX_STT_PROVIDER="",
                  SYNOFEX_STT_KEY="", SYNOFEX_CREDITS="")
sys.path.insert(0, ".")
import numpy as np  # noqa: E402

from studio import cloud_asr, credits, db, editor, roman, usage  # noqa: E402

db.init()
fails = []


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


URDU = "بکرے کی صفائیاں ہو رہی ہیں"
HINDI = "बकरे की सफाइयां हो रही हैं"
PUNJABI = "ਬਹੁਤ ਭੀੜ ਹੈ ਤੁਸੀਂ"

# ---- the stand-in service: three pieces, each told apart by its sound
SR = cloud_asr.SR
audio = np.concatenate([np.full(SR, (k + 1) * 1000, dtype=np.int16) for k in range(3)])
SPANS = [(0, SR), (SR, 2 * SR), (2 * SR, 3 * SR)]
BODY = {cloud_asr.encode(audio[a:b]): i for i, (a, b) in enumerate(SPANS)}
CALLS = []
ANSWERS = {}          # piece -> list of (text, language named) for its first, second... ask


def fake_send(body, c, tries=None):
    i = BODY[body]
    n = sum(1 for x in CALLS if x[0] == i)
    CALLS.append((i, c.get("language") or None))
    text, said = ANSWERS[i][min(n, len(ANSWERS[i]) - 1)]
    words = [{"word": w, "start": 0.1 + 0.12 * k, "end": 0.2 + 0.12 * k} for k, w in enumerate(text.split())]
    return {"text": text, "language": said, "words": words}


cloud_asr._send = fake_send
cloud_asr.current = lambda: {"provider": "groq", "model": "whisper-large-v3", "base_url": "", "key": "k", "language": "",
                             "own": None, "enabled": True}
cloud_asr.configured = lambda c=None: True
cloud_asr.model = lambda c: "whisper-large-v3"
cloud_asr._key_terms = lambda: []
cloud_asr._count = lambda secs, own=None: None
cloud_asr.pieces = lambda a: list(SPANS)
cloud_asr.PARALLEL = 1
credits.charge_stt = lambda *a, **k: None
usage.stt_used = lambda *a, **k: None


def run(answers, language=None):
    CALLS.clear()
    ANSWERS.clear()
    ANSWERS.update(answers)
    words = cloud_asr.transcribe(audio, None, language) if language else cloud_asr.transcribe(audio)
    return words, list(CALLS), cloud_asr.heard_language()


# ---- an Urdu video: piece 2 in Devanagari, piece 3 in Gurmukhi, the service saying "hindi"
words, calls, lang = run({0: [(URDU, "hindi")], 1: [(HINDI, "hindi"), (URDU, "urdu")], 2: [(PUNJABI, "punjabi"), (URDU, "urdu")]})
check("the first piece is asked with no language, the rest with Urdu (from its letters, not the 'hindi' it said)",
      calls[:3], [(0, None), (1, "ur"), (2, "ur")])
check("...the Devanagari and Gurmukhi pieces are asked once more, with Urdu", calls[3:], [(1, "ur"), (2, "ur")])
check("...the video's language is Urdu", lang, "ur")
check("...every word is in Urdu letters", cloud_asr.script_of(words), "arabic")
check("...and no Devanagari or Gurmukhi is left", any(roman.DEVANAGARI.search(w["w"]) or cloud_asr._GURMUKHI.search(w["w"]) for w in words), False)
check("...the words keep their places in time", [round(w["s"], 2) for w in words if w["w"] == URDU.split()[0]], [0.1, 1.1, 2.1])

# ---- consistent already: nothing extra is asked
words, calls, lang = run({0: [(URDU, "hindi")], 1: [(URDU, "urdu")], 2: [(URDU, "urdu")]})
check("a consistent Urdu video: three pieces, three asks, nothing extra", calls, [(0, None), (1, "ur"), (2, "ur")])
check("...its language is Urdu", lang, "ur")
words, calls, lang = run({0: [(HINDI, "hindi")], 1: [(HINDI, "hindi")], 2: [(HINDI, "hindi")]})
check("a consistent Hindi video: nothing extra, Hindi", (len(calls), lang), (3, "hi"))
words, calls, lang = run({0: [("hello there friends", "english")], 1: [("how are you", "english")], 2: [("bye now", "english")]})
check("an English video: nothing extra, English", (len(calls), lang), (3, "en"))

# ---- a piece that stays in Gurmukhi after asking again: its letters are put into Devanagari (Roman captions read it)
words, calls, lang = run({0: [(URDU, "hindi")], 1: [(URDU, "urdu")], 2: [(PUNJABI, "punjabi")]})
check("a piece still in Gurmukhi is asked once more only", calls, [(0, None), (1, "ur"), (2, "ur"), (2, "ur")])
left = [w["w"] for w in words if w["s"] >= 2]
check("...and its letters become Devanagari", (any(cloud_asr._GURMUKHI.search(x) for x in left), all(roman.DEVANAGARI.search(x) for x in left)), (False, True))
check("...which the Roman captions can spell", all(roman.to_roman(x).isascii() for x in left), True)

# ---- a language already decided (by an earlier part of a long video): sent with every piece, from the first
words, calls, lang = run({0: [(URDU, "hindi")], 1: [(URDU, "urdu")], 2: [(URDU, "urdu")]}, language="ur")
check("a later part of a video: every piece is sent with the pinned language", calls, [(0, "ur"), (1, "ur"), (2, "ur")])

# ---- deciding the language from the letters
check("Urdu letters named 'hi' are Urdu", cloud_asr.lang_from_script([{"w": w} for w in URDU.split()], "hi"), "ur")
check("Devanagari is Hindi", cloud_asr.lang_from_script([{"w": w} for w in HINDI.split()], "ur"), "hi")
check("Gurmukhi is Punjabi", cloud_asr.lang_from_script([{"w": w} for w in PUNJABI.split()], "hi"), "pa")
check("English words inside Urdu don't change it",
      cloud_asr.lang_from_script([{"w": w} for w in (URDU + " video channel subscribe").split()], "hi"), "ur")
check("Roman words with Pakistani marks, said 'hi', are Urdu",
      cloud_asr.lang_from_script([{"w": w} for w in "assalam o alaikum doston bohat acha lahore".split()], "hi"), "ur")
check("the project's language: most letters win, not the first script found",
      editor.guess_lang([{"w": w} for w in (URDU + " " + URDU + " " + HINDI.split()[0]).split()]), "ur")
check("Gurmukhi to Devanagari, letter for letter", cloud_asr.gurmukhi_to_devanagari("ਤੁਸੀਂ"), "तुसीं")

print("\nALL PASSED" if not fails else f"\n{len(fails)} failed")
sys.exit(1 if fails else 0)
