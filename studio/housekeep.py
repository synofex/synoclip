"""Tidying up, at the start and then every hour (and every minute for the quick parts).

- Work folders left behind by a render or an export that was cut short (render.work_sweep): removed once nothing in
  them has changed for 6 hours.
- Uploads that were never finished: loose files left by a restart, and upload folders untouched for 6 hours.
- A video whose save failed is saved again (jobs.retry_unsaved).
- Downloaded source videos, when SYNOFEX_SOURCE_KEEP_DAYS is set: a video made from a link keeps its downloaded
  source for that many days after it was made, while all its clips are finished; then the source is deleted to save
  disk space (its clips stay; making a clip again is then refused with a clear message). Uploaded files and video
  editor projects are never touched: a project keeps its source for as long as it exists.
- Videos on a plan that keeps them for a set time (Free: 30 days) are deleted that many days after they were added
  (sweep_expired). Videos made before this rule existed count their days from the first time it ran, so nobody
  loses a video without the full time. Admins' videos, and videos still being made or recording, are never touched.
- Very old videos are let go of from memory (SYNOFEX_JOB_MEMORY_DAYS, 365 by default; 0 keeps everything): they stay
  on disk and are read back the moment their owner opens their videos."""
import shutil
import threading
import time
import traceback
from pathlib import Path

from . import config

SOURCE_KEEP_DAYS = max(0.0, float(config.env("SYNOFEX_SOURCE_KEEP_DAYS", "0") or 0))
MEMORY_DAYS = max(0.0, float(config.env("SYNOFEX_JOB_MEMORY_DAYS", "365") or 0))
UPLOAD_KEEP = 6 * 3600
WORK_KEEP = 6 * 3600
_started = {"on": False}


def sweep_uploads(at_start: bool = False) -> int:
    """Uploads cut short. At the start every loose file is left over from before (a one-piece upload is moved into
    its video the moment it arrives); folders of uploads in pieces go once untouched for 6 hours."""
    d = config.TMP_DIR / "uploads"
    n = 0
    if not d.is_dir():
        return 0
    now = time.time()
    for f in d.iterdir():
        try:
            if f.is_dir():
                newest = max([f.stat().st_mtime] + [x.stat().st_mtime for x in f.iterdir()])
                if now - newest > UPLOAD_KEEP:
                    shutil.rmtree(f, ignore_errors=True)
                    n += 1
            elif at_start or now - f.stat().st_mtime > UPLOAD_KEEP:
                f.unlink()
                n += 1
        except OSError:
            pass
    return n


def sweep_sources(now: float = None) -> int:
    """Downloaded source videos older than SOURCE_KEEP_DAYS, for videos whose clips are all finished."""
    if not SOURCE_KEEP_DAYS:
        return 0
    from . import jobs
    now = now or time.time()
    n = 0
    for job in jobs.all_jobs():
        try:
            if (job.get("kind") != "video" or (job.get("source") or {}).get("type") != "url" or job.get("source_gone")
                    or job.get("status") not in ("done", "error") or jobs.busy(job)):
                continue
            made = max([float(job.get("created") or 0) + float(job.get("took") or 0)]
                       + [float(c.get("made_at") or 0) for c in job.get("clips") or []])
            if now - made < SOURCE_KEEP_DAYS * 86400:
                continue
            d = Path(job["dir"])
            gone = 0
            for f in list(d.glob("source.*")) + list((d / "clips").glob("*.src.*")) + list((d / "clips").glob("*.prev.mp4")):
                try:
                    gone += f.stat().st_size
                    f.unlink()
                except OSError:
                    pass
            jobs._set(job, source_gone=True)
            n += 1 if gone else 0
        except Exception:  # noqa: BLE001 - one odd video never stops the others
            traceback.print_exc()
    return n


def _rule_since(now: float) -> float:
    """When the keep-for-a-set-time rule first ran on this server (written the first time)."""
    import json
    f = config.DATA_DIR / "keep_since.json"
    try:
        return float(json.loads(f.read_text(encoding="utf-8"))["t"])
    except (OSError, ValueError, KeyError, TypeError):
        from . import atomic
        try:
            atomic.write_json(f, {"t": now})
        except OSError:
            pass
        return now


def sweep_expired(now: float = None) -> int:
    """Delete videos older than their owner's plan keeps them (keep_days). Returns how many were deleted."""
    from . import auth, jobs, live, plans
    now = now or time.time()
    since = _rule_since(now)
    n = 0
    if not config.USERS_DIR.is_dir():
        return 0
    for d in config.USERS_DIR.iterdir():
        uid = d.name
        try:
            if not d.is_dir():
                continue
            u = auth.get_user(uid)
            if u is None or u.is_admin:
                continue
            days = plans.limits_for(uid).get("keep_days")
            if not days:
                continue
            jobs.ensure_user(uid)
            with jobs._lock:
                mine = list(jobs._by_user.get(uid, {}).values())
            for job in mine:
                added = max(float(job.get("created") or now), since)
                if now - added < float(days) * 86400 or job["id"] in live.SESSIONS or jobs.busy(job):
                    continue
                if jobs.delete(job["id"]):
                    n += 1
        except Exception:  # noqa: BLE001 - one account never stops the others
            traceback.print_exc()
    return n


def let_go_old_jobs(now: float = None) -> int:
    """Very old, finished videos are dropped from memory (they stay on disk). Their owner's videos are read back as
    a whole the next time they open them (jobs.ensure_user)."""
    if not MEMORY_DAYS:
        return 0
    from . import jobs, live
    now = now or time.time()
    out = 0
    with jobs._lock:
        old = [j for j in jobs._jobs.values() if now - float(j.get("created") or now) > MEMORY_DAYS * 86400
               and not jobs.busy(j) and j["id"] not in live.SESSIONS and j["id"] not in jobs._held
               and j["id"] not in jobs._unsaved]
        for j in old:
            jobs._jobs.pop(j["id"], None)
            jobs._by_user.get(j["user"], {}).pop(j["id"], None)
            jobs._loaded_users.discard(j["user"])
            out += 1
    return out


def run_once(at_start: bool = False, worker: bool = False) -> dict:
    from . import render
    out = {"work": render.work_sweep(WORK_KEEP)}
    if not worker:
        out["uploads"] = sweep_uploads(at_start)
        out["sources"] = sweep_sources()
        out["expired"] = sweep_expired()
        from . import replay
        out["highlights"] = replay.expire()          # stream highlights 7 days after the stream
        out["memory"] = let_go_old_jobs()
    return out


def start(worker: bool = False):
    """Run once now (in the background) and then every hour; save failed saves again every minute."""
    if _started["on"]:
        return
    _started["on"] = True
    if not worker:
        from . import health
        health.start()                 # memory, processor, disk, the line and workers, every minute (studio/health.py)

    def loop():
        first, last_hour = True, 0.0
        while True:
            try:
                if time.time() - last_hour > 3600:
                    last_hour = time.time()
                    got = run_once(at_start=first, worker=worker)
                    first = False
                    if any(got.values()):
                        print("Tidied up: " + ", ".join(f"{v} {k}" for k, v in got.items() if v), flush=True)
                from . import jobs
                if jobs._unsaved:
                    jobs.retry_unsaved()
            except Exception:  # noqa: BLE001 - tidying up never stops
                traceback.print_exc()
            time.sleep(60)
    threading.Thread(target=loop, daemon=True, name="housekeep").start()
