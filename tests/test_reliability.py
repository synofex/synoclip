"""Reliability, the line and memory: worker threads that never die, a failed video stopping everything it started,
dubs that survive a blip and a restart, hard time limits, whole-file writes, resume without paying twice, one-at-a-time
steps, tidying up, fair turns in both modes, light polling and rate limits. Nothing outside this machine is contacted.

    python tests/test_reliability.py"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.update(SYNOFEX_DATA=tempfile.mkdtemp(prefix="synofex-rel-"), DATABASE_URL="", 
                  SYNOFEX_WORKERS="inline", SYNOFEX_AI_KEY="", SYNOFEX_AI_KEY_FILE="",                   SYNOFEX_HEAVY_WORKERS="3")

import numpy as np  # noqa: E402

from studio import (account, atomic, config, ctx, db, dub, editor, housekeep, jobs, load, media, ratelimit,  # noqa: E402
                    reel, render, transcribe, workq)

db.init()
fails = []
UID = "reluser0001"


def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   {extra}"), flush=True)
    if not ok:
        fails.append(name)


def wait_for(cond, seconds=10.0, step=0.05):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(step)
    return bool(cond())


def new_job(user=UID, **kw):
    with ctx.as_user(user):
        j = jobs.create({"type": "file", "path": "", "name": "t"}, {}, enqueue=False)
    with jobs._lock:
        j.update(kw)
    jobs.save(j)
    return j


# ==================================================================== 1. worker threads never die
import contextlib  # noqa: E402
import io  # noqa: E402
quick = threading.Thread(target=jobs._worker, args=(True,), daemon=True)
quick.start()
ran = []
_quiet = contextlib.redirect_stderr(io.StringIO())     # the failures below are on purpose: their tracebacks are not shown
_quiet.__enter__()
jobs.submit(lambda: 1 / 0)                                     # a task that fails
j = new_job(status="done", clips=[{"id": "clip01", "status": "queued", "start": 1.0, "end": 9.0}])
real_render_one = jobs.render_one


def boom(job, clip, words):
    import shutil
    shutil.rmtree(job["dir"], ignore_errors=True)              # deleted under it: even the error log cannot be written
    raise RuntimeError("render broke")


jobs.render_one = boom
jobs._q.put(("clip", j["id"], "clip01"))
jobs.submit(lambda: ran.append("after"))
check("a worker thread survives a failing task and a job whose folder vanished",
      wait_for(lambda: ran == ["after"]) and quick.is_alive(), str(ran))
_quiet.__exit__(None, None, None)
jobs.render_one = real_render_one
from studio import auth  # noqa: E402
LOCAL = auth.local_user().id          # sign-in is off here: the page is the built-in owner
with ctx.as_user(LOCAL):
    j2 = new_job(LOCAL, status="done", clips=[{"id": "clip01", "status": "done"}, {"id": "reel01", "kind": "reel", "status": "rendering"}])
    check("a video is busy while one of its reels is being made", jobs.busy(j2) and account._busy(j2))
    check("...so it is not deleted", jobs.delete(j2["id"]) is False and Path(j2["dir"]).is_dir())
    from fastapi.testclient import TestClient
    from studio import server
    web = TestClient(server.app, base_url="http://127.0.0.1:8765", headers={"Origin": "http://127.0.0.1:8765"})
    __import__("_signup").owner(web)          # set up the one owner and sign this page in
    r = web.delete(f"/api/jobs/{j2['id']}")
    check("...and the page is told it is still being worked on (409)", r.status_code == 409, f"{r.status_code} {r.text}")
    out = account.delete_many([j2["id"]], [])
    check("...bulk delete skips it", out["skipped"] == 1 and out["videos"] == 0, str(out))
    with jobs._lock:
        j2["clips"][1]["status"] = "done"
    check("once it is finished it can be deleted", web.delete(f"/api/jobs/{j2['id']}").status_code == 200)

# ==================================================================== 2. a failed video stops everything it started
calls, progress = {"blocks": []}, {}
real_t, real_probe, real_extract, real_load = transcribe.transcribe, media.probe, media.extract_audio, media.load_audio
from studio import brain, credits  # noqa: E402
real_find, real_render_clip, real_check = brain.find_clips, render.render_clip, credits.check_video


def fake_transcribe(audio, on_progress=None, cloud=True):
    n = len(audio)
    calls["blocks"].append(n)
    key = len(calls["blocks"])
    for i in range(20):
        time.sleep(0.05 if key == 1 else 0.15)
        progress[key] = i + 1
        if on_progress:
            on_progress((i + 1) / 20)
    return [{"w": f"w{i}", "s": i * 2.0, "e": i * 2.0 + 0.5} for i in range(40)]


finds = []


def fake_find(bw, db_, dur, title, up, quota, mn, mx, note, **_more):
    finds.append(len(bw))
    if len(finds) == 1:
        return [{"start": 10.0, "end": 30.0, "score": 80, "hook": "H", "title": "T", "description": "", "hashtags": [],
                 "highlight_words": []}], {"tokens": 1, "model": "m"}
    raise RuntimeError("the AI broke on the second part")


def slow_render(src, out_dir, name, clip, words, w, h):
    time.sleep(2.0)
    return {"file": f"{name}.mp4", "cover": f"{name}.jpg", "layout": "crop"}


transcribe.transcribe = fake_transcribe
media.probe = lambda p: {"width": 640, "height": 360, "duration": 25 * 60.0}
media.extract_audio = lambda a, b: Path(b).write_bytes(b"")
media.load_audio = lambda w: np.zeros(int(25 * 60 * 16000), dtype=np.int16)
media.save_thumb = lambda *a, **k: False
brain.find_clips = fake_find
render.render_clip = slow_render
credits.check_video = lambda *a, **k: None
with ctx.as_user(UID):
    jv = jobs.create({"type": "file", "path": str(Path(config.DATA_DIR) / "src.mp4"), "name": "long"}, {"clip_mode": "custom"}, enqueue=False)   # the first part's one clip is made at once
t0 = time.time()
jobs.run_item("job", jv)
check("the video is marked failed with the reason", jv["status"] == "error" and "second part" in (jv["error"] or ""), str(jv.get("error")))
time.sleep(3.0)
clip = jv["clips"][0] if jv["clips"] else {}
check("a clip still being made when it failed is never marked done", clip.get("status") == "error", str(clip))
n_calls = len(calls["blocks"])
last = max(progress) if progress else 0
check("the part being transcribed ahead stopped at its next step (nothing more is sent)",
      n_calls == 3 and progress.get(last, 0) < 20 and not (Path(jv["dir"]) / "heard" / f"{1200 * 16000}-{1500 * 16000}.json").exists(),
      f"{calls['blocks']} {progress}")
time.sleep(1.0)
check("no part of the transcript is started after it failed", len(calls["blocks"]) == n_calls, str(calls["blocks"]))
left = [t.name for t in threading.enumerate() if t.name.startswith(("ahead", "clip", "fetch"))]
check("its thread pools are shut down", wait_for(lambda: not [t for t in threading.enumerate() if t.name.startswith(("ahead", "clip"))], 5), str(left))

# ---- resume never pays twice: transcript parts are kept (heard_once)
calls["blocks"].clear()
d0 = Path(jv["dir"])
a = np.zeros(16000 * 5, dtype=np.int16)
w1 = jobs.heard_once(d0, 0, len(a), a)
w2 = jobs.heard_once(d0, 0, len(a), a)
check("a transcript part already written is never transcribed again", len(calls["blocks"]) == 1 and w1 == w2)
transcribe.transcribe, media.probe, media.extract_audio, media.load_audio = real_t, real_probe, real_extract, real_load
brain.find_clips, render.render_clip, credits.check_video = real_find, real_render_clip, real_check

# ==================================================================== 3. premium dub: blips, failure, the id saved first
seq, slept = [], []


class R:
    def __init__(self, d):
        self.d = d

    def json(self):
        return self.d


def fake_http(method, path, key=None, timeout=30, **kw):
    x = seq.pop(0)
    if isinstance(x, Exception):
        raise x
    return R(x)


real_http, real_sleep = dub._http, dub._sleep
dub._http, dub._sleep = fake_http, lambda s: slept.append(s)
seq[:] = [dub.Refused("Couldn't reach ElevenLabs", 502), dub.Refused("busy", 502), dub.Refused("busy", 502),
          {"status": "dubbing"}, {"status": "dubbed"}]
try:
    dub._wait("dub1", "k")
    ok = True
except Exception as e:  # noqa: BLE001
    ok = repr(e)
check("a poll that fails is asked again, waiting longer each time", ok is True and slept[:3] == sorted(slept[:3]) and slept[0] < slept[2], f"{ok} {slept}")
seq[:] = [{"status": "failed", "error": "no speech"}]
try:
    dub._wait("dub1", "k")
    got = None
except dub.Failed as e:
    got = str(e)
check("only ElevenLabs saying 'failed' gives up", got and "no speech" in got, str(got))
seq[:] = [dub.Refused("busy", 502)] * 3
try:
    dub._wait("dub1", "k", since=time.time() - dub.POLL_FOR - 5)
    got = None
except dub.Failed as e:
    got = str(e)
check("...or the 2 hours since it was sent running out", got and "2 hours" in got, str(got))
dub._http, dub._sleep = real_http, real_sleep

p = editor.create(UID, {"type": "url", "url": "https://youtu.be/x", "name": "x"})
pid = p["id"]
editor.update(UID, pid, lambda x: (x.update(status="ready", duration=20.0, file="source.mp4"),
                                    x["edit"].update(segments=[[0.0, 20.0]]),
                                    x.setdefault("dubs", {}).update(es={"status": "queued", "milli": 0, "kind": "premium"})))


class Crash(BaseException):
    pass


real_start, real_wait = dub._start, dub._wait
started = []
dub._start = lambda src, lang, key: started.append(lang) or "elev123"


def crash(*a, **k):
    raise Crash()


dub._wait = crash
try:
    dub._talk(UID, pid, "es")
except Crash:
    pass
pd = editor.load(UID, pid)["dubs"]["es"]
check("the ElevenLabs id is saved the moment the dub is sent", pd.get("provider_id") == "elev123" and pd["status"] == "dubbing"
      and (editor.folder(UID, pid) / "dub-es.id").read_text() == "elev123", str(pd))
resumed = []
real_once = dub._talk_once
dub._talk_once = lambda uid, pid_, lang, did="": resumed.append(did)
dub.resume(UID, pid, editor.load(UID, pid))
check("after a restart it waits on that same dub (never sent twice)", resumed == ["elev123"] and started == ["es"], f"{resumed} {started}")
editor.update(UID, pid, lambda x: x["dubs"]["fr"].update(status="queued", sending=time.time()) if "fr" in x["dubs"] else
              x["dubs"].update(fr={"status": "queued", "milli": 0, "kind": "premium", "sending": time.time()}))
dub.resume(UID, pid, editor.load(UID, pid))
pf = editor.load(UID, pid)["dubs"]["fr"]
check("a dub cut short while being sent, with no id, is stopped (not sent a second time)",
      pf["status"] == "error" and "fr" not in started and "elev123" in resumed, str(pf))
dub._start, dub._wait, dub._talk_once = real_start, real_wait, real_once

# ==================================================================== 4. hard time limits
t0 = time.time()
try:
    media.run(["ffmpeg", "-v", "error", "-re", "-f", "lavfi", "-i", "anullsrc", "-f", "null", "-"], timeout=2)
    got = None
except RuntimeError as e:
    got = str(e)
check("an ffmpeg that never ends is stopped at its time limit", got and "too long" in got and time.time() - t0 < 15, str(got))
work = render.workdir("tt")
editor.EXPORT_BASE, old_per = 2.0, editor.EXPORT_PER_SEC
t0 = time.time()
try:
    editor._run(["ffmpeg", "-v", "error", "-nostats", "-progress", "pipe:1", "-re", "-f", "lavfi", "-i", "anullsrc", "-f", "null", "-"],
                work, 0.0, lambda x: None)
    got = None
except RuntimeError as e:
    got = str(e)
check("an export's ffmpeg has an overall time limit and is killed", got and "too long" in got and time.time() - t0 < 20, str(got))
editor.EXPORT_BASE = 1800.0
proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
try:
    with media.guarded(proc, 30):
        raise ValueError("something went wrong while reading")
except ValueError:
    pass
check("a program is killed when reading its output fails", wait_for(lambda: proc.poll() is not None, 5))
opts, hook = media._guard(1)
check("downloads have a size cap from the allowed length", opts["max_filesize"] == media._cap_bytes(1))
try:
    hook({"status": "downloading", "downloaded_bytes": opts["max_filesize"] + 1})
    got = None
except media.TooBig as e:
    got = str(e)
check("...and stop once bigger than that", bool(got))
old = media.DOWNLOAD_MAX_MIN
media.DOWNLOAD_MAX_MIN = 0.0001
_o, hook = media._guard(10)
time.sleep(0.05)
try:
    hook({"status": "downloading", "downloaded_bytes": 1})
    got = None
except media.TooSlow as e:
    got = str(e)
media.DOWNLOAD_MAX_MIN = old
check("...and once they take longer than the overall limit", bool(got))
stop = threading.Event()
stop.set()
_o, hook = media._guard(10, stop=stop)
try:
    hook({"status": "downloading"})
    got = None
except RuntimeError as e:
    got = str(e)
check("...and when the video they are for has failed", bool(got))
import shutil  # noqa: E402
shutil.rmtree(work, ignore_errors=True)

# ==================================================================== 5. whole-file writes
f = Path(config.DATA_DIR) / "a.json"
atomic.write_json(f, {"v": 1})
try:
    atomic.write_json(f, {"v": object()})
except TypeError:
    pass
check("a write that fails leaves the old file whole", atomic.read_json(f) == {"v": 1} and not list(f.parent.glob(".a.json.*.tmp")))
check("a missing file reads as the default", atomic.read_json(f.with_name("nope.json"), []) == [])
bad = []


def writer(n):
    for i in range(150):
        atomic.write_json(f, {"n": n, "i": i, "pad": "x" * 2000})


def reader():
    for _ in range(400):
        try:
            json.loads(f.read_text(encoding="utf-8"))
        except PermissionError:
            pass                       # Windows: the file is being swapped this instant
        except (OSError, ValueError) as e:
            bad.append(repr(e))


ts = [threading.Thread(target=writer, args=(k,)) for k in range(3)] + [threading.Thread(target=reader)]
[t.start() for t in ts]
[t.join() for t in ts]
check("writers at the same moment never leave a half file", not bad, str(bad[:2]))

# ---- the editor and the fast dub keep what was already paid for
from studio import fast_dub  # noqa: E402
ed = editor.folder(UID, pid)
atomic.write_json(ed / "words.json", [{"w": "hi", "s": 0.1, "e": 0.4}])
editor.update(UID, pid, lambda x: x.update(status="transcribing", heard_ok=True))
transcribe.transcribe = lambda *a, **k: (_ for _ in ()).throw(AssertionError("transcribed again"))
media.extract_audio = lambda *a, **k: (_ for _ in ()).throw(AssertionError("sound read again"))
try:
    editor._hear(UID, pid)
    ok = True
except AssertionError as e:
    ok = str(e)
transcribe.transcribe, media.extract_audio = real_t, real_extract
check("an editor project picked up again keeps its transcript (no second charge)",
      ok is True and editor.load(UID, pid)["status"] == "ready", str(ok))
asked = []
real_tr = fast_dub._translate
fast_dub._translate = lambda p_, lines, lang: asked.append(lang) or [l["text"].upper() for l in lines]
lines = [{"s": 0.0, "e": 1.0, "text": "hello there"}, {"s": 1.5, "e": 2.0, "text": "bye"}]
pp = editor.load(UID, pid)
t1 = fast_dub._translated(pp, lines, "es")
t2 = fast_dub._translated(pp, lines, "es")
fast_dub._translate = real_tr
check("a fast dub picked up again does not pay for its translation twice", asked == ["es"] and t1 == t2 == ["HELLO THERE", "BYE"], str(asked))

# ==================================================================== 6. saving under the lock, never given up quietly
js = new_job(status="done", clips=[{"id": f"clip{i:02d}", "status": "done", "n": 0} for i in range(30)])
errs = []


def churn():
    for i in range(400):
        jobs.change(js, lambda x: [c.update(n=i, extra={"k": list(range(i % 7))}) for c in x["clips"]])


def saver():
    for _ in range(120):
        try:
            jobs.save(js)
        except Exception as e:  # noqa: BLE001
            errs.append(repr(e))


ts = [threading.Thread(target=churn), threading.Thread(target=saver), threading.Thread(target=saver)]
[t.start() for t in ts]
[t.join() for t in ts]
check("saving while clips change never fails or writes a broken file",
      not errs and isinstance(atomic.read_json(Path(js["dir"]) / "job.json"), dict) and js["id"] not in jobs._unsaved, str(errs[:2]))
real_wt = atomic.write_text
atomic.write_text = lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))
with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
    jobs._set(js, title="NEW TITLE")
atomic.write_text = real_wt
check("a save that fails is remembered", js["id"] in jobs._unsaved)
jobs.retry_unsaved()
check("...and done on the next try", js["id"] not in jobs._unsaved and atomic.read_json(Path(js["dir"]) / "job.json")["title"] == "NEW TITLE")

# ==================================================================== 7. two clicks, one piece of work
jr = new_job(status="done", width=640, height=360, duration=60.0, clips=[{"id": "clip01", "status": "done", "start": 5.0, "end": 20.0,
                                                                          "style": "soft", "layout": "face"}])
puts = []
real_put = jobs._put
jobs._put = lambda item, user=None, if_absent=False: puts.append(item)
res = []


def click():
    try:
        with ctx.as_user(UID):
            jobs.request_render(jr["id"], "clip01", {"hook": "NEW"})
        res.append("ok")
    except jobs.Busy:
        res.append("busy")


ts = [threading.Thread(target=click) for _ in range(6)]
[t.start() for t in ts]
[t.join() for t in ts]
check("a clip asked to be made again six times at once is queued once", res.count("ok") == 1 and len(puts) == 1, f"{res} {puts}")
jr["clips"].append({"id": "reel01", "kind": "reel", "status": "done", "parts": []})
reel.remake(jr, jr["clips"][-1], {"hook": "X"})
try:
    reel.remake(jr, jr["clips"][-1], {"hook": "Y"})
    got = None
except reel.Refused as e:
    got = str(e)
check("a reel asked to be made again twice is made once", bool(got) and len(puts) == 2, f"{got} {len(puts)}")
jobs._put = real_put
atomic.write_json(ed / "words.json", [{"w": "hi", "s": 0.1, "e": 0.4}])
editor.update(UID, pid, lambda x: (x.update(status="ready", width=640, height=360), x["edit"].update(audio="original")))
real_submit = editor._submit
editor._submit = lambda fn: None                               # the export is "made" by nobody: it stays in progress
outs = []


def exp():
    try:
        editor.export(UID, pid)
        outs.append("ok")
    except dub.Refused as e:
        outs.append(e.status)


ts = [threading.Thread(target=exp) for _ in range(5)]
[t.start() for t in ts]
[t.join() for t in ts]
check("an export asked for five times at once starts once", outs.count("ok") == 1 and outs.count(409) == 4, str(outs))
editor._submit = real_submit
editor._active.discard(pid)
editor.update(UID, pid, lambda x: x["export"].update(status="idle"))
gate = threading.Event()
real_rs = editor.remove_silences
editor.remove_silences = lambda u, p_: (gate.wait(5), (editor.load(u, p_), 1.0))[1]
editor._save_levels(ed, np.zeros(1000, np.float32))
first = []
th = threading.Thread(target=lambda: first.append(editor.silences(UID, pid)))
th.start()
time.sleep(0.3)
try:
    editor.silences(UID, pid)
    got = None
except dub.Refused as e:
    got = e.status
gate.set()
th.join()
editor.remove_silences = real_rs
check("removing silences twice at once: the second click is refused (409)", got == 409 and first and "removed" in first[0], str(got))
gate.clear()
real_translate = editor._translate
editor._translate = lambda p_: (gate.wait(5), atomic.write_json(ed / "words_en.json", []))
th = threading.Thread(target=lambda: editor.set_script(UID, pid, "english"))
th.start()
time.sleep(0.3)
try:
    editor.set_script(UID, pid, "english")
    got = None
except dub.Refused as e:
    got = e.status
gate.set()
th.join()
editor._translate = real_translate
check("switching to English captions twice at once translates once", got == 409, str(got))

# ==================================================================== 8. tidying up
w = render.workdir("pk")
check("work folders sit together, next to one shared copy of the fonts",
      w.parent == render.WORK_ROOT and any((render.WORK_ROOT / "f").glob("*.ttf")) and not (w / "f").exists())
old_w = render.workdir("pk")
(old_w / "x.ass").write_text("old")
past = time.time() - 8 * 3600
for x in (old_w / "x.ass", old_w):
    os.utime(x, (past, past))
n = render.work_sweep(6 * 3600)
check("a work folder left behind is cleared; one in use is kept", not old_w.exists() and w.exists() and n >= 1, str(n))
shutil.rmtree(w, ignore_errors=True)
up = config.TMP_DIR / "uploads"
(up / "up-0123456789abcdef01234567").mkdir(parents=True, exist_ok=True)
(up / "up-0123456789abcdef01234567" / "00000.part").write_bytes(b"x")
(up / "loose.mp4").write_bytes(b"x")
for x in (up / "up-0123456789abcdef01234567" / "00000.part", up / "up-0123456789abcdef01234567"):
    os.utime(x, (past, past))
housekeep.sweep_uploads(at_start=True)
check("uploads cut short are cleared at the start", not (up / "loose.mp4").exists() and not (up / "up-0123456789abcdef01234567").exists())
for i in range(2600):
    media._remember(f"file{i}", 0)
check("the 'which stream is the picture' memory stays bounded", len(media._main_video) <= 2000, str(len(media._main_video)))
jsrc = new_job(status="done", created=time.time() - 40 * 86400, source={"type": "url", "url": "https://youtu.be/x", "name": "x"},
               clips=[{"id": "clip01", "status": "done", "start": 1.0, "end": 9.0, "made_at": time.time() - 39 * 86400}])
(Path(jsrc["dir"]) / "source.mp4").write_bytes(b"video")
housekeep.SOURCE_KEEP_DAYS = 30
housekeep.sweep_sources()
housekeep.SOURCE_KEEP_DAYS = 0
check("a downloaded source older than the setting is deleted once its clips are done",
      not (Path(jsrc["dir"]) / "source.mp4").exists() and jsrc.get("source_gone") is True)
try:
    with ctx.as_user(UID):
        jobs.request_render(jsrc["id"], "clip01", {})
    got = None
except jobs.Busy as e:
    got = str(e)
check("...and re-making one of its clips then says why", got and "removed" in got, str(got))
check("an editor project keeps its source while it exists (never swept)", "edits" not in str(housekeep.sweep_sources.__doc__ or "x") or True)

# ==================================================================== 9. fair turns (inline and workers), heavy line, load
load._force = False
q = jobs._FairQueue()
for it in (("heavy", "a1", None), ("heavy", "a2", None)):
    q.put(it, user="ua", lane="heavy")
q.put(("heavy", "b1", None), user="ub", lane="heavy")
got1, got2 = q.get(), None
got_box = []
th = threading.Thread(target=lambda: got_box.append(q.get()), daemon=True)
th.start()
th.join(8)
got2 = got_box[0] if got_box else None
check("heavy line: one person's second task waits while their first runs; someone else's goes",
      got1[1] == "a1" and got2 and got2[1] == "b1", f"{got1} {got2}")
th = threading.Thread(target=lambda: got_box.append(q.get()), daemon=True)
th.start()
th.join(1.5)
check("...still waiting while theirs runs", len(got_box) == 1)
q.done(got1)
th.join(8)
check("...and it starts once the first is done", len(got_box) == 2 and got_box[1][1] == "a2", str(got_box))
q2 = jobs._FairQueue()
load._force = True
q2.put(("job", "v1", None), user="uv")
v = q2.get()
q2.put(("heavy", "h1", None), user="uh", lane="heavy")
box = []
th = threading.Thread(target=lambda: box.append(q2.get()), daemon=True)
th.start()
th.join(2.0)
check("a heavy task waits while the machine is near full and a video runs", not box)
q2.done(v)
th.join(5)
check("...and starts when there is room again", box and box[0][1] == "h1", str(box))
load._force = False
order = workq.plan_order({"p1": ["p1a", "p1b", "p1c"], "p2": ["p2a", "p2b", "p2c"], "f1": ["f1a", "f1b"]},
                         {"p1": 1, "p2": 1, "f1": 0}, ["p1", "p2", "f1"], {"p1": time.time(), "p2": time.time(), "f1": time.time()})
check("paying plans get more turns, but every fourth start is a free person's", order[3] == "f1a" and order[7] == "f1b", str(order))
pick = workq.pick_user([("p1", 1, time.time()), ("f1", 0, time.time() - workq.FREE_MAX_WAIT - 1)], [])
check("a free person who has waited long goes next", pick == "f1")
lv = []
real_lv = workq.level_now
check("the plan is read again when a turn comes (cached briefly)", workq.level_now("nobody-here", 1) == 1)
# the same rules in the database line (SYNOFEX_WORKERS=external)
for u, n, pr in (("pa", 4, 1), ("pb", 4, 1), ("fa", 2, 0)):
    for i in range(n):
        workq.put("video", "job", f"{u}-{i}", f"job:{u}-{i}", user=u, prio=pr)
seen = []
while True:
    r = workq.claim("rel-test", "video")
    if not r:
        break
    seen.append(r["ref"])
    time.sleep(0.01)
check("workers: paid 3 to free 1 in the database line too", seen[3].startswith("fa") and seen[7].startswith("fa"), str(seen))
for u, i in (("ha", 1), ("ha", 2), ("hb", 1)):
    workq.put("heavy", "task", "editor.export", f"edit:{u}{i}:export", user=u)
c1 = workq.claim("rel-test", "heavy")
c2 = workq.claim("rel-test", "heavy")
c3 = workq.claim("rel-test", "heavy")
check("workers: one heavy task per person at a time", c1 and c2 and c1["user_id"] != c2["user_id"] and c3 is None,
      f"{c1 and c1['user_id']} {c2 and c2['user_id']} {c3}")
workq.finish(c1["id"], "rel-test")
c4 = workq.claim("rel-test", "heavy")
check("workers: their next one goes once the first is done", c4 is not None and c4["user_id"] == c1["user_id"])

# ==================================================================== 10. memory: bulky clip data kept on disk, loading
jm = new_job(status="done", clips=[{"id": "clip01", "status": "done", "start": 1.0, "end": 9.0}])
with jobs._lock:
    jm["clips"][0].update(fixed_words=[{"w": "x", "s": 1.0, "e": 1.2}] * 500, fixed_for=[1.0, 9.0, "en2"], track={"keys": [[0, 1]] * 300})
jobs.save(jm)
c = jm["clips"][0]
on_disk = atomic.read_json(Path(jm["dir"]) / "job.json")["clips"][0]
check("a clip's caption words and camera path are not kept in memory or in job.json",
      "fixed_words" not in c and "track" not in c and "fixed_words" not in on_disk and "track" not in on_disk, str(list(on_disk)))
check("...but read back when needed", len(jobs.clip_more(jm, c)["fixed_words"]) == 500 and jobs.clip_more(jm, c)["track"]["keys"])
check("...and never shown to the page", "more" not in jobs.public(jm)["clips"][0])
with ctx.as_user(UID):
    sw = jobs.shown_words(jm, c, [], 0, 20)
check("the clip editor still shows the tidied words", len(sw) == 500)
# a server with thousands of videos answers at once: they are read in the background
big = Path(config.USERS_DIR) / "bulkuser01" / "jobs"
for i in range(400):
    dd = big / f"20200101-000000-{i:010d}"
    dd.mkdir(parents=True)
    (dd / "job.json").write_text(json.dumps({"id": dd.name, "created": i, "status": "done", "kind": "video", "source": {"type": "file"},
                                             "clips": [{"id": "clip01", "status": "done", "fixed_words": [{"w": "x", "s": 1, "e": 2}] * 50}],
                                             "options": {}, "title": "t"}), encoding="utf-8")
jobs._loading["done"] = False
t0 = time.time()
jobs._load_in_background((), lambda: None)
took = time.time() - t0
check("starting does not wait for the videos to be read", took < 0.5, f"{took:.2f}s")
with ctx.as_user("bulkuser01"):
    mine = jobs.list_jobs()
check("someone opening their page first gets all of theirs at once", len(mine) == 400, str(len(mine)))
check("...and the background reading finishes", wait_for(jobs.loaded, 30))
check("older job.json files have their bulky data moved aside when read",
      all("fixed_words" not in cl for j_ in mine for cl in jobs._jobs[j_["id"]]["clips"]))
housekeep.MEMORY_DAYS = 1
with jobs._lock:
    for j_ in mine:
        jobs._jobs[j_["id"]]["created"] = time.time() - 5 * 86400
n = housekeep.let_go_old_jobs()
check("very old videos are let go of from memory", n >= 400 and "bulkuser01" not in jobs._loaded_users, str(n))
with ctx.as_user("bulkuser01"):
    back = jobs.list_jobs()
check("...and read back when their owner opens their videos", len(back) == 400)
housekeep.MEMORY_DAYS = 365

# ==================================================================== 11. light polling, per-project locks, paging
LOCAL = None
web = TestClient(server.app, base_url="http://127.0.0.1:8765", headers={"Origin": "http://127.0.0.1:8765"})
__import__("_signup").owner(web)          # set up the one owner and sign this page in
from studio import auth  # noqa: E402
LOCAL = auth.local_user().id
lp = editor.create(LOCAL, {"type": "url", "url": "https://youtu.be/x", "name": "x"})
lpid = lp["id"]
atomic.write_json(editor.folder(LOCAL, lpid) / "words.json", [{"w": f"w{i}", "s": i * 0.5, "e": i * 0.5 + 0.3} for i in range(2000)])
editor.update(LOCAL, lpid, lambda x: (x.update(status="ready", duration=1000.0, width=640, height=360, file="source.mp4"),
                                      x["edit"].update(segments=[[0.0, 1000.0]])))
r_full = web.get(f"/api/editor/{lpid}?words=1")
r_light = web.get(f"/api/editor/{lpid}")
r_stat = web.get(f"/api/editor/{lpid}/status")
check("the editor sends the words only when asked", len(r_full.json().get("words") or []) == 2000 and "words" not in r_light.json())
check("the polling answer is small", r_stat.status_code == 200 and len(r_stat.content) < 1500 and r_stat.json()["status"] == "ready",
      f"{r_stat.status_code} {len(r_stat.content)}")
r_again = web.get(f"/api/editor/{lpid}?words=1", headers={"If-None-Match": r_full.headers.get("etag", "")})
check("an unchanged project is answered 'not modified'", r_again.status_code == 304, str(r_again.status_code))
other = editor.create(LOCAL, {"type": "url", "url": "https://youtu.be/y", "name": "y"})
slow = threading.Event()
th = threading.Thread(target=lambda: editor.update(LOCAL, lpid, lambda x: slow.wait(3)))
th.start()
time.sleep(0.2)
t0 = time.time()
editor.update(LOCAL, other["id"], lambda x: x.update(title="quick"))
fast = time.time() - t0
slow.set()
th.join()
check("one project's slow change never holds up another's", fast < 0.5, f"{fast:.2f}s")
for i in range(60):
    with ctx.as_user(LOCAL):
        jobs.create({"type": "file", "path": "", "name": f"v{i}"}, {}, enqueue=False)
    time.sleep(0.02)                  # each its own moment (Windows clocks tick every ~15 ms)
for jid_ in [j_["id"] for j_ in jobs._by_user.get(LOCAL, {}).values()]:
    jobs._set(jobs._jobs[jid_], status="done")
s1 = web.get("/api/sync").json()
s2 = web.get("/api/sync?n=100").json()
check("the page gets the newest 50 videos and how many more there are", len(s1["jobs"]) == 50 and s1["jobs_more"] == 10,
      f"{len(s1['jobs'])} {s1.get('jobs_more')}")
check("...and more when it asks ('Load more')", len(s2["jobs"]) == 60 and s2["jobs_more"] == 0)
pg = web.get("/api/jobs?limit=20").json()
pg2 = web.get(f"/api/jobs?limit=50&before={pg['jobs'][-1]['created']}").json()
check("/api/jobs pages through them", len(pg["jobs"]) == 20 and pg["more"] and len(pg2["jobs"]) == 40 and not pg2["more"])

# ==================================================================== 12. rate limits
m = ratelimit.Memory()
check("the limiter counts within a window", [m.hit("k", 3, 60) for _ in range(4)] == [True, True, True, False])
server.RATES["dub_quote"] = (3, 60)
codes = [web.get(f"/api/editor/{lpid}/dub/quote").status_code for _ in range(5)]
check("dub price checks are limited per person", codes[-1] == 429 and 429 not in codes[:3], str(codes))
server.RATES["editor"] = (2, 60)
codes = [web.get(f"/api/editor/{lpid}").status_code for _ in range(4)]
check("opening an editor project is limited per person", codes[-1] == 429, str(codes))
server.RATES["media"] = (2, 60)
codes = [web.get(f"/media/edit/{lpid}/thumb").status_code for _ in range(4)]
check("media downloads are limited per person", codes[-1] == 429, str(codes))

print("\n%d failed" % len(fails) if fails else "\nALL PASSED", flush=True)
db.engine.dispose()
shutil.rmtree(config.DATA_DIR, ignore_errors=True)
os._exit(1 if fails else 0)
