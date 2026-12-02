"""Heavy work handed from the website to separate worker processes.

SYNOFEX_WORKERS=inline (the default): nothing in this file is used. Videos, clip re-makes and video editor work
run on threads inside the website, exactly as before (jobs._FairQueue).

SYNOFEX_WORKERS=external: the website only writes the work into the database (table work_queue) and a worker
process (python -m studio.worker) takes it from there. Both share the data folder and the database, so nothing else
is needed (no Redis). The rules of the line stay the same:
  - "video" lane: whole videos. Admins first, then paying plans, then free; inside each level people take turns, so
    someone who adds ten videos does not make everyone else wait. A worker starts another video only while its
    machine has room (load.py).
  - "quick" lane: one clip made again, a highlight reel, video editor work. Taken before any waiting video.
Each worker says "still here" every few seconds (work_workers). Work held by a worker that went quiet is put back
in the line by itself, and picked up from where it stopped. The worker tells the website what changed through
work_signals, so the pages update the same way as before.

Taking work: on PostgreSQL the row is locked with SELECT ... FOR UPDATE SKIP LOCKED, so two workers never wait on
each other; on SQLite (one machine) the database itself lets one writer in at a time. On both, the row only changes
hands if it is still waiting (an UPDATE that checks the state), so the same work can never be taken twice."""
import contextlib
import json
import os
import threading
import time
import traceback

import sqlalchemy as sa

from . import config, db

MODE = (config.env("SYNOFEX_WORKERS", "inline") or "inline").strip().lower()
BEAT = 5.0                                                     # seconds between "still here"
DEAD_AFTER = max(5.0, float(config.env("SYNOFEX_WORKER_DEAD_AFTER", "60") or 60))   # quiet this long: gone
MAX_ATTEMPTS = max(1, int(config.env("SYNOFEX_WORKER_ATTEMPTS", "3") or 3))
OPEN = ("queued", "running")
TOLD = ("event", "lost", "dub")        # messages the website must act on once, even after its own restart
_PG = db.engine.dialect.name == "postgresql"
_q, _w, _s = db.work_queue, db.work_workers, db.work_signals

TASKS: dict = {}          # name -> function(**args): editor and dub work a worker can run by name
handlers: dict = {}       # signal kind -> function(row): what the website does when a worker tells it something
_epoch = [0]              # goes up whenever the line moves (part of the pages' sync token)

# ---------------------------------------------------------------- whose turn it is (both modes use these rules)
# Paying plans are served first, but never for ever: after PAID_TURNS paid starts in a row a free person's work goes
# next, and a free person who has waited FREE_MAX_WAIT minutes goes next whatever the count. So a rush of paid work
# makes free work slower, never stuck. Admins go before paying plans.
PAID_TURNS = max(1, int(config.env("SYNOFEX_PAID_TURNS", "3") or 3))
FREE_MAX_WAIT = max(0.0, float(config.env("SYNOFEX_FREE_MAX_WAIT_MIN", "20") or 20)) * 60
# The "heavy" line: video editor fetching and exporting, dub sound, highlight reels. One running per person at a time,
# and at most this many on one machine at once (they also wait while the machine is near full, like videos).
HEAVY_PER_USER = max(1, int(config.env("SYNOFEX_HEAVY_PER_USER", "1") or 1))
HEAVY_WORKERS = max(1, int(config.env("SYNOFEX_HEAVY_WORKERS") or max(1, (os.cpu_count() or 2) // 2)))
LANES = ("quick", "heavy", "video")


def pick_user(cands: list, recent, now: float = None):
    """Who is served next. `cands`: [(user, level, waiting since)] in turn order (whoever was served longest ago
    first); level 2 admin, 1 paying plan, 0 free. `recent`: the levels of what was started last in this line, newest
    first. None when there is nobody."""
    if not cands:
        return None
    now = time.time() if now is None else now
    paid = [c for c in cands if c[1] >= 1]
    free = [c for c in cands if c[1] < 1]
    group = paid or free
    if paid and free:
        streak = 0
        for lv in recent or ():
            if lv < 1:
                break
            streak += 1
        oldest = min(float(c[2] or now) for c in free)
        if streak >= PAID_TURNS or (FREE_MAX_WAIT and now - oldest >= FREE_MAX_WAIT):
            group = free
    top = max(c[1] for c in group)
    return next(c[0] for c in group if c[1] == top)


def plan_order(lines: dict, levels: dict, turn: list, since: dict, recent=(), now: float = None) -> list:
    """The order the waiting work will start in, by the same rules: `lines` user -> their waiting refs (oldest first),
    `turn` users in turn order, `since` user -> when their first waiting one was added."""
    lines = {u: list(v) for u, v in lines.items() if v}
    turn = [u for u in turn if u in lines]
    recent, out = list(recent or ()), []
    while turn:
        u = pick_user([(x, levels.get(x, 0), since.get(x)) for x in turn], recent, now)
        out.append(lines[u].pop(0))
        recent.insert(0, levels.get(u, 0))
        turn.remove(u)
        if lines[u]:
            turn.append(u)
    return out


_lv_cache: dict = {}


def level_now(user: str, stored: int = 0) -> int:
    """The person's level as their plan says right now (re-read at most every 30 seconds): an upgrade or a lapsed
    plan counts from the next pick, not from when the work was added. Someone without an account keeps `stored`."""
    got = _lv_cache.get(user)
    if got and time.time() - got[0] < 30:
        return got[1]
    lv = int(stored or 0)
    try:
        from . import auth, plans
        if user and auth.get_user(user) is not None:
            lv = int(plans.priority(user))
    except Exception:  # noqa: BLE001 - the database was busy: what was stored when it was added
        pass
    if len(_lv_cache) > 5000:
        _lv_cache.clear()
    _lv_cache[user] = (time.time(), lv)
    return lv


def external() -> bool:
    return MODE == "external"


def task(name: str):
    """Register a function a worker may run by name (the website cannot hand over the function itself)."""
    def reg(fn):
        TASKS[name] = fn
        return fn
    return reg


def epoch() -> int:
    return _epoch[0]


def replace(tmp, target):
    """Move a freshly written file into place. On Windows this fails for a moment while another process is reading
    the old one, so it is tried again (on Linux it simply works)."""
    for i in range(40):
        try:
            return tmp.replace(target)
        except PermissionError:
            if i == 39:
                raise
            time.sleep(0.05)

def _tx(fn, tries: int = 8):
    """Run fn(connection) in one transaction. SQLite lets one writer in at a time and may refuse a transaction that
    read first and writes second while another process wrote meanwhile: that is simply tried again."""
    for i in range(tries):
        try:
            with db.engine.begin() as c:
                return fn(c)
        except sa.exc.OperationalError:
            if i == tries - 1:
                raise
            time.sleep(0.05 * (i + 1))


# ---------------------------------------------------------------- adding work (the website)
def put(lane: str, kind: str, ref: str, key: str, user: str = "", dir: str = "", args: dict = None, prio: int = 0,
        if_absent: bool = False) -> bool:
    """Add a piece of work. A whole video already waiting or being made is never added twice; for anything else a
    newer request replaces the details of the same work still waiting. With if_absent nothing is added while the
    same work is waiting or being made (used when picking things up after a restart). True when it was added."""
    data = json.dumps(args or {})

    def go(c):
        rows = c.execute(sa.select(_q.c.id, _q.c.state).where(_q.c.key == key, _q.c.state.in_(OPEN))).all()
        if rows and (if_absent or kind == "job"):
            return False
        for r in rows:
            if r.state == "queued":
                done = c.execute(_q.update().where(_q.c.id == r.id, _q.c.state == "queued")
                                 .values(args=data, user_id=user or "", dir=dir or "", prio=int(prio)))
                if done.rowcount == 1:
                    return True
        c.execute(_q.insert().values(lane=lane, kind=kind, ref=str(ref)[:80], key=key[:160], user_id=user or "",
                                     prio=int(prio), dir=str(dir or "")[:600], args=data, state="queued",
                                     created=time.time(), attempts=0, note=""))
        return True
    added = _tx(go)
    _epoch[0] += 1
    return added


def cancel(key: str) -> bool:
    """Take waiting work out of the line. False when it is not waiting (a worker has just taken it)."""
    n = _tx(lambda c: c.execute(_q.update().where(_q.c.key == key, _q.c.state == "queued")
                                .values(state="cancelled", finished=time.time(), note="Taken out of the line")).rowcount)
    _epoch[0] += 1
    return n > 0


def open_keys() -> set:
    with db.engine.connect() as c:
        return {r[0] for r in c.execute(sa.select(_q.c.key).where(_q.c.state.in_(OPEN)))}


def is_open(prefix: str) -> bool:
    """Is any work whose key starts with this waiting or being done?"""
    with db.engine.connect() as c:
        return c.execute(sa.select(_q.c.id).where(_q.c.key.like(prefix + "%"), _q.c.state.in_(OPEN)).limit(1)).first() is not None


def give_back_all(note: str) -> int:
    """The website runs everything itself again (SYNOFEX_WORKERS=inline): work still waiting for a worker is taken
    out of the line, because the website picks it up from the files instead."""
    return _tx(lambda c: c.execute(_q.update().where(_q.c.state == "queued")
                                   .values(state="cancelled", finished=time.time(), note=note[:300])).rowcount)


# ---------------------------------------------------------------- taking work (a worker)
def _row(m) -> dict:
    d = dict(m)
    try:
        d["args"] = json.loads(d.get("args") or "{}")
    except ValueError:
        d["args"] = {}
    return d


def _pick_quick(c):
    q = sa.select(_q.c.id).where(_q.c.state == "queued", _q.c.lane == "quick").order_by(_q.c.id).limit(1)
    if _PG:
        q = q.with_for_update(skip_locked=True)
    return c.execute(q).scalar()


def _last_starts(c, users) -> dict:
    """user -> when a video of theirs last started: whoever was served longest ago is next."""
    if not users:
        return {}
    return dict(c.execute(sa.select(_q.c.user_id, sa.func.max(_q.c.started))
                          .where(_q.c.lane == "video", _q.c.user_id.in_(list(users)), _q.c.started.isnot(None))
                          .group_by(_q.c.user_id)).all())


def _recent_levels(c, lane: str) -> list:
    """The levels of the last few things started in this lane, newest first (for the paid/free turns)."""
    return [int(r[0] or 0) for r in c.execute(sa.select(_q.c.prio).where(_q.c.lane == lane, _q.c.started.isnot(None))
                                              .order_by(_q.c.started.desc()).limit(PAID_TURNS + 2))]


def _waiting_by_user(c, lane: str, skip_users=()):
    """(first waiting row id per user, their level now, when it was added, turn order) for a lane."""
    rows = c.execute(sa.select(_q.c.id, _q.c.user_id, _q.c.prio, _q.c.created)
                     .where(_q.c.state == "queued", _q.c.lane == lane).order_by(_q.c.id)).all()
    first, lv, since = {}, {}, {}
    for r in rows:
        if r.user_id in skip_users:
            continue
        if r.user_id not in first:
            first[r.user_id], since[r.user_id] = r.id, r.created
            lv[r.user_id] = level_now(r.user_id, r.prio)
    last = _last_starts_in(c, first, lane)
    turn = sorted(first, key=lambda u: (last.get(u) or 0.0, first[u]))
    return first, lv, since, turn


def _last_starts_in(c, users, lane: str) -> dict:
    if not users:
        return {}
    return dict(c.execute(sa.select(_q.c.user_id, sa.func.max(_q.c.started))
                          .where(_q.c.lane == lane, _q.c.user_id.in_(list(users)), _q.c.started.isnot(None))
                          .group_by(_q.c.user_id)).all())


def _pick_fair(c, lane: str):
    """The next video (or heavy task): people take turns; paying plans get more turns than free ones, and nobody
    waits for ever (pick_user). Heavy tasks: someone who already has one running waits for it to finish."""
    skip = ()
    if lane == "heavy":
        skip = {r[0] for r in c.execute(sa.select(_q.c.user_id).where(_q.c.lane == "heavy", _q.c.state == "running")
                                        .group_by(_q.c.user_id).having(sa.func.count() >= HEAVY_PER_USER))}
    first, lv, since, turn = _waiting_by_user(c, lane, skip)
    if not first:
        return None, 0
    user = pick_user([(u, lv[u], since[u]) for u in turn], _recent_levels(c, lane))
    rid = first[user]
    if _PG:   # someone else may be taking the same one: skip it rather than wait, and look again
        rid = c.execute(sa.select(_q.c.id).where(_q.c.id == rid, _q.c.state == "queued").with_for_update(skip_locked=True)).scalar()
    return rid, lv[user]


def _pick_video(c):
    return _pick_fair(c, "video")[0]


_NONE, _AGAIN = object(), object()


def claim(worker: str, lane: str):
    """Take the next piece of work from a lane. None when there is nothing to take."""
    def go(c):
        level = None
        if lane in ("video", "heavy"):
            rid, level = _pick_fair(c, lane)
        else:
            rid = _pick_quick(c)
        if rid is None:
            return _AGAIN if (lane != "quick" and _PG) else _NONE    # on PostgreSQL: the chosen one was just taken
        vals = {"state": "running", "worker": worker, "started": time.time()}
        if level is not None:
            vals["prio"] = int(level)          # the level it was served at: counted for the paid/free turns
        r = c.execute(_q.update().where(_q.c.id == rid, _q.c.state == "queued").values(**vals))
        if r.rowcount != 1:
            return _AGAIN                                            # another worker took it a moment before us
        return _row(c.execute(sa.select(_q).where(_q.c.id == rid)).mappings().first())
    for _ in range(4):
        got = _tx(go)
        if got is _NONE:
            return None
        if got is not _AGAIN:
            _epoch[0] += 1
            return got
    return None


def waiting(lane: str) -> int:
    with db.engine.connect() as c:
        return int(c.execute(sa.select(sa.func.count()).select_from(_q).where(_q.c.state == "queued", _q.c.lane == lane)).scalar() or 0)


def finish(rid: int, worker: str, ok: bool = True, note: str = "", cancelled: bool = False):
    """The work is over. Only the worker that holds it can close it (if it was put back meanwhile, it is not ours)."""
    state = "cancelled" if cancelled else "done" if ok else "error"
    _tx(lambda c: c.execute(_q.update().where(_q.c.id == rid, _q.c.worker == worker, _q.c.state == "running")
                            .values(state=state, finished=time.time(), note=str(note or "")[:300])))
    _epoch[0] += 1


def give_back(rid: int, worker: str, note: str = "Put back in the line by a worker that was stopping"):
    """A stopping worker hands work it could not finish back to the line. It starts again where it stopped."""
    _tx(lambda c: c.execute(_q.update().where(_q.c.id == rid, _q.c.worker == worker, _q.c.state == "running")
                            .values(state="queued", worker=None, note=note[:300])))
    _epoch[0] += 1


# ---------------------------------------------------------------- "still here", and work left by a worker that went quiet
def beat(worker: str, started: float, running: int = 0, held: bool = False, current: str = "", stopping: bool = False):
    vals = {"beat": time.time(), "running": int(running), "held": bool(held), "current": current[:300], "stopping": bool(stopping)}

    def go(c):
        if c.execute(_w.update().where(_w.c.id == worker).values(**vals)).rowcount == 0:
            import socket
            c.execute(_w.insert().values(id=worker, host=socket.gethostname()[:120], pid=os.getpid(), started=started, **vals))
    _tx(go)


def leave(worker: str):
    _tx(lambda c: c.execute(_w.delete().where(_w.c.id == worker)))


def reap() -> int:
    """Work held by a worker that stopped saying "still here" goes back in the line (or, after a few tries, is
    marked failed so it cannot go round for ever). Returns how many were put back."""
    back, lost = _tx(_reap)
    for r in lost:
        signal("lost", r["user_id"], r["ref"], r["dir"], {"kind": r["kind"], "key": r["key"], "args": _row(r)["args"]})
    if back or lost:
        _epoch[0] += 1
    return back


def _reap(c):
    now = time.time()
    back, lost = 0, []
    alive = {r[0] for r in c.execute(sa.select(_w.c.id).where(_w.c.beat >= now - DEAD_AFTER))}
    for r in c.execute(sa.select(_q).where(_q.c.state == "running")).mappings().all():
        if r["worker"] in alive:
            continue
        n = int(r["attempts"] or 0) + 1
        if n >= MAX_ATTEMPTS:
            vals = {"state": "error", "finished": now, "attempts": n,
                    "note": f"The worker stopped {n} times while doing this, so it was given up."}
        else:
            vals = {"state": "queued", "worker": None, "attempts": n, "note": "Put back in the line: its worker stopped"}
        done = c.execute(_q.update().where(_q.c.id == r["id"], _q.c.state == "running", _q.c.worker == r["worker"]).values(**vals))
        if done.rowcount == 1:
            if vals["state"] == "error":
                lost.append(dict(r))
            else:
                back += 1
    c.execute(_w.delete().where(_w.c.beat < now - 86400))      # gone for a day: no longer listed
    return back, lost


def prune():
    """Old finished work and old messages are deleted. Nothing still waiting or running is ever touched."""
    now = time.time()

    def go(c):
        c.execute(_q.delete().where(_q.c.state.notin_(OPEN), _q.c.finished < now - 3 * 86400))
        c.execute(_s.delete().where(_s.c.t < now - 3600, sa.or_(_s.c.kind.notin_(TOLD), _s.c.handled_at.isnot(None))))
        c.execute(_s.delete().where(_s.c.t < now - 2 * 86400))
    _tx(go)


# ---------------------------------------------------------------- worker -> website: what changed
_dlock = threading.Lock()
_dirty_jobs: dict = {}    # job id -> (user, folder)
_dirty_users: set = set()


def changed(user: str, jid: str = "", dir: str = ""):
    """Something this user sees changed (a worker calls this; it is sent in batches, see flush)."""
    if not user:
        return
    with _dlock:
        if jid:
            _dirty_jobs[jid] = (user, str(dir or ""))
        else:
            _dirty_users.add(user)


def flush():
    with _dlock:
        js, us = dict(_dirty_jobs), set(_dirty_users)
        _dirty_jobs.clear()
        _dirty_users.clear()
    us -= {u for u, _d in js.values()}
    now = time.time()
    rows = [{"t": now, "kind": "job", "user_id": u, "ref": j, "dir": d, "data": "{}"} for j, (u, d) in js.items()]
    rows += [{"t": now, "kind": "bump", "user_id": u, "ref": "", "dir": "", "data": "{}"} for u in us]
    if rows:
        _tx(lambda c: c.execute(_s.insert(), rows))


def signal(kind: str, user: str, ref: str = "", dir: str = "", data: dict = None):
    _tx(lambda c: c.execute(_s.insert().values(t=time.time(), kind=kind, user_id=user or "", ref=str(ref or "")[:80],
                                               dir=str(dir or "")[:600], data=json.dumps(data or {}))))


def event(name: str, user: str, ref: str = "", dir: str = "", **data):
    """Something worth telling the outside world happened (a video finished, a clip is ready): the website runs its
    webhooks, emails and auto-posting for it. Sent after the changes before it, so the website sees them first."""
    flush()
    signal("event", user, ref, dir, {"event": name, **data})


# ---------------------------------------------------------------- the website listens
def _handle(r: dict):
    fn = handlers.get(r["kind"])
    try:
        r = dict(r)
        r["data"] = json.loads(r.get("data") or "{}")
        if fn:
            fn(r)
    except Exception:  # noqa: BLE001 - one bad message never stops the listening
        traceback.print_exc()
    if r["kind"] in TOLD:
        _tx(lambda c: c.execute(_s.update().where(_s.c.id == r["id"]).values(handled_at=time.time())))


def listen():
    """The website's side: every second, what the workers changed is read back into the pages, events go to the
    webhooks, emails and auto-posting, and work left by a worker that went quiet is put back in the line."""
    def loop():
        with db.engine.connect() as c:
            cursor = int(c.execute(sa.select(sa.func.coalesce(sa.func.max(_s.c.id), 0))).scalar() or 0)
            # things that happened while the website was down are told now (changes need not be: it just read the files)
            missed = [dict(m) for m in c.execute(sa.select(_s).where(_s.c.id <= cursor, _s.c.kind.in_(TOLD),
                                                                     _s.c.handled_at.is_(None)).order_by(_s.c.id)).mappings()]
        for r in missed:
            _handle(r)
        seen, last_reap, last_prune = None, 0.0, 0.0
        while True:
            time.sleep(0.7)
            try:
                with db.engine.connect() as c:
                    rows = [dict(m) for m in c.execute(sa.select(_s).where(_s.c.id > cursor).order_by(_s.c.id).limit(500)).mappings()]
                    now_counts = tuple(c.execute(sa.select(_q.c.lane, _q.c.state, sa.func.count()).where(_q.c.state.in_(OPEN))
                                                 .group_by(_q.c.lane, _q.c.state).order_by(_q.c.lane, _q.c.state)).all())
                for r in rows:
                    cursor = r["id"]
                    _handle(r)
                if now_counts != seen:
                    seen = now_counts
                    _epoch[0] += 1
                if time.time() - last_reap > 15:
                    last_reap = time.time()
                    reap()
                if time.time() - last_prune > 600:
                    last_prune = time.time()
                    prune()
            except Exception:  # noqa: BLE001 - the database was busy or away for a moment: try again
                traceback.print_exc()
                time.sleep(2)

    threading.Thread(target=loop, daemon=True, name="workq-listen").start()


# ---------------------------------------------------------------- what the pages and Settings show
_cache: dict = {}


def _kept(key, seconds, make):
    got = _cache.get(key)
    if not got or time.time() - got[0] > seconds:
        got = _cache[key] = (time.time(), make())
    return got[1]


def counts() -> dict:
    """{"video": {"waiting", "running"}, "quick": {...}}"""
    def make():
        out = {ln: {"waiting": 0, "running": 0} for ln in ("video", "heavy", "quick")}
        with db.engine.connect() as c:
            for lane, state, n in c.execute(sa.select(_q.c.lane, _q.c.state, sa.func.count()).where(_q.c.state.in_(OPEN))
                                             .group_by(_q.c.lane, _q.c.state)):
                out.setdefault(lane, {"waiting": 0, "running": 0})["waiting" if state == "queued" else "running"] = int(n)
        return out
    return _kept("counts", 1, make)


def ahead() -> dict:
    """video id -> how many videos will start before it. Worked out at most once a second."""
    def make():
        with db.engine.connect() as c:
            rows = c.execute(sa.select(_q.c.ref, _q.c.user_id, _q.c.prio, _q.c.created)
                             .where(_q.c.state == "queued", _q.c.lane == "video").order_by(_q.c.id)).all()
            last = _last_starts(c, {r.user_id for r in rows})
            recent = _recent_levels(c, "video")
        lines, first, since, levels = {}, {}, {}, {}
        for i, r in enumerate(rows):
            lines.setdefault(r.user_id, []).append(r.ref)
            if r.user_id not in first:
                first[r.user_id], since[r.user_id] = i, r.created
                levels[r.user_id] = level_now(r.user_id, r.prio)
        turn = sorted(lines, key=lambda u: (last.get(u) or 0.0, first[u]))
        return {ref: n for n, ref in enumerate(plan_order(lines, levels, turn, since, recent))}
    return _kept("ahead", 1, make)


def held() -> bool:
    """Are videos waiting only because the workers' machines are near full?"""
    def make():
        with db.engine.connect() as c:
            return c.execute(sa.select(_w.c.id).where(_w.c.held == sa.true(), _w.c.beat >= time.time() - DEAD_AFTER).limit(1)).first() is not None
    return _kept("held", 2, make)


def workers() -> list:
    now = time.time()
    with db.engine.connect() as c:
        rows = c.execute(sa.select(_w).order_by(_w.c.started)).mappings().all()
    return [{"id": r["id"], "host": r["host"], "pid": r["pid"], "up": int(now - r["started"]), "last_beat": int(now - r["beat"]),
             "alive": now - r["beat"] < DEAD_AFTER, "running": r["running"], "held": bool(r["held"]),
             "stopping": bool(r["stopping"]), "doing": r["current"]} for r in rows]


# ---------------------------------------------------------------- one change at a time to a file, across processes
_held = threading.local()


@contextlib.contextmanager
def file_lock(name: str, check=None):
    """Only one process (and one thread) at a time inside this block for `name`. Used for the video editor's
    project files, which the website and a worker may both change. Safe to nest in the same thread."""
    depth = getattr(_held, name, 0)
    if depth:
        setattr(_held, name, depth + 1)
        try:
            yield
        finally:
            setattr(_held, name, depth)
        return
    d = config.TMP_DIR / "locks"
    d.mkdir(parents=True, exist_ok=True)
    f = open(d / f"{name}.lock", "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            while True:
                if check:
                    check()
                try:
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.02)
        else:
            import fcntl
            if check is None:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            else:
                while True:
                    check()
                    try:
                        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        time.sleep(0.25)
        setattr(_held, name, 1)
        try:
            yield
        finally:
            setattr(_held, name, 0)
            if os.name == "nt":
                import msvcrt
                f.seek(0)
                try:
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    finally:
        f.close()
