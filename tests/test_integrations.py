"""Integrations: cloud speech-to-text, webhooks and API keys. Runs against the code directly, with its own empty
data folder. The speech service is replaced by a stand-in, and webhooks are sent to a small receiver on this machine:
nothing outside it is touched."""
import hashlib
import hmac
import http.server
import json
import os
import sys
import tempfile
import threading

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-integ-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_AI_MODELS="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", GOOGLE_CLIENT_ID="",
                  GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="", SYNOFEX_STT_PROVIDER="", SYNOFEX_STT_KEY="", SYNOFEX_STT_KEY_FILE="",
                  SYNOFEX_STT_MODEL="", SYNOFEX_STT_BASE_URL="")
sys.path.insert(0, ".")
import numpy as np  # noqa: E402
import sqlalchemy as sa  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from studio import auth, cloud_asr, config, ctx, db, integrations, jobs, server, transcribe  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def client():
    return TestClient(server.app, base_url=BASE, follow_redirects=False)


def signup(email):
    c = client()
    r = __import__("_signup").signup(c, {"email": email, "password": "test-pass-123", "name": email.split("@")[0]}, ORIGIN)
    assert r.status_code == 200, r.text
    return c, r.json()["user"]


a, ua = signup("alice@example.com")
b, ub = signup("bob@example.com")
with db.engine.begin() as con:                       # alice runs the server
    con.execute(db.users.update().where(db.users.c.id == ua["id"]).values(is_admin=True))
auth.forget(ua["id"])


# ================================================================ cloud speech-to-text
class Reply:
    def __init__(self, status, data, headers=None):
        self.status_code, self._d, self.text, self.headers = status, data, json.dumps(data), headers or {}

    def json(self):
        return self._d


# ---- reading the service's answer
words = cloud_asr.parse({"text": "hello big world", "words": [{"word": " hello", "start": 0.0, "end": 0.4}, {"word": "big", "start": 0.5, "end": 0.8},
                                                              {"word": "world", "start": 0.9, "end": 1.5}]}, offset=100.0, length=10.0)
check("word timing becomes the app's words, moved to their place in the video", words,
      [{"w": "hello", "s": 100.0, "e": 100.4}, {"w": "big", "s": 100.5, "e": 100.8}, {"w": "world", "s": 100.9, "e": 101.5}])
words = cloud_asr.parse({"segments": [{"start": 2.0, "end": 4.0, "text": " one two three four"}, {"start": 6.0, "end": 7.0, "text": "five"}]}, offset=10.0)
check("with segments only, each segment's words are spread evenly over it", [(w["w"], w["s"], w["e"]) for w in words],
      [("one", 12.0, 12.5), ("two", 12.5, 13.0), ("three", 13.0, 13.5), ("four", 13.5, 14.0), ("five", 16.0, 17.0)])
words = cloud_asr.parse({"segments": [{"start": 0, "end": 1, "text": "a b", "words": [{"word": "a", "start": 0.1, "end": 0.3}, {"word": "b", "start": 0.5, "end": 0.9}]}]})
check("word timing inside segments is used too", [(w["w"], w["s"]) for w in words], [("a", 0.1), ("b", 0.5)])
check("plain text is spread over the whole piece", [w["s"] for w in cloud_asr.parse({"text": "a b c d"}, 0.0, 8.0)], [0.0, 2.0, 4.0, 6.0])
check("an empty answer is no words, not an error", cloud_asr.parse({"text": ""}, 0.0, 3.0), [])
check("a word placed after the end of the piece is dropped", cloud_asr.parse({"words": [{"word": "x", "start": 1, "end": 2}, {"word": "ghost", "start": 50, "end": 51}]}, 0.0, 10.0),
      lambda w: [x["w"] for x in w] == ["x"])

# ---- the settings, from the dashboard
KEY = "gsk_test-key-abcdefgh12345678"
put = lambda body, who=a: who.put("/api/stt", json=body, headers=ORIGIN)  # noqa: E731
st = a.get("/api/stt").json()
check("the cloud engine is off to begin with", (st["enabled"], st["configured"], cloud_asr.wanted(10 ** 7)), (False, False, False))
check("the services are listed with their models", [(p["id"], p["models"][:1]) for p in st["providers"]],
      [("groq", ["whisper-large-v3-turbo"]), ("openai", ["whisper-1"]), ("xai", ["grok-voice-transcribe-2.0"])])
check("only the owner or an admin sees the speech settings", (b.get("/api/stt").status_code, put({"provider": "groq", "key": KEY}, b).status_code,
                                                             b.post("/api/stt/test", headers=ORIGIN).status_code, b.post("/api/stt/disable", headers=ORIGIN).status_code), (404, 404, 404, 404))
check("a service needs its key", put({"provider": "groq", "model": "whisper-large-v3"}).status_code, 400)
check("an unknown service is refused", put({"provider": "nonsense", "key": KEY}).status_code, 400)
check("the custom (your own server) service is gone", put({"provider": "custom", "model": "m", "base_url": "http://127.0.0.1:8000/v1"}).status_code, 400)
check("an address must be a web address", put({"provider": "groq", "key": KEY, "base_url": "file:///etc/passwd"}).status_code, 400)
check("a language is a short code", put({"provider": "groq", "key": KEY, "language": "english please"}).status_code, 400)
check("saving from another website is refused", a.put("/api/stt", json={"provider": "groq", "key": KEY}, headers={"Origin": "https://evil.example"}).status_code, 403)
r = put({"provider": "groq", "key": KEY, "language": "en"})
check("the service is saved and switched on, with its usual model", (r.status_code, r.json()["enabled"], r.json()["model"], r.json()["key_hint"]),
      (200, True, "whisper-large-v3-turbo", "5678"))
leaks = [KEY in x for x in (r.text, a.get("/api/stt").text, a.get("/api/integrations").text, b.get("/api/integrations").text, a.get("/api/status").text)]
check("the key itself is never sent back", leaks, [False] * 5)
check("it is kept in the data folder", json.loads((config.DATA_DIR / "stt.json").read_text())["key"], KEY)
r = put({"provider": "groq", "model": "whisper-large-v3", "key": "", "language": "en"})
check("saving again without typing the key keeps it", (r.status_code, r.json()["has_key"], cloud_asr.current()["key"]), (200, True, KEY))
check("changing service without a key is refused, and the old key is not carried over", put({"provider": "openai"}).status_code, 400)

# ---- sending audio, with the service replaced
calls = []
plan = {"mode": "words"}


def fake_post(url, data=None, headers=None, files=None, timeout=None, **_):
    calls.append({"url": url, "data": data, "auth": (headers or {}).get("Authorization"), "bytes": len(files["file"][1]), "name": files["file"][0]})
    n = len(calls)
    if plan["mode"] == "down":
        return Reply(503, {"error": "overloaded"})
    if plan["mode"] == "badkey":
        return Reply(401, {"error": {"message": f"Invalid API Key {(headers or {}).get('Authorization')}"}})
    if plan["mode"] == "busy-once" and n == 1:
        return Reply(429, {"error": "slow down"}, {"retry-after": "0"})
    if plan["mode"] == "no-word-option" and "timestamp_granularities[]" in data:
        return Reply(400, {"error": "unknown parameter timestamp_granularities"})
    if plan["mode"] == "no-word-option":
        return Reply(200, {"text": "plain words", "segments": [{"start": 0.0, "end": 1.0, "text": "plain words"}]})
    return Reply(200, {"text": "first second", "words": [{"word": "first", "start": 0.5, "end": 0.9}, {"word": "second", "start": 1.0, "end": 1.4}]})


cloud_asr.httpx.post = fake_post
cloud_asr.BACKOFF = (0, 0, 0)
rng = np.random.default_rng(1)
audio = (rng.standard_normal(16000 * 10) * 3000).astype(np.int16)          # ten seconds of noise
check("ten seconds of sound becomes a small FLAC file", cloud_asr.encode(audio)[:4], b"fLaC")

cloud_asr.PIECE_MIN, cloud_asr.PIECE_MAX = 3, 4
seen = []
out = cloud_asr.transcribe(audio, seen.append)
spans = cloud_asr.pieces(audio)
check("long audio is cut into pieces", (len(spans), len(calls)), lambda x: x[0] == x[1] and x[0] >= 3)
check("each piece's words are moved to where the piece starts", [w["s"] for w in out],
      sorted(round(a0 / 16000 + t, 2) for a0, _ in spans for t in (0.5, 1.0)))
check("progress is reported up to the end", (seen[-1], len(seen)), (1.0, len(spans)))
check("the request asks for word timing, with the key and the language", (calls[0]["url"], calls[0]["auth"], calls[0]["data"]["response_format"],
                                                                         calls[0]["data"]["timestamp_granularities[]"], calls[0]["data"]["language"], calls[0]["name"]),
      ("https://api.groq.com/openai/v1/audio/transcriptions", "Bearer " + KEY, "verbose_json", ["word", "segment"], "en", "audio.flac"))
check("every piece is far below the 25 MB limit", max(c["bytes"] for c in calls) < 25 * 1024 * 1024, True)
quiet = np.concatenate([np.zeros(16000 * 4, np.int16), audio[:16000 * 4]])
check("silent pieces are not sent", (len(cloud_asr.pieces(np.zeros(16000 * 10, np.int16))), len(cloud_asr.pieces(quiet)), len(list(transcribe._chunks(quiet, 3, 4)))), (0, 2, 3))
check("minutes sent are counted", cloud_asr.usage(), lambda u: u["requests"] == len(spans) and 0.1 < u["minutes"] < 0.3)
cloud_asr.PIECE_MIN, cloud_asr.PIECE_MAX = 480, 600

calls.clear(); plan["mode"] = "busy-once"                                    # noqa: E702
out = cloud_asr.transcribe(audio)
check("'too many requests' is tried again", (len(calls), [w["w"] for w in out]), (2, ["first", "second"]))
calls.clear(); plan["mode"] = "no-word-option"                               # noqa: E702
out = cloud_asr.transcribe(audio)
check("a service without word timing is asked again without it, and its segments are spread", (len(calls), [(w["w"], w["s"]) for w in out]),
      (2, [("plain", 0.0), ("words", 0.5)]))


# ---- transcribe() uses the cloud: it is the only way speech is heard
long_audio = (rng.standard_normal(16000 * 30) * 3000).astype(np.int16)
calls.clear(); plan["mode"] = "words"                                        # noqa: E702
out = transcribe.transcribe(long_audio)
check("with the cloud engine on, transcribe() uses it", (len(calls), [w["w"] for w in out]), (1, ["first", "second"]))
check("...and the words have the usual shape", out[0], lambda w: set(w) == {"w", "s", "e"} and w["e"] > w["s"])
calls.clear()
out = transcribe.transcribe(long_audio[:16000 * 5])
check("a few seconds of live sound go to the cloud too", (len(calls), out[0]["w"]), (1, "first"))
calls.clear()
out = transcribe.transcribe(long_audio, cloud=False)
check("an old caller asking for 'this computer' is heard by the cloud as well", (len(calls), out[0]["w"]), (1, "first"))
calls.clear(); plan["mode"] = "down"                                         # noqa: E702
try:
    transcribe.transcribe(long_audio)
    got = "no error"
except transcribe.NoSpeech as e:
    got = str(e)
check("when the service fails: a plain 'not answering' error, nothing heard on this server", got, lambda g: "not answering" in g)
check("...and the cloud is still asked next time (nothing else can hear)", cloud_asr.wanted(len(long_audio)), True)
cloud_asr._down.clear()
calls.clear(); plan["mode"] = "badkey"                                       # noqa: E702
try:
    transcribe.transcribe(long_audio)
    got = "no error"
except transcribe.NoSpeech as e:
    got = str(e)
check("a refused key is not tried again and again", (len(calls), "not answering" in got), (1, True))
cloud_asr._down.clear()
r = a.post("/api/stt/test", headers=ORIGIN)
check("a failed test says why, without the key", (r.status_code, KEY in r.text, "401" in r.text), (502, False, True))
plan["mode"] = "words"
r = a.post("/api/stt/test", headers=ORIGIN)
check("the test sends a short sound and reports back", (r.status_code, r.json().get("ok"), r.json().get("word_timing"), r.json().get("model")),
      (200, True, True, "whisper-large-v3"))
r = a.post("/api/stt/disable", headers=ORIGIN)
check("switching it off keeps the settings but stops using them", (r.json()["enabled"], r.json()["configured"], r.json()["has_key"], cloud_asr.wanted(10 ** 7)),
      (False, True, True, False))
calls.clear()
try:
    transcribe.transcribe(long_audio)
    got = "no error"
except transcribe.NoSpeech as e:
    got = str(e)
check("...so transcribe() says speech-to-text is not set up, and sends nothing", ("not set up" in got, len(calls)), (True, 0))


# ================================================================ webhooks
check("events are signed with the webhook's secret", integrations.sign("whsec_abc", b'{"a":1}'),
      "sha256=" + hmac.new(b"whsec_abc", b'{"a":1}', hashlib.sha256).hexdigest())

# ---- which addresses may be saved (as on a public server)
config.PUBLIC_URL = "https://clips.example.com"


def refused(url):
    try:
        integrations.check_url(url)
        return False
    except ValueError:
        return True


for url in ("http://example.com/hook", "ftp://example.com/x", "https://127.0.0.1/x", "https://localhost/x", "http://localhost:9000/x",
            "https://10.0.0.5/x", "https://192.168.1.10:8443/x", "https://172.16.3.4/x", "https://169.254.169.254/latest/meta-data",
            "https://[::1]/x", "https://[fd00::1]/x", "https://[::ffff:10.0.0.1]/x", "https://100.64.0.1/x", "https://0.0.0.0/x",
            "https://user:pw@example.com/x", "https://printer.local/x", "https://db.internal/x", "https://exa mple.com", "", "https://"):
    check(f"refused as a webhook address: {url or '(empty)'}", refused(url), True)
check("a public https address is accepted", refused("https://example.com/hooks/syno?x=1"), False)
check("a public number is accepted", refused("https://93.184.216.34/hook"), False)

# ---- the name is looked up again when sending, and must lead somewhere public
real_lookup = integrations.socket.getaddrinfo
names = {"rebind.example.com": ["10.0.0.7"], "mixed.example.com": ["93.184.216.34", "192.168.0.9"], "meta.example.com": ["169.254.169.254"],
         "six.example.com": ["fe80::1"], "good.example.com": ["93.184.216.34"]}
integrations.socket.getaddrinfo = lambda host, port, *x, **k: [(2, 1, 6, "", (ip, port)) for ip in names[host]] if host in names else real_lookup(host, port, *x, **k)
posted = []
real_post = integrations._post
integrations._post = lambda url, ip, body, headers: posted.append((url, ip)) or 200
integrations.RETRY_AFTER = (0, 0, 0)
hook = {"id": "h_test", "user_id": ua["id"], "url": "", "secret": "whsec_x"}
for host in ("rebind", "mixed", "meta", "six"):
    r = integrations.deliver({**hook, "url": f"https://{host}.example.com/x"}, "test", {})
    check(f"a name that leads inside a private network is not sent to ({host})", (r["ok"], r["tries"], posted), (False, 1, []))
r = integrations.deliver({**hook, "url": "https://good.example.com/x"}, "test", {})
check("a name that leads to a public address is sent to exactly that address", (r["ok"], posted), (True, [("https://good.example.com/x", "93.184.216.34")]))
integrations._post = lambda url, ip, body, headers: 302
r = integrations.deliver({**hook, "url": "https://good.example.com/x"}, "test", {})
check("a redirect is a failure, and is not tried again", (r["ok"], r["code"], r["tries"]), (False, 302, 1))
answers = [503, 429, 500, 200]
integrations._post = lambda url, ip, body, headers: answers.pop(0)
r = integrations.deliver({**hook, "url": "https://good.example.com/x"}, "test", {})
check("server errors are tried again, three more times", (r["ok"], r["tries"], answers), (True, 4, []))
answers = [500] * 9
r = integrations.deliver({**hook, "url": "https://good.example.com/x"}, "test", {})
check("...and then given up on", (r["ok"], r["tries"], len(answers)), (False, 4, 5))
answers = [404, 200]
r = integrations.deliver({**hook, "url": "https://good.example.com/x"}, "test", {})
check("'not found' is not tried again", (r["ok"], r["tries"]), (False, 1))
integrations._post = real_post

# ---- on your own computer, a receiver on this machine is allowed: the real thing, end to end
config.PUBLIC_URL = BASE
got = []


class Receiver(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("content-length") or 0))
        got.append((self.path, dict(self.headers), body))
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/ok")
        else:
            self.send_response(500 if self.path == "/broken" else 200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *a):
        pass


recv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
threading.Thread(target=recv.serve_forever, daemon=True).start()
HERE = f"http://127.0.0.1:{recv.server_address[1]}"
post = lambda path, body=None, who=a: who.post(path, json=body or {}, headers=ORIGIN)  # noqa: E731

check("on your own computer a local address is accepted", refused(HERE + "/ok"), False)
check("...but not plain http to anywhere else", (refused("http://example.com/x"), refused("http://192.168.1.5/x")), (True, True))
r = post("/api/webhooks", {"url": HERE + "/ok", "events": ["clip.ready", "video.done"]})
hk = r.json()
check("a webhook is made, and its secret is shown this once", (r.status_code, hk["secret"].startswith("whsec_"), hk["events"]), (200, True, ["clip.ready", "video.done"]))
check("the secret is never shown again", (hk["secret"] in a.get("/api/webhooks").text, hk["secret"] in a.get("/api/integrations").text), (False, False))
check("a bad address is refused with a reason", (post("/api/webhooks", {"url": "http://example.com/x"}).status_code,
                                                  post("/api/webhooks", {"url": HERE + "/ok", "events": ["nonsense"]}).status_code), (400, 400))
check("from another website it is refused", a.post("/api/webhooks", json={"url": HERE + "/ok"}, headers={"Origin": "https://evil.example"}).status_code, 403)
r = post(f"/api/webhooks/{hk['id']}/test")
path, heads, body = got[-1]
sent = json.loads(body)
check("the test event arrives", (r.json()["ok"], r.json()["code"], path, sent["event"], set(sent)), (True, 200, "/ok", "test", {"event", "id", "created", "data"}))
check("...signed over the exact bytes sent", heads.get("X-Syno-Signature"), "sha256=" + hmac.new(hk["secret"].encode(), body, hashlib.sha256).hexdigest())
check("...and it is in the webhook's history", a.get("/api/webhooks").json()["hooks"][0]["deliveries"][0], lambda d: d["ok"] and d["code"] == 200 and d["event"] == "test")

r2 = post("/api/webhooks", {"url": HERE + "/redirect"}).json()
n = len(got)
r = post(f"/api/webhooks/{r2['id']}/test").json()
check("a redirect is not followed", (r["ok"], r["code"], [g[0] for g in got[n:]]), (False, 302, ["/redirect"]))
r3 = post("/api/webhooks", {"url": HERE + "/broken"}).json()
n = len(got)
with ctx.as_user(ua["id"]):
    r = integrations.deliver(next(h for h in integrations._rows(ua["id"]) if h["id"] == r3["id"]), "video.failed", {"x": 1})
check("a broken receiver is tried four times in all", (r["ok"], r["code"], r["tries"], len(got) - n), (False, 500, 4, 4))
for _ in range(25):
    post(f"/api/webhooks/{r3['id']}/test") if _ < 3 else integrations._log({"id": r3["id"], "user_id": ua["id"]}, "test", False, 500, 1, "")
check("only the last 20 deliveries are kept", len(next(h for h in a.get("/api/webhooks").json()["hooks"] if h["id"] == r3["id"])["deliveries"]), 20)

# ---- real events: public details only, to the right person's webhooks
sent_to = []
real_deliver = integrations.deliver
integrations.deliver = lambda hook, event, data, retries=None: sent_to.append((hook["id"], event, data)) or {"ok": True}
integrations._pool.submit = lambda fn: fn()            # in line, so the test can look straight away
with ctx.as_user(ua["id"]):
    job = jobs.create({"type": "url", "url": "https://www.youtube.com/watch?v=abc", "name": "A talk"}, {}, enqueue=False)
    job["clips"].append({"id": "clip01", "status": "done", "file": "clip01.mp4", "cover": "clip01.jpg", "title": "Best bit", "score": 88,
                         "start": 1.0, "end": 20.0, "src": "C:/secret/place/source.mp4"})
    jobs.save(job)
with ctx.as_user(ub["id"]):
    bjob = jobs.create({"type": "url", "url": "https://www.youtube.com/watch?v=xyz", "name": "Bob's video"}, {}, enqueue=False)
for fn in jobs.on_clip_ready:
    fn(job, job["clips"][0])
jobs.fire("video.done", job=job)
jobs.fire("video.failed", job=job)
jobs.fire("live.started", job=bjob)
jobs.fire("post.published", post={"id": "p1", "user": ua["id"], "job": job["id"], "clip": "clip01", "status": "posted", "url": "https://youtu.be/x"})
check("a finished clip and a finished video reach the webhook that asked for them", [(h, e) for h, e, _ in sent_to if h == hk["id"]],
      [(hk["id"], "clip.ready"), (hk["id"], "video.done")])
check("a webhook with no list of events gets every event", sorted({e for h, e, _ in sent_to if h == r2["id"]}),
      ["clip.ready", "post.published", "video.done", "video.failed"])
check("bob's recording is not told to alice's webhooks", [e for _, e, _ in sent_to if e == "live.started"], [])
text = json.dumps([d for _, _, d in sent_to])
check("no server paths and no account ids go out", [x in text for x in (str(config.DATA_DIR), "secret/place", ua["id"], '"dir"', '"user"')], [False] * 5)
clip_evt = next(d for h, e, d in sent_to if e == "clip.ready")
check("the clip comes with its title and an address", (clip_evt["clip"]["title"], clip_evt["clip"]["url"], clip_evt["job"]["id"]),
      ("Best bit", f"{BASE}/media/{job['id']}/clip01.mp4", job["id"]))
integrations.deliver = real_deliver

# ---- each person's webhooks are their own
check("bob sees none of alice's webhooks", b.get("/api/webhooks").json()["hooks"], [])
check("bob cannot test, change or remove them", (post(f"/api/webhooks/{hk['id']}/test", who=b).status_code,
                                                b.put(f"/api/webhooks/{hk['id']}", json={"enabled": False}, headers=ORIGIN).status_code,
                                                b.delete(f"/api/webhooks/{hk['id']}", headers=ORIGIN).status_code), (404, 404, 404))
r = a.put(f"/api/webhooks/{hk['id']}", json={"enabled": False}, headers=ORIGIN)
sent_to.clear()
integrations.deliver = lambda hook, event, data, retries=None: sent_to.append((hook["id"], event, data)) or {"ok": True}
jobs.fire("video.done", job=job)
integrations.deliver = real_deliver
check("a paused webhook is sent nothing", (r.json()["enabled"], hk["id"] in [h for h, _, _ in sent_to]), (False, False))
for i in range(12):
    last = post("/api/webhooks", {"url": f"{HERE}/ok?n={i}"}, who=b)
check("ten webhooks each, no more", (len(b.get("/api/webhooks").json()["hooks"]), last.status_code), (10, 400))
check("removing one works", (a.delete(f"/api/webhooks/{r3['id']}", headers=ORIGIN).status_code, len(a.get("/api/webhooks").json()["hooks"])), (200, 2))
recv.shutdown()


# ================================================================ API keys
r = post("/api/keys", {"name": "My script"})
ka = r.json()
KA = ka["key"]
check("a key is made, and shown this once", (r.status_code, KA.startswith("sk_syno_"), len(KA) > 40, ka["name"], ka["hint"]), (200, True, True, "My script", KA[-4:]))
listed = a.get("/api/keys")
check("the list shows its name and dates, never the key", (KA in listed.text, [(k["name"], k["hint"], k["last_used"]) for k in listed.json()]), (False, [("My script", KA[-4:], None)]))
with db.engine.connect() as con:
    row = con.execute(sa.select(db.api_keys)).first()
check("only its sha256 is stored", (row.key_hash, KA in json.dumps([str(x) for x in row])), (hashlib.sha256(KA.encode()).hexdigest(), False))
check("bob does not see alice's keys, and cannot revoke them", (b.get("/api/keys").json(), b.delete(f"/api/keys/{ka['id']}", headers=ORIGIN).status_code), ([], 404))
KB = post("/api/keys", {"name": "bob"}, who=b).json()["key"]

script = client()                                     # a script: no cookie, only the key
H = {"Authorization": "Bearer " + KA}
check("without a key or a sign-in there is nothing", script.get("/api/jobs").status_code, 401)
r = script.get("/api/jobs", headers=H)
check("the key signs alice in", (r.status_code, [j["id"] for j in r.json()]), (200, [job["id"]]))
check("...as alice", script.get("/api/status", headers=H).json()["user"]["email"], "alice@example.com")
check("she can read her own video", script.get(f"/api/jobs/{job['id']}", headers=H).json()["id"], job["id"])
check("alice's key cannot read bob's video", script.get(f"/api/jobs/{bjob['id']}", headers=H).status_code, 404)
check("bob's key reads bob's video, not alice's", (script.get(f"/api/jobs/{bjob['id']}", headers={"Authorization": "Bearer " + KB}).status_code,
                                                  script.get(f"/api/jobs/{job['id']}", headers={"Authorization": "Bearer " + KB}).status_code), (200, 404))
check("a key works without a browser's Origin, and from another origin too", (script.post("/api/creators", json={"name": "From a script"}, headers=H).status_code,
      script.post("/api/creators", json={"name": "From elsewhere"}, headers={**H, "Origin": "https://automation.example"}).status_code), (200, 200))
check("a link is still checked as usual", script.post("/api/jobs", json={"url": "https://evil.example/video"}, headers=H).status_code, 400)
check("the key's last use is written down", a.get("/api/keys").json()[0]["last_used"], lambda t: bool(t))
for method, path in (("GET", "/api/keys"), ("POST", "/api/keys"), ("DELETE", f"/api/keys/{ka['id']}"), ("GET", "/api/admin/overview"),
                     ("POST", f"/api/admin/users/{ub['id']}/disabled"), ("POST", "/api/account/delete"), ("POST", "/api/auth/password"),
                     ("GET", "/api/auth/me"), ("POST", "/api/auth/logout"), ("GET", "/api/ai"), ("PUT", "/api/ai"), ("GET", "/api/apps"),
                     ("GET", "/api/stt"), ("PUT", "/api/stt"), ("GET", "/oauth/youtube/start"), ("GET", "/oauth/youtube/callback"),
                     ("GET", "/admin"), ("GET", "/app"), ("GET", f"/media/{job['id']}/clip01.mp4")):
    r = script.request(method, path, headers=H, json={} if method != "GET" else None)
    check(f"a key is refused on {method} {path}", r.status_code, 403)
check("the account is untouched by those", (a.get("/api/auth/me").json()["user"]["email"], len(a.get("/api/keys").json())), ("alice@example.com", 1))
check("a made-up key is refused", script.get("/api/jobs", headers={"Authorization": "Bearer sk_syno_" + "x" * 43}).status_code, 401)
check("a key in the wrong place does nothing", (script.get("/api/jobs", headers={"Authorization": KA}).status_code,
                                               script.get("/api/jobs?key=" + KA).status_code, script.get("/api/jobs", headers={"X-Api-Key": KA}).status_code), (401, 401, 401))
check("the cookie still works beside a key header that is not ours", a.get("/api/jobs", headers={"Authorization": "Bearer something-else"}).status_code, 200)

# ---- with sign-in off, the owner's key works from any address; nobody else's does
config.ACCOUNTS = False
check("with sign-in off, a made-up host name is refused as before", script.get("/api/status", headers={"Host": "evil.example:8765"}).status_code, 403)
check("...but the owner's key is accepted on any address the server listens on", script.get("/api/status", headers={**H, "Host": "my-nas.example:8765"}).status_code, 200)
integrations._key_mem.clear()
check("keys stay away from the server's settings there too", script.get("/api/ai", headers=H).status_code, 403)
config.ACCOUNTS = True
integrations._key_mem.clear()

# ---- revoking, and disabled accounts
check("revoking works", a.delete(f"/api/keys/{ka['id']}", headers=ORIGIN).status_code, 200)
check("a revoked key fails at once", (script.get("/api/jobs", headers=H).status_code, a.get("/api/keys").json()), (401, []))
check("bob's key still works", script.get("/api/jobs", headers={"Authorization": "Bearer " + KB}).status_code, 200)
with db.engine.begin() as con:
    con.execute(db.users.update().where(db.users.c.id == ub["id"]).values(disabled=True))
integrations._key_mem.clear()
check("a disabled account's key fails", script.get("/api/jobs", headers={"Authorization": "Bearer " + KB}).status_code, 401)
for i in range(25):
    last = post("/api/keys", {"name": f"k{i}"})
check("twenty keys each, no more", (len(a.get("/api/keys").json()), last.status_code), (20, 400))
for i in range(40):
    last = script.get("/api/jobs", headers={"Authorization": f"Bearer sk_syno_{i:043d}"})
check("guessing keys is slowed down", last.status_code, 429)

print("ALL PASSED" if not fails else f"{len(fails)} failed")
import shutil  # noqa: E402
db.engine.dispose()
shutil.rmtree(os.environ["SYNOFEX_DATA"], ignore_errors=True)
sys.exit(1 if fails else 0)
