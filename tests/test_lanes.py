"""Load levels and fair turns (studio/load.py, studio/lanes.py): a short burst never changes the level; clips are
made a few at a time, live clips first and people in turn; at red new clips wait, but not for ever; live speech
pieces grow when the server is busy; a stream's buffer is freed only after its own clips are made. No ffmpeg."""
import os
import sys
import tempfile
import threading
import time

os.environ.setdefault("SYNOFEX_DATA", tempfile.mkdtemp(prefix="pc-lanes-"))
sys.path.insert(0, ".")
from studio import lanes, load, media  # noqa: E402

fails = []


def check(n, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}"))
    ok or fails.append(n)


# ---- levels
lf = load.level_for
check("calm: green", lf(40, 8, 0), "green")
check("65-80%: yellow", lf(70, 8, 0), "yellow")
check("over 80% for only a few seconds: still yellow", lf(85, 8, 5), "yellow")
check("over 80% for 30 s: orange", lf(85, 8, 30), "orange")
check("over 90% for 40 s: orange, not yet red", lf(95, 8, 40), "orange")
check("over 90% for 60 s: red", lf(95, 8, 60), "red")
check("memory nearly gone: red at once", lf(20, 0.5, 0), "red")
check("the level is in the server's load report", {"level", "avg30"} <= set(load.state()), True)

# ---- the render line's slots follow the level
for lv, want in (("green", lanes.RENDER_MAX), ("yellow", lanes.RENDER_SLOTS), ("orange", lanes.RENDER_SLOTS), ("red", 0)):
    load._force_level = lv
    check(f"{lv}: {want} clip(s) made at once", lanes._render_slots(0), want)
load._force_level = "red"
check("at red a clip that has waited long enough is made anyway", lanes._render_slots(lanes.RED_MAX_WAIT + 1), 1)
for lv, want in (("green", 7.0), ("yellow", 10.0), ("orange", 15.0), ("red", 15.0)):
    load._force_level = lv
    check(f"{lv}: live speech heard in {want:g} s pieces", lanes.speech_piece_seconds(), want)
load._force_level = "orange"
check("orange: a calm stream's scheduled AI review comes half as often", lanes.ai_every_factor(), 2)
load._force_level = "green"
check("green: on its normal schedule", lanes.ai_every_factor(), 1)

# ---- fair order
gate = lanes.Gate("t", lambda waited: 1)
order, started = [], threading.Event()
release = threading.Event()


def work(key, live, tag, first=False):
    with gate.turn(key, live=live):
        order.append(tag)
        if first:
            started.set()
            release.wait(5)


threading.Thread(target=work, args=("A", True, "A1", True)).start()
started.wait(5)
ts = []
for key, live, tag in (("A", True, "A2"), ("A", True, "A3"), ("B", True, "B1"), ("C", False, "C-upload")):
    t = threading.Thread(target=work, args=(key, live, tag))
    t.start()
    ts.append(t)
    time.sleep(0.05)
check("while one is made, the rest wait", (gate.stats()["running"], gate.stats()["waiting"]), (1, 4))
release.set()
for t in ts:
    t.join(10)
check("one person's many clips don't hold the line: the other person goes next, the upload's clip last",
      order, ["A1", "B1", "A2", "A3", "C-upload"])

# ---- "N ahead" on the card
gate2 = lanes.Gate("t2", lambda waited: 1)
told, hold = [], threading.Event()


def blocker():
    with gate2.turn("X"):
        hold.wait(5)


threading.Thread(target=blocker).start()
time.sleep(0.1)
th = threading.Thread(target=lambda: gate2.turn("Y", on_wait=told.append).__enter__())
th.start()
time.sleep(0.2)
hold.set()
th.join(5)
check("a waiting clip is told it has 1 ahead, then 0 when it starts", told, [1, 0])

# ---- the stream's buffer is freed only after its own clips
from studio import live  # noqa: E402

job = {"clips": [{"status": "rendering"}, {"status": "queued"}]}
freed = threading.Event()
live.after_renders(job, freed.set)
time.sleep(0.5)
check("not while a clip of that stream is still waiting or being made", freed.is_set(), False)
job["clips"][0]["status"] = "done"
job["clips"][1]["status"] = "error"
check("...and straight after they are all finished", freed.wait(5), True)

# ---- renders leave room
cores = os.cpu_count() or 4
if not os.environ.get("SYNOFEX_FFMPEG_THREADS"):
    check("one ffmpeg uses at most half the cores on a small server", media.FFMPEG_THREADS, max(2, cores // 2) if cores <= 8 else 0)

load._force_level = None
print("ALL PASSED" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
