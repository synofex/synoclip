"""Job pipeline: get video -> audio -> transcript -> AI picks -> rendered clips. One heavy task at a time."""
import collections
import contextlib
import hashlib
import json
import os
import math
import re
import queue
import shutil
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import adult, atomic, automode, brain, config, creators, credits, ctx, edges, lanes, load, looks, media, processing, profanity, reach, render, roman, safe, transcribe, usage, workq

# True inside a worker process (python -m studio.worker): what changed and what happened is told to the website
# through the database (studio/workq.py) instead of to listeners in this process.
REMOTE = False

class _FairQueue:
    """Whose work is next, inside the website (SYNOFEX_WORKERS=inline; workq.py has the same rules for workers).

    Three lines:
      - quick: one clip made again. Always taken first, by any thread.
      - heavy: video editor fetching and exporting, a dub's sound, a highlight reel. Each person has their own line and
        at most one of theirs runs at a time (workq.HEAVY_PER_USER); at most workq.HEAVY_WORKERS run at once.
      - video: whole videos. Each person has their own line, so someone who adds ten videos does not make everyone
        else wait behind all ten.
    In the heavy and video lines the lines take turns: paying plans get more turns than free ones, and a free person
    who has waited long goes next (workq.pick_user). Each person's plan is read again when their turn comes.
    Heavy work and videos both count as "heavy": the first always starts; more only while the machine has room."""

    def __init__(self):
        self.cv = threading.Condition()
        self.quick = collections.deque()
        self.lines = {}                       # user -> their waiting videos, oldest first
        self.turn = collections.deque()       # users with a video waiting, in the order they will be served
        self.prio = {}                        # user -> 2 admin, 1 paying plan, 0 free (as stored; re-read at pick)
        self.hlines = {}                      # user -> their waiting heavy tasks, oldest first
        self.hturn = collections.deque()
        self.hrun = {}                        # user -> heavy tasks of theirs running now
        self.heavy_running = 0
        self.since = {}                       # id(item) -> when it was added (for "nobody waits for ever")
        self.taken = {}                       # id(item) -> (line, user) while it is being worked on
        self.recent = {"video": collections.deque(maxlen=12), "heavy": collections.deque(maxlen=12)}
        self.epoch = 0                        # goes up whenever the line moves
        self._pos = (0.0, {})
        self.running = 0                      # videos being worked on right now
        self.last_start = 0.0
        self.held = False                     # videos are waiting only because the machine is near full

    def _room(self, lane: str = "video", user=None) -> bool:
        """May one more video (or heavy task) start? The first always may. More only while the machine has room,
        and a few seconds after the last one started, so its weight is already showing in the measurements."""
        if lane == "heavy":
            if self.heavy_running >= workq.HEAVY_WORKERS or self.hrun.get(user, 0) >= workq.HEAVY_PER_USER:
                return False
        elif self.running >= max(1, config.JOB_WORKERS):
            return False
        if self.running + self.heavy_running == 0:
            return True
        return time.time() - self.last_start > 6 and not load.busy()

    def done(self, item=None):
        """The work is over. `item` is what get() gave (a whole video when left out, as before)."""
        with self.cv:
            lane, user = self.taken.pop(id(item), ("quick", None)) if item is not None else ("video", None)
            if lane == "video":
                self.running = max(0, self.running - 1)
            elif lane == "heavy":
                self.heavy_running = max(0, self.heavy_running - 1)
                left = self.hrun.get(user, 0) - 1
                if left > 0:
                    self.hrun[user] = left
                else:
                    self.hrun.pop(user, None)
            self.epoch += 1
            self.cv.notify_all()

    def put(self, item, user=None, lane=None):
        """Into the line: no user, the quick line; with a user, their video line (or heavy line when lane="heavy")."""
        with self.cv:
            if user is None:
                self.quick.append(item)
            else:
                lines, turn = (self.hlines, self.hturn) if lane == "heavy" else (self.lines, self.turn)
                if user not in lines:
                    lines[user] = collections.deque()
                    turn.append(user)
                    if user not in self.prio:
                        try:
                            from . import plans
                            self.prio[user] = plans.priority(user)
                        except Exception:  # noqa: BLE001
                            self.prio[user] = 0
                lines[user].append(item)
                self.since[id(item)] = time.time()
            self.epoch += 1
            self.cv.notify_all()

    def _level(self, user) -> int:
        return workq.level_now(user, self.prio.get(user, 0))

    def cancel(self, user, jid) -> bool:
        with self.cv:
            line = self.lines.get(user, ())
            removed = [item for item in line if item[:2] == ("job", jid)]
            if not removed:
                return False
            for item in removed:
                line.remove(item)
                self.since.pop(id(item), None)
            if not line:
                del self.lines[user]
                self.turn.remove(user)
                if user not in self.hlines:
                    self.prio.pop(user, None)
            self._pos = (0.0, {})
            self.epoch += 1
            self.cv.notify_all()
            return True

    def _pick(self, lane: str):
        """(user) whose turn it is in this line and who may start now, or None."""
        lines, turn = (self.hlines, self.hturn) if lane == "heavy" else (self.lines, self.turn)
        cands = [u for u in turn if self._room(lane, u)]
        if not cands:
            return None
        return workq.pick_user([(u, self._level(u), self.since.get(id(lines[u][0]))) for u in cands], self.recent[lane])

    def _take(self, lane: str, user):
        lines, turn = (self.hlines, self.hturn) if lane == "heavy" else (self.lines, self.turn)
        turn.remove(user)
        item = lines[user].popleft()
        if lines[user]:
            turn.append(user)
        else:
            del lines[user]
            if user not in self.lines and user not in self.hlines:
                self.prio.pop(user, None)
        self.since.pop(id(item), None)
        self.recent[lane].appendleft(self._level(user))
        self.taken[id(item)] = (lane, user)
        if lane == "heavy":
            self.heavy_running += 1
            self.hrun[user] = self.hrun.get(user, 0) + 1
        else:
            self.running += 1
        self.last_start = time.time()
        self.epoch += 1
        return item

    def get(self, quick_only=False):
        with self.cv:
            while True:
                if self.quick:
                    self.epoch += 1
                    return self.quick.popleft()
                if not quick_only:
                    if self.hturn:                       # editor and dub work first: someone is waiting on the page
                        user = self._pick("heavy")
                        if user is not None:
                            return self._take("heavy", user)
                    if self.turn:
                        user = self._pick("video")
                        if user is not None:
                            self.held = False
                            return self._take("video", user)
                        if not self.held:
                            self.held = True
                            self.epoch += 1
                    elif self.held:
                        self.held = False
                        self.epoch += 1
                self.cv.wait(1.0)             # looked at again every second: the line moves the moment there is room

    def ahead(self) -> dict:
        """job id -> how many videos will start before it. Worked out at most once a second."""
        with self.cv:
            if time.time() - self._pos[0] < 1:
                return self._pos[1]
            lines = {u: [it[1] for it in q] for u, q in self.lines.items()}
            levels = {u: self._level(u) for u in self.lines}
            since = {u: self.since.get(id(q[0])) for u, q in self.lines.items() if q}
            order = workq.plan_order(lines, levels, list(self.turn), since, list(self.recent["video"]))
            out = {jid: n for n, jid in enumerate(order)}
            self._pos = (time.time(), out)
            return out


_q = _FairQueue()
_live_q: "queue.Queue" = queue.Queue()   # live clips never wait behind a long video
# several, so live clips from different streams reach the render line together and take fair turns there
# (studio/lanes.py decides how many really render at once)
LIVE_WORKERS = max(1, int(config.env("SYNOFEX_LIVE_WORKERS", "4") or 4))
_jobs: dict = {}
_by_user: dict = {}                       # user -> {job id: job}: listing one person's videos never scans everyone's
_lock = threading.RLock()  # every change to a job or its clips, and every save, happens holding this
on_clip_ready: list = []   # callbacks (job, clip), run once when a clip first finishes
on_video_done: list = []      # fn(job) once a whole video is made (posting releases its held posts)
on_event: list = []        # callbacks (event name, details), for things worth telling the outside world (webhooks)
_stopped: set = set()      # videos that failed: their clips still being made are not marked done
_unsaved: dict = {}        # job id -> job whose last save failed: tried again on the next save and every minute
_loaded_users: set = set() # people whose videos are in memory (loading at start happens in the background)
_user_locks: dict = {}
_loading = {"done": False, "after": []}


class Busy(Exception):
    """That clip or video is already being made: asked twice (a double click), or still running."""


def fire(event: str, **details):
    """Tell whoever is listening that something happened (a video finished, a post went out). Never raises."""
    job = details.get("job")
    if REMOTE and job:           # a worker: the website runs the webhooks, emails and auto-posting for it
        try:
            workq.event(event, job.get("user"), job["id"], job.get("dir"))
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        return
    for fn in on_event:
        try:
            fn(event, details)
        except Exception:  # noqa: BLE001
            traceback.print_exc()

DEFAULTS = {"clip_mode": "ai",   # "ai": the AI picks how many clips, how long and which (studio/automode.py); "custom": the numbers
            "max_clips": 6, "min_len": 15, "max_len": 60, "ai_max_len": 90, "style": "soft", "layout": "face", "quality": 1080,
            "range_start": None, "range_end": None,
            "reel": 30,          # a highlight reel of about this many seconds is made by itself once the clips are done (0: none)
            "bleep": None,       # beep bad words: True or False for this video; None: as the studio says (on by default)
            "enhance": False,    # "Enhance audio": the clips' sound is cleaned up and evened out (studio/render.py)
            "zoom": False,       # "Auto zoom": a gentle push in on key words and at jump cuts (studio/render.py)
            "sfx": None,         # "Sound effects" (studio/sfx.py): True or False for this video; None: as the streamer says
            "music": None,       # "Music" (studio/music.py): "off", "auto" or a mood for this video; None: as the streamer says
            "transitions": None,  # "Transitions on cuts": True or False for this video; None: as the streamer says
            "color": None,       # "Colour": "natural" or "vivid" for this video; None: as the streamer says
            "post": None,        # posting for this video (setup page): {"autopost", "accounts", ...}; None: as the streamer says
            "facecam_pos": None,  # Facecam split: the webcam "top" or "bottom"; None: as the studio says (top)
            "facecam_sync": None,  # Facecam split: milliseconds the webcam picture is shifted; None: as the studio says (0)
            "edit": None}        # Auto edit for this one video ({"tight", "speed"}); None: the person's saved choice


LIMITS = {"max_clips": (1, 100), "min_len": (5, 120), "max_len": (10, 180), "quality": (360, 1080), "ai_max_len": (20, 90)}


def clean_options(options) -> dict:
    """Only known settings, each inside its allowed range. Raises ValueError on nonsense."""
    out = {}
    for k, v in (options if isinstance(options, dict) else {}).items():
        if k not in DEFAULTS or v in ("", None):
            continue
        if k in LIMITS:
            lo, hi = LIMITS[k]
            v = max(lo, min(hi, int(float(v))))
        elif k == "clip_mode":                   # anything else is "custom"
            from . import automode
            v = automode.clean(v)
        elif k == "style":
            v = v if looks.known(v) else DEFAULTS["style"]        # a ready-made look or one of this person's own
        elif k == "layout":
            v = v if v in render.LAYOUTS else DEFAULTS["layout"]
        elif k == "reel":
            v = int(float(v)) if int(float(v)) in (0, 30, 45, 60) else DEFAULTS["reel"]
        elif k == "facecam_pos":
            v = v if v in ("top", "bottom") else "top"
        elif k == "facecam_sync":
            from . import facecam
            v = facecam.clean_sync(v)
        elif k == "post":                        # this video's posting plan (studio/posting.plan_for)
            v = clean_post(v)
        elif k in ("bleep", "enhance", "zoom", "sfx", "transitions"):
            v = v is True or str(v).strip().lower() in ("1", "true", "on", "yes")
        elif k == "music":                       # "off" is kept: it is a choice, unlike None (as the streamer says)
            from . import music
            v = music.clean(v) or "off"
        elif k == "color":
            v = "vivid" if str(v).strip().lower() == "vivid" else "natural"
        elif k == "edit":                        # pauses cut and speed, for this video only (checked in studio/edl.py)
            if not isinstance(v, dict):
                raise ValueError("Those auto edit settings aren't valid.")
            from . import edl
            v = edl.clean(v)
        else:                                    # range_start, range_end: seconds into the video
            v = float(v)
            if not math.isfinite(v) or v < 0:
                raise ValueError("That part of the video isn't valid.")
        out[k] = v
    if out.get("range_end") is not None and out["range_end"] <= out.get("range_start", 0):
        raise ValueError("The end of the chosen part must be after its start.")
    return out


def job_dir(jid) -> Path:
    return Path(_jobs[jid]["dir"])


HIDDEN = ("dir", "user", "source_path", "recover", "_fixed", "remake", "auto_candidates")
# Bulky per-clip data that only making a clip or the clip editor needs: kept in clips/<clip id>.more.json, not in
# job.json and not in memory (a long video's caption words and camera path were most of what every job weighed).
MORE = ("fixed_words", "track")
_CLIP_PRIVATE = ("src", "fixed_words", "fixed_for", "track", "caption_edits", "parts", "more", "batch", "edit_render_pending")


def _finite(v):
    """A number the page can read: -inf / inf / NaN (a silent clip's level, saved before qa.py kept a floor) would
    make the whole video list fail as JSON."""
    if isinstance(v, float) and v != v:
        return None
    if isinstance(v, float) and v in (float("inf"), float("-inf")):
        return -120.0 if v < 0 else 120.0
    if isinstance(v, dict):
        return {k: _finite(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_finite(x) for x in v]
    return v


def public(job) -> dict:
    """What the browser may see: no server paths, no owner id."""
    with _lock:            # changes hold the lock too, so nothing changes while this is read
        out = {k: v for k, v in job.items() if k not in HIDDEN}
        out["source"] = {k: v for k, v in job["source"].items() if k not in ("path", "digest")}
        out["clips"] = [{**{k: _finite(v) for k, v in c.items() if k not in _CLIP_PRIVATE},
                         **({"parts": len(c["parts"])} if c.get("parts") else {})} for c in job["clips"]]
        ai = job.get("ai") or {}
        counts = _counts_missing(job) and not busy(job)
    if counts:
        want_counts(job)            # clips made before the swearing counts: counted in the background
    out["ai"] = {"tokens": ai.get("tokens", 0), "note": ai.get("note", ""), "used": bool(ai.get("model"))}   # never the model, never raw errors
    if cancellable(job) and _cancel_marker(job).is_file():
        out.update(status="cancelling", stage="Stopping video processing")
    if out["status"] == "queued":
        ext = workq.external()
        try:
            n, held = (workq.ahead().get(job["id"]), workq.held()) if ext else (_q.ahead().get(job["id"]), _q.held)
        except Exception:  # noqa: BLE001 - the database was busy for a moment: the place in line is left out
            n, held = None, False
        if n:
            out["stage"] = (f"High demand right now: {n} video{'s' if n != 1 else ''} ahead of yours" if held else
                            f"Waiting in line: {n} video{'s' if n != 1 else ''} ahead of yours")
        elif n == 0 and held:
            out["stage"] = "High demand right now: yours is next"
    return out


def _more_file(job, cid) -> Path:
    return Path(job["dir"]) / "clips" / f"{cid}.more.json"


def _put_aside(job, from_disk=False):
    """Move each clip's bulky data (MORE) out of the record into its own file. Called holding _lock. A clip whose
    file cannot be written keeps its data in memory and is tried again on the next save. `from_disk`: the job was
    just read from an older job.json; a file already there is newer and is kept. True when anything was moved."""
    moved = False
    for c in job.get("clips") or []:
        here = {k: c[k] for k in MORE if k in c}
        if not here:
            continue
        f = _more_file(job, c["id"])
        try:
            if not (from_disk and f.is_file()):
                f.parent.mkdir(parents=True, exist_ok=True)
                old = atomic.read_json(f, {}) if not from_disk else {}
                atomic.write_json(f, {**(old if isinstance(old, dict) else {}), **here})
            for k in here:
                c.pop(k, None)
            c["more"] = sorted(set(c.get("more") or ()) | set(here))
            moved = True
        except OSError:
            traceback.print_exc()
    return moved


def clip_more(job, clip) -> dict:
    """The clip's bulky data (caption words already tidied by the AI, the camera path), read from its file when it
    is not in memory. {} when there is none."""
    out = {}
    if clip.get("more"):
        got = atomic.read_json(_more_file(job, clip["id"]), {})
        out = got if isinstance(got, dict) else {}
    out.update({k: clip[k] for k in MORE if k in clip})
    return out


def with_more(job, clip) -> dict:
    """A copy of the clip with its bulky data filled in."""
    return {**clip, **clip_more(job, clip)}


def save(job):
    """Write the job to its job.json. The record is turned into text holding the lock (every change holds it too),
    then written outside it as a whole new file. A save that fails is never dropped quietly: it is reported and
    tried again (on the next save, and every minute by the housekeeping)."""
    ctx.bump(job.get("user"))
    text, seq, jid = None, 0, job["id"]
    for i in range(60):
        with _lock:
            try:
                _put_aside(job)
                text = json.dumps(job, indent=1)
                seq = _seq[jid] = _seq.get(jid, 0) + 1
                break
            except RuntimeError:  # changed mid-dump by code that did not hold the lock: try again in a moment
                pass
        time.sleep(0.02 if i < 20 else 0.1)
    d = Path(job["dir"])
    ok = False
    if text is not None and d.is_dir():
        with _write_locks[hash(jid) % len(_write_locks)]:
            if seq < _written.get(jid, 0):
                ok = True        # a newer copy was written meanwhile: this older one must not replace it
            else:
                try:
                    atomic.write_text(d / "job.json", text)
                    _written[jid] = seq
                    ok = True
                except OSError:
                    traceback.print_exc()
    elif text is not None:
        ok = True            # its folder is gone (deleted meanwhile): nothing to save into
    if ok:
        _unsaved.pop(job["id"], None)
    else:
        print(f"Video {job.get('id')} could not be saved just now; it is tried again shortly.", flush=True)
        _unsaved[job["id"]] = job
    if _unsaved and not getattr(_retrying, "on", False):
        retry_unsaved(skip=job["id"])
    if REMOTE:
        workq.changed(job.get("user"), job["id"], job["dir"])


_retrying = threading.local()
_seq: dict = {}            # job id -> number of the latest copy turned into text
_written: dict = {}        # job id -> number of the copy last written to job.json
_write_locks = [threading.Lock() for _ in range(64)]


def retry_unsaved(skip=None):
    """Save again the jobs whose last save failed. Never raises."""
    _retrying.on = True
    try:
        for jid, job in list(_unsaved.items()):
            if jid != skip and _jobs.get(jid) is job:
                save(job)
            elif _jobs.get(jid) is not job:
                _unsaved.pop(jid, None)          # deleted meanwhile
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    finally:
        _retrying.on = False


def _set(job, **kw):
    with _lock:
        job.update(kw)
    save(job)


def change(job, fn):
    """Change a job (or its clips) holding the lock: fn(job). Returns what fn returned."""
    with _lock:
        return fn(job)


def busy(job) -> bool:
    """Is this video, or any of its clips or reels, being made or waiting to be? Then it must not be deleted."""
    with _lock:
        return job.get("status") in ("queued", "running", "live") or any(
            c.get("status") in ("queued", "rendering") for c in job.get("clips") or [])


def _remap(path, folder: Path):
    """Paths saved before data moved into per-user folders (or on another machine): find the file by name."""
    if path and not Path(path).exists():
        cand = folder / Path(str(path).replace("\\", "/")).name
        if cand.exists():
            return str(cand)
    return path


def _read_file(f: Path, uid: str):
    """A job as saved, with its folder and owner filled in and old paths found again. None if it cannot be read."""
    job = atomic.read_json(f, None)
    if not isinstance(job, dict) or not job.get("id"):
        return None
    job.update(dir=str(f.parent), user=uid)
    job.setdefault("kind", "video")
    job.setdefault("creator", None)
    job.setdefault("clips", [])
    if job.get("source_path"):
        job["source_path"] = _remap(job["source_path"], f.parent)
    if job.get("source", {}).get("path"):
        job["source"]["path"] = _remap(job["source"]["path"], f.parent)
    for c in job.get("clips", []):
        if c.get("src"):
            c["src"] = _remap(c["src"], f.parent / "clips")
    if _put_aside(job, from_disk=True):
        job["_fixed"] = True          # saved again once read (jobs.start): the next start reads a far smaller job.json
    return job


def _keep(job, uid):
    """Into memory, unless a record of this video is already there (work in progress holds that one)."""
    with _lock:
        if job["id"] in _jobs:
            return False
        _jobs[job["id"]] = job
        _by_user.setdefault(uid, {})[job["id"]] = job
        return True


def _load_file(f: Path, uid: str, busy=()):
    """`busy`: ids of videos a worker process has in hand (SYNOFEX_WORKERS=external). Those are read as they are:
    the worker carries on with them, nothing here starts them again."""
    job = _read_file(f, uid)
    if job is None or job["id"] in _jobs:
        return
    if job["id"] in busy:
        _keep(job, uid)
        return
    if cancellable(job) and _cancel_marker(job).is_file():
        with workq.file_lock("video-job-" + job["id"]):
            job = _read_file(f, uid) or job
            _finish_cancel(job)
        _keep(job, uid)
        return
    if job.get("status") in ("queued", "running") and job.get("kind") != "live":
        # Picked up again as soon as the server is back (jobs.start), from the last finished part of the transcript.
        job.update(status="queued", stage="Picking up where it stopped", error=None, resume=True)
    if job.get("status") == "live":
        job.update(status="done", stage="Recording paused by a server update", was_live=True, _fixed=True)
    buffered = job.get("kind") == "live" and any((f.parent / "buffer").glob("*.ts"))
    for c in job.get("clips", []):
        if c.get("batch") and c.get("status") == "queued" and job.get("status") not in ("queued", "running"):
            _batch_jobs.add(job["id"])     # still waiting in the owner's beep line: let in from there, a few at a time
            continue
        c.pop("batch", None)
        if c.get("status") in ("rendering", "queued"):
            job["_fixed"] = True
            if buffered and not c.get("src"):
                c["status"] = "queued"  # the stream is still on disk: live.recover() finishes these
                job["recover"] = True
            elif job.get("resume"):
                c["status"] = "queued"  # the video is being picked up again: this clip is made then
            elif job.get("kind") != "live" and (f.parent / "words.json").is_file():
                c["status"] = "queued"  # a single clip being re-made: jobs.start() makes it again
                job.setdefault("remake", []).append(c["id"])
            else:
                c.update(status="error", error="Interrupted by a restart. Open it and press Save and re-make.")
    _keep(job, uid)


def _user_lock(uid):
    with _lock:
        return _user_locks.setdefault(uid, threading.Lock())


def load_user(uid: str, busy=()):
    """Read one person's videos into memory (any already there are left as they are)."""
    with _user_lock(uid):
        d = config.USERS_DIR / uid
        for f in list((d / "jobs").glob("*/job.json")) + list((d / "creators").glob("*/*/*/job.json")):
            _load_file(f, uid, busy)
        _loaded_users.add(uid)


def ensure_user(uid):
    """This person's videos are in memory: read now if the background loading has not reached them yet (or they
    were let go of by the memory retention). Cheap once they are."""
    if uid and uid not in _loaded_users and (config.USERS_DIR / uid).is_dir():
        load_user(uid, _busy_keys[0])


_busy_keys = [set()]


def load_all(busy=()):
    for d in sorted(config.USERS_DIR.iterdir()) if config.USERS_DIR.is_dir() else []:
        if d.is_dir() and d.name not in _loaded_users:
            try:
                load_user(d.name, busy)
            except Exception:  # noqa: BLE001 - one unreadable folder never stops the others
                traceback.print_exc()


def loaded() -> bool:
    """Has everyone's work been read into memory since the start?"""
    return _loading["done"]


def when_loaded(fn):
    """Run fn once every video has been read at the start (straight away if that is done already)."""
    with _lock:
        if not _loading["done"]:
            _loading["after"].append(fn)
            return
    fn()


def _load_in_background(busy, then):
    """The site answers from the first second: videos are read on this thread, one person at a time (anyone who
    opens their page first has theirs read at once, see ensure_user). Then what was cut short is picked up again."""
    def run():
        t0 = time.time()
        try:
            load_all(busy)
            then()
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        with _lock:
            _loading["done"] = True
            after, _loading["after"] = _loading["after"], []
        for fn in after:
            try:
                fn()
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        n = len(_jobs)
        if n > 200 or time.time() - t0 > 5:
            print(f"Read {n} videos into memory in {time.time() - t0:.1f}s.", flush=True)
    threading.Thread(target=run, daemon=True, name="jobs-load").start()


def refresh(jid: str, folder: str = "", uid: str = ""):
    """The website's side (SYNOFEX_WORKERS=external): a worker changed this video, so it is read again from its file,
    into the same record everyone already holds. A video the website did not know yet (a reel a worker made) is
    added. Returns the job, or None."""
    with _lock:
        job = _jobs.get(jid)
    if job:
        folder, uid = job["dir"], job["user"]
    if not folder or not uid:
        return job
    f = Path(folder) / "job.json"
    if not f.is_file():
        return job
    new = _read_file(f, uid)
    if new is None or new["id"] != jid:
        return job
    with _lock:
        job = _jobs.get(jid)
        if job is None:
            _jobs[jid] = job = new
            _by_user.setdefault(uid, {})[jid] = job
        else:
            for k in [k for k in job if k not in new]:      # never empty for a moment: a page may be reading it
                job.pop(k, None)
            job.update(new)
    ctx.bump(uid)
    return job


def all_jobs() -> list:
    """Every user's jobs. Only for background work; never send this to a browser."""
    with _lock:
        return list(_jobs.values())


def list_jobs(limit: int = 0, before: float = None):
    """This person's videos, newest first. `limit`: at most that many (0: all), `before`: only older than this
    moment (for "Load more" on the page)."""
    u = ctx.uid()
    ensure_user(u)
    with _lock:
        rows = sorted((dict(j) for j in _by_user.get(u, {}).values()), key=lambda j: -j["created"])
    if before is not None:
        rows = [j for j in rows if j["created"] < before]
    return rows[:limit] if limit else rows


def get(jid):
    """The job, only if it belongs to whoever this code is running for."""
    job = _jobs.get(jid)
    if job is None:
        u = ctx.uid_or_none()
        if u and u not in _loaded_users:
            ensure_user(u)
            job = _jobs.get(jid)
    return job if job and job["user"] == ctx.uid() else None


def _made_since(seconds: float, uid: str = None) -> int:
    u, since = uid or ctx.uid(), time.time() - seconds
    ensure_user(u)
    return sum(1 for j in list(_by_user.get(u, {}).values()) if j["kind"] == "video" and (j.get("created") or 0) >= since)


def made_today(uid: str = None) -> int:
    """Videos this account started in the last 24 hours (highlight reels and re-made clips not counted)."""
    return _made_since(86400, uid)


def made_month(uid: str = None) -> int:
    """Videos this account started in the last 30 days: what a plan's monthly count (Free: 30) is used up by.
    A video that was deleted is no longer counted."""
    return _made_since(30 * 86400, uid)


def busy_count() -> int:
    u = ctx.uid()
    ensure_user(u)
    return sum(1 for j in list(_by_user.get(u, {}).values()) if j["kind"] == "video" and j["status"] in ("queued", "running"))


def waiting_total() -> int:
    return sum(1 for j in list(_jobs.values()) if j["kind"] == "video" and j["status"] == "queued")


def queue_epoch() -> int:
    return _q.epoch + workq.epoch()


def running_now() -> int:
    if workq.external():
        try:
            return workq.counts()["video"]["running"]
        except Exception:  # noqa: BLE001
            return 0
    return _q.running


# Clips of a live recording are always made next to the recording, in the website: the recording keeps changing that
# job while it runs, so a worker must not hold a second copy of it.
_EDITABLE = ("start", "end", "hook", "title", "description", "style", "layout", "cap_y", "hook_y", "cap_size", "caption_edits", "edit",
             "bleep", "bleep_edits", "status", "stage", "named", "edit_render_pending", "edit_renders")


def _put(item, user=None, if_absent=False):
    """Into the line. In the website with SYNOFEX_WORKERS=external (and in a worker) the line is the database, so a
    worker process does the work; otherwise the line in this process (_q). Whole videos go to the owner's video line,
    highlight reels to their heavy line, a single clip made again to the quick line."""
    kind, jid, cid = item
    job = _jobs.get(jid) if kind != "fn" else None
    lane = "video" if kind == "job" else "heavy" if kind == "reel" else "quick"
    if job and workq.external() and not (job.get("kind") == "live" and kind != "job"):
        args = {"cid": cid} if cid else {}
        clip = next((c for c in job.get("clips", []) if c.get("id") == cid), None) if cid else None
        if clip is not None:      # what the person just changed, in case a worker already holds this video
            with _lock:
                args["clip"] = {k: clip[k] for k in _EDITABLE if k in clip}
        prio = 0
        if kind in ("job", "reel"):
            try:
                from . import plans
                prio = plans.priority(job["user"])
            except Exception:  # noqa: BLE001
                prio = 0
        workq.put(lane, kind, jid, f"{kind}:{jid}" + (f":{cid}" if cid else ""),
                  user=job["user"], dir=job["dir"], args=args, prio=prio, if_absent=if_absent)
        return
    if lane == "heavy" and job:
        _q.put(item, user=job["user"], lane="heavy")
    elif lane == "video":
        _q.put(item, user=user or (job or {}).get("user"))
    else:
        _q.put(item)


def clean_webcam(webcam):
    """A webcam box marked on the setup page before the video starts ({"cam", "game"}), made safe: the drawn box
    the video keeps ({"cam", "game", "how": "drawn"}), or None when there is none or the plan has no Facecam split or
    no drawing of the box (the webcam is then looked for, as before). Raises ValueError on a box outside the picture."""
    if not webcam:
        return None
    if not isinstance(webcam, dict):
        raise ValueError("The webcam box isn't valid.")
    from . import facecam, plans
    cam, game = facecam.clean_box(webcam.get("cam")), facecam.clean_box(webcam.get("game"))
    if not cam:
        return None
    try:
        if not (plans.has(ctx.uid(), "split") and plans.has(ctx.uid(), "webcam")):
            return None
    except Exception:  # noqa: BLE001
        pass
    return {"cam": cam, "game": game, "how": "drawn"}


class DuplicateVideo(Busy):
    pass


def _source_key(source):
    key = media.source_key(source)
    path = source.get("path")
    if not key and source.get("type") == "file" and path and Path(path).is_file():
        return media.file_digest([Path(path)])
    return key


def create(source: dict, options: dict, enqueue=True, creator=None, kind="video", webcam=None) -> dict:
    """Create a job, rejecting a source already queued or running for its owner."""
    drawn = clean_webcam(webcam)
    chosen = clean_options(options)
    if kind != "video":
        return _create(source, chosen, enqueue, creator, kind, drawn)
    uid = ctx.uid()
    with workq.file_lock("submit-videos-" + uid):
        key = _source_key(source)
        if key:
            folder = config.USERS_DIR / uid
            records = (*folder.glob("jobs/*/job.json"), *folder.glob("creators/*/videos/*/job.json"))
            for record in records:
                existing = atomic.read_json(record, {})
                if isinstance(existing, dict) and cancellable(existing) and _source_key(existing.get("source") or {}) == key:
                    raise DuplicateVideo("This video is already queued or being processed.")
            if source.get("type") == "file":
                source = {**source, "digest": key}
        return _create(source, chosen, enqueue, creator, kind, drawn)


def _create(source, chosen, start, creator, kind, drawn):
    jid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:10]
    c = creators.get(creator) if creator else None
    if c:
        d = creators.root(c["id"]) / ("live" if kind == "live" else "videos") / jid
        base = {**DEFAULTS, **{k: c[k] for k in ("max_clips", "min_len", "max_len", "style", "layout")}, "ai_max_len": c.get("ai_max_len") or 90,
                "clip_mode": c.get("clip_mode") or "custom"}
    else:
        d, base, creator = config.user_dir(ctx.uid()) / "jobs" / jid, dict(DEFAULTS), None
    d.mkdir(parents=True)
    if "clip_mode" not in chosen and any(k in chosen for k in ("max_clips", "min_len", "max_len")):
        chosen["clip_mode"] = "custom"     # a caller that sends its own count or lengths and no mode (the API, older pages) gets exactly those
    opts = {**base, **chosen}
    if opts.get("clip_mode") == "ai":      # the AI decides: up to the account's limit (below), each clip 15 to 90 seconds
        from . import automode
        lo, hi = automode.lengths(opts.get("ai_max_len"))      # each clip at most the longest the person picked
        opts.update(max_clips=LIMITS["max_clips"][1], min_len=lo, max_len=hi)
    if opts["min_len"] >= opts["max_len"]:
        opts["min_len"] = max(5, opts["max_len"] - 5)
    try:                                   # the plan decides how many clips one video may have
        from . import plans
        opts["max_clips"] = min(int(opts["max_clips"]), plans.clip_limit(ctx.uid()))
    except Exception:  # noqa: BLE001
        pass
    job = {"id": jid, "user": ctx.uid(), "kind": kind, "creator": creator, "dir": str(d), "created": time.time(), "source": source,
           "options": opts, "status": "queued", "stage": "Waiting", "progress": 0.0,
           "title": source.get("name", ""), "uploader": "", "duration": 0, "clips": [], "error": None, "ai": {}}
    from . import edl
    # how the clips are edited: what was chosen for this video on the setup page, else the person's saved "Auto edit"
    job["edit"] = opts.pop("edit", None) or edl.prefs(job["user"])
    job["bleep"] = profanity.job_settings(c, opts.get("bleep"))   # bad words: the studio's choices as they were then
    if drawn:
        job["webcam"] = drawn
    ensure_user(job["user"])                   # their older videos are read first, so this one is never read twice
    with _lock:
        _jobs[jid] = job
        _by_user.setdefault(job["user"], {})[jid] = job
    if start:
        enqueue(job)
    else:
        save(job)
    return job


def enqueue(job):
    with workq.file_lock("video-job-" + job["id"]):
        if job.get("status") == "cancelled" or _cancel_marker(job).is_file():
            return
        save(job)
        _put(("job", job["id"], None), user=job["user"])


def cancellable(job):
    return job.get("kind", "video") == "video" and job.get("status") in ("queued", "running")


def _cancel_marker(job):
    return Path(job["dir"]) / "cancel.requested"


def _finish_cancel(job):
    with _lock:
        if job.get("status") == "cancelled":
            return
        job["clips"] = [c for c in job["clips"] if c.get("status") == "done"]
        job.pop("resume", None)
        job.update(status="cancelled", stage="Video processing cancelled", error=None)
    save(job)


def unqueue(job) -> bool:
    """Remove a waiting video from the queue used by this server."""
    if workq.external():
        return workq.cancel("job:" + job["id"])
    return _q.cancel(job["user"], job["id"])


def cancel(job):
    with workq.file_lock("video-job-" + job["id"]):
        external = workq.external()
        if external:
            job = refresh(job["id"])
        if job.get("status") == "cancelled":
            return job
        if not cancellable(job):
            raise Busy("This video is no longer being processed.")
        marker = _cancel_marker(job)
        if not marker.is_file():
            atomic.write_text(marker, "cancelled\n")
        if job["status"] == "queued":
            unqueue(job)
            _finish_cancel(job)
        else:
            ctx.bump(job["user"])
        if external:
            workq.signal("job", job["user"], job["id"], job["dir"])
        return job


def submit(fn):
    """Run a small task on the quick line, in order (no owner: nothing to take turns with)."""
    _q.put(("fn", ctx.bind(fn), None))


def submit_heavy(fn, user):
    """Heavy work for one person (video editor fetch or export, a dub's sound): their heavy line, one of theirs at a
    time, taking turns with everyone else's and waiting while the machine is near full."""
    _q.put(("heavy", ctx.bind(fn), None), user=user or ctx.uid_or_none() or "-", lane="heavy")


def submit_task(name: str, key: str, user: str, fn, folder: str = "", lane: str = "quick", **args):
    """Work that a worker process can also run: by name, with plain arguments (registered with workq.task). With
    SYNOFEX_WORKERS=inline it goes to the line here instead (quick, or the person's heavy line)."""
    if workq.external():
        workq.put(lane, "task", name, key, user=user, dir=folder, args=args)
    elif lane == "heavy":
        submit_heavy(fn, user)
    else:
        submit(fn)


def submit_live(fn):
    """Live-stream renders and cleanups: their own worker, so a long video can never hold them up."""
    _live_q.put(ctx.bind(fn))


def _live_worker():
    while True:
        try:
            fn = _live_q.get()
            fn()
        except Exception:  # noqa: BLE001 - this thread never stops
            traceback.print_exc()


def delete(jid, force=False):
    """Delete a video and its folder. Refused (False) while it or any of its clips is being made, unless `force`."""
    with _lock:
        job = _jobs.get(jid)
        if job and not force and busy(job):
            return False
        job = _jobs.pop(jid, None)
        if job:
            _by_user.get(job["user"], {}).pop(jid, None)
            _unsaved.pop(jid, None)
            _seq.pop(jid, None)
            _written.pop(jid, None)
    if job:
        ctx.bump(job["user"])
        shutil.rmtree(job["dir"], ignore_errors=True)
    return bool(job)


def record_edit_render(job, clip, seconds):
    token = credits.reserve_edit_render(job["user"], job["id"], clip.get("title") or job.get("title"), seconds,
                                        clip.get("edit_renders", 0))
    clip["edit_render_pending"] = {"token": token, "version": clip.get("version", 0)}


def _settle_edit_render(job, clip):
    pending = clip.get("edit_render_pending")
    if pending is None:
        return
    if clip.get("status") == "done" and clip.get("version", 0) > pending["version"]:
        clip["edit_renders"] = clip.get("edit_renders", 0) + 1
    else:
        credits.refund_edit_render(job["user"], pending["token"], job["id"], clip.get("title") or job.get("title"))
    clip.pop("edit_render_pending", None)


def queue_edit_render(job, clip, kind):
    try:
        save(job)
        _put((kind, job["id"], clip["id"]))
    except Exception:
        with _lock:
            clip.update(status="error", error="This edit could not enter the render queue.")
            _settle_edit_render(job, clip)
        save(job)
        raise


def request_render(jid, cid, changes: dict, *, manual=False):
    """Make one clip again with the person's changes. Raises ValueError for changes that are not valid and Busy when
    this clip or its video is already being made (two clicks make one re-make, not two)."""
    job = _jobs[jid]
    with _lock:
        clip = next(c for c in job["clips"] if c["id"] == cid)
        new = dict(clip)
        for key in ("edit_render_pending", "edit_renders"):
            new.pop(key, None)
    for k in ("start", "end"):
        if k in changes:
            new[k] = round(float(changes[k]), 2)
    if "src_offset" in clip:  # live clip: can only move inside the saved piece of stream
        new["start"] = max(new["start"], clip["src_offset"])
        new["end"] = min(new["end"], clip["src_end"])
    if not (math.isfinite(new["start"]) and math.isfinite(new["end"])) or new["start"] < 0:
        raise ValueError("Those times aren't valid.")
    if not 3 <= new["end"] - new["start"] <= 180:
        raise ValueError("A clip can be 3 to 180 seconds long.")
    for k in ("hook", "title", "description", "style", "layout"):
        if k in changes:
            new[k] = str(changes[k])[:{"hook": 60, "title": 100, "description": 2000}.get(k, 20)]
    for k in ("cap_y", "hook_y"):                 # where the captions and the heading sit, when the person moved them
        if k in changes:
            if changes[k] in (None, ""):
                new.pop(k, None)
            else:
                new[k] = render.place(changes[k], None)
                if new[k] is None:
                    raise ValueError("That position isn't valid.")
    if "cap_size" in changes:
        size = changes["cap_size"]
        if type(size) is not int or not 50 <= size <= 200:
            raise ValueError("Caption size must be between 50% and 200%.")
        new["cap_size"] = size
    if "caption_edits" in changes:
        new["caption_edits"] = _clean_edits(changes["caption_edits"])
    if "bleep" in changes:                        # this clip's own "Beep bad words" switch, over the video's
        if not isinstance(changes["bleep"], bool) and changes["bleep"] is not None:
            raise ValueError("That beep setting isn't valid.")
        new["bleep"] = changes["bleep"]
    if "bleep_edits" in changes:                  # single words beeped (true) or never beeped (false), by their start
        new["bleep_edits"] = profanity.clean_marks(changes["bleep_edits"])
    if "tight" in changes or "speed" in changes:      # this clip's own editing, over the video's (studio/edl.py)
        from . import edl
        new["edit"] = edl.clean({**(clip.get("edit") or job.get("edit") or {"tight": False}),
                                 **{k: changes[k] for k in ("tight", "speed") if k in changes}})
    if not looks.known(new.get("style"), job.get("user")):
        new["style"] = DEFAULTS["style"]
    if new.get("layout") not in render.LAYOUTS:
        new["layout"] = DEFAULTS["layout"]
    if job.get("source_gone"):
        raise Busy("The original video was removed to save space, so this clip can't be made again.")
    with _lock:                                   # checked and marked in one step
        if (job.get("status") in ("queued", "running") or clip.get("status") in ("queued", "rendering")
                or clip.get("edit_render_pending") is not None):
            raise Busy("This clip is still being made. Try again when it has finished.")
        if manual:
            record_edit_render(job, clip, new["end"] - new["start"])
        for k in ("cap_y", "hook_y"):
            if k not in new:
                clip.pop(k, None)
        clip.update(new, status="queued")
    queue_edit_render(job, clip, "clip")


def _clean_edits(edits) -> dict:
    """Words the person retyped or removed in the editor: {"seconds into the video the word starts": "new text"}.
    An empty text removes the word from the captions."""
    if edits in (None, ""):
        return {}
    if not isinstance(edits, dict) or len(edits) > 600:
        raise ValueError("Those caption changes aren't valid.")
    out = {}
    for k, v in edits.items():
        t = float(k)
        if not math.isfinite(t) or t < 0:
            raise ValueError("Those caption changes aren't valid.")
        out[f"{t:.2f}"] = " ".join(re.sub(r"[\x00-\x1f\x7f{}\\]+", " ", str(v or "")).split())[:40]
    return out


def edited(words: list, edits) -> list:
    """The words with the person's own changes on top: retyped words changed, removed words gone."""
    if not edits:
        return words
    marks = [(float(k), v) for k, v in edits.items()]
    out = []
    for w in words:
        hit = next((v for t, v in marks if abs(t - w["s"]) <= 0.06), None)
        if hit is None:
            out.append(w)
        elif hit:
            out.append(dict(w, w=hit))
    return out


def shown_words(job, clip, words: list, lo: float, hi: float) -> list:
    """The caption words the editor shows between two moments of the video: the tidied ones a finished clip was
    made with where there are any, the words as heard around them. Never in Hindi or Urdu script."""
    span = clip.get("fixed_for") or [None, None]
    more = clip_more(job, clip) if span[0] is not None else {}
    fixed = more.get("fixed_words") or None
    if fixed:
        a, b = fixed[0]["s"], fixed[-1]["e"]
        raw = [w for w in words if lo <= w["s"] < a - 0.01] + list(fixed) + [w for w in words if b + 0.01 < w["s"] <= hi]
        raw = [w for w in raw if lo <= w["s"] <= hi]
    else:
        raw = [w for w in words if lo <= w["s"] <= hi]
    return [{"w": w["w"], "s": round(w["s"], 2), "e": round(w["e"], 2)} for w in roman.words(raw)]


def read_words(job) -> list:
    """The video's transcript ([] when it is missing or unreadable)."""
    got = atomic.read_json(Path(job["dir"]) / "words.json", [])
    return got if isinstance(got, list) else []


def bleep_for(job, clip, heard, shown, off=0.0, start=None, end=None):
    """Bad words in one clip (studio/profanity.py): what render_clip needs to silence and beep them, and the caption
    words with them masked. `heard`: the video's words as heard (its own clock); `shown`: the caption words, already
    on the clip's own clock (minus `off`). A video made before this existed (no "bleep" settings) is left as it was.
    Returns (plan or None, caption words)."""
    st = job.get("bleep")
    if not st and clip.get("bleep"):             # an older video, switched on for this clip in the editor
        st = profanity.job_settings(creators.get(job.get("creator")))
    if not st:
        return None, shown
    s0 =(clip["start"] if start is None else start) - off
    e0 = (clip["end"] if end is None else end) - off
    pool = [dict(w, s=w["s"] - off, e=w["e"] - off) for w in heard if s0 - 1 <= w["s"] - off <= e0 + 1] + list(shown)
    marks = {}
    for k, v in (clip.get("bleep_edits") or {}).items():
        try:
            marks[f"{float(k) - off:.2f}"] = v
        except (TypeError, ValueError):
            pass
    try:
        plan = profanity.plan(pool, s0, e0, st, marks, clip.get("bleep"))
        if not plan:
            return None, shown
        return plan, profanity.caption_words(shown, plan["spans"], plan["caps"])
    except Exception:  # noqa: BLE001 - a clip is still made, only without beeps
        traceback.print_exc()
        return None, shown


def swear_check(job, words, log):
    """For picking clips: a function that says whether a moment has so much swearing that it is not made (over the
    video's limit, 40% by default; 0 never skips). Each skipped moment is told once, in plain words, through `log`.
    None when nothing is ever skipped."""
    st = job.get("bleep") or {}
    try:
        if not st or not int(st.get("skip") or 0):
            return None
        bad = profanity.find(words, st.get("extra") or ())
    except Exception:  # noqa: BLE001 - never a reason for a video to fail
        traceback.print_exc()
        return None
    if not bad:
        return None
    told = []

    def reject(c):
        try:
            s, e = float(c["start"]), float(c["end"])
            pct = profanity.too_much(bad, s, e, st["skip"])
            if pct and not any(min(e, b) - max(s, a) > 0.5 * (e - s) for a, b in told):
                told.append((s, e))
                log(profanity.skipped_note(pct))
            return bool(pct)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            return False
    return reject


# ---------------------------------------------------------------- bad words in the Library
# Each clip card says whether the clip has swearing and how many words were beeped. The count is made from the words
# we already have (studio/profanity.py, no AI), once per clip, and kept on the clip as "swear"; "bleeps" (how many
# words the saved clip beeps) comes from making the clip. Beeping many clips at once never starts them all together:
# they wait in the person's own line ("batch") and at most BLEEP_AT_ONCE of that person's clips are made at a time.
BLEEP_AT_ONCE = max(1, int(config.env("SYNOFEX_BLEEP_AT_ONCE", "2") or 2))
BLEEP_WAITING_MOST = 300           # clips one person may have waiting for beeps at once
_batch_jobs: set = set()           # videos with clips waiting in that line
_swear_todo: "queue.Queue" = queue.Queue()
_swear_asked: set = set()          # videos whose counts are being made, so each is asked for once
_feeder = {"on": False}


def video_bleep(job) -> tuple:
    """(the video's bad-word settings, where they come from: "video", "studio" or "default"). A video made before
    beeps existed has none of its own: its studio's settings (or the defaults) are what a change starts from."""
    st = job.get("bleep")
    if st:
        return dict(st), "video"
    c = creators.get(job.get("creator")) if job.get("creator") else None
    return profanity.job_settings(c), "studio" if c else "default"


def beeps_on(job, clip) -> bool:
    """Whether a clip is made with beeps: its own switch, else the video's (a video made before beeps: off)."""
    if isinstance(clip.get("bleep"), bool):
        return clip["bleep"]
    return bool((job.get("bleep") or {}).get("on"))


def swear_count(job, clip, words=None) -> int:
    """How many bad words are said in a clip, counted from the video's words (no AI) and kept on the clip."""
    extra = list((job.get("bleep") or {}).get("extra") or ())
    if words is None:
        words = read_words(job)
    a, b = float(clip["start"]), float(clip["end"])
    inside = [w for w in words if w.get("w") and float(w.get("e", 0)) > a and float(w.get("s", 0)) < b]
    n = len(profanity.find(inside, extra)) if inside else 0
    with _lock:
        clip["swear"] = n
    return n


def _counts_missing(job) -> bool:
    return any(c.get("status") == "done" and c.get("kind") != "reel" and "swear" not in c for c in job.get("clips") or [])


def want_counts(job):
    """Count the swearing of clips made before the counts existed, in the background: the list is never slowed."""
    jid = job["id"]
    if jid in _swear_asked or REMOTE:
        return
    _swear_asked.add(jid)
    _swear_todo.put(jid)
    if not _feeder.get("counts"):
        _feeder["counts"] = True
        threading.Thread(target=_count_worker, daemon=True, name="swear-counts").start()


def _count_worker():
    while True:
        jid = _swear_todo.get()
        try:
            job = _jobs.get(jid)
            if job and not busy(job) and _counts_missing(job):
                words = read_words(job)
                for c in list(job.get("clips") or []):
                    if c.get("status") == "done" and c.get("kind") != "reel" and "swear" not in c:
                        swear_count(job, c, words)
                save(job)
        except Exception:  # noqa: BLE001 - a count that fails is only left out
            traceback.print_exc()
        finally:
            _swear_asked.discard(jid)


def queue_bleep(job, clip, on: bool, force: bool = False, follow: bool = False) -> str:
    """Put one clip in its owner's beep line, to be made again with beeps on or off. Returns "" when it was put in
    line, or why not: "reel" (a highlight reel), "busy" (being made), "gone" (the original video was removed),
    "none" (turning beeps on, but no bad words are said in it), "same" (already as asked). `force`: made again even
    when it already looks as asked (the sound or captions changed). `follow`: the clip follows the video's switch."""
    if clip.get("kind") == "reel":
        return "reel"
    if job.get("status") in ("queued", "running", "live") or clip.get("status") not in ("done", "error"):
        return "busy"
    if job.get("source_gone"):
        return "gone"
    n = clip["swear"] if isinstance(clip.get("swear"), int) else swear_count(job, clip)
    if on and not n and not clip.get("bleep_edits"):
        return "none"
    done = clip.get("status") == "done" and not force
    if on and done and beeps_on(job, clip) and clip.get("bleeps"):
        return "same"                             # already beeped
    if not on and done and not clip.get("bleeps"):
        if beeps_on(job, clip):                   # nothing beeped in the saved clip: only later re-makes change
            with _lock:
                clip["bleep"] = False
            save(job)
        return "same"
    with _lock:
        if job.get("status") in ("queued", "running", "live") or clip.get("status") in ("queued", "rendering"):
            return "busy"
        clip.update(bleep=None if follow else bool(on), status="queued", batch=time.time(), bleep_job="on" if on else "off",
                    error=None)
        _batch_jobs.add(job["id"])
    save(job)
    start_feeder()
    return ""


def waiting_bleeps(uid: str) -> int:
    """How many of this person's clips are waiting in their beep line."""
    with _lock:
        return sum(1 for jid in _batch_jobs for c in (_jobs.get(jid) or {}).get("clips") or []
                   if c.get("batch") and _jobs[jid]["user"] == uid)


def feed_bleeps() -> int:
    """Let waiting clips into the line where clips are made, fairly: each person has at most BLEEP_AT_ONCE of their
    clips being made again at a time (beeps or not), so one person beeping 50 clips never fills the machine.
    Returns how many were let in."""
    held = {}
    with _lock:
        for jid in list(_batch_jobs):
            job = _jobs.get(jid)
            mine = [c for c in (job or {}).get("clips") or [] if c.get("batch")]
            if not mine:
                _batch_jobs.discard(jid)
                continue
            for c in mine:
                held.setdefault(job["user"], []).append((c["batch"], job, c))
        go = []
        for uid, items in held.items():
            making = sum(1 for j in _by_user.get(uid, {}).values() for c in j.get("clips") or []
                         if c.get("status") in ("queued", "rendering") and not c.get("batch"))
            for _t, job, c in sorted(items, key=lambda x: x[0])[:max(0, BLEEP_AT_ONCE - making)]:
                c.pop("batch", None)
                go.append((job, c))
    for job, c in go:
        save(job)
        _put(("clip", job["id"], c["id"]), if_absent=True)
    return len(go)


def start_feeder():
    if _feeder["on"] or REMOTE:
        return
    _feeder["on"] = True

    def run():
        while True:
            time.sleep(1.0)
            try:
                if _batch_jobs:
                    feed_bleeps()
            except Exception:  # noqa: BLE001 - this thread never stops
                traceback.print_exc()
    threading.Thread(target=run, daemon=True, name="beep-line").start()


def clean_post(v) -> dict:
    """A video's own posting choices from the setup page, each checked."""
    if not isinstance(v, dict):
        raise ValueError("Those posting settings aren't valid.")
    out = {"autopost": v.get("autopost") is True,
           "accounts": [str(a)[:80] for a in v.get("accounts", []) if isinstance(a, str)][:20] if isinstance(v.get("accounts"), list) else [],
           "post_order": "best" if v.get("post_order") == "best" else "made"}
    for k, lo, hi, d in (("post_min_score", 0, 100, 75), ("post_gap_min", 5, 1440, 45), ("daily_cap", 1, 50, 6)):
        try:
            out[k] = max(lo, min(hi, int(float(v.get(k, d)))))
        except (TypeError, ValueError):
            out[k] = d
    return out


def can(job, fid: str) -> bool:
    """Does this video's owner's plan have this feature now (studio/plans.py)? A clip whose plan lost a feature is
    simply made without it: never refused, never broken."""
    try:
        from . import plans
        return plans.has(job.get("user"), fid)
    except Exception:  # noqa: BLE001
        return True


def sfx_for(job) -> bool:
    """Sound effects for this video's clips: its own choice when it made one, else its streamer's setting (off)."""
    if not can(job, "sfx"):
        return False
    own = (job.get("options") or {}).get("sfx")
    if isinstance(own, bool):
        return own
    c = creators.get(job.get("creator")) if job.get("creator") else None
    return bool(c and c.get("sfx"))


def _streamer(job) -> dict:
    return (creators.get(job.get("creator")) if job.get("creator") else None) or {}


def music_for(job) -> str:
    """Music for this video's clips: "" (none), "auto" or a mood. Its own choice when it made one, else its
    streamer's setting (none)."""
    from . import music
    if not can(job, "music"):
        return ""
    own = (job.get("options") or {}).get("music")
    if isinstance(own, str) and own:
        return music.clean(own)                  # "off" comes out as ""
    return music.clean(_streamer(job).get("music"))


def transitions_for(job) -> bool:
    """Transitions on jump cuts: the video's own choice when it made one, else its streamer's setting (off)."""
    if not can(job, "transitions"):
        return False
    own = (job.get("options") or {}).get("transitions")
    if isinstance(own, bool):
        return own
    return bool(_streamer(job).get("transitions"))


def color_for(job) -> str:
    """The colour look: "vivid" or "" (natural). The video's own choice when it made one, else its streamer's."""
    if not can(job, "vivid"):
        return ""
    own = (job.get("options") or {}).get("color")
    if own in ("vivid", "natural"):
        return "vivid" if own == "vivid" else ""
    return "vivid" if _streamer(job).get("color") == "vivid" else ""


def facecam_for(job) -> dict:
    """The webcam and game boxes and the split a video's studio saved (studio/facecam.py); nothing saved: {}."""
    from . import facecam
    c = creators.get(job.get("creator")) if job.get("creator") else None
    out = facecam.settings(c) if c else {}
    pos = (job.get("options") or {}).get("facecam_pos")      # chosen for this video on the setup page
    if pos in ("top", "bottom"):
        out["pos"] = pos
    sync = (job.get("options") or {}).get("facecam_sync")
    if sync is not None:
        out["sync"] = facecam.clean_sync(sync)
    if not can(job, "webcam"):                   # no hand-drawn boxes on this plan: the webcam is looked for instead
        out.pop("cam", None)
        out.pop("game", None)
        return out
    drawn = job.get("webcam") or {}
    if drawn.get("how") == "drawn":              # a box drawn by hand on this one video wins over everything else
        try:
            cam, game = facecam.clean_box(drawn.get("cam")), facecam.clean_box(drawn.get("game"))
        except ValueError:
            cam = game = None
        if cam:
            out.update(cam=cam, game=game, how="drawn")
    return out


def look_for_webcam(src, dur: float, width: int, height: int):
    """The webcam box looked for across a whole video (several stretches of it), or None. Slow: reads frames and
    looks for faces (studio/facecam.py)."""
    from . import facecam
    if not (dur > 20 and width and height):
        return facecam.find(src, 0.0, max(1.0, dur), width, height) if dur > 3 and width and height else None
    n, boxes = min(4, max(2, int(dur // 45))), []
    for k in range(n):                     # several stretches: the box most of them agree on (facecam.together)
        a = dur * (k + 0.5) / n - 12
        box = facecam.find(src, max(0.0, a), min(dur, max(0.0, a) + 25), width, height)
        if box:
            boxes.append(box)
        if len(boxes) >= 3:
            break
    return facecam.together(boxes)


def wide_picture(job):
    """(the video file, how long it is) of a wide video to show one still picture of, or None: the original video,
    else a saved piece of a live recording. Tall videos have no webcam corner to draw around."""
    if int(job.get("height") or 0) >= int(job.get("width") or 0):
        return None
    if job.get("source_path") and not job.get("source_gone") and Path(job["source_path"]).is_file():
        return Path(job["source_path"]), float(job.get("duration") or 0)
    for c in reversed(job.get("clips") or []):
        if c.get("src") and Path(c["src"]).is_file():
            return Path(c["src"]), float(c.get("src_end", 0) - c.get("src_offset", 0))
    return None


def _video_webcam(job, clip, src):
    """For the Facecam split: the webcam box looked for once across the whole video (several stretches), before the
    first clip, so the early clips get it too (a short clip on its own often misses a small webcam face). Kept on the
    video; a clip from a live recording piece (its own file) is left to its own look."""
    if not can(job, "split"):                    # no Facecam split on this plan: nothing to look for
        return None
    if clip.get("layout") != "split" or clip.get("src") or "webcam" in job:
        return (job.get("webcam") or None) if clip.get("layout") == "split" and not clip.get("src") else None
    found, dur = None, float(job.get("duration") or 0)
    box = look_for_webcam(src, dur, job.get("width"), job.get("height")) if dur > 20 else None
    if box:
        found = {"cam": box, "game": None, "how": "found"}
    with _lock:
        job["webcam"] = found or {}
    save(job)
    return found


def render_one(job, clip, words):
    d = Path(job["dir"])
    with _lock:
        if job["id"] in _stopped:
            clip.update(status="error", error="The video stopped before this clip was made.")
            stop = True
        else:
            clip["status"] = "rendering"
            stop = False
    save(job)
    if stop:
        return
    try:
        boxes = facecam_for(job)                 # read outside the lock: the studio's settings have their own
        seen = None if boxes.get("cam") else _video_webcam(
            job, clip, Path(clip["src"]) if clip.get("src") else Path(job["source_path"]))
        with _lock:
            off = clip.get("src_offset", 0.0)
            src = Path(clip["src"]) if clip.get("src") else Path(job["source_path"])
            if not clip.get("src"):
                clip["end"] = min(clip["end"], job["duration"])
            local = dict(clip, start=clip["start"] - off, end=clip["end"] - off, hook=roman.to_roman(clip.get("hook") or ""),
                         _look=looks.style(clip.get("style"), job.get("user")),
                         _edit=clip.get("edit") or job.get("edit"),       # how the clip is edited (studio/edl.py); older videos: as before
                         _enhance=bool((job.get("options") or {}).get("enhance")) and can(job, "enhance"),   # "Enhance audio", chosen for the video
                         _zoom=bool((job.get("options") or {}).get("zoom")) and can(job, "zoom"),            # "Auto zoom", chosen for the video
                         _sfx=sfx_for(job),                                # "Sound effects": the video's choice, else the streamer's
                         _music=music_for(job),                            # "Music": the same way (studio/music.py)
                         _transitions=transitions_for(job),                # "Transitions on cuts": the same way
                         _color=color_for(job),                            # "Colour": natural or vivid, the same way
                         _facecam=boxes,                                   # the studio's saved webcam box, for the split
                         # a webcam box found in another clip of this video: the webcam stays put during a video, and a
                         # short clip where the streamer's face is seen only now and then would miss it on its own
                         facecam=clip.get("facecam") or next((c["facecam"] for c in job["clips"] if c is not clip
                                                              and (c.get("facecam") or {}).get("how") == "found"), seen))
            if local.get("layout") == "split" and not can(job, "split"):
                local["layout"] = "face"          # the plan lost the Facecam split: Follow speaker instead
            span = [round(clip["start"], 2), round(clip["end"], 2), "en2"]      # "en2": captions made always-English
        fixed = clip_more(job, clip).get("fixed_words") if clip.get("fixed_for") == span else None
        if fixed and not any(roman.needs_roman(w.get("w", "")) for w in fixed):
            raw = fixed                        # already tidied for this exact span: no second AI call
        elif job.get("kind") == "live" and credits.out(job.get("user")):
            raw = [w for w in words if clip["start"] - 1 <= w["s"] <= clip["end"] + 1]    # the words as heard
        else:
            raw = [w for w in words if clip["start"] - 1 <= w["s"] <= clip["end"] + 1]
            try:
                usage.set_context(job.get("creator"), job.get("title") or "", job.get("id"))
                if "cap_style" not in job:            # once per video, from everything said in it (no AI call)
                    style = brain.caption_style(words, job.get("lang") or "", job.get("title") or "")
                    with _lock:
                        job.setdefault("cap_style", style)
                raw = brain.english_captions(raw, job.get("lang") or "", job.get("title") or "", style=job["cap_style"],
                                             youtube_english=lambda: _english_part(job, clip))
                with _lock:
                    clip.update(fixed_words=raw, fixed_for=span)
            except Exception:  # noqa: BLE001 - captions still render with the words as heard
                pass
        # the last word on it: whatever was said, nothing is drawn in Hindi or Urdu script
        # a live stream whose language is settled keeps one spelling (Roman Urdu or Roman Hindi) in every clip
        spell = (job.get("cap_style") or "") if job.get("lang_pinned") else ""
        near = [dict(w, s=w["s"] - off, e=w["e"] - off) for w in edited(roman.words(raw, spell), clip.get("caption_edits"))]
        local["_bleep"], near = bleep_for(job, clip, words, near, off)
        from . import plans
        local["_brand"] = plans.brand_for(job.get("user"))      # the account's watermark corner and outro, if it has them
        def waiting(n):                                # "Waiting: 2 clips ahead" on the card, until it starts
            with _lock:
                if n:
                    clip["ahead"] = n
                else:
                    clip.pop("ahead", None)
            save(job)
        # the heavy part takes a render slot (studio/lanes.py): a fixed number at once, live clips first, people in turn
        with lanes.render.turn(job.get("user") or "-", live=job.get("kind") == "live", on_wait=waiting):
            width, height = clip.get("src_size") or (job["width"], job["height"])
            out = render.render_clip(src, d / "clips", clip["id"], local, near, width, height)
            out = _quality(job, clip, src, d, local, near, out)
        asked = local.get("layout")
        if asked in ("split", "face") and out.get("layout") and out["layout"] != asked:
            # the framing that was asked for could not be made: said on the clip, never a silent swap
            from . import facetrack
            tall = int(job.get("height") or 0) >= int(job.get("width") or 1)
            out["layout_note"] = ("This video is already vertical, so it is used as it is: Facecam split needs a wide stream "
                                  "video to cut the webcam and the game from." if asked == "split" and tall else None) or (
                                 ("The face finder is not installed on this server, so " if not facetrack.available() else
                                   "No steady webcam was found in this video, so " if asked == "split" else
                                   "No steady face was found, so ")
                                  + "this clip uses Soft fill instead of " + ("Facecam split" if asked == "split" else "Follow speaker")
                                  + (". Draw the webcam box in the Look tab, or in the streamer's Settings to always split." if asked == "split" and facetrack.available() else "."))
        else:
            out["layout_note"] = None
        if out.get("file"):    # refresh the early visual check after each render
            try:
                seen = adult.check(job, clip, d / "clips" / out["file"], max(1.0, clip["end"] - clip["start"]))
                with _lock:
                    clip["adult"] = seen
                if seen.get("flag"):
                    creators.log(job["creator"], f"Looks 18+ ({seen['score']}% sure), not posted by itself: "
                                                 f"{clip.get('title') or clip.get('hook') or clip['id']}")
            except Exception:  # noqa: BLE001 - the clip is still made; it just isn't checked
                traceback.print_exc()
        if clip.get("needs_name") and out.get("file"):  # a loud reaction with no words heard: named from its frames
            try:
                got = adult.name_from_frames(job, clip, d / "clips" / out["file"], max(1.0, clip["end"] - clip["start"]))
                with _lock:
                    if got:
                        clip.update(got)
                    clip.pop("needs_name", None)
            except Exception:  # noqa: BLE001 - it keeps its plain title
                traceback.print_exc()
        if out.get("track"):
            out["track"]["start"] = clip["start"]        # the camera path's clock starts where this version started
        processing.check()
        from . import copyright_risk
        risk = copyright_risk.screen(job, clip, d / "clips" / out["file"], duration=out.get("length"),
                                     version=clip.get("version", 0) + 1) if out.get("file") else None
        processing.check()
        with _lock:
            if job["id"] in _stopped:                    # the video failed while this was being made
                raise RuntimeError("The video stopped before this clip was made.")
            clip.update(out, status="done", version=clip.get("version", 0) + 1, error=None)
            if risk is not None:
                clip["copyright_risk"] = risk
            else:
                clip.pop("copyright_risk", None)
            clip.pop("bleep_job", None)
            post = {k: clip.get(k) for k in ("title", "description", "hashtags", "hook", "start", "end", "score")}
            first = clip["version"] == 1
            if first:
                clip.setdefault("made_at", time.time())
        atomic.write_json(d / "clips" / f"{clip['id']}.json", post, indent=1)
        if clip.get("kind") != "reel":
            try:                                         # the swearing on the clip card (no AI)
                swear_count(job, clip, words)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        if first:
            creators.log(job["creator"], f"Clip ready (score {clip.get('score')}): {clip.get('title') or clip.get('hook')}")
            save(job)
            if REMOTE:            # a worker: the website runs auto-posting and the webhooks for it
                try:
                    workq.event("clip.ready", job.get("user"), job["id"], job["dir"], clip=clip["id"])
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
            for fn in ([] if REMOTE else on_clip_ready):
                try:
                    fn(job, clip)
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
    except Exception as e:  # noqa: BLE001
        with _lock:
            clip.update(status="error", error=safe.friendly(e, 400))
            clip.pop("bleep_job", None)
            clip.pop("ahead", None)
        try:
            creators.log(job["creator"], f"Clip failed: {safe.friendly(e, 200)}")
        except Exception:  # noqa: BLE001
            pass
    save(job)


def _recorded_after(src, start: float):
    """How many seconds of the source there are after `start` (None when that can't be told)."""
    try:
        out = media.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(src)], timeout=60)
        return float(str(out).strip()) - float(start)
    except Exception:  # noqa: BLE001 - only a refinement of the length check
        return None


SPLIT_FETCH = max(720, int(config.env("SYNOFEX_SPLIT_FETCH_HEIGHT", "1440") or 1440))


def fetch_height(options) -> int:
    """How tall a picture to download. Normally the quality that was asked for. For the Facecam split a sharper one
    when the platform has it (1440p by default): the webcam is a small corner of the stream that gets enlarged about
    three times, so every extra line of the source shows in the face."""
    q = int(options["quality"])
    return max(q, SPLIT_FETCH) if options.get("layout") == "split" else q


def _quality(job, clip, src, d, local, near, out) -> dict:
    """The quality check on a clip just made (studio/qa.py). Too quiet or too loud: its sound is levelled. A file that
    came out wrong: the clip is made once more. The result is kept on the clip as clip["qa"]; a clip that still fails
    is held back from auto-posting (studio/posting.py). A check that breaks only means "not checked": never an error."""
    from . import qa
    box = {"out": out}

    def remake():
        width, height = clip.get("src_size") or (job["width"], job["height"])
        box["out"] = render.render_clip(src, d / "clips", clip["id"], local, near, width, height)

    try:
        plan = qa.plan_for(out, near, local["start"], local["end"])
        left = _recorded_after(src, local["start"])
        if left is not None and plan.get("length"):
            # A live clip can reach past what has been recorded so far: it then ends where the recording ends. That
            # is the right clip, not a broken one, so it is measured against what was there (and never made again).
            speed = float(((out.get("cut") or {}).get("speed")) or 1.0) or 1.0
            plan["length"] = min(float(plan["length"]), max(0.0, left) / speed)
        r = qa.gate(d / "clips" / out["file"], plan, remake)
        box["out"]["qa"] = qa.summary(r)
        if r.get("checked") and (r.get("fixed") or not r.get("ok")):
            what = " and ".join({"remake": "made again", "level": "sound levelled"}[f] for f in r["fixed"]) or "checked"
            print(f"QA {clip['id']}: {what}; {'passed' if r['ok'] else r['held']}", flush=True)
    except Exception as e:  # noqa: BLE001 - never stops a clip
        print(f"QA {clip['id']}: not checked: {type(e).__name__}: {str(e)[:200]}", flush=True)
        box["out"]["qa"] = qa.summary(qa.not_checked(str(e)))
    return box["out"]


def _english_part(job, clip):
    """YouTube's English captions for just this clip, for a video in another language. Fetched once per video."""
    if (job.get("source") or {}).get("type") != "url":
        return None
    f = Path(job["dir"]) / "words_en.json"
    en = atomic.read_json(f, None) if f.is_file() else None
    if not isinstance(en, list):
        try:
            en = media.youtube_english_words(job["source"]["url"]) or []
        except Exception:  # noqa: BLE001 - YouTube often refuses its translations: the AI translates instead
            en = []
        atomic.write_json(f, en)       # asked once per video, refused or not
    return [w for w in en if clip["start"] - 0.5 <= w["s"] <= clip["end"] + 0.5]


# Above this many minutes only the pieces that become clips are fetched. On a server with a fast line and room on
# its disk a higher number is quicker: one download instead of one per clip (SYNOFEX_WHOLE_VIDEO_MIN=90).
LONG_VIDEO = max(1.0, float(config.env("SYNOFEX_WHOLE_VIDEO_MIN", "40") or 40)) * 60
PAD = 30               # seconds kept either side of a fetched piece: the editor shows them and lets the ends be dragged into them


def _fetch_piece(job, clip, full_audio):
    """Long videos: download just this clip's stretch and pin down exactly where it starts."""
    d = Path(job["dir"])
    o = job["options"]
    try:
        want = max(0.0, clip["start"] - PAD)
        until = min(job["duration"], clip["end"] + PAD)
        piece = media.download_section(job["source"]["url"], d / "clips", f"{clip['id']}.src", want, until,
                                       fetch_height(o), max_minutes=(until - want) / 60 + 1)
        wav = d / "clips" / f"{clip['id']}.wav"
        media.extract_audio(piece, wav)
        part = media.load_audio(wav)
        wav.unlink(missing_ok=True)
        meta = media.probe(piece)
        off = media.find_offset(full_audio, part, want)
        with _lock:
            clip.update(src=str(piece), src_offset=round(off, 2), src_end=round(off + meta["duration"], 2))
            clip["start"], clip["end"] = max(clip["start"], clip["src_offset"]), min(clip["end"], clip["src_end"])
            job.setdefault("width", meta["width"])
            job.setdefault("height", meta["height"])
    except Exception as e:  # noqa: BLE001
        with _lock:
            clip.update(status="error", error=f"Could not fetch this part of the video: {safe.friendly(e, 250)}")


BLOCK = 10 * 60         # long videos are transcribed and clipped one block at a time
PROGRESSIVE_FROM = 20 * 60


TRANSCRIPT_RETRY = (30, 90)     # seconds to wait before asking YouTube for the transcript again after "too many requests"


def youtube_transcript(url: str, stop, notes: list):
    """YouTube's transcript of the video, or None. When YouTube answers "too many requests" (HTTP 429) on every
    route, it is asked again after a short wait, the way a refused video download is tried again, so a long video is
    not sent whole to the paid speech service over a moment's refusal. Any other failure: None at once, as before."""
    for wait in (*TRANSCRIPT_RETRY, None):
        try:
            return media.youtube_words(url)
        except Exception as e:  # noqa: BLE001 - no transcript to borrow: ours is written as usual
            if wait is None or not reach.is_busy(str(e)):
                return None
            notes.append(f"YouTube transcript refused (too many requests), asking again in {wait} s")
            for _ in range(wait):
                stop.check()
                time.sleep(1)
    return None


def _covers(words: list, start: float, end: float) -> bool:
    """Is a borrowed transcript good enough to find clips with? It has to reach the end of the part being clipped
    and have a normal amount of talking in it; otherwise our own model writes the transcript."""
    inside = [w for w in words if start <= w["s"] <= end]
    minutes = max(0.5, (end - start) / 60)
    return len(inside) >= 25 * minutes and inside[-1]["s"] >= start + 0.85 * (end - start)


Stopped = processing.Stopped


def heard_once(folder: Path, a: int, b: int, audio, on_progress=None, stop=None, lang: str = None) -> list:
    """The transcript of audio[a:b] (samples), written by the speech model once and kept in heard/<a>-<b>.json, so a
    video picked up again after a restart never pays for the same part twice. `stop`: an Event; once set, the
    transcription stops at its next progress step (nothing more is sent to a paid speech service)."""
    f = Path(folder) / "heard" / f"{a}-{b}.json"
    got = atomic.read_json(f, None)
    if isinstance(got, list):
        return got

    def tp(p):
        if stop is not None and stop.is_set():
            raise Stopped("The video stopped.")
        if on_progress:
            on_progress(p)
    if stop is not None and stop.is_set():
        raise Stopped("The video stopped.")
    # `lang`: the video's language, decided by its first part, so every part is heard in one language and script
    words = transcribe.transcribe(audio[a:b], tp, language=lang) if lang else transcribe.transcribe(audio[a:b], tp)
    words = [dict(w) for w in words]
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        atomic.write_json(f, words)
    except OSError:
        traceback.print_exc()
    return words


def _run_job(job):
    """Make a whole video. Whatever goes wrong, everything it started is stopped (try/finally): downloads and
    transcripts not begun yet are cancelled, and clips still being made are marked as stopped, never as done."""
    stop = processing.Stop(_cancel_marker(job))
    stop.check()
    with processing.using(stop):
        key = _source_key(job["source"])
        lock = workq.file_lock("processing-" + hashlib.sha256(key.encode()).hexdigest(), check=stop.check) if key else contextlib.nullcontext()
        with lock:
            _process_video(job, stop)


def _process_video(job, stop):
    _stopped.discard(job["id"])
    fetch = ThreadPoolExecutor(1, thread_name_prefix="fetch")
    cpus = os.cpu_count() or 4
    renders = ThreadPoolExecutor(2 if cpus < 8 else min(6, cpus // 6), thread_name_prefix="clip")
    ahead = ThreadPoolExecutor(2, thread_name_prefix="ahead")
    futures, heard = [], {}
    ok = False
    try:
        _make_video(job, fetch, renders, ahead, futures, heard, stop)
        ok = True
    finally:
        if not ok:
            stop.set()
            _stopped.add(job["id"])
            for f in futures + list(heard.values()):
                f.cancel()
        renders.shutdown(wait=True, cancel_futures=not ok)
        ahead.shutdown(wait=True, cancel_futures=True)
        fetch.shutdown(wait=True, cancel_futures=True)


def _make_video(job, fetch, renders, ahead, futures, heard, stop):
    d = Path(job["dir"])
    o = job["options"]
    src = job["source"]
    t0 = time.time()
    notes = []
    auto = o.get("clip_mode") == "ai"     # "AI decides" (studio/automode.py)
    candidates = list(job.get("auto_candidates") or []) if auto else []
    swearing = []           # moments not made because of too much swearing, told in plain words
    usage.set_context(job["creator"], job["title"] or src.get("name"), job["id"])
    resuming = bool(job.pop("resume", False)) and (d / "words.json").is_file()
    with workq.file_lock("video-job-" + job["id"]):
        stop.check()
        if resuming:   # keep transcript parts, clips and AI answers already made
            _set(job, status="running", stage="Picking up where it stopped", error=None)
        else:
            _set(job, status="running", stage="Getting the audio", progress=0.03, error=None, clips=[], ai={}, done_blocks=0)
    video = None
    download_stop = processing.Stop(stop.marker, parent=stop)
    limit_min = config.MAX_VIDEO_HOURS * 60 + 5
    if src["type"] == "url":
        meta = media.info(src["url"])
        stop.check()
        if meta["kind"] != "video":
            raise RuntimeError("That link is a channel or playlist, not a single video. Paste the link of one video.")
        if ((o["range_end"] or meta["duration"]) - (o["range_start"] or 0)) > config.MAX_VIDEO_HOURS * 3600:
            raise RuntimeError(f"That is longer than {config.MAX_VIDEO_HOURS:g} hours. Choose a shorter part of it under Options.")
        if meta["is_live"]:
            raise RuntimeError("This link is a live stream, so it would never finish downloading. Open the creator, "
                               "put this link under Setup, and press Start recording instead.")
        _set(job, title=meta["title"], uploader=meta["uploader"], duration=meta["duration"])
        if not resuming and meta["duration"]:       # before anything is downloaded: does this account have room for it?
            why = credits.check_video(job["user"], credits.span(meta["duration"], o))
            if why:
                raise RuntimeError(why)
            credits.charge_minutes(job["user"], credits.span(meta["duration"], o), "Video minutes", job["id"],
                                   meta["title"] or "", once=f"min:{job['id']}")
        if not job.get("thumb") and media.save_thumb(d, url=src["url"]):
            _set(job, thumb=True)
        usage.set_context(job["creator"], meta["title"], job["id"])
        span = (o["range_end"] or meta["duration"]) - (o["range_start"] or 0)
        pieces = span > LONG_VIDEO or meta["duration"] <= 0
        if meta["duration"]:
            limit_min = meta["duration"] / 60 + 5      # never more than the video says it is (plus a little)
        if not pieces:  # shorter video: fetch all of it in the background while the audio is worked on
            with processing.using(download_stop):
                video = fetch.submit(processing.carry(media.download), src["url"], d, fetch_height(o), limit_min, download_stop)
        audio_file = media.download_audio(src["url"], d, lambda p: _set(job, progress=0.03 + 0.1 * p), max_minutes=limit_min,
                                          stop=stop)
    else:
        pieces, audio_file = False, Path(src["path"])
        info = media.probe(audio_file)
        if info["duration"] > config.MAX_VIDEO_HOURS * 3600:
            raise RuntimeError(f"That video is longer than {config.MAX_VIDEO_HOURS:g} hours, which is the limit.")
        _set(job, source_path=str(audio_file), width=info["width"], height=info["height"], duration=info["duration"])
        if not resuming and info["duration"]:
            why = credits.check_video(job["user"], credits.span(info["duration"], o))
            if why:
                raise RuntimeError(why)
            credits.charge_minutes(job["user"], credits.span(info["duration"], o), "Video minutes", job["id"],
                                   job.get("title") or "", once=f"min:{job['id']}")
        if not job.get("thumb") and media.save_thumb(d, video=audio_file):
            _set(job, thumb=True)
    wav = d / "audio.wav"
    stop.check()
    media.extract_audio(audio_file, wav)
    audio = media.load_audio(wav)
    wav.unlink(missing_ok=True)
    if src["type"] == "url":
        audio_file.unlink(missing_ok=True)
    if not job["duration"]:
        with _lock:
            job["duration"] = len(audio) / 16000
    lo = int((o["range_start"] or 0) * 16000)
    hi = min(len(audio), int(o["range_end"] * 16000)) if o["range_end"] else len(audio)
    span = (hi - lo) / 16000
    db = media.loudness_per_second(audio[lo:hi])

    vlock, vstate = threading.Lock(), {}

    def whole_video():
        """Wait for the background download once; retry it, or give up and use pieces."""
        with vlock:
            if "path" not in vstate:
                path = None
                try:
                    path = video.result()
                except Exception as e:  # noqa: BLE001 - sites sometimes refuse a download
                    if stop.is_set():
                        raise Stopped("The video stopped.")
                    notes.append(f"Video download refused once ({str(e)[-80:]}), retrying")
                    try:
                        path = media.download(src["url"], d, fetch_height(o), limit_min)
                    except Exception as e2:  # noqa: BLE001
                        notes.append(f"Whole-video download failed ({str(e2)[-80:]}), fetching clip parts instead")
                if path:
                    info = media.probe(path)
                    with _lock:
                        job.update(source_path=str(path), width=info["width"], height=info["height"])
                vstate["path"] = path
            return vstate["path"]

    exact = {}      # clip id -> (from, to, words): our own model's words for just that clip

    def make(clip, words_now):
        stop.check()
        if src["type"] == "url" and (pieces or not whole_video()):
            _fetch_piece(job, clip, audio)
        if clip["status"] != "error" and yt and yt[1].lower().startswith("en"):
            # The clip was found with YouTube's transcript. What is shown on screen comes from our own model,
            # run on just this clip: full punctuation, nothing blanked out, timings to the word.
            a0, b0 = max(lo, int((clip["start"] - 1.5) * 16000)), min(hi, int((clip["end"] + 1.5) * 16000))
            try:
                tw = [dict(w, s=round(w["s"] + a0 / 16000, 2), e=round(w["e"] + a0 / 16000, 2))
                      for w in heard_once(d, a0, b0, audio, stop=stop)]
            except Exception:  # noqa: BLE001 - the clip is still made, with YouTube's words
                tw = []
            if len(tw) >= 3:
                exact[clip["id"]] = (a0 / 16000, b0 / 16000, tw)
                words_now = tw
        if clip["status"] != "error":
            stop.check()
            render_one(job, clip, words_now)

    step = BLOCK * 16000 if span > PROGRESSIVE_FROM else hi - lo
    blocks = [(x, min(hi, x + step)) for x in range(lo, hi, step)] or [(lo, hi)]
    words, tokens, model = [], 0, None
    done_blocks = 0
    yt = None
    if src["type"] == "url" and config.YT_TRANSCRIPT and media.is_youtube(src["url"]):
        yt = youtube_transcript(src["url"], stop, notes)
        if yt and not _covers(yt[0], lo / 16000, hi / 16000):
            yt = None
        with _lock:
            job["transcript_from"] = "youtube" if yt else "own"
            job["lang"] = yt[1] if yt else ""          # the language spoken, when YouTube says (decides the captions)
    if resuming:
        words = atomic.read_json(d / "words.json", [])
        words = words if isinstance(words, list) else []
        done_blocks = min(int(job.get("done_blocks", 0)), len(blocks)) if words else 0
        tokens, model = int((job.get("ai") or {}).get("tokens", 0)), (job.get("ai") or {}).get("model")
        if done_blocks < len(blocks):     # words past the last finished part come again (from heard/ when kept)
            cut = blocks[done_blocks][0] / 16000
            words = [w for w in words if w["s"] < cut]
        with _lock:
            todo = [c for c in job["clips"] if c.get("status") not in ("done", "error")]
            for c in todo:                # clips found before the restart that were not finished yet
                c["status"] = "queued"
        for c in todo:
            futures.append(renders.submit(processing.carry(ctx.bind(usage.carry(make))), c, list(words)))
        save(job)
    # The transcript of the next part is written while the AI is still reading this one (the AI is a wait on the
    # network, the transcript is work on this machine), so neither waits for the other.
    now_on = [done_blocks]

    def hear(i):
        if i < len(blocks) and i >= done_blocks and i not in heard:
            a_, b_ = blocks[i]
            last = [0.0]

            def tp(p, i=i, a_=a_, b_=b_):
                if now_on[0] == i and p - last[0] > 0.05:      # only the part being shown moves the bar
                    last[0] = p
                    _set(job, progress=max(job["progress"], 0.14 + 0.78 * ((a_ - lo) + p * (b_ - a_)) / max(1, hi - lo)))
            heard[i] = ahead.submit(processing.carry(ctx.bind(usage.carry(heard_once))), d, a_, b_, audio, tp, stop)

    for bi, (a, b) in enumerate(blocks):
        stop.check()
        if bi < done_blocks:
            continue                      # transcribed and checked by the AI before the restart
        shift = a / 16000
        where = f" (minute {round((a - lo) / 16000 / 60)} of {round(span / 60)})" if len(blocks) > 1 else ""
        if yt:
            _set(job, stage="Reading the transcript" + where)
            bw = [dict(w, s=round(w["s"] - shift, 2), e=round(w["e"] - shift, 2)) for w in yt[0] if a / 16000 <= w["s"] < b / 16000]
        else:
            _set(job, stage="Writing the transcript" + where)
            now_on[0] = bi
            hear(bi)
            hear(bi + 1)
            bw = heard.pop(bi).result()
        stop.check()
        _set(job, progress=max(job["progress"], 0.14 + 0.78 * (b - lo) / max(1, hi - lo)))
        words += [dict(w, s=round(w["s"] + shift, 2), e=round(w["e"] + shift, 2)) for w in bw]
        atomic.write_json(d / "words.json", words)
        _set(job, stage="Finding the best moments" + where, word_count=len(words))
        left = int(o["max_clips"]) - len(job["clips"])
        if left <= 0 or len(bw) < 8:
            _set(job, done_blocks=bi + 1)
            continue
        # AI mode reviews all parts, then selects the best qualifying moments. Custom shares its quota across parts.
        quota = left if auto else max(1, math.ceil(left / (len(blocks) - bi)))
        s0 = int((a - lo) / 16000)
        reject = swear_check(job, bw, lambda m: (swearing.append(m), creators.log(job["creator"], m)))
        # the quiet stretches of this part, measured in its sound: each clip starts and stops inside one
        pauses = edges.find_pauses(audio[a:b])
        found, ai = brain.find_clips(bw, db[s0: s0 + int((b - a) / 16000) + 1], (b - a) / 16000, job["title"],
                                     job["uploader"], quota, int(o["min_len"]), int(o["max_len"]), notes.append,
                                     pauses=pauses, **({"reject": reject} if reject else {}),
                                     **({"quality_only": True} if auto else {}))
        stop.check()
        tokens += ai.get("tokens", 0)
        model = ai.get("model") or model
        if ai.get("note"):
            notes.append(ai["note"])
        if auto:
            candidates.extend(dict(c, start=round(c["start"] + shift, 2), end=round(c["end"] + shift, 2))
                              for c in found if not c.get("weak"))
            candidates = sorted(candidates, key=lambda c: -c.get("score", 0))[:left]
            found = []
        with _lock:
            if auto:
                job["auto_candidates"] = candidates
            for c in found:
                c.update(id=f"clip{len(job['clips']) + 1:02d}", start=round(c["start"] + shift, 2),
                         end=round(c["end"] + shift, 2), style=o["style"], layout=o["layout"], status="queued", version=0)
                profanity.clean_clip_text(c, job.get("bleep"))   # bad words in the AI's title, hook and post text, like the captions
                job["clips"].append(c)
            job["ai"] = {"model": model, "tokens": tokens, "note": "", "log": notes[-5:]}
            job["done_blocks"] = bi + 1       # a restart from here on carries on with the next part
        for c in found:
            futures.append(renders.submit(processing.carry(ctx.bind(usage.carry(make))), c, list(words)))
        save(job)
    if auto and candidates:
        chosen = sorted(candidates[:max(0, int(o["max_clips"]) - len(job["clips"]))], key=lambda c: c["start"])
        with _lock:
            for c in chosen:
                c.update(id=f"clip{len(job['clips']) + 1:02d}", style=o["style"], layout=o["layout"], status="queued", version=0)
                profanity.clean_clip_text(c, job.get("bleep"))
                job["clips"].append(c)
            job.pop("auto_candidates", None)
        save(job)
        for c in chosen:
            futures.append(renders.submit(processing.carry(ctx.bind(usage.carry(make))), c, list(words)))
    if futures:
        _set(job, stage="Finishing the clips", progress=max(job["progress"], 0.92))
    for f in futures:
        f.result()
    if video is not None and not video.cancel():
        # Stop an optional download that no clip needed before releasing the source.
        download_stop.set()
        try:
            video.result()
        except Exception:  # noqa: BLE001 - optional download may have failed
            pass
    stop.check()
    if exact:           # keep our own words for the clips in the saved transcript, so editing a clip later uses them
        for a_s, b_s, tw in exact.values():
            words = [w for w in words if not a_s <= w["s"] < b_s] + tw
        words.sort(key=lambda w: w["s"])
        atomic.write_json(d / "words.json", words)
    shutil.rmtree(d / "heard", ignore_errors=True)       # the whole transcript is saved: the parts are not needed
    del audio
    clips = job["clips"]
    with _lock:
        job["ai"] = {"model": model, "tokens": tokens, "log": (notes + swearing)[-5:],
                     "note": "The AI was unavailable, so clips were picked by loudness only." if clips and not model else ""}
        if swearing:        # shown under the video, so nobody wonders where a moment went
            n = len(swearing)
            job["ai"]["note"] = " ".join(x for x in (job["ai"]["note"], swearing[0] + "." if n == 1 else
                                                     f"Skipped {n} moments: too much swearing.") if x)
        cost = usage.job_cost(job["id"])
        if cost:
            job["cost"] = cost              # for the owner: what this video cost in AI and speech, in dollars
    stage = "Done" if clips else "Done, but nothing clip-worthy was found"
    with workq.file_lock("video-job-" + job["id"]):
        stop.check()
        _set(job, status="done", stage=stage, progress=1.0, took=round(time.time() - t0))
    fire("video.done", job=job)          # from a worker this reaches the website, which releases the held posts
    for fn in ([] if REMOTE else on_video_done):
        try:
            fn(job)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
    want = int(job["options"].get("reel") or 0) if can(job, "reel") else 0     # the account's Highlight reel tick
    has_reel = any(c.get("kind") == "reel" for c in job["clips"])     # a video picked up after a restart already has its reel
    if want and not has_reel and sum(1 for c in clips if c.get("status") == "done" and c.get("kind") != "reel") >= 2:
        try:                       # the highlight reel, made by itself: it waits in the queue like a re-made clip
            from . import reel
            reel.create(job, want)
        except Exception as e:  # noqa: BLE001 - a reel that cannot be made never spoils the video
            notes.append(f"Highlight reel not made: {e}")
    try:
        from . import notices
        name = job.get("title") or job["source"].get("name") or "your video"
        notices.add(job.get("user"), "clips", f"{len(clips)} clip{'s' if len(clips) != 1 else ''} ready" if clips else "Nothing clip-worthy found",
                    name, f"/app/creators/{job['creator']}" if job.get("creator") else "/app/videos")
    except Exception:  # noqa: BLE001
        pass
    creators.log(job["creator"], f"Video finished with {len(clips)} clips in {round(time.time() - t0)}s: {job['title']}")


def _log_error(job):
    """The error's details next to the video, for the owner. Never raises (the folder may be gone)."""
    try:
        (Path(job["dir"]) / "error.log").write_text(traceback.format_exc(), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def run_item(kind: str, job: dict, cid=None):
    """Make one thing for one video: the whole video ("job"), one clip again ("clip") or a highlight reel ("reel").
    Used by the threads here and by a worker process alike. Never raises."""
    token = ctx._uid.set(job["user"])  # everything this job does runs as its owner
    clip = None
    try:
        if kind == "job":
            _run_job(job)
        elif kind == "reel":
            from . import reel
            clip = next((c for c in job["clips"] if c["id"] == cid), None)
            if clip:
                reel.build(job, clip)
        else:
            clip = next((c for c in job["clips"] if c["id"] == cid), None)
            if clip is not None:
                render_one(job, clip, read_words(job))
    except Exception as e:  # noqa: BLE001
        if kind == "job":
            with workq.file_lock("video-job-" + job["id"]):
                if _cancel_marker(job).is_file():
                    _finish_cancel(job)
                    _stopped.discard(job["id"])
                    return
                _log_error(job)
                with _lock:
                    for c in job["clips"]:
                        if c.get("status") in ("queued", "rendering"):
                            c.update(status="error", error="The video stopped before this clip was made.")
                _set(job, status="error", error=safe.friendly(e), stage="Stopped")
            fire("video.failed", job=job)
            creators.log(job["creator"], f"Video failed: {safe.friendly(e)[:200]}")
            return
        _log_error(job)
        try:
            with _lock:
                for c in job["clips"]:
                    if c["id"] == cid and c.get("status") in ("queued", "rendering"):
                        c.update(status="error", error=safe.friendly(e, 400), stage="")
            save(job)
        except Exception:  # noqa: BLE001 - nothing here may stop the thread that called it
            traceback.print_exc()
    finally:
        try:
            if clip is not None and clip.get("edit_render_pending") is not None:
                with _lock:
                    _settle_edit_render(job, clip)
                save(job)
        except Exception:
            traceback.print_exc()
        finally:
            ctx._uid.reset(token)


def _run_queued(kind, a, cid):
    if kind in ("fn", "heavy"):
        a()
        return
    job = _jobs.get(a)
    if job:
        run_item(kind, job, cid)


def _worker(quick_only=False):
    """One thread of the line here. Nothing that happens to one piece of work can stop it."""
    while True:
        try:
            item = _q.get(quick_only)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            time.sleep(1)
            continue
        try:
            _run_queued(*item)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        finally:
            try:
                _q.done(item)
            except Exception:  # noqa: BLE001
                traceback.print_exc()


def _pick_up_after_restart():
    """Videos and single clips that were being made when the server stopped: queued again, oldest first. With
    workers in their own processes, anything a worker already has waiting or in hand is left to it."""
    waiting = sorted((j for j in all_jobs() if j.get("status") == "queued" and j.get("resume")), key=lambda j: j["created"])
    for j in waiting:
        _put(("job", j["id"], None), user=j["user"], if_absent=True)
    for j in all_jobs():
        with _lock:
            again = j.pop("remake", [])
            fixed = j.pop("_fixed", False)
            for c in j["clips"]:
                if c.get("edit_render_pending") and c.get("status") in ("done", "error"):
                    _settle_edit_render(j, c)
                    fixed = True
        for cid in again:
            is_reel = any(c["id"] == cid and c.get("kind") == "reel" for c in j["clips"])
            _put(("reel" if is_reel else "clip", j["id"], cid), if_absent=True)
        if fixed and j.get("status") in ("done", "error"):
            save(j)
    if _batch_jobs:                  # clips that were waiting for beeps when the server stopped
        start_feeder()


# ---------------------------------------------------------------- a worker process holds the videos it works on
_held: dict = {}          # video id -> how many things this worker is doing for it right now


def adopt(jid: str, folder: str, uid: str):
    """A worker takes a video in hand: read from its file, unless this worker already holds it (a clip made again
    while the whole video is still being worked on uses the same record). None when the file is gone."""
    with _lock:
        if _held.get(jid) and jid in _jobs:
            _held[jid] += 1
            return _jobs[jid]
    job = _read_file(Path(folder) / "job.json", uid)
    if job is None:
        return None
    with _lock:
        if _held.get(jid) and jid in _jobs:      # another thread here read it at the same moment
            _held[jid] += 1
            return _jobs[jid]
        _held[jid] = 1
        _jobs[jid] = job
        _by_user.setdefault(uid, {})[jid] = job
    return job


def release(jid: str):
    """The worker is done with the video: forgotten here, so next time it is read fresh from its file."""
    with _lock:
        _held[jid] = _held.get(jid, 1) - 1
        if _held[jid] <= 0:
            _held.pop(jid, None)
            job = _jobs.pop(jid, None)
            if job:
                _by_user.get(job["user"], {}).pop(jid, None)


def apply_edits(job: dict, cid: str, changes: dict):
    """What the person changed in the website, onto the worker's copy of the clip."""
    clip = next((c for c in job.get("clips", []) if c.get("id") == cid), None)
    if clip is None or not isinstance(changes, dict):
        return
    for k in _EDITABLE:
        if k in changes:
            clip[k] = changes[k]
        elif k in ("cap_y", "hook_y"):
            clip.pop(k, None)


# ---------------------------------------------------------------- the website, when workers run in their own processes
def _on_job_signal(r):
    refresh(r["ref"], r.get("dir") or "", r.get("user_id") or "")


def _on_bump_signal(r):
    ctx.bump(r["user_id"])
    try:
        from . import notices
        notices._unread.pop(r["user_id"], None)         # a worker may have added one
    except Exception:  # noqa: BLE001
        pass


def _on_event_signal(r):
    job = refresh(r["ref"], r.get("dir") or "", r.get("user_id") or "")
    name = r["data"].get("event") or ""
    if not job:
        return
    if name == "clip.ready":
        clip = next((c for c in job.get("clips", []) if c.get("id") == r["data"].get("clip")), None)
        if clip:
            with ctx.as_user(job["user"]):
                for fn in on_clip_ready:
                    try:
                        fn(job, clip)
                    except Exception:  # noqa: BLE001
                        traceback.print_exc()
    elif name == "video.done":           # a worker finished a whole video: its held posts are released here
        with ctx.as_user(job["user"]):
            for fn in on_video_done:
                try:
                    fn(job)
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
            fire(name, job=job)
    elif name:
        with ctx.as_user(job["user"]):
            fire(name, job=job)


def _on_lost_signal(r):
    """A worker stopped several times while making this: it is given up, and the person is told why."""
    kind = r["data"].get("kind")
    if kind == "task":
        from . import editor
        return editor.lost_task(r)
    if kind not in ("job", "clip", "reel"):
        return
    job = refresh(r["ref"], r.get("dir") or "", r.get("user_id") or "")
    if not job:
        return
    msg = "This stopped several times on the server while being made. Try it again."
    with ctx.as_user(job["user"]):
        if kind == "job":
            if _cancel_marker(job).is_file():
                _finish_cancel(job)
                return
            with _lock:
                for c in job.get("clips", []):
                    if c.get("status") in ("queued", "rendering"):
                        c.update(status="error", error="The video stopped before this clip was made.")
            _set(job, status="error", error=msg, stage="Stopped")
            fire("video.failed", job=job)
        else:
            cid = (r["data"].get("args") or {}).get("cid")
            with _lock:
                for c in job.get("clips", []):
                    if c.get("id") == cid and c.get("status") in ("queued", "rendering"):
                        c.update(status="error", error=msg)
                        _settle_edit_render(job, c)
            save(job)


def start(background: bool = True):
    """Start the line. Videos are read into memory on a background thread (the site answers meanwhile; anyone who
    opens their page has theirs read first). `background=False` reads them before returning."""
    load.start()
    if config.env("SYNOFEX_FACE_FETCH", "1") != "0":      # the small face model is fetched by itself when first needed
        from . import facetrack
        facetrack.AUTO_FETCH = True
    if workq.external():
        # The website only takes requests: videos, clips and reels are made by worker processes (studio/worker.py).
        # A restart of the website never stops them; anything they have waiting or in hand is left to them.
        busy = {k.split(":")[1] for k in workq.open_keys() if k.split(":")[0] in ("job", "clip", "reel")}
        _busy_keys[0] = busy
        workq.handlers.update(job=_on_job_signal, bump=_on_bump_signal, event=_on_event_signal, lost=_on_lost_signal)
        _load_in_background(busy, _pick_up_after_restart) if background else _load_now(busy)
        workq.listen()
        threading.Thread(target=_worker, args=(True,), daemon=True).start()   # a live recording's own clips stay here
        for _ in range(LIVE_WORKERS):
            threading.Thread(target=_live_worker, daemon=True).start()
        return
    try:     # back to running everything here: work that was waiting for a worker is picked up from the files instead
        n = workq.give_back_all("Taken back by the website (SYNOFEX_WORKERS=inline)")
        if n:
            print(f"{n} piece(s) of work waiting for a worker are made by the website instead.", flush=True)
    except Exception:  # noqa: BLE001
        pass
    _load_in_background((), _pick_up_after_restart) if background else _load_now(())
    # Each thread takes a video or a heavy task, whichever is due and has room (_FairQueue); the extra one only ever
    # makes single clips again, so those never wait behind whole videos.
    for _ in range(max(1, config.JOB_WORKERS) + workq.HEAVY_WORKERS):
        threading.Thread(target=_worker, daemon=True).start()
    threading.Thread(target=_worker, args=(True,), daemon=True).start()
    for _ in range(LIVE_WORKERS):
        threading.Thread(target=_live_worker, daemon=True).start()


def _load_now(busy):
    load_all(busy)
    _pick_up_after_restart()
    with _lock:
        _loading["done"] = True
        after, _loading["after"] = _loading["after"], []
    for fn in after:
        fn()
