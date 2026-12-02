"""The visual posting gate, the connected AI services and the upload worker."""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-adult-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import adult, ai, brain, creators, credits, ctx, db, jobs, posting, server  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
O = {"Origin": BASE}


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


# ---- the AI requests carry the pictures, in each service's format
sent = {}


class R:
    status_code = 200

    def __init__(self, data):
        self._d = data

    def json(self):
        return self._d


def fake_post(snap, url, **kw):
    sent["body"] = kw.get("json")
    if "generateContent" in url:
        return R({"candidates": [{"content": {"parts": [{"text": '{"score": 5, "why": ""}'}]}}], "usageMetadata": {}})
    if url.endswith("/messages"):
        return R({"content": [{"type": "text", "text": '{"score": 5, "why": ""}'}], "usage": {}})
    return R({"choices": [{"message": {"content": '{"score": 5, "why": ""}'}}], "usage": {}})


real_post = ai._post
ai._post = fake_post
JPG = b"\xff\xd8\xff\xe0fake"
snap = {"key": "k", "address": "https://x"}
ai._gemini("m", "q", adult.SCHEMA, snap, [JPG, JPG])
parts = sent["body"]["contents"][0]["parts"]
check("Gemini: the pictures go as inline JPEG parts before the question", [("inline_data" in p) for p in parts], [True, True, False])
ai._openai("m", "q", adult.SCHEMA, snap, [JPG])
c = sent["body"]["messages"][0]["content"]
check("OpenAI-style: a text part and a low-detail picture", (c[0]["type"], c[1]["type"], c[1]["image_url"]["detail"],
                                                          c[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")),
      ("text", "image_url", "low", True))
ai._anthropic("m", "q", adult.SCHEMA, snap, [JPG])
c = sent["body"]["messages"][0]["content"]
check("Claude: base64 picture blocks, then the question", (c[0]["type"], c[0]["source"]["media_type"], c[-1]["type"]), ("image", "image/jpeg", "text"))
ai._openai("m", "q", adult.SCHEMA, snap)
check("without pictures the request is as before (plain text)", isinstance(sent["body"]["messages"][0]["content"], str), True)
ai._post = real_post

# ---- the check itself, with a stand-in AI
have_ff = bool(shutil.which("ffmpeg"))
work = Path(tempfile.mkdtemp(prefix="pc-adult-w-"))
clipf = work / "c1.mp4"
if have_ff:
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=540x960:rate=30:duration=6",
                    "-c:v", "libx264", str(clipf)], check=True)
    check("frames: small JPEGs spread over the clip", [f[:2] for f in adult.frames(clipf, 6.0)], [b"\xff\xd8"] * adult.FRAMES)

answer, seen = {"score": 92, "why": "Revealing clothing, sexual posing"}, {}


def fake_ask(prompt, schema=None, purpose="", images=None):
    seen.update(n=len(images or []), purpose=purpose)
    return dict(answer), "m", 10


job = {"user": "", "creator": ""}
ai_ready, credits_out = ai.ready, credits.out
check("AI not set up: not checked, and so not held", "skipped" in adult.check(job, {}, clipf, 6.0), True)
ai.ready = lambda snap=None: True
credits.out = lambda *a, **k: False
brain.ask_ai = fake_ask
if have_ff:
    r = adult.check(job, {}, clipf, 6.0)
    check("92% sure: marked 18+ at the mandatory threshold", (r["score"], r["flag"], r["level"]), (92, True, adult.LEVEL))
    check("...from the frames, as its own kind of AI use", (seen["n"], seen["purpose"]), (adult.FRAMES, "18+ check"))
    answer = {"score": 35, "why": "swimwear at a pool"}
    check("35%: not marked", adult.check(job, {}, clipf, 6.0)["flag"], False)

    def broken(*a, **k):
        raise RuntimeError("HTTP 400 this model can't read images")
    brain.ask_ai = broken
    check("a model that can't see pictures: not checked, nothing held", "skipped" in adult.check(job, {}, clipf, 6.0), True)
    brain.ask_ai = fake_ask

# ---- marked, held, cleared
mk = lambda flag, cleared=False: {"adult": {"score": 90, "why": "x", "flag": flag, "cleared": cleared}}
check("marked and not cleared: flagged, with a reason", (adult.flagged(mk(True)), adult.held_reason(mk(True)).startswith("Held back: looks 18+")), (True, True))
check("a historical clearance cannot release the clip", adult.flagged(mk(True, True)), True)
check("never marked: not flagged", (adult.flagged({}), adult.held_reason({})), (False, ""))


def signup(email):
    cl = TestClient(server.app, base_url=BASE, follow_redirects=False)
    r = __import__("_signup").signup(cl, {"email": email, "password": "test-pass-123", "name": email.split("@")[0]}, O)
    assert r.status_code == 200, r.text
    return cl, r.json()["user"]["id"]


ann, ua = signup("ann@example.com")
eve, ue = signup("eve@example.com")
with ctx.as_user(ua):
    st = creators.create({"name": "Ann"})
    st_off = creators.update(creators.create({"name": "Ann quiet"})["id"], {"adult_check": "off", "adult_level": 95})
    job = jobs.create({"type": "file", "path": "", "name": "Ann stream.mp4"}, {}, enqueue=False)
    job.update(status="done", title="Ann stream", duration=60, creator=st["id"],
               clips=[{"id": "c1", "status": "done", "file": "c1.mp4", "title": "Hot", "score": 95, "start": 1.0, "end": 31.0,
                       "adult": {"score": 92, "why": "x", "flag": True, "level": 80}},
                      {"id": "c2", "status": "done", "file": "c2.mp4", "title": "Fine", "score": 95, "start": 31.0, "end": 60.0}])
    jobs.save(job)
jid = job["id"]
check("a studio's setting: off, and its own line", (st_off["adult_check"], st_off["adult_level"]), ("off", 95))
with ctx.as_user(ua):                 # clips are made as their owner
    if have_ff:
        answer.update(score=92, why="explicit")
        check("a legacy opt-out cannot disable screening", adult.check({"creator": st_off["id"]}, {}, clipf, 6)["flag"])
check("nonsense in the setting is not saved", creators._clean({"adult_check": "maybe", "adult_level": 7}),
      {"adult_check": "hold", "adult_level": 50})

r = ann.post("/api/posts", json={"job": jid, "clip": "c1", "accounts": ["x"]}, headers=O)
check("publishing a clip marked 18+ by hand is refused, saying why", (r.status_code, "18+" in r.json().get("detail", "")), (409, True))
check("someone else can't clear another person's clip", eve.put(f"/api/jobs/{jid}/clips/c1/adult", json={"adult": False}, headers=O).status_code, 404)
check("a clip that isn't marked can't be 'cleared'", ann.put(f"/api/jobs/{jid}/clips/c2/adult", json={"adult": False}, headers=O).status_code, 400)
r = ann.put(f"/api/jobs/{jid}/clips/c1/adult", json={"adult": False}, headers=O)
check("the previous clearance endpoint refuses an override", r.status_code, 409)
r = ann.post("/api/posts", json={"job": jid, "clip": "c1", "accounts": ["x"]}, headers=O)
check("publishing is still blocked", r.status_code, 409)
ann.put(f"/api/jobs/{jid}/clips/c1/adult", json={"adult": True}, headers=O)
with ctx.as_user(ua):
    check("'Mark as 18+ again' puts the mark back", adult.flagged(jobs.get(jid)["clips"][0]), True)
check("the mark reaches the page with the clip", "adult" in ann.get(f"/api/jobs/{jid}").json()["clips"][0], True)

# auto-post: a marked clip is held back, never queued
held = []
real_hold = posting._hold
posting._hold = lambda job, clip, accs, why: held.append(why) or [1]
real_get = creators.get
from studio import plans  # noqa: E402
real_limits = plans.limits_for
plans.limits_for = lambda uid: dict(real_limits(uid), auto_publish=True)     # a plan that auto-posts
creators.get = lambda cid: dict(real_get(cid) or {}, autopost=True, accounts=["acc1"], post_min_score=0)
with ctx.as_user(ua):
    j = jobs.get(jid)
    posting.on_clip_ready(j, j["clips"][0])
check("auto-post holds a clip marked 18+ back, with the reason", bool(held) and held[0].startswith("Held back: looks 18+"), True)
posting._hold, creators.get, plans.limits_for = real_hold, real_get, real_limits

# The worker is the last gate for every account. Exercises live ffmpeg with fake model verdicts.
if have_ff:
    from unittest.mock import patch
    original = clipf.read_bytes()
    review_clip = {"id": "review"}
    answer.update(score=5, why="ordinary footage")
    with patch.object(jobs, "save"), adult.checked_upload(job, review_clip, clipf) as verified:
        clipf.write_bytes(b"edited during upload")
        check("platform gets the exact reviewed snapshot", (verified.read_bytes(), verified.name != clipf.name), (original, True))
    check("the temporary signed-link target is removed", verified.exists(), False)
    try:
        with adult.checked_upload(job, review_clip, clipf):
            raise AssertionError("an old review released different bytes")
    except adult.Held:
        check("unreadable replacement is held", True)
    clipf.write_bytes(original)
    verdicts = iter([{"score": 1, "why": ""}, {"score": 94, "why": "explicit"}])
    longfile = work / "long.mp4"
    subprocess.run(["ffmpeg","-y","-v","error","-stream_loop","1","-i",str(clipf),"-c","copy",str(longfile)],check=True)
    with patch.object(brain, "ask_ai", side_effect=lambda *a, **kw: (next(verdicts), "m", 0)), patch.object(jobs,"save"):
        try:
            with adult.checked_upload(job, {}, longfile):
                raise AssertionError("a flagged late batch was uploaded")
        except adult.Held as e:
            check("a late flagged scene blocks the whole upload", str(e), adult.REFUSED)
    for verdict in ({}, {"score":float("nan"), "why":""}, {"score":False, "why":""}):
        with patch.object(brain, "ask_ai", return_value=(verdict,"m",0)):
            check("a malformed verdict holds the upload", bool(adult._verdict([JPG]).get("skipped")))
    with patch.object(posting.accounts, "get", return_value={"platform":"youtube"}), patch.object(jobs, "get", return_value={
            "clips":[dict(id="c", status="done", file="c1.mp4", adult=mk(True, True)["adult"])], "dir":str(work), "creator":""}), \
            patch.object(posting, "_save"), patch.object(posting,"_mirror"), patch.object(posting.accounts,"youtube_upload") as send:
        row = dict(job="j", clip="c", account="a", user="u", status="posting")
        posting._post(row)
        check("a scheduled or retried flagged clip cannot reach the adapter", (row["status"],send.called), ("held", False))

# The same private clip can be kept with sound while its social upload contains only silence.
if have_ff:
    from studio import live_rights
    from unittest.mock import patch
    folder = work / "rights"
    (folder / "clips").mkdir(parents=True)
    source = folder / "clips" / "test.mp4"
    subprocess.run(["ffmpeg","-y","-v","error","-i",str(clipf),"-f","lavfi","-i","sine=frequency=440",
                    "-t","3","-c:v","copy","-ac","2","-c:a","aac",str(source)], check=True)
    job_live = {"kind":"live","dir":str(folder)}
    item = {"file":source.name,"status":"done","version":2}
    original = source.read_bytes()
    with patch.object(jobs,"save"), patch.object(adult,"_screen_video",return_value={"score":0,"flag":False,"why":""}):
        with adult.checked_upload(job_live,item,source):
            check("a livestream clip can publish after visual screening without a separate rights review", True)
    for bad in ({"footage":False,"audio":"mute","version":2},{"footage":True,"audio":"mute","version":1}):
        try:
            live_rights.confirm(job_live,item,bad)
            raise AssertionError("invalid rights confirmation")
        except live_rights.Refused:
            pass
    with patch.object(jobs,"save"), patch.object(adult,"_screen_video",return_value={"score":0,"flag":False,"why":""}):
        for mode in ("licensed","mute"):
            live_rights.confirm(job_live,item,{"footage":True,"audio":mode,"version":2})
            with adult.checked_upload(job_live,item,source) as upload:
                pcm = subprocess.check_output(["ffmpeg","-v","error","-i",str(upload),"-map","0:a:0","-f","s16le","-"])
                check(mode + " audio in actual posting copy", (bool(pcm), bool(any(pcm))), (True, mode=="licensed"))
        ranges = [{"cutIn":1.35,"cutOut":1.85},{"cutIn":1.0,"cutOut":1.5},{"cutIn":2.3,"cutOut":2.65}]
        for invalid in ([], [{"cutIn":True,"cutOut":2}], [{"cutIn":2.9,"cutOut":4.1}], [{"cutIn":2,"cutOut":2}]):
            try:
                live_rights.confirm(job_live,item,{"footage":True,"audio":"ranges","version":2,"ranges":invalid})
                raise AssertionError("invalid audio range accepted")
            except live_rights.Refused:
                pass
        review = live_rights.confirm(job_live,item,{"footage":True,"audio":"ranges","version":2,"ranges":ranges})
        check("overlapping sections merge on the clip timeline", review["ranges"],
              [{"cutIn":1.0,"cutOut":1.85},{"cutIn":2.3,"cutOut":2.65}])
        with adult.checked_upload(job_live,item,source) as upload:
            from array import array
            pcm = array("h",subprocess.check_output(["ffmpeg","-v","error","-i",str(upload),
                        "-map","0:a:0","-ac","2","-ar","48000","-f","s16le","-"]))
            def peak(start, end):
                return max(abs(x) for x in pcm[round(start*96000):round(end*96000)])
            check("both channels have silence through the exact marked sections", (peak(1,1.85),peak(2.3,2.65)), (0,0))
            check("sound before, between and after marked sections is preserved", min(peak(.2,.8),peak(2,2.2),peak(2.8,2.9)) > 100)
        check("private copy retains original audio", source.read_bytes()==original)
        source.write_bytes(clipf.read_bytes())
        try:
            with adult.checked_upload(job_live,item,source):
                raise AssertionError("new cut released on earlier permission")
        except adult.Held:
            check("changing live clip bytes invalidates the review", True)

ai.ready, credits.out = ai_ready, credits_out
shutil.rmtree(work, ignore_errors=True)
print("ALL PASSED" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
