"""Instagram through "Continue with Facebook": the Facebook app signs the person in, every shared Page with a linked
Instagram professional account becomes one Instagram account, posting goes through graph.facebook.com with the Page's
token, and Test connection checks it there. Accounts added with the Instagram login keep working as before. Meta is
replaced by a stand-in, so nothing leaves this machine."""
import json, os, sys, tempfile, time
os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-igfb-")
os.environ.update(DATABASE_URL="", SYNOFEX_PUBLIC_URL="https://clips.example.com",                   GOOGLE_CLIENT_ID="", GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="", SYNOFEX_IG_APP_ID="", SYNOFEX_IG_APP_SECRET="",
                  SYNOFEX_TIKTOK_CLIENT_KEY="", SYNOFEX_TIKTOK_CLIENT_SECRET="", SYNOFEX_FB_APP_ID="", SYNOFEX_FB_APP_SECRET="",
                  SYNOFEX_AI_KEY="")
sys.path.insert(0, ".")
from pathlib import Path
from urllib.parse import parse_qs, urlparse
import httpx
from fastapi.testclient import TestClient
from studio import accounts, acctest, auth, ctx, db, server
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

FB_ID, FB_SECRET = "9876543210123", "fbsecretvalue0123456789abcdef01"
IG_ID, IG_SECRET = "1234567890123", "igsecretvalue0123456789abcdef01"
for pf, cid, sec in (("facebook", FB_ID, FB_SECRET), ("instagram", IG_ID, IG_SECRET)):
    check(f"alice saves her own {pf} app", a.put(f"/api/my-apps/{pf}", json={"client_id": cid, "client_secret": sec}, headers=ORIGIN).status_code, 200)

FB = accounts.FB
def ptok(pid):
    return f"EAApage-{pid}-SECRET-token"
def page(pid, ig=None, tasks=("CREATE_CONTENT", "MODERATE")):
    p = {"id": str(pid), "name": f"Page {pid}", "access_token": ptok(pid), "tasks": list(tasks)}
    if ig:
        p["instagram_business_account"] = {"id": ig[0], "username": ig[1], "profile_picture_url": "https://example.com/p.jpg"}
    return p
REQUIRED = ["instagram_basic", "instagram_content_publish", "pages_show_list"]
S = {}
def setup(perms=None, personal=None, owned=None):
    S.clear()
    S["perms"] = perms if perms is not None else REQUIRED + ["pages_read_engagement", "business_management"]
    S["personal"] = personal if personal is not None else [page(1001, ("17841000001", "alpha")), page(1002), page(1003, ("17841000003", "gamma"))]
    S["owned"] = owned if owned is not None else [page(1004, ("17841000004", "delta"))]
    S["pages"] = {p["id"]: p for p in S["personal"] + S["owned"]}
    S["ig"] = {p["instagram_business_account"]["id"]: p for p in S["pages"].values() if p.get("instagram_business_account")}
    S["limit"] = {"data": [{"quota_usage": 2, "config": {"quota_total": 50}}]}
    S["status"] = "FINISHED"
setup()

class R:
    def __init__(self, code, data=None):
        self.status_code, self._d, self.headers, self.text = code, data, {}, json.dumps(data)
    def json(self):
        return self._d
calls = []
def answer(method, url, params=None, data=None, headers=None):
    q = dict(params or {}, **(data or {}))
    calls.append((method, url, q, dict(headers or {})))
    if url.startswith(accounts.IG):                                  # the Instagram-login API (old accounts)
        if url.endswith("/media") and method == "POST":
            return R(200, {"id": "cont9"})
        if url.endswith("/cont9"):
            return R(200, {"status_code": "FINISHED"})
        if url.endswith("/media_publish"):
            return R(200, {"id": "m9"})
        if url.endswith("/m9"):
            return R(200, {"permalink": "https://www.instagram.com/reel/m9/"})
        return R(404, {"error": {"message": "not in the stand-in"}})
    if not url.startswith(FB):
        return R(404, {"error": {"message": "not in the stand-in"}})
    tail = url[len(FB):]
    if tail == "/oauth/access_token":
        return R(200, {"access_token": "EAAuser-long-SECRET" if q.get("grant_type") else "EAAuser-short-SECRET"})
    if tail == "/me/permissions":
        return R(200, {"data": [{"permission": p, "status": "granted"} for p in S["perms"]]
                       + [{"permission": "instagram_manage_comments", "status": "declined"}]})
    if tail == "/me/accounts":
        return R(200, {"data": [dict(p) for p in S["personal"]]})
    if tail == "/me/businesses":
        return R(200, {"data": [{"id": "biz1"}]})
    if tail == "/biz1/owned_pages":
        return R(200, {"data": [dict(p) for p in S["owned"]]})
    if tail == "/biz1/client_pages":
        return R(200, {"data": []})
    if tail == "/debug_token":
        return R(200, {"data": {"is_valid": True, "app_id": FB_ID, "scopes": S["perms"],
                                "granular_scopes": [{"scope": "pages_show_list", "target_ids": list(S["pages"])}]}})
    parts = tail.strip("/").split("/")
    if len(parts) == 2 and parts[0] in S["ig"] and parts[1] == "media" and method == "POST":
        return R(200, {"id": "cont1"})
    if len(parts) == 2 and parts[0] in S["ig"] and parts[1] == "media_publish":
        return R(200, {"id": "m1"})
    if len(parts) == 2 and parts[0] in S["ig"] and parts[1] == "content_publishing_limit":
        return R(200, S["limit"])
    if parts == ["cont1"]:
        return R(200, {"status_code": S["status"], "status": "Finished: done"})
    if parts == ["m1"]:
        return R(200, {"permalink": "https://www.instagram.com/reel/m1/"})
    if parts == ["m1", "insights"]:
        return R(200, {"data": [{"name": "views", "values": [{"value": 321}]}]})
    if len(parts) == 1 and parts[0] in S["ig"]:
        ig = S["ig"][parts[0]]["instagram_business_account"]
        return R(200, {"id": ig["id"], "username": ig["username"]})
    if len(parts) == 1 and parts[0] in S["pages"]:
        return R(200, S["pages"][parts[0]])
    return R(404, {"error": {"message": "not in the stand-in"}})
def get(url, params=None, headers=None, timeout=None):
    return answer("GET", url, params=params, headers=headers)
def post(url, data=None, json=None, headers=None, params=None, timeout=None, content=None):
    return answer("POST", url, params=params, data=data, headers=headers)
httpx.get, httpx.post = get, post

SECRET_BITS = ("SECRET", FB_SECRET, IG_SECRET)
def leaks(text):
    return [s for s in SECRET_BITS if s in str(text)]

def connect(cl, ok=True):
    auth._attempts.clear()
    start = cl.get("/oauth/instagram/start", params={"via": "facebook"})
    loc = urlparse(start.headers.get("location", ""))
    st = parse_qs(loc.query).get("state", [""])[0]
    r = cl.get("/oauth/facebook/callback", params={"code": "c0de", "state": st})
    return start, loc, parse_qs(urlparse(r.headers["location"]).query), r

# ---- an older Instagram-login account for the same Instagram id: Continue with Facebook replaces it (no duplicate)
with ctx.as_user(alice.id):
    accounts._put({"id": "ig_17841000001", "platform": "instagram", "name": "@alpha", "user_id": "17841000001", "token": "IGAA-old-SECRET",
                   "token_time": time.time(), "added": time.time(), "owner": alice.id, "app": "own", "app_id": IG_ID})
    accounts._put({"id": "ig_999", "platform": "instagram", "name": "@oldlogin", "user_id": "999", "token": "IGAA-keep-SECRET",
                   "token_time": time.time(), "added": time.time(), "owner": alice.id, "app": "own", "app_id": IG_ID})

# ---- Connect
start, loc, q, r = connect(a)
qs = parse_qs(loc.query)
check("Continue with Facebook goes to Facebook's sign-in page", (start.status_code, loc.netloc, loc.path), (303, "www.facebook.com", f"/{accounts.FB_VER}/dialog/oauth"))
check("...with her own Facebook app and the Facebook redirect address (nothing new to add)",
      (qs["client_id"], qs["redirect_uri"]), ([FB_ID], [f"{BASE}/oauth/facebook/callback"]))
check("...asking for the Instagram publishing permissions", qs["scope"], [accounts.IGFB_SCOPES])
check("the page is told an Instagram account was connected", (q.get("connected"), "connect_error" in q), (["instagram"], False))
check("...and its name, with how many more", q.get("name", [""])[0], "@alpha and 2 more Instagram accounts")
check("no token or secret in the address it came back to", leaks(r.headers["location"]), [])
with ctx.as_user(alice.id):
    igs = [x for x in accounts._all() if x["platform"] == "instagram" and x.get("login") == "facebook"]
check("one Instagram account per Page with a linked Instagram (a business-owned Page too)", sorted(x["id"] for x in igs),
      ["ig_17841000001", "ig_17841000003", "ig_17841000004"])
check("a Page without Instagram is skipped", any(x.get("page_id") == "1002" for x in igs), False)
one = next(x for x in igs if x["id"] == "ig_17841000003")
check("each keeps its Page, the Page's token, @name and the app it came through",
      (one["page_id"], one["token"], one["name"], one["app"], one["app_id"], one["app_platform"]), ("1003", ptok(1003), "@gamma", "own", FB_ID, "facebook"))
with ctx.as_user(alice.id):
    all_ids = [x["id"] for x in accounts._all()]
check("the same Instagram id is not added twice (the older Instagram-login one was replaced)", all_ids.count("ig_17841000001"), 1)
check("an unrelated Instagram-login account is left alone", accounts.get("ig_999", uid=alice.id).get("login"), None)
lst = a.get("/api/accounts")
check("the account list says how each was connected, never a token", ('"login":"facebook"' in lst.text.replace(" ", ""), leaks(lst.text)), (True, []))
check("Connect tested the new account straight away", a.get(f"/api/accounts/{q['tested'][0]}/test").json()["ok"], True)

# ---- seen live: the Page list (asked with the person's sign-in) leaves the linked Instagram out, while each Page,
# asked with its own token, says which Instagram it is linked to
setup(personal=[page(3001, ("17841000031", "linkedlater")), page(3002)], owned=[])
S["personal"] = [{k: v for k, v in p.items() if k != "instagram_business_account"} for p in S["personal"]]
_, _, q, _ = connect(a)
check("the Instagram missing from the Page list is found by asking the Page itself",
      (q.get("connected"), q.get("name", [""])[0].split(".")[0], "connect_error" in q), (["instagram"], "@linkedlater", False))
asked = [c for c in calls if c[1] == f"{FB}/3001" and c[2].get("access_token") == ptok(3001)]
check("...asked with that Page's own token", len(asked) >= 1, True)

# ---- seen live: connecting one account at a time left only the last one working (Facebook keeps one sign-in per
# person per app: earlier Page tokens stop working). After a connect, every other account on the same app follows it.
setup()
with ctx.as_user(alice.id):
    accounts._put({"id": "fb_1003", "platform": "facebook", "name": "Page 1003", "page_id": "1003", "token": "EAA-old-SECRET-1003",
                   "token_time": 1, "owner": alice.id, "app": "own", "app_id": FB_ID, "added": time.time()})
    accounts._put({"id": "ig_7777", "platform": "instagram", "login": "facebook", "name": "@gone", "user_id": "7777",
                   "page_id": "5555", "page_name": "Old Page", "token": "EAA-old-SECRET-5555", "token_time": 1,
                   "owner": alice.id, "app": "own", "app_id": FB_ID, "added": time.time()})
_, _, q, _ = connect(a)
with ctx.as_user(alice.id):
    fb3, gone = accounts.get("fb_1003", uid=alice.id), accounts.get("ig_7777", uid=alice.id)
check("after a connect, a Facebook Page on the same app gets its token from the new sign-in",
      (fb3["token"], fb3.get("reconnect")), (ptok(1003), None))
check("...an account whose Page was not ticked is marked Reconnect needed, with the reason",
      (gone.get("reconnect"), "did not include the Page Old Page" in (gone.get("reconnect_why") or "")), (True, True))
check("...and the connect result names it", ("Facebook removed access to" in q.get("name", [""])[0], "@gone" in q.get("name", [""])[0]), (True, True))
with ctx.as_user(alice.id):
    accounts.remove("ig_7777") if hasattr(accounts, "remove") else None

# ---- what goes wrong at Connect
setup(personal=[page(2001), page(2002)], owned=[])
_, _, q, _ = connect(a)
err = q.get("connect_error", [""])[0]
check("no linked Instagram: a clear message naming the fix", ("Instagram was not connected" in err, "None of your Facebook Pages has an Instagram professional account linked" in err,
                                                             "Linked accounts" in err and "Professional" in err and err.endswith("Instagram).")), (True, True, True))
setup(perms=["instagram_basic", "pages_show_list", "pages_read_engagement"])
_, _, q, _ = connect(a)
err = q.get("connect_error", [""])[0]
check("missing instagram_content_publish: refused, naming it (the whole message fits)", ("missing instagram_content_publish" in err, "Manage messaging & content on Instagram" in err, err.endswith("allow them.")), (True, True, True))
setup(perms=REQUIRED + ["pages_manage_metadata", "instagram_manage_insights", "ads_management"])
_, _, q, _ = connect(a)
check("extra permissions (and no optional ones) are fine", (q.get("connected"), "connect_error" in q), (["instagram"], False))
setup()
start, _, _, _ = connect(b)
q = parse_qs(urlparse(start.headers["location"]).query)
check("without a Facebook app, Continue with Facebook says to set one up", "Set up the Facebook app" in q.get("connect_error", [""])[0])
auth._attempts.clear()
st = parse_qs(urlparse(a.get("/oauth/instagram/start", params={"via": "facebook"}).headers["location"]).query)["state"][0]
r = b.get("/oauth/facebook/callback", params={"code": "c0de", "state": st})
check("someone else cannot finish alice's sign-in", "expired" in parse_qs(urlparse(r.headers["location"]).query).get("connect_error", [""])[0])

# ---- posting
clip = Path(os.environ["SYNOFEX_DATA"]) / "c1.mp4"
clip.write_bytes(b"\x00" * 1000)
calls.clear()
with ctx.as_user(alice.id):
    acc = accounts.get("ig_17841000003")
    rid, url = accounts.instagram_upload(acc, clip, "My caption", "job-12345678")
check("Continue with Facebook account posts a Reel", (rid, url), ("m1", "https://www.instagram.com/reel/m1/"))
check("...only through graph.facebook.com, never graph.instagram.com",
      (all(c[1].startswith(FB) for c in calls), any("graph.instagram.com" in c[1] for c in calls)), (True, False))
check("...every call with the Page's token", all(c[2].get("access_token") == ptok(1003) for c in calls))
box = next(c for c in calls if c[1].endswith("/17841000003/media"))
check("...as a Reel, from the signed clip link, shared to the feed",
      (box[2]["media_type"], box[2]["video_url"].startswith(BASE + "/pub/"), box[2]["share_to_feed"], box[2]["caption"]), ("REELS", True, "true", "My caption"))
check("...then waits for it and publishes it", [c[1].rsplit("/", 1)[-1] for c in calls], ["media", "cont1", "media_publish", "m1"])
S["status"] = "ERROR"
try:
    with ctx.as_user(alice.id):
        accounts.instagram_upload(accounts.get("ig_17841000003"), clip, "x", "job-12345678")
    check("a video Instagram rejects fails", False)
except RuntimeError as e:
    check("a video Instagram rejects fails with Instagram's reason", "Instagram rejected the video" in str(e))
S["status"] = "FINISHED"
calls.clear()
with ctx.as_user(alice.id):
    rid, url = accounts.instagram_upload(accounts.get("ig_999"), clip, "Old way", "job-12345678")
check("an Instagram-login account still posts through graph.instagram.com", (rid, all(c[1].startswith(accounts.IG) for c in calls), len(calls) >= 3), ("m9", True, True))
check("...with its own token", all(c[3].get("Authorization") == "Bearer IGAA-keep-SECRET" for c in calls))
with ctx.as_user(alice.id):
    check("views come from graph.facebook.com", accounts.instagram_views(accounts.get("ig_17841000003"), "m1"), 321)
    check("views that can't be read are just unknown", accounts.instagram_views(accounts.get("ig_17841000003"), "nope"), None)

# ---- Test connection
def test(aid):
    auth._attempts.clear()
    r = a.post(f"/api/accounts/{aid}/test", headers=ORIGIN)
    return r, r.json()
calls.clear()
r, d = test("ig_17841000003")
check("Test connection passes", (r.status_code, d["ok"]), (200, True))
check("...shows the profile, the Page and posts left", [f[0] for f in d["facts"]], ["Profile", "Facebook Page", "Posts left today"])
check("...asked only graph.facebook.com and posted nothing",
      (all(c[1].startswith(FB) for c in calls), [c for c in calls if c[0] == "POST"]), (True, []))
check("...and says how it was connected, with no token or secret", (d["account"]["login"], leaks(r.text)), ("facebook", []))
S["perms"] = REQUIRED + ["pages_manage_metadata", "instagram_manage_insights"]
r, d = test("ig_17841000003")
check("extra permissions pass, with neutral lines", (d["ok"], any(c.get("info") and "pages_manage_metadata" in c["detail"] for c in d["checks"])), (True, True))
S["perms"] = ["instagram_basic", "pages_show_list"]
r, d = test("ig_17841000003")
pb = d.get("problem") or {}
check("missing instagram_content_publish fails, named", (d["ok"], pb.get("code"), "instagram_content_publish" in pb.get("title", "")), (False, "missing_permission", True))
check("...the fix names the Instagram use case with Facebook login", "Manage messaging & content on Instagram" in " ".join(pb.get("fix", [])))
check("...and offers Reconnect", pb.get("reconnect"))
setup()
S["pages"]["1003"] = page(1003)                                       # the Instagram account was unlinked from the Page
r, d = test("ig_17841000003")
pb = d.get("problem") or {}
check("an Instagram account no longer linked to its Page is explained", (d["ok"], pb.get("code")), (False, "ig_unlinked"))
check("...with how to link it again", "Linked accounts" in " ".join(pb.get("fix", [])))
setup()
S["limit"] = {"data": [{"quota_usage": 50, "config": {"quota_total": 50}}]}
check("the daily posting limit used up is explained", test("ig_17841000003")[1]["problem"]["code"], "rate_limit")
setup()
with ctx.as_user(alice.id):
    acc = accounts.get("ig_17841000003"); acc["tasks"] = ["ANALYZE"]; acc.pop("user_token"); accounts._put(acc)
r, d = test("ig_17841000003")
check("without the person's sign-in the Page token is checked with the app, and a role that can't post is explained",
      (d["ok"], (d.get("problem") or {}).get("code"), any(c[1].endswith("/debug_token") for c in calls)), (False, "account_problem", True))
check("...no secret in it (the app's own token is never shown)", leaks(r.text), [])
fx = acctest.problem("app_dev", "instagram", {"app": "own", "login": "facebook", "platform": "instagram"})
check("app in development: add the Facebook account under App roles", "App roles" in " ".join(fx["fix"]) and "Facebook account" in " ".join(fx["fix"]))
check("posting errors about a missing link are explained the same way",
      acctest.classify("instagram", "Instagram account is not linked to the Facebook Page")[0], "ig_unlinked")

# ---- the app it came through: removing the Instagram app leaves them alone, removing the Facebook app flags them
a.delete("/api/my-apps/instagram", headers=ORIGIN)
check("removing the Instagram app doesn't touch Continue with Facebook accounts", accounts.get("ig_17841000004", uid=alice.id).get("reconnect"), None)
check("...but the Instagram-login account needs reconnecting", accounts.get("ig_999", uid=alice.id).get("reconnect"), True)
a.delete("/api/my-apps/facebook", headers=ORIGIN)
check("removing the Facebook app marks them Reconnect needed", accounts.get("ig_17841000004", uid=alice.id).get("reconnect"), True)
r, d = test("ig_17841000004")
check("...and Test connection then says Reconnect", (d["ok"], d["problem"]["code"]), (False, "reconnect"))
try:
    with ctx.as_user(alice.id):
        accounts.instagram_upload(accounts.get("ig_17841000004"), clip, "x", "job-12345678")
    check("posting to it is refused", False)
except accounts.NeedsReconnect:
    check("posting to it is refused until reconnected", True)
check("no token or secret anywhere in the account list", leaks(a.get("/api/accounts").text), [])

print("ALL PASSED" if not fails else f"{len(fails)} failed")
import shutil; db.engine.dispose(); shutil.rmtree(os.environ["SYNOFEX_DATA"], ignore_errors=True)
sys.exit(1 if fails else 0)
