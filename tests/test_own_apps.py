"""Bring your own app: any user can paste their own YouTube, Instagram, TikTok or Facebook app (id and secret) into
their own Integrations page, and Connect and posting then use that app for them. The platforms are replaced by
stand-ins, so nothing leaves this machine."""
import json, os, sys, tempfile, threading, time
from urllib.parse import parse_qs, urlparse
os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-ownapps-")
os.environ.update(DATABASE_URL="", SYNOFEX_PUBLIC_URL="https://clips.example.com",                   GOOGLE_CLIENT_ID="", GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="", SYNOFEX_IG_APP_ID="", SYNOFEX_IG_APP_SECRET="",
                  SYNOFEX_TIKTOK_CLIENT_KEY="", SYNOFEX_TIKTOK_CLIENT_SECRET="", SYNOFEX_FB_APP_ID="", SYNOFEX_FB_APP_SECRET="",
                  SYNOFEX_AI_KEY="")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient
from studio import accounts, auth, config, ctx, db, server
db.init()
fails = []
def check(n, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}")); ok or fails.append(n)

BASE = "https://clips.example.com"
ORIGIN = {"Origin": BASE}
def person(email, admin=False):
    u, _ = auth._create(email, email.split("@")[0], password_hash="x")
    if admin:
        with db.engine.begin() as c:
            c.execute(db.users.update().where(db.users.c.id == u.id).values(is_admin=True))
    cl = TestClient(server.app, base_url=BASE, follow_redirects=False)
    cl.cookies.set(auth.COOKIE, auth.start_session(u.id))
    return u, cl
boss, adm = person("boss@example.com", admin=True)
alice, a = person("alice@example.com")
bob, b = person("bob@example.com")

YT_ID, YT_SECRET = "123456789012-alicegoogleclient01.apps.googleusercontent.com", "GOCSPX-aliceSecretValue0123456789"
YT_SECRET_2 = "GOCSPX-aliceRotatedSecret987654321"
TT_KEY, TT_SECRET = "awbobtiktokkey01", "bobTikTokSecretValue0123456789"
SECRETS = (YT_SECRET, YT_SECRET_2, TT_SECRET, "server-google-secret-xyz")

# ---- the platforms, as stand-ins that write down every call
class R:
    def __init__(self, code, data=None):
        self.status_code, self._d, self.headers, self.text = code, data, {}, json.dumps(data)
    def json(self):
        return self._d
calls = []
google_answer = {"check": "invalid_grant"}
def post(url, data=None, json=None, headers=None, params=None, timeout=None, content=None):
    calls.append(("POST", url, dict(data or json or {})))
    if url == "https://oauth2.googleapis.com/token":
        if data.get("code") == "synofex-check":
            return R(400 if google_answer["check"] == "invalid_grant" else 401, {"error": google_answer["check"]})
        if data["grant_type"] == "refresh_token":
            return R(200, {"access_token": "yt-access-renewed", "expires_in": 3600})
        return R(200, {"access_token": "yt-access", "refresh_token": "yt-refresh", "expires_in": 3600})
    if url.endswith("/oauth/token/"):
        if data.get("grant_type") == "client_credentials":
            return R(200, {"access_token": "clientcred", "expires_in": 7200})
        return R(200, {"access_token": "tt-access", "refresh_token": "tt-refresh", "expires_in": 7200, "open_id": "bobopen",
                       "scope": "user.info.basic,video.publish"})
    if url.endswith("/creator_info/query/"):
        return R(200, {"data": {"creator_username": "bobclips", "privacy_level_options": ["SELF_ONLY"]}, "error": {"code": "ok"}})
    return R(404, {})
def get(url, params=None, headers=None, timeout=None):
    calls.append(("GET", url, dict(params or {})))
    if url.endswith("/youtube/v3/channels"):
        return R(200, {"items": [{"id": "UCalice", "snippet": {"title": "Alice Channel"}}]})
    return R(404, {})
accounts.httpx.post, accounts.httpx.get = post, get

def start(cl, pf):
    r = cl.get(f"/oauth/{pf}/start")
    loc = urlparse(r.headers.get("location", ""))
    return r, loc, parse_qs(loc.query)

# ---- before anyone saves an app
mine = a.get("/api/my-apps").json()
check("my apps: nothing saved, no server app", {p: (v["own"], v["server"], v["using"]) for p, v in mine.items()},
      {p: (False, False, "") for p in ("youtube", "instagram", "tiktok", "facebook", "bilibili")})
check("my apps: shows the exact address to register", mine["youtube"]["redirect"], BASE + "/oauth/youtube/callback")
check("my apps: shows the permissions to ask for", (mine["tiktok"]["scopes"], "https://www.googleapis.com/auth/youtube.upload" in mine["youtube"]["scopes"]),
      (["user.info.basic", "video.publish"], True))
check("status: nothing can be connected without an app", a.get("/api/status").json()["connect"],
      {"youtube": False, "instagram": False, "tiktok": False, "facebook": False, "bilibili": False})
r, loc, q = start(a, "youtube")
check("Connect without any app says to add your own", "connect_error" in r.headers["location"] and "own" in parse_qs(urlparse(r.headers["location"]).query)["connect_error"][0])

# ---- saving: shapes are checked
bad = [("youtube", "not-a-google-id", YT_SECRET), ("youtube", YT_ID, "short"), ("youtube", YT_ID, "has space in it 1234567890"),
       ("instagram", "12ab", "a" * 32), ("tiktok", TT_KEY, TT_KEY), ("facebook", "1234567890", "x<script>" + "a" * 30),
       ("youtube", YT_ID, ""), ("youtube", "", "")]
for pf, cid, sec in bad:
    r = a.put(f"/api/my-apps/{pf}", json={"client_id": cid, "client_secret": sec}, headers=ORIGIN)
    check(f"refused: {pf} id {cid[:14]!r} secret {sec[:10]!r}", r.status_code, 400)
check("an unknown platform does not exist", a.put("/api/my-apps/myspace", json={"client_id": "1", "client_secret": "2"}, headers=ORIGIN).status_code, 404)
check("nothing was saved by those", a.get("/api/my-apps").json()["youtube"]["own"], False)

r = a.put("/api/my-apps/youtube", json={"client_id": "  " + YT_ID + " ", "client_secret": YT_SECRET}, headers=ORIGIN)
check("alice saves her own YouTube app", (r.status_code, r.json()["youtube"]["own"], r.json()["youtube"]["using"]), (200, True, "own"))
check("the answer has a hint of the id, never the secret", (r.json()["youtube"]["id_hint"].startswith("123456"), YT_SECRET in r.text), (True, False))
f = config.user_dir(alice.id) / "apps.json"
check("kept in alice's own folder", (f.exists(), json.loads(f.read_text())["youtube"]["id"]), (True, YT_ID))
if os.name != "nt":
    check("only the app can read it (mode 600)", oct(f.stat().st_mode & 0o777), "0o600")
check("bob has nothing", b.get("/api/my-apps").json()["youtube"]["own"], False)

# ---- status is per user
check("status: alice can connect YouTube with her app", a.get("/api/status").json()["connect"],
      {"youtube": True, "instagram": False, "tiktok": False, "facebook": False, "bilibili": False})
check("status: bob cannot", b.get("/api/status").json()["connect"]["youtube"], False)
for who, cl in (("alice", a), ("bob", b), ("the admin", adm)):
    texts = cl.get("/api/status").text + cl.get("/api/my-apps").text + cl.get("/api/accounts").text + cl.get("/api/integrations").text
    check(f"no secret anywhere {who} can read", any(s in texts for s in SECRETS), False)
check("the admin's server setup does not show alice's app", YT_ID in adm.get("/api/apps").text, False)

# ---- Origin, and API keys
check("saving from another website is refused", a.put("/api/my-apps/youtube", json={"client_id": YT_ID, "client_secret": YT_SECRET},
                                                     headers={"Origin": "https://evil.example"}).status_code, 403)
check("saving with no Origin or Referer is refused", a.put("/api/my-apps/youtube", json={"client_id": YT_ID, "client_secret": YT_SECRET}).status_code, 403)
check("removing from another website is refused", a.delete("/api/my-apps/youtube", headers={"Origin": "https://evil.example"}).status_code, 403)
check("checking from another website is refused", a.post("/api/my-apps/youtube/test", headers={"Origin": "https://evil.example"}).status_code, 403)
check("still saved after those", a.get("/api/my-apps").json()["youtube"]["own"], True)
KA = a.post("/api/keys", json={"name": "script"}, headers=ORIGIN).json()["key"]
script = TestClient(server.app, base_url=BASE, follow_redirects=False)
H = {"Authorization": "Bearer " + KA}
for method, path in (("GET", "/api/my-apps"), ("PUT", "/api/my-apps/youtube"), ("DELETE", "/api/my-apps/youtube"), ("POST", "/api/my-apps/youtube/test")):
    r = script.request(method, path, headers=H, json={"client_id": YT_ID, "client_secret": "GOCSPX-fromAScriptxxxxxxxxxxxx"} if method == "PUT" else None)
    check(f"an API key is refused on {method} {path}", r.status_code, 403)
check("the key changed nothing", accounts.own_keys(alice.id, "youtube"), (YT_ID, YT_SECRET))

# ---- the cheap check, where the platform has one
google_answer["check"] = "invalid_grant"
check("check: Google accepts the app", a.post("/api/my-apps/youtube/test", headers=ORIGIN).json()["ok"], True)
google_answer["check"] = "invalid_client"
check("check: Google refuses a wrong secret", a.post("/api/my-apps/youtube/test", headers=ORIGIN).json()["ok"], False)
check("check: the secret sent to Google is alice's", calls[-1][2]["client_secret"], YT_SECRET)
check("check: nothing to check before saving", b.post("/api/my-apps/youtube/test", headers=ORIGIN).status_code, 400)

# ---- Connect uses alice's own app, start to finish
calls.clear()
r, loc, q = start(a, "youtube")
check("Connect goes to Google with alice's own client id", (loc.netloc, q["client_id"][0], q["redirect_uri"][0]),
      ("accounts.google.com", YT_ID, BASE + "/oauth/youtube/callback"))
state = q["state"][0]
r2 = b.get("/oauth/youtube/callback", params={"code": "c", "state": state})
check("bob cannot finish alice's sign-in", "connect_error" in r2.headers["location"])
check("...and nothing was sent to Google for it", [c for c in calls if "oauth2" in c[1]], [])
r2 = a.get("/oauth/tiktok/callback", params={"code": "c", "state": state})
check("alice's YouTube state cannot finish a TikTok sign-in", "connect_error" in r2.headers["location"])
back = a.get("/oauth/youtube/callback", params={"code": "code-a", "state": state})
check("alice's own sign-in still finishes (the attempts did not spoil it)", back.headers["location"].startswith("/app/settings/apps?connected=youtube"))
ex = next(c for c in calls if c[1] == "https://oauth2.googleapis.com/token")
check("the code is exchanged with alice's own id and secret", (ex[2]["client_id"], ex[2]["client_secret"], ex[2]["grant_type"]),
      (YT_ID, YT_SECRET, "authorization_code"))
check("the state is used up", "connect_error" in a.get("/oauth/youtube/callback", params={"code": "c", "state": state}).headers["location"])
la = a.get("/api/accounts").json()
check("the account is alice's, made with her own app", [(x["name"], x["app"], x["reconnect"]) for x in la], [("Alice Channel", "own", False)])
check("bob has no accounts", b.get("/api/accounts").json(), [])
with ctx.as_user(alice.id):
    raw = accounts.get(la[0]["id"])
check("the account records which app it used", (raw["app"], raw["app_id"], raw["owner"]), ("own", YT_ID, alice.id))

# ---- the server gets a Google app too: alice's account keeps using hers
r = adm.put("/api/apps", json={"platform": "youtube", "client_id": "server-google-id.apps", "client_secret": "server-google-secret-xyz"}, headers=ORIGIN)
check("admin saves the server's Google app", r.status_code, 200)
check("alice's Connect still uses her own app", start(a, "youtube")[2]["client_id"][0], YT_ID)
check("bob now connects with the server's app", start(b, "youtube")[2]["client_id"][0], "server-google-id.apps")
check("status: bob can connect YouTube now", b.get("/api/status").json()["connect"]["youtube"], True)

def renew(uid, aid, as_who=None):
    """A sign-in renewed in the background, the way posting does it: on another thread, owner named outright."""
    out = {}
    def run():
        try:
            acc = accounts.get(aid, uid=uid)
            acc["expires"] = 0
            if as_who:
                with ctx.as_user(as_who):
                    out["token"] = accounts._yt_token(acc)
            else:
                out["token"] = accounts._yt_token(acc)
        except Exception as e:  # noqa: BLE001
            out["error"] = e
    t = threading.Thread(target=run); t.start(); t.join()
    return out
calls.clear()
got = renew(alice.id, la[0]["id"])
ref = [c for c in calls if c[1] == "https://oauth2.googleapis.com/token"]
check("renewal (no request, another thread) uses alice's app, not the server's", (got.get("token"), ref[0][2]["client_id"], ref[0][2]["client_secret"]),
      ("yt-access-renewed", YT_ID, YT_SECRET))
calls.clear()
got = renew(alice.id, la[0]["id"], as_who=bob.id)
ref = [c for c in calls if c[1] == "https://oauth2.googleapis.com/token"]
check("...even when the thread happens to run as someone else", ref[0][2]["client_secret"], YT_SECRET)
with ctx.as_user(alice.id):
    check("the renewed token is saved in alice's folder", accounts.get(la[0]["id"])["access_token"], "yt-access-renewed")
with ctx.as_user(bob.id):
    check("...not in bob's", accounts.list_accounts(), [])

# bob connects through the server's app, and renews through it
calls.clear()
_, loc, q = start(b, "youtube")
b.get("/oauth/youtube/callback", params={"code": "code-b", "state": q["state"][0]})
lb = b.get("/api/accounts").json()
check("bob's account was made with the server's app", [x["app"] for x in lb], ["server"])
ex = next(c for c in calls if c[1] == "https://oauth2.googleapis.com/token")
check("bob's code is exchanged with the server's secret", ex[2]["client_secret"], "server-google-secret-xyz")
calls.clear()
renew(bob.id, lb[0]["id"])
check("bob's renewal uses the server's app", [c[2]["client_secret"] for c in calls if "oauth2" in c[1]], ["server-google-secret-xyz"])

# ---- a new secret for the same app keeps the account; renewal uses the new secret
r = a.put("/api/my-apps/youtube", json={"client_id": "", "client_secret": YT_SECRET_2}, headers=ORIGIN)
check("a new secret alone keeps the saved id", (r.status_code, accounts.own_keys(alice.id, "youtube")), (200, (YT_ID, YT_SECRET_2)))
check("same app: the account still works", a.get("/api/accounts").json()[0]["reconnect"], False)
calls.clear()
renew(alice.id, la[0]["id"])
check("renewal uses the new secret", [c[2]["client_secret"] for c in calls if "oauth2" in c[1]], [YT_SECRET_2])

# ---- a state started with alice's app cannot finish after she changed it
_, loc, q = start(a, "youtube")
a.put("/api/my-apps/youtube", json={"client_id": "999999999999-anotheralicegoogle.apps.googleusercontent.com", "client_secret": YT_SECRET}, headers=ORIGIN)
calls.clear()
r = a.get("/oauth/youtube/callback", params={"code": "c", "state": q["state"][0]})
check("a sign-in started with the old app is refused after a change", ("connect_error" in r.headers["location"], calls), (True, []))
check("a different app: accounts made with the old one need reconnecting", a.get("/api/accounts").json()[0]["reconnect"], True)
calls.clear()
got = renew(alice.id, la[0]["id"])
check("...and are never renewed with another app", (type(got.get("error")).__name__, calls), ("NeedsReconnect", []))
# connect again: the account is fine again
_, loc, q = start(a, "youtube")
a.get("/oauth/youtube/callback", params={"code": "c2", "state": q["state"][0]})
check("connecting again clears it", [(x["app"], x["reconnect"]) for x in a.get("/api/accounts").json()], [("own", False)])

# ---- removing her app: accounts need reconnecting, never switched to the server's
r = a.delete("/api/my-apps/youtube", headers=ORIGIN)
check("alice removes her app", (r.status_code, r.json()["reconnect"], r.json()["apps"]["youtube"]["own"]), (200, 1, False))
check("the secret is gone from her folder", YT_SECRET in f.read_text(), False)
la = a.get("/api/accounts").json()
check("her account is marked as needing reconnect", [(x["app"], x["reconnect"]) for x in la], [("own", True)])
calls.clear()
got = renew(alice.id, la[0]["id"])
check("renewing it fails with a clear reason, and the server's app is not used", (type(got.get("error")).__name__, calls), ("NeedsReconnect", []))
with ctx.as_user(alice.id):
    try:
        accounts.youtube_upload(accounts.get(la[0]["id"]), config.DATA_DIR / "none.mp4", "t", "d", [], "public")
        msg = ""
    except accounts.NeedsReconnect as e:
        msg = str(e)
check("posting to it says to reconnect", "reconnect" in msg)
check("bob's account (server app) is untouched", b.get("/api/accounts").json()[0]["reconnect"], False)
check("status: alice can still connect YouTube, through the server's app now", (a.get("/api/status").json()["connect"]["youtube"],
      a.get("/api/my-apps").json()["youtube"]["using"]), (True, "server"))
check("removing again is harmless", a.delete("/api/my-apps/youtube", headers=ORIGIN).json()["reconnect"], 0)

# ---- TikTok: bob's own app, exchanged and renewed with his secret
r = b.put("/api/my-apps/tiktok", json={"client_id": TT_KEY, "client_secret": TT_SECRET}, headers=ORIGIN)
check("bob saves his own TikTok app", r.json()["tiktok"]["own"], True)
check("check: TikTok accepts the app", b.post("/api/my-apps/tiktok/test", headers=ORIGIN).json()["ok"], True)
check("check: Instagram cannot be checked before Connect", b.put("/api/my-apps/instagram", json={"client_id": "1234567890", "client_secret": "b" * 32},
      headers=ORIGIN).status_code == 200 and b.post("/api/my-apps/instagram/test", headers=ORIGIN).json()["ok"] is None)
calls.clear()
_, loc, q = start(b, "tiktok")
check("TikTok Connect uses bob's client key", q["client_key"][0], TT_KEY)
b.get("/oauth/tiktok/callback", params={"code": "tc", "state": q["state"][0]})
ex = next(c for c in calls if c[1].endswith("/oauth/token/"))
check("TikTok code exchanged with bob's secret", (ex[2]["client_key"], ex[2]["client_secret"]), (TT_KEY, TT_SECRET))
tt = next(x for x in b.get("/api/accounts").json() if x["platform"] == "tiktok")
calls.clear()
def tt_renew():
    acc = accounts.get(tt["id"], uid=bob.id); acc["expires"] = 0
    accounts._tt_token(acc)
th = threading.Thread(target=tt_renew); th.start(); th.join()
check("TikTok renewal uses bob's app", [(c[2]["client_key"], c[2]["client_secret"]) for c in calls if c[1].endswith("/oauth/token/")], [(TT_KEY, TT_SECRET)])

print("ALL PASSED" if not fails else f"{len(fails)} failed")
import shutil; db.engine.dispose(); shutil.rmtree(os.environ["SYNOFEX_DATA"], ignore_errors=True)
sys.exit(1 if fails else 0)
