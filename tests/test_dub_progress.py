"""Dubs that show how far along they are: the steps move on as the work does, the bar is guessed from the time
ElevenLabs said it needs and never passes 95% before the end, the fast dub counts its lines, and a failed dub shows
its plain reason and a fix to its owner only. ElevenLabs and the voice service are stand-ins: nothing outside this
machine is called."""
import os
import sys
import tempfile
import time

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-dubprog-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", GOOGLE_CLIENT_ID="",
                  GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="", SYNOFEX_TTS_KEY="", SYNOFEX_WORKERS="inline",
                  SYNOFEX_ELEVENLABS_KEY="serverElevenKey0123456789abcdefXYZ", SYNOFEX_TRUST_PROXY="1")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import db, dub, editor, fast_dub, health, server  # noqa: E402

db.init()
health._bell = lambda *a, **k: None
fails = []
BASE = "http://127.0.0.1:8765"
O = {"Origin": BASE}


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def signup(email, ip):
    c = TestClient(server.app, base_url=BASE, follow_redirects=False, headers={"X-Forwarded-For": ip})
    r = __import__("_signup").signup(c, {"email": email, "password": "test-pass-123", "name": "Sam"}, O)
    assert r.status_code == 200, r.text
    return c, r.json()["user"]["id"]


ann, ua = signup("ann@example.com", "10.0.0.1")
bob, ub = signup("bob@example.com", "10.0.0.2")

# ================================================================ the numbers, worked out from the record
T = 1_000_000.0
q = dub.progress({"status": "queued", "kind": "premium", "t": T}, now=T + 5)
check("a waiting dub: the first step, nothing done", (q["step"], q["index"], q["p"], q["left"]), ("queued", 0, 0.0, None))
check("...the premium steps, in plain words", [s["label"] for s in q["steps"]],
      ["Waiting its turn", "Preparing the audio", "Translating your words", "Sending to ElevenLabs", "Voicing in your voice",
       "Downloading", "Matching the captions to the voice"])
d = {"status": "dubbing", "kind": "premium", "t": T, "started_at": T, "step": "dubbing", "step_at": T + 20, "sent_at": T + 20, "expected_sec": 100}
a, b = dub.progress(d, now=T + 70), dub.progress(d, now=T + 95)
check("while ElevenLabs works, the bar follows the time it said it needs", (a["p"], a["left"], a["elapsed"]), (0.525, 65, 70))
check("...and moves on", b["p"] > a["p"] and b["left"] < a["left"], True)
check("...with a rate to move smoothly between looks", a["rate"], lambda r: abs(r - 0.0075) < 1e-6)
late = dub.progress(d, now=T + 20 + 5000)
check("longer than it said: never past 95%, no time promised", (late["p"] <= 0.95, late["left"], late["rate"]), (True, None, 0.0))
check("no estimate from ElevenLabs: still under 95% after hours", dub.progress(dict(d, expected_sec=0), now=T + 9000)["p"], lambda p: 0.15 < p <= 0.95)
check("each step is further than the one before", [dub.progress(dict(d, step=s), now=T + 21)["p"] for s in ("preparing", "sending", "dubbing", "downloading", "finishing")],
      lambda ps: ps == sorted(ps) and max(ps) <= 0.95)
check("done: the whole bar", dub.progress(dict(d, status="ready", done=T + 200), now=T + 300)["p"], 1.0)
f = {"status": "dubbing", "kind": "fast", "t": T, "started_at": T, "step": "voicing", "step_at": T + 10, "voiced": 5, "lines_total": 10}
fp = dub.progress(f, now=T + 30)
check("fast dub: the lines read so far move the bar", (fp["p"], fp["left"]), (0.55, 30))
check("...its own steps", [s["key"] for s in fp["steps"]], ["queued", "translating", "voicing", "mixing"])
check("an older record with no step is still placed", dub.progress({"status": "dubbing", "kind": "premium", "t": T, "provider_id": "x"}, now=T)["step"], "dubbing")

# ================================================================ the steps move on as a real premium dub goes
p = editor.create(ua, {"type": "url", "url": "https://youtu.be/x", "name": "x"})
pid = p["id"]
editor.update(ua, pid, lambda x: (x.update(status="ready", duration=30.0, file="source.mp4"), x["edit"].update(segments=[[0.0, 30.0]])))
p = editor.load(ua, pid)
SIG = dub.segments_sig(p["edit"]["segments"], p["edit"]["speed"])


def queue_dub(lang, kind="premium"):
    editor.update(ua, pid, lambda x: x.setdefault("dubs", {}).__setitem__(lang, {
        "status": "queued", "kind": kind, "milli": 0, "hold": "", "t": time.time(), "segments_sig": SIG, "step": "queued",
        "step_at": time.time(), "provider_id": "", "own": False}))


seen = {}
real = {k: getattr(dub, k) for k in ("_start", "_wait", "_download", "_captions", "_forget_remote", "_thread")}
real_audio = editor.edited_audio


def fake_audio(pp, out):
    seen["preparing"] = editor.load(ua, pid)["dubs"]["es"].get("step")
    out.write_bytes(b"x" * 500)


def fake_start(src, lang, key):
    seen["sending"] = editor.load(ua, pid)["dubs"][lang].get("step")
    dub._expected["elev-1"] = 120.0
    return "elev-1"


def fake_wait(did, key, since=None):
    d = editor.load(ua, pid)["dubs"]["es"]
    seen["dubbing"] = (d.get("step"), d.get("expected_sec"))
    seen["live"] = ann.get(f"/api/editor/{pid}").json()["dubs"]["es"]["live"]


def fake_download(did, lang, key, out):
    seen["downloading"] = editor.load(ua, pid)["dubs"][lang].get("step")
    out.write_bytes(b"y" * 500)


editor.edited_audio = fake_audio
dub._start, dub._wait, dub._download, dub._captions = fake_start, fake_wait, fake_download, lambda did, lang, key: []
dub._forget_remote, dub._thread = (lambda did, key: None), (lambda fn: fn())
queue_dub("es")
dub._make_audio(ua, pid, "es")
check("the steps go in order: preparing, sending, dubbing, downloading",
      (seen.get("preparing"), seen.get("sending"), seen.get("dubbing"), seen.get("downloading")),
      ("preparing", "sending", ("dubbing", 120.0), "downloading"))
check("...the page sees the step, the time ElevenLabs expects and a bar under 95%",
      (seen["live"]["step"], seen["live"]["p"] <= 0.95, seen["live"]["left"] is not None), ("dubbing", True, True))
d = editor.load(ua, pid)["dubs"]["es"]
check("...and it ends done, the whole bar", (d["status"], d["step"], dub.progress(d)["p"]), ("ready", "done", 1.0))

# ================================================================ a failure: the plain reason and a fix, to the owner only
MSG = "The API key you used is missing the permission dubbing_write to execute this operation."


def fail_wait(did, key, since=None):
    raise dub.Refused("ElevenLabs accepted the key but it is missing a permission: " + MSG, 502)


dub._wait = fail_wait
queue_dub("fr")
seen.clear()
real_fake_audio = fake_audio
editor.edited_audio = lambda pp, out: out.write_bytes(b"x" * 500)
dub._make_audio(ua, pid, "fr")
mine = ann.get(f"/api/editor/{pid}").json()["dubs"]["fr"]
check("a failed dub says why in the words ElevenLabs used", (mine["status"], "dubbing_write" in (mine["error"] or "")), ("error", True))
check("...with a short fix (where to fix the key)", mine["fix"], lambda f: "Settings, Dubbing" in f)
check("...and stays on the step where it stopped", (mine["live"]["step"], mine["live"]["rate"], mine["live"]["left"]), ("dubbing", 0.0, None))
row = [x for x in ann.get("/api/editor").json()["projects"] if x["id"] == pid][0]["dubs"]["fr"]
check("the Dubbing page's list carries the reason and the fix too", bool(row["error"] and row["fix"] and row["live"]), True)
check("another person cannot see it", bob.get(f"/api/editor/{pid}").status_code, 404)
check("...nor its status", bob.get(f"/api/editor/{pid}/status").status_code, 404)
check("...nor find it in their list", [x["id"] for x in bob.get("/api/editor").json()["projects"]], [])
check("the money key never goes to the page", "hold" in mine or "milli" in mine, False)
check("an own-key failure points to Integrations", dub.fix_for({"status": "error", "error": "Your ElevenLabs account has run out of credit.", "own": True}),
      lambda f: "your account" in f)
for k, v in real.items():
    setattr(dub, k, v)
editor.edited_audio = real_audio

# ================================================================ the fast dub counts its lines
LINES = [{"s": i * 1.0, "e": i * 1.0 + 0.8, "text": f"line {i}"} for i in range(6)]
editor.update(ua, pid, lambda x: x.setdefault("dubs", {}).__setitem__("de", {
    "status": "queued", "kind": "fast", "milli": 0, "hold": "", "t": time.time(), "segments_sig": SIG, "voice": "onyx",
    "step": "queued", "step_at": time.time(), "own_tts": False}))
sig = dub.freeze(ua, pid, "de", editor.load(ua, pid), {"lines": LINES, "dur": 7.0})
dub._set(ua, pid, "de", paid_sig=sig)
steps = []
real_tr, real_vl = fast_dub._translated, fast_dub._voice_line
fast_dub._translated = lambda pp, lines, lang: steps.append(editor.load(ua, pid)["dubs"]["de"].get("step")) or [l["text"] for l in lines]


def fake_line(i, lines, texts, voice, st, track, dur):
    if i == 0:
        steps.append(editor.load(ua, pid)["dubs"]["de"].get("step"))
        steps.append(editor.load(ua, pid)["dubs"]["de"].get("lines_total"))
    return {"i": i, "chars": len(texts[i]), "at": lines[i]["s"], "len": 0.5, "tempo": 1.0}


fast_dub._voice_line = fake_line
fast_dub._run(ua, pid, "de")
fast_dub._translated, fast_dub._voice_line = real_tr, real_vl
d = editor.load(ua, pid)["dubs"]["de"]
check("fast dub: translating, then voicing the 6 lines", steps, ["translating", "voicing", 6])
check("...ends done with every line counted", (d["status"], d["step"], d.get("voiced")), ("ready", "done", 6))
t = fast_dub._Ticker(ua, pid, "de")
dub._set(ua, pid, "de", voiced=0)
for _ in range(5):
    t({})
check("the line counter writes at most every 2 seconds", editor.load(ua, pid)["dubs"]["de"]["voiced"], 1)

# ================================================================ a video added from a link (the Dubbing page)
check("links a project may start from", [editor.link_kind(u) for u in (
    "https://www.youtube.com/watch?v=x", "https://www.tiktok.com/@a/video/1", "https://www.instagram.com/reel/x/",
    "https://cdn.example.com/v/clip.mp4?sig=1", "http://cdn.example.com/clip.mp4", "https://example.com/page",
    "https://user:pw@cdn.example.com/a.mp4", "file:///etc/passwd")],
      ["site", "site", "site", "direct", "", "", "", ""])
r = ann.post("/api/editor", json={"url": "https://example.com/page"}, headers=O)
check("a web page that is not a video is refused, in plain words", (r.status_code, "TikTok" in r.json().get("detail", "")), (400, True))
d0 = editor.folder(ua, pid)
for u in ("https://127.0.0.1/a.mp4", "https://localhost/a.mp4", "https://10.0.0.5/a.mp4"):
    try:
        editor.fetch_direct(u, d0)
        got = "fetched"
    except RuntimeError as e:
        got = str(e)
    check(f"a direct link to a machine inside the network is never fetched ({u})", "public" in got, True)

print("\n%d failed" % len(fails) if fails else "\nALL PASSED")
sys.exit(1 if fails else 0)
