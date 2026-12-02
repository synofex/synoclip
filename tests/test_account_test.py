"""Test connection: read-only checks that a connected account can post, the plain-language explanation of each known
problem, and posting that stops at once on a permanent problem but tries again on a passing one. The platforms are
replaced by stand-ins, so nothing leaves this machine."""
import json, os, sys, tempfile, time
os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-acctest-")
os.environ.update(DATABASE_URL="", SYNOFEX_PUBLIC_URL="https://clips.example.com",                   GOOGLE_CLIENT_ID="", GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="", SYNOFEX_IG_APP_ID="", SYNOFEX_IG_APP_SECRET="",
                  SYNOFEX_TIKTOK_CLIENT_KEY="", SYNOFEX_TIKTOK_CLIENT_SECRET="", SYNOFEX_FB_APP_ID="", SYNOFEX_FB_APP_SECRET="",
                  SYNOFEX_AI_KEY="")
sys.path.insert(0, ".")
from urllib.parse import parse_qs, urlparse
import httpx
from fastapi.testclient import TestClient
from post_fixture import send_reviewed_fixture
from studio import accounts, acctest, auth, config, ctx, db, server
db.init()
fails = []
def check(n, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}")); ok or fails.append(n)

BASE = "https://clips.example.com"
ORIGIN = {"Origin": BASE}
def person(email):
    u, _ = auth._create(email, email.split("@")[0], password_hash="x")
    cl = TestClient(server.app, base_url=BASE, follow_redirects=False)
    cl.cookies.set(auth.COOKIE, auth.start_session(u.id))
    return u, cl
alice, a = person("alice@example.com")
bob, b = person("bob@example.com")

YT_ID, YT_SECRET = "123456789012-alicegoogleclient01.apps.googleusercontent.com", "GOCSPX-aliceSecretValue0123456789"
IG_ID, IG_SECRET = "1234567890123", "igsecretvalue0123456789abcdef01"
FB_ID, FB_SECRET = "9876543210123", "fbsecretvalue0123456789abcdef01"
TT_KEY, TT_SECRET = "awalicetiktokkey", "aliceTikTokSecretValue0123456789"
TOKENS = {"yt": "ya29.yt-access-SECRET-token", "ytr": "1//yt-refresh-SECRET-token", "ig": "IGAAig-SECRET-token-value",
          "fb": "EAAfb-page-SECRET-token-value", "fbu": "EAAfb-user-SECRET-token-value", "tt": "act.tt-SECRET-access",
          "ttr": "rft.tt-SECRET-refresh"}
SECRETS = (YT_SECRET, IG_SECRET, FB_SECRET, TT_SECRET, *TOKENS.values(), "tt-new-access-SECRET", "rft.tt-new-refresh-SECRET")
for pf, cid, sec in (("youtube", YT_ID, YT_SECRET), ("instagram", IG_ID, IG_SECRET), ("facebook", FB_ID, FB_SECRET), ("tiktok", TT_KEY, TT_SECRET)):
    r = a.put(f"/api/my-apps/{pf}", json={"client_id": cid, "client_secret": sec}, headers=ORIGIN)
    check(f"alice saves her own {pf} app", r.status_code, 200)

def add(acc):
    accounts._put(dict(acc, owner=alice.id, app="own", added=time.time()))
add({"id": "yt_UC1", "platform": "youtube", "name": "Alice Channel", "refresh_token": TOKENS["ytr"], "access_token": TOKENS["yt"],
     "expires": time.time() + 3000, "app_id": YT_ID})
add({"id": "ig_17841", "platform": "instagram", "name": "@alice", "user_id": "17841", "token": TOKENS["ig"], "token_time": time.time(), "app_id": IG_ID})
add({"id": "fb_555", "platform": "facebook", "name": "Alice Page", "page_id": "555", "token": TOKENS["fb"], "token_time": time.time(),
     "user_token": TOKENS["fbu"], "tasks": ["CREATE_CONTENT"], "app_id": FB_ID})
add({"id": "tt_open1", "platform": "tiktok", "name": "@alicetok", "open_id": "open1", "access_token": TOKENS["tt"], "refresh_token": TOKENS["ttr"],
     "expires": time.time() + 3000, "app_id": TT_KEY})

# ---- the platforms, as stand-ins whose answers each test can change
class R:
    def __init__(self, code, data=None):
        self.status_code, self._d, self.headers, self.text = code, data, {}, json.dumps(data)
    def json(self):
        return self._d
P = {}   # url key -> (status, json) override
calls = []
def default():
    P.clear()
    P.update({
        "google_token": (200, {"access_token": TOKENS["yt"], "expires_in": 3600}),
        "tokeninfo": (200, {"scope": "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly", "expires_in": 3500}),
        "channels": (200, {"items": [{"id": "UC1", "snippet": {"title": "Alice Channel"}, "status": {"isLinked": True, "longUploadsStatus": "allowed", "privacyStatus": "public"}}]}),
        "ig_me": (200, {"user_id": "17841", "username": "alice", "account_type": "MEDIA_CREATOR"}),
        "ig_limit": (200, {"data": [{"quota_usage": 3, "config": {"quota_total": 100, "quota_duration": 86400}}]}),
        "ig_refresh": (200, {"access_token": TOKENS["ig"], "expires_in": 5184000}),
        "fb_page": (200, {"id": "555", "name": "Alice Page"}),
        "fb_perms": (200, {"data": [{"permission": p, "status": "granted"} for p in ("pages_show_list", "pages_read_engagement", "pages_manage_posts", "read_insights", "public_profile")]}),
        "fb_accounts": (200, {"data": [{"id": "555", "tasks": ["ANALYZE", "CREATE_CONTENT", "MODERATE"]}]}),
        "fb_debug": (200, {"data": {"is_valid": True, "app_id": FB_ID, "scopes": ["pages_show_list", "pages_read_engagement", "pages_manage_posts"]}}),
        "tt_token": (200, {"access_token": "tt-new-access-SECRET", "refresh_token": "rft.tt-new-refresh-SECRET", "expires_in": 86400,
                           "open_id": "open1", "scope": "user.info.basic,video.publish"}),
        "tt_creator": (200, {"data": {"creator_username": "alicetok", "privacy_level_options": ["PUBLIC_TO_EVERYONE", "SELF_ONLY"],
                                      "max_video_post_duration_sec": 600}, "error": {"code": "ok", "message": ""}}),
    })
default()
def key(url):
    if url == "https://oauth2.googleapis.com/token": return "google_token"
    if url.startswith("https://oauth2.googleapis.com/tokeninfo"): return "tokeninfo"
    if url.endswith("/youtube/v3/channels"): return "channels"
    if url.endswith("/refresh_access_token"): return "ig_refresh"
    if url.startswith(accounts.IG) and url.endswith("/me"): return "ig_me"
    if url.endswith("/content_publishing_limit"): return "ig_limit"
    if url.endswith("/me/permissions"): return "fb_perms"
    if url.endswith("/me/accounts"): return "fb_accounts"
    if url.endswith("/debug_token"): return "fb_debug"
    if url.startswith(accounts.FB) and url.endswith("/555"): return "fb_page"
    if url.endswith("/oauth/token/"): return "tt_token"
    if url.endswith("/creator_info/query/"): return "tt_creator"
    return ""
def answer(method, url, **kw):
    calls.append((method, url))
    k = key(url)
    if k not in P:
        return R(404, {"error": {"message": "not in the stand-in"}})
    v = P[k]
    if isinstance(v, Exception):
        raise v
    return R(*v)
def post(url, data=None, json=None, headers=None, params=None, timeout=None, content=None):
    return answer("POST", url)
def get(url, params=None, headers=None, timeout=None):
    return answer("GET", url)
httpx.post, httpx.get = post, get
def meta_err(code, msg, sub=None):
    return (400, {"error": {"message": msg, "type": "OAuthException", "code": code, **({"error_subcode": sub} if sub else {}), "fbtrace_id": "Abc"}})
WRITES = ("/media", "/media_publish", "/video_reels", "/videos", "/video/init/", "/upload")

def test(cl, aid):
    return cl.post(f"/api/accounts/{aid}/test", headers=ORIGIN)
def leaks(text):
    return [s for s in SECRETS if s in text]

# ---- each platform's success
yt_calls = []
for aid, want_fact in (("yt_UC1", "Alice Channel"), ("ig_17841", "97 of 100"), ("fb_555", "Alice Page"), ("tt_open1", "@alicetok")):
    calls.clear()
    auth._attempts.clear()
    r = test(a, aid)
    d = r.json()
    check(f"{aid}: ready to post", (r.status_code, d["ok"], "problem" in d), (200, True, False))
    check(f"{aid}: the facts shown", want_fact in json.dumps(d["facts"]))
    check(f"{aid}: every check passed", all(c["ok"] for c in d["checks"]) and len(d["checks"]) >= 2)
    check(f"{aid}: nothing posted (only reads and sign-in renewal)", [c for c in calls if any(w in c[1] for w in WRITES)], [])
    check(f"{aid}: no token or secret in the answer", leaks(r.text), [])
    if aid == "yt_UC1":
        check("YouTube: the sign-in is renewed first", calls[0], ("POST", "https://oauth2.googleapis.com/token"))
yt = accounts.get("yt_UC1", uid=alice.id)
check("the result is kept on the account (no tokens in it)", (yt["last_test"]["ok"], leaks(json.dumps(yt["last_test"]))), (True, []))
lst = a.get("/api/accounts").text
check("the account list shows the last test, never a token", ('"last_test"' in lst, leaks(lst)), (True, []))
check("GET gives the last result back without asking the platform", a.get("/api/accounts/yt_UC1/test").json()["ok"], True)
check("TikTok: the new refresh token is kept", accounts.get("tt_open1", uid=alice.id)["refresh_token"], "rft.tt-new-refresh-SECRET")

# ---- permissions: extras are fine, a missing required one is not, a missing optional one is a note
def run(aid):
    auth._attempts.clear()
    return test(a, aid).json()
P["tokeninfo"] = (200, {"scope": "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly https://www.googleapis.com/auth/youtube.force-ssl openid"})
d = run("yt_UC1")
check("YouTube: extra scopes still pass", d["ok"])
check("YouTube: extras shown as a neutral line", any(c.get("info") and "not used, fine" in c["detail"] for c in d["checks"]))
P["tokeninfo"] = (200, {"scope": "https://www.googleapis.com/auth/youtube.upload"})
d = run("yt_UC1")
check("YouTube: missing optional youtube.readonly still passes", d["ok"])
check("...with an info line naming it", any(c.get("info") and "youtube.readonly" in c["detail"] for c in d["checks"]))
P["tokeninfo"] = (200, {"scope": "https://www.googleapis.com/auth/youtube.force-ssl"})
check("YouTube: youtube.force-ssl covers uploading", run("yt_UC1")["ok"])
P["tokeninfo"] = (200, {"scope": "https://www.googleapis.com/auth/youtube.readonly"})
d = run("yt_UC1")
check("YouTube: missing youtube.upload fails", (d["ok"], d["problem"]["code"], "youtube.upload" in d["problem"]["title"]), (False, "missing_permission", True))
check("...the fix says where to add it and to tick every box", "Data access" in " ".join(d["problem"]["fix"]) and "tick every box" in " ".join(d["problem"]["fix"]))
check("...and offers Reconnect", d["problem"]["reconnect"])
default()
P["fb_perms"] = (200, {"data": [{"permission": p, "status": "granted"} for p in ("pages_show_list", "pages_read_engagement", "pages_manage_posts", "pages_manage_metadata", "read_insights")]})
d = run("fb_555")
check("Facebook: extra permission pages_manage_metadata still passes", (d["ok"], any("pages_manage_metadata" in c["detail"] for c in d["checks"] if c.get("info"))), (True, True))
P["fb_perms"] = (200, {"data": [{"permission": p, "status": "granted"} for p in ("pages_show_list", "pages_read_engagement", "pages_manage_posts")]})
d = run("fb_555")
check("Facebook: missing optional read_insights passes with an info line", (d["ok"], any(c.get("info") and "read_insights" in c["detail"] for c in d["checks"])), (True, True))
P["fb_perms"] = (200, {"data": [{"permission": "pages_show_list", "status": "granted"}, {"permission": "pages_read_engagement", "status": "granted"},
                                {"permission": "pages_manage_posts", "status": "declined"}]})
d = run("fb_555")
check("Facebook: declined pages_manage_posts fails, named", (d["ok"], d["problem"]["code"], "pages_manage_posts" in d["problem"]["title"]), (False, "missing_permission", True))
fx = " ".join(d["problem"]["fix"])
check("...the fix names the use case and the Login for Business configuration", "Manage everything on your Page" in fx and "Configurations" in fx and "Edit permissions" in fx)
check("...with a link to her own app in Meta for Developers", any(l["url"] == f"https://developers.facebook.com/apps/{FB_ID}/" for l in d["problem"]["links"]))
default()
P["tt_token"] = (200, dict(P["tt_token"][1], scope="user.info.basic,user.info.profile,video.publish,video.list"))
check("TikTok: extra scopes still pass", run("tt_open1")["ok"])
P["tt_token"] = (200, dict(P["tt_token"][1], scope="user.info.basic"))
d = run("tt_open1")
check("TikTok: missing video.publish fails", (d["ok"], d["problem"]["code"]), (False, "missing_permission"))
default()

P["fb_perms"] = meta_err(190, "Error validating access token: Session has expired.")
check("Facebook: an expired personal sign-in falls back to checking the Page token itself", run("fb_555")["ok"])
P["fb_debug"] = (200, {"data": {"is_valid": False, "app_id": FB_ID, "error": {"message": "Session has been invalidated"}}})
d = run("fb_555")
check("...and an invalid Page token then says Reconnect", (d["ok"], d["problem"]["code"]), (False, "reconnect"))
default()

# ---- Facebook without a stored sign-in: the Page token is checked with the app's own token
acc = accounts.get("fb_555", uid=alice.id); acc.pop("user_token"); accounts._put(acc)
calls.clear()
d = run("fb_555")
check("Facebook: without a user sign-in, debug_token with the app checks the Page", (d["ok"], any(c[1].endswith("/debug_token") for c in calls)), (True, True))
P["fb_debug"] = (200, {"data": {"is_valid": True, "app_id": FB_ID, "scopes": ["pages_show_list", "pages_read_engagement"]}})
check("...and finds a missing permission", run("fb_555")["problem"]["code"], "missing_permission")
acc = accounts.get("fb_555", uid=alice.id); acc["tasks"] = ["ANALYZE"]; accounts._put(acc)
default()
d = run("fb_555")
check("Facebook: a Page role without CREATE_CONTENT is explained", (d["ok"], d["problem"]["code"], "Page admin" in d["problem"]["why"]), (False, "account_problem", True))
acc = accounts.get("fb_555", uid=alice.id); acc.update(user_token=TOKENS["fbu"], tasks=["CREATE_CONTENT"]); accounts._put(acc)

# ---- each known failure gives the right problem and fix
cases = [
    ("yt_UC1", "google_token", (400, {"error": "invalid_grant", "error_description": "Token has been expired or revoked."}), "reconnect"),
    ("yt_UC1", "google_token", (401, {"error": "invalid_client", "error_description": "The OAuth client was deleted."}), "app_keys"),
    ("yt_UC1", "channels", (403, {"error": {"code": 403, "message": "The request cannot be completed because you have exceeded your quota.", "errors": [{"reason": "quotaExceeded"}]}}), "rate_limit"),
    ("yt_UC1", "channels", (403, {"error": {"code": 403, "message": "YouTube Data API v3 has not been used in project 1 before or it is disabled.", "errors": [{"reason": "accessNotConfigured"}]}}), "api_disabled"),
    ("yt_UC1", "channels", (200, {"items": []}), "account_problem"),
    ("yt_UC1", "channels", httpx.ConnectTimeout("timed out"), "network"),
    ("yt_UC1", "channels", (503, {"error": {"code": 503, "message": "Backend Error"}}), "platform_down"),
    ("ig_17841", "ig_me", meta_err(190, "Error validating access token: Session has expired on Tuesday."), "reconnect"),
    ("ig_17841", "ig_me", (200, {"user_id": "17841", "username": "alice", "account_type": "PERSONAL"}), "ig_personal"),
    ("ig_17841", "ig_me", (400, {"error_type": "OAuthException", "code": 400, "error_message": "Invalid platform app"}), "invalid_app"),
    ("ig_17841", "ig_me", meta_err(10, "Application does not have permission for this action"), "missing_permission"),
    ("ig_17841", "ig_me", meta_err(200, "Insufficient developer role: the user is not an Instagram tester"), "app_dev"),
    ("ig_17841", "ig_limit", (200, {"data": [{"quota_usage": 100, "config": {"quota_total": 100}}]}), "rate_limit"),
    ("ig_17841", "ig_me", meta_err(4, "Application request limit reached"), "rate_limit"),
    ("fb_555", "fb_page", meta_err(190, "Error validating access token: The user has not authorized application 1."), "reconnect"),
    ("fb_555", "fb_page", meta_err(101, "Error validating client secret."), "app_keys"),
    ("fb_555", "fb_page", meta_err(190, "Invalid OAuth access token."), "reconnect"),
    ("tt_open1", "tt_token", (400, {"error": "invalid_grant", "error_description": "Refresh token is invalid or expired."}), "reconnect"),
    ("tt_open1", "tt_token", (401, {"error": "invalid_client", "error_description": "Client key or secret is incorrect."}), "app_keys"),
    ("tt_open1", "tt_creator", (401, {"data": {}, "error": {"code": "access_token_invalid", "message": "The access token is invalid or not found."}}), "reconnect"),
    ("tt_open1", "tt_creator", (403, {"data": {}, "error": {"code": "scope_not_authorized", "message": "The user did not authorize the scope."}}), "missing_permission"),
    ("tt_open1", "tt_creator", (429, {"data": {}, "error": {"code": "rate_limit_exceeded", "message": "API rate limit exceeded."}}), "rate_limit"),
    ("tt_open1", "tt_creator", (403, {"data": {}, "error": {"code": "spam_risk_too_many_posts", "message": "Daily post cap reached."}}), "rate_limit"),
]
for aid, k, ans, want in cases:
    default(); P[k] = ans
    d = run(aid)
    pb = d.get("problem") or {}
    check(f"{aid} {k} {str(ans)[:60]!r} -> {want}", (d["ok"], pb.get("code")), (False, want))
    check(f"  ...has a title, why and numbered fix steps", bool(pb.get("title") and pb.get("why") and pb.get("fix")))
    check(f"  ...no secret in it", leaks(json.dumps(d)), [])
default()
fix = {c: acctest.problem(c, "instagram", {"app": "own", "app_id": IG_ID}) for c in ("reconnect", "invalid_app", "app_dev", "ig_personal", "app_keys", "rate_limit", "network")}
check("Reconnect for an expired sign-in", fix["reconnect"]["reconnect"] and "Reconnect" in fix["reconnect"]["fix"][0])
check("Invalid platform app: use the Instagram app ID, not the Facebook one", "Instagram app ID" in " ".join(fix["invalid_app"]["fix"]))
check("App in development: add as tester, or publish/submit review", "tester" in " ".join(fix["app_dev"]["fix"]) and "App Review" in " ".join(fix["app_dev"]["fix"]))
check("Personal Instagram: switch to Professional", "professional" in " ".join(fix["ig_personal"]["fix"]).lower())
check("Keys changed: update your own app's keys", "Replace keys" in " ".join(fix["app_keys"]["fix"]))
check("Limits and network trouble are temporary", (fix["rate_limit"]["permanent"], fix["network"]["permanent"], fix["reconnect"]["permanent"]), (False, False, True))
check("an account on the server's app is told to ask whoever runs it", acctest.SERVER_APP_STEP in acctest.problem("missing_permission", "facebook", {"app": "server"})["fix"])
check("a scrubbed message keeps no token", acctest.scrub(f"failed: access_token={TOKENS['fb']}&x=1 Bearer {TOKENS['yt']} {FB_ID}|{FB_SECRET}"), lambda s: not leaks(s))
check("TikTok: an app not yet reviewed passes, with a notice", (lambda d: (d["ok"], d.get("notice", {}).get("code")))(
    (P.__setitem__("tt_creator", (200, {"data": {"creator_username": "alicetok", "privacy_level_options": ["SELF_ONLY"]}, "error": {"code": "ok"}})), run("tt_open1"))[1]),
    (True, "app_unaudited"))
default()
acc = accounts.get("yt_UC1", uid=alice.id); acc["reconnect"] = True; accounts._put(acc)
check("an account whose app was replaced says Reconnect", run("yt_UC1")["problem"]["code"], "reconnect")
acc["reconnect"] = False; accounts._put(acc)

# ---- owner only, Origin, API keys, throttle
auth._attempts.clear()
check("another user's account is not found", (test(b, "yt_UC1").status_code, b.get("/api/accounts/yt_UC1/test").status_code), (404, 404))
check("an unknown account is not found", test(a, "yt_nope").status_code, 404)
check("from another website it is refused", a.post("/api/accounts/yt_UC1/test", headers={"Origin": "https://evil.example"}).status_code, 403)
KA = a.post("/api/keys", json={"name": "script"}, headers=ORIGIN).json()["key"]
script = TestClient(server.app, base_url=BASE, follow_redirects=False)
check("an API key is refused", script.post("/api/accounts/yt_UC1/test", headers={"Authorization": "Bearer " + KA}).status_code, 403)
auth._attempts.clear()
codes = [test(a, "yt_UC1").status_code for _ in range(11)]
check("throttled: 10 tests per 10 minutes", (codes[:10].count(200), codes[10]), (10, 429))
auth._attempts.clear()
r = a.post("/api/accounts/test?platform=facebook", headers=ORIGIN)
check("Test all: one result per account of that platform", (r.status_code, [x["account"]["id"] for x in r.json()["results"]]), (200, ["fb_555"]))
check("Test all: an unknown platform is refused", a.post("/api/accounts/test?platform=myspace", headers=ORIGIN).status_code, 404)
check("Test all: no secret in it", leaks(r.text), [])

# ---- Connect runs the test straight away
auth._attempts.clear()
loc = urlparse(a.get("/oauth/youtube/start").headers["location"])
st = parse_qs(loc.query)["state"][0]
P["google_token"] = (200, {"access_token": TOKENS["yt"], "refresh_token": TOKENS["ytr"], "expires_in": 3600})
P["channels"] = (200, {"items": [{"id": "UC2", "snippet": {"title": "Second Channel"}, "status": {"isLinked": True}}]})
r = a.get("/oauth/youtube/callback", params={"code": "c", "state": st})
q = parse_qs(urlparse(r.headers["location"]).query)
check("after Connect the page is told which account was tested", (q.get("connected"), q.get("tested")), (["youtube"], ["yt_UC2"]))
check("...and the result is ready for it", a.get("/api/accounts/yt_UC2/test").json()["ok"], True)
default()

# ---- posting: permanent problems stop at once and carry the explanation; passing ones are tried again
from studio import posting, jobs
jd = config.user_dir(alice.id) / "jobs" / "job-acct0001"
(jd / "clips").mkdir(parents=True)
(jd / "job.json").write_text(json.dumps({"id": "job-acct0001", "user": alice.id, "dir": str(jd), "status": "done", "creator": None,
                                         "created": time.time(), "options": {}, "source": {"type": "file"},
                                         "clips": [{"id": "c1", "status": "done", "file": "c1.mp4", "title": "A clip"}]}), encoding="utf-8")
(jd / "clips" / "c1.mp4").write_bytes(b"\x00" * 1000)
jobs.load_user(alice.id)
def post_with(err, aid="fb_555"):
    def boom(*x, **k):
        raise err
    accounts.facebook_upload = accounts.youtube_upload = accounts.tiktok_upload = accounts.instagram_upload = boom
    with ctx.as_user(alice.id):
        job = jobs.get("job-acct0001")
        posting._posts[:] = [p for p in posting._posts if p["user"] != alice.id]
        p = posting.enqueue(job, job["clips"][0], [aid], now=True)[0]
        p["status"] = "posting"
        send_reviewed_fixture(p)
    return p
p = post_with(ValueError("Publishing on Facebook: (#200) Requires pages_manage_posts permission to manage the object"))
check("a missing permission: the post waits (needs a fix) and is tried again in 24 hours, not failed",
      (p["status"], p["tries"], p.get("needs_action"), 23 * 3600 < p["due_at"] - time.time() <= 24 * 3600 + 60), ("scheduled", 1, True, True))
check("...with the explanation on the post", (p["problem"]["code"], "pages_manage_posts" in p["problem"]["title"], bool(p["problem"]["fix"])), ("missing_permission", True, True))
with ctx.as_user(alice.id):
    ov = posting.overview()
    clip = jobs.get("job-acct0001")["clips"][0]
check("the schedule shows it", any(x.get("problem", {}).get("code") == "missing_permission" for x in ov["posts"]))
check("the clip card shows it", any((v.get("problem") or {}).get("code") == "missing_permission" for v in clip["posts"].values()))
p = post_with(RuntimeError(f"Starting the Instagram post failed (400): {{\"error\":{{\"message\":\"Invalid platform app\"}}}} access_token={TOKENS['ig']}"), "ig_17841")
check("Invalid platform app: waits for the fix", (p["status"], p["problem"]["code"], p.get("needs_action")), ("scheduled", "invalid_app", True))
check("...and the stored error has no token", leaks(json.dumps(p)), [])
p = post_with(accounts.NeedsReconnect("Alice Channel needs reconnecting"), "yt_UC1")
check("app replaced: waits, says Reconnect", (p["status"], p["problem"]["code"], p.get("needs_action")), ("scheduled", "reconnect", True))
with ctx.as_user(alice.id):
    woke = posting.wake_account("yt_UC1")
check("...and a reconnect (Test connection passing) tries it again within a minute", (woke >= 1, p["due_at"] - time.time() <= 31), (True, True))
pp = {"tries": 0}
steps = []
for _ in range(9):
    pp["tries"] += 1
    w = posting._cooldown(pp, {"code": "platform_down"})
    steps.append(None if w is None else w // 60)
check("the owner's rule: a refused post is tried 3 times in all, 24 hours apart, then it fails",
      steps[:3], [1440, 1440, None])
p = post_with(httpx.ReadTimeout("timed out"))
check("a timeout before anything was sent is tried again in 24 hours", (p["status"], p["problem"]["code"], 23 * 3600 < p["due_at"] - time.time() <= 24 * 3600 + 60), ("scheduled", "network", True))
p = post_with(RuntimeError("Starting the TikTok post failed (rate_limit_exceeded): too many requests"), "tt_open1")
check("a rate limit is tried again later", (p["status"], p["problem"]["code"], p["due_at"] - time.time() > 1800), ("scheduled", "rate_limit", True))
# seen live: a post hit Meta's hourly limit three times and was marked failed
lim = RuntimeError('Checking the Instagram upload failed (403): {"error":{"message":"(#4) Application request limit reached","code":4}}')
def boom_lim(*x, **k):
    raise lim
accounts.instagram_upload = boom_lim
for _ in range(5):
    p["status"] = "posting"
    with ctx.as_user(alice.id):
        send_reviewed_fixture(p)
check("a platform's limit never uses up the post's three tries: still waiting after 6 limits",
      (p["status"], p["problem"]["code"], p["tries"] <= 1, p.get("limit_waits", 0) >= 5), ("scheduled", "rate_limit", True, True))
p = post_with(RuntimeError("Uploading to YouTube failed (500): backend error"), "yt_UC1")
check("a platform error is tried again", (p["status"], p["problem"]["code"]), ("scheduled", "platform_down"))
with ctx.as_user(alice.id):
    p["status"] = "failed"; posting.retry(p["id"])
check("Retry clears the old explanation", (p["status"], p.get("problem")), ("scheduled", None))

# ---- seen live: Instagram refusing every publish on one account with "Fatal" 2207085
live_err = RuntimeError('Publishing on Instagram failed (400): {"error":{"message":"Fatal","code":-1,"type":"OAuthException",'
                        '"error_subcode":2207085,"is_transient":false,"error_user_msg":"An internal server error occurred. Please try again later."}}')
pb = acctest.explain("instagram", live_err)
check("Instagram 2207085 is explained as this account's problem, not 'Instagram is having trouble'",
      (pb["code"], pb["permanent"], pb["reconnect"], any("confirm it's you" in f for f in pb["fix"])), ("ig_refused", True, True, True))

# ---- Meta's hourly call limit (seen live: "(#4) Application request limit reached")
class _H(R):
    def __init__(self, code, data, headers):
        super().__init__(code, data); self.headers = headers
accounts._meta_use.update(pct=0.0, at=0.0)
accounts._meta_meter(_H(200, {}, {"x-app-usage": '{"call_count":42,"total_cputime":5,"total_time":7}'}))
check("Meta's usage report is read (42% used is not busy)", (accounts._meta_use["pct"], accounts.meta_busy()), (42.0, False))
accounts._meta_meter(_H(200, {}, {"x-app-usage": '{"call_count":91,"total_cputime":10,"total_time":12}'}))
check("...91% used: Facebook and Instagram posting waits", accounts.meta_busy(), True)
accounts._meta_use.update(pct=0.0, at=0.0)
accounts._meta_meter(_H(403, {"error": {"message": "(#4) Application request limit reached", "code": 4}}, {}))
check("...hitting the limit itself also makes it wait", accounts.meta_busy(), True)
accounts._meta_use.update(pct=0.0, at=0.0)
check("status checks back off: 10 s, 15, 20, then 30, about 15 minutes in all",
      (list(accounts._wait_steps())[:5], sum(accounts._wait_steps()) >= 900), ([10, 15, 20, 30, 30], True))

print("ALL PASSED" if not fails else f"{len(fails)} failed")
import shutil; db.engine.dispose(); shutil.rmtree(os.environ["SYNOFEX_DATA"], ignore_errors=True)
sys.exit(1 if fails else 0)
