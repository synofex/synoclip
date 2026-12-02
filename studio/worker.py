"""The worker process: makes videos, clips, reels and video editor work, apart from the website.

    python -m studio.worker            (with SYNOFEX_WORKERS=external on the website too)
    python -m studio.worker --check    (for Docker: is a worker on this machine still saying "still here"?)

It shares the data folder and the database with the website. It takes work from the line in the database
(studio/workq.py) with the same rules as before: a single clip made again goes before any waiting video; videos are
served admins first, then paying plans, then free, people taking turns; another video starts only while the machine
has room (load.py). Every few seconds it says "still here"; if it stops saying so (it crashed, the machine went away),
whatever it held is put back in the line by itself and picked up from where it stopped.

Stopping it (Ctrl+C, docker stop) is gentle: it takes nothing new, finishes what it has in hand for up to
SYNOFEX_WORKER_GRACE seconds, and puts anything still unfinished back in the line. A second stop signal puts it back
at once. Live recordings are not made here: they stay in the website, next to the stream."""
import os
import signal
import socket
import sys
import tempfile
import threading
import time
import traceback
import uuid
from pathlib import Path

BEAT_FILE = Path(tempfile.gettempdir()) / "syno-clips-worker.beat"


def _check() -> int:
    """For Docker's health check: 0 while this machine's worker said "still here" in the last minute. Kept light:
    nothing else is loaded for it."""
    try:
        quiet = max(60.0, float(os.environ.get("SYNOFEX_WORKER_DEAD_AFTER") or 60))
        return 0 if time.time() - float(BEAT_FILE.read_text(encoding="ascii")) < quiet else 1
    except (OSError, ValueError):
        return 1


if __name__ == "__main__" and "--check" in sys.argv[1:]:
    sys.exit(_check())

_asked = (os.environ.get("SYNOFEX_WORKERS") or "inline").strip().lower()
os.environ["SYNOFEX_WORKERS"] = "external"        # this process only ever works from the line in the database

from . import config, creators, ctx, db, jobs, load, media, render, workq  # noqa: E402
from . import dub, editor, fast_dub, reel  # noqa: E402,F401  - they register the work they can be asked to do by name

POLL = max(0.2, float(config.env("SYNOFEX_WORKER_POLL", "1") or 1))            # seconds between looks at the line
GRACE = max(0.0, float(config.env("SYNOFEX_WORKER_GRACE", "90") or 90))        # seconds to finish what is in hand when stopping
QUICK = max(1, int(config.env("SYNOFEX_QUICK_WORKERS", "1") or 1))            # threads that only make single clips again
VIDEOS = max(1, int(config.env("SYNOFEX_WORKER_VIDEOS") or config.JOB_WORKERS))  # the most whole videos at once
HEAVY = workq.HEAVY_WORKERS          # the most heavy tasks at once (editor fetch and export, dub sound, reels)
NICE = max(0, min(19, int(config.env("SYNOFEX_WORKER_NICE", "10") or 0)))      # the whole worker gives way to the website


class Worker:
    def __init__(self):
        self.id = f"{socket.gethostname()[:40]}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self.started = time.time()
        self.stopping = threading.Event()
        self.hurry = threading.Event()
        self.lock = threading.Lock()
        self.active = {}             # line row id -> the row being worked on
        self.videos = 0              # whole videos being made right now
        self.heavy = 0               # heavy tasks being done right now
        self.last_start = 0.0
        self.held = False            # videos are waiting only because this machine is near full
        self.gone = False

    # ------------------------------------------------------------ taking work
    def _room(self, lane: str = "video") -> bool:
        """May one more video (or heavy task) start? The same rule as inside the website (jobs._FairQueue._room):
        the first always may; more only while the machine has room, a few seconds after the last one started."""
        if lane == "heavy" and self.heavy >= HEAVY:
            return False
        if lane == "video" and self.videos >= VIDEOS:
            return False
        if self.videos + self.heavy == 0:
            return True
        return time.time() - self.last_start > 6 and not load.busy()

    def take(self, quick_only: bool):
        row = workq.claim(self.id, "quick")            # a single clip made again never waits behind anything
        if row or quick_only:
            return row
        held = False
        for lane in ("heavy", "video"):                # editor and dub work first: someone is waiting on the page
            with self.lock:
                ok = self._room(lane)
                if ok:
                    before = self.last_start
                    if lane == "heavy":                # the place is kept while asking, so two threads never both start one
                        self.heavy += 1
                    else:
                        self.videos += 1
                    self.last_start = time.time()
            if not ok:
                held = held or lane == "video"
                continue
            row = None
            try:
                row = workq.claim(self.id, lane)
            finally:
                if not row:
                    with self.lock:
                        if lane == "heavy":
                            self.heavy -= 1
                        else:
                            self.videos -= 1
                        self.last_start = before
            if row:
                self.held = False
                return row
        if held:
            try:
                self.held = workq.waiting("video") > 0
            except Exception:  # noqa: BLE001
                pass
        else:
            self.held = False
        return None

    def loop(self, quick_only: bool):
        while not self.stopping.is_set():
            try:
                row = self.take(quick_only)
            except Exception:  # noqa: BLE001 - the database was away for a moment
                traceback.print_exc()
                self.stopping.wait(3)
                continue
            if not row:
                self.stopping.wait(POLL)
                continue
            with self.lock:
                self.active[row["id"]] = row
            ok, note, cancelled = True, "", False
            try:
                cancelled = self.run(row)
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                ok, note = False, str(e)[:300]
            finally:
                try:            # closed in the line before it leaves `active`: a stopping worker waits for exactly this
                    workq.flush()
                    workq.finish(row["id"], self.id, ok, note, cancelled=cancelled)
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
                with self.lock:
                    self.active.pop(row["id"], None)
                    if row["lane"] == "video":
                        self.videos -= 1
                    elif row["lane"] == "heavy":
                        self.heavy -= 1

    def run(self, row: dict):
        kind, user, args = row["kind"], row["user_id"], row["args"]
        if kind == "task":
            fn = workq.TASKS.get(row["ref"])
            if not fn:
                raise RuntimeError(f"This worker does not know the task {row['ref']!r}. Is it the same version as the website?")
            with ctx.as_user(user or None):
                fn(**args)
            workq.changed(user)
            return
        jid = row["ref"]
        creators._mem.pop(user, None)                  # read the person's creators fresh: they may have changed them
        job = jobs.adopt(jid, row["dir"], user)
        if job is None:
            return                                     # deleted meanwhile
        try:
            if kind == "job":
                if job.get("status") not in ("queued", "running"):
                    return job.get("status") == "cancelled"
                if row["attempts"] or job.get("status") == "running":
                    job["resume"] = True               # it was being made when a worker stopped: carry on from there
            elif isinstance(args.get("clip"), dict):
                jobs.apply_edits(job, args.get("cid"), args["clip"])
            jobs.run_item(kind, job, args.get("cid"))
            return kind == "job" and job.get("status") == "cancelled"
        finally:
            jobs.release(jid)

    # ------------------------------------------------------------ "still here", and telling the website
    def beats(self):
        last_reap = 0.0
        while not self.gone:
            try:
                with self.lock:
                    rows = list(self.active.values())
                doing = ", ".join(f"{r['kind']} {r['ref']}" for r in rows)
                workq.beat(self.id, self.started, len(rows), self.held, doing, self.stopping.is_set())
                BEAT_FILE.write_text(str(time.time()), encoding="ascii")
                if time.time() - last_reap > 15:
                    last_reap = time.time()
                    workq.reap()
            except Exception:  # noqa: BLE001
                traceback.print_exc()
            time.sleep(workq.BEAT)

    def flusher(self):
        while not self.gone:
            try:
                workq.flush()
            except Exception:  # noqa: BLE001
                traceback.print_exc()
            time.sleep(0.5)

    # ------------------------------------------------------------ stopping gently
    def on_signal(self, *_):
        if self.stopping.is_set():
            self.hurry.set()
        self.stopping.set()

    def shutdown(self):
        with self.lock:
            n = len(self.active)
        if n:
            print(f"Stopping: finishing the {n} thing(s) in hand, for up to {GRACE:.0f} seconds.", flush=True)
        end = time.time() + GRACE
        while time.time() < end and not self.hurry.is_set():
            with self.lock:
                if not self.active:
                    break
            time.sleep(0.5)
        with self.lock:
            left = list(self.active.values())
        for r in left:
            try:
                workq.give_back(r["id"], self.id)
                print(f"Put back in the line, to carry on later: {r['kind']} {r['ref']}", flush=True)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        try:
            workq.flush()
            workq.beat(self.id, self.started, 0, False, "", True)
            workq.leave(self.id)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        self.gone = True
        BEAT_FILE.unlink(missing_ok=True)
        print("Worker stopped.", flush=True)


def start(w: Worker = None) -> Worker:
    """Set up and start the worker's threads (the tests start one in their own process this way)."""
    w = w or Worker()
    jobs.REMOTE = True
    ctx.on_bump.append(lambda u: workq.changed(u))
    workq.beat(w.id, w.started)                        # known as alive before it takes anything
    threading.Thread(target=w.beats, daemon=True, name="worker-beat").start()
    threading.Thread(target=w.flusher, daemon=True, name="worker-flush").start()
    for i in range(VIDEOS + HEAVY):                    # each takes a video or a heavy task, whichever is due and has room
        threading.Thread(target=w.loop, args=(False,), daemon=True, name=f"worker-main-{i}").start()
    for i in range(QUICK):
        threading.Thread(target=w.loop, args=(True,), daemon=True, name=f"worker-quick-{i}").start()
    return w


def main(argv) -> int:
    if "--check" in argv:
        return _check()
    if _asked != "external":
        print("Note: SYNOFEX_WORKERS is not 'external' here. Set it to external for the website as well, or the website "
              "keeps doing all the work itself and this worker has nothing to do.", flush=True)
    db.init()
    render.install_fonts()
    if config.env("SYNOFEX_FACE_FETCH", "1") != "0":      # the small face model is fetched by itself when first needed
        from . import facetrack
        facetrack.AUTO_FETCH = True
    load.start()
    from . import housekeep
    housekeep.start(worker=True)       # work folders left behind on this machine (a crash, a killed worker)
    if NICE and hasattr(os, "nice"):
        try:
            os.nice(NICE)
            media.NICE = 0             # ffmpeg started from here already runs at this lower priority
        except OSError:
            pass
    w = Worker()
    for s in (signal.SIGINT, getattr(signal, "SIGTERM", None), getattr(signal, "SIGBREAK", None)):
        if s is not None:
            signal.signal(s, w.on_signal)
    start(w)
    print(f"Syno Clips worker {w.id} started: up to {VIDEOS} video(s) and {HEAVY} heavy task(s) at once, "
          f"{QUICK} quick lane thread(s).", flush=True)
    while not w.stopping.wait(1):
        pass
    w.shutdown()
    sys.stdout.flush()
    os._exit(0)      # threads still busy were handed back to the line: no need to wait for them


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
