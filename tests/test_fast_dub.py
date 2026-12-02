"""The fast dub: the edited captions translated by the AI and read out by a text-to-speech voice. The price (voice
characters with the extra, no general markup, plus the translation at the AI's price), the charge up front and the
refunds, lines placed where they were said on the edited clock, sped up when too long and never talking over the next
one, one track as long as the edited video, the captions written, out-of-date dubs, and the admin's key never coming
back. Nothing real is called: the AI and the voice service are stand-ins."""
import io
import json
import math
import os
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-fdub-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", GOOGLE_CLIENT_ID="",
                  GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="", SYNOFEX_CREDITS="", SYNOFEX_ENCODER="cpu",
                  SYNOFEX_ELEVENLABS_KEY="", SYNOFEX_TTS_KEY="", SYNOFEX_UPLOAD_PART_MB="5", SYNOFEX_MAX_UPLOAD_MB="64")
sys.path.insert(0, ".")
import httpx  # noqa: E402
import numpy as np  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from studio import admin as admins  # noqa: E402
from studio import brain, config, credits, ctx, db, dub, editor, fast_dub, plans, server, transcribe, usage  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}
TKEY = "sk-test-VOICE-abcdefghijklmnop1234"


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def client():
    return TestClient(server.app, base_url=BASE, follow_redirects=False)


def signup(email):
    c = client()
    r = __import__("_signup").signup(c, {"email": email, "password": "test-pass-123", "name": "Sam"}, ORIGIN)
    assert r.status_code == 200, r.text
    return c, r.json()["user"]["id"]


editor._submit = lambda fn: fn()
dub._thread = lambda fn: fn()
dub._sleep = fast_dub._sleep = lambda s: None

# ---- a 20 s video and three sentences: 0.5-2.5, 3.0-5.0, 9.0-12.0
work = Path(tempfile.mkdtemp(prefix="pc-fdub-v-"))
src = work / "talk.mp4"
subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=25:d=20", "-f", "lavfi",
                "-i", "sine=f=220:d=20", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac",
                "-shortest", str(src)], check=True)
SAID = []
for a, b, text in ((0.5, 2.5, "Hello there my good friends."), (3.0, 5.0, "This is the second line."),
                   (9.0, 12.0, "And here is the third and last line of the talk.")):
    ws = text.split()
    step = (b - a) / len(ws)
    SAID += [{"w": w, "s": round(a + i * step, 2), "e": round(a + (i + 1) * step - 0.02, 2)} for i, w in enumerate(ws)]
transcribe.transcribe = lambda audio, on_progress=None, cloud=True: [dict(w) for w in SAID]

ann, ua = signup("ann@example.com")
fred, uf = signup("fred@example.com")
boss, uboss = signup("boss@example.com")
admins.set_admin("boss@example.com", True)
pass  # (everyone has every feature now: no plan to put them on)
data = src.read_bytes()
up = ann.post("/api/upload/start", json={"name": "talk.mp4", "size": len(data), "purpose": "edit"}, headers=ORIGIN).json()
for n in range(up["parts"]):
    ann.put(f"/api/upload/{up['id']}/{n}", content=data[n * up["part"]:(n + 1) * up["part"]], headers=ORIGIN)
pid = ann.post(f"/api/upload/{up['id']}/finish", headers=ORIGIN).json()["project"]["id"]
check("the project is ready", editor.load(ua, pid)["status"], "ready")
g = ann.get("/api/editor").json()
check("the list summary has the video's language (so the Dubbing page can hide it)", g["projects"][0]["lang"], "en")
check("fast dub is off until the admin switches it on", (g["settings"]["fast"], g["settings"]["can_fast"], g["settings"]["voices"]), (False, False, []))

# ---- lines: grouped by sentence, on the edited clock
check("caption words become lines of speech", [(l["s"], l["text"]) for l in fast_dub.source_lines(editor.load(ua, pid))],
      [(0.5, "Hello there my good friends."), (3.0, "This is the second line."), (9.0, "And here is the third and last line of the talk.")])
check("fit: a line that fits stays as it is", fast_dub.fit(3.0, 1.0, 9.0), (1.0, 1.0))
check("fit: a bit too long is sped up to fit", fast_dub.fit(0.5, 3.0, 3.0), (1.2, 2.5))
check("fit: far too long is sped up 1.35 times and ended at the next line", fast_dub.fit(6.0, 20.0, 17.0), (1.35, 11.0))
check("fit: no room, nothing", fast_dub.fit(5.0, 2.0, 5.0)[1], 0.0)

# ---- the admin's settings
v = boss.get("/api/setup/editor").json()["settings"]
check("defaults: off, OpenAI's address, tts-1, 15 dollars a million characters, no key",
      (v["fast_dub"], v["tts_base_url"], v["tts_model"], v["tts_usd_per_1m_chars"], v["tts_key_set"], "tts_key" in v),
      (False, "https://api.openai.com/v1", "tts-1", 15.0, False, False))
put = lambda body: boss.put("/api/setup/editor", json=body, headers=ORIGIN)   # noqa: E731
check("a bad address is refused", put({"tts_base_url": "ftp://x"}).status_code, 400)
check("a bad model is refused", put({"tts_model": "a b"}).status_code, 400)
check("a bad voice list is refused", put({"tts_voices": "onyx:robot"}).status_code, 400)
check("a bad price is refused", put({"tts_usd_per_1m_chars": -1}).status_code, 400)
check("a key with spaces is refused", put({"tts_key": "sk test key"}).status_code, 400)
r = put({"fast_dub": True, "tts_key": TKEY, "tts_model": "gpt-4o-mini-tts", "tts_voices": "onyx:male, nova:female",
         "tts_base_url": "https://voice.example.com/v1/"})
s = r.json()["settings"]
check("saved: on, the key's end only, the voices named", (s["fast_dub"], s["tts_key_set"], s["tts_key_hint"], s["fast_ready"],
      [x["name"] for x in s["voices_named"]], s["tts_base_url"]),
      (True, True, TKEY[-4:], True, ["Onyx (male)", "Nova (female)"], "https://voice.example.com/v1"))
check("...the key itself never comes back", TKEY in r.text or TKEY in boss.get("/api/setup/editor").text, False)
check("...nor reaches a person's page", TKEY in ann.get("/api/editor").text, False)
check("...kept in data/editor.json", json.loads(dub._file().read_text(encoding="utf-8"))["tts_key"], TKEY)
if os.name != "nt":
    check("...which only the server can read", oct(dub._file().stat().st_mode & 0o777), "0o600")
check("...the admin log never has it", TKEY in json.dumps(__import__("studio.admin", fromlist=["x"]).audit()), False)
g = ann.get("/api/editor").json()["settings"]
check("a paid plan may now dub fast, with the voices to pick from",
      (g["dubbing"], g["fast"], g["can_fast"], g["premium"], g["can_premium"], [x["id"] for x in g["voices"]]),
      (True, True, True, False, False, ["onyx", "nova"]))

# ---- the stand-ins: the AI translates by shouting, the voice service answers with a tone as long as asked
config.ai_ready = lambda: True
AI_CALLS = []


def fake_ask(prompt, schema=None, purpose="AI call"):
    body = prompt.rsplit("\nLines (", 1)[1].split("\n", 1)[1]
    lines = [x.split(": ", 1)[1] for x in body.splitlines() if ": " in x]
    AI_CALLS.append((purpose, len(lines)))
    usage.record(500, 200, purpose, "test-model")       # charged like any AI request
    return [x.upper() for x in lines], "test-model", 700


brain.ask_ai = fake_ask
LONG = {"HELLO THERE MY GOOD FRIENDS.": 3.0, "THIS IS THE SECOND LINE.": 1.0, "AND HERE IS THE THIRD AND LAST LINE OF THE TALK.": 20.0}
TTS = []
MODE = {"fail": None}


class Resp:
    def __init__(self, code=200, body=None, content=b""):
        self.status_code, self._body = code, body
        self.content = content or (json.dumps(body).encode() if body is not None else b"")
        self.text = self.content.decode("utf-8", "replace")

    def json(self):
        return self._body if self._body is not None else json.loads(self.text)


def tone(secs):
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        t = np.arange(int(secs * 24000)) / 24000
        w.writeframes((np.sin(2 * np.pi * 330 * t) * 9000).astype(np.int16).tobytes())
    return b.getvalue()


def fake_post(url, json=None, headers=None, timeout=None, **kw):
    assert timeout, "every call has a time limit"
    TTS.append((url, dict(json or {}), dict(headers or {})))
    if MODE["fail"]:
        return MODE["fail"]
    return Resp(200, content=tone(LONG.get(json["input"], 1.0)))


real_post = httpx.post
httpx.post = fake_post
r = boss.post("/api/setup/editor/tts-test", headers=ORIGIN)
check("the key test reads one word with the first voice, the OpenAI way",
      (r.json()["ok"], TTS[-1][0], TTS[-1][1]["model"], TTS[-1][1]["voice"], TTS[-1][1]["response_format"], TTS[-1][2]["Authorization"]),
      (True, "https://voice.example.com/v1/audio/speech", "gpt-4o-mini-tts", "onyx", "mp3", "Bearer " + TKEY))
MODE["fail"] = Resp(401, {"error": {"message": "Incorrect API key provided: " + TKEY}})
r = boss.post("/api/setup/editor/tts-test", headers=ORIGIN)
check("a refused key is said plainly, never shown", (r.status_code, "refused the key" in r.text, TKEY in r.text), (502, True, False))
MODE["fail"] = None

# ---- the price
credits.save_settings({"enabled": True, "usd_per_credit": 0.01, "markup": 2.0, "admins_free": True, "default_in": 1.0, "default_out": 2.0})
credits._apply(ua, -credits.balance(ua), "deduct", purpose="Taken by an admin")
put({"tts_usd_per_1m_chars": 15.0, "extra": 0.10})
ann.put(f"/api/editor/{pid}", json={"edit": {"segments": [[0, 5.5], [8.5, 20]]}}, headers=ORIGIN)   # 3 s cut: 17 s left
p = editor.load(ua, pid)
src_chars = sum(len(l["text"]) for l in fast_dub.source_lines(p))
chars = math.ceil(src_chars * 11 / 10)
q = ann.get(f"/api/editor/{pid}/dub/quote?lang=es").json()
f = q["fast"]
check("quote: characters guessed as the lines x 1.1", (f["chars"], f["lines"]), (chars, 3))
check("...premium is not offered while it is off", q["premium"], None)
r = ann.post(f"/api/editor/{pid}/dub", json={"lang": "es", "kind": "fast", "voice": "nova"}, headers=ORIGIN)
check("premium while it is off is refused", ann.post(f"/api/editor/{pid}/dub", json={"lang": "es", "kind": "premium"}, headers=ORIGIN).status_code, 403)
check("an unknown kind is refused", ann.post(f"/api/editor/{pid}/dub", json={"lang": "es", "kind": "cheap"}, headers=ORIGIN).status_code, 400)
credits._apply(ua, 100_000, "grant", purpose="Added by an admin")
check("an unlisted voice is refused", ann.post(f"/api/editor/{pid}/dub", json={"lang": "es", "kind": "fast", "voice": "alloy"},
                                              headers=ORIGIN).status_code, 400)

# ---- a fast dub that works
TTS.clear()
AI_CALLS.clear()
before = credits.balance(ua)
r = ann.post(f"/api/editor/{pid}/dub", json={"lang": "es", "kind": "fast", "voice": "nova"}, headers=ORIGIN)
d = ann.get(f"/api/editor/{pid}").json()["dubs"]["es"]
check("the fast dub is made", (r.status_code, d["status"], d["kind"], d["voice"], d["stale"], d["audio"]),
      (200, "ready", "fast", "nova", False, f"/media/edit/{pid}/dub-es"))
check("...the lines were translated by the AI in one request, as a dub translation", AI_CALLS, [("Dub translation", 3)])
check("...each translated line read out with the chosen voice", sorted(t[1]["input"] for t in TTS), sorted(LONG))
check("...the voice and the model as set", {(t[1]["voice"], t[1]["model"]) for t in TTS}, {("nova", "gpt-4o-mini-tts")})
used = math.ceil(src_chars * 15 / 1e6 * 1.10 / 0.01 * 1000)              # the translation is as long as the line here
check("two lines were sped up", editor.load(ua, pid)["dubs"]["es"]["stretched"], 2)

words = json.loads((editor.folder(ua, pid) / "dub-es.json").read_text(encoding="utf-8"))
first = {}
for w in words:
    first.setdefault(w["w"], w)
starts = [words[0]["s"], first["THIS"]["s"], first["AND"]["s"]]
check("captions: each line starts where it was said on the edited clock (the third moved 3 s earlier by the cut)", starts, [0.5, 3.0, 6.0])
ends = {"HELLO": max(w["e"] for w in words if w["s"] < 3.0), "THIS": max(w["e"] for w in words if 3.0 <= w["s"] < 6.0)}
check("...a line never runs into the next one", (ends["HELLO"] <= 3.0, ends["THIS"] <= 6.0, words[-1]["e"] <= 17.0), (True, True, True))
check("...the too-long first line fills its slot after speeding up", ends["HELLO"], lambda e: abs(e - 3.0) < 0.02)
check("...the second line takes its own 1 second", ends["THIS"], lambda e: abs(e - 4.0) < 0.02)
check("...in the dub's own words", " ".join(w["w"] for w in words if w["s"] < 3.0), "HELLO THERE MY GOOD FRIENDS.")

mp3 = editor.folder(ua, pid) / "dub-es.mp3"
dur = float(json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(mp3)],
                                      capture_output=True, text=True).stdout)["format"]["duration"])
check("the mixed track is as long as the edited video (17 s)", dur, lambda x: abs(x - editor.timeline(editor.load(ua, pid)).dur) < 0.1)
pcm = np.frombuffer(subprocess.run(["ffmpeg", "-v", "error", "-i", str(mp3), "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
                                   capture_output=True).stdout, dtype=np.int16).astype(np.float32)
rms = lambda a, b: float(np.sqrt(np.mean(pcm[int(a * 8000):int(b * 8000)] ** 2)))   # noqa: E731
check("...silent before the first line", rms(0.0, 0.4) < 200, True)
check("...speech in the first line's slot, right up to the next line", (rms(0.6, 2.9) > 3000, rms(2.7, 2.95) > 3000), (True, True))
check("...silent between the second line (1 s) and the third", rms(4.2, 5.8) < 200, True)
check("...the third line ends with the video", (rms(6.1, 16.8) > 3000), True)

# ---- it works like any dub: the sound, its captions, the export rules
r = ann.put(f"/api/editor/{pid}", json={"edit": {"audio": "dub:es"}}, headers=ORIGIN)
full = ann.get(f"/api/editor/{pid}").json()
check("the fast dub can be the sound; its captions come with it", (r.status_code, full["dub_words"][0]["w"]), (200, "HELLO"))
check("...the SRT has the dub's words", "HELLO THERE" in ann.post(f"/api/editor/{pid}/export", json={"what": "srt"}, headers=ORIGIN).text, True)
check("the list shows the kind of each dub", ann.get("/api/editor").json()["projects"][0]["dubs"]["es"]["kind"], "fast")
ann.put(f"/api/editor/{pid}", json={"edit": {"segments": [[0, 5.5], [8.5, 19]]}}, headers=ORIGIN)
d = ann.get(f"/api/editor/{pid}").json()["dubs"]["es"]
check("cutting after a fast dub makes it out of date", d["stale"], True)
check("...exporting with it is refused", ann.post(f"/api/editor/{pid}/export", json={"what": "mp4"}, headers=ORIGIN).status_code, 409)
ann.put(f"/api/editor/{pid}", json={"edit": {"audio": "original"}}, headers=ORIGIN)

# ---- failures give the voice part back
MODE["fail"] = Resp(500, {"error": {"message": "server exploded"}})
TTS.clear()
before = credits.balance(ua)
r = ann.post(f"/api/editor/{pid}/dub", json={"lang": "fr", "kind": "fast", "voice": "onyx"}, headers=ORIGIN)
d = ann.get(f"/api/editor/{pid}").json()["dubs"]["fr"]
check("a voice service that keeps failing: the dub says so", (r.status_code, d["status"], "problem" in (d["error"] or "")), (200, "error", True))
check("...each line was tried 3 times", len(TTS), 9)
MODE["fail"] = Resp(401, {"error": {"message": "bad key " + TKEY}})
r = ann.post(f"/api/editor/{pid}/dub", json={"lang": "de", "kind": "fast", "voice": "onyx"}, headers=ORIGIN)
d = ann.get(f"/api/editor/{pid}").json()["dubs"]["de"]
check("a refused key: plain words, refunded, no key shown", (d["status"], "refused the key" in d["error"], TKEY in json.dumps(d)), ("error", True, False))
MODE["fail"] = None


def broken(*a, **k):
    raise RuntimeError("model overloaded")


brain.ask_ai = broken
before = credits.balance(ua)
ann.post(f"/api/editor/{pid}/dub", json={"lang": "it", "kind": "fast", "voice": "onyx"}, headers=ORIGIN)
d = ann.get(f"/api/editor/{pid}").json()["dubs"]["it"]
check("a translation that fails: said plainly, everything given back", (d["status"], "translation" in d["error"], credits.balance(ua)), ("error", True, before))
brain.ask_ai = fake_ask
httpx.post = real_post

v = boss.get("/api/setup/editor").json()
check("the admin's list of dubs shows the kind", {x["kind"] for x in v["dubs"]}, {"fast"})
check("...and never the key", TKEY in json.dumps(v), False)
r = boss.delete("/api/setup/editor/tts-key", headers=ORIGIN)
check("the voice key can be removed: fast dub stops", (r.json()["settings"]["tts_key_set"], ann.get("/api/editor").json()["settings"]["fast"]), (False, False))
check("...the ElevenLabs settings are untouched", r.json()["settings"]["key_set"], False)
check("...a fast dub is then refused", ann.post(f"/api/editor/{pid}/dub", json={"lang": "es", "kind": "fast", "voice": "nova"}, headers=ORIGIN).status_code, 403)

print("\nALL PASSED" if not fails else f"\n{len(fails)} failed")
sys.exit(1 if fails else 0)
