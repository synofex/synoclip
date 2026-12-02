"""Integrations: the parts of Syno Clips that talk to things outside it on a person's behalf.

    API keys   a person makes a key (sk_syno_...) and a script uses it instead of signing in. Only its sha256 is kept.
    Webhooks   a person gives an https address; it is told when a clip is ready, a video is done, a post went out...
    Speech     the routes for the cloud speech-to-text settings (the work itself is in studio/cloud_asr.py).

Everything here belongs to whoever is asking (ctx.uid()), except the speech settings, which are for the whole server
and so only for the owner. A webhook is only ever sent to a public address: see check_url and _resolve."""
import hashlib
import hmac
import ipaddress
import json
import secrets
import socket
import threading
import time
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse, urlunparse

import httpx
import sqlalchemy as sa
from fastapi import APIRouter, Body, HTTPException, Request

from . import accounts, ai, auth, cloud_asr, config, ctx, db, jobs, oauth, safe

router = APIRouter()


class Refused(Exception):
    def __init__(self, status: int, msg: str):
        super().__init__(msg)
        self.status = status


def _throttle(key, limit, window, msg="Too many requests at once. Wait a moment."):
    try:
        auth.throttle(key, limit, window)
    except auth.AuthError:
        raise HTTPException(429, msg)


def _admin(request: Request):
    """The owner. Anyone else gets "not found", like the AI settings."""
    u = getattr(request.state, "user", None)
    if not u or not u.is_admin or u.disabled:
        raise HTTPException(404)
    return u


# ================================================================ API keys
KEY_PREFIX = "sk_syno_"
MAX_KEYS = 20
# A key is for making and reading clips. It never reaches anything that changes who may sign in or how, the
# settings of the whole server, or the keys themselves: those need a person signed in on the website.
# Nor money, payouts, connected accounts, webhooks or the account's own settings. Each entry covers itself and
# everything under it ("/api/account" and "/api/account/..."), never a longer name that merely starts the same.
KEY_FORBIDDEN = ("/api/admin", "/api/keys", "/api/account", "/api/accounts", "/api/auth", "/api/ai", "/api/apps",
                 "/api/my-apps", "/api/my-keys", "/api/stt", "/api/webhooks", "/api/settings", "/api/setup",
                 "/api/assistants")
_key_mem: dict = {}                    # sha256 of a key -> (looked up at, user, key id)
_key_used: dict = {}                   # key id -> when "last used" was last written down
_bad = defaultdict(deque)              # address -> times a wrong key was tried
KEY_FOR = 10                           # seconds a looked-up key is remembered


def _h(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def key_allowed(path: str) -> bool:
    if path == "/mcp":
        return True                    # the AI assistants' door (studio/assistants.py): its own tools, its own plan tick
    if not path.startswith("/api/"):
        return False                   # pages, files and the connect redirects are for browsers
    return not any(path == p or path.startswith(p + "/") for p in KEY_FORBIDDEN)


def authenticate(path: str, key: str, ip: str = "", feature: str = "api"):
    """The user an API key belongs to, for a request to `path`. Raises Refused when the key may not be used there,
    is wrong, was revoked, or its account is disabled. `feature`: the plan tick the key needs here ("api" for the
    REST routes; None for /mcp, whose tools check the "AI assistants" tick themselves and say so in plain words)."""
    if not key_allowed(path):
        raise Refused(403, "API keys cannot be used for this. Sign in on the website instead.")
    now, tried = time.time(), _bad[ip]
    while tried and tried[0] < now - 600:
        tried.popleft()
    if len(tried) >= 30:
        raise Refused(429, "Too many wrong API keys from this address. Wait a few minutes.")
    h = _h(key) if 20 <= len(key) <= 120 else ""
    got = _key_mem.get(h)
    if not got or now - got[0] > KEY_FOR:
        got = None
        if h:
            k = db.api_keys.c
            with db.engine.connect() as c:
                row = c.execute(sa.select(db.users, k.id.label("key_id")).join(db.api_keys, k.user_id == db.users.c.id).where(
                    k.key_hash == h, k.revoked_at.is_(None), db.users.c.disabled == sa.false())).first()
            # a key opens only its own account, and only while that account is not switched off
            if row:
                if len(_key_mem) > 20000:
                    _key_mem.clear()
                got = _key_mem[h] = (now, row, row.key_id)
    if not got:
        _key_mem.pop(h, None)
        tried.append(now)
        if len(_bad) > 20000:
            _bad.clear()
        raise Refused(401, "That API key is not valid, or it has been revoked.")
    from . import plans
    if feature and not plans.has(got[1].id, feature):          # the account's tick was taken away
        raise Refused(403, plans.NOT_ON_PLAN.format(name="API keys" if feature == "api" else plans.feature_name(feature)))
    if now - _key_used.get(got[2], 0) > 60:          # "last used" is written at most once a minute
        _key_used[got[2]] = now
        with db.engine.begin() as c:
            c.execute(db.api_keys.update().where(db.api_keys.c.id == got[2]).values(last_used=now))
    return got[1]


def list_keys() -> list:
    k = db.api_keys.c
    with db.engine.connect() as c:
        rows = c.execute(sa.select(k.id, k.name, k.hint, k.created_at, k.last_used).where(
            k.user_id == ctx.uid(), k.revoked_at.is_(None)).order_by(k.created_at.desc())).all()
    return [{"id": r.id, "name": r.name, "hint": r.hint, "created_at": r.created_at, "last_used": r.last_used} for r in rows]


def create_key(name: str) -> dict:
    """A new key. This is the only time the key itself exists outside the person's hands: only its hash is kept."""
    name = " ".join(str(name or "").split())[:80] or "API key"
    if len(list_keys()) >= MAX_KEYS:
        raise ValueError(f"You have {MAX_KEYS} keys already. Revoke one you no longer use first.")
    key = KEY_PREFIX + secrets.token_urlsafe(32)
    row = {"id": secrets.token_hex(8), "user_id": ctx.uid(), "name": name, "key_hash": _h(key), "hint": key[-4:], "created_at": time.time()}
    with db.engine.begin() as c:
        c.execute(db.api_keys.insert().values(**row))
    ctx.bump()
    return {"id": row["id"], "name": name, "hint": row["hint"], "created_at": row["created_at"], "last_used": None, "key": key}


def revoke_key(kid: str) -> bool:
    k = db.api_keys.c
    with db.engine.begin() as c:
        row = c.execute(sa.select(k.key_hash).where(k.id == str(kid), k.user_id == ctx.uid(), k.revoked_at.is_(None))).first()
        if not row:
            return False
        c.execute(db.api_keys.update().where(k.id == str(kid), k.user_id == ctx.uid()).values(revoked_at=time.time()))
    _key_mem.pop(row.key_hash, None)       # stops working this instant, not when the memory of it runs out
    ctx.bump()
    return True


@router.get("/api/keys")
def keys_get():
    return list_keys()


def _need_api(also: str = ""):
    """New keys and webhooks are for plans with the "Webhooks and API keys" tick. Seeing and removing old ones always
    works. `also`: another tick that is enough on its own (a key for an AI assistant: "assistants")."""
    from . import plans
    if not plans.has(ctx.uid(), "api") and not (also and plans.has(ctx.uid(), also)):
        raise HTTPException(403, plans.NOT_ON_PLAN.format(name="Webhooks and API keys"))


@router.post("/api/keys")
def keys_post(body: dict = Body(default={})):
    _need_api("assistants")
    _throttle("newkey:" + ctx.uid(), 40, 600)
    try:
        return create_key(body.get("name"))
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.delete("/api/keys/{kid}")
def keys_delete(kid: str):
    if not revoke_key(kid):
        raise HTTPException(404, "No such key")
    return {"ok": True}


# ================================================================ webhooks
EVENTS = {"clip.ready": "A clip finished rendering", "video.done": "A video finished, with all its clips",
          "video.failed": "A video could not be processed", "post.published": "A clip was published to an account",
          "post.failed": "Publishing a clip failed for good", "live.started": "A live capture started",
          "live.ended": "A live capture ended"}
MAX_HOOKS = 10
KEEP = 20                              # deliveries remembered per webhook
TIMEOUT = 10
RETRY_AFTER = (2, 8, 30)               # seconds waited before each of the three further tries
_pool = ThreadPoolExecutor(4, thread_name_prefix="webhook")
_waiting = [0]
_NAT = [ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("2002::/16")]   # IPv6 ranges that carry an IPv4 address inside


def _local_site() -> bool:
    """Is Syno Clips itself running at a local address (your own computer)? Only then may a webhook point at one."""
    host = (urlparse(config.PUBLIC_URL).hostname or "").lower()
    return host in ("localhost", "::1") or host.startswith("127.")


def _is_local_name(host: str) -> bool:
    return host in ("localhost", "127.0.0.1", "::1")


def _public_ip(ip) -> bool:
    """An address out on the internet: not this machine, not the local network, not a cloud's metadata service."""
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return bool(ip.is_global and not ip.is_multicast and not any(ip in n for n in _NAT))


def check_url(url) -> str:
    """A webhook address that may be saved: https, no sign-in details in it, and not pointing inside this network.
    (http://localhost is allowed only when Syno Clips itself runs on localhost.)"""
    url = str(url or "").strip()
    if not url or len(url) > 500 or any(ch.isspace() for ch in url):
        raise ValueError("Enter the address to send events to, for example https://example.com/hooks/syno")
    try:
        u = urlparse(url)
        host, _port = (u.hostname or "").lower(), u.port
    except ValueError:
        raise ValueError("That address is not valid.")
    if u.scheme not in ("http", "https") or not host or u.username or u.password or u.fragment:
        raise ValueError("That address is not valid. Use the form https://example.com/path")
    local = _is_local_name(host) and _local_site()
    if u.scheme != "https" and not local:
        raise ValueError("Webhook addresses must start with https://")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if not local and (_is_local_name(host) or host.endswith((".localhost", ".local", ".internal")) or (ip and not _public_ip(ip))):
        raise ValueError("That address points inside a private network. Webhooks can only be sent to public addresses.")
    return url


def _resolve(url: str) -> str:
    """The address to connect to for `url`, looked up now and checked: every address the name leads to must be a
    public one. The connection is then made to exactly this address, so the name cannot answer differently a
    moment later."""
    u = urlparse(check_url(url))
    host = (u.hostname or "").lower()
    try:
        found = {a[4][0] for a in socket.getaddrinfo(host, u.port or (443 if u.scheme == "https" else 80), type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError):
        raise Refused(0, "The address could not be found.")
    ips = [ipaddress.ip_address(a.split("%")[0]) for a in found]
    if not ips:
        raise Refused(0, "The address could not be found.")
    if _is_local_name(host) and _local_site():
        if not all(ip.is_loopback for ip in ips):
            raise Refused(0, "Refused: that name does not lead to this computer.")
    elif not all(_public_ip(ip) for ip in ips):
        raise Refused(0, "Refused: the address leads inside a private network.")
    return str(sorted(ips, key=lambda ip: ip.version)[0])        # IPv4 first: it is reachable from more places


def _post(url: str, ip: str, body: bytes, headers: dict) -> int:
    """One POST to `ip`, speaking for the host in `url` (so TLS certificates are still checked against the name).
    Redirects are never followed, and no proxy from the environment is used."""
    u = urlparse(url)
    at = (f"[{ip}]" if ":" in ip else ip) + (f":{u.port}" if u.port else "")
    target = urlunparse((u.scheme, at, u.path or "/", "", u.query, ""))
    ext = {"sni_hostname": u.hostname} if u.scheme == "https" else {}
    with httpx.Client(follow_redirects=False, timeout=TIMEOUT, trust_env=False) as c:
        with c.stream("POST", target, content=body, headers={**headers, "Host": u.netloc}, extensions=ext) as r:
            return r.status_code           # the answer's body is never read: only whether it was accepted


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _log(hook: dict, event: str, ok: bool, code, tries: int, note: str):
    w = db.webhook_log
    with db.engine.begin() as c:
        c.execute(w.insert().values(hook_id=hook["id"], user_id=hook["user_id"], t=time.time(), event=event[:30], ok=ok,
                                    code=code, tries=tries, note=note[:200]))
        old = c.execute(sa.select(w.c.id).where(w.c.hook_id == hook["id"]).order_by(w.c.id.desc()).offset(KEEP)).all()
        if old:
            c.execute(w.delete().where(w.c.id.in_([r.id for r in old])))
    ctx.bump(hook["user_id"])


def deliver(hook: dict, event: str, data: dict, retries=None) -> dict:
    """Send one event to one webhook, trying again on a network problem, a server error or "slow down". What
    happened is written to the webhook's history. Returns {"ok", "code", "tries", "note"}."""
    body = json.dumps({"event": event, "id": "evt_" + secrets.token_hex(12), "created": int(time.time()), "data": data},
                      separators=(",", ":"), default=str).encode()
    headers = {"Content-Type": "application/json", "User-Agent": "SynoClips-Webhook/1", "X-Syno-Event": event,
               "X-Syno-Signature": sign(hook["secret"], body)}
    waits = RETRY_AFTER if retries is None else RETRY_AFTER[:retries]
    code, note, tries = None, "", 0
    for attempt in range(len(waits) + 1):
        if attempt:
            time.sleep(waits[attempt - 1])
        tries, code = attempt + 1, None
        try:
            code = _post(hook["url"], _resolve(hook["url"]), body, headers)
        except (Refused, ValueError) as e:      # an address we will not send to: trying again changes nothing
            note = str(e)
            break
        except Exception as e:  # noqa: BLE001 - could not connect, timed out, bad certificate
            note = "Could not connect: " + type(e).__name__
            continue
        if 200 <= code < 300:
            note = ""
            break
        note = "Redirects are not followed." if 300 <= code < 400 else f"The address answered {code}."
        if code != 429 and code < 500:
            break
    out = {"ok": bool(code and 200 <= code < 300), "code": code, "tries": tries, "note": note}
    try:
        _log(hook, event, **out)
    except Exception:  # noqa: BLE001 - the webhook was deleted meanwhile, or the database is busy
        pass
    return out


def _rows(uid: str, only_enabled=False) -> list:
    w = db.webhooks.c
    q = sa.select(db.webhooks).where(w.user_id == uid).order_by(w.created_at)
    with db.engine.connect() as c:
        rows = [dict(r._mapping) for r in c.execute(q.where(w.enabled == sa.true()) if only_enabled else q)]
    for r in rows:
        r["events"] = [e for e in r["events"].split(",") if e]
    return rows


def emit(event: str, data: dict, uid=None):
    """Tell every webhook of this user that listens for `event`. Returns at once: sending happens in the background."""
    uid = uid or ctx.uid_or_none()
    if not uid or event not in EVENTS:
        return
    from . import plans
    if not plans.has(uid, "api"):        # the account's "Webhooks and API keys" tick was taken away: nothing is sent
        return
    for hook in _rows(uid, only_enabled=True):
        if hook["events"] and event not in hook["events"]:
            continue
        if _waiting[0] >= 500:           # something is badly stuck: drop rather than pile up without end
            continue
        _waiting[0] += 1

        def run(hook=hook):
            try:
                deliver(hook, event, data)
            finally:
                _waiting[0] -= 1
        _pool.submit(run)


def _job_brief(pub: dict) -> dict:
    return {k: pub.get(k) for k in ("id", "kind", "status", "title", "uploader", "duration", "creator", "created", "source", "error") if k in pub}


def _with_links(pub: dict) -> dict:
    """A job as the browser sees it, with a full address for each finished clip (needs a signed-in browser or an API key)."""
    for c in pub.get("clips", []):
        if c.get("status") == "done" and c.get("file"):
            c["url"] = f"{config.PUBLIC_URL}/media/{pub['id']}/{c['file']}"
    return pub


def _on_clip(job, clip):
    pub = _with_links(jobs.public(job))
    emit("clip.ready", {"job": _job_brief(pub), "clip": next((c for c in pub["clips"] if c["id"] == clip["id"]), {})}, job.get("user"))


def _on_event(event, details):
    job, post = details.get("job"), details.get("post")
    if job:
        pub = _with_links(jobs.public(job))
        emit(event, {"job": _job_brief(pub) if event.startswith("live.") else pub}, job.get("user"))
    elif post:
        emit(event, {"post": {k: v for k, v in post.items() if k != "user"}}, post.get("user"))


jobs.on_clip_ready.append(_on_clip)
jobs.on_event.append(_on_event)


def _hook_public(r: dict, logs: dict) -> dict:
    return {"id": r["id"], "url": r["url"], "events": r["events"], "enabled": bool(r["enabled"]), "created_at": r["created_at"],
            "deliveries": logs.get(r["id"], [])}


def list_hooks() -> list:
    rows = _rows(ctx.uid())
    logs = defaultdict(list)
    if rows:
        w = db.webhook_log.c
        with db.engine.connect() as c:
            for r in c.execute(sa.select(db.webhook_log).where(w.user_id == ctx.uid()).order_by(w.id.desc())):
                if len(logs[r.hook_id]) < KEEP:
                    logs[r.hook_id].append({"t": r._mapping["t"], "event": r.event, "ok": bool(r.ok), "code": r.code, "tries": r.tries, "note": r.note})
    return [_hook_public(r, logs) for r in rows]


def _events(v) -> str:
    if v in (None, "", []):
        return ""
    if not isinstance(v, list) or any(e not in EVENTS for e in v):
        raise ValueError("Choose events from the list.")
    return ",".join(e for e in EVENTS if e in v)


def create_hook(url, events=None) -> dict:
    url, ev = check_url(url), _events(events)
    if len(_rows(ctx.uid())) >= MAX_HOOKS:
        raise ValueError(f"You have {MAX_HOOKS} webhooks already. Remove one first.")
    row = {"id": secrets.token_hex(8), "user_id": ctx.uid(), "url": url, "secret": "whsec_" + secrets.token_urlsafe(24),
           "events": ev, "enabled": True, "created_at": time.time()}
    with db.engine.begin() as c:
        c.execute(db.webhooks.insert().values(**row))
    ctx.bump()
    return {**_hook_public({**row, "events": [e for e in ev.split(",") if e]}, {}), "secret": row["secret"]}


def _mine(hid: str) -> dict:
    hook = next((r for r in _rows(ctx.uid()) if r["id"] == str(hid)), None)
    if not hook:
        raise HTTPException(404, "No such webhook")
    return hook


@router.get("/api/webhooks")
def hooks_get():
    return {"hooks": list_hooks(), "events": EVENTS, "max": MAX_HOOKS}


@router.post("/api/webhooks")
def hooks_post(body: dict = Body(...)):
    _need_api()
    _throttle("newhook:" + ctx.uid(), 20, 600)
    try:
        return create_hook(body.get("url"), body.get("events"))
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.put("/api/webhooks/{hid}")
def hooks_put(hid: str, body: dict = Body(...)):
    hook = _mine(hid)
    if body.get("enabled") is not False or set(body) - {"enabled"}:     # switching one off always works
        _need_api()
    new = {}
    try:
        if "url" in body:
            new["url"] = check_url(body["url"])
        if "events" in body:
            new["events"] = _events(body["events"])
    except ValueError as e:
        raise HTTPException(400, str(e))
    if "enabled" in body:
        new["enabled"] = bool(body["enabled"])
    if new:
        with db.engine.begin() as c:
            c.execute(db.webhooks.update().where(db.webhooks.c.id == hook["id"], db.webhooks.c.user_id == ctx.uid()).values(**new))
        ctx.bump()
    return next(h for h in list_hooks() if h["id"] == hook["id"])


@router.delete("/api/webhooks/{hid}")
def hooks_delete(hid: str):
    hook = _mine(hid)
    with db.engine.begin() as c:
        c.execute(db.webhook_log.delete().where(db.webhook_log.c.hook_id == hook["id"]))
        c.execute(db.webhooks.delete().where(db.webhooks.c.id == hook["id"], db.webhooks.c.user_id == ctx.uid()))
    ctx.bump()
    return {"ok": True}


@router.post("/api/webhooks/{hid}/test")
def hooks_test(hid: str):
    """Send a made-up event now, once, and say what the address answered."""
    hook = _mine(hid)
    _need_api()
    _throttle("hooktest:" + ctx.uid(), 20, 600, "That's a lot of test events. Wait a few minutes.")
    return deliver(hook, "test", {"message": "This is a test event from Syno Clips. Real events look like this, with their details here."}, retries=0)


# ================================================================ cloud speech-to-text (for the whole server)
def _stt_error(e) -> str:
    return safe.friendly(e, 300).replace(cloud_asr.current()["key"] or "\0", "<key>")


def _stt_scope(request: Request):
    """Whose speech settings: the server's for the owner, their own for an account on an own-key plan."""
    from . import plans
    u = request.state.user
    if u.is_admin:
        return ai.server_settings()
    if plans.own_key(u.id):
        return ai.account_settings(u.id)
    raise HTTPException(404)


@router.get("/api/stt")
def stt_get(request: Request):
    with _stt_scope(request):
        return cloud_asr.public()


@router.put("/api/stt")
def stt_put(request: Request, body: dict = Body(...)):
    k = body.get("key")
    try:
        with _stt_scope(request):
            out = cloud_asr.save(body.get("provider"), body.get("model"), body.get("base_url") or "",
                                 None if k is None or (isinstance(k, str) and not k.strip()) else str(k), body.get("language") or "")
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))
    if request.state.user.is_admin:
        from .setup_api import _note
        _note(request.state.user, "stt:settings", f"{out.get('label')}: {out.get('model')}" + ("; key saved" if isinstance(k, str) and k.strip() else ""))
    ctx.bump()
    return out


@router.post("/api/stt/test")
def stt_test(request: Request):
    scope = _stt_scope(request)                     # "not found" for anyone without speech settings, before anything else
    _throttle("stttest:" + ctx.uid(), 20, 600)
    try:
        with scope:
            return cloud_asr.test()
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "The speech service did not accept the test. Check the key, the model and the address. " + _stt_error(e)[:200])


@router.post("/api/stt/disable")
def stt_disable(request: Request):
    with _stt_scope(request):
        out = cloud_asr.disable()
    if request.state.user.is_admin:
        from .setup_api import _note
        _note(request.state.user, "stt:settings", "switched off: speech is done on the server again")
    ctx.bump()
    return out


def _stt_admin(request: Request):
    """Spare speech services are part of the server's settings: admins only."""
    if not request.state.user.is_admin:
        raise HTTPException(404)
    return ai.server_settings()


@router.put("/api/stt/backups/{slot}")
def stt_backup_put(slot: int, request: Request, body: dict = Body(...)):
    """Save one spare speech service: the one the server switches to by itself when the main one fails."""
    k = body.get("key")
    try:
        with _stt_admin(request):
            out = cloud_asr.save_backup(slot, body.get("provider"), body.get("model"), body.get("base_url") or "",
                                        None if k is None or (isinstance(k, str) and not k.strip()) else str(k))
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))
    from .setup_api import _note
    b = out["backups"][slot] if slot < len(out["backups"]) else {}
    _note(request.state.user, "stt:settings", f"spare service {slot + 1}: {b.get('label')}: {b.get('model')}" + ("; key saved" if isinstance(k, str) and k.strip() else ""))
    ctx.bump()
    return out


@router.delete("/api/stt/backups/{slot}")
def stt_backup_delete(slot: int, request: Request):
    try:
        with _stt_admin(request):
            out = cloud_asr.remove_backup(slot)
    except ValueError as e:
        raise HTTPException(400, str(e))
    from .setup_api import _note
    _note(request.state.user, "stt:settings", f"spare service {slot + 1} removed")
    ctx.bump()
    return out


@router.post("/api/stt/backups/{slot}/test")
def stt_backup_test(slot: int, request: Request):
    scope = _stt_admin(request)
    _throttle("stttest:" + ctx.uid(), 20, 600)
    try:
        with scope:
            return cloud_asr.test(backup=slot)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001 - the service's own words may hold the key: only a plain reason goes back
        raise HTTPException(502, "The spare speech service did not accept the test. Check the key and the model. "
                            + safe.friendly(e, 200))


# ================================================================ what the Integrations page shows at a glance
@router.get("/api/integrations")
def summary(request: Request):
    from . import plans
    u = request.state.user
    s = accounts.settings()
    own = not u.is_admin and plans.own_key(u.id)
    engine = bool(u.is_admin or own or not config.ACCOUNTS)    # who may see and choose the AI and speech services
    c = cloud_asr.public()
    k, w = db.api_keys.c, db.webhooks.c
    with db.engine.connect() as con:
        n_keys = con.execute(sa.select(sa.func.count()).where(k.user_id == u.id, k.revoked_at.is_(None))).scalar()
        n_hooks = con.execute(sa.select(sa.func.count()).where(w.user_id == u.id)).scalar()
    with ai.server_settings():          # what the server itself offers (its own AI and cloud speech), for the tiles
        server_ai, server_stt = ai.ready(), cloud_asr.enabled()
    return {"admin": bool(u.is_admin), "own": bool(own), "engine": engine,
            "server": {"ai": server_ai, "stt": server_stt},          # whether "SynoClips AI" / its speech is on offer
            "byok": False,                                            # own keys were removed: SynoClips AI only
            "ai": {"ready": ai.ready(), "provider": ai.provider(), "model": (ai.models() or [""])[0],
                   "providers": [{"id": p, "label": v[0]} for p, v in ai.PROVIDERS.items()]} if engine else None,
            "speech": {"cloud": {"enabled": c["enabled"], "configured": c["configured"], "provider": c["provider"],
                                 "label": c["label"], "model": c["model"]},
                       "providers": [{"id": p["id"], "label": p["label"]} for p in c["providers"]]} if engine else None,
            "alerts": {"discord": bool(s["discord_webhook"]), "telegram": bool(s["telegram_token"] and s["telegram_chat"]),
                       "telegram_chat": s["telegram_chat"]},
            "keys": int(n_keys or 0), "webhooks": int(n_hooks or 0), "public_url": config.PUBLIC_URL,
            "assistants": len(oauth.grants(u.id))}            # apps signed in for the AI assistants card
