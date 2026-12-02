"""Health alerts for the owner (studio/health.py): limits that fire once, the same problem told at most every 30
minutes, a "back to normal" message, nothing secret in a message, people's own keys never alerting the owner, and the
ElevenLabs permission problem raising an alert. Nothing outside this machine is called: every service is a stand-in."""
import os
import sys
import tempfile
import time

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-alerts-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", GOOGLE_CLIENT_ID="",
                  GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="", SYNOFEX_TTS_KEY="", SYNOFEX_WORKERS="inline",
                  SYNOFEX_ELEVENLABS_KEY="serverElevenKey0123456789abcdefXYZ", SYNOFEX_ALERT_EMAIL="",
                  SYNOFEX_STT_PROVIDER="", SYNOFEX_STT_KEY="", SYNOFEX_STT_KEY_FILE="", SYNOFEX_TRUST_PROXY="1")
sys.path.insert(0, ".")
import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from studio import admin as admins  # noqa: E402
from studio import ai, credits, db, dub, health, server  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
O = {"Origin": BASE}


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


MAILS = []
health._bell = lambda a, m, resolved: MAILS.append(m)    # each message the admins are told (the app's bell)


def client(ip="10.0.0.1"):
    return TestClient(server.app, base_url=BASE, follow_redirects=False, headers={"X-Forwarded-For": ip})


def signup(email, ip):
    c = client(ip)
    r = __import__("_signup").signup(c, {"email": email, "password": "test-pass-123", "name": "Sam"}, O)
    assert r.status_code == 200, r.text
    return c, r.json()["user"]["id"]


boss, uboss = signup("boss@example.com", "10.0.0.1")
admins.set_admin("boss@example.com", True)
ann, ua = signup("ann@example.com", "10.0.0.2")


def reset():
    MAILS.clear()
    health._cpu.clear()
    health._fails.clear()
    health._change(lambda d: d.update(alerts=[], providers={}, own={}))


T = time.time()
reset()

# ================================================================ a limit fires once
health.check({"mem_pct": 80}, now=T)
health.check({"mem_pct": 81}, now=T + 60)
health.check({"mem_pct": 82}, now=T + 120)
check("memory over 75%: one email, however often it is seen", len(MAILS), 1)
check("...a warning, with the number", MAILS[0]["subject"], lambda s: s.startswith("[Syno Clips] Problem:") and "80%" in s)
a = [x for x in health.view()["alerts"] if x["key"] == "res:mem"][0]
check("...one open alert, seen 3 times", (a["open"], a["count"], a["level"]), (True, 3, "warn"))
health.check({"mem_pct": 93}, now=T + 180)
check("getting critical (90%) emails again straight away", (len(MAILS), MAILS[-1]["subject"].startswith("[Syno Clips] Critical")), (2, True))
health.check({"mem_pct": 94}, now=T + 600)
check("...but not again within 30 minutes", len(MAILS), 2)
health.check({"mem_pct": 94}, now=T + 180 + 31 * 60)
check("...and once more after 30 minutes", len(MAILS), 3)
health.check({"mem_pct": 50}, now=T + 3000)
check("back under the limit: a resolved email", MAILS[-1]["subject"], lambda s: s.startswith("[Syno Clips] Resolved:"))
check("...and the alert is closed", health.is_open("res:mem"), False)
health.check({"mem_pct": 50}, now=T + 3100)
check("...only once", len(MAILS), 4)

reset()
health.check({"disk_pct": 91}, now=T)
check("disk 90% full is critical", health.view()["alerts"][0]["level"], "critical")
health.check({"disk_pct": 70}, now=T + 60)
check("...cleared again", health.is_open("res:disk"), False)

# the processor: only when it stays busy
reset()
health.check({"cpu_pct": 99}, now=T)
health.check({"cpu_pct": 20}, now=T + 60)
check("one busy minute is not an alert", health.is_open("res:cpu"), False)
for i in range(7):
    health.check({"cpu_pct": 90}, now=T + 120 + 60 * i)
check("busy for 5 minutes is", health.is_open("res:cpu"), True)

# the line and the workers
health.check({"queue_wait_min": 45, "workers": {"alive": 0, "silent": 1}}, now=T + 900)
check("videos waiting 45 minutes raise an alert", health.is_open("res:queue"), True)
check("no worker alive is critical", [a["level"] for a in health.view()["alerts"] if a["key"] == "res:workers"], ["critical"])
check("a silent worker is a warning", health.is_open("res:silent"), True)
health.check({"queue_wait_min": 0, "workers": {"alive": 2, "silent": 0}}, now=T + 960)
check("...all cleared when they come back", [health.is_open(k) for k in ("res:queue", "res:workers", "res:silent")], [False] * 3)

# ================================================================ nothing secret in a message
reset()
health.raise_alert("t:secret", "Leak test", "key serverElevenKey0123456789abcdefXYZ, Bearer abc.def, token=hunter2, "
                   "sk-live-ABCDEF123456 and " + "sk_" + "live_abcdefghijklmnop12 and " + " whsec_abcdefghij12345 and a path C:\\Users\\x\\data\\f.json")
m = MAILS[-1]["intro"] + MAILS[-1]["title"]
check("no key, token or secret in the email", [x for x in ("serverElevenKey", "abc.def", "hunter2", "sk-live-ABC", "sk_live_abc", "whsec_abc")
                                                 if x in m], [])
check("...nor on the admin page", "serverElevenKey" in str(health.view()), False)
check("...the alert still says what happened", "Leak test" in MAILS[-1]["subject"], True)

# ================================================================ ElevenLabs: the server's key, and people's own
reset()
PERM = {"detail": {"status": "missing_permissions", "message": "The API key you used is missing the permission dubbing_write to execute this operation."}}
real_request = httpx.request


class R:
    def __init__(self, status, body):
        self.status_code, self._b = status, body
        import json
        self.text, self.content = json.dumps(body), json.dumps(body).encode()

    def json(self):
        return self._b


httpx.request = lambda *a, **k: R(401, PERM)
try:
    dub._http("POST", "/dubbing")
except dub.Refused as e:
    said = str(e)
check("the server's key without dubbing_write: the person is told plainly", "missing a permission" in said, True)
prov = [p for p in health.view()["providers"] if p["id"] == "elevenlabs"][0]
check("...the admin's page shows ElevenLabs with a problem", (prov["ok"], "dubbing_write" in prov["reason"]), (False, True))
check("...and the admins get one email", (len(MAILS), "ElevenLabs is missing a permission" in MAILS[-1]["subject"]), (1, True))
check("...with the fix", "allow Dubbing" in MAILS[-1]["intro"], True)
check("...without the key", "serverElevenKey" in MAILS[-1]["intro"], False)
MAILS.clear()
try:
    dub._http("POST", "/dubbing", key="annsOwnElevenKey99887766554433")
except dub.Refused:
    pass
check("a person's own key with the same problem: no email to the admin", len(MAILS), 0)
check("...only counted", health.own_seen("elevenlabs", "permission"), 1)
check("...and the count shows no key", "annsOwnElevenKey" in str(health.view()), False)
httpx.request = lambda *a, **k: R(200, {"ok": 1})
dub._http("GET", "/dubbing/x")
check("when it works again the service shows OK", [p["ok"] for p in health.view()["providers"] if p["id"] == "elevenlabs"], [True])
check("...and the alert is closed", health.is_open("provider:elevenlabs:permission"), False)
httpx.request = lambda *a, **k: R(401, {"detail": {"status": "quota_exceeded", "message": "This request exceeds your quota."}})
try:
    dub._http("POST", "/dubbing")
except dub.Refused:
    pass
check("out of characters: a quota alert", health.is_open("provider:elevenlabs:quota"), True)
httpx.request = lambda *a, **k: R(401, PERM)
try:
    dub._http("GET", "/user/subscription")
except dub.Refused:
    pass
check("a key not allowed to read the account is not a problem", health.is_open("provider:elevenlabs:permission"), False)
httpx.request = real_request

# ================================================================ the AI service: refused key, many failures
reset()
SNAP = {"provider": "openai", "address": "https://api.example.test/v1", "key": "sk-SERVERAIKEY1234567890", "own": None, "pinned": False}
real_post = ai.httpx.post
ai.httpx.post = lambda *a, **k: R(401, {"error": {"message": "Incorrect API key provided"}})
try:
    ai.call("m", "hi", {}, SNAP)
except ai.AIError:
    pass
check("the AI refusing the server's key raises an alert", health.is_open("provider:ai:auth"), True)
check("...emailed without the key", "SERVERAIKEY" in "".join(x["intro"] for x in MAILS), False)
MAILS.clear()
try:
    ai.call("m", "hi", {}, dict(SNAP, own="someone", key="sk-OWNKEY99999999999"))
except ai.AIError:
    pass
check("a person's own AI key refused: counted, no email", (len(MAILS), health.own_seen("ai", "auth")), (0, 1))
ai.httpx.post = lambda *a, **k: R(503, {"error": "overloaded"})
for _ in range(4):
    try:
        ai.call("m", "hi", {}, SNAP)
    except ai.AIError:
        pass
check("4 failures are not yet an alert", health.is_open("provider:ai:down"), False)
try:
    ai.call("m", "hi", {}, SNAP)
except ai.AIError:
    pass
check("the 5th within 10 minutes is", health.is_open("provider:ai:down"), True)
ai.httpx.post = real_post

print("\n%d failed" % len(fails) if fails else "\nALL PASSED")
sys.exit(1 if fails else 0)
