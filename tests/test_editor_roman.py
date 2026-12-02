"""Roman captions in the video editor: Urdu or Hindi script is written in natural Roman letters by the AI (the same
words at the same moments), with the letter rules only as a fallback. The AI is replaced by a stand-in."""
import json
import os
import sys
import tempfile

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-eroman-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="")
sys.path.insert(0, ".")
from studio import ai, brain, editor, jobs  # noqa: E402

fails = []


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


uid, pid = "u_romantest", "e0000000001"
d = editor.folder(uid, pid)
d.mkdir(parents=True, exist_ok=True)
said = [{"w": "عید", "s": 0.5, "e": 0.9}, {"w": "مبارک", "s": 1.0, "e": 1.5}, {"w": "دوستو", "s": 1.6, "e": 2.1}]
(d / "words.json").write_text(json.dumps(said), encoding="utf-8")
p = {"id": pid, "user": uid, "title": "Eid vlog", "edit": {"captions": {"script": "roman"}}}

ai.ready = lambda *a: False
jobs.submit = lambda fn: None
rules = editor.script_words(p)
check("without the AI, the letter rules still give Roman letters", all(w["w"].isascii() for w in rules), True)

calls = []
ai.ready = lambda *a: True
brain.fix_caption_words = lambda ws, title="", style="": (calls.append(len(ws)), [dict(w, w=t) for w, t in zip(ws, ["Eid", "Mubarak", "dosto"])])[1]
editor._romanize(p)
got = editor.script_words(p)
check("with the AI: the same words, spelled the way people type them", [w["w"] for w in got], ["Eid", "Mubarak", "dosto"])
check("...each word keeps its own moment", [(w["s"], w["e"]) for w in got], [(0.5, 0.9), (1.0, 1.5), (1.6, 2.1)])
check("...and it is asked once, then kept", (editor.script_words(p) == got, calls), (True, [3]))
p2 = dict(p, edit={"captions": {"script": "original"}})
check("'As spoken' still shows the original script", editor.script_words(p2)[0]["w"], "عید")

(d / "words_roman.json").unlink()
queued = []
jobs.submit = lambda fn: queued.append(fn)
editor.script_words(p)
editor.script_words(p)
check("an older project gets AI Roman captions made once in the background", len(queued), 1)

print("\nALL PASSED" if not fails else f"\n{len(fails)} failed")
sys.exit(1 if fails else 0)
