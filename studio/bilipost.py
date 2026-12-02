"""Posting clips to Bilibili, through the same queue, retries, schedule and history as every other platform
(studio/posting.py). Two ways, chosen when the account is added:

1. Official (the main way): the Bilibili Open Platform (open.bilibili.com). The owner registers an app there and
   saves its client id and secret in Settings, next to the other platforms' apps. A person presses Connect Bilibili,
   signs in on Bilibili's own page, and comes back (the same /oauth/<platform>/callback as YouTube or TikTok). The
   tokens are kept with the account like the other platforms' tokens (accounts.json, readable by the app only) and
   renewed with the refresh token. Upload: video init, the file in parts, complete, the cover, then the submission
   (稿件) with the title, description, tags, category, cover, original or repost (with the source link).
   Every Open Platform request is signed with the app secret (HMAC-SHA256 over the x-bili-* headers).

2. Cookie (optional, off by default, unofficial): a person pastes their own Bilibili sign-in cookie (SESSDATA and
   bili_jct). Uploads then go through Bilibili's web creator upload, the way tools like biliup do it: preupload,
   UPOS upload in parts, then the web submission with the csrf token. It needs the cookie switch
   (cookie_upload_switch). The cookie is never shown again, only
   "saved · last used". An expired cookie stops the post at once with a plain red reason (no pointless retries).

Bilibili's own limits are kept before anything is sent: title 80 characters, up to 10 tags of up to 20 characters,
the description, the file size and the length.

What was checked against real sources while building this: the UPOS web upload (preupload, ?uploads, part PUT with
X-Upos-Auth, complete with {"parts"}), the web cover upload and the csrf from bili_jct follow biliup-rs. The Open
Platform paths and the request signing follow the Open Platform's published scheme as known when this was written;
its documentation site could not be read from here, so they are marked best effort (OPEN_VERIFIED = False) and should
be checked against https://openhome.bilibili.com/doc once an app is registered."""
import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import httpx

from . import accounts, bili

OPEN_VERIFIED = False                       # see the docstring
AUTH_PAGE = "https://account.bilibili.com/pc/account-pc/auth/oauth"
TOKEN_URL = "https://api.bilibili.com/x/account-oauth2/v1/token"
REFRESH_URL = "https://api.bilibili.com/x/account-oauth2/v1/refresh_token"
OPEN = "https://member.bilibili.com/arcopen/fn"
OPEN_UPOS = "https://openupos.bilivideo.com/video/v2/part/upload"
WEB = "https://member.bilibili.com"
NAV = "https://api.bilibili.com/x/web-interface/nav"
UA = bili.UA

TITLE_MAX, TAGS_MAX, TAG_LEN, DESC_MAX, SOURCE_MAX = 80, 10, 20, 2000, 200
MAX_BYTES = 4 * 1024 ** 3                   # Bilibili takes far bigger files; clips never come near this
MAX_SECONDS = 4 * 3600
PART = 8 * 1024 * 1024                      # bytes per uploaded part

# Bilibili's categories (分区, "tid") a person can pick for their account; the niche picks one when none is chosen.
# Bilibili renamed some categories in 2025; these numbers are the long-standing ones and still accepted.
CATEGORIES = [(17, "Games: single-player"), (171, "Games: esports"), (65, "Games: online"), (172, "Games: mobile"),
              (201, "Knowledge: science"), (124, "Knowledge: society and humanities"), (207, "Knowledge: finance"),
              (95, "Tech: digital"), (138, "Fun: funny"), (21, "Life: daily"), (234, "Sports"), (130, "Music"),
              (202, "News")]
NICHE_TID = {"gaming": 17, "podcast": 124, "comedy": 138, "education": 201, "business": 207, "tech": 95,
             "sports": 234, "music": 130, "lifestyle": 21, "news": 202, "other": 21}
CATEGORY_IDS = {t for t, _ in CATEGORIES}

COOKIE_WARNING = ("Unofficial. Can stop working when Bilibili changes its site; Bilibili may limit accounts that upload "
                  "automatically. Use at your own risk.")
NO_APP = ("Posting to Bilibili needs this server's Bilibili Open Platform app. Register an app at "
          "open.bilibili.com first and save its client id and secret in Settings, Integrations, Bilibili.")
EXPIRED = ("Bilibili signed this cookie out (it expired, or you signed out or changed your password). Paste a new "
           "SESSDATA and bili_jct in Integrations, Bilibili.")
COOKIE_OFF = ("Posting to Bilibili with a cookie is switched off on this server. Connect "
              "Bilibili the official way instead.")


CookieExpired = accounts.CookieExpired     # the pasted cookie no longer signs in: only a new cookie fixes it


class CookieOff(accounts.NeedsReconnect):
    """Cookie posting was switched off (cookie_upload_switch)."""


def _send(method: str, url: str, **kw) -> httpx.Response:
    """Every request this file makes. Tests replace it; nothing here touches the network another way."""
    return httpx.request(method, url, timeout=kw.pop("timeout", 60), **kw)


def _data(r, what: str) -> dict:
    """Bilibili's JSON answer: {"code": 0, "data": {...}} on success. An expired cookie (-101) raises CookieExpired."""
    try:
        d = r.json()
    except ValueError:
        d = {}
    d = d if isinstance(d, dict) else {}
    code = d.get("code")
    if code in (-101, "-101") or "账号未登录" in str(d.get("message") or ""):
        raise CookieExpired(EXPIRED)
    if r.status_code >= 400 or (code not in (None, 0, "0")):
        msg = str(d.get("message") or d.get("msg") or r.text[:200])
        e = RuntimeError(f"{what} failed ({code if code not in (None, '') else r.status_code}): {msg[:200]}")
        e.code, e.status = code, r.status_code
        raise e
    return d.get("data") if isinstance(d.get("data"), dict) else d


# ------------------------------------------------------------------ what is sent: kept inside Bilibili's limits
def _clean_tag(t) -> str:
    t = re.sub(r"[#,，\s]+", "", str(t or ""))
    return t[:TAG_LEN]


def meta(title: str, caption: str, tags: list, creator: dict, acc: dict, source_url: str = "") -> dict:
    """The submission's words and choices, trimmed to Bilibili's limits. Raises ValueError when nothing is left."""
    title = re.sub(r"\s+", " ", str(title or "")).strip()[:TITLE_MAX] or "Clip"
    words = re.findall(r"#([^\s#]+)", str(caption or ""))
    out_tags = []
    for t in list(tags or []) + words + [(creator or {}).get("name") or ""]:
        t = _clean_tag(t)
        if t and t.lower() not in {x.lower() for x in out_tags}:
            out_tags.append(t)
        if len(out_tags) >= TAGS_MAX:
            break
    if not out_tags:
        out_tags = ["clips"]                         # Bilibili refuses a submission without a tag
    desc = re.sub(r"(?:^|\s)#[^\s#]+", "", str(caption or "")).strip()[:DESC_MAX]
    tid = int(acc.get("tid") or 0) if int(acc.get("tid") or 0) in CATEGORY_IDS else \
        NICHE_TID.get((creator or {}).get("niche") or "other", 21)
    source = str(source_url or "").strip()[:SOURCE_MAX]
    repost = bool(source) and acc.get("copyright", "auto") != "original"
    return {"title": title, "desc": desc, "tags": out_tags, "tid": tid, "copyright": 2 if repost else 1,
            "source": source if repost else "", "no_reprint": 0 if repost else int(bool(acc.get("no_reprint", True)))}


def check_file(path: Path, seconds: float):
    size = Path(path).stat().st_size
    if size <= 0:
        raise ValueError("The clip file is empty.")
    if size > MAX_BYTES:
        raise ValueError("The clip file is bigger than Bilibili takes.")
    if seconds and seconds > MAX_SECONDS:
        raise ValueError("The clip is longer than Bilibili takes.")
    return size


# ------------------------------------------------------------------ official: Bilibili Open Platform
def connect_url(cid: str, state: str) -> str:
    return AUTH_PAGE + "?" + urlencode({"client_id": cid, "gourl": accounts.redirect_for("bilibili"),
                                        "response_type": "code", "state": state})


def _tokens(params: dict, keys: tuple, url: str) -> dict:
    cid, secret = keys
    d = _data(_send("POST", url, params={"client_id": cid, "client_secret": secret, **params}), "Bilibili sign-in")
    if not d.get("access_token"):
        raise RuntimeError("Bilibili sign-in failed: no access token came back.")
    return d


def sign(cid: str, secret: str, body: bytes = b"", token: str = "") -> dict:
    """The Open Platform's request signature: the x-bili-* headers, sorted, as "name:value" lines, HMAC-SHA256 with the
    app secret, in Authorization."""
    h = {"x-bili-accesskeyid": cid, "x-bili-content-md5": hashlib.md5(body or b"").hexdigest(),
         "x-bili-signature-method": "HMAC-SHA256", "x-bili-signature-nonce": secrets.token_hex(16),
         "x-bili-signature-version": "2.0", "x-bili-timestamp": str(int(time.time()))}
    text = "\n".join(f"{k}:{h[k]}" for k in sorted(h))
    h["Authorization"] = hmac.new(secret.encode(), text.encode(), hashlib.sha256).hexdigest()
    if token:
        h["access-token"] = token
    return {**h, "Accept": "application/json", "User-Agent": UA}


def _token(acc, force=False) -> str:
    accounts._usable(acc)
    if not force and acc.get("expires", 0) > time.time():
        return acc["access_token"]
    tok = _tokens({"grant_type": "refresh_token", "refresh_token": acc["refresh_token"]},
                  accounts._acc_keys(acc, "bilibili"), REFRESH_URL)
    acc.update(access_token=tok["access_token"], refresh_token=tok.get("refresh_token") or acc["refresh_token"],
               expires=time.time() + int(tok.get("expires_in") or 3600) - 120)
    accounts._put(acc)
    return acc["access_token"]


def _open(acc, method, path, what, params=None, body=None, files=None, content=None, url=None):
    cid, secret = accounts._acc_keys(acc, "bilibili")
    raw = json.dumps(body, ensure_ascii=False).encode() if body is not None else (content or b"")
    h = sign(cid, secret, raw if files is None else b"", _token(acc))
    if body is not None:
        h["Content-Type"] = "application/json"
    return _data(_send(method, url or f"{OPEN}{path}", params=params, headers=h,
                       **({"files": files} if files is not None else {"content": raw} if raw else {}),
                       timeout=600), what)


def finish(code: str, keys: tuple, app: dict) -> dict:
    """The person came back from Bilibili's sign-in page: turn the code into tokens and add the account."""
    tok = _tokens({"grant_type": "authorization_code", "code": code}, keys, TOKEN_URL)
    acc = {"platform": "bilibili", "method": "open", "added": time.time(), "access_token": tok["access_token"],
           "refresh_token": tok.get("refresh_token") or "", "name": "Bilibili account",
           "expires": time.time() + int(tok.get("expires_in") or 3600) - 120, **app}
    acc["id"] = "bl_tmp"
    info = _open(acc, "GET", "/user/account/info", "Reading the Bilibili account")
    oid = str(info.get("openid") or info.get("open_id") or "")
    if not oid:
        raise RuntimeError("Bilibili did not say which account signed in.")
    acc.update(id="bl_" + re.sub(r"[^\w\-]", "", oid)[:60], open_id=oid, name=str(info.get("name") or acc["name"])[:80])
    accounts._put(acc)
    return acc


def _upload_open(acc, path: Path, m: dict, cover: Path | None, size: int):
    init = _open(acc, "POST", "/archive/video/init", "Starting the Bilibili upload",
                 body={"name": path.name, "utype": 0})
    ut = init.get("upload_token")
    if not ut:
        raise RuntimeError("Starting the Bilibili upload failed: no upload token came back.")
    with path.open("rb") as f:
        n = 0
        while True:
            part = f.read(PART)
            if not part:
                break
            n += 1
            _data(_send("POST", OPEN_UPOS, params={"upload_token": ut, "part_number": n}, content=part,
                        headers={"User-Agent": UA}, timeout=900), "Uploading to Bilibili")
    _open(acc, "POST", "/archive/video/complete", "Finishing the Bilibili upload", params={"upload_token": ut})
    cover_url = ""
    if cover and cover.is_file():
        try:
            got = _open(acc, "POST", "/archive/cover/upload", "Uploading the cover",
                        files={"file": (cover.name, cover.read_bytes(), "image/jpeg")})
            cover_url = str(got.get("url") or "")
        except accounts.NeedsReconnect:
            raise
        except Exception:  # noqa: BLE001 - Bilibili picks a frame itself when the cover could not be sent
            cover_url = ""
    accounts._note(sent=True, bl_token=ut, bl_title=m["title"], at=time.time())
    sub = {"title": m["title"], "cover": cover_url, "tid": m["tid"], "no_reprint": m["no_reprint"], "desc": m["desc"],
           "tag": ",".join(m["tags"]), "copyright": m["copyright"], **({"source": m["source"]} if m["source"] else {})}
    got = _open(acc, "POST", "/archive/add-by-utoken", "Submitting to Bilibili", params={"upload_token": ut}, body=sub)
    bv = str(got.get("resource_id") or got.get("bvid") or "")
    return bv, (f"https://www.bilibili.com/video/{bv}" if bv.startswith("BV") else "")


# ------------------------------------------------------------------ cookie: Bilibili's web creator upload
def cookie_allowed(uid) -> bool:
    """The cookie switch says yes."""
    from . import plans
    return bool(bili._read().get("cookie_upload")) and plans.has(uid, "bilibili_cookie")


def clean_cookie_pair(sessdata, bili_jct) -> tuple:
    s, j = str(sessdata or "").strip(), str(bili_jct or "").strip()
    m = re.search(r"SESSDATA=([^;\s]+)", s)
    s = m.group(1) if m else s
    m = re.search(r"bili_jct=([^;\s]+)", j) or re.search(r"bili_jct=([^;\s]+)", str(sessdata or ""))
    j = m.group(1) if m else j
    if not re.fullmatch(r"[A-Za-z0-9%,*_.\-]{16,600}", s):
        raise ValueError("Paste the SESSDATA cookie's value.")
    if not re.fullmatch(r"[0-9a-f]{32}", j):
        raise ValueError("Paste the bili_jct cookie's value (32 letters and numbers).")
    return s, j


def _cookie_headers(acc) -> dict:
    return {"Cookie": f"SESSDATA={acc['sessdata']}; bili_jct={acc['bili_jct']}", "User-Agent": UA,
            "Referer": "https://member.bilibili.com/", "Origin": "https://member.bilibili.com"}


def add_cookie_account(uid: str, sessdata, bili_jct) -> dict:
    """Add (or renew) a Bilibili account from a pasted cookie, after Bilibili says it signs in."""
    if not cookie_allowed(uid):
        raise ValueError(COOKIE_OFF)
    s, j = clean_cookie_pair(sessdata, bili_jct)
    probe = {"sessdata": s, "bili_jct": j}
    nav = _data(_send("GET", NAV, headers=_cookie_headers(probe), timeout=20), "Checking the Bilibili cookie")
    if not nav.get("isLogin"):
        raise ValueError("Bilibili didn't accept that cookie. Copy SESSDATA and bili_jct again while signed in.")
    mid = str(nav.get("mid") or "")
    acc = {"id": "bl_c_" + re.sub(r"\D", "", mid)[:20], "platform": "bilibili", "method": "cookie",
           "name": str(nav.get("uname") or "Bilibili account")[:80], "added": time.time(), "mid": mid,
           "sessdata": s, "bili_jct": j, "cookie_saved": time.time(), "last_used": None, "owner": uid}
    old = accounts.get(acc["id"], uid=uid)
    if old:                                          # a new cookie for the same account: keep its choices
        acc = {**old, **acc, "added": old.get("added", acc["added"]), "reconnect": False, "reconnect_why": ""}
    accounts._put(acc)
    return acc


def _upos_url(bucket: dict) -> str:
    """The upload address preupload names, refused unless it is one of Bilibili's video servers."""
    url = "https:" + str(bucket.get("endpoint") or "") + "/" + str(bucket.get("upos_uri") or "").replace("upos://", "")
    host = (urlsplit(url).hostname or "").lower()
    if not (host.endswith(".bilivideo.com") or host.endswith(".hdslb.com")) or "@" in url.split("/")[2]:
        raise RuntimeError("Bilibili named an upload address that isn't one of its own, so nothing was sent.")
    return url


def _upload_cookie(acc, path: Path, m: dict, cover: Path | None, size: int, private: bool):
    if not cookie_allowed(acc.get("owner")):
        raise CookieOff(COOKIE_OFF)
    h = _cookie_headers(acc)
    r = _send("GET", f"{WEB}/preupload", headers=h, timeout=30, params={
        "name": path.name, "size": size, "r": "upos", "profile": "ugcupos/bup", "ssl": 0, "version": "2.11.0",
        "build": 2110000, "upcdn": "bda2", "probe_version": "20221109"})
    if r.status_code in (401, 403) or "账号未登录" in r.text:
        raise CookieExpired(EXPIRED)
    try:
        b = r.json()
    except ValueError:
        b = {}
    if not isinstance(b, dict) or b.get("OK") != 1:
        _data(r, "Starting the Bilibili upload")          # raises with Bilibili's reason
        raise RuntimeError("Starting the Bilibili upload failed: Bilibili gave no upload address.")
    url, auth = _upos_url(b), {"X-Upos-Auth": str(b.get("auth") or ""), "User-Agent": UA}
    upload_id = (_send("POST", url + "?uploads&output=json", headers=auth, timeout=60).json() or {}).get("upload_id")
    if not upload_id:
        raise RuntimeError("Starting the Bilibili upload failed: no upload id came back.")
    chunk = int(b.get("chunk_size") or PART)
    chunks = max(1, -(-size // chunk))
    parts = []
    with path.open("rb") as f:
        for i in range(chunks):
            data = f.read(chunk)
            start = i * chunk
            r = _send("PUT", url, headers={**auth, "Content-Length": str(len(data))}, content=data, timeout=240, params={
                "partNumber": i + 1, "uploadId": upload_id, "chunk": i, "chunks": chunks, "size": len(data),
                "start": start, "end": start + len(data), "total": size})
            if r.status_code >= 400:
                raise RuntimeError(f"Uploading to Bilibili failed ({r.status_code}).")
            parts.append({"partNumber": i + 1, "eTag": "etag"})
    done = _send("POST", url, headers=auth, json={"parts": parts}, timeout=60, params={
        "name": path.name, "uploadId": upload_id, "biz_id": b.get("biz_id"), "output": "json", "profile": "ugcupos/bup"})
    if (done.json() if done.content else {}).get("OK") != 1:
        raise RuntimeError("Finishing the Bilibili upload failed.")
    cover_url = ""
    if cover and cover.is_file():
        try:
            got = _data(_send("POST", f"{WEB}/x/vu/web/cover/up", headers=h, timeout=60, data={
                "cover": "data:image/jpeg;base64," + base64.b64encode(cover.read_bytes()).decode(), "csrf": acc["bili_jct"]}),
                "Uploading the cover")
            cover_url = str(got.get("url") or "")
        except CookieExpired:
            raise
        except Exception:  # noqa: BLE001 - Bilibili picks a frame itself
            cover_url = ""
    filename = Path(str(b.get("upos_uri") or "").replace("upos://", "")).stem
    accounts._note(sent=True, bl_title=m["title"], at=time.time())
    studio = {"copyright": m["copyright"], "source": m["source"], "tid": m["tid"], "cover": cover_url, "title": m["title"],
              "desc": m["desc"], "tag": ",".join(m["tags"]), "no_reprint": m["no_reprint"], "dynamic": "",
              "videos": [{"filename": filename, "title": m["title"], "desc": "", "cid": b.get("biz_id")}],
              "csrf": acc["bili_jct"], **({"is_only_self": 1} if private else {})}
    got = _data(_send("POST", f"{WEB}/x/vu/web/add/v3", headers=h, json=studio, timeout=60,
                      params={"t": int(time.time() * 1000), "csrf": acc["bili_jct"]}), "Submitting to Bilibili")
    bv = str(got.get("bvid") or "")
    acc["last_used"] = time.time()
    accounts._put(acc)
    return bv or str(got.get("aid") or ""), (f"https://www.bilibili.com/video/{bv}" if bv else "")


# ------------------------------------------------------------------ one post
def upload(acc, path: Path, title: str, caption: str, tags: list, creator: dict, privacy: str = "public",
           source_url: str = "", cover: Path | None = None, seconds: float = 0) -> tuple:
    """Post one clip. Returns (Bilibili's id, link). Bilibili reviews every submission before it is public."""
    accounts._usable(acc)                    # a cookie Bilibili already signed out: stop before asking it anything
    size = check_file(path, seconds)
    m = meta(title, caption, tags, creator, acc, source_url)
    if acc.get("method") == "cookie":
        return _upload_cookie(acc, Path(path), m, cover, size, privacy == "private")
    if not all(accounts._acc_keys(acc, "bilibili")):
        raise accounts.NeedsReconnect(NO_APP)
    return _upload_open(acc, Path(path), m, cover, size)


def find(acc, landed: dict) -> dict:
    """After an upload whose answer was lost: Bilibili cannot be asked for a submission by its upload, so the person
    is asked to look (the queue never sends it twice by itself)."""
    return {"state": "unknown", "why": "Bilibili can't be asked whether this upload arrived."}


def test_account(run):
    """Test connection for a Bilibili account (studio/acctest.py): read-only."""
    acc = run.acc
    if acc.get("method") == "cookie":
        run.warn("Unofficial", COOKIE_WARNING)
        if not cookie_allowed(acc.get("owner")):
            raise CookieOff(COOKIE_OFF)
        if acc.get("reconnect"):
            raise CookieExpired(acc.get("reconnect_why") or EXPIRED)
        nav = _data(_send("GET", NAV, headers=_cookie_headers(acc), timeout=20), "Checking the Bilibili cookie")
        if not nav.get("isLogin"):
            raise CookieExpired(EXPIRED)
        run.ok("Cookie signs in", str(nav.get("uname") or acc.get("name") or ""))
        run.facts.append(["Profile", str(nav.get("uname") or acc.get("name") or "")])
        run.facts.append(["Way of posting", "Cookie (unofficial)"])
        return
    if not all(accounts._acc_keys(acc, "bilibili")):
        raise accounts.NeedsReconnect(NO_APP)
    _token(acc, force=True)
    run.ok("Sign-in renews", "Bilibili renewed the sign-in with the app.")
    info = _open(acc, "GET", "/user/account/info", "Reading the Bilibili account")
    run.ok("Account", str(info.get("name") or acc.get("name") or ""))
    run.facts.append(["Profile", str(info.get("name") or acc.get("name") or "")])
    run.facts.append(["Way of posting", "Bilibili Open Platform (official)"])
    run.info("Visibility", "Bilibili reviews each video before it is public.")


def public_bits(acc) -> dict:
    """What the page may know about a Bilibili account: never a token or a cookie."""
    out = {"method": acc.get("method") or "open", "tid": acc.get("tid") or 0,
           "copyright": acc.get("copyright") or "auto"}
    if acc.get("method") == "cookie":
        out.update(cookie_saved=acc.get("cookie_saved"), last_used=acc.get("last_used"))
    return out


def save_choices(acc, patch: dict) -> dict:
    """A person's choices for one Bilibili account: the category and original/repost."""
    if "tid" in patch:
        t = int(patch.get("tid") or 0)
        if t and t not in CATEGORY_IDS:
            raise ValueError("Pick a category from the list.")
        acc["tid"] = t
    if "copyright" in patch:
        acc["copyright"] = "original" if patch.get("copyright") == "original" else "auto"
    accounts._put(acc)
    return public_bits(acc)


def cookie_upload_switch(on: bool) -> dict:
    """The owner's switch for cookie posting (kept with the other Bilibili settings, studio/bili.py)."""
    from . import atomic
    with bili._lock:
        d = dict(bili._read())
        d["cookie_upload"] = bool(on)
        atomic.write_json(bili._file(), d, mode=0o600)
        bili._saved["at"] = None
    return bili.public()

