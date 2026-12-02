"""Clips that fit the video and never repeat each other (studio/brain.py): a short video gives fewer clips (a
2-minute video with 60-second clips: one), two picks that say the same lines or carry nearly the same title are never
both made, and the framing that could not be made is said on the clip. No AI and no network."""
import os
import sys
import tempfile

os.environ.setdefault("SYNOFEX_DATA", tempfile.mkdtemp(prefix="pc-distinct-"))
os.environ.update(SYNOFEX_AI_KEY="", SYNOFEX_AI_KEY_FILE="")
sys.path.insert(0, ".")
import numpy as np  # noqa: E402

from studio import brain, facetrack  # noqa: E402

fails = []


def check(n, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}"))
    ok or fails.append(n)


b = brain.clip_budget
check("a 2-minute video with clips up to 60 s: one clip", b(128, 60, 6), 1)
check("4 minutes: two; 10 minutes: five", (b(240, 60, 6), b(600, 60, 6)), (2, 5))
check("a long video is held to what was asked for", (b(3600, 60, 6), b(3600, 60, 3)), (6, 3))
check("shorter clips fit more often", b(128, 30, 6), 2)
check("never zero", b(20, 60, 6), 1)


def say(text, t0, step=0.4):
    return [{"s": round(t0 + i * step, 2), "e": round(t0 + i * step + 0.3, 2), "w": w} for i, w in enumerate(text.split())]


A = "look at that giant monster coming over the bridge he is absolutely massive what is going on"
B = "the recipe needs butter garlic onions tomatoes and plenty of fresh basil from the garden"
words = say(A, 10) + say(B, 60) + say(A, 110) + say("monster giant massive bridge absolutely coming look going", 160)
clip = lambda s, e, title="", ai=True: {"start": s, "end": e, "title": title, "virality": {"payoff": 7} if ai else None}  # noqa: E731
check("the same lines said again are the same content", brain.same_content(clip(10, 17), clip(110, 117), words), True)
check("...also when most of the telling words are shared", brain.same_content(clip(10, 17), clip(160, 164), words), True)
check("a different subject is different content", brain.same_content(clip(10, 17), clip(60, 66), words), False)
check("nearly the same title is the same content", brain.same_content(clip(10, 17, "Speed Meets a Hulk-Like Giant"),
                                                                       clip(60, 66, "Speed meets a Hulk like giant!"), words), True)
check("...and a different title is not", brain.same_content(clip(10, 17, "Speed Meets a Giant"), clip(60, 66, "How to Cook Pasta"), words), False)
check("stock titles of picks made without the AI are not compared", brain.same_content(clip(10, 17, "Loud moment in the video", False),
                                                                                         clip(60, 66, "Loud moment in the video", False), words), False)
check("too few words to tell: never called the same", brain.same_content(clip(0, 1), clip(300, 301), words), False)

# the whole finder, without an AI: a 2-minute video ends with one clip, and says why
talk = []
for i, t in enumerate(range(2, 120, 9)):
    talk += say(f"number {i} wait this is absolutely crazy you will never believe what happened next it is insane", t, 0.45)
db = np.full(128, -30.0)
db[40:44] = -8
db[90:93] = -6
clips, meta = brain.find_clips(talk, db, 128.0, "A short video", max_clips=6, min_len=15, max_len=60)
check("a 2-minute video is cut into one clip, not several", len(clips), 1)
long_talk = []
for i, t in enumerate(range(2, 880, 9)):
    long_talk += say(f"story {i} about topic{i} place{i} person{i} thing{i} wait this is crazy you will never believe it", t, 0.45)
db2 = np.full(900, -30.0)
for k in range(60, 900, 120):
    db2[k:k + 4] = -6
clips2, _ = brain.find_clips(long_talk, db2, 900.0, "A long video", max_clips=4, min_len=15, max_len=60)
print("   long video:", [(c["start"], c["end"], c["score"]) for c in clips2])
check("a 15-minute video still gives several, none overlapping", len(clips2) >= 2 and all(
    x["end"] <= y["start"] + 0.5 for x, y in zip(clips2, clips2[1:])), True)
check("...and no two of them share their content", any(brain.same_content(x, y, long_talk) for i, x in enumerate(clips2)
                                                        for y in clips2[i + 1:]), False)

# silence trimmed off the start of a clip is a real cut (it used to be planned but never made, so the clip came
# out longer than its record said and the quality check held it back)
from studio import edl  # noqa: E402

one = {"segments": [[0.9333, 21.2333]], "speed": 1.0, "whole": 21.2333}
check("one kept piece that starts late is still a cut", edl.Timeline(one["segments"], 1.0, one["whole"]).plain, False)
check("...and the picture and the sound are both trimmed", all("select=" in f for f in edl.filters(one, 30)), True)
check("a piece that ends early is a cut too", edl.trimmed([[0.0, 18.0]], 21.2), True)
whole = {"segments": [[0.0, 21.2333]], "speed": 1.0, "whole": 21.2333}
check("the whole clip at normal speed: nothing to do", (edl.Timeline(whole["segments"], 1.0, whole["whole"]).plain, edl.filters(whole, 30)), (True, ("", "")))
check("an older plan without its length behaves as before", edl.Timeline([[0.0, 20.0]], 1.0).plain, True)

# the face model is never downloaded by a test or a script
facetrack.AUTO_FETCH = False
check("outside the running server the face model is not fetched by itself", facetrack.ensure_model(), facetrack.available())

print("ALL PASSED" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
