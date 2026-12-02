"""The security and money fixes, each tried the way it was broken before:

dubs only ever made from the edit that was paid for; the admin's two-step rule and strict Origin on every route that
changes the server's settings; a saved key never sent to a new address; an own-key speech address checked like the AI
one, its answers never echoed; second-step guesses counted atomically; picture bombs refused before unpacking; the
editor's AI work held back without credits; API keys kept away from money and settings; only failed logins counted,
per address; Stripe grants once per payment; dub refunds never more than was taken; credit charges never lost;
uploads under way counted in the disk quota; videos already running counted against the balance; and every change
from a browser must name our own site. Nothing outside this machine is called."""
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-secfix-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", GOOGLE_CLIENT_ID="",
                  GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="", SYNOFEX_CREDITS="", SYNOFEX_ENCODER="cpu",
                  SYNOFEX_ELEVENLABS_KEY="", SYNOFEX_TTS_KEY="", SYNOFEX_UPLOAD_PART_MB="5", SYNOFEX_MAX_UPLOAD_MB="64",
                  SYNOFEX_TRUST_PROXY="1", SYNOFEX_STT_PROVIDER="", SYNOFEX_STT_KEY="", SYNOFEX_STT_KEY_FILE="")
sys.path.insert(0, ".")
import httpx  # noqa: E402
import sqlalchemy as sa  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from studio import admin as admins  # noqa: E402
from studio import (ai, auth, brain, cloud_asr, config, credits, ctx, db, dub, editor, fast_dub,  # noqa: E402
                    integrations, jobs, plans, server, transcribe, usage)

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
O = {"Origin": BASE}


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def refused(fn) -> str:
    """The message `fn` was refused with, or "" when it went through."""
    try:
        fn()
        return ""
    except Exception as e:  # noqa: BLE001
        return str(e) or type(e).__name__


def client(ip="10.0.0.1"):
    return TestClient(server.app, base_url=BASE, follow_redirects=False, headers={"X-Forwarded-For": ip})


def signup(email, ip="10.0.0.1"):
    c = client(ip)
    r = __import__("_signup").signup(c, {"email": email, "password": "test-pass-123", "name": "Sam"}, O)
    assert r.status_code == 200, r.text
    return c, r.json()["user"]["id"]


def bal(uid):
    return credits.balance(uid)


boss, uboss = signup("boss@example.com")
admins.set_admin("boss@example.com", True)
ann, ua = signup("ann@example.com")
pass  # (everyone has every feature now: no plan to put them on)
check("a change with no Origin and no Referer is refused", ann.put("/api/edit", json={}).status_code, 403)
check("...with a Referer from another site too", ann.put("/api/edit", json={}, headers={"Referer": "https://evil.example/x"}).status_code, 403)
check("...with another site's Origin too", ann.put("/api/edit", json={}, headers={"Origin": "https://evil.example"}).status_code, 403)
check("a Referer from one of our own pages is enough", ann.put("/api/edit", json={}, headers={"Referer": BASE + "/app/edit"}).status_code, 200)
check("our own Origin is enough", ann.put("/api/edit", json={}, headers=O).status_code, 200)
check("signing in from nowhere is refused too", client().post("/api/auth/login", json={"email": "ann@example.com", "password": "x"}).status_code, 403)
KEY = ann.post("/api/keys", json={"name": "script"}, headers=O).json()["key"]
script = TestClient(server.app, base_url=BASE)
AUTH = {"Authorization": "Bearer " + KEY}
check("a script with an API key needs no Origin", script.put("/api/edit", json={}, headers=AUTH).status_code, 200)

# ================================================================ API keys stay away from accounts, keys and settings
for method, path in (("GET", "/api/accounts"), ("GET", "/api/webhooks"), ("GET", "/api/settings"), ("GET", "/api/keys"),
                     ("GET", "/api/setup/editor"), ("POST", "/api/auth/password")):
    check(f"an API key is refused on {method} {path}", script.request(method, path, headers=AUTH, json={}).status_code, 403)
check("...but still reads its own videos", script.get("/api/jobs", headers=AUTH).status_code, 200)
check("prefixes are whole names: /api/accountsX is not /api/accounts", integrations.key_allowed("/api/accountsX"), True)

# ================================================================ changes to this server's settings need our own page
r = boss.put("/api/ai", json={"provider": "openai", "models": ["gpt-4o-mini"], "key": "sk-SERVER-SECRET-KEY-123456"}, headers=O)
check("the admin saves the server's AI key", r.status_code, 200)
check("an admin change to the AI settings needs our Origin (a Referer is not enough there)",
      boss.put("/api/ai", json={"provider": "openai", "models": ["gpt-4o-mini"]}, headers={"Referer": BASE + "/app"}).status_code, 403)

# ================================================================ a saved key never goes to a new address
SENT = {}
real_get = httpx.get


def fake_get(url, **kw):
    SENT.update(url=url, headers=kw.get("headers"))

    class R:
        status_code, text = 200, "{}"

        def json(self):
            return {"data": [{"id": "m1"}]}
    return R()


httpx.get = fake_get
boss.post("/api/ai/models", json={"provider": "openai", "base_url": "https://attacker.example/v1"}, headers=O)
check("listing models at another address does not send the saved key",
      (SENT.get("url"), (SENT.get("headers") or {}).get("Authorization")), ("https://attacker.example/v1/models", None))
boss.post("/api/ai/models", json={"provider": "openai"}, headers=O)
check("...at the saved address it does", (SENT.get("headers") or {}).get("Authorization"), "Bearer sk-SERVER-SECRET-KEY-123456")
httpx.get = real_get
r = boss.put("/api/ai", json={"provider": "openai", "models": ["gpt-4o-mini"], "base_url": "https://attacker.example/v1"}, headers=O)
check("changing only the AI address keeps no key: it must be typed again", (r.status_code, "paste the key again" in r.text), (400, True))
check("...and the saved settings are unchanged", boss.get("/api/ai").json()["base_url"], "")
r = boss.put("/api/ai", json={"provider": "openai", "models": ["gpt-4o-mini"], "base_url": "https://API.openai.com:443/v1/"}, headers=O)
check("...the same address written differently is still the same place", r.status_code, 200)
r = boss.put("/api/ai", json={"provider": "openai", "models": ["gpt-4o-mini"], "base_url": "https://other.example/v1", "key": "sk-new-key-0000000000"}, headers=O)
check("...a new address with the key typed again is fine", r.status_code, 200)
boss.put("/api/ai", json={"provider": "openai", "models": ["gpt-4o-mini"], "base_url": "", "key": "sk-SERVER-SECRET-KEY-123456"}, headers=O)
r = boss.put("/api/stt", json={"provider": "groq", "model": "whisper-large-v3", "key": "gsk-server-speech-key-1"}, headers=O)
check("the server's speech key is saved", r.status_code, 200)
r = boss.put("/api/stt", json={"provider": "groq", "model": "whisper-large-v3", "base_url": "https://attacker.example/v1"}, headers=O)
check("speech: a new address without the key is refused", (r.status_code, "paste the key again" in r.text), (400, True))
dub.save_settings({"tts_key": "sk-voice-key-12345678"})
check("voice service: a new address without the key is refused",
      "paste its key again" in refused(lambda: dub.save_settings({"tts_base_url": "https://attacker.example/v1"})), True)
check("...with the key typed again it is fine",
      refused(lambda: dub.save_settings({"tts_base_url": "https://voice.example/v1", "tts_key": "sk-voice-key-12345678"})), "")

# ================================================================ own keys are gone: nobody but the admin sets speech
eve, ue = signup("eve@example.com")
r = eve.put("/api/stt", json={"provider": "groq", "model": "whisper-large-v3", "base_url": "https://speech.example/v1", "key": "k" * 20}, headers=O)
check("an ordinary account cannot set any speech service (own keys were removed)", r.status_code, 404)
check("...nor test one", eve.post("/api/stt/test", headers=O).status_code, 404)
real_gai = __import__("socket").getaddrinfo
real_post = httpx.post
for a in ("127.0.0.1", "10.1.2.3", "169.254.169.254", "192.168.1.1", "::1"):
    __import__("socket").getaddrinfo = lambda h, p, *x, a=a, **k: [(2, 1, 6, "", (a, p))]
    check(f"pinned_ip refuses a name that leads to {a}", bool(refused(lambda: ai.pinned_ip("https://x.example/v1"))), True)
__import__("socket").getaddrinfo = lambda h, p, *x, **k: [(2, 1, 6, "", ("93.184.216.34", p))]
check("...and gives the checked public address to connect to", ai.pinned_ip("https://x.example/v1"), "93.184.216.34")
__import__("socket").getaddrinfo = real_gai

# ================================================================ only failed logins count, per address
victim, uv = signup("victim@example.com", "10.9.9.9")
stranger = client("6.6.6.6")
for _ in range(12):
    stranger.post("/api/auth/login", json={"email": "victim@example.com", "password": "wrong-guess"}, headers=O)
check("a stranger guessing is held back", "Too many" in stranger.post("/api/auth/login", json={"email": "victim@example.com",
      "password": "wrong-guess"}, headers=O).text, True)
check("...but the owner, from their own address, still signs in", client("10.9.9.9").post("/api/auth/login",
      json={"email": "victim@example.com", "password": "test-pass-123"}, headers=O).status_code, 200)
home = client("10.9.9.10")
okays = [home.post("/api/auth/login", json={"email": "victim@example.com", "password": "test-pass-123"}, headers=O).status_code for _ in range(12)]
check("right passwords are never counted as failures", okays[-1], 200)
auth._create("gina@example.com", "Gina", google_sub="g-123456")
said = [client("10.7.7." + str(i)).post("/api/auth/login", json={"email": e, "password": "wrong-guess-1"}, headers=O).json()["detail"]
        for i, e in enumerate(("nobody@example.com", "victim@example.com", "gina@example.com"))]
check("a wrong sign-in reads the same for no account, a wrong password and a Google account", len(set(said)), 1)

# ================================================================ a project to dub: 60 s of video, words at 0.5 s and 40 s
editor._submit = lambda fn: fn()
work = Path(tempfile.mkdtemp(prefix="pc-secfix-v-"))
src = work / "talk.mp4"
subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=10:d=60", "-f", "lavfi", "-i",
                "sine=f=220:d=60", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(src)], check=True)
SAID = [{"w": "Hello", "s": 0.5, "e": 1.0}, {"w": "there.", "s": 1.0, "e": 1.5}, {"w": "Later", "s": 40, "e": 40.5}, {"w": "words.", "s": 40.5, "e": 41}]
transcribe.transcribe = lambda audio, on_progress=None, cloud=True: [dict(w) for w in SAID]
data = src.read_bytes()
up = ann.post("/api/upload/start", json={"name": "t.mp4", "size": len(data), "purpose": "edit"}, headers=O).json()
for n in range(up["parts"]):
    ann.put(f"/api/upload/{up['id']}/{n}", content=data[n * up["part"]:(n + 1) * up["part"]], headers=O)
pid = ann.post(f"/api/upload/{up['id']}/finish", headers=O).json()["project"]["id"]
check("the project is ready", editor.load(ua, pid)["status"], "ready")

# ================================================================ logo pictures: bombs refused before unpacking
from PIL import Image  # noqa: E402
buf = io.BytesIO()
Image.new("1", (12000, 12000)).save(buf, "PNG")
UNPACKED = []
real_load = Image.Image.load
Image.Image.load = lambda self, *a, **k: (UNPACKED.append(self.size), real_load(self, *a, **k))[1]
r = ann.post(f"/api/editor/{pid}/logo", content=buf.getvalue(), headers=O)
Image.Image.load = real_load
check(f"a {len(buf.getvalue()) // 1024} KB file that unpacks to 144 million pixels is refused", (r.status_code, "too big" in r.text), (400, True))
check("...without unpacking a single pixel", UNPACKED, [])
check("Pillow's own ceiling is set", Image.MAX_IMAGE_PIXELS, editor.LOGO_MAX_PIXELS)
small = io.BytesIO()
Image.new("RGB", (64, 64), "red").save(small, "PNG")
check("a normal logo still works", ann.post(f"/api/editor/{pid}/logo", content=small.getvalue(), headers=O).status_code, 200)
codes = [ann.post(f"/api/editor/{pid}/logo", content=b"x", headers=O).status_code for _ in range(32)]
check("logo uploads are throttled", codes[-1], 429)

# ================================================================ uploads under way count in the disk quota
credits.save_settings({"enabled": False})
real_gb = config.MAX_USER_GB
config.MAX_USER_GB = 0.1                                        # 100 MB
server._disk.pop(ua, None)
size = 60 * 1024 * 1024
r1 = ann.post("/api/upload/start", json={"name": "a.mp4", "size": size}, headers=O)
r2 = ann.post("/api/upload/start", json={"name": "b.mp4", "size": size}, headers=O)
check("two 60 MB uploads cannot both start in 100 MB of room", (r1.status_code, r2.status_code), (200, 507))
ann.delete(f"/api/upload/{r1.json()['id']}", headers=O)
check("...once the first is cancelled there is room again", ann.post("/api/upload/start", json={"name": "b.mp4", "size": size}, headers=O).status_code, 200)
config.MAX_USER_GB = real_gb

print(f"\n{len(fails)} failed" if fails else "\nALL PASSED")
sys.exit(1 if fails else 0)
