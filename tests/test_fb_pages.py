"""Facebook Connect finds every Page the person allowed: Pages in /me/accounts, Pages owned by or shared with their
Business portfolios (which /me/accounts leaves out), and any other ticked Page asked for by its id. Pages where the
person's role cannot create posts are skipped and counted. Facebook is replaced by a stand-in."""
import json, os, sys, tempfile
os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-fbpages-")
os.environ.update(DATABASE_URL="", SYNOFEX_PUBLIC_URL="https://clips.example.com")
sys.path.insert(0, ".")
import httpx
from studio import accounts, ctx, db
db.init()
fails = []
def check(n, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}")); ok or fails.append(n)

class R:
    def __init__(self, code, data):
        self.status_code, self._d, self.text = code, data, json.dumps(data)
    def json(self):
        return self._d

def page(i, tasks=("CREATE_CONTENT", "MODERATE")):
    return {"id": str(i), "name": f"Page {i}", "access_token": f"EAApage{i}", "tasks": list(tasks)}

FB = accounts.FB
STATE = {}
def setup(business=True, ticked_extra=(201, 202), no_role=(300,)):
    personal = [page(i) for i in range(1, 5)]                      # 4 Pages /me/accounts returns
    owned = [page(i) for i in range(101, 104)]                     # business-owned Pages it leaves out
    client = [page(104)]
    STATE.update(personal=personal, owned=owned, client=client, business=business,
                 by_id={str(i): page(i) for i in ticked_extra} | {str(i): page(i, ("ANALYZE",)) for i in no_role},
                 ticked=[p["id"] for p in personal + owned + client] + [str(i) for i in (*ticked_extra, *no_role)])

def get(url, params=None, headers=None, timeout=None):
    params = params or {}
    if url.endswith("/oauth/access_token"):
        return R(200, {"access_token": "EAAuser-long" if params.get("grant_type") else "EAAuser-short"})
    if url.endswith("/me/permissions"):
        return R(200, {"data": [{"permission": p, "status": "granted"} for p in
                                ("pages_show_list", "pages_read_engagement", "pages_manage_posts")]})
    if url == f"{FB}/me/accounts":       # two pages of results, to keep paging covered
        return R(200, {"data": STATE["personal"][:2], "paging": {"next": f"{FB}/me/accounts?after=2"}})
    if url == f"{FB}/me/accounts?after=2":
        return R(200, {"data": STATE["personal"][2:]})
    if url == f"{FB}/me/businesses":
        if not STATE["business"]:
            return R(403, {"error": {"message": "(#200) Requires business_management permission", "code": 200}})
        return R(200, {"data": [{"id": "biz1"}]})
    if url == f"{FB}/biz1/owned_pages":
        return R(200, {"data": STATE["owned"]})
    if url == f"{FB}/biz1/client_pages":
        return R(200, {"data": STATE["client"]})
    if url.endswith("/debug_token"):
        return R(200, {"data": {"is_valid": True, "granular_scopes": [
            {"scope": "pages_manage_posts", "target_ids": STATE["ticked"]}]}})
    pid = url.rsplit("/", 1)[-1]
    if pid in STATE["by_id"]:
        return R(200, STATE["by_id"][pid])
    if STATE["business"] is False and pid in {p["id"] for p in STATE["owned"] + STATE["client"]}:
        return R(200, page(int(pid)))      # without business_management the id lookup still finds them
    return R(404, {"error": {"message": "not in the stand-in"}})
httpx.get = get

APP = {"owner": "u_test", "app": "own", "app_id": "123"}
with ctx.as_user("u_test"):
    setup()
    first = accounts._facebook_finish("code", ("123", "secret"), APP)
    saved = [a for a in accounts.list_accounts() if a["platform"] == "facebook"]
    check("all 10 Pages that can post are added (4 listed, 4 business, 2 by id)", len(saved), 10)
    check("a Page where the role cannot create posts is skipped", any(a["name"] == "Page 300" for a in saved), False)
    check("the result says how many more Pages and how many were skipped",
          ("and 9 more Pages" in first["name"], "1 more skipped" in first["name"]), (True, True))
    check("no Page is added twice", len({a["id"] for a in saved}), len(saved))

with ctx.as_user("u_twotwo"):
    setup(business=False)
    accounts._facebook_finish("code", ("123", "secret"), dict(APP, owner="u_twotwo"))
    saved = [a for a in accounts.list_accounts() if a["platform"] == "facebook"]
    check("without business_management the business Pages are still found by their id", len(saved), 10)

with ctx.as_user("u_threethree"):
    setup(business=False, ticked_extra=(), no_role=())
    STATE["ticked"] = [p["id"] for p in STATE["personal"]]
    accounts._facebook_finish("code", ("123", "secret"), dict(APP, owner="u_threethree"))
    saved = [a for a in accounts.list_accounts() if a["platform"] == "facebook"]
    check("only Pages the person ticked are added", len(saved), 4)

def fails_with(uid):
    with ctx.as_user(uid):
        try:
            accounts._facebook_finish("code", ("123", "secret"), dict(APP, owner=uid))
            return ""
        except ValueError as e:
            return str(e)

setup(business=False, ticked_extra=(), no_role=())
STATE.update(personal=[], owned=[], client=[], ticked=[])
msg = fails_with("u_noticked")
check("no Page ticked: says to tick Pages with Edit previous settings", "Edit previous settings" in msg and "no Page was selected" in msg, True)

setup(business=False, ticked_extra=(), no_role=())
STATE.update(personal=[], owned=[], client=[], ticked=["901", "902"], by_id={})
real_get = httpx.get
def get_refused(url, params=None, headers=None, timeout=None):
    if url.rsplit("/", 1)[-1] in ("901", "902"):
        return R(400, {"error": {"message": "(#10) This endpoint requires the 'pages_read_engagement' permission EAA" + "x" * 50, "code": 10}})
    return real_get(url, params=params)
httpx.get = get_refused
msg = fails_with("u_refused")
httpx.get = real_get
check("Pages ticked but refused: says how many, names business_management and what Facebook said",
      ("You allowed 2 Page(s)" in msg, "business_management" in msg, "Facebook said:" in msg, "x" * 40 not in msg), (True, True, True, True))

setup(business=False, ticked_extra=(), no_role=(300,))
STATE.update(personal=[], owned=[], client=[], ticked=["300"])
msg = fails_with("u_norole")
check("only Pages without posting rights: says to ask for Content access", "role cannot create posts" in msg and "Content" in msg, True)

# ---- seen live: a Facebook reel was published, but asking for its status said the object does not exist
fb_acc = {"id": "fb_777", "platform": "facebook", "page_id": "777", "token": "EAApage-777-SECRET", "name": "P"}
_real_get, _real_post = httpx.get, getattr(httpx, 'post', None)
def _fb_post(url, data=None, **kw):
    if (data or {}).get("upload_phase") == "start":
        return R(200, {"video_id": "v123", "upload_url": "https://rupload.facebook.com/video-upload/v123"})
    return R(200, {"success": True})
def _fb_get(url, params=None, **kw):
    if url.endswith("/v123") and (params or {}).get("fields") == "status":
        return R(400, {"error": {"message": "Unsupported get request. Object with ID 'v123' does not exist", "code": 100}})
    if url.endswith("/777/video_reels"):
        return R(200, {"data": [{"id": "v123", "status": {"video_status": "ready"}}]})
    if url.endswith("/v123"):
        return R(200, {"permalink_url": "/reel/v123"})
    return R(404, {"error": {"message": "not in the stand-in"}})
httpx.get, httpx.post = _fb_get, _fb_post
import tempfile as _tf
from pathlib import Path
_clip = Path(_tf.mkdtemp()) / "c.mp4"; _clip.write_bytes(b"x" * 1000)
try:
    rid, url = accounts.facebook_upload(fb_acc, _clip, "caption")
    got = (rid, url)
except Exception as e:  # noqa: BLE001
    got = ("raised", str(e)[:120])
httpx.get, httpx.post = _real_get, _real_post
check("a published Facebook reel whose status check fails is found in the Page's reels, not marked failed", got,
      ("v123", "https://www.facebook.com/reel/v123"))

print("ALL PASSED" if not fails else f"{len(fails)} failed")
import shutil; db.engine.dispose(); shutil.rmtree(os.environ["SYNOFEX_DATA"], ignore_errors=True)
sys.exit(1 if fails else 0)
