"""The caption fix costs less: the AI answers only the words it changes ("number|text"), words that already look
finished skip the AI, and a video's same words are never paid for twice. Quality guards still apply to every change.
The AI is replaced by a stand-in, so nothing leaves this machine."""
import os
import sys
import tempfile

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-capcost-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")
sys.path.insert(0, "tests")
from caption_samples import ENGLISH, URDU, finished, parse, punctuated  # noqa: E402

from studio import brain, capcache, db, roman, usage  # noqa: E402

db.init()
fails = []


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def ws(text):
    return [{"w": w, "s": round(i * 0.5, 2), "e": round(i * 0.5 + 0.4, 2)} for i, w in enumerate(text.split())]


def text(words):
    return " ".join(w["w"] for w in words)


ASKED, ANSWER = [], {"now": []}


def fake_ai(prompt, schema=None, purpose=""):
    ASKED.append((prompt, purpose))
    a = ANSWER["now"]
    return (a(prompt) if callable(a) else a), "m", 10


brain.ask_ai = fake_ai

# ---- the answer format: only the changes, each tied to its word's number
src = ws("so i tried eleven things gon na be fun")
ANSWER["now"] = ["0|So", "1|I", "3|11", "5|gonna", "6|", "8|fun."]
out = brain.fix_caption_words(src, "")
check("only the changed words come back, each on its own number", text(out), "So I tried 11 things gonna be fun.")
check("...the dropped word is gone and every other word keeps its moment",
      [(w["w"], w["s"]) for w in out], [("So", 0.0), ("I", 0.5), ("tried", 1.0), ("11", 1.5), ("things", 2.0), ("gonna", 2.5),
                                        ("be", 3.5), ("fun.", 4.0)])
prompt, purpose = ASKED[-1]
check("the request lists the words as 'number|word' lines", ("\n0|so\n1|i\n" in prompt, purpose), (True, "Caption wording fix"))
check("...and starts with the fixed rules (the same text every time)", prompt.startswith(brain.CAPTION_RULES), True)
check("pairs and objects are understood too", brain.caption_changes([[2, "x"], {"i": 3, "w": "y"}, "4|z"], 9), {2: "x", 3: "y", 4: "z"})
ANSWER["now"] = ["99|boom", "-1|x", "abc|x", "1|I", "1|me", "true|x", 7]
check("numbers outside the clip, repeats and junk are ignored", text(brain.fix_caption_words(ws("so i tried it"), "")), "so I tried it")
ANSWER["now"] = []
check("an empty answer: nothing changes", text(brain.fix_caption_words(ws("so i tried it"), "")), "so i tried it")
ANSWER["now"] = {"oops": 1}
check("an answer that is not a list: the words as heard", text(brain.fix_caption_words(ws("so i tried it"), "")), "so i tried it")

# ---- the quality guards still apply to each change
ANSWER["now"] = ["1|purple", "2|absolutely-reworded-into-a-long-sentence-here"]
check("a different word, or a rewrite, is refused: the word as said stays",
      text(brain.fix_caption_words(ws("we went home today"), "")), "we went home today")
hi = ws("अरे चूना जो उसको लगा")
ANSWER["now"] = ["1|lime", "0|Arre"]
check("a translation of a Hindi word is refused (spelled by the rules instead)", text(brain.fix_caption_words(hi, "")), "Arre chuna jo usko laga")
ANSWER["now"] = ["1|choona", "4|laga."]
check("Hindi words not answered get the rule spelling, the answered ones the AI's", text(brain.fix_caption_words(hi, "")), "are choona jo usko laga.")
p = ASKED[-1][0]
check("a Hindi word is sent with its rule spelling as a guess", "\n1|चूना=chuna" in p, True)
ANSWER["now"] = ["2|चीज़"]
check("an answer left in Hindi script is still spelled out", roman.needs_roman(text(brain.fix_caption_words(hi, ""))), False)
ANSWER["now"] = ["Arre", "choona", "jo", "usko", "laga."]
check("an answer in the older form (one per word) still works", text(brain.fix_caption_words(hi, "")), "Arre choona jo usko laga.")

# ---- no request when the words already look finished
n = len(ASKED)
fin = finished(ENGLISH)
check("English with capitals, punctuation and digits: no AI request", (brain.needs_caption_ai(fin, "How I got 12 clients"),
                                                                       text(brain.fix_caption_words(fin, "How I got 12 clients")) == text(fin),
                                                                       len(ASKED) - n), (False, True, 0))
check("numbers still in words: the AI is asked", brain.needs_caption_ai(punctuated(ENGLISH), ""), True)
eng, _want = parse(ENGLISH)
check("no punctuation or capitals: the AI is asked", brain.needs_caption_ai(eng, ""), True)
urdu, _w = parse(URDU)
check("Urdu script: the AI is asked", brain.needs_caption_ai(urdu, ""), True)
check("a spelling style (Roman Urdu): the AI is asked even for Roman words", brain.needs_caption_ai(fin, "", "pk"), True)
check("a lower-case 'i': the AI is asked", brain.needs_caption_ai(ws("Yes. And i went home. It was fine."), ""), True)
check("a word split in two: the AI is asked", brain.needs_caption_ai(ws("We are gon na win. It is fine."), ""), True)
check("a lower-case word in the title is not taken for a name",
      brain.needs_caption_ai(ws("We played minecraft all day. It was fun."), "my minecraft world with MrBeast"), False)
check("...a name written with capitals inside the title is checked",
      brain.needs_caption_ai(ws("We met mrbeast all day. It was fun."), "We met MrBeast"), True)
check("...a word only capitalised because the title is in Title Case is not",
      brain.needs_caption_ai(ws("How to build a business. It is fun."), "How To Build A Business"), False)

# ---- the same words of the same video are never paid for twice
usage.set_context(None, "Test video", "job-cache-1")
words = ws("so i tried eleven things today and it was fun")
ANSWER["now"] = ["0|So", "1|I", "3|11", "9|fun."]
n = len(ASKED)
first = text(brain.fix_caption_words(words, "Test video"))
again = text(brain.fix_caption_words([dict(w) for w in words], "Test video"))
check("the second time (a re-render) uses the kept answer: one request only", (first, again, len(ASKED) - n),
      ("So I tried 11 things today and it was fun.", "So I tried 11 things today and it was fun.", 1))
trimmed = text(brain.fix_caption_words(words[2:8], "Test video"))
check("a clip trimmed shorter (or another clip inside the same moment) also needs no request", (trimmed, len(ASKED) - n),
      ("tried 11 things today and it", 1))
brain.fix_caption_words(words, "Test video", "pk")
check("another spelling style is asked again (it changes the answer)", len(ASKED) - n, 2)
usage.set_context(None, "Test video", "job-cache-2")
brain.fix_caption_words(words, "Test video")
check("another video is never given this video's answer", len(ASKED) - n, 3)
usage.set_context(None, "", None)
brain.fix_caption_words(words, "Test video")
brain.fix_caption_words(words, "Test video")
check("work for no known video is not kept", len(ASKED) - n, 5)
ANSWER["now"] = lambda p: (_ for _ in ()).throw(RuntimeError("down"))
usage.set_context(None, "Test video", "job-cache-3")
check("an AI failure keeps the words and is not kept as an answer", text(brain.fix_caption_words(words, "Test video")), text(words))
ANSWER["now"] = ["0|So"]
brain.fix_caption_words(words, "Test video")
check("...so the next try asks again", len(ASKED) - n, 7)
check("the kept answers are bounded", (capcache.MAX_ROWS, capcache.MAX_AGE_DAYS), (20000, 60))
capcache.prune()

# ---- the prompt is shorter than before (rules) and the answer is the changes only
words, want = parse(ENGLISH)
check("the rules are short (under 1,300 characters)", len(brain.CAPTION_RULES) < 1300, True)
changes = [f"{i}|{t}" for i, (w, t) in enumerate(zip(words, want)) if t != w["w"]]
check("a typical English clip changes well under half its words", len(changes) < 0.5 * len(words), True)

print("ALL PASSED" if not fails else f"{len(fails)} failed")
import shutil  # noqa: E402
shutil.rmtree(os.environ["SYNOFEX_DATA"], ignore_errors=True)
sys.exit(1 if fails else 0)
