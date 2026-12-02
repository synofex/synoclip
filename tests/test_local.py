"""The one account and the settings of this computer: the first set-up (from this computer, or with the setup code),
signing in on any device, and the AI and speech model chosen in Settings. Runs against the code directly, with its own
empty data folder and the network replaced: nothing outside it is touched."""
import json
import os
import sys
import tempfile

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-local-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_PROVIDER="gemini", SYNOFEX_AI_MODELS="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_AI_BASE_URL="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", SYNOFEX_LOCAL_STT="")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import ai, auth, config, db, local_asr, server  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}
c = TestClient(server.app, base_url=BASE, follow_redirects=False)


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


# ---- before set-up: only the Set up page
check("the app sends a new install to Set up", (c.get("/app").status_code, c.get("/app").headers.get("location")), (303, "/setup"))
check("...the front page too", c.get("/").headers.get("location"), "/setup")
check("the API waits for set-up", c.get("/api/status").status_code, 401)
check("the Set up page opens", c.get("/setup").status_code, lambda s: s in (200, 503))
info = c.get("/api/auth/setup").json()
check("this test's browser is not on this computer, so the setup code is asked for", (info["needs_setup"], info["needs_code"]), (True, True))
body = {"email": "me@example.com", "password": "test-pass-123", "name": "Me"}
check("without the code, set-up is refused", c.post("/api/auth/setup", json=body, headers=ORIGIN).status_code, 403)
check("a wrong code is refused", c.post("/api/auth/setup", json={**body, "code": "nope"}, headers=ORIGIN).status_code, 403)
check("a short password is refused", c.post("/api/auth/setup", json={**body, "password": "short", "code": auth.SETUP_CODE}, headers=ORIGIN).status_code, 400)
r = c.post("/api/auth/setup", json={**body, "code": auth.SETUP_CODE}, headers=ORIGIN)
check("with the code, the owner is set up and signed in", (r.status_code, r.json()["user"]["email"]), (200, "me@example.com"))
st = c.get("/api/status").json()
check("the owner may do everything", st["user"]["is_admin"], True)
check("set-up cannot be done twice", c.post("/api/auth/setup", json={**body, "email": "x@example.com", "code": auth.SETUP_CODE}, headers=ORIGIN).status_code, 400)
check("Set up now sends to the app", c.get("/setup").headers.get("location"), "/app")

# ---- signing in on another device
other = TestClient(server.app, base_url=BASE, follow_redirects=False)
check("another device is asked to sign in", (other.get("/app").status_code, other.get("/app").headers.get("location")), (303, "/login"))
check("there is no sign-up", other.post("/api/auth/signup", json=body, headers=ORIGIN).status_code, 404)
check("a wrong password is refused", other.post("/api/auth/login", json={"email": "me@example.com", "password": "wrong-pass-123"}, headers=ORIGIN).status_code, 400)
check("the owner's email and password work", other.post("/api/auth/login", json={"email": "me@example.com", "password": "test-pass-123"}, headers=ORIGIN).status_code, 200)
check("...and open the app", other.get("/api/status").status_code, 200)
check("old sign-up and reset addresses go to Sign in", [other.get(p).headers.get("location") for p in ("/signup", "/reset", "/verify")], ["/login"] * 3)
r = other.post("/api/auth/password", json={"current": "test-pass-123", "new": "new-pass-456"}, headers=ORIGIN)
check("a new password: the other devices are signed out", (r.status_code, c.get("/api/status").status_code), (200, 401))
c.post("/api/auth/login", json={"email": "me@example.com", "password": "new-pass-456"}, headers=ORIGIN)
check("...and sign in again with it", c.get("/api/status").status_code, 200)

# ---- the address and the sender still have to be right
check("another website cannot change things", c.post("/api/creators", json={"name": "x"}, headers={"Origin": "https://evil.example"}).status_code, 403)
check("a made-up name pointing at this machine is refused", c.get("/api/status", headers={"Host": "evil.example:8765"}).status_code, 403)
for host in ("localhost:8765", "192.168.1.20:8765", "[::1]:8765", "127.0.0.1"):
    check(f"reached as {host}", c.get("/api/status", headers={"Host": host}).status_code, 200)
check("there is no admin console", (c.get("/admin").status_code, c.get("/api/admin/summary").status_code), (404, 404))
anon = TestClient(server.app, base_url=BASE, follow_redirects=False)
check("there is no public website: the old pages are gone",
      {p: anon.get(p).status_code for p in ("/features", "/faq", "/privacy", "/terms", "/llms.txt", "/sitemap.xml", "/pricing")},
      lambda got: all(s in (401, 404) for s in got.values()))
r = anon.get("/robots.txt")
check("robots.txt keeps search engines out of everything", (r.status_code, r.text), (200, "User-agent: *\nDisallow: /\n"))

# ---- the speech model on this computer (Settings, Models)
v = c.get("/api/setup/local-stt").json()
check("no speech model on this computer to begin with", (v["engine"], v["ready"]), ("", False))
check("both engines are offered, with the command to get them ready",
      [(e["id"], e["command"].startswith(("python -m studio.local_asr fetch", "pip install faster-whisper"))) for e in v["engines"]],
      [("parakeet", True), ("whisper", True)])
r = c.put("/api/setup/local-stt", json={"engine": "parakeet"}, headers=ORIGIN)
check("Parakeet can be chosen", (r.status_code, r.json()["engine"]), (200, "parakeet"))
check("...it is not ready until it is downloaded, and says how", local_asr.why_not("en"), lambda w: "fetch parakeet" in w)
check("...it does not understand Urdu, and says so", local_asr.why_not("ur") != "" and local_asr.can_hear("ur") is False, True)
check("an unknown engine is refused", c.put("/api/setup/local-stt", json={"engine": "nonsense"}, headers=ORIGIN).status_code, 400)
check("a Whisper size from the list only", c.put("/api/setup/local-stt", json={"engine": "whisper", "whisper_model": "huge"}, headers=ORIGIN).status_code, 400)
c.put("/api/setup/local-stt", json={"engine": ""}, headers=ORIGIN)

# ---- the AI key, from the dashboard
KEY = "test-key-abcdefgh12345678"
a = c.get("/api/ai").json()
check("no AI to begin with", (a["ready"], a["has_key"]), (False, False))
check("the services are listed", [p["id"] for p in a["providers"]][:3], ["gemini", "openai", "xai"])
put = lambda body: c.put("/api/ai", json=body, headers=ORIGIN)  # noqa: E731
check("a service needs its key", put({"provider": "gemini", "models": "model-a"}).status_code, 400)
check("...and a model", put({"provider": "gemini", "models": "", "key": KEY}).status_code, 400)
check("an unknown service is refused", put({"provider": "nonsense", "models": "m", "key": KEY}).status_code, 400)
check("a custom service needs an address", put({"provider": "custom", "models": "m"}).status_code, 400)
check("an address must be a web address", put({"provider": "custom", "models": "m", "base_url": "file:///etc/passwd"}).status_code, 400)
check("a model id cannot carry anything odd", put({"provider": "gemini", "models": "m\"}; drop", "key": KEY}).status_code, 400)
check("saving from another website is refused", c.put("/api/ai", json={"provider": "gemini", "models": "m", "key": KEY}, headers={"Origin": "https://evil.example"}).status_code, 403)
r = put({"provider": "gemini", "models": "model-a, model-b", "key": KEY})
check("the key is saved", (r.status_code, r.json()["ready"], r.json()["models"], r.json()["key_hint"]), (200, True, ["model-a", "model-b"], "5678"))
check("the key itself is never sent back", KEY in r.text or KEY in c.get("/api/ai").text or KEY in c.get("/api/status").text, False)
check("every page now says the AI is ready", c.get("/api/status").json()["ai"], lambda x: x["ready"] and x["provider"] == "Gemini" and x["model"] == "model-a")
check("it is kept in the data folder", json.loads((config.DATA_DIR / "ai.json").read_text())["key"], KEY)
r = put({"provider": "gemini", "models": "model-c", "key": ""})
check("saving again without typing the key keeps it", (r.status_code, r.json()["has_key"], ai.key()), (200, True, KEY))
check("changing service without a key is refused, and the old key is not carried over", put({"provider": "openai", "models": "m"}).status_code, 400)
r = put({"provider": "ollama", "models": "llama"})
check("a model on this machine needs no key", (r.status_code, r.json()["ready"], ai.key()), (200, True, ""))
r = c.post("/api/ai/off", headers=ORIGIN)
check("Auto without AI: no AI service at all", (r.status_code, r.json()["provider"], r.json()["ready"]), (200, "off", False))


# ---- finding models and testing, with the network replaced
class Reply:
    def __init__(self, status, data):
        self.status_code, self._d, self.text = status, data, json.dumps(data)

    def json(self):
        return self._d


asked = []


def fake_get(url, params=None, headers=None, timeout=None):
    asked.append((url, headers or {}))
    if "generativelanguage" in url:
        if (headers or {}).get("x-goog-api-key") != KEY:
            return Reply(400, {"error": {"message": f"API key not valid: {(headers or {}).get('x-goog-api-key')}"}})
        return Reply(200, {"models": [{"name": "models/g-fast", "supportedGenerationMethods": ["generateContent"]},
                                      {"name": "models/g-embed", "supportedGenerationMethods": ["embedContent"]}]})
    return Reply(200, {"data": [{"id": "b-model"}, {"id": "a-model"}]})


def fake_post(url, json=None, headers=None, timeout=None):  # noqa: A002
    if (headers or {}).get("x-goog-api-key") != KEY:
        return Reply(403, {"error": {"message": "bad key " + str((headers or {}).get("x-goog-api-key"))}})
    return Reply(200, {"candidates": [{"content": {"parts": [{"text": '["ok"]'}]}}], "usageMetadata": {"promptTokenCount": 9, "totalTokenCount": 12}})


ai.httpx.get, ai.httpx.post = fake_get, fake_post
post = lambda path, body=None: c.post(path, json=body or {}, headers=ORIGIN)  # noqa: E731
r = post("/api/ai/models", {"provider": "gemini", "key": KEY})
check("models are listed with a key typed but not saved yet", (r.status_code, r.json().get("models")), (200, ["g-fast"]))
r = post("/api/ai/models", {"provider": "openai", "key": "sk-whatever-123456"})
check("other services list theirs, in order", r.json().get("models"), ["a-model", "b-model"])
r = post("/api/ai/models", {"provider": "gemini", "key": "wrong-key-000000000000"})
check("a refused key is explained without repeating it", (r.status_code, "wrong-key-000000000000" in r.text), (502, False))
put({"provider": "gemini", "models": "g-fast", "key": KEY})
r = post("/api/ai/test")
check("the test asks the saved model and reports back", (r.status_code, r.json().get("model"), r.json().get("ok")), (200, "g-fast", True))
put({"provider": "gemini", "models": "g-fast", "key": "wrong-key-000000000000"})
r = post("/api/ai/test")
check("a failed test says why, without the key", (r.status_code, "wrong-key-000000000000" in r.text), (502, False))

print("ALL PASSED" if not fails else f"{len(fails)} failed")
import shutil  # noqa: E402
db.engine.dispose()
shutil.rmtree(os.environ["SYNOFEX_DATA"], ignore_errors=True)
sys.exit(1 if fails else 0)
