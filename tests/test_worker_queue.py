"""Workers in their own processes (SYNOFEX_WORKERS=external): the line in the database, fair turns, the quick lane,
worker processes taking and finishing work, a stopped worker's work put back and carried on, gentle stopping, and
the default (inline) unchanged. No ffmpeg or AI: the heavy steps are replaced by short stand-ins.

    python tests/test_worker_queue.py             the test (it plays the website and starts real worker processes)
    python tests/test_worker_queue.py --worker    one stand-in worker process (started by the test)
    python tests/test_worker_queue.py --inline    the default mode (started by the test)"""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
MODE = sys.argv[1] if len(sys.argv) > 1 else "--test"

if MODE == "--inline":
    os.environ.pop("SYNOFEX_WORKERS", None)
elif MODE == "--test":
    os.environ.update(SYNOFEX_DATA=tempfile.mkdtemp(prefix="synofex-wq-"), DATABASE_URL="", 
                      SYNOFEX_WORKERS="external", SYNOFEX_WORKER_DEAD_AFTER="5", SYNOFEX_WORKER_POLL="0.3",
                      SYNOFEX_AI_KEY="", SYNOFEX_AI_KEY_FILE="")

fails = []


def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name + (f"   {extra}" if extra else ""), flush=True)
    if not ok:
        fails.append(name)


def wait_for(cond, seconds=30.0, step=0.2):
    end = time.time() + seconds
    while time.time() < end:
        try:
            if cond():
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(step)
    return False


# ==================================================================== a stand-in worker process
def as_worker():
    """A real worker (studio/worker.py) with the heavy steps replaced: a video "takes" source.sleep seconds."""
    from studio import jobs, load, workq, worker
    load._force = False                      # the test is about the line, not about how busy this machine is

    def fake_run_job(job):
        resumed = bool(job.pop("resume", False))
        jobs._set(job, status="running", stage="Working", progress=0.5)
        time.sleep(0.3 if resumed else float(job["source"].get("sleep", 1)))
        clip = {"id": "clip01", "status": "done", "version": 1, "start": 1.0, "end": 9.0, "hook": "OLD", "title": "t",
                "description": "", "hashtags": [], "score": 90, "style": "soft", "layout": "face", "file": "clip01.mp4"}
        job["clips"] = [clip]
        jobs._set(job, status="done", stage="Done", progress=1.0, resumed=resumed, worker_pid=os.getpid())
        jobs.fire("video.done", job=job)

    def fake_render_one(job, clip, words):
        time.sleep(0.3)
        clip.update(status="done", version=clip.get("version", 0) + 1, rendered_with=clip.get("hook"))
        jobs.save(job)

    jobs._run_job = fake_run_job
    jobs.render_one = fake_render_one
    workq.task("test.touch")(lambda path: Path(path).write_text("made by a worker", encoding="utf-8"))
    stop = Path(os.environ["TEST_STOP_FILE"])
    w = worker.start()
    print(f"worker {w.id} ready", flush=True)
    while not w.stopping.is_set():
        if stop.exists():
            w.on_signal()
        time.sleep(0.2)
    w.shutdown()
    sys.stdout.flush()
    os._exit(0)


# ==================================================================== the default mode, unchanged
def inline_check():
    from studio import config, ctx, db, editor, jobs, media, workq
    db.init()
    check("inline: the default mode is inline", not workq.external() and workq.MODE == "inline")
    uid = "inlineuser01"
    with ctx.as_user(uid):
        job = jobs.create({"type": "file", "path": "", "name": "inline"}, {}, enqueue=True)
    check("inline: a new video joins the line in this process", [it[1] for it in jobs._q.lines.get(uid, [])] == [job["id"]])
    with db.engine.connect() as c:
        n = c.execute(db.work_queue.select()).fetchall()
    check("inline: nothing is written to the database line", len(n) == 0)
    ran = []
    editor._submit = lambda fn: ran.append(fn)
    editor._queue("editor.process", uid, "e0123456789", lambda: None, "process")
    check("inline: editor work goes to the shared worker here, as before", len(ran) == 1 and "e0123456789" in editor._active)
    got = []
    jobs.submit = lambda fn: got.append(fn)
    jobs.submit_task("editor.romanize", "edit:x:roman", uid, lambda: None, uid=uid, pid="x")
    check("inline: a named task is a plain submit, as before", len(got) == 1)
    cmd, flags = media.heavy(["ffmpeg", "-i", "a.mp4", "b.mp4"])
    if os.name == "nt":
        check("ffmpeg runs at a lower priority (Windows: below normal)", bool(flags & media._BELOW_NORMAL) and cmd[0] == "ffmpeg")
    else:
        check("ffmpeg runs at a lower priority (nice)", cmd[:3] == [cmd[0], "-n", "10"] and cmd[3] == "ffmpeg", str(cmd))
    cmd, _f = media.heavy(["yt-dlp", "x"])
    check("other programs are left alone", cmd == ["yt-dlp", "x"])
    media.FFMPEG_THREADS = 2
    cmd, _f = media.heavy(["ffmpeg", "-i", "a.mp4", "b.mp4"])
    check("the ffmpeg thread cap goes just before the output", cmd[-3:] == ["-threads", "2", "b.mp4"], str(cmd))
    print("\n%d failed" % len(fails) if fails else "\nALL PASSED")
    db.engine.dispose()
    import shutil
    shutil.rmtree(config.DATA_DIR, ignore_errors=True)
    sys.exit(1 if fails else 0)


# ==================================================================== the test (this process plays the website)
def main():
    from studio import config, ctx, db, jobs, workq
    db.init()
    data = config.DATA_DIR
    check("external mode is on", workq.external())

    # ---- fair turns, straight on the database line
    workq.beat("fair-test", time.time())
    for user, prio, n in (("free_a", 0, 3), ("free_b", 0, 2), ("paid_c", 1, 1), ("admin_d", 2, 1)):
        for i in range(n):
            workq.put("video", "job", f"{user}-{i}", f"job:{user}-{i}", user=user, prio=prio)
    check("a video already in the line is not added twice", workq.put("video", "job", "free_a-0", "job:free_a-0", user="free_a") is False)
    ahead = workq.ahead()
    order = []
    while True:
        r = workq.claim("fair-test", "video")
        if not r:
            break
        order.append(r["ref"])
        time.sleep(0.02)
    want = ["admin_d-0", "paid_c-0", "free_a-0", "free_b-0", "free_a-1", "free_b-1", "free_a-2"]
    check("admins first, then paying plans, then free people take turns", order == want, str(order))
    check("each waiting video is told its place", [k for k, _v in sorted(ahead.items(), key=lambda kv: kv[1])] == want, str(ahead))
    with db.engine.begin() as c:
        c.execute(db.work_queue.update().values(state="done", finished=time.time()))

    # ---- the quick lane goes before waiting videos
    from studio import load, worker
    load._force = False
    workq.put("video", "job", "v-1", "job:v-1", user="free_a")
    workq.put("quick", "clip", "v-0", "clip:v-0:clip01", user="free_a", args={"cid": "clip01"})
    workq.put("quick", "clip", "v-0", "clip:v-0:clip01", user="free_a", args={"cid": "clip01", "clip": {"hook": "NEWER"}})
    w = worker.Worker()
    w.id = "fair-test"
    first = w.take(False)
    check("a single clip made again goes before a waiting video", first and first["kind"] == "clip" and first["ref"] == "v-0")
    check("the same clip asked for twice waits once, with the newest changes", first and first["args"].get("clip") == {"hook": "NEWER"})
    second = w.take(False)
    check("then the video", second and second["kind"] == "job" and second["ref"] == "v-1")
    check("a quick-lane thread never takes a video", w.take(True) is None)
    with db.engine.begin() as c:
        c.execute(db.work_queue.update().values(state="done", finished=time.time()))
    workq.leave("fair-test")

    # ---- the website side starts; workers are separate processes
    events = []
    jobs.on_event.append(lambda e, d: events.append((e, (d.get("job") or {}).get("id"))))
    jobs.start()
    uid = "webuser0001"
    stop = data / "stop-worker"
    logs = []

    def start_worker(grace):
        stop.unlink(missing_ok=True)
        log = open(data / f"worker-{len(logs)}.log", "w", encoding="utf-8")
        logs.append(log.name)
        env = {**os.environ, "SYNOFEX_WORKER_GRACE": str(grace), "TEST_STOP_FILE": str(stop), "PYTHONUNBUFFERED": "1"}
        return subprocess.Popen([sys.executable, __file__, "--worker"], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)

    def make(sleep):
        with ctx.as_user(uid):
            return jobs.create({"type": "file", "path": "", "name": f"video {sleep}s", "sleep": sleep}, {}, enqueue=True)

    def row(key):
        with db.engine.connect() as c:
            r = c.execute(db.work_queue.select().where(db.work_queue.c.key == key).order_by(db.work_queue.c.id.desc())).mappings().first()
        return dict(r) if r else {}

    def show_logs():
        for name in logs:
            print(f"--- {name}\n" + Path(name).read_text(encoding="utf-8", errors="replace")[-3000:])

    j1 = make(1.5)
    check("external: a new video is written to the database line, not kept here",
          row(f"job:{j1['id']}").get("state") == "queued" and not jobs._q.lines and not jobs._q.quick)
    check("external: the person sees it waiting", jobs.public(j1)["status"] == "queued")

    p1 = start_worker(10)
    ok = wait_for(lambda: jobs._jobs[j1["id"]]["status"] == "done", 40)
    check("a worker process takes the video and makes it", ok, jobs._jobs[j1["id"]].get("stage"))
    ws = workq.workers()
    check("the worker says it is alive", len(ws) == 1 and ws[0]["alive"], str(ws))
    check("the website sees what the worker made (read back from its file)",
          bool(ws) and jobs._jobs[j1["id"]].get("worker_pid") == ws[0]["pid"])
    check("the line records it as done", row(f"job:{j1['id']}").get("state") == "done")
    check("'video finished' reaches the website's listeners (webhooks, emails)",
          wait_for(lambda: ("video.done", j1["id"]) in events, 10), str(events))
    if not ok:
        show_logs()

    # ---- one clip made again: from the website to the worker's quick lane
    Path(j1["dir"], "words.json").write_text("[]", encoding="utf-8")
    with ctx.as_user(uid):
        jobs.request_render(j1["id"], "clip01", {"hook": "NEW HOOK"})
    r = row(f"clip:{j1['id']}:clip01")
    check("a clip made again goes to the quick lane, with the person's changes", r.get("lane") == "quick"
          and json.loads(r.get("args") or "{}").get("clip", {}).get("hook") == "NEW HOOK", str(r))
    ok = wait_for(lambda: next(c for c in jobs._jobs[j1["id"]]["clips"] if c["id"] == "clip01").get("version") == 2, 20)
    clip = next(c for c in jobs._jobs[j1["id"]]["clips"] if c["id"] == "clip01")
    check("the worker makes it with the new heading and the page shows it", ok and clip.get("rendered_with") == "NEW HOOK", str(clip))

    # ---- editor-style work by name
    target = data / "touched.txt"
    jobs.submit_task("test.touch", "test:touch", uid, None, path=str(target))
    check("work registered by name runs on the worker", wait_for(target.exists, 15))

    # ---- stopping gently: what is in hand is finished
    j2 = make(2.5)
    check("the second video is being made", wait_for(lambda: row(f"job:{j2['id']}").get("state") == "running", 20))
    stop.touch()
    try:
        p1.wait(30)
    except subprocess.TimeoutExpired:
        p1.kill()
    check("a stopping worker finishes what it has in hand", row(f"job:{j2['id']}").get("state") == "done"
          and wait_for(lambda: jobs._jobs[j2["id"]]["status"] == "done", 10), str(row(f"job:{j2['id']}")))
    check("and leaves the list of workers", not workq.workers(), str(workq.workers()))

    # ---- a worker that dies: its work goes back in the line and the next worker carries on from where it stopped
    p2 = start_worker(1)
    j3 = make(120)
    check("a long video is being made", wait_for(lambda: row(f"job:{j3['id']}").get("state") == "running", 20))
    import signal
    for w_ in workq.workers():        # the worker's own process (on Windows a virtualenv's python.exe starts it as a child)
        try:
            os.kill(w_["pid"], getattr(signal, "SIGKILL", signal.SIGTERM))
        except OSError:
            pass
    p2.kill()
    p2.wait(10)
    time.sleep(workq.DEAD_AFTER + 1)
    workq.reap()
    r = row(f"job:{j3['id']}")
    check("the dead worker's video is put back in the line by itself", r.get("state") == "queued" and r.get("attempts") == 1, str(r))
    check("the website never marked it failed", jobs._jobs[j3["id"]]["status"] in ("queued", "running"))
    p3 = start_worker(1)
    ok = wait_for(lambda: jobs._jobs[j3["id"]]["status"] == "done", 40)
    check("the next worker picks it up and carries on from where it stopped", ok and jobs._jobs[j3["id"]].get("resumed") is True,
          str({k: jobs._jobs[j3["id"]].get(k) for k in ("status", "resumed", "stage")}))

    # ---- stopping gently: what cannot finish in time goes back in the line (nothing is lost)
    j4 = make(120)
    check("another long video is being made", wait_for(lambda: row(f"job:{j4['id']}").get("state") == "running", 20))
    stop.touch()
    try:
        p3.wait(30)
    except subprocess.TimeoutExpired:
        p3.kill()
    r = row(f"job:{j4['id']}")
    check("a stopping worker puts unfinished work back, without counting it as a failure",
          r.get("state") == "queued" and r.get("attempts") == 0, str(r))
    workq.cancel(f"job:{j4['id']}")

    # ---- the website restarting never re-adds work a worker has
    workq.put("video", "job", j4["id"], f"job:{j4['id']}", user=uid)
    added = workq.put("video", "job", j4["id"], f"job:{j4['id']}", user=uid, if_absent=True)
    check("work already in the line is not added again after a restart", added is False)
    workq.cancel(f"job:{j4['id']}")

    if fails:
        show_logs()
    r = subprocess.run([sys.executable, __file__, "--inline"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env={**os.environ, "SYNOFEX_DATA": tempfile.mkdtemp(prefix="synofex-wq-inline-"),
                                              "SYNOFEX_WORKERS": "inline"})
    for line in (r.stdout + r.stderr).splitlines():
        if line.startswith(("PASS", "FAIL")):
            print(line, flush=True)
            if line.startswith("FAIL"):
                fails.append(line)
        elif "Error" in line or "Traceback" in line:
            print("  " + line)
    if r.returncode != 0 and not any(x.startswith("FAIL") for x in fails):
        check("the inline check ran", False, (r.stdout + r.stderr)[-1500:])
    print("\n%d failed" % len(fails) if fails else "\nALL PASSED", flush=True)
    sys.stdout.flush()
    db.engine.dispose()
    import shutil
    shutil.rmtree(data, ignore_errors=True)
    os._exit(1 if fails else 0)


if __name__ == "__main__":
    if MODE == "--worker":
        as_worker()
    elif MODE == "--inline":
        inline_check()
    else:
        main()
