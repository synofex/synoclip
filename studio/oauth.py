"""Sign-in for AI assistants (ChatGPT, claude.ai, the Claude app) with OAuth 2.1, so they can use the MCP server at
/mcp (studio/assistants.py) as one Syno Clips account.

    /.well-known/oauth-protected-resource[/mcp]   what /mcp is and who signs people in for it (RFC 9728)
    /.well-known/oauth-authorization-server       where to register, sign in and get tokens (RFC 8414)
    /oauth/register                               an assistant registers itself (RFC 7591, dynamic client registration)
    /oauth/authorize                              the person signs in (the normal session) and presses Allow or Deny
    /oauth/token                                  a one-time code (with PKCE S256) or a refresh token becomes tokens
    /oauth/revoke                                 a token, and the connection it belongs to, stops working (RFC 7009)

The rules kept here: PKCE S256 is required; a code works once, for five minutes, from the address it was sent to;
redirect addresses are matched exactly (https, or http on this computer for desktop apps, where any port is fine);
tokens are stored only as sha256; access tokens live an hour; every refresh gives a new refresh token, and an old
one shown again ends the connection (it was copied). Tokens are only for /mcp on this site (the "resource").
Nothing here ever writes a token or a code into a log."""
import base64
import hashlib
import hmac
import html
import json
import secrets
import threading
import time
from urllib.parse import urlencode, urlparse

import sqlalchemy as sa
from fastapi import APIRouter, Body, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from . import auth, config, ctx, db

router = APIRouter()

SCOPE = "clips"                       # one scope: use Syno Clips as you, through its assistant tools
ACCESS_FOR = 3600                     # an access token works for an hour
REFRESH_FOR = 60 * 86400              # a refresh token for sixty days after it was last used
CODE_FOR = 300                        # a one-time code for five minutes
PENDING_FOR = 900                     # an open consent page for fifteen minutes
AT, RT, AC, CS = "syno_at_", "syno_rt_", "syno_ac_", "syno_cs_"
AUTH_METHODS = ("none", "client_secret_post", "client_secret_basic")
LOOPBACK = ("localhost", "127.0.0.1", "[::1]", "::1")
CORS = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Headers": "Authorization, Content-Type, MCP-Protocol-Version", "Access-Control-Max-Age": "600"}
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


class Refused(Exception):
    def __init__(self, status: int, msg: str, error: str = "invalid_token"):
        super().__init__(msg)
        self.status, self.error = status, error


def _h(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def issuer() -> str:
    return config.PUBLIC_URL.rstrip("/")


def mcp_url() -> str:
    """The one place tokens made here may be used: the MCP server on this site."""
    return issuer() + "/mcp"


def resource_metadata_url() -> str:
    return issuer() + "/.well-known/oauth-protected-resource/mcp"


def _resource_ok(r) -> bool:
    """The `resource` an app asks for (RFC 8707) must be this site's MCP server (or the site itself)."""
    r = str(r or "").strip().rstrip("/")
    return not r or r in (mcp_url(), issuer())


def _err(status: int, error: str, desc: str, headers=None) -> JSONResponse:
    return JSONResponse({"error": error, "error_description": desc}, status, headers={**CORS, **NO_STORE, **(headers or {})})


def _ip(request: Request) -> str:
    from .server import _ip as ip
    return ip(request)


# ================================================================ what this server is (the two discovery documents)
def protected_resource() -> dict:
    return {"resource": mcp_url(), "authorization_servers": [issuer()], "bearer_methods_supported": ["header"],
            "scopes_supported": [SCOPE], "resource_name": "Syno Clips",
            "resource_documentation": issuer() + "/app/settings/integrations"}


def server_metadata() -> dict:
    b = issuer()
    return {"issuer": b, "authorization_endpoint": b + "/oauth/authorize", "token_endpoint": b + "/oauth/token",
            "registration_endpoint": b + "/oauth/register", "revocation_endpoint": b + "/oauth/revoke",
            "response_types_supported": ["code"], "response_modes_supported": ["query"],
            "grant_types_supported": ["authorization_code", "refresh_token"], "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": list(AUTH_METHODS),
            "revocation_endpoint_auth_methods_supported": list(AUTH_METHODS), "scopes_supported": [SCOPE],
            "authorization_response_iss_parameter_supported": True,
            "service_documentation": b + "/app/settings/integrations"}


@router.get("/.well-known/oauth-protected-resource")
@router.get("/.well-known/oauth-protected-resource/mcp")
def well_known_resource():
    return JSONResponse(protected_resource(), headers={**CORS, "Cache-Control": "public, max-age=300"})


@router.get("/.well-known/oauth-authorization-server")
@router.get("/.well-known/oauth-authorization-server/mcp")
def well_known_server():
    return JSONResponse(server_metadata(), headers={**CORS, "Cache-Control": "public, max-age=300"})


@router.options("/.well-known/{rest:path}")
@router.options("/oauth/register")
@router.options("/oauth/token")
@router.options("/oauth/revoke")
def preflight(rest: str = ""):
    return Response(status_code=204, headers=CORS)


# ================================================================ registering an app (RFC 7591)
def check_redirect(uri) -> str:
    """A redirect address an app may register: https, or http on this computer (desktop apps). No fragment, no
    user name or password in it."""
    uri = str(uri or "").strip()
    if not uri or len(uri) > 500 or any(ch.isspace() for ch in uri):
        raise ValueError("Each redirect address must be a full https address.")
    try:
        u = urlparse(uri)
        _port = u.port
    except ValueError:
        raise ValueError("That redirect address is not valid.")
    host = (u.hostname or "").lower()
    if not host or u.fragment or u.username or u.password or "#" in uri:
        raise ValueError("That redirect address is not valid.")
    if u.scheme == "https":
        return uri
    if u.scheme == "http" and (host in LOOPBACK or u.netloc.lower().startswith("[::1]")):
        return uri
    raise ValueError("Redirect addresses must use https (http is allowed only for localhost).")


def _same_redirect(registered: str, given: str) -> bool:
    """Exactly the registered address, except that a desktop app on this computer (http, loopback) may use any port
    (RFC 8252)."""
    if hmac.compare_digest(registered, given):
        return True
    try:
        a, b = urlparse(registered), urlparse(given)
        if a.scheme == b.scheme == "http" and (a.hostname or "") in LOOPBACK and a.hostname == b.hostname:
            return a.path == b.path and a.query == b.query and not b.fragment and not b.username
    except ValueError:
        pass
    return False


def _name(v) -> str:
    v = " ".join("".join(ch for ch in str(v or "") if ch.isprintable()).split())
    return v[:80] or "An AI assistant"


@router.post("/oauth/register")
async def register(request: Request):
    try:
        auth.throttle("oauthreg:" + _ip(request), 30, 3600)
    except auth.AuthError:
        return _err(429, "slow_down", "Too many apps registered from this address. Try again later.")
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _err(400, "invalid_client_metadata", "Send the app's details as JSON.")
    if not isinstance(body, dict):
        return _err(400, "invalid_client_metadata", "Send the app's details as JSON.")
    uris = body.get("redirect_uris")
    if not isinstance(uris, list) or not 1 <= len(uris) <= 10:
        return _err(400, "invalid_redirect_uri", "Give one to ten redirect addresses.")
    try:
        uris = [check_redirect(u) for u in uris]
    except ValueError as e:
        return _err(400, "invalid_redirect_uri", str(e))
    method = str(body.get("token_endpoint_auth_method") or "none")
    if method not in AUTH_METHODS:
        return _err(400, "invalid_client_metadata", "Use token_endpoint_auth_method none, client_secret_post or client_secret_basic.")
    grants = body.get("grant_types") or ["authorization_code", "refresh_token"]
    if not isinstance(grants, list) or "authorization_code" not in grants or set(grants) - {"authorization_code", "refresh_token"}:
        return _err(400, "invalid_client_metadata", "Only the authorization_code and refresh_token grants are offered.")
    if (body.get("response_types") or ["code"]) != ["code"]:
        return _err(400, "invalid_client_metadata", "Only the code response type is offered.")
    cid, secret = "syno_" + secrets.token_urlsafe(18), None
    if method != "none":
        secret = CS + secrets.token_urlsafe(32)
    row = {"id": cid, "name": _name(body.get("client_name")), "redirect_uris": json.dumps(uris), "auth_method": method,
           "secret_hash": _h(secret) if secret else None, "created_at": time.time(), "ip": _ip(request)[:64]}
    with db.engine.begin() as c:
        c.execute(db.oauth_clients.insert().values(**row))
    out = {"client_id": cid, "client_id_issued_at": int(row["created_at"]), "client_name": row["name"], "redirect_uris": uris,
           "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"], "token_endpoint_auth_method": method,
           "scope": SCOPE}
    if secret:
        out.update(client_secret=secret, client_secret_expires_at=0)
    return JSONResponse(out, 201, headers={**CORS, **NO_STORE})


def client(cid: str):
    if not cid or len(cid) > 64:
        return None
    with db.engine.connect() as c:
        r = c.execute(sa.select(db.oauth_clients).where(db.oauth_clients.c.id == str(cid))).first()
    if not r:
        return None
    d = dict(r._mapping)
    try:
        d["redirect_uris"] = [u for u in json.loads(d["redirect_uris"]) if isinstance(u, str)]
    except ValueError:
        d["redirect_uris"] = []
    return d


# ================================================================ the consent page
_pending: dict = {}                   # consent id -> what was asked, for whom (kept only while the page is open)
_plock = threading.Lock()


def _sweep():
    now = time.time()
    for k in [k for k, v in _pending.items() if v["exp"] < now]:
        _pending.pop(k, None)


def _back(redirect_uri: str, **params) -> str:
    params = {k: v for k, v in params.items() if v not in (None, "")}
    return redirect_uri + ("&" if "?" in redirect_uri else "?") + urlencode(params)


def _page(title: str, inner: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(PAGE.replace("{{TITLE}}", html.escape(title)).replace("{{BODY}}", inner), status,
                        headers={"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"})


def _problem(msg: str, status: int = 400) -> HTMLResponse:
    return _page("Can't connect", f"""<div class="mark warn" aria-hidden="true">!</div><h1>This connection can't be made</h1>
      <p class="lead">{html.escape(msg)}</p><p class="small">Go back to your AI assistant and try connecting again.</p>
      <a class="btn" href="/app">Open Syno Clips</a>""", status)


CAN = ["Make clips from YouTube, Twitch and Kick links",
       "See your videos, clips, streamers, posts and numbers",
       "Edit and re-make clips, make reels and dubs",
       "Schedule or publish clips to the accounts you have connected (your assistant should ask you first)",
       "Start and stop live recordings of your streamers"]
CANNOT = ["See or change your password, sign-in or payment details",
          "Connect new social accounts or delete your account"]


@router.get("/oauth/authorize")
def authorize(request: Request):
    q = request.query_params
    cl = client(q.get("client_id", ""))
    if not cl:
        return _problem("This app is not registered with Syno Clips.")
    redirect = q.get("redirect_uri") or (cl["redirect_uris"][0] if len(cl["redirect_uris"]) == 1 else "")
    if not redirect or not any(_same_redirect(r, redirect) for r in cl["redirect_uris"]):
        return _problem("The address this app asked to return to is not one it registered.")
    state = q.get("state", "")[:500]

    def fail(error, desc):          # the app is known and so is its address: the answer goes back to it
        return RedirectResponse(_back(redirect, error=error, error_description=desc, state=state, iss=issuer()), 303)

    if q.get("response_type") != "code":
        return fail("unsupported_response_type", "Only response_type=code is offered.")
    chal, how = q.get("code_challenge", ""), q.get("code_challenge_method", "")
    if how != "S256" or not 43 <= len(chal) <= 128:
        return fail("invalid_request", "PKCE with code_challenge_method=S256 is required.")
    if not _resource_ok(q.get("resource")):
        return fail("invalid_target", "Tokens from here are only for " + mcp_url())
    user = getattr(request.state, "user", None)
    if not user:
        nxt = "/oauth/authorize?" + str(request.url.query)
        return RedirectResponse("/login?" + urlencode({"next": nxt}), 303)
    with _plock:
        _sweep()
        if len(_pending) > 20000:
            _pending.clear()
        rid, csrf = secrets.token_urlsafe(18), secrets.token_urlsafe(24)
        _pending[rid] = {"user": user.id, "client_id": cl["id"], "client_name": cl["name"], "redirect": redirect,
                         "challenge": chal, "state": state, "scope": SCOPE, "resource": mcp_url(), "csrf": csrf,
                         "exp": time.time() + PENDING_FOR}
    from . import plans
    allowed = plans.has(user.id, "assistants")
    host = urlparse(redirect).hostname or redirect
    who = html.escape(user.email or user.name or "your account")
    name = html.escape(cl["name"])
    li = lambda xs, cls: "".join(f'<li class="{cls}"><span aria-hidden="true">{"✓" if cls == "yes" else "✕"}</span>{html.escape(x)}</li>' for x in xs)  # noqa: E731
    if not allowed:
        inner = f"""<div class="mark warn" aria-hidden="true">!</div><h1>AI assistants are switched off</h1>
          <p class="lead"><b>{name}</b> wants to use Syno Clips as <b>{who}</b>, but AI assistants are switched off for this account.</p>
          <div class="row"><a class="btn primary" href="/app/settings">Open Settings</a>
          <button class="btn" type="button" data-allow="0">Cancel</button></div>"""
    else:
        inner = f"""<div class="pair" aria-hidden="true"><span class="app">{html.escape((cl["name"][:1] or "A").upper())}</span><span class="dots"></span>
            <img src="/brand/logo-mark.png" alt="" width="44" height="44"></div>
          <h1>Connect <span class="nm">{name}</span> to Syno Clips?</h1>
          <p class="lead">It will work in your account, <b>{who}</b>.</p>
          <div class="box"><h2>It will be able to</h2><ul>{li(CAN, "yes")}</ul></div>
          <div class="box no"><h2>It will not be able to</h2><ul>{li(CANNOT, "no")}</ul></div>
          <p class="small">The name "{name}" was given by the app itself. After you choose, you go back to <b>{html.escape(host)}</b>.
            Only allow apps you trust. You can disconnect it any time under Settings, Integrations, AI assistants.</p>
          <div class="row"><button class="btn" type="button" data-allow="0">Deny</button>
            <button class="btn primary" type="button" data-allow="1">Allow</button></div>
          <p class="msg" id="msg" role="status" aria-live="polite"></p>"""
    inner += f'<script>window.CONSENT={json.dumps({"id": rid, "csrf": csrf})};</script>{CONSENT_JS}'
    return _page("Connect an app", inner)


@router.post("/oauth/authorize/decide")
def decide(request: Request, body: dict = Body(...)):
    """Allow or Deny, from the consent page itself (the gate checks it came from our own page; the consent id and
    its token are known only to that page, for the person who opened it)."""
    user = getattr(request.state, "user", None)
    if not user:
        return JSONResponse({"detail": "Please sign in."}, 401)
    with _plock:
        _sweep()
        p = _pending.get(str(body.get("id") or ""))
        if not p or p["user"] != user.id or not hmac.compare_digest(p["csrf"], str(body.get("csrf") or "")):
            return JSONResponse({"detail": "This page has expired. Go back to your assistant and connect again."}, 400)
        _pending.pop(str(body.get("id")), None)
    if body.get("allow") is not True:
        return {"redirect": _back(p["redirect"], error="access_denied", error_description="The person said no.", state=p["state"], iss=issuer())}
    from . import plans
    if not plans.has(user.id, "assistants"):
        return {"redirect": _back(p["redirect"], error="access_denied", error_description="AI assistants are switched off.", state=p["state"], iss=issuer())}
    code = AC + secrets.token_urlsafe(32)
    with db.engine.begin() as c:
        c.execute(db.oauth_codes.delete().where(db.oauth_codes.c.expires_at < time.time() - 86400))
        c.execute(db.oauth_codes.insert().values(code_hash=_h(code), client_id=p["client_id"], user_id=user.id, redirect_uri=p["redirect"],
                                                 challenge=p["challenge"], scope=p["scope"], resource=p["resource"],
                                                 expires_at=time.time() + CODE_FOR))
    return {"redirect": _back(p["redirect"], code=code, state=p["state"], iss=issuer())}


# ================================================================ tokens
async def _form(request: Request) -> dict:
    if "json" in (request.headers.get("content-type") or ""):
        try:
            got = await request.json()
            return {k: str(v) for k, v in got.items()} if isinstance(got, dict) else {}
        except Exception:  # noqa: BLE001
            return {}
    return {k: str(v) for k, v in (await request.form()).items()}


def _client_auth(request: Request, f: dict):
    """The app sending this request, checked by its secret when it has one. (client, None) or (None, error)."""
    cid, secret = f.get("client_id", ""), f.get("client_secret", "")
    h = request.headers.get("authorization", "")
    if h[:6].lower() == "basic ":
        try:
            from urllib.parse import unquote
            a, _, b = base64.b64decode(h[6:].strip()).decode().partition(":")
            cid, secret = unquote(a), unquote(b)
        except Exception:  # noqa: BLE001
            return None, _err(401, "invalid_client", "The app's sign-in details could not be read.")
    cl = client(cid)
    if not cl:
        return None, _err(401, "invalid_client", "This app is not registered.")
    if cl["secret_hash"] and not (secret and hmac.compare_digest(cl["secret_hash"], _h(secret))):
        return None, _err(401, "invalid_client", "The app's secret is wrong.", {"WWW-Authenticate": "Basic"})
    return cl, None


def _issue(c, gid: str) -> dict:
    """New tokens for a connection (the old ones stop working). Called inside a transaction."""
    at, rt, now = AT + secrets.token_urlsafe(32), RT + secrets.token_urlsafe(40), time.time()
    g = c.execute(sa.select(db.oauth_grants.c.refresh_hash).where(db.oauth_grants.c.id == gid)).first()
    c.execute(db.oauth_grants.update().where(db.oauth_grants.c.id == gid).values(
        access_hash=_h(at), access_expires=now + ACCESS_FOR, refresh_hash=_h(rt), refresh_old=g.refresh_hash if g else None,
        refresh_expires=now + REFRESH_FOR, last_used=now))
    _forget()
    return {"access_token": at, "token_type": "Bearer", "expires_in": ACCESS_FOR, "refresh_token": rt, "scope": SCOPE}


@router.post("/oauth/token")
async def token(request: Request):
    try:
        auth.throttle("oauthtok:" + _ip(request), 120, 600)
    except auth.AuthError:
        return _err(429, "slow_down", "Too many requests. Wait a few minutes.")
    f = await _form(request)
    cl, bad = _client_auth(request, f)
    if bad:
        return bad
    if not _resource_ok(f.get("resource")):
        return _err(400, "invalid_target", "Tokens from here are only for " + mcp_url())
    kind = f.get("grant_type")
    if kind == "authorization_code":
        code, verifier = f.get("code", ""), f.get("code_verifier", "")
        k = db.oauth_codes.c
        with db.engine.begin() as c:
            row = c.execute(sa.select(db.oauth_codes).where(k.code_hash == _h(code))).first() if code.startswith(AC) else None
            if not row or row.client_id != cl["id"]:
                return _err(400, "invalid_grant", "That code is not valid.")
            if row.used_at:                  # shown a second time: whoever has it copied it, so the connection ends
                if row.grant_id:
                    revoke_grant(row.grant_id, row.user_id, conn=c)
                return _err(400, "invalid_grant", "That code was already used.")
            if row.expires_at < time.time():
                return _err(400, "invalid_grant", "That code has expired. Connect again.")
            if f.get("redirect_uri", "") != row.redirect_uri:          # exactly the address the code was sent to
                return _err(400, "invalid_grant", "The redirect address does not match the one the code was sent to.")
            want = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            if not 43 <= len(verifier) <= 128 or not hmac.compare_digest(want, row.challenge):
                return _err(400, "invalid_grant", "The code verifier does not match (PKCE).")
            took = c.execute(db.oauth_codes.update().where(k.code_hash == row.code_hash, k.used_at.is_(None)).values(used_at=time.time()))
            if took.rowcount != 1:
                return _err(400, "invalid_grant", "That code was already used.")
            u = c.execute(sa.select(db.users.c.disabled).where(db.users.c.id == row.user_id)).first()
            if not u or u.disabled:
                return _err(400, "invalid_grant", "This account can't be used.")
            gid = secrets.token_hex(8)
            c.execute(db.oauth_grants.insert().values(id=gid, user_id=row.user_id, client_id=cl["id"], client_name=cl["name"],
                                                      scope=row.scope, resource=row.resource, created_at=time.time()))
            c.execute(db.oauth_codes.update().where(k.code_hash == row.code_hash).values(grant_id=gid))
            out = _issue(c, gid)
        ctx.bump(row.user_id)
        return JSONResponse(out, headers={**CORS, **NO_STORE})
    if kind == "refresh_token":
        rt = f.get("refresh_token", "")
        g_ = db.oauth_grants.c
        if not rt.startswith(RT):
            return _err(400, "invalid_grant", "That refresh token is not valid.")
        with db.engine.begin() as c:
            g = c.execute(sa.select(db.oauth_grants).where(g_.refresh_hash == _h(rt))).first()
            if not g:
                old = c.execute(sa.select(db.oauth_grants).where(g_.refresh_old == _h(rt))).first()
                if old and old.client_id == cl["id"]:          # an earlier refresh token came back: it was copied
                    revoke_grant(old.id, old.user_id, conn=c)
                return _err(400, "invalid_grant", "That refresh token is not valid any more. Connect again.")
            if g.client_id != cl["id"] or g.revoked_at or (g.refresh_expires or 0) < time.time():
                return _err(400, "invalid_grant", "That refresh token is not valid any more. Connect again.")
            u = c.execute(sa.select(db.users.c.disabled).where(db.users.c.id == g.user_id)).first()
            if not u or u.disabled:
                return _err(400, "invalid_grant", "This account can't be used.")
            out = _issue(c, g.id)
        return JSONResponse(out, headers={**CORS, **NO_STORE})
    return _err(400, "unsupported_grant_type", "Use authorization_code or refresh_token.")


@router.post("/oauth/revoke")
async def revoke(request: Request):
    """RFC 7009: always "OK" (so nobody learns whether a token existed); a token of this app ends its connection."""
    try:
        auth.throttle("oauthrev:" + _ip(request), 60, 600)
    except auth.AuthError:
        return _err(429, "slow_down", "Too many requests. Wait a few minutes.")
    f = await _form(request)
    cl, bad = _client_auth(request, f)
    if bad:
        return bad
    t, g_ = f.get("token", ""), db.oauth_grants.c
    if t.startswith((AT, RT)):
        with db.engine.begin() as c:
            g = c.execute(sa.select(db.oauth_grants).where(sa.or_(g_.access_hash == _h(t), g_.refresh_hash == _h(t)))).first()
            if g and g.client_id == cl["id"]:
                revoke_grant(g.id, g.user_id, conn=c)
    return Response(status_code=200, headers={**CORS, **NO_STORE})


# ================================================================ checking a token (for /mcp)
_mem: dict = {}                       # sha256 of an access token -> (looked up at, user, grant)
_bad: dict = {}
_LOOK_FOR = 10


def _forget():
    _mem.clear()


def user_for_token(tok: str, ip: str = ""):
    """(user, grant) for an access token sent to /mcp. Raises Refused when it is wrong, expired, revoked, for another
    place, or the account is disabled."""
    now = time.time()
    tried = _bad.setdefault(ip, [])
    tried[:] = [t for t in tried if t > now - 600]
    if len(tried) >= 30:
        raise Refused(429, "Too many wrong tokens from this address. Wait a few minutes.", "slow_down")
    h = _h(tok) if tok.startswith(AT) and len(tok) < 200 else ""
    got = _mem.get(h)
    if not got or now - got[0] > _LOOK_FOR:
        got = None
        if h:
            g_ = db.oauth_grants.c
            with db.engine.connect() as c:
                g = c.execute(sa.select(db.oauth_grants).where(g_.access_hash == h, g_.revoked_at.is_(None))).first()
                u = c.execute(sa.select(db.users).where(db.users.c.id == g.user_id, db.users.c.disabled == sa.false())).first() if g else None
            if g and u:
                if len(_mem) > 20000:
                    _mem.clear()
                got = _mem[h] = (now, u, dict(g._mapping))
    if not got or (got[2]["access_expires"] or 0) < now:
        if len(_bad) > 20000:
            _bad.clear()
        if not got:
            tried.append(now)
        raise Refused(401, "The access token is not valid or has expired.")
    if got[2]["resource"] and got[2]["resource"].rstrip("/") != mcp_url():
        raise Refused(401, "This token was made for another place.")
    g = got[2]
    if not g.get("last_used") or now - g["last_used"] > 60:
        g["last_used"] = now
        with db.engine.begin() as c:
            c.execute(db.oauth_grants.update().where(db.oauth_grants.c.id == g["id"]).values(last_used=now))
    return got[1], g


# ================================================================ connected apps (the Integrations page)
def grants(uid: str) -> list:
    g = db.oauth_grants.c
    with db.engine.connect() as c:
        rows = c.execute(sa.select(db.oauth_grants).where(g.user_id == uid, g.revoked_at.is_(None)).order_by(g.created_at.desc())).all()
    now = time.time()
    return [{"id": r.id, "name": r.client_name, "created_at": r.created_at, "last_used": r.last_used} for r in rows
            if (r.refresh_expires or 0) > now or (r.access_expires or 0) > now]


def revoke_grant(gid: str, uid: str, conn=None) -> bool:
    def run(c):
        return c.execute(db.oauth_grants.update().where(db.oauth_grants.c.id == str(gid), db.oauth_grants.c.user_id == uid,
                                                        db.oauth_grants.c.revoked_at.is_(None)).values(
            revoked_at=time.time(), access_hash=None, refresh_hash=None)).rowcount
    if conn is not None:
        n = run(conn)
    else:
        with db.engine.begin() as c:
            n = run(c)
    _forget()                         # stops working this instant
    ctx.bump(uid)
    return bool(n)


CONSENT_JS = """<script>
(() => {
  const c = window.CONSENT, msg = document.getElementById("msg");
  document.querySelectorAll("[data-allow]").forEach(b => b.addEventListener("click", async () => {
    document.querySelectorAll("[data-allow]").forEach(x => x.disabled = true);
    if (msg) msg.textContent = b.dataset.allow === "1" ? "Connecting..." : "Going back...";
    try {
      const r = await fetch("/oauth/authorize/decide", {method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({id: c.id, csrf: c.csrf, allow: b.dataset.allow === "1"}), credentials: "same-origin"});
      const d = await r.json();
      if (!r.ok || !d.redirect) throw new Error(d.detail || "Something went wrong.");
      location.replace(d.redirect);
    } catch (e) {
      if (msg) msg.textContent = e.message; else alert(e.message);
      document.querySelectorAll("[data-allow]").forEach(x => x.disabled = false);
    }
  }));
})();
</script>"""

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex,nofollow"><title>{{TITLE}} - Syno Clips</title>
<link rel="icon" type="image/png" sizes="32x32" href="/brand/icon-32.png">
<style>
:root{--brand:#1463FF;--ink:#0B1020;--text:#18181B;--dim:#5A6278;--faint:#8E94A6;--line:#E6E9F0;--good:#0E8A55;--bad:#D3343F;
  --grad:linear-gradient(90deg,#12D0F5,#1E7BFF 55%,#3B2BFF);--grad-btn:linear-gradient(180deg,#3C8BFF 0%,#1463FF 52%,#0B4FE0 100%);
  --sh-3d-hi:inset 0 1px 0 rgba(255,255,255,.95),0 2px 4px rgba(16,24,48,.06),0 14px 28px -12px rgba(16,24,48,.18),0 40px 70px -30px rgba(16,40,120,.30);
  --e-out:cubic-bezier(.2,.8,.2,1);color-scheme:light}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;min-height:100dvh;display:flex;flex-direction:column;background:#F2F4F9;color:var(--text);font:15px/1.55 system-ui,"Segoe UI",Inter,sans-serif;-webkit-font-smoothing:antialiased}
h1,h2,p,ul{margin:0}
.top{display:flex;align-items:center;gap:9px;padding:18px 24px;text-decoration:none}
.top img{width:34px;height:34px;filter:drop-shadow(0 5px 8px rgba(20,99,255,.3))}
.wm{font:800 20px/1 system-ui,sans-serif;letter-spacing:-.02em;color:var(--ink)}
.wm b{background:var(--grad);-webkit-background-clip:text;background-clip:text;color:transparent}
main{flex:1;display:flex;align-items:flex-start;justify-content:center;padding:8px 16px 40px}
.card{width:100%;max-width:470px;background:linear-gradient(180deg,#fff,#FBFCFE);border:1px solid rgba(255,255,255,.9);border-radius:24px;padding:30px 30px 24px;
  box-shadow:var(--sh-3d-hi);animation:rise .45s var(--e-out) both;display:flex;flex-direction:column;gap:16px}
@keyframes rise{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}
.pair{display:flex;align-items:center;justify-content:center;gap:12px}
.pair .app{display:grid;place-items:center;width:44px;height:44px;border-radius:14px;background:var(--ink);color:#fff;font-weight:800;font-size:19px;box-shadow:0 8px 18px -10px rgba(11,16,32,.6)}
.pair .dots{width:42px;height:2px;background:repeating-linear-gradient(90deg,#BFC7D9 0 6px,transparent 6px 11px)}
.pair img{border-radius:12px}
.mark{display:grid;place-items:center;width:46px;height:46px;border-radius:14px;margin:0 auto;font-weight:800;font-size:22px}
.mark.warn{background:#FFF4E5;color:#B45309;box-shadow:inset 0 1px 0 #fff,0 2px 0 #F2DDBF}
h1{font-size:22px;line-height:1.3;text-align:center;color:var(--ink);overflow-wrap:anywhere}
.nm{color:var(--brand)}
.lead{text-align:center;color:var(--dim);overflow-wrap:anywhere}
.box{border-radius:16px;background:#F6F8FC;padding:14px 16px;box-shadow:inset 0 2px 4px rgba(16,24,48,.05)}
.box h2{font-size:12.5px;text-transform:uppercase;letter-spacing:.06em;color:var(--faint);margin-bottom:8px}
.box ul{list-style:none;padding:0;display:flex;flex-direction:column;gap:7px}
.box li{display:flex;gap:10px;font-size:14px;line-height:1.45}
.box li span{flex:none;display:grid;place-items:center;width:20px;height:20px;border-radius:50%;font-size:12px;font-weight:800;margin-top:1px}
li.yes span{background:#E7F7EE;color:var(--good)} li.no span{background:#FDEEEF;color:var(--bad)}
.small{font-size:12.5px;color:var(--faint);text-align:center;overflow-wrap:anywhere}
.row{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.btn{display:inline-flex;align-items:center;justify-content:center;height:48px;padding:0 18px;border-radius:999px;border:1px solid #E0E0E5;background:#fff;color:var(--text);
  font:600 15px/1 inherit;font-family:inherit;cursor:pointer;text-decoration:none;box-shadow:inset 0 1px 0 #fff,0 2px 0 #DCE1EB,0 4px 10px -6px rgba(16,24,48,.25);
  transition:transform .12s ease,box-shadow .12s ease}
.btn:active{transform:translateY(2px);box-shadow:inset 0 1px 0 #fff,0 0 0 #DCE1EB}
.btn.primary{background:var(--grad-btn);border-color:#0B4FE0;color:#fff;box-shadow:inset 0 1px 0 rgba(255,255,255,.4),inset 0 -2px 0 rgba(0,0,0,.12),0 3px 0 #0A3BB8,0 10px 20px -8px rgba(20,99,255,.6)}
.btn.primary:hover{transform:translateY(-1px)}
.btn.primary:active{transform:translateY(3px);box-shadow:inset 0 2px 4px rgba(0,0,0,.18),0 0 0 #0A3BB8}
.btn:disabled{opacity:.6;cursor:default}
.btn:focus-visible{outline:2px solid var(--brand);outline-offset:2px}
.msg{min-height:1.2em;text-align:center;font-size:13.5px;color:var(--dim)}
@media (max-width:520px){.card{padding:24px 18px 20px;border-radius:20px}h1{font-size:20px}.row{grid-template-columns:1fr}.row .primary{order:-1}}
@media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
</style></head>
<body><a class="top" href="/app" aria-label="Syno Clips"><img src="/brand/logo-mark.png" alt="" width="34" height="34"><span class="wm">Syno<b>Clips</b></span></a>
<main><div class="card">{{BODY}}</div></main></body></html>"""
