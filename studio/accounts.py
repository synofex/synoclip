"""Each user's connected social accounts and personal settings (alerts, posting pause).

Stored under users/<user>/accounts. People connect YouTube, Instagram and TikTok with one click: they sign in on the
platform's own page and come back. For that, an app has to be registered with each platform (its id and secret):

- the server's app, set once by whoever runs the server, in .env or in the dashboard (Integrations, Set up), or
- a user's own app, which any user may register with the platform themselves and paste into their own Integrations
  page ("bring your own app"). It is kept in that user's folder (users/<user>/apps.json) and used only for them.

Which app is used: the user's own when they saved one, otherwise the server's. The choice is made when Connect is
pressed, carried through the sign-in (the one-time state), and written on the connected account ("app": "own" or
"server"). Every later renewal of that account's sign-in uses that same app, looked up by the account's owner, never
whoever happens to be asking. If a user removes or replaces their own app, the accounts connected through it are
marked "reconnect needed" instead of quietly moving to another app. Secrets are never sent to any page."""
import base64
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx

from . import atomic, config, ctx

_lock = threading.RLock()
_states: dict = {}   # one-time values for the connect redirects: state -> (user id, when, platform, which app, app id, kind)

SECRET_KEYS = ("discord_webhook", "telegram_token")
SETTING_DEFAULTS = {"discord_webhook": "", "telegram_token": "", "telegram_chat": "", "paused": False,
                    "digest_hour": 8, "last_digest": "", "tour_done": False, "copyright_scan": False}

YT_SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"
IG = "https://graph.instagram.com"
IG_UPLOAD = "https://rupload.facebook.com/ig-api-upload/v21.0"
IG_SCOPES = "instagram_business_basic,instagram_business_content_publish"
TT = "https://open.tiktokapis.com/v2"
TT_SCOPES = "user.info.basic,video.publish"
FB_VER = "v21.0"
FB = f"https://graph.facebook.com/{FB_VER}"
FB_UPLOAD = f"https://rupload.facebook.com/video-upload/{FB_VER}"
FB_SCOPES = "pages_show_list,pages_read_engagement,pages_manage_posts,read_insights,business_management"   # business_management: only to find Pages owned by a Business portfolio
# Instagram through Facebook Login: the same Meta app as Facebook Pages, signed in with Facebook. Posting needs the
# first three; pages_read_engagement and business_management only help find the Pages (never required).
IGFB_SCOPES = "instagram_basic,instagram_content_publish,pages_show_list,pages_read_engagement,business_management"
IGFB_NEED = ("instagram_basic", "instagram_content_publish", "pages_show_list")
PLATFORM_NAMES = {"youtube": "YouTube", "instagram": "Instagram", "tiktok": "TikTok", "facebook": "Facebook",
                  "bilibili": "Bilibili"}      # Bilibili: studio/bilipost.py


def _dir(uid=None) -> Path:
    d = config.user_dir(uid or ctx.uid()) / "accounts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _read(name, default, uid=None):
    f = _dir(uid) / name
    if not f.exists():
        return default
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except ValueError:
        return default


def _write(name, data, uid=None):
    u = uid or ctx.uid()
    with _lock:
        d = _dir(u)
        atomic.write_json(d / name, data, indent=1, mode=0o600)    # posting tokens: readable by the app only
        if name == "settings.json":
            _settings_mem[u] = {**SETTING_DEFAULTS, **data}
    ctx.bump(u)


# ------------------------------------------------------------------ the server's apps with each platform
# name -> (what the platform calls the id, what it calls the secret, .env names for both)
APPS = {"google": ("Client ID", "Client secret", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"),
        "instagram": ("Instagram app ID", "Instagram app secret", "SYNOFEX_IG_APP_ID", "SYNOFEX_IG_APP_SECRET"),
        "tiktok": ("Client key", "Client secret", "SYNOFEX_TIKTOK_CLIENT_KEY", "SYNOFEX_TIKTOK_CLIENT_SECRET"),
        "facebook": ("Facebook app ID", "Facebook app secret", "SYNOFEX_FB_APP_ID", "SYNOFEX_FB_APP_SECRET"),
        "bilibili": ("Client ID", "App secret", "SYNOFEX_BILIBILI_CLIENT_ID", "SYNOFEX_BILIBILI_CLIENT_SECRET")}
APP_FOR = {"youtube": "google", "instagram": "instagram", "tiktok": "tiktok", "facebook": "facebook",
           "bilibili": "bilibili"}
_apps_seen = {"at": None, "data": {}}


def _apps_file() -> Path:
    return config.DATA_DIR / "apps.json"


def _apps_saved() -> dict:
    f = _apps_file()
    try:
        at = f.stat().st_mtime_ns
    except OSError:
        at = 0
    if _apps_seen["at"] != at:
        try:
            data = json.loads(f.read_text(encoding="utf-8")) if at else {}
        except (OSError, ValueError):
            data = {}
        _apps_seen.update(at=at, data=data if isinstance(data, dict) else {})
    return _apps_seen["data"]


def app_keys(name: str) -> tuple:
    """(id, secret) of the server's app with this platform: what the dashboard saved, or else .env."""
    saved = _apps_saved().get(name) or {}
    if saved.get("id") and saved.get("secret"):
        return saved["id"], saved["secret"]
    if name == "google":
        return config.google_client()
    _l1, _l2, id_env, secret_env = APPS[name]
    return (config.env(id_env) or "").strip(), (config.env(secret_env) or "").strip()


def server_ready(platform: str) -> bool:
    return all(app_keys(APP_FOR[platform]))


def can_connect(platform: str, uid=None) -> bool:
    """Can this user press Connect: they saved their own app, or the server has one."""
    return bool(app_choice(uid if uid is not None else ctx.uid_or_none(), platform))


def redirect_for(platform: str) -> str:
    return f"{config.PUBLIC_URL}/oauth/{platform}/callback"


def apps_public() -> dict:
    """For the setup panel: whether each app is set, never its secret."""
    out = {}
    for platform, name in APP_FOR.items():
        cid, secret = app_keys(name)
        out[platform] = {"ready": bool(cid and secret), "id_label": APPS[name][0], "secret_label": APPS[name][1],
                         "id_hint": cid[:6] + "…" if len(cid) > 10 else cid, "redirect": redirect_for(platform),
                         "https": config.PUBLIC_URL.startswith("https://"),
                         "from_dashboard": bool((_apps_saved().get(name) or {}).get("id"))}
    return out


def save_app(platform: str, cid: str, secret: str) -> dict:
    """Save the server's app for a platform, from the dashboard. An empty secret keeps the saved one."""
    if platform not in APP_FOR:
        raise ValueError("Unknown platform.")
    name = APP_FOR[platform]
    cid, secret = str(cid or "").strip()[:200], str(secret or "").strip()[:300]
    old = _apps_saved().get(name) or {}
    if not cid and not secret:
        raise ValueError(f"Paste the {APPS[name][0]} and {APPS[name][1]}.")
    cid = cid or old.get("id", "")                # only a new secret typed: keep the saved id
    if not re.fullmatch(r"[\w.\-]{4,200}", cid):
        raise ValueError(f"Paste the {APPS[name][0]} exactly as the platform shows it.")
    secret = secret or (old.get("secret") if old.get("id") == cid else "")
    if not secret:
        raise ValueError(f"Paste the {APPS[name][1]} too.")
    with _lock:
        data = dict(_apps_saved())
        data[name] = {"id": cid, "secret": secret}
        atomic.write_json(_apps_file(), data, mode=0o600)
        _apps_seen["at"] = None
    return apps_public()


# ------------------------------------------------------------------ each user's own apps ("bring your own app")
# What a real id and secret look like on each platform. Anything else is refused before it is saved, so a value
# pasted into the wrong box (or a stray space, quote or line break) is caught at once.
OWN_SHAPES = {
    "youtube": (r"\d{5,30}-[a-z0-9]{8,64}\.apps\.googleusercontent\.com", r"[A-Za-z0-9_\-]{20,100}"),
    "instagram": (r"\d{8,25}", r"[A-Za-z0-9]{24,64}"),
    "tiktok": (r"[A-Za-z0-9]{10,40}", r"[A-Za-z0-9_\-]{20,100}"),
    "facebook": (r"\d{8,25}", r"[A-Za-z0-9]{24,64}"),
    "bilibili": (r"[A-Za-z0-9]{8,40}", r"[A-Za-z0-9]{16,80}"),
}
CONSOLES = {"youtube": "Google Cloud", "instagram": "Meta for Developers", "tiktok": "TikTok for Developers",
            "facebook": "Meta for Developers", "bilibili": "the Bilibili Open Platform"}
SCOPE_LIST = {"youtube": YT_SCOPES.split(), "instagram": IG_SCOPES.split(","), "tiktok": TT_SCOPES.split(","),
              "facebook": FB_SCOPES.split(","),
              "bilibili": ["account info", "video submission"]}         # what to ask for on open.bilibili.com
_own_seen: dict = {}     # user id -> (file time, saved apps)


class NeedsReconnect(RuntimeError):
    """The app this account was connected with is gone or was replaced: the owner has to press Connect again."""


class CookieExpired(NeedsReconnect):
    """A Bilibili account added with a pasted cookie (studio/bilipost.py) no longer signs in: only a new cookie
    fixes it, so its posts stop at once instead of being tried again."""


def _own_file(uid: str) -> Path:
    return config.user_dir(uid) / "apps.json"


def own_apps(uid) -> dict:
    """This user's own apps, by platform: {"youtube": {"id", "secret", "saved"}}. Secrets stay on the server."""
    if not uid:
        return {}
    f = _own_file(uid)
    try:
        at = f.stat().st_mtime_ns
    except OSError:
        at = 0
    seen = _own_seen.get(uid)
    if seen and seen[0] == at:
        return seen[1]
    data = atomic.read_json(f, {}) if at else {}
    data = data if isinstance(data, dict) else {}
    if len(_own_seen) > 5000:
        _own_seen.clear()
    _own_seen[uid] = (at, data)
    return data


def own_keys(uid, platform: str) -> tuple:
    e = own_apps(uid).get(platform) or {}
    return (e["id"], e["secret"]) if e.get("id") and e.get("secret") else ("", "")


def app_choice(uid, platform: str) -> str:
    """Which app a new Connect uses for this user: "own" when they saved one, else "server" when it is set, else ""."""
    if platform not in APP_FOR:
        return ""
    if uid and all(own_keys(uid, platform)):
        return "own"
    return "server" if server_ready(platform) else ""


def keys_for(uid, platform: str, which: str) -> tuple:
    """(id, secret) of one named app: this user's own, or the server's. Never falls back from one to the other."""
    if which == "own":
        return own_keys(uid, platform)
    if which == "server":
        return app_keys(APP_FOR[platform])
    return "", ""


def _hint(cid: str) -> str:
    cid = cid.removesuffix(".apps.googleusercontent.com")
    return cid[:6] + "…" + cid[-4:] if len(cid) > 12 else cid[:3] + "…" if len(cid) > 4 else "…"


def my_apps_public(uid) -> dict:
    """For the user's own Integrations page: whether they saved an app (and a hint of its id), whether the server has
    one, which one Connect will use, and what to register. Never a secret."""
    out, mine = {}, own_apps(uid)
    for platform, name in APP_FOR.items():
        e = mine.get(platform) or {}
        own = bool(e.get("id") and e.get("secret"))
        server = server_ready(platform)
        out[platform] = {"own": own, "id_hint": _hint(e["id"]) if own else "", "saved": e.get("saved") if own else None,
                         "server": server, "using": "own" if own else "server" if server else "",
                         "id_label": APPS[name][0], "secret_label": APPS[name][1], "console": CONSOLES[platform],
                         "redirect": redirect_for(platform), "https": config.PUBLIC_URL.startswith("https://"),
                         "scopes": SCOPE_LIST[platform], "checkable": platform in CHECKS}
    return out


def app_platform(acc) -> str:
    """Whose app an account was connected with. An Instagram account added with "Continue with Facebook" uses the
    Facebook app, so replacing or removing the Facebook app is what affects it."""
    return acc.get("app_platform") or acc.get("platform") or ""


def _flag_reconnect(uid: str, platform: str, keep_id: str = None) -> int:
    """Mark this user's accounts connected through their own app as needing Connect again. With keep_id, accounts
    connected through an app with that same id are left alone (only the secret changed)."""
    n = 0
    with _lock:
        raw = _read("accounts.json", [], uid)
        for a in raw if isinstance(raw, list) else []:
            if app_platform(a) == platform and a.get("app") == "own" and not a.get("reconnect") \
                    and (keep_id is None or a.get("app_id") != keep_id):
                a["reconnect"] = True
                n += 1
        if n:
            _write("accounts.json", raw, uid)
    return n


def save_own_app(uid: str, platform: str, cid, secret) -> dict:
    """Save a user's own app for one platform. An empty secret keeps the saved one when the id is unchanged."""
    if platform not in APP_FOR:
        raise ValueError("Unknown platform.")
    name, (id_re, secret_re) = APP_FOR[platform], OWN_SHAPES[platform]
    id_label, secret_label = APPS[name][0], APPS[name][1]
    cid, secret = str(cid or "").strip(), str(secret or "").strip()
    old = own_apps(uid).get(platform) or {}
    if not cid and not secret:
        raise ValueError(f"Paste the {id_label} and {secret_label}.")
    cid = cid or old.get("id", "")
    if len(cid) > 200 or not re.fullmatch(id_re, cid):
        raise ValueError(f"That {id_label} doesn't look right. Copy it again from {CONSOLES[platform]}, exactly as shown.")
    secret = secret or (old.get("secret", "") if old.get("id") == cid else "")
    if not secret:
        raise ValueError(f"Paste the {secret_label} too.")
    if len(secret) > 300 or not re.fullmatch(secret_re, secret) or secret == cid:
        raise ValueError(f"That {secret_label} doesn't look right. Copy it again from {CONSOLES[platform]}, exactly as shown.")
    with _lock:
        data = dict(own_apps(uid))
        data[platform] = {"id": cid, "secret": secret, "saved": time.time()}
        f = _own_file(uid)
        f.parent.mkdir(parents=True, exist_ok=True)
        atomic.write_json(f, data, mode=0o600)          # readable by the app only, where the system allows it
        _own_seen.pop(uid, None)
    if old.get("id") and old["id"] != cid:              # a different app: accounts made through the old one must reconnect
        _flag_reconnect(uid, platform, keep_id=cid)
    ctx.bump(uid)
    return my_apps_public(uid)


def remove_own_app(uid: str, platform: str) -> dict:
    """Forget a user's own app. Accounts connected through it are marked "reconnect needed": they are never moved
    to the server's app without the person knowing."""
    if platform not in APP_FOR:
        raise ValueError("Unknown platform.")
    with _lock:
        data = dict(own_apps(uid))
        had = data.pop(platform, None)
        if had is not None:
            atomic.write_json(_own_file(uid), data, mode=0o600)
            _own_seen.pop(uid, None)
    n = _flag_reconnect(uid, platform) if had is not None else 0
    ctx.bump(uid)
    return {"apps": my_apps_public(uid), "reconnect": n}


# A quick check of a saved id and secret without anyone signing in, where the platform offers one. Each answers
# True (the platform accepted the app), False (it said the id or secret is wrong) or None (could not tell).
def _check_google(cid, secret):
    r = httpx.post("https://oauth2.googleapis.com/token", data={
        "code": "synofex-check", "client_id": cid, "client_secret": secret,
        "redirect_uri": redirect_for("youtube"), "grant_type": "authorization_code"}, timeout=20)
    err = _json(r).get("error")
    return True if err == "invalid_grant" else False if err in ("invalid_client", "unauthorized_client") else None


def _check_tiktok(cid, secret):
    r = httpx.post(f"{TT}/oauth/token/", data={"client_key": cid, "client_secret": secret, "grant_type": "client_credentials"},
                   headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=20)
    d = _json(r)
    return True if d.get("access_token") else False if "client" in str(d.get("error", "")) else None


def _check_facebook(cid, secret):
    r = httpx.get(f"{FB}/oauth/access_token", params={"client_id": cid, "client_secret": secret,
                                                       "grant_type": "client_credentials"}, timeout=20)
    d = _json(r)
    if d.get("access_token"):
        return True
    return False if isinstance(d.get("error"), dict) and d["error"].get("code") in (1, 101, 190) else None


def _json(r) -> dict:
    try:
        d = r.json()
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


CHECKS = {"youtube": _check_google, "tiktok": _check_tiktok, "facebook": _check_facebook}


def check_own_app(uid: str, platform: str) -> dict:
    if platform not in APP_FOR:
        raise ValueError("Unknown platform.")
    cid, secret = own_keys(uid, platform)
    if not (cid and secret):
        raise ValueError(f"Save your own {PLATFORM_NAMES[platform]} app first.")
    if platform not in CHECKS:
        return {"ok": None, "message": f"{PLATFORM_NAMES[platform]} can only check the app when you press Connect."}
    try:
        ok = CHECKS[platform](cid, secret)
    except httpx.HTTPError:
        ok = None
    return {"ok": ok, "message": f"{CONSOLES[platform]} accepted your app's id and secret." if ok
            else "The platform says the id or secret is wrong. Copy both again and save." if ok is False
            else "Couldn't check right now. You can still press Connect to try it."}


# ------------------------------------------------------------------ the sign-in round trip
def _new_state(platform: str, which: str, cid: str, kind: str = "") -> str:
    state = secrets.token_urlsafe(24)
    now = time.time()
    for k in [k for k, v in list(_states.items()) if now - v[1] > 900]:
        _states.pop(k, None)
    if len(_states) > 5000:                  # someone pressing Connect over and over: drop the oldest half
        for k in sorted(_states, key=lambda k: _states[k][1])[:2500]:
            _states.pop(k, None)
    _states[state] = (ctx.uid(), now, platform, which, cid, kind)
    return state


def _take_state(state: str, platform: str) -> tuple:
    """The app chosen when this sign-in started, for the user it was started by. Anyone else's state is refused
    (and left alone, so it cannot be spoiled for its owner)."""
    got = _states.get(state or "")
    if not got or got[0] != ctx.uid() or got[2] != platform or time.time() - got[1] > 900:
        raise ValueError("This sign-in has expired. Press Connect again.")
    _states.pop(state, None)
    return got[3], got[4], got[5]


def state_kind(state: str) -> str:
    """What a sign-in that is coming back was for ("ig_fb": Instagram through Facebook), without using it up. Only
    for wording messages; connect_finish checks the state properly."""
    got = _states.get(state or "")
    return got[5] if got and got[0] == ctx.uid_or_none() else ""


def connect_url(platform: str, via: str = "") -> str:
    """Where the Connect button sends the browser: the platform's own sign-in page, for the app this user uses.
    Instagram with via="facebook" signs in with Facebook through the Facebook app ("Continue with Facebook")."""
    if platform not in APP_FOR:
        raise ValueError("Unknown platform.")
    uid = ctx.uid()
    if platform == "instagram" and via == "facebook":
        which = app_choice(uid, "facebook")
        if not which:
            raise ValueError("Set up the Facebook app in Integrations, Facebook first, then press Continue with Facebook.")
        cid, _ = keys_for(uid, "facebook", which)
        # the Facebook redirect address, so nothing new has to be added in the Meta app; the state says what it is for
        state = _new_state("facebook", which, cid, "ig_fb")
        return f"https://www.facebook.com/{FB_VER}/dialog/oauth?" + urlencode({
            "client_id": cid, "redirect_uri": redirect_for("facebook"), "response_type": "code", "scope": IGFB_SCOPES,
            "state": state})
    which = app_choice(uid, platform)
    if not which and platform == "bilibili":
        from . import bilipost
        raise ValueError(bilipost.NO_APP)
    if not which:
        raise ValueError(f"Add your own {PLATFORM_NAMES[platform]} app in Integrations first, then press Connect.")
    cid, _ = keys_for(uid, platform, which)
    state, redirect = _new_state(platform, which, cid), redirect_for(platform)
    if platform == "youtube":
        return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
            "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": YT_SCOPES,
            "access_type": "offline", "prompt": "consent", "state": state})
    if platform == "instagram":
        return "https://www.instagram.com/oauth/authorize?" + urlencode({
            "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": IG_SCOPES, "state": state})
    if platform == "facebook":
        return f"https://www.facebook.com/{FB_VER}/dialog/oauth?" + urlencode({
            "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": FB_SCOPES, "state": state})
    if platform == "bilibili":
        from . import bilipost
        return bilipost.connect_url(cid, state)
    return "https://www.tiktok.com/v2/auth/authorize/?" + urlencode({
        "client_key": cid, "redirect_uri": redirect, "response_type": "code", "scope": TT_SCOPES, "state": state})


def connect_finish(platform: str, code: str, state: str) -> dict:
    which, cid, kind = _take_state(state, platform)
    code = (code or "").split("#")[0]           # Instagram adds "#_" to the code
    if not code:
        raise ValueError("The platform did not send a sign-in code. Try again.")
    uid = ctx.uid()
    keys = keys_for(uid, platform, which)       # the same app the sign-in started with, for the same user
    if not all(keys) or keys[0] != cid:
        raise ValueError("The app used for this sign-in was changed or removed meanwhile. Press Connect again.")
    app = {"owner": uid, "app": which, "app_id": cid}
    t0 = time.time()
    if kind == "ig_fb":
        out = _instagram_fb_finish(code, keys, app)
    else:
        from . import bilipost
        out = {"youtube": _youtube_finish, "instagram": _instagram_finish, "tiktok": _tiktok_finish,
               "facebook": _facebook_finish, "bilibili": bilipost.finish}[platform](code, keys, app)
    # every account this sign-in (re)connected: its posts waiting for a fix are tried now, not hours later (one
    # Facebook connect can bring back several Pages and Instagram accounts; only the first is tested after it)
    try:
        from . import posting
        for a in _all(uid):
            if (a.get("added") or 0) >= t0:
                posting.wake_account(a["id"], uid=uid)
    except Exception:  # noqa: BLE001
        pass
    return out


def _acc_keys(acc, platform: str) -> tuple:
    """(id, secret) of the app this account was connected with, looked up by the account's owner (passed on the
    account, never taken from whoever is asking). An account made with the user's own app never falls back to the
    server's."""
    _usable(acc)
    if (acc.get("app") or "server") == "own":
        cid, secret = own_keys(acc.get("owner"), platform)
        if not (cid and secret) or (acc.get("app_id") and cid != acc["app_id"]):
            raise NeedsReconnect(f"{acc.get('name', 'This account')} needs reconnecting: the app it was connected with "
                                 "was removed or replaced. Press Connect again in Integrations.")
        return cid, secret
    return app_keys(APP_FOR[platform])


def _usable(acc):
    if acc.get("reconnect") and acc.get("method") == "cookie":
        raise CookieExpired(acc.get("reconnect_why") or "Paste a new Bilibili cookie in Integrations, Bilibili.")
    if acc.get("reconnect"):
        raise NeedsReconnect(acc.get("reconnect_why") or
                             f"{acc.get('name', 'This account')} needs reconnecting: the app it was connected with was "
                             "removed or replaced. Press Connect again in Integrations.")


# ------------------------------------------------------------------ links the platforms can fetch a clip from
# Instagram takes a video by address, not as an upload. Each address works for one clip, for one hour, and is
# signed, so it cannot be guessed or changed to reach anything else.
def _link_key() -> bytes:
    f = config.DATA_DIR / "link.key"
    if not f.exists():
        with _lock:
            if not f.exists():
                f.write_bytes(secrets.token_bytes(32))
                try:
                    f.chmod(0o600)
                except OSError:
                    pass
    return f.read_bytes()


def clip_link(job_id: str, file_name: str, seconds: int = 3600) -> str:
    body = json.dumps([ctx.uid(), job_id, file_name, int(time.time() + seconds)], separators=(",", ":")).encode()
    b = base64.urlsafe_b64encode(body).decode().rstrip("=")
    sig = base64.urlsafe_b64encode(hmac.new(_link_key(), b.encode(), hashlib.sha256).digest()[:18]).decode().rstrip("=")
    return f"{config.PUBLIC_URL}/pub/{b}.{sig}{Path(file_name).suffix}"


def read_clip_link(token: str):
    """(user id, job id, file name) for a valid, unexpired link, else None."""
    try:
        b, sig = token.split(".")
        want = base64.urlsafe_b64encode(hmac.new(_link_key(), b.encode(), hashlib.sha256).digest()[:18]).decode().rstrip("=")
        if not hmac.compare_digest(sig, want):
            return None
        uid, job_id, name, until = json.loads(base64.urlsafe_b64decode(b + "=" * (-len(b) % 4)))
        if time.time() > until or not re.fullmatch(r"[\w\-]+\.(?:mp4|jpg)", name):
            return None
        return uid, job_id, name
    except (ValueError, TypeError):
        return None


# ------------------------------------------------------------------ settings
_settings_mem: dict = {}


def settings() -> dict:
    u = ctx.uid()
    if u not in _settings_mem:
        _settings_mem[u] = {**SETTING_DEFAULTS, **_read("settings.json", {})}
    return dict(_settings_mem[u])


def copyright_screening() -> bool:
    # External rendering workers read changes saved by the web process.
    return _read("settings.json", {}).get("copyright_scan") is True


def save_settings(patch: dict) -> dict:
    was_paused = settings().get("paused")
    s = _save_settings(patch)
    if was_paused and not s.get("paused"):      # posting resumed: what fell due meanwhile is spaced out again, not sent at once
        import threading
        uid = ctx.uid()

        def again():
            try:
                from . import posting
                with ctx.as_user(uid):
                    posting.respace_all()
            except Exception:  # noqa: BLE001 - never stops the setting from being saved
                pass
        threading.Thread(target=again, daemon=True).start()
    return s


def _save_settings(patch: dict) -> dict:
    with _lock:
        s = settings()
        for k, v in patch.items():
            if k not in SETTING_DEFAULTS:
                continue
            if k in ("paused", "tour_done"):
                v = bool(v)
            elif k == "copyright_scan":
                if not isinstance(v, bool):
                    raise ValueError("Choose whether to screen clips for copyright risk.")
            elif k == "digest_hour":
                v = max(0, min(23, int(v)))
            elif v is None:
                v = ""      # sent on purpose (Integrations, Disconnect): forget what was saved, where a blank means "keep"
            else:
                v = str(v).strip()[:300]
                if k == "discord_webhook" and v and not v.startswith("https://discord.com/api/webhooks/"):
                    raise ValueError("That doesn't look like a Discord webhook link.")
                if k in SECRET_KEYS and v == "":
                    continue  # blank means "keep what is saved"
            s[k] = v
        _write("settings.json", s)
        return s


def public_settings() -> dict:
    s = settings()
    return {k: (bool(v) if k in SECRET_KEYS else v) for k, v in s.items()}


# ------------------------------------------------------------------ accounts
def _all(uid=None) -> list:
    """One user's accounts. Each carries its owner (the folder it was read from), so code renewing a sign-in in the
    background knows whose app to use without asking the request."""
    u = uid or ctx.uid()
    raw = _read("accounts.json", [], u)
    out = []
    for a in raw if isinstance(raw, list) else []:
        if isinstance(a, dict) and a.get("platform") in PLATFORM_NAMES:
            a["owner"] = u
            out.append(a)
    return out


def get(aid, uid=None):
    return next((a for a in _all(uid) if a["id"] == aid), None)


def list_accounts() -> list:
    def extra(a):
        if a["platform"] != "bilibili":
            return {}
        from . import bilipost
        return {"bilibili": bilipost.public_bits(a)}       # never its tokens or cookie
    if any("username" not in a and a["platform"] in ("youtube", "facebook") for a in _all()):
        fill_usernames(ctx.uid())
    return [{"id": a["id"], "platform": a["platform"], "label": PLATFORM_NAMES[a["platform"]], "name": a["name"],
             "username": username(a), "added": a["added"], "detail": a.get("detail", ""), "app": a.get("app") or "server",
             "login": "facebook" if via_facebook(a) else "", **extra(a),
             "reconnect": bool(a.get("reconnect")), "last_test": _test_brief(a.get("last_test"))} for a in _all()]


def username(a) -> str:
    """The account's handle, "@name", as the platforms show it ("" when it has none, or it is not known yet)."""
    got = str(a.get("username") or "")
    if not got and a.get("platform") in ("instagram", "tiktok") and str(a.get("name", "")).startswith("@"):
        got = a["name"]
    return got if not got or got.startswith("@") else "@" + got


_filling: set = set()      # users whose older accounts are being asked for their handle


def fill_usernames(uid: str):
    """Accounts connected before handles were kept: each is asked for its handle once, in the background."""
    if uid in _filling:
        return
    _filling.add(uid)

    def run():
        try:
            with ctx.as_user(uid):
                for a in _all(uid):
                    if "username" in a or a["platform"] not in ("youtube", "facebook"):
                        continue
                    try:
                        got = _ask_username(a)
                    except Exception:  # noqa: BLE001 - only for showing: the name stays
                        got = ""
                    with _lock:
                        alls = _all(uid)
                        for x in alls:
                            if x["id"] == a["id"]:
                                x["username"] = got
                        _write("accounts.json", alls, uid)
        finally:
            _filling.discard(uid)

    threading.Thread(target=run, daemon=True, name="account-usernames").start()


def _ask_username(a) -> str:
    if a["platform"] == "youtube":
        r = _check(httpx.get("https://www.googleapis.com/youtube/v3/channels", params={"part": "snippet", "id": a["id"][3:]},
                             headers={"Authorization": f"Bearer {_yt_token(a)}"}, timeout=30), "Reading the channel").json()
        return str(((r.get("items") or [{}])[0].get("snippet") or {}).get("customUrl") or "")
    r = httpx.get(f"{FB}/{a['page_id']}", params={"fields": "username", "access_token": a["token"]}, timeout=30)
    return str(r.json().get("username") or "") if r.status_code == 200 else ""


def _test_brief(t):
    if not isinstance(t, dict):
        return None
    return {"ok": bool(t.get("ok")), "at": t.get("at"), "title": (t.get("problem") or {}).get("title", "")}


def save_test(acc, result: dict):
    """Keep the last Test connection result on the account (it holds no token or secret: studio/acctest.py)."""
    fresh = get(acc["id"], uid=acc.get("owner"))
    if fresh:
        fresh["last_test"] = result
        _put(fresh)
    if result.get("ok"):
        # connected again or fixed: the posts waiting for this account are tried now, not hours later
        try:
            from . import posting
            posting.wake_account(acc["id"], uid=acc.get("owner"))
        except Exception:  # noqa: BLE001
            pass


def _put(acc):
    u = acc.get("owner") or ctx.uid()
    with _lock:
        alls, new = _all(u), dict(acc, owner=u)
        at = next((i for i, a in enumerate(alls) if a["id"] == acc["id"]), None)
        if at is None:
            alls.append(new)
        else:
            alls[at] = new                        # keep its place in the list
        _write("accounts.json", alls, u)


def remove(aid):
    with _lock:
        _write("accounts.json", [a for a in _all() if a["id"] != aid])
    try:                                    # its waiting uploads are cancelled and no streamer keeps it ticked
        from . import posting
        posting.forget_account(ctx.uid(), aid)
    except Exception:  # noqa: BLE001
        pass


# Meta counts every call an app makes and allows about 200 an hour per person who connected it (seen live: one app,
# six studios posting, "(#4) Application request limit reached"). Each answer reports how much is used, in
# X-App-Usage / X-Business-Use-Case-Usage (percent). Posting to Facebook and Instagram waits while it is high.
_meta_use = {"pct": 0.0, "at": 0.0}
META_BUSY_PCT = 80.0


def _meta_meter(r):
    try:
        h = getattr(r, "headers", None) or {}
        best = 0.0
        for name in ("x-app-usage", "x-business-use-case-usage", "x-ad-account-usage"):
            raw = h.get(name) if hasattr(h, "get") else None
            if not raw:
                continue
            for m in re.finditer(r'"(?:call_count|total_cputime|total_time|acc_id_util_pct)"\s*:\s*(\d+(?:\.\d+)?)', raw):
                best = max(best, float(m.group(1)))
        if best or "x-app-usage" in {k.lower() for k in getattr(h, "keys", lambda: [])()}:
            _meta_use.update(pct=best, at=time.time())
        if getattr(r, "status_code", 0) in (400, 403) and re.search(r'"code"\s*:\s*(4|17|32|613)\b', getattr(r, "text", "") or ""):
            _meta_use.update(pct=100.0, at=time.time())        # the limit itself: rest for a while
    except Exception:  # noqa: BLE001 - only a meter
        pass


def meta_busy() -> bool:
    """True while Meta says this server's apps used most of their hourly calls (an answer from the last 15 min)."""
    return _meta_use["pct"] >= META_BUSY_PCT and time.time() - _meta_use["at"] < 900


def _wait_steps(total=900):
    """Pauses between status checks while a platform processes a video: 10 s, 15, 20, then every 30 s."""
    waited, steps = 0, [10, 15, 20]
    while waited < total:
        d = steps.pop(0) if steps else 30
        yield d
        waited += d


def _check(r, what):
    if "facebook.com" in str(getattr(getattr(r, "request", None), "url", "") or "") or "instagram.com" in str(getattr(getattr(r, "request", None), "url", "") or ""):
        _meta_meter(r)
    if r.status_code >= 400:
        raise RuntimeError(f"{what} failed ({r.status_code}): {r.text[:300]}")
    return r


# ------------------------------------------------------------------ how far an upload got
# Each upload writes down, as it goes, the moment from which the platform may already have the video, and the ids
# the platform gave it. When an upload then fails with no clear answer (the line dropped, it timed out), the post
# queue (studio/posting.py) uses this to look the video up on the platform instead of sending it a second time.
_trace = threading.local()


def trace_begin() -> dict:
    """Start a fresh record for the upload about to run on this thread, and return it."""
    _trace.d = {}
    return _trace.d


def _note(**kw):
    d = getattr(_trace, "d", None)
    if d is not None:
        d.update(kw)


class Unsure(RuntimeError):
    """The upload went out but we stopped waiting before the platform said how it went."""


def find_upload(acc, landed: dict) -> dict:
    """After an upload whose answer was lost: is the video on the platform? `landed` is what the upload wrote down.
    Returns {"state": "posted", "id", "url"} when it is there, {"state": "missing"} when it surely is not (safe to
    send again), {"state": "wait"} when the platform is still working on it or could not be reached just now, and
    {"state": "unknown", "why"} when there is no way to tell. Never raises."""
    try:
        pf = acc.get("platform")
        if pf == "youtube":
            return _yt_find(acc, landed)
        if pf == "instagram":
            return _ig_find(acc, landed)
        if pf == "tiktok":
            return _tt_find(acc, landed)
        if pf == "facebook":
            return _fb_find(acc, landed)
        if pf == "bilibili":
            from . import bilipost
            return bilipost.find(acc, landed)
        return {"state": "unknown", "why": "That kind of account can't be checked."}
    except httpx.TransportError:
        return {"state": "wait"}
    except Exception as e:  # noqa: BLE001
        return {"state": "unknown", "why": str(e)[:200]}


# ------------------------------------------------------------------ YouTube
def youtube_ready(uid=None) -> bool:
    return can_connect("youtube", uid)


def _youtube_finish(code: str, keys: tuple, app: dict) -> dict:
    cid, secret = keys
    tok = _check(httpx.post("https://oauth2.googleapis.com/token", data={
        "code": code, "client_id": cid, "client_secret": secret,
        "redirect_uri": redirect_for("youtube"), "grant_type": "authorization_code"}, timeout=30), "Google sign-in").json()
    if "refresh_token" not in tok:
        raise ValueError("Google did not return a long-lived sign-in. Remove Syno Clips' access in your Google account and connect again.")
    ch = _check(httpx.get("https://www.googleapis.com/youtube/v3/channels", params={"part": "snippet", "mine": "true"},
                          headers={"Authorization": f"Bearer {tok['access_token']}"}, timeout=30), "Reading the channel").json()
    if not ch.get("items"):
        raise ValueError("That Google account has no YouTube channel. Create one on YouTube, then connect again.")
    item = ch["items"][0]
    acc = {"id": f"yt_{item['id']}", "platform": "youtube", "name": item["snippet"]["title"], "added": time.time(),
           "username": str(item["snippet"].get("customUrl") or ""),
           "refresh_token": tok["refresh_token"], "access_token": tok["access_token"],
           "expires": time.time() + tok.get("expires_in", 3600) - 60, **app}
    _put(acc)
    return acc


def _yt_token(acc) -> str:
    _usable(acc)
    if acc.get("expires", 0) > time.time():
        return acc["access_token"]
    cid, secret = _acc_keys(acc, "youtube")
    tok = _check(httpx.post("https://oauth2.googleapis.com/token", data={
        "client_id": cid, "client_secret": secret,
        "refresh_token": acc["refresh_token"], "grant_type": "refresh_token"}, timeout=30),
        "Refreshing the YouTube sign-in").json()
    acc.update(access_token=tok["access_token"], expires=time.time() + tok.get("expires_in", 3600) - 60)
    _put(acc)
    return acc["access_token"]


def youtube_upload(acc, path: Path, title: str, description: str, tags: list, privacy: str):
    token = _yt_token(acc)
    meta = {"snippet": {"title": re.sub(r"[<>]", "", title)[:100] or "Clip", "description": re.sub(r"[<>]", "", description)[:4900],
                        "tags": tags[:15], "categoryId": "20"},
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False}}
    size = path.stat().st_size
    start = _check(httpx.post("https://www.googleapis.com/upload/youtube/v3/videos",
                              params={"uploadType": "resumable", "part": "snippet,status"}, json=meta,
                              headers={"Authorization": f"Bearer {token}", "X-Upload-Content-Type": "video/mp4",
                                       "X-Upload-Content-Length": str(size)}, timeout=60), "Starting the YouTube upload")
    # from here the video may reach YouTube even if the answer never comes back
    _note(sent=True, yt_session=start.headers["Location"], yt_size=size, yt_title=meta["snippet"]["title"], at=time.time())
    with path.open("rb") as f:
        done = _check(httpx.put(start.headers["Location"], content=f.read(),
                                headers={"Authorization": f"Bearer {token}", "Content-Type": "video/mp4"}, timeout=900),
                      "Uploading to YouTube").json()
    return done["id"], f"https://www.youtube.com/shorts/{done['id']}"


def youtube_video_stats(acc, ids: list) -> dict:
    out = {}
    for i in range(0, len(ids), 50):
        r = _check(httpx.get("https://www.googleapis.com/youtube/v3/videos",
                             params={"part": "statistics", "id": ",".join(ids[i:i + 50])},
                             headers={"Authorization": f"Bearer {_yt_token(acc)}"}, timeout=30), "Reading YouTube views").json()
        for it in r.get("items", []):
            out[it["id"]] = {
                key: it.get("statistics", {}).get(field)
                for key, field in (("views", "viewCount"), ("likes", "likeCount"), ("comments", "commentCount"))
            }
    return out


def social_post_stats(acc, remote_id: str) -> dict:
    """Engagement fields available on the owner's connected Meta account."""
    if acc["platform"] == "instagram":
        host, token = (FB, acc["token"]) if via_facebook(acc) else (IG, _ig_token(acc))
        filters = "like_count,comments_count"
    else:
        host, token = FB, acc["token"]
        filters = "reactions.type(LIKE).limit(0).summary(total_count),comments.limit(0).summary(total_count)"
    data = _check(httpx.get(f"{host}/{remote_id}", params={"fields": filters},
                             headers={"Authorization": f"Bearer {token}"}, timeout=15), "Reading post engagement").json()
    if acc["platform"] == "instagram":
        return {"likes": data.get("like_count"), "comments": data.get("comments_count")}
    return {key: data.get(field, {}).get("summary", {}).get("total_count")
            for key, field in (("likes", "reactions"), ("comments", "comments"))}


def social_followers(acc):
    """Follower or subscriber count when the connected account grants access."""
    platform = acc["platform"]
    if platform == "youtube":
        data = _check(httpx.get("https://www.googleapis.com/youtube/v3/channels",
                               params={"part": "statistics", "id": acc["id"].removeprefix("yt_")},
                               headers={"Authorization": f"Bearer {_yt_token(acc)}"}, timeout=15),
                      "Reading YouTube subscribers").json()
        stats = next(iter(data.get("items", [])), {}).get("statistics", {})
        return None if stats.get("hiddenSubscriberCount") else stats.get("subscriberCount")
    if platform == "instagram":
        host, token = (FB, acc["token"]) if via_facebook(acc) else (IG, _ig_token(acc))
        subject = acc["user_id"]
    elif platform == "facebook":
        host, token, subject = FB, acc["token"], acc["page_id"]
    else:
        return None
    data = _check(httpx.get(f"{host}/{subject}", params={"fields": "followers_count"},
                            headers={"Authorization": f"Bearer {token}"}, timeout=15), "Reading followers").json()
    return data.get("followers_count")


def _when(iso: str) -> float:
    """A platform's time ("2026-01-02T03:04:05Z") as seconds; 0 when it can't be read."""
    from datetime import datetime
    try:
        return datetime.fromisoformat(re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", str(iso).replace("Z", "+00:00"))).timestamp()
    except (TypeError, ValueError):
        return 0.0


def _yt_find(acc, landed: dict) -> dict:
    """First ask the upload itself (YouTube remembers an unfinished upload for a while): finished means posted,
    unfinished means not posted. If YouTube no longer knows it, look through the channel's latest uploads for the
    exact title, uploaded since the try."""
    auth = {"Authorization": f"Bearer {_yt_token(acc)}"}
    if landed.get("yt_session"):
        r = httpx.put(landed["yt_session"], content=b"", timeout=30,
                      headers={**auth, "Content-Length": "0", "Content-Range": f"bytes */{int(landed.get('yt_size') or 0)}"})
        if r.status_code in (200, 201):
            vid = (r.json() or {}).get("id")
            if vid:
                return {"state": "posted", "id": vid, "url": f"https://www.youtube.com/shorts/{vid}"}
        if r.status_code == 308:                      # YouTube is still waiting for the rest of the file: not posted
            return {"state": "missing"}
        if r.status_code >= 500:
            return {"state": "wait"}
    ch = _check(httpx.get("https://www.googleapis.com/youtube/v3/channels", params={"part": "contentDetails", "mine": "true"},
                          headers=auth, timeout=30), "Reading the channel").json()
    uploads = ((((ch.get("items") or [{}])[0]).get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads")
    if not uploads:
        return {"state": "unknown", "why": "YouTube did not list the channel's uploads."}
    got = _check(httpx.get("https://www.googleapis.com/youtube/v3/playlistItems",
                           params={"part": "snippet", "playlistId": uploads, "maxResults": 25},
                           headers=auth, timeout=30), "Reading the latest uploads").json()
    since = float(landed.get("at") or 0) - 600
    for it in got.get("items") or []:
        sn = it.get("snippet") or {}
        vid = (sn.get("resourceId") or {}).get("videoId")
        if vid and sn.get("title") == landed.get("yt_title") and _when(sn.get("publishedAt")) >= since:
            return {"state": "posted", "id": vid, "url": f"https://www.youtube.com/shorts/{vid}"}
    return {"state": "missing"}


# ------------------------------------------------------------------ Instagram (Instagram Login, professional accounts)
def _instagram_finish(code: str, keys: tuple, app: dict) -> dict:
    cid, secret = keys
    short = _check(httpx.post("https://api.instagram.com/oauth/access_token", data={
        "client_id": cid, "client_secret": secret, "grant_type": "authorization_code",
        "redirect_uri": redirect_for("instagram"), "code": code}, timeout=30), "Instagram sign-in").json()
    if isinstance(short.get("data"), list) and short["data"]:
        short = short["data"][0]
    if "instagram_business_content_publish" not in str(short.get("permissions", "instagram_business_content_publish")):
        raise ValueError("Syno Clips needs permission to publish. Connect again and leave every box ticked.")
    long = _check(httpx.get(f"{IG}/access_token", params={"grant_type": "ig_exchange_token", "client_secret": secret,
                                                         "access_token": short["access_token"]}, timeout=30),
                  "Keeping the Instagram sign-in").json()
    return _instagram_save(long["access_token"], app)


def _instagram_save(token: str, app: dict) -> dict:
    me = _check(httpx.get(f"{IG}/me", params={"fields": "user_id,username,account_type"},
                          headers={"Authorization": f"Bearer {token}"}, timeout=30), "Reading the Instagram account").json()
    kind = str(me.get("account_type") or "")
    acc = {"id": f"ig_{me['user_id']}", "platform": "instagram", "name": "@" + me["username"], "added": time.time(),
           "user_id": str(me["user_id"]), "token": token, "token_time": time.time(),
           "detail": {"BUSINESS": "Business account", "MEDIA_CREATOR": "Creator account"}.get(kind.upper(), ""), **app}
    _put(acc)
    return acc


def instagram_add(token: str) -> dict:
    """An account added with a token pasted from the Meta app dashboard (older way; Connect is the normal one)."""
    return _instagram_save(token.strip(), {"owner": ctx.uid(), "app": "pasted", "app_id": ""})


def _ig_token(acc) -> str:
    _usable(acc)
    if time.time() - acc.get("token_time", 0) > 7 * 86400:  # tokens last 60 days; refresh weekly
        try:
            r = _check(httpx.get(f"{IG}/refresh_access_token", params={"grant_type": "ig_refresh_token"},
                                 headers={"Authorization": f"Bearer {acc['token']}"}, timeout=30), "Refreshing").json()
            acc.update(token=r["access_token"], token_time=time.time())
            _put(acc)
        except Exception:  # noqa: BLE001 - keep using the current token until it truly expires
            pass
    return acc["token"]


def via_facebook(acc) -> bool:
    """An Instagram account connected with "Continue with Facebook" (posted to through graph.facebook.com)."""
    return acc.get("platform") == "instagram" and acc.get("login") == "facebook"


def _instagram_fb_upload(acc, path: Path, caption: str, job_id: str = ""):
    """A Reel through Facebook Login: the same steps as below, on graph.facebook.com with the Page's token."""
    _usable(acc)
    token, uid = acc["token"], acc["user_id"]
    tok = {"access_token": token}
    if config.PUBLIC_URL.startswith("https://") and job_id:
        box = _check(httpx.post(f"{FB}/{uid}/media", data={"media_type": "REELS", "video_url": clip_link(job_id, path.name),
                                                           "caption": caption[:2200], "share_to_feed": "true", **tok},
                                timeout=60), "Starting the Instagram post").json()
    else:
        box = _check(httpx.post(f"{FB}/{uid}/media", data={"media_type": "REELS", "upload_type": "resumable",
                                                           "caption": caption[:2200], "share_to_feed": "true", **tok},
                                timeout=60), "Starting the Instagram upload").json()
        with path.open("rb") as f:
            _check(httpx.post(f"{IG_UPLOAD}/{box['id']}", content=f.read(),
                              headers={"Authorization": f"OAuth {token}", "offset": "0",
                                       "file_size": str(path.stat().st_size)}, timeout=900),
                   "Uploading to Instagram (posting from a computer needs a public https address)")
    _note(ig_container=box["id"], at=time.time())
    for _pause in _wait_steps():
        st = _check(httpx.get(f"{FB}/{box['id']}", params={"fields": "status_code,status", **tok}, timeout=30),
                    "Checking the Instagram upload").json()
        if st.get("status_code") in ("FINISHED", "PUBLISHED"):
            break
        if st.get("status_code") in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram rejected the video: {st.get('status', st['status_code'])}")
        time.sleep(_pause)
    else:
        raise RuntimeError("Instagram took too long to process the video.")
    _note(sent=True)                          # from here it may be on Instagram even if the answer is lost
    pub = _check(httpx.post(f"{FB}/{uid}/media_publish", data={"creation_id": box["id"], **tok}, timeout=60),
                 "Publishing on Instagram").json()
    link = ""
    try:
        link = httpx.get(f"{FB}/{pub['id']}", params={"fields": "permalink", **tok}, timeout=30).json().get("permalink", "")
    except Exception:  # noqa: BLE001
        pass
    return pub["id"], link


def instagram_upload(acc, path: Path, caption: str, job_id: str = ""):
    """A Reel. On a public site Instagram fetches the clip from a one-hour signed link; on a computer it cannot
    reach, the file is sent instead (only possible for some app types). Accounts connected with "Continue with
    Facebook" go through graph.facebook.com instead."""
    if via_facebook(acc):
        return _instagram_fb_upload(acc, path, caption, job_id)
    token = _ig_token(acc)
    auth = {"Authorization": f"Bearer {token}"}
    uid = acc["user_id"]
    if config.PUBLIC_URL.startswith("https://") and job_id:
        box = _check(httpx.post(f"{IG}/{uid}/media", data={"media_type": "REELS", "video_url": clip_link(job_id, path.name),
                                                           "caption": caption[:2200], "share_to_feed": "true"},
                                headers=auth, timeout=60), "Starting the Instagram post").json()
    else:
        box = _check(httpx.post(f"{IG}/{uid}/media", data={"media_type": "REELS", "upload_type": "resumable",
                                                           "caption": caption[:2200], "share_to_feed": "true"},
                                headers=auth, timeout=60), "Starting the Instagram upload").json()
        with path.open("rb") as f:
            _check(httpx.post(f"{IG_UPLOAD}/{box['id']}", content=f.read(),
                              headers={"Authorization": f"OAuth {token}", "offset": "0",
                                       "file_size": str(path.stat().st_size)}, timeout=900),
                   "Uploading to Instagram (posting from a computer needs a public https address)")
    _note(ig_container=box["id"], at=time.time())
    for _pause in _wait_steps():
        st = _check(httpx.get(f"{IG}/{box['id']}", params={"fields": "status_code,status"}, headers=auth, timeout=30),
                    "Checking the Instagram upload").json()
        if st.get("status_code") in ("FINISHED", "PUBLISHED"):
            break
        if st.get("status_code") in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram rejected the video: {st.get('status', st['status_code'])}")
        time.sleep(_pause)
    else:
        raise RuntimeError("Instagram took too long to process the video.")
    _note(sent=True)                          # from here it may be on Instagram even if the answer is lost
    pub = _check(httpx.post(f"{IG}/{uid}/media_publish", data={"creation_id": box["id"]}, headers=auth, timeout=60),
                 "Publishing on Instagram").json()
    link = ""
    try:
        link = httpx.get(f"{IG}/{pub['id']}", params={"fields": "permalink"}, headers=auth, timeout=30).json().get("permalink", "")
    except Exception:  # noqa: BLE001
        pass
    return pub["id"], link


def feed_platforms() -> dict:
    """Text and single-photo destinations supported by the connected APIs."""
    return {"text": ["facebook"],
            "photo": ["facebook", "instagram"] if config.PUBLIC_URL.startswith("https://") else ["facebook"]}


def instagram_photo(acc, path: Path, caption: str, job_id: str):
    if not config.PUBLIC_URL.startswith("https://"):
        raise ValueError("Instagram needs a public HTTPS address to fetch the photo.")
    if via_facebook(acc):
        _usable(acc)
        graph, token = FB, {"access_token": acc["token"]}
        request = {}
    else:
        graph, token = IG, {}
        request = {"headers": {"Authorization": f"Bearer {_ig_token(acc)}"}}
    uid = acc["user_id"]
    box = _check(httpx.post(f"{graph}/{uid}/media", data={
        "image_url": clip_link(job_id, path.name), "caption": caption[:2200], **token,
    }, timeout=60, **request), "Preparing the Instagram photo").json()
    _note(ig_container=box["id"], at=time.time())
    for pause in _wait_steps():
        status = _check(httpx.get(f"{graph}/{box['id']}", params={"fields": "status_code", **token},
                                  timeout=30, **request), "Checking the Instagram photo").json().get("status_code")
        if status == "FINISHED":
            break
        if status in ("ERROR", "EXPIRED"):
            raise ValueError("Instagram could not read this photo.")
        time.sleep(pause)
    else:
        raise RuntimeError("Instagram took too long to prepare the photo.")
    _note(sent=True)
    response = httpx.post(f"{graph}/{uid}/media_publish", data={"creation_id": box["id"], **token},
                          timeout=60, **request)
    if response.status_code >= 500:
        raise Unsure("Instagram could not confirm whether the photo was published.")
    _check(response, "Publishing the Instagram photo")
    try:
        published = response.json()
    except ValueError as exc:
        raise Unsure("Instagram could not confirm whether the photo was published.") from exc
    rid = str(published.get("id") or "") if isinstance(published, dict) else ""
    if not rid:
        raise Unsure("Instagram did not return a photo ID.")
    try:
        link = httpx.get(f"{graph}/{rid}", params={"fields": "permalink", **token}, timeout=30, **request).json().get("permalink", "")
    except (httpx.HTTPError, ValueError):
        link = ""
    return rid, link


def _ig_find(acc, landed: dict) -> dict:
    """Instagram keeps the box the video was put in: "PUBLISHED" means it is on Instagram (its post is then found
    among the account's latest ones), "FINISHED" means it was never published, "ERROR" or "EXPIRED" that it failed."""
    box = landed.get("ig_container")
    if not box:
        return {"state": "unknown", "why": "Instagram never said where the video was put."}
    _usable(acc)
    if via_facebook(acc):
        base, kw = FB, {"params": {"access_token": acc["token"]}}
    else:
        base, kw = IG, {"headers": {"Authorization": f"Bearer {_ig_token(acc)}"}}
    get = lambda url, fields: httpx.get(url, params={**kw.get("params", {}), "fields": fields},   # noqa: E731
                                        headers=kw.get("headers"), timeout=30)
    st = _check(get(f"{base}/{box}", "status_code"), "Checking the Instagram upload").json().get("status_code")
    if st in ("FINISHED", "ERROR", "EXPIRED"):
        return {"state": "missing"}
    if st != "PUBLISHED":
        return {"state": "wait"} if st == "IN_PROGRESS" else {"state": "unknown", "why": f"Instagram said {st or 'nothing'}."}
    since = float(landed.get("at") or 0) - 600
    try:
        got = _check(get(f"{base}/{acc['user_id']}/media", "id,permalink,timestamp"), "Reading the latest posts").json()
        for m in got.get("data") or []:
            if _when(m.get("timestamp")) >= since and m.get("id"):
                return {"state": "posted", "id": str(m["id"]), "url": m.get("permalink") or ""}
    except Exception:  # noqa: BLE001 - it is posted either way; only its link is missing
        pass
    return {"state": "posted", "id": str(box), "url": ""}


def instagram_views(acc, media_id: str):
    if via_facebook(acc):
        try:
            r = httpx.get(f"{FB}/{media_id}/insights", params={"metric": "views", "access_token": acc["token"]}, timeout=30)
            _meta_meter(r)
            data = r.json().get("data", []) if r.status_code == 200 else []
            return int(data[0]["values"][0]["value"]) if data else None
        except Exception:  # noqa: BLE001 - views are only for showing
            return None
    r = httpx.get(f"{IG}/{media_id}/insights", params={"metric": "views"},
                  headers={"Authorization": f"Bearer {_ig_token(acc)}"}, timeout=30)
    _meta_meter(r)
    if r.status_code != 200:
        return None
    data = r.json().get("data", [])
    return int(data[0]["values"][0]["value"]) if data else None


# ------------------------------------------------------------------ Facebook Pages (Facebook Login + Reels API)
# One Connect adds every Facebook Page the person manages, each as its own account. Page tokens made from a
# long-lived sign-in do not expire, so nothing needs refreshing. Reels are sent as a file (no public address
# needed), which also makes posting work from a computer at home.
def _fb(r, what):
    """Facebook answers errors as {"error": {"message": ...}}: turn them into a plain sentence."""
    _meta_meter(r)
    try:
        data = r.json()
    except ValueError:
        data = {}
    if r.status_code >= 400 or (isinstance(data, dict) and "error" in data):
        msg = (data.get("error") or {}).get("message") if isinstance(data, dict) else ""
        raise ValueError(f"{what}: {str(msg or r.text)[:200]}")
    return data


def _facebook_finish(code: str, keys: tuple, app: dict) -> dict:
    cid, secret = keys
    short = _fb(httpx.get(f"{FB}/oauth/access_token", params={
        "client_id": cid, "client_secret": secret, "redirect_uri": redirect_for("facebook"), "code": code},
        timeout=30), "Facebook sign-in")
    long = _fb(httpx.get(f"{FB}/oauth/access_token", params={
        "grant_type": "fb_exchange_token", "client_id": cid, "client_secret": secret,
        "fb_exchange_token": short["access_token"]}, timeout=30), "Keeping the Facebook sign-in")
    # Posting needs every one of these. A Meta app set up with a "Facebook Login for Business" configuration grants
    # only that configuration's list, whatever is asked for, so check now: a clear message beats a failed upload later.
    need = {"pages_show_list", "pages_read_engagement", "pages_manage_posts"}
    try:
        perms = _fb(httpx.get(f"{FB}/me/permissions", params={"access_token": long["access_token"]}, timeout=30),
                    "Checking the Facebook permissions").get("data", [])
        granted = {p.get("permission") for p in perms if p.get("status") == "granted"}
    except Exception:  # noqa: BLE001 - could not ask: carry on, the upload will say what is missing
        granted = need
    missing = sorted(need - granted)
    if missing:
        raise ValueError("Facebook did not give Syno Clips permission to post: missing " + ", ".join(missing)
                         + ". In your Meta app add the use case \"Manage everything on your Page\" with these permissions "
                         "(not a Facebook Login for Business configuration), then press Connect again and allow them.")
    note = {}
    pages = _facebook_pages(long["access_token"], keys, "id,name,username,access_token,tasks", "pages_manage_posts", note)
    no_role = [p for p in pages if p.get("access_token") and "CREATE_CONTENT" not in (p.get("tasks") or ["CREATE_CONTENT"])]
    pages = [p for p in pages if p.get("access_token") and ("CREATE_CONTENT" in (p.get("tasks") or ["CREATE_CONTENT"]))]
    print(f"[facebook connect] pages={len(pages)} skipped_no_role={len(no_role)} "
          + " ".join(f"{k}={v}" for k, v in note.items() if k != "errors")
          + (f" fb_said={note['errors'][:2]}" if note.get("errors") else ""), flush=True)
    if not pages:
        raise ValueError(_no_pages_message(note, len(no_role)))
    first = None
    for p in pages:
        acc = {"id": f"fb_{p['id']}", "platform": "facebook", "name": p.get("name") or "Facebook Page",
               "username": str(p.get("username") or ""),
               "added": time.time(), "page_id": str(p["id"]), "token": p["access_token"], "token_time": time.time(),
               # kept for Test connection: the person's own sign-in shows which permissions they granted and their
               # role on the Page. Stored like every other token (never sent to a page).
               "user_token": long["access_token"], "tasks": list(p.get("tasks") or []),
               "detail": "Facebook Page", **app}
        _put(acc)
        first = first or acc
    if len(pages) > 1:
        first = dict(first, name=f"{first['name']} and {len(pages) - 1} more Page{'s' if len(pages) > 2 else ''}")
    if no_role:
        first = dict(first, name=f"{first['name']} ({len(no_role)} more skipped: your role on "
                                 f"{'them' if len(no_role) > 1 else 'it'} cannot create posts)")
    lost = _meta_siblings(pages + no_role, long["access_token"], app, {f"fb_{x['id']}" for x in pages})
    return _lost_note(first, lost)


def _fb_every(url, params, what) -> list:
    """Every row of a Facebook list: it sends up to 100 at a time, with a link to the next lot."""
    got = _fb(httpx.get(url, params=params, timeout=30), what)
    rows = list(got.get("data", []))
    for _ in range(20):
        nxt = (got.get("paging") or {}).get("next")
        if not nxt or not str(nxt).startswith(FB):
            break
        got = _fb(httpx.get(nxt, timeout=30), what)
        rows += got.get("data", [])
    return rows


def _facebook_pages(user_token: str, keys: tuple, fields: str, scope: str, note: dict | None = None) -> list:
    """Every Facebook Page the person shared in the sign-in: their own list, plus the Pages that list leaves out."""
    pages = _fb_every(f"{FB}/me/accounts", {"fields": fields, "limit": 100, "access_token": user_token},
                      "Reading your Facebook Pages")
    if note is not None:
        note["listed"] = len(pages)
    return pages + _facebook_more_pages(user_token, keys, {str(p.get("id")) for p in pages}, fields, scope, note)


def _facebook_more_pages(user_token: str, keys: tuple, have: set, fields: str = "id,name,access_token,tasks",
                         scope: str = "pages_manage_posts", note: dict | None = None) -> list:
    """Pages the person allowed that /me/accounts leaves out. Facebook's list skips Pages owned by a Business
    portfolio (Business Manager) unless asked through the business, so: 1) the Pages owned by or shared with the
    person's businesses (needs business_management), 2) every other Page they ticked in the sign-in (the Pages
    `scope` was granted for), asked for by its id. Best effort: anything that fails here only means fewer Pages,
    never a failed Connect. `note` collects what Facebook answered (counts and its error text, never a token) so
    a Connect that finds nothing can say why."""
    more = []
    note = note if note is not None else {}
    note.setdefault("errors", [])

    def why(e):
        msg = re.sub(r"[A-Za-z0-9_\-]{40,}", "…", str(e))[:160]
        if msg not in note["errors"] and len(note["errors"]) < 4:
            note["errors"].append(msg)

    def add(rows, src):
        for p in rows or []:
            pid = str(p.get("id") or "")
            if not pid:
                continue
            if not p.get("access_token"):
                note["no_token"] = note.get("no_token", 0) + 1
                continue
            if pid not in have:
                have.add(pid)
                more.append(p)
                note[src] = note.get(src, 0) + 1

    every = _fb_every
    try:
        for biz in every(f"{FB}/me/businesses", {"fields": "id", "limit": 100, "access_token": user_token},
                         "Reading your Business portfolios")[:50]:
            note["businesses"] = note.get("businesses", 0) + 1
            for edge in ("owned_pages", "client_pages"):
                try:
                    add(every(f"{FB}/{biz['id']}/{edge}", {"fields": fields, "limit": 100, "access_token": user_token},
                              "Reading your business Pages"), "business")
                except Exception as e:  # noqa: BLE001
                    why(e)
    except Exception as e:  # noqa: BLE001 - business_management not granted: try the Pages one by one below
        note["no_business_access"] = True
    try:
        cid, secret = keys
        info = _fb(httpx.get(f"{FB}/debug_token", params={"input_token": user_token,
                                                           "access_token": f"{cid}|{secret}"}, timeout=30),
                   "Checking which Pages you shared").get("data") or {}
        ticked = set()
        for g in info.get("granular_scopes") or []:
            if g.get("scope") in (scope, "pages_show_list"):
                ticked |= {str(t) for t in g.get("target_ids") or []}
        note["ticked"] = len(ticked)
        for pid in sorted(ticked - have)[:200]:
            try:
                add([_fb(httpx.get(f"{FB}/{pid}", params={"fields": fields, "access_token": user_token}, timeout=30),
                         "Reading a Facebook Page")], "by_id")
            except Exception as e:  # noqa: BLE001
                note["by_id_failed"] = note.get("by_id_failed", 0) + 1
                why(e)
    except Exception as e:  # noqa: BLE001
        why(e)
    return more


def _no_pages_message(note: dict, no_role: int) -> str:
    """Why a Facebook Connect found no Page to post to, in plain words, from what Facebook answered."""
    head = "No Facebook Page you can post to came through. "
    if no_role:
        return head + (f"On {no_role} Page(s) your role cannot create posts. Ask the Page's admin to give your Facebook "
                       "account full control or \"Content\" access (Page settings → Page access, or Business settings → "
                       "Pages → People), then press Connect again.")
    ticked = note.get("ticked")
    if ticked == 0 and not note.get("listed"):
        return head + ("In the Facebook window no Page was selected. Press Connect again, choose \"Edit previous "
                       "settings\" (or \"Edit access\") and tick every Page you want to post to.")
    if ticked:
        extra = f" Facebook said: {note['errors'][0]}" if note.get("errors") else ""
        return head + (f"You allowed {ticked} Page(s), but Facebook did not let Syno Clips post to them. This usually "
                       "means they belong to a Business portfolio: in your Meta app add the permission "
                       "business_management (in a Facebook Login for Business configuration: Edit permissions), "
                       "then press Connect again and allow it." + extra)
    return head + ("Press Connect again, choose \"Edit previous settings\" and tick your Pages. If you manage the Page "
                   "through Business Manager, add business_management to your Meta app first.")


# ------------------------------------------------------------------ Instagram through Facebook Login
# "Continue with Facebook": the person signs in with the Facebook account that manages the Page their Instagram
# professional account is linked to, using the same Meta app as Facebook Pages. Each shared Page with a linked
# Instagram account becomes one Instagram account here, posted to through graph.facebook.com with that Page's token
# (Page tokens made from a long-lived sign-in do not expire, so nothing is refreshed). The account id is "ig_" + the
# Instagram account id, the same id Instagram Login gives it, so connecting one Instagram account both ways never
# makes two: the latest connection replaces the earlier one.
# (connect messages are shown up to 240 characters: keep them shorter)
IG_UNLINKED = ("None of your Facebook Pages has an Instagram professional account linked. In Instagram: Settings → "
               "Account type → switch to Professional, then link it to your Facebook Page (Page settings → Linked "
               "accounts → Instagram).")


def _granted(user_token: str):
    """The permissions the person granted, or None when Facebook could not be asked."""
    try:
        perms = _fb(httpx.get(f"{FB}/me/permissions", params={"access_token": user_token}, timeout=30),
                    "Checking the Facebook permissions").get("data", [])
        return {p.get("permission") for p in perms if p.get("status") == "granted"}
    except Exception:  # noqa: BLE001 - could not ask: carry on, the upload will say what is missing
        return None


def _instagram_fb_finish(code: str, keys: tuple, app: dict) -> dict:
    cid, secret = keys
    short = _fb(httpx.get(f"{FB}/oauth/access_token", params={
        "client_id": cid, "client_secret": secret, "redirect_uri": redirect_for("facebook"), "code": code},
        timeout=30), "Facebook sign-in")
    long = _fb(httpx.get(f"{FB}/oauth/access_token", params={
        "grant_type": "fb_exchange_token", "client_id": cid, "client_secret": secret,
        "fb_exchange_token": short["access_token"]}, timeout=30), "Keeping the Facebook sign-in")
    user_token = long["access_token"]
    granted = _granted(user_token)
    # only a missing REQUIRED permission stops it; extra or missing optional ones never do
    missing = sorted(set(IGFB_NEED) - (granted if granted is not None else set(IGFB_NEED)))
    if missing:
        raise ValueError("No permission to post on Instagram: missing " + ", ".join(missing)
                         + ". In your Meta app add the use case \"Manage messaging & content on Instagram\" with these "
                         "permissions, then connect again and allow them.")
    fields = "id,name,access_token,tasks,instagram_business_account{id,username,profile_picture_url}"
    pages = [p for p in _facebook_pages(user_token, keys, fields, "pages_show_list") if p.get("access_token")]
    if not pages:
        raise ValueError("No Facebook Page was shared. Press Continue with Facebook again and choose the Page your "
                         "Instagram account is linked to.")
    # Facebook's Page list, asked with the person's own sign-in, often leaves the linked Instagram out (seen live:
    # 0 of 10 Pages, while 6 had one). Asked with the Page's own token, each Page says which Instagram it is linked
    # to, so ask every Page that came back without one.
    for p in pages:
        if (p.get("instagram_business_account") or {}).get("id"):
            continue
        try:
            got = _fb(httpx.get(f"{FB}/{p['id']}", params={
                "fields": "instagram_business_account{id,username,profile_picture_url},connected_instagram_account{id,username}",
                "access_token": p["access_token"]}, timeout=30), "Reading the Instagram account linked to a Page")
            ig = got.get("instagram_business_account") or got.get("connected_instagram_account")
            if (ig or {}).get("id"):
                p["instagram_business_account"] = ig
        except Exception:  # noqa: BLE001 - this Page just counts as not linked
            pass
    linked = [p for p in pages if (p.get("instagram_business_account") or {}).get("id")]
    print(f"[instagram via facebook] pages={len(pages)} linked={len(linked)}", flush=True)
    if not linked:
        raise ValueError(IG_UNLINKED)
    can = [p for p in linked if "CREATE_CONTENT" in (p.get("tasks") or ["CREATE_CONTENT"])]
    if not can:
        raise ValueError("Your role on the Facebook Page linked to your Instagram account cannot create posts. Ask the "
                         "Page's admin for Facebook access with \"Content\" (create content), then connect again.")
    saved, seen = [], set()
    for p in can:
        ig = p["instagram_business_account"]
        igid = str(ig["id"])
        if igid in seen:
            continue
        seen.add(igid)
        acc = {"id": f"ig_{igid}", "platform": "instagram", "login": "facebook", "app_platform": "facebook",
               "name": "@" + str(ig.get("username") or igid), "added": time.time(), "user_id": igid,
               "page_id": str(p["id"]), "page_name": p.get("name") or "", "token": p["access_token"],
               "token_time": time.time(), "user_token": user_token, "tasks": list(p.get("tasks") or []),
               "detail": f"Through Facebook Page {p.get('name') or p['id']}"[:120], **app}
        _put(acc)
        saved.append(acc)
    first = saved[0]
    if len(saved) > 1:
        first = dict(first, name=f"{first['name']} and {len(saved) - 1} more Instagram account{'s' if len(saved) > 2 else ''}")
    lost = _meta_siblings(pages, user_token, app, {x["id"] for x in saved})
    return _lost_note(first, lost)


def _meta_siblings(pages: list, user_token: str, app: dict, done: set) -> list:
    """Facebook keeps ONE sign-in per person per app: the Pages ticked in the latest sign-in replace the earlier
    choice, and Page tokens from earlier sign-ins stop working (seen live: connecting one Instagram account at a time
    left only the last one working). So after any Facebook or Instagram-through-Facebook connect, every other account
    of this person on the same app gets its Page token from the new sign-in; one whose Page was not ticked this time
    is marked "Reconnect needed" with the reason. Returns the names of those."""
    owner, lost, woke = app.get("owner"), [], []
    by_page = {str(x.get("id")): x for x in pages if x.get("access_token")}
    for a in list(_all(owner)):
        if a["id"] in done or a.get("app_id") != app.get("app_id"):
            continue
        if not (a.get("platform") == "facebook" or (a.get("platform") == "instagram" and a.get("login") == "facebook")):
            continue
        pg = by_page.get(str(a.get("page_id") or ""))
        if pg:
            a.update(token=pg["access_token"], token_time=time.time(), user_token=user_token,
                     tasks=list(pg.get("tasks") or a.get("tasks") or []))
            a.pop("reconnect", None)
            a.pop("reconnect_why", None)
            woke.append(a["id"])
        else:
            page = a.get("page_name") or (a.get("name") if a.get("platform") == "facebook" else "") or "its Facebook Page"
            a["reconnect"] = True
            a["reconnect_why"] = (f"{a.get('name', 'This account')} lost access: the latest Facebook sign-in did not "
                                  f"include the Page {page}. Facebook keeps only the Pages ticked in the latest sign-in. "
                                  "Connect again and tick all your Pages, Businesses and Instagram accounts.")
            lost.append(a.get("name") or a["id"])
        _put(a)
    if woke:
        try:
            from . import posting
            for aid in woke:
                posting.wake_account(aid, uid=owner or ctx.uid())
        except Exception:  # noqa: BLE001
            pass
    return lost


def _lost_note(first: dict, lost: list) -> dict:
    if not lost:
        return first
    names = ", ".join(lost[:4]) + (f" and {len(lost) - 4} more" if len(lost) > 4 else "")
    return dict(first, name=f"{first['name']}. Facebook removed access to {names}: connect again and tick them too")


FB_STATE = {"public": "PUBLISHED", "unlisted": "DRAFT", "private": "DRAFT"}


def facebook_upload(acc, path: Path, caption: str, privacy: str = "public"):
    """A Reel on a Facebook Page: start an upload, send the file, then publish it with its caption."""
    _usable(acc)
    page, token = acc["page_id"], acc["token"]
    start = _fb(httpx.post(f"{FB}/{page}/video_reels", data={"upload_phase": "start", "access_token": token},
                           timeout=60), "Starting the Facebook upload")
    vid = start["video_id"]
    with path.open("rb") as f:
        _fb(httpx.post(start.get("upload_url") or f"{FB_UPLOAD}/{vid}", content=f.read(),
                       headers={"Authorization": f"OAuth {token}", "offset": "0",
                                "file_size": str(path.stat().st_size)}, timeout=900), "Uploading to Facebook")
    _note(sent=True, fb_video=vid, at=time.time())      # publishing: from here a lost answer does not mean "not posted"
    _fb(httpx.post(f"{FB}/{page}/video_reels", data={
        "upload_phase": "finish", "video_id": vid, "video_state": FB_STATE.get(privacy, "PUBLISHED"),
        "description": caption[:2200], "access_token": token}, timeout=60), "Publishing on Facebook")
    # From here the reel is published (the "finish" call above went through). Only Facebook saying it rejected the
    # video counts as a failure: a slow check or a dropped connection must not get it posted a second time.
    for _pause in _wait_steps():
        try:
            st = _fb(httpx.get(f"{FB}/{vid}", params={"fields": "status", "access_token": token}, timeout=30),
                     "Checking the Facebook upload").get("status") or {}
        except httpx.TransportError:
            time.sleep(_pause)
            continue
        except ValueError:
            # Seen live: the reel was published, but asking for its status answered "Object ... does not exist".
            # Look for it among the Page's reels instead, so a published reel is never marked failed (and posted twice).
            st = _fb_reel_status(page, vid, token)
            if st is None:
                raise
        if st.get("video_status") == "error" or (st.get("processing_phase") or {}).get("status") == "error":
            raise RuntimeError(f"Facebook rejected the video: {str((st.get('processing_phase') or {}).get('error') or st)[:200]}")
        if st.get("video_status") == "ready" or (st.get("publishing_phase") or {}).get("status") == "complete":
            break
        time.sleep(_pause)
    # (still processing after the checks: it was published, Facebook finishes it by itself)
    link = ""
    try:
        got = httpx.get(f"{FB}/{vid}", params={"fields": "permalink_url", "access_token": token}, timeout=30).json()
        link = got.get("permalink_url") or ""
        if link.startswith("/"):
            link = "https://www.facebook.com" + link
    except Exception:  # noqa: BLE001
        pass
    return vid, link or f"https://www.facebook.com/reel/{vid}"


def facebook_feed(acc, text: str, photo: Path = None, link: str = ""):
    """Publish a Page feed post or upload a photo directly to the Page."""
    _usable(acc)
    page, token = acc["page_id"], acc["token"]
    body = {"message": text, "access_token": token}
    if photo:
        with photo.open("rb") as image:
            _note(sent=True, fb_feed=True, at=time.time())
            response = httpx.post(f"{FB}/{page}/photos", data=body,
                                  files={"source": ("photo.jpg", image, "image/jpeg")}, timeout=90)
    else:
        if link:
            body["link"] = link
        _note(sent=True, fb_feed=True, at=time.time())
        response = httpx.post(f"{FB}/{page}/feed", data=body, timeout=60)
    if response.status_code >= 500:
        raise Unsure("Facebook could not confirm whether the post was published.")
    result = _fb(response, "Publishing on Facebook")
    rid = str(result.get("post_id") or result.get("id") or "")
    if not rid:
        raise Unsure("Facebook did not return a post ID.")
    url = (f"https://www.facebook.com/{rid}" if not photo or result.get("post_id")
           else f"https://www.facebook.com/photo/?fbid={rid}")
    return rid, url


def _fb_reel_status(page: str, vid: str, token: str):
    """The status of one of the Page's reels, read from the Page's own reel list, or None if it isn't there."""
    try:
        got = _fb(httpx.get(f"{FB}/{page}/video_reels", params={"fields": "id,status", "limit": 25, "access_token": token},
                            timeout=30), "Checking the Facebook upload")
    except ValueError:
        return None
    for v in got.get("data", []):
        if str(v.get("id")) == str(vid):
            return v.get("status") or {"video_status": "ready"}
    return None


def _fb_find(acc, landed: dict) -> dict:
    """The reel is looked up among the Page's reels: there (and not failed) means it was published."""
    _usable(acc)
    if landed.get("fb_feed"):
        return {"state": "unknown", "why": "Facebook did not confirm the Page post ID."}
    vid = landed.get("fb_video")
    if not vid:
        return {"state": "unknown", "why": "Facebook never gave the reel a number."}
    st = _fb_reel_status(acc["page_id"], vid, acc["token"])
    if st is None:
        return {"state": "unknown", "why": "The reel is not among the Page's reels."}
    if st.get("video_status") == "error" or (st.get("processing_phase") or {}).get("status") == "error":
        return {"state": "missing"}
    return {"state": "posted", "id": str(vid), "url": f"https://www.facebook.com/reel/{vid}"}


def facebook_views(acc, video_id: str):
    r = httpx.get(f"{FB}/{video_id}/video_insights", params={"metric": "blue_reels_play_count",
                                                             "access_token": acc["token"]}, timeout=30)
    _meta_meter(r)
    if r.status_code != 200:
        return None
    data = r.json().get("data", [])
    try:
        return int(data[0]["values"][0]["value"]) if data else None
    except (KeyError, IndexError, TypeError, ValueError):
        return None


# ------------------------------------------------------------------ TikTok (Login Kit + Content Posting API)
def _tt(r, what):
    """TikTok answers with an "error" object even on success; anything but "ok" is a failure."""
    try:
        data = r.json()
    except ValueError:
        data = {}
    err = data.get("error") if isinstance(data.get("error"), dict) else {}
    if r.status_code >= 400 or (err and err.get("code") not in (None, "ok")) or (isinstance(data.get("error"), str)):
        code = err.get("code") or data.get("error") or r.status_code
        msg = err.get("message") or data.get("error_description") or r.text[:200]
        e = RuntimeError(f"{what} failed ({code}): {msg}")
        e.code = code
        raise e
    return data


def _tt_tokens(form: dict, keys: tuple) -> dict:
    cid, secret = keys
    return _tt(httpx.post(f"{TT}/oauth/token/", data={"client_key": cid, "client_secret": secret, **form},
                          headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=30), "TikTok sign-in")


def _tiktok_finish(code: str, keys: tuple, app: dict) -> dict:
    tok = _tt_tokens({"code": code, "grant_type": "authorization_code", "redirect_uri": redirect_for("tiktok")}, keys)
    if "video.publish" not in str(tok.get("scope", "")):
        raise ValueError("Syno Clips needs permission to post videos. Connect again and allow posting.")
    acc = {"id": f"tt_{tok['open_id']}", "platform": "tiktok", "name": "TikTok account", "added": time.time(),
           "open_id": tok["open_id"], "access_token": tok["access_token"], "refresh_token": tok["refresh_token"],
           "expires": time.time() + int(tok.get("expires_in", 7200)) - 120, **app}
    try:
        info = _tiktok_creator(acc)
        acc["name"] = "@" + info["creator_username"] if info.get("creator_username") else info.get("creator_nickname") or acc["name"]
    except Exception:  # noqa: BLE001 - the name is only for showing
        pass
    _put(acc)
    return acc


def _tt_token(acc) -> str:
    _usable(acc)
    if acc.get("expires", 0) > time.time():
        return acc["access_token"]
    tok = _tt_tokens({"grant_type": "refresh_token", "refresh_token": acc["refresh_token"]}, _acc_keys(acc, "tiktok"))
    # every refresh hands out a new refresh token and retires the old one: keep the new one straight away
    acc.update(access_token=tok["access_token"], refresh_token=tok.get("refresh_token", acc["refresh_token"]),
               expires=time.time() + int(tok.get("expires_in", 7200)) - 120)
    _put(acc)
    return acc["access_token"]


def _tt_post(acc, path_, body, what):
    return _tt(httpx.post(f"{TT}{path_}", json=body, timeout=60,
                          headers={"Authorization": f"Bearer {_tt_token(acc)}", "Content-Type": "application/json; charset=UTF-8"}),
               what).get("data") or {}


def _tt_find(acc, landed: dict) -> dict:
    """TikTok answers for each post it was given: published, failed, or still working on it. A post whose file never
    fully arrived is dropped by TikTok within the hour its upload link lasts."""
    pid = landed.get("tt_publish")
    if not pid:
        return {"state": "unknown", "why": "TikTok never gave the post a number."}
    st = _tt_post(acc, "/post/publish/status/fetch/", {"publish_id": pid}, "Checking the TikTok post")
    s = st.get("status")
    if s == "PUBLISH_COMPLETE":
        ids = st.get("publicaly_available_post_id") or st.get("publicly_available_post_id") or []
        return {"state": "posted", "id": str(ids[0]) if ids else str(pid), "url": ""}
    if s == "FAILED":
        return {"state": "missing"}
    if s == "PROCESSING_UPLOAD" and time.time() - float(landed.get("at") or 0) > 2 * 3600:
        return {"state": "missing"}              # the file never fully arrived, and its upload link has run out
    return {"state": "wait"}


def _tiktok_creator(acc) -> dict:
    return _tt_post(acc, "/post/publish/creator_info/query/", {}, "Reading the TikTok account")


# Syno Clips' visibility setting -> what TikTok calls it, best first
TT_PRIVACY = {"public": ["PUBLIC_TO_EVERYONE", "FOLLOWER_OF_CREATOR", "MUTUAL_FOLLOW_FRIENDS"],
              "unlisted": ["MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR"], "private": ["SELF_ONLY"]}


def _tt_chunks(size: int) -> tuple:
    """(chunk size, how many). Up to 64 MB goes in one piece; bigger files in 10 MB pieces, the last one taking the rest."""
    if size <= 64_000_000:
        return size, 1
    return 10_000_000, size // 10_000_000


def tiktok_upload(acc, path: Path, caption: str, privacy: str = "public"):
    info = _tiktok_creator(acc)
    options = info.get("privacy_level_options") or ["SELF_ONLY"]
    level = next((p for p in TT_PRIVACY.get(privacy, ["SELF_ONLY"]) if p in options), "SELF_ONLY" if "SELF_ONLY" in options else options[0])
    size = path.stat().st_size
    chunk, count = _tt_chunks(size)

    def init(lv):
        return _tt_post(acc, "/post/publish/video/init/", {
            "post_info": {"title": caption[:2200], "privacy_level": lv, "disable_duet": False, "disable_comment": False,
                          "disable_stitch": False, "video_cover_timestamp_ms": 1000},
            "source_info": {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk, "total_chunk_count": count}},
            "Starting the TikTok post")
    note = ""
    try:
        box = init(level)
    except RuntimeError as e:
        # A TikTok app that has not passed TikTok's review can only post privately: post privately, and say so.
        if "unaudited" not in str(getattr(e, "code", "")) or level == "SELF_ONLY" or "SELF_ONLY" not in options:
            raise
        whose = "your own TikTok app" if acc.get("app") == "own" else "this server's TikTok app"
        level, note = "SELF_ONLY", f"Posted as private: {whose} hasn't passed TikTok's review yet."
        box = init(level)
    # once the whole file is in, TikTok publishes by itself: from here a lost answer does not mean "not posted"
    _note(sent=True, tt_publish=box["publish_id"], at=time.time())
    with path.open("rb") as f:
        for n in range(count):
            first = n * chunk
            last = size - 1 if n == count - 1 else first + chunk - 1
            part = f.read(last - first + 1)
            r = httpx.put(box["upload_url"], content=part, timeout=900, headers={
                "Content-Type": "video/mp4", "Content-Length": str(len(part)), "Content-Range": f"bytes {first}-{last}/{size}"})
            if r.status_code not in (200, 201, 206):
                raise RuntimeError(f"Uploading to TikTok failed ({r.status_code}): {r.text[:200]}")
    for _ in range(120):
        st = _tt_post(acc, "/post/publish/status/fetch/", {"publish_id": box["publish_id"]}, "Checking the TikTok post")
        if st.get("status") == "PUBLISH_COMPLETE":
            break
        if st.get("status") == "FAILED":
            raise RuntimeError(f"TikTok did not publish the video: {st.get('fail_reason') or 'no reason given'}")
        time.sleep(5)
    else:
        raise Unsure("TikTok took too long to publish the video.")
    ids = st.get("publicaly_available_post_id") or st.get("publicly_available_post_id") or []
    user = info.get("creator_username") or ""
    url = f"https://www.tiktok.com/@{user}/video/{ids[0]}" if ids and user else ""
    if note:
        acc["detail"] = "Posts are private until " + ("your own" if acc.get("app") == "own" else "this server's") + " TikTok app is reviewed"
        _put(acc)
    return str(ids[0]) if ids else box["publish_id"], url
