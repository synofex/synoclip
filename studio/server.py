"""Syno Clips web server. Run with:  python -m studio.server

The app:  /app  (opened on your own computer: there is no sign-in, everything belongs to one owner)
The app is the React build (frontend/dist); old /react/... links redirect to the plain address. The AI assistants'
door: /mcp takes only a Bearer token (studio/assistants.py), and the OAuth sign-in for it (/.well-known/*,
/oauth/register, /oauth/token, /oauth/revoke, /oauth/authorize) has its own checks (studio/oauth.py)."""
import hashlib
import hmac
import json
import os
import re
import shutil
import threading
import time
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

import sqlalchemy as sa
import uvicorn
from fastapi import Body, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

from . import admin as admins
from . import account, load
from . import (accounts, ai, alerts, auth, config, creators, credits, ctx, db, jobs, live, media, posting,
               profiles, render, safe, transcribe, usage)
from . import acctest, bili, hashtags, integrations, looks, profanity, reel, uploadlink

app = FastAPI(title="Syno Clips", docs_url=None, redoc_url=None, openapi_url=None)
from .setup_api import router as _setup; app.include_router(_setup)   # noqa: E402,E702 - the settings of this computer
WEB = config.ROOT / "web"
REACT = config.ROOT / "frontend" / "dist"
VIDEO_TYPES = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".ts", ".flv"}
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
       "font-src 'self' https://fonts.gstatic.com; img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; "
       "frame-src https://player.twitch.tv https://www.youtube-nocookie.com https://player.kick.com; "
       "frame-ancestors 'none'; base-uri 'self'; form-action 'self' https://accounts.google.com")


BOOT = f"{int(time.time()) % 100000:x}"     # part of every sync token, so pages reload their data after a restart


@app.on_event("startup")
async def _more_threads():
    import anyio.to_thread
    anyio.to_thread.current_default_thread_limiter().total_tokens = int(config.env("SYNOFEX_REQUEST_THREADS", "64"))


@app.on_event("startup")
def _startup():
    db.init()
    render.install_fonts()
    from . import housekeep
    housekeep.start()                                     # uploads cut short by a restart, leftover work folders
    jobs.start()                                          # videos are read in the background: the site answers at once
    from . import editor
    threading.Thread(target=editor.start, daemon=True, name="editor-start").start()   # projects cut short carry on
    jobs.when_loaded(live.start)                          # recordings are picked up once every video is read
    posting.start()
    if auth.needs_setup():
        print(f"First start: open {config.PUBLIC_URL}/setup on this computer to choose your email and password. "
              f"From another device or with Docker, the setup code is {auth.SETUP_CODE}", flush=True)


# Open without signing in: the Set up and Sign in pages and what they load, finished clips that the platforms fetch
# (/pub/), the upload page an AI assistant hands out (/upload, with its own token), the AI assistants' own sign-in
# (/.well-known/, /oauth/..., with their own checks) and the health check.
OPEN = ("/setup", "/login", "/api/auth/", "/pub/", "/upload", "/.well-known/", "/oauth/register", "/oauth/token",
        "/oauth/revoke", "/oauth/authorize", "/api/public", "/brand/", "/react-assets/", "/fonts/",
        "/manifest.webmanifest", "/healthz", "/favicon.ico", "/robots.txt")


def _from_this_computer(req) -> bool:
    """Did the request come from this computer itself (not through a proxy)?"""
    peer = req.client.host if req.client else ""
    return peer in ("127.0.0.1", "::1", "localhost") and not req.headers.get("x-forwarded-for")


# ================================================================ the gate: who is asking, and are they allowed
class Gate:
    """Runs before every request: finds the signed-in user, blocks what needs sign-in, blocks cross-site form
    posts, caps upload size and adds security headers."""

    def __init__(self, app):
        self.inner = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.inner(scope, receive, send)
        req = Request(scope)
        path, method = scope["path"], scope["method"]

        async def deny(status, msg, redirect=None):
            no_keep = {"Cache-Control": "private, no-store",      # never kept by a browser or CDN
                       "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",   # refusals carry the same
                       "Referrer-Policy": "strict-origin-when-cross-origin", "Content-Security-Policy": CSP}  # protection
            if config.HTTPS:
                no_keep["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
            resp = RedirectResponse(redirect, 303, headers=no_keep) if redirect else JSONResponse({"detail": msg}, status, headers=no_keep)
            await resp(scope, receive, send)

        # A script may show a personal API key instead of a browser's sign-in (studio/integrations.py). The key
        # says who is asking, so the checks that protect a browser's cookie (same site, own address) are not
        # needed; the key itself is refused on anything about sign-in, admin, server settings or the keys.
        key_user, bearer = None, req.headers.get("authorization", "")
        inner = scope.get("syno.as_user")
        if inner is not None:
            # A tool of the AI assistants' door (studio/assistants.py) running a website route in this process as
            # the person its token belongs to. Only that code can put this in a request: it never comes from outside.
            key_user = inner
        elif path == "/mcp":
            # The AI assistants' door: only a Bearer token says who is asking (an API key or an OAuth token from
            # studio/oauth.py), never a cookie, so no Origin check is needed. Refusals carry WWW-Authenticate.
            from . import assistants
            if method == "OPTIONS":
                return await assistants.preflight()(scope, receive, send)
            got = await run_in_threadpool(assistants.who, bearer, _ip(req))
            if isinstance(got, Response):
                return await got(scope, receive, send)
            key_user = got[0]
            scope.setdefault("state", {})["mcp"] = got[1]
        elif bearer[:7].lower() == "bearer " and bearer[7:].strip().startswith(uploadlink.PREFIX):
            # An upload link an AI assistant handed out (studio/uploadlink.py): it may start an upload and send its
            # pieces for one account for an hour, and nothing else. It says who is asking, like a key does.
            held = uploadlink.check(bearer[7:].strip(), method, path)
            key_user = await run_in_threadpool(auth.get_user, held["u"]) if held else None
            if not key_user or key_user.disabled:
                return await deny(401, "This upload link has expired or is not valid. Ask your assistant for a new one.")
            scope.setdefault("state", {})["upload_link"] = held
        elif bearer[:7].lower() == "bearer " and bearer[7:].strip().startswith(integrations.KEY_PREFIX):
            try:
                key_user = await run_in_threadpool(integrations.authenticate, path, bearer[7:].strip(), _ip(req))
            except integrations.Refused as e:
                return await deny(e.status, str(e))

        if method not in ("GET", "HEAD", "OPTIONS"):
            # Only the upload may be big. Everything else is a small form, and is cut off at 256 KB whatever its
            # headers claim, so nobody can fill the server's memory by posting junk (signed in or not).
            piece = method == "PUT" and path.startswith("/api/upload/")
            asset = method == "POST" and _EDIT_ASSET.fullmatch(path)       # a video editor project's logo or music
            cap = ((min(config.MAX_UPLOAD_MB, config.UPLOAD_PART_MB) if piece else config.MAX_UPLOAD_MB) + 8) * 1024 * 1024 \
                if path == "/api/upload" or piece else (_EDIT_ASSET_MB + 1) * 1024 * 1024 if asset else 256 * 1024
            if method == "POST" and path.startswith("/api/setup/sfx/") and path != "/api/setup/sfx/make":
                cap = 9 * 1024 * 1024          # one sound effect file (studio/sfx.py checks it is under 8 MB)
            if method == "POST" and path.startswith("/api/setup/music/") and path != "/api/setup/music/make":
                cap = 51 * 1024 * 1024         # one music track (studio/music.py checks it is under 50 MB)
            if method == "POST" and path == "/api/schedule/content":
                cap = 9 * 1024 * 1024          # one photo up to 8 MB and its caption
            try:
                if int(req.headers.get("content-length") or 0) > cap:
                    return await deny(413, f"That file is too big. The limit is {config.MAX_UPLOAD_MB} MB." if path == "/api/upload"
                                      else f"That file is too big. The limit is {_EDIT_ASSET_MB} MB." if asset else "That request is too large.")
            except ValueError:
                return await deny(400, "Bad request.")
            seen, inner_receive = 0, receive

            async def receive():
                nonlocal seen
                m = await inner_receive()
                if m["type"] == "http.request":
                    seen += len(m.get("body", b""))
                    if seen > cap:
                        raise HTTPException(413, "That request is too large.")
                return m

            # A change made by a browser must say it comes from our own pages: the Origin header, or (for the rare
            # browser that leaves Origin out) a Referer from this site. Without either it is refused, so another
            # website cannot make a signed-in browser change anything. Scripts with an API key, and Stripe telling
            # us about a payment, are not browsers and are exempt.
            if not key_user and not path.startswith(SERVER_TO_SERVER) and path not in OAUTH_APPS and not _from_own_site(req):
                return await deny(403, "Cross-site requests are not allowed.")

        server_wide = _server_wide(path)          # the AI, speech and app settings of this whole server
        if key_user:
            user = key_user
        else:
            # There is no sign-in: Syno Clips runs on your own computer and whoever opens the page is the owner.
            # Because nothing else stands in the way, the page must have been asked for by its real address (a
            # number, "localhost", or the address in settings), so another website cannot reach it through a
            # made-up name that points at this machine.
            if not _own_address(req.headers.get("host", "")):
                return await deny(403, "Open Syno Clips by its own address.")
            if path in ("/signup", "/reset", "/verify"):       # old addresses: there is only the one sign-in page now
                return await deny(303, "", redirect="/login")
            is_open = path.startswith(OPEN)
            if await run_in_threadpool(auth.needs_setup):
                # nobody has chosen the email and password yet: only the Set up page
                user = None
                if path in ("/", "/login") or path.startswith("/app"):
                    return await deny(303, "", redirect="/setup")
                if not is_open:
                    return await deny(401, "Set up Syno Clips first: open /setup on this computer.")
            else:
                cookie = req.cookies.get(auth.COOKIE, "")
                user = auth._sess.get(auth._h(cookie)) if cookie else None      # remembered: no database, no thread hop
                user = user[1] if user and time.time() - user[0] < auth.SESS_FOR else (
                    await run_in_threadpool(auth.user_for, cookie) if cookie else None)
                if path == "/setup":
                    return await deny(303, "", redirect="/app" if user else "/login")
                if user and path in ("/", "/login"):
                    return await deny(303, "", redirect="/app")
                if not user and not is_open:
                    if path == "/" or path == "/app" or path.startswith("/app/"):
                        return await deny(303, "", redirect="/login" + ("" if path in ("/", "/app") else "?next=" + quote(path)))
                    return await deny(401, "Please sign in.")
        if path == "/admin" or path.startswith(("/admin/", "/api/admin/")):
            return await deny(404, "Not Found")         # there is no admin console: everything is in Settings
        if server_wide and not key_user and method not in ("GET", "HEAD"):
            # the whole server's settings (the AI, speech-to-text, connected apps): every change must name our own
            # page as its Origin
            origin = (req.headers.get("origin") or "").rstrip("/")
            if not origin or (urlparse(origin).netloc != req.headers.get("host") and origin != config.PUBLIC_URL):
                return await deny(403, "Cross-site requests are not allowed.")
        scope.setdefault("state", {})["user"] = user
        wall = _rate_wall(user, path, method, req)                  # every request, on top of the per-action limits
        if wall:
            no_keep = {"Retry-After": str(wall), "Cache-Control": "private, no-store"}
            return await JSONResponse({"detail": "Too many requests at once. Wait a moment and try again."}, 429,
                                      headers=no_keep)(scope, receive, send)
        if user and path == "/api/upload" and method == "POST":     # one-piece uploads: refused before the file arrives
            # decided before a single byte of the file is accepted: verified, has a free slot, has disk space
            def allowed():
                with ctx.as_user(user.id):
                    _need_verified(); _job_slots(); _quota(); _credits()         # noqa: E702
            try:
                await run_in_threadpool(allowed)
            except HTTPException as e:
                return await deny(e.status_code, e.detail)
        if user and path.startswith("/api/") and not auth.seen_recently(user.id):
            await run_in_threadpool(auth.touch, user.id)

        unchanged = False

        async def send_with_headers(message):
            nonlocal unchanged
            if unchanged:                       # the browser's copy is current: send no body at all
                if message["type"] == "http.response.body" and not message.get("more_body"):
                    await send({"type": "http.response.body", "body": b""})
                return
            if message["type"] == "http.response.start":
                h = message.setdefault("headers", [])
                if method == "GET" and message.get("status") == 200:
                    tag = next((v.decode("latin-1") for k, v in h if k.lower() == b"etag"), "")
                    have = req.headers.get("if-none-match", "")
                    if tag and have and tag.removeprefix("W/") in [x.strip().removeprefix("W/") for x in have.split(",")]:
                        unchanged = True
                        message["status"] = 304
                        h[:] = [(k, v) for k, v in h if k.lower() not in (b"content-length", b"content-type", b"content-encoding")]
                h += [(b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"DENY"),
                      (b"referrer-policy", b"strict-origin-when-cross-origin"), (b"content-security-policy", CSP.encode()),
                      (b"permissions-policy", b"camera=(), microphone=(), geolocation=()")]
                if config.HTTPS:
                    h.append((b"strict-transport-security", b"max-age=31536000; includeSubDomains"))
                if path.startswith("/api/"):
                    h.append((b"cache-control", b"no-store"))
                elif message.get("status", 200) >= 300 and not any(k.lower() == b"cache-control" for k, _ in h):
                    # redirects and errors are never kept by a CDN: a "not found" for a clip that is still being
                    # made, or a sign-in redirect, must not be shown to anyone later
                    h.append((b"cache-control", b"private, no-store"))
                if path.startswith(("/app", "/admin", "/verify", "/api/", "/auth/", "/reset", "/media/")):
                    h.append((b"x-robots-tag", b"noindex, nofollow"))
            await send(message)

        token = ctx._uid.set(user.id if user else None)
        try:
            if user and path == "/api/sync" and method == "GET":
                # By far the most common request. When nothing of this user's changed it is answered right here:
                # no worker thread, no database, no disk. Anything else falls through to the normal route.
                quick = _sync_unchanged(req.query_params.get("v", ""))
                if quick is not None:
                    return await JSONResponse(quick)(scope, receive, send_with_headers)
            await self.inner(scope, receive, send_with_headers)
        finally:
            ctx._uid.reset(token)


app.add_middleware(Gate)
app.include_router(integrations.router)      # API keys, webhooks and cloud speech-to-text
app.include_router(uploadlink.router)        # the upload page and link-started uploads for AI assistants
from . import assistants, oauth  # noqa: E402
app.include_router(oauth.router)             # sign-in for AI assistants (OAuth 2.1)
app.include_router(assistants.router)        # the MCP server at /mcp for Claude, ChatGPT, Claude Code and Codex


class Compress:
    """gzip for text responses. Videos and images are already compressed and need byte ranges, so they pass through."""
    def __init__(self, app):
        from starlette.middleware.gzip import GZipMiddleware
        self.plain, self.gzip = app, GZipMiddleware(app, minimum_size=800, compresslevel=6)

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "") if scope["type"] == "http" else ""
        media = path.startswith(("/media/", "/api/upload")) or path.endswith((".mp4", ".jpg", ".png", ".webp", ".ico"))
        await (self.plain if scope["type"] != "http" or media else self.gzip)(scope, receive, send)


app.add_middleware(Compress)


# Cloudflare's published address ranges (cloudflare.com/ips). SYNOFEX_CDN_RANGES replaces them if they ever change.
_CDN_RANGES = None


def _from_cdn(addr: str) -> bool:
    global _CDN_RANGES
    import ipaddress
    if _CDN_RANGES is None:
        ranges = config.env("SYNOFEX_CDN_RANGES") or (
            "173.245.48.0/20 103.21.244.0/22 103.22.200.0/22 103.31.4.0/22 141.101.64.0/18 108.162.192.0/18 "
            "190.93.240.0/20 188.114.96.0/20 197.234.240.0/22 198.41.128.0/17 162.158.0.0/15 104.16.0.0/13 "
            "104.24.0.0/14 172.64.0.0/13 131.0.72.0/22 2400:cb00::/32 2606:4700::/32 2803:f800::/32 2405:b500::/32 "
            "2405:8100::/32 2a06:98c0::/29 2c0f:f248::/32")
        _CDN_RANGES = [ipaddress.ip_network(r) for r in ranges.replace(",", " ").split()]
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return any(ip in n for n in _CDN_RANGES)


def _ip(request: Request) -> str:
    """The visitor's address, used for rate limits. The connection's own address, or the one the proxy in front
    reports (SYNOFEX_TRUST_PROXY). If that connection comes from the CDN, the CDN's header names the real visitor
    (SYNOFEX_CLIENT_IP_HEADER). The header is believed only when the CDN really sent the request, so nobody can
    pick their own address by sending it themselves."""
    fwd = request.headers.get("x-forwarded-for", "")
    peer = (fwd.split(",")[0].strip() if fwd and config.env("SYNOFEX_TRUST_PROXY") else "") or (request.client.host if request.client else "")
    named = config.env("SYNOFEX_CLIENT_IP_HEADER")
    if named and request.headers.get(named) and _from_cdn(peer):
        return request.headers[named].split(",")[0].strip()[:64]
    return peer


# Not browsers: the public website's visit counter (no session involved).
SERVER_TO_SERVER = ("/api/public/",)
# Sign-in for AI assistants (studio/oauth.py): called by the assistant's own servers or desktop apps, not by a signed-in
# browser, so there is no cookie to protect and no Origin to check. (The consent page's own Allow and Deny are checked.)
OAUTH_APPS = ("/oauth/register", "/oauth/token", "/oauth/revoke")
# Routes outside /admin where the owner changes the whole server's settings (the AI, speech-to-text, connected apps).
SERVER_WIDE = ("/api/ai", "/api/stt", "/api/apps", "/api/setup")


def _server_wide(path: str) -> bool:
    return any(path == p or path.startswith(p + "/") for p in SERVER_WIDE)


def _same_site(url: str, host: str) -> bool:
    """Is this Origin (or Referer) our own site: the address the browser used, or the one in settings?"""
    try:
        u = urlparse(url)
    except ValueError:
        return False
    if not u.scheme or not u.netloc:
        return False
    return u.netloc == host or f"{u.scheme}://{u.netloc}" == config.PUBLIC_URL.rstrip("/")


def _from_own_site(req: Request) -> bool:
    """Does a change come from one of our own pages? The Origin header must match; when a browser sent none,
    the Referer must be one of our pages instead. Neither, and it is refused."""
    host = req.headers.get("host", "")
    origin = req.headers.get("origin")
    if origin:
        return _same_site(origin.rstrip("/"), host)
    ref = req.headers.get("referer")
    return bool(ref) and _same_site(ref, host)


def _own_address(host: str) -> bool:
    """Is this the address Syno Clips is really reached by? A number (127.0.0.1, 192.168.1.20), "localhost", or the
    host in SYNOFEX_PUBLIC_URL."""
    import ipaddress
    name = host.strip().lower()
    name = name[1:name.index("]")] if name.startswith("[") and "]" in name else name.rsplit(":", 1)[0] if ":" in name else name
    if name in ("localhost", urlparse(config.PUBLIC_URL).hostname or "") or name.endswith(".localhost"):
        return True
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


def _me(request: Request):
    return request.state.user


def _admin(request: Request):
    """The signed-in admin, read from the database for this very request. Anyone else gets "not found"."""
    u = getattr(request.state, "user", None)
    if not u or not u.is_admin or u.disabled:
        raise HTTPException(404)
    return u


def _need_verified():
    if not auth.is_verified(ctx.uid()):
        raise HTTPException(403, "Confirm your email first. We sent you a link when you signed up; you can send a new one from the banner at the top.")


# ================================================================ pages
@app.get("/robots.txt")
def robots():
    """Syno Clips is a tool on your own computer, not a website: nothing here is for search engines."""
    return Response("User-agent: *\nDisallow: /\n", media_type="text/plain; charset=utf-8",
                    headers={"Cache-Control": "public, max-age=86400"})


@app.get("/app")
@app.get("/app/{rest:path}")
def app_page(rest: str = ""):
    """Every app address (/app/videos, /app/creators/<id>/setup ...) is the same page; it shows the right view."""
    return _react_page()


def _react_page():
    """The built React entry point. The preview is private and revalidated; its hashed files are immutable."""
    page = REACT / "index.html"
    if not page.is_file():
        return HTMLResponse(
            "<h1>The app is not built yet</h1><p>Run <code>npm ci</code> and <code>npm run build</code> in the <code>frontend</code> folder, then reload.</p>",
            status_code=503, headers={"Cache-Control": "private, no-store"})
    return FileResponse(page, headers={"Cache-Control": "private, no-cache"})


@app.get("/react")
@app.get("/react/{rest:path}")
def react_old_link(request: Request, rest: str = ""):
    """Bookmarks from when the app ran under /react: the same page at its plain address."""
    query = request.url.query
    return RedirectResponse("/" + rest.lstrip("/") + ("?" + query if query else ""), status_code=308,
                            headers={"Cache-Control": "private, no-store"})


@app.get("/react-assets/{name:path}")
def react_asset(name: str):
    """Vite's fingerprinted production files, separate from the legacy /assets names."""
    root = REACT.resolve()
    f = (REACT / name).resolve()
    if not f.is_relative_to(root) or not f.is_file():
        raise HTTPException(404)
    return FileResponse(f, headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.get("/healthz")
def healthz():
    with db.engine.connect() as c:
        c.execute(sa.text("select 1"))
    return {"ok": True}


@app.get("/brand/{name}")
def brand(name: str):
    if not re.fullmatch(r"[\w\-]+\.(svg|png|ico|webp|jpg|mp4)", name) or not (WEB / "brand" / name).is_file():
        raise HTTPException(404)
    return FileResponse(WEB / "brand" / name, headers={"Cache-Control": "public, max-age=604800, stale-while-revalidate=86400"})


@app.get("/manifest.webmanifest")
def web_manifest():
    """Lets a phone or computer add Syno Clips to its home screen and open it in its own window, like an app."""
    icon = lambda n: {"src": f"/brand/icon-{n}.png", "sizes": f"{n}x{n}", "type": "image/png", "purpose": "any maskable"}   # noqa: E731
    return JSONResponse({"name": "Syno Clips", "short_name": "Syno Clips", "description": "Turn live streams into viral clips.",
                         "start_url": "/app", "scope": "/", "display": "standalone", "orientation": "portrait-primary",
                         "background_color": "#F2F4F9", "theme_color": "#1463FF", "icons": [icon(192), icon(512)]},
                        media_type="application/manifest+json", headers={"Cache-Control": "public, max-age=86400"})


@app.get("/fonts/{name}")
def caption_font(name: str):
    """The caption fonts themselves, so the editor's preview is drawn with the very font the finished clip uses."""
    f = Path(render.__file__).resolve().parent / "fonts" / name
    if not re.fullmatch(r"[\w\-]+\.ttf", name) or name not in render.FONT_FILES.values() or not f.is_file():
        raise HTTPException(404)
    return FileResponse(f, media_type="font/ttf", headers={"Cache-Control": "public, max-age=2592000, immutable"})


@app.get("/favicon.ico")
def favicon():
    return RedirectResponse("/brand/favicon.svg", 308)


# ================================================================ who is using the app (always the one owner)


@app.get("/api/auth/me")
def me(request: Request):
    return {"user": auth.public(_me(request)) if _me(request) else None, "needs_setup": auth.needs_setup()}


@app.get("/setup")
@app.get("/login")
def sign_in_page():
    """The Set up page (the first time) and the Sign in page: both are the React app."""
    return _react_page()


@app.get("/api/auth/setup")
def setup_info(request: Request):
    """Whether the email and password still need choosing, and whether this browser may do it without the code."""
    return {"needs_setup": auth.needs_setup(), "needs_code": not _from_this_computer(request)}


@app.post("/api/auth/setup")
def setup(request: Request, body: dict = Body(...)):
    """The first time: the owner's email and password. Allowed from this computer itself, or with the setup code
    the server printed when it started. Signs this browser in."""
    try:
        auth.throttle("setup:" + _ip(request), 10, 600)
    except auth.AuthError as e:
        raise HTTPException(429, str(e))
    if not _from_this_computer(request) and not hmac.compare_digest(str(body.get("code") or "").strip().lower(), auth.SETUP_CODE):
        raise HTTPException(403, "Enter the setup code the server printed when it started (on its screen, or with "
                                 "docker compose logs app).")
    try:
        owner = auth.setup_owner(body.get("email"), str(body.get("password") or ""), str(body.get("name") or ""))
    except auth.AuthError as e:
        raise HTTPException(400, str(e))
    resp = JSONResponse({"user": auth.public(owner)})
    resp.set_cookie(**auth.cookie_args(auth.start_session(owner.id, _ip(request), request.headers.get("user-agent", ""))))
    return resp


@app.post("/api/auth/login")
def login(request: Request, body: dict = Body(...)):
    """Sign in on any device with the owner's email and password."""
    email = str(body.get("email") or "")[:254]
    # Only wrong passwords count against an account, and only from the address they came from: a stranger typing
    # the owner's email over and over locks out themselves, never the real owner signing in from elsewhere.
    fails = f"login-fail:{email.strip().lower()}:{_ip(request)}"
    try:
        auth.throttle("login-ip:" + _ip(request), 30, 600)
        auth.throttle(fails, 8, 600, count=False)
    except auth.AuthError as e:
        raise HTTPException(400, str(e))
    try:
        user = auth.login(email, str(body.get("password") or ""))
    except auth.AuthError as e:
        auth.note_attempt(fails)
        raise HTTPException(400, str(e))
    resp = JSONResponse({"user": auth.public(user)})
    resp.set_cookie(**auth.cookie_args(auth.start_session(user.id, _ip(request), request.headers.get("user-agent", ""))))
    return resp


@app.post("/api/auth/logout")
def logout(request: Request):
    auth.end_session(request.cookies.get(auth.COOKIE, ""))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.COOKIE, path="/")
    return resp


@app.post("/api/auth/password")
def change_password(request: Request, body: dict = Body(...)):
    """A new password (the current one is asked for). Other devices are signed out."""
    me_ = _me(request)
    if not me_:
        raise HTTPException(401, "Please sign in.")
    try:
        auth.throttle("pw:" + me_.id, 6, 600)
        auth.change_password(me_.id, str(body.get("current", "")), str(body.get("new", "")),
                             keep_token=request.cookies.get(auth.COOKIE, ""))
    except auth.AuthError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


# ================================================================ app status
def _plan_brief(uid):
    from . import plans
    return plans.brief(uid)


@app.get("/api/status")
def status(request: Request):
    from . import notices, updates
    me_ = _me(request)
    return {"user": auth.public(me_), "update": updates.latest() if me_.is_admin else None, "accounts": config.ACCOUNTS, "links": {"repo": config.REPO_URL, "follow": config.FOLLOW_URL}, "ai": usage.brief(), "unread": notices.unread(),
            "plan": _plan_brief(me_.id), "tour": not accounts.settings()["tour_done"],
            "youtube": accounts.youtube_ready(me_.id), "connect": {p: accounts.can_connect(p, me_.id) for p in accounts.PLATFORM_NAMES}, "max_upload_mb": config.MAX_UPLOAD_MB, "upload_part_mb": config.UPLOAD_PART_MB, "max_batch": _batch_cap(me_),
            "styles": looks.labels(), "layouts": render.LAYOUTS}


# ================================================================ videos
def _job_or_404(jid: str):
    job = jobs.get(jid) if re.fullmatch(r"[\w\-]{8,60}", jid) else None
    if not job:
        raise HTTPException(404, "No such video")
    return job


def _batch_cap(u) -> int:
    if not (config.ACCOUNTS and u and not u.is_admin):
        return config.MAX_ACTIVE_JOBS_PER_USER
    from . import plans
    return min(config.MAX_ACTIVE_JOBS_PER_USER, int(plans.limits_for(u.id)["max_active"]))


def _job_slots():
    """May this account send one more video now? Its plan sets how many at once and how many a day."""
    cap, daily, monthly = config.MAX_ACTIVE_JOBS_PER_USER, None, None
    me_ = auth.get_user(ctx.uid())
    if config.ACCOUNTS and me_ and not me_.is_admin:
        from . import plans
        lim = plans.limits_for(me_.id)
        cap, daily = min(cap, int(lim["max_active"])), int(lim["daily_videos"])
        monthly = int(lim["monthly_videos"]) if lim.get("monthly_videos") else None
    if jobs.busy_count() >= cap:
        raise HTTPException(429, f"You already have {cap} video{'s' if cap != 1 else ''} in progress. "
                                 "Wait for one to finish.")
    if daily and jobs.made_today() >= daily:
        raise HTTPException(429, f"The limit is {daily} videos a day, and you have used them. Try again tomorrow.")
    if monthly and jobs.made_month() >= monthly:
        raise HTTPException(429, f"The limit is {monthly} videos a month, and you have used them. Some free up as videos pass 30 days old.")


_create_lock = threading.Lock()      # "do I have a free slot?" and "take it" happen together, so bursts cannot slip past the limit
_lookups = threading.BoundedSemaphore(8)   # link and channel previews running at once, whole server
_disk: dict = {}


def _room(uid: str) -> float:
    """How many bytes this account may keep: its plan's storage (1 GB on Free), never more than the server's limit."""
    try:
        from . import plans
        u = auth.get_user(uid)
        if u is not None and not u.is_admin:
            gb = plans.limits_for(uid).get("storage_gb")
            if gb:
                return min(float(gb) * 1e9, config.MAX_USER_GB * 1e9)      # the server's own limit is never passed
    except Exception:  # noqa: BLE001
        pass
    return config.MAX_USER_GB * 1e9


def _full_msg(uid: str) -> str:
    return "Your storage is full. Delete some older videos to make room."


def _quota():
    """Each account has a fixed amount of disk space: its plan's. Measured at most once a minute."""
    if load.disk_full():
        raise HTTPException(503, "Syno Clips is out of space for new videos for the moment. Please try again shortly.")
    uid = ctx.uid()
    got = _disk.get(uid)
    if not got or time.time() - got[0] > 60:
        total = 0
        for root, _dirs, files in os.walk(config.user_dir(uid)):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(root, f))
                except OSError:
                    pass
        got = _disk[uid] = (time.time(), total)
    if got[1] + _uploading(uid) > _room(uid):          # uploads under way take room too
        raise HTTPException(507, _full_msg(uid))


def _credits():
    """Nothing is charged, so nothing is refused here (studio/credits.py)."""
    msg = credits.short()
    if msg:
        raise HTTPException(402, msg)


def _rerender_needs_ai(job: dict, clip: dict, body: dict) -> bool:
    """A re-make asks the AI only when the captions have to be tidied again: a new start or end."""
    if not ai.ready():
        return False
    try:
        s = round(float(body.get("start", clip["start"])), 2)
        e = round(float(body.get("end", clip["end"])), 2)
    except (TypeError, ValueError):
        return False
    return clip.get("fixed_for") != [s, e, "en2"] or not jobs.clip_more(job, clip).get("fixed_words")


def _throttle(key, limit, window, msg="Too many requests at once. Wait a moment."):
    try:
        auth.throttle(key, limit, window)
    except auth.AuthError:
        raise HTTPException(429, msg)


# How often one person may ask for the things a page polls or plays (studio/ratelimit.py). Generous: a page that
# works normally never comes near them; a script hammering the server does.
RATES = {"editor": (240, 60), "editor_status": (240, 60), "clip_editor": (120, 60), "dub_quote": (60, 60),
         "media": (900, 60), "jobs": (120, 60), "views": (60, 60)}
RATE_SCALE = max(0.0, float(config.env("SYNOFEX_RATE_SCALE", "1") or 0))     # 2 doubles every limit; 0 switches them off


# The wall in front of everything (Gate): one person, or one address when nobody is signed in, may make this many
# requests a minute in all, and this many changes. Far above what the app's own pages ever do (the page polls
# /api/sync every few seconds); a script hammering the server meets it. Admins get three times as much. Upload pieces,
# payment messages from Stripe and the files a page loads (pictures, fonts, clips) are not counted here; clips and
# media have their own limit ("media" above).
WALL_ALL, WALL_CHANGES, WALL_ANON = 600, 120, 300
_WALL_SKIP = ("/assets/", "/react-assets/", "/fonts/", "/brand/", "/media/", "/favicon", "/manifest.webmanifest", "/sw.js")


def _rate_wall(user, path: str, method: str, req) -> int:
    """0 when this request may go ahead, otherwise the seconds to wait. Never raises: a limiter fault lets it through."""
    try:
        from . import ratelimit
        if not RATE_SCALE or path.startswith(_WALL_SKIP) or path.startswith(SERVER_TO_SERVER) \
                or (method == "PUT" and path.startswith("/api/upload/")):
            return 0
        boost = 3 if user and getattr(user, "is_admin", False) else 1
        n = lambda x: max(1, int(x * RATE_SCALE * boost))          # noqa: E731
        if user:
            who = "u:" + user.id
            if not ratelimit.allow("wall:" + who, n(WALL_ALL), 60):
                return 30
            if method not in ("GET", "HEAD", "OPTIONS") and not ratelimit.allow("wall-chg:" + who, n(WALL_CHANGES), 60):
                return 30
            return 0
        return 0 if ratelimit.allow("wall:ip:" + _ip(req), n(WALL_ANON), 60) else 30
    except Exception:  # noqa: BLE001
        return 0


def _rate(what: str, msg: str = "Too many requests at once. Wait a moment."):
    from . import ratelimit
    limit, window = RATES[what]
    if not RATE_SCALE:
        return
    if not ratelimit.allow(f"{what}:{ctx.uid()}", max(1, int(limit * RATE_SCALE)), window):
        raise HTTPException(429, msg, headers={"Retry-After": str(int(window))})


def _expand(url: str) -> str:
    """A pasted link in the form it is saved in (a Bilibili short link opened to the Bilibili page it leads to)."""
    try:
        return media.expand_link(url)
    except ValueError as e:
        raise HTTPException(400, str(e))


def _lookup(fn, *a):
    """Run a preview lookup, unless the server is already doing as many as it should."""
    if not _lookups.acquire(blocking=False):
        raise HTTPException(429, "Lots of people are looking things up right now. Try again in a few seconds.")
    try:
        return fn(*a)
    finally:
        _lookups.release()


def _creator_rows():
    out = []
    for c in creators.all_creators():
        if profiles.needs_refresh(c):
            profiles.refresh(c["id"])
        s = live.active_for(c["id"])
        rec = None
        if s:     # what the studio's live screen can show while recording, even before the live check catches up
            src = s.job["source"].get("url") or ""
            rec = {"platform": creators.platform_key(src), "embed": s.job.get("embed") or "", "channel": src,
                   "title": s.job.get("title") or ""}
        out.append({**c, "live_job": s.job["id"] if s else None, "live_rec": rec, "log": creators.read_log(c["id"], 30)})
    return out


def _sync_token() -> str:
    return f"{BOOT}.{ctx.version()}.{jobs.queue_epoch() if jobs.busy_count() else 0}"


def _sync_unchanged(v: str):
    """{"v": token} if the page is up to date and this user's creators are already in memory, else None."""
    mine = creators._mem.get(ctx.uid())
    if mine is None or not v or v != _sync_token():
        return None
    for c in list(mine.values()):                      # still keep live status fresh while the page is open
        if profiles.needs_refresh(c):
            profiles.refresh(c["id"])
    return {"v": v}


@app.get("/api/sync")
def sync(v: str = "", n: int = 0):
    """What the page asks every couple of seconds. It sends the token it got last time; when nothing of this
    user's has changed, the answer is just that token: no files read, nothing built. `n`: how many of the newest
    videos to send (SYNC_JOBS unless the page pressed "Load more"); `jobs_more` says how many older ones there are."""
    token = _sync_token()
    if v == token:
        return _sync_unchanged(v) or {"v": token}
    from . import notices
    shown, more = _recent_jobs(n)
    from . import plans
    return {"v": token, "feats": plans.feats_for(ctx.uid()), "jobs": [jobs.public(j) for j in shown], "jobs_more": more, "creators": _creator_rows(),
            "accounts": accounts.list_accounts(), "ai": usage.brief(), "unread": notices.unread()}


SYNC_JOBS = max(10, int(config.env("SYNOFEX_SYNC_JOBS", "50") or 50))


def _recent_jobs(n: int = 0):
    """(the newest `n` videos (SYNC_JOBS by default, at most 5000) plus any older one still being worked on, how
    many older ones were left out)."""
    n = max(SYNC_JOBS, min(5000, int(n or 0)))
    rows = jobs.list_jobs()
    shown = rows[:n] + [j for j in rows[n:] if jobs.busy(j)]
    return shown, len(rows) - len(shown)


@app.get("/api/jobs")
def list_jobs(limit: int = 0, before: float = None):
    """This person's videos, newest first. `limit` (at most 200) and `before` (a video's "created") page through
    them; with neither, all of them (as before)."""
    if limit or before is not None:
        _rate("jobs")
        limit = max(1, min(200, int(limit or 50)))
        rows = jobs.list_jobs(limit=limit + 1, before=before)
        return {"jobs": [jobs.public(j) for j in rows[:limit]], "more": len(rows) > limit}
    return [jobs.public(j) for j in jobs.list_jobs()]


@app.get("/api/jobs/{jid}")
def get_job(jid: str):
    return jobs.public(_job_or_404(jid))


@app.get("/api/preview")
def link_preview(request: Request, url: str = ""):
    url = url.strip()[:500]
    if not media.site_allowed(url):
        raise HTTPException(400, "Paste a full link to a YouTube, Twitch, Kick or Bilibili video.")
    try:
        auth.throttle(f"preview:{_me(request).id}", 12, 60)
    except auth.AuthError:
        raise HTTPException(429, "Too many links at once. Wait a moment.")
    try:
        return _lookup(media.preview, url)
    except media.YouTubeBlocked as e:
        raise HTTPException(503, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(422, "Couldn't open that video. Check the link is public and complete.")


@app.post("/api/jobs")
def create_from_link(body: dict = Body(...)):
    _need_verified()
    _quota()
    _credits()
    _throttle("newjob:" + ctx.uid(), 30, 600)
    url = str(body.get("url", "")).strip()[:500]
    if not media.site_allowed(url):
        raise HTTPException(400, "Paste a full link to a YouTube, Twitch, Kick or Bilibili video.")
    url = _expand(url)
    try:
        media.check_youtube(url)          # YouTube is refusing us right now: say so, rather than queue a job that fails
    except media.YouTubeBlocked as e:
        raise HTTPException(503, str(e))
    creator = str(body.get("creator") or "") or None
    if creator and not creators.get(creator):
        raise HTTPException(404, "No such creator")
    try:
        with _create_lock:
            _job_slots()
            job = jobs.create({"type": "url", "url": url, "name": url}, body.get("options") or {}, enqueue=False, creator=creator,
                              webcam=body.get("webcam"))     # a webcam box marked on the setup page, if any
    except jobs.DuplicateVideo as e:
        raise HTTPException(409, str(e))
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e) if isinstance(e, ValueError) else "Those options aren't valid.")
    seen = media._PREVIEWS.get(url)  # already looked up while the user was typing: show it straight away
    if seen:
        job.update(title=seen["title"], uploader=seen["uploader"], duration=seen["duration"])
        if media.save_thumb(jobs.job_dir(job["id"]), url=url):
            job["thumb"] = True
    jobs.enqueue(job)
    return jobs.public(job)


# ---------------------------------------------------------------- the setup page shown before a video is made
@app.get("/api/recipe")
def get_recipe(creator: str = ""):
    """The choices the setup page opens with: the person's remembered ones, or a studio's saved settings."""
    from . import recipe
    if creator and not creators.get(creator):
        raise HTTPException(404, "No such creator")
    return recipe.view(creator or None)


@app.put("/api/recipe")
def save_recipe(body: dict = Body(...)):
    """"Remember these settings": the choices the next video starts with."""
    from . import recipe
    _throttle("recipe:" + ctx.uid(), 60, 600)
    try:
        recipe.save(body.get("options"), body.get("edit") if isinstance(body.get("edit"), dict) else None)
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e) if isinstance(e, ValueError) else "Those options aren't valid.")
    return recipe.view()


@app.post("/api/quote")
def setup_quote(body: dict = Body(...)):
    """What these videos would use with these choices, before anything is started. Starts nothing, charges nothing."""
    from . import recipe
    _throttle("quote:" + ctx.uid(), 240, 60)
    try:
        return recipe.quote(body.get("items"), body.get("options") or {}, str(body.get("creator") or "") or None)
    except LookupError:
        raise HTTPException(404, "No such creator")
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e) if isinstance(e, ValueError) else "Those options aren't valid.")


def _webcam_field(v):
    """The webcam box sent with a new video ({"cam", "game"} or the same as JSON text), made safe (jobs.clean_webcam),
    or a plain 400. None when there is none."""
    if isinstance(v, str):
        if not v.strip():
            return None
        try:
            v = json.loads(v)
        except ValueError:
            raise HTTPException(400, "The webcam box isn't valid.")
    try:
        return jobs.clean_webcam(v)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/upload")
def create_from_file(file: UploadFile = File(...), options: str = Form("{}"), creator: str = Form(""), webcam: str = Form("")):
    _need_verified()
    _job_slots()
    _credits()
    cam = _webcam_field(webcam)                  # a webcam box marked on the setup page: refused before the file is read
    name = re.sub(r"[^\w.\- ]", "_", Path(file.filename or "video.mp4").name)[:120]
    ext = Path(name).suffix.lower()
    if ext not in VIDEO_TYPES:
        raise HTTPException(400, "Upload a video file (mp4, mov, mkv or webm).")
    if creator and not creators.get(creator):
        raise HTTPException(404, "No such creator")
    try:
        opts = json.loads(options)
        opts = opts if isinstance(opts, dict) else {}
    except ValueError:
        opts = {}
    updir = config.TMP_DIR / "uploads"
    updir.mkdir(exist_ok=True)
    tmp = updir / f"{os.urandom(8).hex()}{ext}"
    limit, size = config.MAX_UPLOAD_MB * 1024 * 1024, 0
    digest = hashlib.sha256()
    try:
        with tmp.open("wb") as f:
            while chunk := file.file.read(4 * 1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f"That file is too big. The limit is {config.MAX_UPLOAD_MB} MB.")
                f.write(chunk)
                digest.update(chunk)
        if media.is_playlist(tmp):
            raise HTTPException(400, media.NOT_MEDIA)
        try:
            with _create_lock:
                _job_slots()
                job = jobs.create({"type": "file", "path": str(tmp), "name": name, "digest": "file:" + digest.hexdigest()},
                                  opts, enqueue=False, creator=creator or None,
                                  webcam=cam)
        except jobs.DuplicateVideo as e:
            raise HTTPException(409, str(e))
        except (ValueError, TypeError):
            raise HTTPException(400, "Those options aren't valid.")
        _disk.pop(ctx.uid(), None)
        dest = jobs.job_dir(job["id"]) / ("source" + ext)
        try:
            shutil.move(str(tmp), dest)
        except OSError:
            jobs.delete(job["id"], force=True)
            raise HTTPException(507, "There wasn't room to save this file. Delete some older videos and try again.")
    finally:
        tmp.unlink(missing_ok=True)
    job["source"]["path"] = str(dest)
    jobs.enqueue(job)
    return jobs.public(job)


# ---------------------------------------------------------------- big files, sent in pieces
# The page cuts a large file into pieces, sends each one, and asks for them to be joined. Each piece is small enough
# for anything standing in front of the app. Nothing is trusted from the page: the sizes are fixed when the upload
# starts, every piece must be exactly its size, and only the account that started an upload can add to it.
_UP_ID = re.compile(r"[0-9a-f]{24}")
_up_locks = tuple(threading.Lock() for _ in range(64))


def _up_lock_for(upid):
    """Serialize finish and cancel for the same upload without locking all other files."""
    return _up_locks[int(upid[:4], 16) % len(_up_locks)]


def _up_root() -> Path:
    d = config.TMP_DIR / "uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _up_sweep():
    """Forget uploads that were started and never finished (after six hours)."""
    for d in _up_root().glob("up-*"):
        try:
            if d.is_dir() and time.time() - d.stat().st_mtime > 6 * 3600:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


def _uploading(uid: str) -> int:
    """Bytes of the uploads this account has started and not finished: the full size each one said it would be."""
    total = 0
    for d in _up_root().glob("up-*"):
        try:
            meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if meta.get("user") == uid:
            total += int(meta.get("size") or 0)
    return total


def _up_get(upid: str) -> dict:
    """The upload, only if it belongs to whoever is asking."""
    if not _UP_ID.fullmatch(upid or ""):
        raise HTTPException(404, "No such upload")
    try:
        meta = json.loads((_up_root() / f"up-{upid}" / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise HTTPException(404, "This upload has expired. Start it again.")
    if meta.get("user") != ctx.uid():
        raise HTTPException(404, "No such upload")
    return meta


@app.post("/api/upload/start")
def upload_start(body: dict = Body(...)):
    _need_verified()
    _credits()                                   # the account first, then the file, then what the plan allows
    _throttle("upstart:" + ctx.uid(), 30, 600)
    name = Path(str(body.get("name") or "video.mp4").replace("\\", "/")).name
    ext = Path(name).suffix.lower()
    name = re.sub(r"[^\w.\- ]", "_", Path(name).stem)[:120 - len(ext)] + ext
    if ext not in VIDEO_TYPES:
        raise HTTPException(400, "Upload a video file (mp4, mov, mkv or webm).")
    size = body.get("size")
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
        raise HTTPException(400, "Bad file size.")
    if size > config.MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(413, f"That file is too big. The limit is {config.MAX_UPLOAD_MB} MB.")
    purpose = str(body.get("purpose") or "clips")
    if purpose not in ("clips", "edit", "schedule"):
        raise HTTPException(400, "Bad request.")
    if purpose == "schedule":
        _need("schedule")
    else:
        _job_slots()
    _quota()
    _up_sweep()
    # uploads this account already has under way count too: their pieces are on the disk (or about to be)
    if _disk.get(ctx.uid(), (0, 0))[1] + _uploading(ctx.uid()) + size > _room(ctx.uid()):
        raise HTTPException(507, "There isn't room for this file in your storage. Delete some older videos to make room.")
    creator = str(body.get("creator") or "")
    if creator and not creators.get(creator):
        raise HTTPException(404, "No such creator")
    opts = body.get("options") if isinstance(body.get("options"), dict) else {}
    try:
        jobs.clean_options(opts)                 # refused now rather than after the whole file has been sent
    except (ValueError, TypeError):
        raise HTTPException(400, "Those options aren't valid.")
    cam = _webcam_field(body.get("webcam")) if purpose == "clips" else None   # refused now, not after the whole file
    if purpose == "edit":
        _editor_allowed()
    mine = 0
    for d in _up_root().glob("up-*"):
        try:
            mine += json.loads((d / "meta.json").read_text(encoding="utf-8")).get("user") == ctx.uid()
        except (OSError, ValueError):
            pass
    if mine >= config.MAX_ACTIVE_JOBS_PER_USER:
        raise HTTPException(429, f"You already have {mine} uploads in progress. Let one finish first.")
    part = config.UPLOAD_PART_MB * 1024 * 1024
    upid = os.urandom(12).hex()
    d = _up_root() / f"up-{upid}"
    d.mkdir()
    meta = {"user": ctx.uid(), "name": name, "ext": ext, "size": size, "part": part, "parts": -(-size // part),
            "options": opts, "creator": creator, "purpose": purpose, "webcam": cam, "t": time.time()}
    (d / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return {"id": upid, "part": part, "parts": meta["parts"]}


@app.put("/api/upload/{upid}/{n}")
async def upload_part(request: Request, upid: str, n: int):
    meta = await run_in_threadpool(_up_get, upid)
    if not 0 <= n < meta["parts"]:
        raise HTTPException(400, "No such piece.")
    want = meta["part"] if n < meta["parts"] - 1 else meta["size"] - meta["part"] * (meta["parts"] - 1)
    d = _up_root() / f"up-{upid}"
    tmp = d / f"{n:05d}.{os.urandom(4).hex()}.tmp"
    got = 0
    try:
        with tmp.open("wb") as f:
            async for chunk in request.stream():
                got += len(chunk)
                if got > want:
                    raise HTTPException(400, "That piece is the wrong size.")
                await run_in_threadpool(f.write, chunk)
        if got != want:
            raise HTTPException(400, "That piece is the wrong size.")
        tmp.replace(d / f"{n:05d}.part")           # sending a piece again simply replaces it
    finally:
        tmp.unlink(missing_ok=True)
    return {"ok": True, "n": n}


@app.post("/api/upload/{upid}/finish")
def upload_finish(upid: str):
    meta = _up_get(upid)
    _need_verified()
    d = _up_root() / f"up-{upid}"
    with _up_lock_for(upid):
        if not (d / "meta.json").is_file():
            raise HTTPException(404, "This upload has expired. Start it again.")
        parts = [d / f"{i:05d}.part" for i in range(meta["parts"])]
        missing = [i for i, p in enumerate(parts) if not p.is_file()]
        if missing:
            raise HTTPException(409, f"Piece {missing[0] + 1} of {meta['parts']} has not arrived yet.")
        if sum(p.stat().st_size for p in parts) != meta["size"]:
            raise HTTPException(400, "The pieces do not add up to the file.")
        if media.is_playlist(parts[0]):           # a playlist posing as a video: ffmpeg would open what it names
            shutil.rmtree(d, ignore_errors=True)
            raise HTTPException(400, media.NOT_MEDIA)
        if meta.get("purpose") == "edit":
            return _upload_to_editor(meta, parts, d)
        if meta.get("purpose") == "schedule":           # a finished video to post at chosen times (studio/schedule.py)
            from . import schedule
            _need("schedule")
            try:
                job = schedule.create(meta["name"], parts, meta["ext"])
            except schedule.Refused as e:
                shutil.rmtree(d, ignore_errors=True)
                raise HTTPException(400, str(e))
            except OSError:
                shutil.rmtree(d, ignore_errors=True)
                raise HTTPException(507, "There wasn't room to save this file. Delete some older videos and try again.")
            shutil.rmtree(d, ignore_errors=True)
            _disk.pop(ctx.uid(), None)
            return {"post_video": jobs.public(job), "warnings": schedule.warnings(job)}
        digest = media.file_digest(parts)
        try:
            with _create_lock:
                _job_slots()
                job = jobs.create({"type": "file", "path": "", "name": meta["name"], "digest": digest}, meta["options"], enqueue=False,
                                  creator=meta["creator"] or None, webcam=meta.get("webcam"))
        except jobs.DuplicateVideo as e:
            shutil.rmtree(d, ignore_errors=True)
            raise HTTPException(409, str(e))
        except (ValueError, TypeError):
            raise HTTPException(400, "Those options aren't valid.")
        dest = jobs.job_dir(job["id"]) / ("source" + meta["ext"])
        try:
            with dest.open("wb") as out:
                for p in parts:
                    with p.open("rb") as src:
                        shutil.copyfileobj(src, out, 4 * 1024 * 1024)
        except OSError:
            jobs.delete(job["id"], force=True)
            raise HTTPException(507, "There wasn't room to save this file. Delete some older videos and try again.")
        shutil.rmtree(d, ignore_errors=True)
    _disk.pop(ctx.uid(), None)
    job["source"]["path"] = str(dest)
    jobs.enqueue(job)
    return jobs.public(job)


def _upload_to_editor(meta: dict, parts: list, d: Path) -> dict:
    """The pieces of an upload joined into a new video editor project, which then starts by itself."""
    from . import editor
    uid = ctx.uid()
    with _create_lock:
        _editor_allowed()
        p = editor.create(uid, {"type": "file", "name": meta["name"]}, title=Path(meta["name"]).stem,
                          file="source" + meta["ext"])
    dest = editor.folder(uid, p["id"]) / ("source" + meta["ext"])
    try:
        with dest.open("wb") as out:
            for part in parts:
                with part.open("rb") as src:
                    shutil.copyfileobj(src, out, 4 * 1024 * 1024)
    except OSError:
        shutil.rmtree(editor.folder(uid, p["id"]), ignore_errors=True)
        raise HTTPException(507, "There wasn't room to save this file. Delete some older videos and try again.")
    shutil.rmtree(d, ignore_errors=True)
    _disk.pop(uid, None)
    editor.begin(uid, p["id"])
    return {"project": editor.public(editor.load(uid, p["id"]) or p)}


@app.delete("/api/upload/{upid}")
def upload_cancel(upid: str):
    _up_get(upid)
    with _up_lock_for(upid):
        shutil.rmtree(_up_root() / f"up-{upid}", ignore_errors=True)
    return {"ok": True}


@app.post("/api/jobs/{jid}/clips/{cid}/render")
def rerender(jid: str, cid: str, body: dict = Body(...)):
    job = _job_or_404(jid)
    clip = next((c for c in job["clips"] if c["id"] == cid), None)
    if not clip:
        raise HTTPException(404, "No such clip")
    if job["status"] in ("queued", "running") or clip.get("status") in ("queued", "rendering"):
        raise HTTPException(409, "This clip is still being made. Try again when it has finished.")
    if job.get("source_gone"):
        raise HTTPException(409, "The original video was removed to save space, so this clip can't be made again.")
    if _rerender_needs_ai(job, clip, body):
        _credits()
    _throttle("render:" + ctx.uid(), 20, 600, "That's a lot of re-makes in a short time. Wait a few minutes.")
    if clip.get("kind") == "reel":               # a reel keeps its moments: only its heading, text and look change
        try:
            reel.remake(job, clip, body)
        except credits.Insufficient as e:
            raise HTTPException(402, str(e))
        except reel.Refused as e:
            raise HTTPException(409, str(e))
        return jobs.public(job)
    try:
        jobs.request_render(jid, cid, body, manual=True)  # checks and reserves the render in one step
    except jobs.Busy as e:
        raise HTTPException(409, str(e))
    except credits.Insufficient as e:
        raise HTTPException(402, str(e))
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))
    return jobs.public(job)


# ---------------------------------------------------------------- the clip editor
PLAYABLE = (".mp4", ".m4v", ".webm")       # what a browser plays without help
EDIT_REACH = 45                            # seconds either side of a clip the editor can reach to move its ends


def _clip_or_404(jid: str, cid: str):
    job = _job_or_404(jid)
    clip = next((c for c in job["clips"] if c["id"] == cid), None)
    if not clip:
        raise HTTPException(404, "No such clip")
    return job, clip


# ---------------------------------------------------------------- a clip's hashtags (studio/hashtags.py)
def _tags_view(job: dict, clip: dict) -> dict:
    """The clip's own tags, and what each platform will get from them, with the post text ready to copy."""
    creator = creators.get(job.get("creator")) or creators.DEFAULTS
    mix = hashtags.mixes(clip, creator)
    title = clip.get("title") or clip.get("hook") or ""
    copy = {p: "\n\n".join(x for x in (title, posting._caption(clip, creator, "" if p == "any" else p)) if x) for p in mix}
    return {"hashtags": list(clip.get("hashtags") or []), "platforms": mix, "copy": copy, "max": hashtags.MAX_TAGS}


@app.get("/api/jobs/{jid}/clips/{cid}/hashtags")
def clip_tags(jid: str, cid: str):
    job, clip = _clip_or_404(jid, cid)
    return _tags_view(job, clip)


@app.put("/api/jobs/{jid}/clips/{cid}/hashtags")
def clip_tags_save(jid: str, cid: str, body: dict = Body(...)):
    """Saved straight away: hashtags only go into the post text, so the video is not made again."""
    _throttle("tags:" + ctx.uid(), 120, 600)
    job, clip = _clip_or_404(jid, cid)
    tags = hashtags.clean_list(body.get("hashtags") if isinstance(body.get("hashtags"), (list, str)) else [], hashtags.MAX_TAGS)
    with jobs._lock:
        clip["hashtags"] = tags
    jobs.save(job)                               # also tells the page something changed
    return _tags_view(job, clip)


def _preview_file(job: dict, clip: dict):
    """The video the editor plays under its live captions: the clip's own piece of the source, or the source
    itself. A piece a browser cannot play (a recorded stream) is repacked once, without re-encoding."""
    src = Path(clip["src"]) if clip.get("src") else Path(job.get("source_path") or "")
    if not src.is_file():
        return None
    if src.suffix.lower() in PLAYABLE:
        return src
    if not clip.get("src"):
        return None                        # a whole upload in another format: too big to repack for a preview
    out = src.with_name(clip["id"] + ".prev.mp4")
    if not out.is_file() or out.stat().st_mtime < src.stat().st_mtime:
        tmp = out.with_suffix(".part.mp4")
        try:
            media.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-c", "copy", "-movflags", "+faststart", str(tmp)], timeout=300)
            os.replace(tmp, out)
        except Exception:  # noqa: BLE001
            tmp.unlink(missing_ok=True)
            return None
    return out


@app.get("/api/jobs/{jid}/clips/{cid}/editor")
def clip_editor(jid: str, cid: str):
    """Everything the editor needs to show a clip live: where its video is, the words around it, how each layout
    places things, and the camera path of the last version."""
    _rate("clip_editor")
    job, clip = _clip_or_404(jid, cid)
    off = clip.get("src_offset", 0.0)
    lo = clip.get("src_offset", 0.0)
    hi = clip.get("src_end", job.get("duration") or clip["end"])
    lo, hi = max(lo, clip["start"] - EDIT_REACH), min(hi, clip["end"] + EDIT_REACH)
    words = jobs.read_words(job)
    more = jobs.clip_more(job, clip)                 # the camera path is kept beside the clip, read only here
    w, h = clip.get("src_size") or (job.get("width") or 1280, job.get("height") or 720)
    frames, fc = {}, jobs.facecam_for(job)          # the split's size and webcam side, as the clip is made
    for name in render.LAYOUTS:
        real, fg_h, hook_y, cap_y = render.geometry(w, h, name, fc.get("share") or 40, fc.get("pos") or "top")
        frames[name] = {"as": real, "fg_h": fg_h, "hook_y": hook_y, "cap_y": cap_y}
    # The Facecam split in the live preview: the same two cut-outs the clip is made with (source pixels), when a
    # webcam box is known (the studio's own, this clip's, or the one found for the video).
    split = None
    cam = fc.get("cam") or (clip.get("facecam") or {}).get("cam") or (job.get("webcam") or {}).get("cam")
    if cam and frames.get("split", {}).get("as") == "split":
        try:
            from . import facecam
            top_h = frames["split"]["fg_h"]
            px = facecam.pixels({"cam": cam, "game": fc.get("game")}, w, h, render.W, top_h, render.H - top_h)
            split = {"cam": px["cam"], "game": px["game"], "pos": fc.get("pos") or "top"}
        except Exception:  # noqa: BLE001 - the preview then shows the plain picture; the finished clip is unaffected
            split = None
    playable = clip.get("status") != "queued" and clip.get("kind") != "reel" and _preview_file(job, clip) is not None
    return {"video": f"/api/jobs/{jid}/clips/{cid}/source" if playable else None, "offset": off, "min": round(lo, 2),
            "max": round(hi, 2), "width": w, "height": h, "frames": frames, "split": split,
            "words": [] if clip.get("kind") == "reel" else jobs.shown_words(job, clip, words, lo - 1, hi + 1),
            "edits": clip.get("caption_edits") or {},
            # bad words: whether this clip beeps them (its own switch, else the video's), and single words changed
            "bleep": clip["bleep"] if isinstance(clip.get("bleep"), bool) else bool((job.get("bleep") or {}).get("on")),
            "bleep_edits": clip.get("bleep_edits") or {},
            "keywords": clip.get("highlight_words") or [], "track": more.get("track"),
            "cap_y": clip.get("cap_y"), "cap_size": clip.get("cap_size", 100), "hook_y": clip.get("hook_y"), "edit_render_rate": credits.edit_render_rate(ctx.uid())}


@app.get("/api/jobs/{jid}/clips/{cid}/source")
def clip_source(jid: str, cid: str):
    _rate("media")
    job, clip = _clip_or_404(jid, cid)
    f = _preview_file(job, clip)
    if not f:
        raise HTTPException(404)
    return FileResponse(f, media_type="video/webm" if f.suffix.lower() == ".webm" else "video/mp4",
                        headers={"Cache-Control": "private, max-age=600"})


# ---------------------------------------------------------------- highlight reel: the best seconds of the best clips
@app.post("/api/jobs/{jid}/reel")
def make_reel(jid: str, body: dict = Body(default={})):
    job = _job_or_404(jid)
    _need("reel")
    _need_verified()
    if ai.ready():
        _credits()                               # the reel's name is written by the AI
    _throttle("reel:" + ctx.uid(), 12, 600, "That's a lot of reels in a short time. Wait a few minutes.")
    try:
        reel.create(job, int(body.get("length") or 30))
    except reel.Refused as e:
        raise HTTPException(409, str(e))
    except (TypeError, ValueError):
        raise HTTPException(400, "Choose 30, 45 or 60 seconds.")
    return jobs.public(job)


# ---------------------------------------------------------------- caption looks: the ready-made ones and your own
@app.get("/api/looks")
def looks_list():
    return looks.catalog()


@app.post("/api/looks")
def looks_add(body: dict = Body(...)):
    _need("looks")
    _throttle("look:" + ctx.uid(), 60, 600)
    try:
        return looks.save(body)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.put("/api/looks/{look_id}")
def looks_change(look_id: str, body: dict = Body(...)):
    _need("looks")
    _throttle("look:" + ctx.uid(), 60, 600)
    try:
        return looks.save(body, look_id)
    except KeyError:
        raise HTTPException(404, "No such look")
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/looks/{look_id}")
def looks_remove(look_id: str):
    if not looks.delete(look_id):
        raise HTTPException(404, "No such look")
    return {"ok": True}


@app.post("/api/jobs/{jid}/cancel")
def cancel_job(jid: str):
    try:
        return jobs.public(jobs.cancel(_job_or_404(jid)))
    except jobs.Busy as e:
        raise HTTPException(409, str(e))


@app.delete("/api/jobs/{jid}")
def delete_job(jid: str):
    job = _job_or_404(jid)
    # the video, or any of its clips or reels, still being made: the folder would vanish from under the work
    if account._busy(job) or not jobs.delete(jid):
        raise HTTPException(409, "This is still being worked on. Stop it or wait for it to finish first.")
    account.forget_votes(jid)                    # its clips' thumbs up / down go with it
    return {"ok": True}


def _pairs(v, limit=300) -> list:
    """[[video id, clip id], ...] from the page, checked."""
    out = []
    for x in (v if isinstance(v, list) else [])[:limit]:
        if isinstance(x, (list, tuple)) and len(x) == 2 and all(isinstance(y, str) and re.fullmatch(r"[\w\-]{1,60}", y) for y in x):
            out.append((x[0], x[1]))
    return out


@app.get("/api/votes")
def my_votes():
    """This person's thumbs up / down on clips, and the reasons a dislike can carry."""
    from . import votes
    return {"votes": votes.mine(ctx.uid()), "reasons": votes.REASONS}


@app.put("/api/jobs/{jid}/clips/{cid}/vote")
def clip_vote(jid: str, cid: str, body: dict = Body(...)):
    from . import votes
    _throttle("vote:" + ctx.uid(), 300, 600)
    job, clip = _clip_or_404(jid, cid)
    before = votes.of(ctx.uid(), jid, cid)
    try:
        got = votes.cast(ctx.uid(), jid, cid, body.get("vote"), body.get("reasons"), body.get("note") or "",
                         creator=str(job.get("creator") or ""), score=clip.get("score"),
                         title=str(clip.get("title") or clip.get("hook") or ""))
    except votes.Refused as e:
        raise HTTPException(400, str(e))
    if got["vote"] == -1:
        # a thumbs down stops this clip's posts that are still waiting (not one being sent right now)
        n = posting.stop_for_clip(jid, cid)
        if n:
            got.update(stopped=n, message=f"{n} waiting post{'s were' if n != 1 else ' was'} stopped. "
                                          "Taking the thumbs down back won't line them up again.")
    elif before == -1:
        n = posting.stopped_for_clip(jid, cid)
        if n:
            got.update(still_stopped=n, message=f"The {n} post{'s' if n != 1 else ''} stopped by your thumbs down "
                                                f"{'stay' if n != 1 else 'stays'} stopped. Press Retry on "
                                                f"{'them' if n != 1 else 'it'} in Publishing to post after all.")
    return got


@app.put("/api/jobs/{jid}/clips/{cid}/live-rights")
def confirm_live_rights(jid: str, cid: str, body: dict = Body(...)):
    from . import live_rights
    job, clip = _clip_or_404(jid, cid)
    if not live_rights.required(job):
        raise HTTPException(400, "This review is for livestream clips and finished uploads.")
    try:
        review = live_rights.confirm(job, clip, body)
    except live_rights.Refused as exc:
        raise HTTPException(409, str(exc))
    jobs.save(job)
    return {"live_rights": review}


@app.put("/api/jobs/{jid}/clips/{cid}/adult")
def clip_adult(jid: str, cid: str, body: dict = Body(...)):
    """Previously saved clients may still request a manual clearance."""
    from . import adult
    _, clip = _clip_or_404(jid, cid)
    if not adult.flagged(clip):
        raise HTTPException(400, "This clip is not marked 18+.")
    raise HTTPException(409, adult.REFUSED)


# ---------------------------------------------------------------- sound effects (studio/sfx.py), admin only
@app.get("/api/setup/sfx")
def admin_sfx(request: Request):
    from . import sfx
    _admin(request)
    return sfx.status()


@app.post("/api/setup/sfx/make")
def admin_sfx_make(request: Request):
    from . import sfx
    _admin(request)
    try:
        return sfx.make()
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/setup/sfx/{kind}")
async def admin_sfx_add(kind: str, request: Request, file: UploadFile = File(...)):
    from . import sfx
    _admin(request)
    data = await file.read(8 * 1024 * 1024 + 1)
    try:
        return await run_in_threadpool(sfx.add, kind, data, file.filename or "")
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/setup/sfx/{kind}/{n}")
def admin_sfx_remove(kind: str, n: int, request: Request):
    from . import sfx
    _admin(request)
    return sfx.remove(kind, n)


@app.get("/api/setup/sfx/{kind}/{n}")
def admin_sfx_play(kind: str, n: int, request: Request):
    from . import sfx
    _admin(request)
    f = sfx.folder() / f"{kind}-{int(n)}.wav"
    if kind not in sfx.LIBRARY or not f.is_file():
        raise HTTPException(404, "No such sound")
    return FileResponse(f, media_type="audio/wav")


# ---------------------------------------------------------------- background music (studio/music.py), admin only
@app.get("/api/setup/music")
def admin_music(request: Request):
    from . import music
    _admin(request)
    return music.status()


@app.post("/api/setup/music/make")
def admin_music_make(request: Request):
    from . import music
    _admin(request)
    try:
        return music.make()
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/setup/music/{mood}")
async def admin_music_add(mood: str, request: Request, file: UploadFile = File(...)):
    from . import music
    _admin(request)
    data = await file.read(music.MAX_BYTES + 1)
    try:
        return await run_in_threadpool(music.add, mood, data, file.filename or "")
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/setup/music/{mood}/{n}")
def admin_music_remove(mood: str, n: int, request: Request):
    from . import music
    _admin(request)
    return music.remove(mood, n)


@app.get("/api/setup/music/{mood}/{n}")
def admin_music_play(mood: str, n: int, request: Request):
    from . import music
    _admin(request)
    f = music.folder() / f"{mood}-{int(n)}.m4a"
    if mood not in music.MOODS or not f.is_file():
        raise HTTPException(404, "No such track")
    return FileResponse(f, media_type="audio/mp4")


@app.delete("/api/jobs/{jid}/clips/{cid}")
def delete_clip(jid: str, cid: str):
    _job_or_404(jid)
    try:
        if not account.delete_clip(jid, cid):
            raise HTTPException(404, "No such clip")
    except account.Busy as e:
        raise HTTPException(409, str(e))
    return {"ok": True}


@app.post("/api/bulk/delete")
def bulk_delete(body: dict = Body(...)):
    _throttle("bulkdel:" + ctx.uid(), 30, 600)
    vids = [x for x in (body.get("videos") if isinstance(body.get("videos"), list) else [])[:300]
            if isinstance(x, str) and re.fullmatch(r"[\w\-]{8,60}", x)]
    return account.delete_many(vids, _pairs(body.get("clips")))


def _bleep_summary(on: bool, got: dict) -> str:
    """What happened, in plain words, for the toast."""
    n = lambda k, w="clip": f"{got[k]} {w}{'' if got[k] == 1 else 's'}"   # noqa: E731
    parts = []
    if got["queued"]:
        parts.append(f"{'Beeping' if on else 'Taking the beeps out of'} {n('queued')}. They are made again a few at a time.")
    else:
        parts.append("Nothing needed making again.")
    if got["none"]:
        parts.append(f"{n('none')} had no bad words.")
    if got["same"]:
        parts.append(f"{n('same')} {'were' if got['same'] != 1 else 'was'} already {'beeped' if on else 'without beeps'}.")
    if got["busy"]:
        parts.append(f"{n('busy')} still being made {'were' if got['busy'] != 1 else 'was'} left alone.")
    if got["reel"]:
        parts.append(f"{n('reel', 'highlight reel')} follow{'s' if got['reel'] == 1 else ''} their clips' beeps when made again.")
    if got["gone"]:
        parts.append(f"{n('gone')} can't be made again: the original video was removed to save space.")
    if got["later"]:
        parts.append(f"{n('later')} were not started: you already have {jobs.BLEEP_WAITING_MOST} waiting. Try those again later.")
    return " ".join(parts)


def _bleep_many(pairs, on: bool, **how) -> dict:
    """Put clips in the person's beep line. `pairs`: [(job, clip)], already checked to be theirs."""
    got = dict.fromkeys(("queued", "none", "same", "busy", "reel", "gone", "later"), 0)
    room = max(0, jobs.BLEEP_WAITING_MOST - jobs.waiting_bleeps(ctx.uid()))
    for job, clip in pairs:
        if on and got["queued"] >= room:
            got["later"] += 1
            continue
        why = jobs.queue_bleep(job, clip, on, **how)
        got[why or "queued"] += 1
    if got["queued"]:
        ctx.bump()
    return {"ok": True, "on": on, **got, "message": _bleep_summary(on, got)}


@app.post("/api/bulk/bleep")
def bulk_bleep(body: dict = Body(...)):
    """Beep the bad words of the chosen clips (or whole videos), or stop beeping them. Each clip is made again, a
    few of this person's at a time (jobs.feed_bleeps); only their own clips are touched."""
    if not isinstance(body.get("on"), bool):
        raise HTTPException(400, "Say whether to beep bad words or stop beeping.")
    _throttle("bulkbleep:" + ctx.uid(), 20, 600, "That's a lot of beep changes in a short time. Wait a few minutes.")
    on = body["on"]
    if on and jobs.waiting_bleeps(ctx.uid()) >= jobs.BLEEP_WAITING_MOST:
        raise HTTPException(429, f"You already have {jobs.BLEEP_WAITING_MOST} clips waiting for beeps. Wait for some of them to finish.")
    vids = [x for x in (body.get("videos") if isinstance(body.get("videos"), list) else [])[:300]
            if isinstance(x, str) and re.fullmatch(r"[\w\-]{8,60}", x)]
    pairs, seen = [], set()
    for jid in dict.fromkeys(vids):
        job = jobs.get(jid)                       # someone else's video is simply not found
        for c in (job or {}).get("clips") or []:
            if (jid, c["id"]) not in seen:
                seen.add((jid, c["id"]))
                pairs.append((job, c))
    for jid, cid in dict.fromkeys(_pairs(body.get("clips"))):
        job = jobs.get(jid) if re.fullmatch(r"[\w\-]{8,60}", jid) else None
        clip = next((c for c in (job or {}).get("clips") or [] if c["id"] == cid), None)
        if clip is not None and (jid, cid) not in seen:
            seen.add((jid, cid))
            pairs.append((job, clip))
    if not pairs:
        raise HTTPException(404, "None of those clips were found.")
    return _bleep_many(pairs[:300], on)


@app.get("/api/jobs/{jid}/bleep")
def video_bleep(jid: str):
    """A video's bad-word settings for the Library's "Bad words" pop-up: its own, or its studio's for a video made
    before beeps existed, and how many of its clips have bad words."""
    job = _job_or_404(jid)
    st, where = jobs.video_bleep(job)
    clips = [c for c in job["clips"] if c.get("kind") != "reel"]
    return {"settings": {k: st.get(k) for k in ("on", "sound", "caps", "extra")}, "from": where, "clips": len(clips),
            "swearing": sum(1 for c in clips if c.get("swear")), "beeped": sum(1 for c in clips if c.get("bleeps"))}


@app.put("/api/jobs/{jid}/bleep")
def save_video_bleep(jid: str, body: dict = Body(...)):
    """Save a video's bad-word settings; every later re-make of its clips uses them. With "apply": true, its clips
    are made again with them now (a few at a time), each clip following the video from then on."""
    job = _job_or_404(jid)
    if job.get("status") in ("queued", "running", "live"):
        raise HTTPException(409, "This video is still being made. Change its bad words when it has finished.")
    _throttle("bleepset:" + ctx.uid(), 60, 600, "That's a lot of changes in a short time. Wait a few minutes.")
    raw = {"bleep": body.get("on"), "bleep_sound": body.get("sound"), "bleep_caps": body.get("caps"), "bleep_extra": body.get("extra")}
    if raw["bleep"] is not None and not isinstance(raw["bleep"], bool):
        raise HTTPException(400, "Say whether to beep bad words.")
    try:
        got = profanity.clean_settings(raw)
    except ValueError as e:
        raise HTTPException(400, str(e))
    old, _where = jobs.video_bleep(job)
    new = dict(old)
    new.update({k2: got[k1] for k1, k2 in (("bleep", "on"), ("bleep_sound", "sound"), ("bleep_caps", "caps"), ("bleep_extra", "extra"))
                if k1 in got})
    changed_words = list(new.get("extra") or []) != list((job.get("bleep") or {}).get("extra") or [])
    with jobs._lock:
        job["bleep"] = new
    if changed_words or jobs._counts_missing(job):    # own words count too: each clip is counted again (no AI)
        words = jobs.read_words(job)
        for c in list(job["clips"]):
            if c.get("kind") != "reel" and c.get("status") in ("done", "error") and (changed_words or "swear" not in c):
                jobs.swear_count(job, c, words)
    jobs.save(job)
    out = {"ok": True, "settings": {k: new.get(k) for k in ("on", "sound", "caps", "extra")}}
    if body.get("apply") is True:
        on = bool(new.get("on"))
        targets = []
        with jobs._lock:
            for c in job["clips"]:
                if c.get("kind") == "reel":
                    continue
                if c.get("status") in ("done", "error") and (c.get("swear") or c.get("bleeps") or c.get("bleep_edits")):
                    targets.append(c)
                elif c.get("status") in ("done", "error"):
                    c.pop("bleep", None)            # nothing to beep: it simply follows the video from now on
        # sound, captions or own words may have changed: a clip already beeped is made again too, so it matches
        got = _bleep_many([(job, c) for c in targets], on, force=on, follow=True)
        picked = {id(c) for c in targets}
        got["none"] += sum(1 for c in job["clips"] if c.get("kind") != "reel" and id(c) not in picked and c.get("status") in ("done", "error"))
        got["message"] = _bleep_summary(on, got)
        out.update(got)
    ctx.bump()
    return {**out, "job": jobs.public(job)}


@app.get("/api/clips.zip")
def clips_zip(ids: str = ""):
    """Many clips as one download. `ids` is video.clip pairs separated by commas."""
    _throttle("zip:" + ctx.uid(), 12, 600, "Give it a moment: you just downloaded several groups of clips.")
    pairs = _pairs([p.split(".", 1) for p in ids.split(",") if "." in p][:300])
    try:
        f = account.zip_clips(pairs)
    except ValueError as e:
        raise HTTPException(400, str(e))
    from starlette.background import BackgroundTask
    return FileResponse(f, filename=f"synofex-clips-{len(pairs)}.zip", media_type="application/zip",
                        headers={"Cache-Control": "private, no-store"}, background=BackgroundTask(lambda: f.unlink(missing_ok=True)))


@app.delete("/api/creators/{cid}")
def delete_creator(cid: str):
    _throttle("cdel:" + ctx.uid(), 30, 600)
    try:
        r = account.delete_creator(cid)
    except account.Busy as e:
        raise HTTPException(409, str(e))
    if not r.get("ok"):
        raise HTTPException(404, "No such creator")
    return r


@app.get("/api/jobs/{jid}/replay")
def replay_info(jid: str):
    """A live recording's highlights: the kept parts and when they are deleted, the timeline, the clips made."""
    from . import replay
    job = _job_or_404(jid)
    if job.get("kind") != "live":
        raise HTTPException(404)
    return JSONResponse(replay.info(job), headers={"Cache-Control": "no-store"})


@app.get("/media/{jid}/replay/{name}")
def replay_file(jid: str, name: str, download: int = 0):
    """One kept highlight of the stream (seekable: the browser asks for the part it plays)."""
    if not re.fullmatch(r"part_\d{2,3}\.mp4", name):
        raise HTTPException(404)
    _rate("media")
    from . import replay
    f = replay.folder(_job_or_404(jid)) / name
    if not f.is_file():
        raise HTTPException(404)
    return FileResponse(f, media_type="video/mp4",
                        filename=name if download else None, headers={"Cache-Control": "private, max-age=300"})


@app.post("/api/jobs/{jid}/replay/clip")
def replay_clip(jid: str, body: dict = Body(...)):
    """Make a clip from any part of the replay the person picked (times on the stream clock, in seconds)."""
    from . import replay
    _throttle("replayclip:" + ctx.uid(), 30, 600, "Too many clips at once. Wait a few minutes.")
    job = _job_or_404(jid)
    if job.get("kind") != "live":
        raise HTTPException(404)
    msg = credits.short()
    if msg:
        raise HTTPException(402, msg)
    try:
        c = replay.make_clip(job, body.get("start"), body.get("end"))
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))
    ctx.bump()
    return {"clip": {"id": c["id"], "start": c["start"], "end": c["end"], "title": c.get("title") or ""}}


@app.get("/media/{jid}/{name}")
def media_file(jid: str, name: str, download: int = 0):
    if not re.fullmatch(r"[\w\-]+\.(mp4|jpg)", name):
        raise HTTPException(404)
    _rate("media")
    f = Path(_job_or_404(jid)["dir"]) / "clips" / name
    if not f.is_file():
        raise HTTPException(404)
    return FileResponse(f, filename=name if download else None, headers={"Cache-Control": "private, max-age=300"})


# ================================================================ the video editor and dubbing 
def _editor_allowed():
    """May this account start a new video editor project? Its plan decides (the Video editor or the Dubbing tick: the
    Dubbing page makes its projects the same way), and only a few are made at once."""
    from . import dub, editor
    lim = dub.limits(ctx.uid())
    if not lim["can_project"]:
        raise HTTPException(403, lim["why_edit"] if not lim["can_edit"] else lim["why_dub"])
    if editor.busy(ctx.uid()) >= config.MAX_ACTIVE_JOBS_PER_USER:
        raise HTTPException(429, "You already have several videos being prepared for the editor. Wait for one to finish.")


def _need(fid: str):
    """Refuse new use of a feature the asker's plan does not have (403, in plain words). Work already made with it
    is never touched: only starting something new is refused (studio/plans.py has)."""
    from . import plans
    plans.need(fid, ctx.uid())


def _editing():
    """Changing a project (cutting, captions, logo, music, export) is the video editor's: its plan tick decides. A
    project's own video, its dubs and deleting it stay open whatever the plan says."""
    from . import dub
    lim = dub.limits(ctx.uid())
    if not lim["can_edit"]:
        raise HTTPException(403, lim["why_edit"])


def _ed(fn, *a):
    """Run an editor step, turning its refusals into plain-language web answers."""
    from . import dub
    try:
        return fn(*a)
    except dub.Refused as e:
        raise HTTPException(e.status, str(e))


def _project(pid: str) -> dict:
    from . import editor
    p = editor.load(ctx.uid(), pid)
    if not p:
        raise HTTPException(404, "No such project")
    return p


def _file_stem(title: str, default: str) -> str:
    return re.sub(r"[^\w\- ]", "_", title or default)[:80].strip() or default


@app.get("/api/editor")
def editor_list():
    from . import dub, editor
    uid = ctx.uid()
    return {"projects": [editor.summary(p) for p in editor.mine(uid)], "settings": dub.user_settings(uid)}


@app.post("/api/editor")
def editor_new(body: dict = Body(...)):
    from . import editor
    most = _ed(editor.source_limit_minutes, ctx.uid())
    _need_verified()
    _quota()
    _credits()                                     # the video is heard (cloud speech) and its captions written by the AI
    _throttle("editnew:" + ctx.uid(), 20, 600, "That's a lot of new projects in a short time. Wait a few minutes.")
    url = str(body.get("url", "")).strip()[:500]
    if not editor.link_kind(url):                  # video sites, TikTok, Instagram, or a public .mp4 file's own link
        raise HTTPException(400, "Paste a full link to a YouTube, TikTok, Instagram, Twitch, Kick or Bilibili video, or a "
                                 "direct https:// link to an .mp4 file.")
    url = _expand(url)
    try:
        media.check_youtube(url)
    except media.YouTubeBlocked as e:
        raise HTTPException(503, str(e))
    seen = media._PREVIEWS.get(url)                # already looked up while the person was typing
    if most is not None and seen and seen.get("duration") and seen["duration"] > most * 60 + 30:
        raise HTTPException(400, f"This video is {seen['duration'] / 60:.0f} minutes long. The video editor "
                                 f"takes videos up to {most} minutes.")
    with _create_lock:
        _editor_allowed()
        p = editor.create(ctx.uid(), {"type": "url", "url": url, "name": url}, title=(seen or {}).get("title") or "")
    editor.begin(ctx.uid(), p["id"])
    return editor.public(editor.load(ctx.uid(), p["id"]) or p)


@app.get("/api/clips")
def all_clips():
    """Every finished clip of this person (library, studios and live recordings), newest first, for the Video editor
    and Dubbing pages. `project` is the editor project already made from that clip, if there is one."""
    from . import editor
    uid = ctx.uid()
    made = {}
    for pr in editor.mine(uid):
        f = pr.get("from") or {}
        if f.get("job") and pr.get("status") != "error":
            made[(f["job"], f.get("clip"))] = pr["id"]
    names, out = {}, []
    for j in jobs.list_jobs():
        cr = j.get("creator")
        if cr and cr not in names:
            names[cr] = (creators.get(cr) or {}).get("name") or ""
        for c in j.get("clips") or []:
            if c.get("status") != "done" or not c.get("file"):
                continue
            out.append({"job": j["id"], "clip": c["id"], "title": c.get("title") or c.get("hook") or "Untitled clip",
                        "length": round(float(c.get("length") or (c.get("end", 0) - c.get("start", 0)) or 0), 1),
                        "score": c.get("score"), "studio": names.get(cr, "") if cr else "", "live": j.get("kind") == "live",
                        "reel": c.get("kind") == "reel", "t": j.get("created"), "video": j.get("title") or "",
                        "cover": f"/media/{j['id']}/{c['cover']}?v={c.get('version', 0)}" if c.get("cover") else None,
                        "project": made.get((j["id"], c["id"]))})
            if len(out) >= 600:
                return {"clips": out, "more": True}
    return {"clips": out, "more": False}


@app.post("/api/editor/from-clip")
def editor_from_clip(body: dict = Body(...)):
    """Open a finished clip in the video editor (to edit it again or dub it). The project is made from the clip's own
    piece of the original video, without the burnt-in captions, when that is still there; else from the finished clip.
    Asking again for the same clip gives the project already made."""
    from . import editor
    jid, cid = str(body.get("job", "")), str(body.get("clip", ""))
    job, clip = _clip_or_404(jid, cid)
    if clip.get("status") != "done" or not clip.get("file"):
        raise HTTPException(409, "This clip is still being made. Wait for it to finish first.")
    uid = ctx.uid()

    def already():
        for pr in editor.mine(uid):
            f = pr.get("from") or {}
            if f.get("job") == jid and f.get("clip") == cid and pr.get("status") != "error":
                return {"project": editor.public(pr), "existing": True}

    got = already()
    if got:
        return got
    _need_verified()
    _quota()
    _credits()
    _throttle("editnew:" + uid, 20, 600, "That's a lot of new projects in a short time. Wait a few minutes.")
    done = (Path(job["dir"]) / "clips" / clip["file"]).resolve()
    if Path(job["dir"]).resolve() not in done.parents or not done.is_file():
        raise HTTPException(404, "This clip's video file is no longer there. Make the clip again first.")
    with _create_lock:
        # Looked for again here, and the new project says which clip it is from before its video is cut (which can
        # take a while): a second click meanwhile (Edit, then Dub) gets this project instead of making another.
        got = already()
        if got:
            return got
        _editor_allowed()
        p = editor.create(uid, {"type": "file", "name": (clip.get("title") or clip.get("hook") or "Clip")[:120]},
                          title=clip.get("title") or clip.get("hook") or "Clip", file="source.mp4")
        with editor._plock(p["id"]):
            p["from"] = {"job": jid, "clip": cid, "clean": False}
            editor._save(p)
    dest = editor.folder(uid, p["id"]) / "source.mp4"
    clean = False
    try:
        src = None if clip.get("kind") == "reel" else _preview_file(job, clip)
        try:                                        # a clip without its times (an older one): its finished file is used
            off = float(clip.get("src_offset") or 0.0)
            a, b = max(0.0, float(clip["start"]) - off), float(clip["end"]) - off
        except (KeyError, TypeError, ValueError):
            src = None
        if src is not None:                         # the clip's own stretch of the original, with no captions on it
            if b - a >= 1:
                try:
                    media.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", str(src),
                               "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "aac", "-b:a", "192k",
                               "-movflags", "+faststart", str(dest)], timeout=600)
                    clean = dest.is_file() and dest.stat().st_size > 1000
                except Exception:  # noqa: BLE001
                    clean = False
        if not clean:
            shutil.copyfile(done, dest)
    except OSError:
        shutil.rmtree(editor.folder(uid, p["id"]), ignore_errors=True)
        raise HTTPException(507, "There wasn't room to save this clip as a project. Delete some older videos and try again.")
    except Exception:
        shutil.rmtree(editor.folder(uid, p["id"]), ignore_errors=True)     # never a project left with no video in it
        raise
    with editor._plock(p["id"]):
        q = editor.load(uid, p["id"]) or p
        q["from"] = {"job": jid, "clip": cid, "clean": clean}
        editor._save(q)
    _disk.pop(uid, None)
    editor.begin(uid, p["id"])
    return {"project": editor.public(editor.load(uid, p["id"]) or p), "existing": False, "clean": clean}


# "Remember these settings" in the video editor: how a new project starts (look, captions, picture, sound).
@app.get("/api/editor-defaults")
def editor_defaults_get():
    from . import editor
    d = editor.defaults(ctx.uid())
    return {"edit": d, "remembered": bool(d)}


@app.put("/api/editor-defaults")
def editor_defaults_put(body: dict = Body(...)):
    from . import editor
    _editing()
    _throttle("editdef:" + ctx.uid(), 120, 600)
    try:
        d = editor.remember(ctx.uid(), body.get("edit"))
    except editor.Refused as e:
        raise HTTPException(e.status if hasattr(e, "status") else 400, str(e))
    return {"edit": d, "remembered": bool(d)}


@app.delete("/api/editor-defaults")
def editor_defaults_delete():
    from . import editor
    editor.forget(ctx.uid())
    return {"edit": {}, "remembered": False}


@app.get("/api/editor/{pid}")
def editor_get(request: Request, pid: str, words: int = 0):
    """The whole project. The caption words only with ?words=1 (the page asks for them once, when it opens the
    project). Unchanged since the page last asked (same files): "not modified", without building it again."""
    from . import editor
    _rate("editor")
    p = _project(pid)
    tag = f'"{editor.revision(p)}-{1 if words else 0}"'
    if tag in [x.strip().removeprefix("W/") for x in request.headers.get("if-none-match", "").split(",")]:
        return Response(status_code=304, headers={"ETag": tag})
    return JSONResponse(editor.public(p, full=True, words=bool(words)), headers={"ETag": tag})


@app.get("/api/editor/{pid}/status")
def editor_status(pid: str):
    """What the page polls while a project is being prepared, exported or dubbed: a few small fields."""
    from . import editor
    _rate("editor_status")
    return editor.status(_project(pid))


@app.put("/api/editor/{pid}")
def editor_change(pid: str, body: dict = Body(...)):
    from . import editor
    _project(pid)
    _editing()
    _throttle("editput:" + ctx.uid(), 600, 600, "That's a lot of changes at once. Wait a moment.")
    return editor.public(_ed(editor.change, ctx.uid(), pid, body))


# The video editor's Facecam split shape: the same "Mark the webcam" pop-up as everywhere else. A still picture of
# the project's video, "Find it for me", and the box drawn by hand (kept on the project, used by the preview and the
# export instead of a found one). Only the project's owner: _project looks in the asker's own projects.
def _project_wide(p: dict):
    """(the project's video file, its length), or a plain 404/400 when there is no wide picture to mark."""
    from . import editor
    src = editor.folder(p["user"], p["id"]) / str(p.get("file") or "")
    if not p.get("file") or not src.is_file():
        raise HTTPException(404, "This project's video isn't ready yet.")
    if int(p.get("height") or 0) >= int(p.get("width") or 0):
        raise HTTPException(400, "This video is already vertical, so it has no webcam corner to split.")
    return src, float(p.get("duration") or 0)


@app.get("/api/editor/{pid}/frame")
def editor_frame(pid: str):
    """One still picture (JPEG) of the project's video, to mark the webcam box on."""
    _rate("media")
    p = _project(pid)
    return _still_of("edit:" + p["id"], *_project_wide(p))


@app.get("/api/editor/{pid}/speaker-track")
def editor_speaker_track(pid: str, at: float = 0):
    from . import editor
    p = _project(pid)
    _editing()
    _throttle("editspeaker:" + ctx.uid(), 40, 600, "Wait a moment before loading more speaker tracking.")
    return _ed(editor.speaker_track, p, at)


@app.post("/api/editor/{pid}/find-webcam")
def editor_find_webcam(pid: str):
    """"Find it for me" in the video editor: looks in the project's video. Nothing is saved."""
    _need("webcam")
    p = _project(pid)
    src, dur = _project_wide(p)
    return _find_in(src, dur, p.get("width"), p.get("height"))


@app.put("/api/editor/{pid}/webcam")
def editor_webcam(pid: str, body: dict = Body(...)):
    """The webcam box marked by hand on this project: {"cam": box or null, "game": box or null}. null forgets it,
    so the webcam is looked for again the next time the Facecam split shape is picked."""
    from . import editor, facecam
    _need("webcam")
    _editing()
    p = _project(pid)
    _project_wide(p)
    try:
        cam, game = facecam.clean_box(body.get("cam")), facecam.clean_box(body.get("game"))
    except ValueError as e:
        raise HTTPException(400, str(e))

    def put(x):
        if cam:
            x["webcam"] = {"cam": cam, "game": game, "how": "drawn"}
        else:
            x.pop("webcam", None)
    out = editor.update(ctx.uid(), pid, put)
    if out is None:
        raise HTTPException(404, "No such project")
    ctx.bump()
    return editor.public(out)


@app.delete("/api/editor/{pid}")
def editor_delete(pid: str):
    from . import editor
    _project(pid)
    _ed(editor.delete, ctx.uid(), pid)
    _disk.pop(ctx.uid(), None)
    return {"ok": True}


@app.post("/api/editor/{pid}/silences")
def editor_silences(pid: str, body: dict = Body(default={})):
    from . import editor
    _project(pid)
    _editing()
    _throttle("editsil:" + ctx.uid(), 60, 600, "Give it a moment before removing silences again.")
    r = _ed(editor.silences, ctx.uid(), pid)
    if r.get("measuring"):                     # an older project: its sound is measured first, in the background
        return JSONResponse({"measuring": True, "progress": r["progress"]}, status_code=202)
    return {**editor.public(r["project"], full=True), "removed_sec": r["removed"]}


@app.get("/api/editor/{pid}/silences")
def editor_silences_state(pid: str):
    """How far measuring the sound has got, for the page to wait on before it asks again."""
    from . import editor
    _project(pid)
    return editor.measuring(ctx.uid(), pid)


@app.post("/api/editor/{pid}/script")
def editor_script(pid: str, body: dict = Body(...)):
    from . import editor
    _project(pid)
    _editing()
    script = str(body.get("script") or "")
    if script == "english" and not (editor.folder(ctx.uid(), pid) / "words_en.json").is_file():
        _need_verified()
        _credits()                               # the English captions are written by the AI
        _throttle("editscript:" + ctx.uid(), 20, 600, "That's a lot of translations in a short time. Wait a few minutes.")
    return editor.public(_ed(editor.set_script, ctx.uid(), pid, script), full=True)


@app.get("/api/editor/{pid}/dub/quote")
def editor_dub_quote(pid: str, lang: str = ""):
    from . import dub, editor
    _rate("dub_quote", "That's a lot of price checks in a short time. Wait a moment.")
    p = _project(pid)
    if p["status"] != "ready":
        raise HTTPException(409, "This project is not ready yet.")
    if lang and lang not in dub.settings()["languages"]:
        raise HTTPException(400, "Choose one of the listed languages.")
    q = dub.quote(ctx.uid(), editor.timeline(p).dur)
    out = {k: q[k] for k in ("minutes", "seconds", "credits", "cost_usd", "balance", "enough", "free", "own")}
    lim = dub.limits(ctx.uid())                        # both kinds, each with its own price, when each is available
    out["premium"] = {**out, "kind": "premium"} if lim["can_premium"] else None
    if lim["can_fast"]:
        from . import fast_dub
        out["fast"] = fast_dub.public_quote(fast_dub.quote(ctx.uid(), p))
    else:
        out["fast"] = None
    return out


@app.post("/api/editor/{pid}/dub")
def editor_dub(pid: str, body: dict = Body(...)):
    from . import dub, editor
    _project(pid)
    _need_verified()
    _throttle("editdub:" + ctx.uid(), 20, 600, "That's a lot of dubs in a short time. Wait a few minutes.")
    kind = str(body.get("kind") or "premium")
    if kind == "fast":                                 # the AI voice (studio/fast_dub.py)
        from . import fast_dub
        return editor.public(_ed(fast_dub.start, ctx.uid(), pid, str(body.get("lang") or ""), str(body.get("voice") or "")), full=True)
    if kind != "premium":
        raise HTTPException(400, "Choose Fast or Premium.")
    return editor.public(_ed(dub.start, ctx.uid(), pid, str(body.get("lang") or "")), full=True)


@app.get("/api/editor/{pid}/dub/{lang}/play")
def editor_dub_play(pid: str, lang: str):
    """What the dub pop-up needs to play a finished dub over its video: the video, the dub's sound, the kept parts
    and speed it was made for, and what it says (each original line and the line voiced in its place)."""
    from . import editor
    p = _project(pid)
    return _ed(editor.dub_play, p, lang)


@app.post("/api/editor/{pid}/export")
def editor_export(pid: str, body: dict = Body(default={})):
    from . import editor
    p = _project(pid)
    what = str(body.get("what") or "mp4")
    if what == "srt":
        text = _ed(editor.srt, ctx.uid(), pid)
        name = _file_stem(p.get("title"), "captions")
        return Response(text, media_type="application/x-subrip; charset=utf-8",
                        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}.srt",
                                 "Cache-Control": "private, no-store"})
    if what != "mp4":
        raise HTTPException(400, "Choose MP4 or SRT.")
    _editing()
    _need_verified()
    _throttle("editexp:" + ctx.uid(), 30, 600, "That's a lot of exports in a short time. Wait a few minutes.")
    return editor.public(_ed(editor.export, ctx.uid(), pid), full=True)


@app.post("/api/editor/{pid}/save-clip")
def editor_save_clip(pid: str, body: dict = Body(...)):
    from . import editor
    _project(pid)
    _editing()
    _need_verified()
    _throttle("editsaveclip:" + ctx.uid(), 30, 600, "That's a lot of saved clips. Wait a few minutes.")
    return _ed(editor.save_export, ctx.uid(), pid, body.get("export_at"))


@app.post("/api/editor/{pid}/publish")
def editor_publish(pid: str, body: dict = Body(...)):
    from . import editor
    _project(pid)
    _need_verified()
    _throttle("editpub:" + ctx.uid(), 30, 600, "That's a lot of publish requests. Wait a few minutes.")
    return _ed(editor.publish_export, ctx.uid(), pid, body.get("export_at"), body.get("accounts"))


_EDIT_ASSET = re.compile(r"/api/editor/e[0-9a-f]{10}/(logo|music)")
_EDIT_ASSET_MB = 40


async def _small_body(request: Request, most_mb: int) -> bytes:
    """The file sent as the request itself, refused once it is bigger than `most_mb`."""
    got, parts = 0, []
    async for chunk in request.stream():
        got += len(chunk)
        if got > most_mb * 1024 * 1024:
            raise HTTPException(413, f"That file is too big. The limit is {most_mb} MB.")
        parts.append(chunk)
    if not got:
        raise HTTPException(400, "Choose a file first.")
    return b"".join(parts)


@app.post("/api/editor/{pid}/logo")
async def editor_logo(pid: str, request: Request):
    """A logo or watermark picture for the video, sent as the request itself."""
    from . import editor
    await run_in_threadpool(_project, pid)
    await run_in_threadpool(_editing)
    _throttle("editlogo:" + ctx.uid(), 30, 600, "That's a lot of pictures in a short time. Wait a few minutes.")
    data = await _small_body(request, editor.LOGO_MAX_MB)
    return editor.public(await run_in_threadpool(_ed, editor.set_logo, ctx.uid(), pid, data), full=True)


@app.post("/api/editor/{pid}/music")
async def editor_music(pid: str, request: Request):
    """Background music for the video, sent as the request itself (any sound file, or a video's sound)."""
    from . import editor
    await run_in_threadpool(_project, pid)
    await run_in_threadpool(_editing)
    _throttle("editmusic:" + ctx.uid(), 30, 600, "That's a lot of music uploads in a short time. Wait a few minutes.")
    data = await _small_body(request, editor.MUSIC_MAX_MB)
    tmp = editor.folder(ctx.uid(), pid) / f"music-in.{os.urandom(4).hex()}.tmp"
    try:
        await run_in_threadpool(tmp.write_bytes, data)
        name = unquote(request.headers.get("x-file-name") or "")[:200]           # only for showing the music's name
        p = await run_in_threadpool(_ed, editor.set_music, ctx.uid(), pid, tmp, name)
    finally:
        tmp.unlink(missing_ok=True)
    return editor.public(p, full=True)


@app.delete("/api/editor/{pid}/{kind}")
def editor_drop_asset(pid: str, kind: str):
    """The logo or the music taken off the video."""
    from . import editor
    if kind not in ("logo", "music"):
        raise HTTPException(404)
    _project(pid)
    _editing()
    return editor.public(_ed(editor.drop_asset, ctx.uid(), pid, kind), full=True)


@app.get("/media/edit/{pid}/{name}")
def editor_media(pid: str, name: str, download: int = 0):
    """A project's video, picture, export or dub. Only its owner can open it, and only these names are served."""
    from . import editor
    if not re.fullmatch(r"source|thumb|export|logo|music|dub-[a-z]{2,3}(-[a-z]{2,4})?", name):
        raise HTTPException(404)
    _rate("media")
    got = editor.media_file(ctx.uid(), pid, name)
    if not got:
        raise HTTPException(404)
    f, p = got
    kinds = {".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm", ".jpg": "image/jpeg", ".mp3": "audio/mpeg",
             ".png": "image/png"}
    fname = None
    if download:
        fname = _file_stem(p.get("title"), "video") + ("-" + name if name.startswith("dub-") else "") + f.suffix
    return FileResponse(f, media_type=kinds.get(f.suffix.lower(), "application/octet-stream"), filename=fname,
                        headers={"Cache-Control": "private, max-age=300"})


# ================================================================ creators and live recording
def _video_links_to_channels(body: dict) -> str:
    """A YouTube video link pasted as a channel becomes the link of the channel that posted it. Returns the words
    to show ("Using the channel …"), or "". If the channel can't be found the video link is kept as it is."""
    notes = []

    def fix(u):
        u = str(u or "").strip()
        full = u if "://" in u else "https://" + u
        if u and creators.platform_key(full) == "bilibili":
            # a b23.tv short link opened, and a space or live room link saved in its plain form
            try:
                full = bili.expand(full)
            except ValueError as e:
                raise HTTPException(400, str(e))
            if not bili.is_channel(full):
                raise HTTPException(400, "Paste a Bilibili channel link (space.bilibili.com/…) or a live room link "
                                         "(live.bilibili.com/…).")
            return full
        if not u or creators.platform_key(full) != "youtube" or not profiles.yt_video_id(full):
            return u
        try:
            ch = profiles.channel_of(full)
        except Exception:  # noqa: BLE001 - blocked or not answering: keep the video link
            ch = None
        if not ch:
            return u
        notes.append(f"Using the channel {ch['name'] or ch['url']}")
        return ch["url"]

    if body.get("channel"):
        body["channel"] = fix(body["channel"])
    if isinstance(body.get("channels"), dict):
        body["channels"] = {k: fix(v) for k, v in body["channels"].items()}
    return notes[0] if notes else ""


def _channel_ok(body: dict):
    links = [str(body.get("channel") or "").strip()]
    chs = body.get("channels")
    if chs is not None and not isinstance(chs, dict):
        raise HTTPException(400, "Bad channel list.")
    for plat, url in (chs or {}).items():
        url = str(url or "").strip()
        if url and creators.platform_key(url) != plat:
            raise HTTPException(400, f"That link isn't a {plat.title()} channel.")
        links.append(url)
    for ch in links:
        if ch and not media.site_allowed(live.normalize(ch)):
            raise HTTPException(400, "Channel links must be from YouTube, Twitch, Kick or Bilibili.")


@app.get("/api/notifications")
def notifications_list():
    from . import notices
    return notices.mine()


@app.post("/api/notifications/read")
def notifications_read():
    from . import notices
    notices.read_all()
    return {"ok": True}


@app.get("/api/me/photo")
def my_photo(request: Request):
    u = _me(request)
    got = auth.photo(u.id) if u else None
    if not got:
        raise HTTPException(404)
    return FileResponse(got[0], media_type=got[1], headers={"Cache-Control": "private, max-age=86400"})


@app.get("/api/channel-preview")
def channel_preview(request: Request, url: str = ""):
    url = url.strip()[:300]
    if not url or not media.site_allowed(live.normalize(url)):
        raise HTTPException(400, "Paste a YouTube, Twitch, Kick or Bilibili channel link.")
    try:
        auth.throttle(f"chanprev:{_me(request).id}", 12, 60)
    except auth.AuthError:
        raise HTTPException(429, "Too many lookups at once. Wait a moment.")
    try:
        return _lookup(profiles.preview, url)
    except ValueError as e:
        raise HTTPException(422, str(e))
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(422, "Couldn't open that channel. Check the link.")


@app.get("/api/creators/{cid}/avatar")
def creator_avatar(cid: str, p: str = ""):
    c = creators.get(cid)
    if not c:
        raise HTTPException(404)
    key = p if p in creators.PLATFORMS else creators.platform_key(c["channel"])
    prof = (c.get("profiles") or {}).get(key) or {}
    f = creators.root(cid) / f"avatar-{key}.img"
    if not f.is_file() or prof.get("pic") not in ("image/jpeg", "image/png", "image/webp"):
        raise HTTPException(404)
    return FileResponse(f, media_type=prof["pic"], headers={"Cache-Control": "private, max-age=86400"})


@app.get("/api/creators")
def list_creators():
    return _creator_rows()


@app.post("/api/creators")
def new_creator(body: dict = Body(...)):
    _channel_ok(body)
    if len(creators.all_creators()) >= config.MAX_CREATORS:
        raise HTTPException(400, f"This server allows {config.MAX_CREATORS} creators per account.")
    note = _video_links_to_channels(body)
    try:
        c = creators.create(body)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if c.get("channels"):
        profiles.refresh(c["id"], force=True)
    return {**c, "note": note} if note else c


@app.put("/api/creators/{cid}")
def edit_creator(cid: str, body: dict = Body(...)):
    _throttle("cedit:" + ctx.uid(), 60, 600)
    _channel_ok(body)
    note = _video_links_to_channels(body) if ("channel" in body or "channels" in body) else ""
    try:
        c = creators.update(cid, body)
    except KeyError:
        raise HTTPException(404, "No such creator")
    except ValueError as e:
        raise HTTPException(400, str(e))
    s = live.active_for(cid)
    if s:
        s.settings = c  # new settings apply to the running recording straight away
    if "channels" in body or "channel" in body:
        profiles.refresh(cid, force=True)
    if body.get("auto_watch") and c.get("auto_watch") and not s:
        live.check_now(cid)    # if they are live right now, recording starts within seconds
    return {**c, "note": note} if note else c


@app.post("/api/creators/{cid}/copy")
def copy_creator_settings(cid: str, body: dict = Body(...)):
    """This studio's settings into other studios of the same person: everything except the name, the channels and
    what happened there. Posting accounts too only with "accounts": true."""
    _throttle("cedit:" + ctx.uid(), 60, 600)
    to = body.get("to")
    if not isinstance(to, list) or not to or not all(isinstance(t, str) for t in to):
        raise HTTPException(400, "Pick at least one streamer to copy to.")
    if len(to) > creators.MAX_COPY_TARGETS:
        raise HTTPException(400, f"Copy to at most {creators.MAX_COPY_TARGETS} streamers at a time.")
    try:
        done = creators.copy_settings(cid, to, accounts=body.get("accounts") is True)
    except KeyError:
        raise HTTPException(404, "No such creator")
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not done:
        raise HTTPException(400, "Pick at least one other streamer to copy to.")
    for c in done:
        s = live.active_for(c["id"])
        if s:
            s.settings = c   # a recording that is running uses the new settings straight away
    return {"updated": len(done), "names": [c["name"] for c in done]}


# ---------------------------------------------------------------- drawing the webcam box by hand (Facecam split)
# For streams where the webcam is not found by itself: the page shows one still picture of a wide video and the person
# draws a rectangle over the webcam. Saved on the streamer (PUT /api/creators/{cid}, facecam_cam / facecam_game) or on
# one video (PUT /api/jobs/{jid}/webcam). Every route here answers only the owner: creators.get and jobs.get look in
# the asking person's own things, so anyone else gets "not found".
_frames: dict = {}                   # (owner, video, file time) -> (when made, JPEG bytes): a short cache
FRAME_KEEP = 300                     # seconds a still picture is kept in memory
FRAME_W = 1280                       # widest still picture sent (enough to see a small webcam clearly)


def _creator_or_404(cid: str) -> dict:
    c = creators.get(cid)
    if not c:
        raise HTTPException(404, "No such creator")
    return c


def _channel_video(c) -> str:
    """The newest finished video on one of this streamer's linked channels (the recording channel first), or ""."""
    chans = (c or {}).get("channels") or {}
    order = [c.get("channel")] + [v for v in chans.values() if v != c.get("channel")]
    for ch in [x for x in order if x]:
        try:
            got = media.newest_video(ch)
        except Exception:  # noqa: BLE001
            got = ""
        if got:
            return got
    return ""


def _latest_wide(cid: str):
    """(video, file, length) of this streamer's newest wide video or live recording that still has its file."""
    for job in jobs.list_jobs():
        if job.get("creator") == cid:
            got = jobs.wide_picture(job)
            if got:
                return (job, *got)
    return None


def _still(job: dict, src: Path, dur: float) -> Response:
    """One JPEG picture from the video, a little way in (the start is often a title card or a black screen)."""
    return _still_of(job["id"], src, dur)


def _still_of(name: str, src: Path, dur: float) -> Response:
    """_still for any file: `name` tells apart the things a picture is kept for (a video, a pasted link's piece)."""
    key = (ctx.uid(), name, str(src), src.stat().st_mtime)
    now = time.time()
    for k in [k for k, v in _frames.items() if now - v[0] > FRAME_KEEP]:
        _frames.pop(k, None)
    if key not in _frames:
        at = max(0.0, min(dur * 0.4, dur - 1)) if dur > 2 else 0.0
        cmd, flags = media.heavy(["ffmpeg", "-v", "error", "-ss", f"{at:.2f}", "-i", str(src), "-frames:v", "1",
                                  "-vf", f"scale='min({FRAME_W},iw)':-2", "-q:v", "4", "-f", "image2", "-c:v", "mjpeg", "pipe:1"])
        try:
            import subprocess
            p = subprocess.run(cmd, capture_output=True, timeout=60, creationflags=flags)
            pic = p.stdout if p.returncode == 0 and p.stdout[:2] == b"\xff\xd8" else b""
        except Exception:  # noqa: BLE001
            pic = b""
        if not pic:
            raise HTTPException(404, "Couldn't read a picture from this video. Upload a screenshot of the stream instead.")
        if len(_frames) > 40:
            _frames.pop(next(iter(_frames)), None)
        _frames[key] = (now, pic)
    return Response(_frames[key][1], media_type="image/jpeg", headers={"Cache-Control": "private, max-age=120"})


def _find_box(job: dict, src: Path, dur: float) -> dict:
    """Looks for the webcam in the video (slow: a few seconds to a minute) and answers {"cam": box or None}."""
    return _find_in(src, dur, job.get("width"), job.get("height"))


def _find_in(src: Path, dur: float, width, height) -> dict:
    _throttle("findcam:" + ctx.uid(), 10, 600, "That's a lot of searches in a short time. Wait a few minutes.")
    from . import facetrack, lanes
    if not facetrack.available():
        return {"cam": None, "note": "The face finder is not installed on this server. Draw the box by hand."}
    with lanes.render.turn(ctx.uid() or "-", live=False):   # reading frames is heavy: it waits for a free slot like a clip
        box = jobs.look_for_webcam(src, dur, width, height)
    return {"cam": box, "note": "" if box else "No steady webcam was found. Draw the box by hand."}


@app.get("/api/creators/{cid}/frame")
def creator_frame(cid: str):
    """One still picture (JPEG) of this streamer's newest wide video or recording, to draw the webcam box on."""
    _rate("media")
    c = _creator_or_404(cid)
    got = _latest_wide(cid)
    if got:
        return _still(*got)
    url = _channel_video(c)                 # nothing made here yet: the newest video on their linked channel
    if url:
        piece = _peek(url)
        return _still_of("peek:" + url, Path(piece["file"]), piece["dur"])
    raise HTTPException(404, "No wide video from this streamer yet. Upload a screenshot of the stream instead.")


@app.post("/api/creators/{cid}/find-webcam")
def creator_find_webcam(cid: str):
    """"Find it for me": looks for the webcam in this streamer's newest wide video. Nothing is saved."""
    c = _creator_or_404(cid)
    _need("webcam")
    got = _latest_wide(cid)
    if got:
        return _find_box(*got)
    url = _channel_video(c)
    if url:
        piece = _peek(url)
        return _find_in(Path(piece["file"]), piece["dur"], piece["w"], piece["h"])
    raise HTTPException(404, "No wide video from this streamer yet, so there is nothing to look in. Draw the box by hand.")


@app.get("/api/jobs/{jid}/frame")
def job_frame(jid: str):
    """One still picture (JPEG) of this video, to draw its webcam box on."""
    _rate("media")
    job = _job_or_404(jid)
    got = jobs.wide_picture(job)
    if not got:
        raise HTTPException(404, "This video has no wide picture to draw on.")
    return _still(job, *got)


@app.post("/api/jobs/{jid}/find-webcam")
def job_find_webcam(jid: str):
    job = _job_or_404(jid)
    _need("webcam")
    got = jobs.wide_picture(job)
    if not got:
        raise HTTPException(404, "This video has no wide picture to look in.")
    return _find_box(job, *got)


@app.put("/api/jobs/{jid}/webcam")
def job_webcam(jid: str, body: dict = Body(...)):
    """A webcam box drawn by hand on this one video: {"cam": box or null, "game": box or null}. It wins over a box
    that was found and over the streamer's own. The video's Facecam split clips are then made again with it (and
    clips whose split fell back to Soft fill get their split back). "cam": null forgets it: looked for again."""
    from . import facecam
    _need("webcam")
    _throttle("render:" + ctx.uid(), 20, 600, "That's a lot of re-makes in a short time. Wait a few minutes.")
    job = _job_or_404(jid)
    if int(job.get("height") or 0) >= int(job.get("width") or 0):
        raise HTTPException(400, "This video is already vertical, so it has no webcam corner to split.")
    try:
        cam, game = facecam.clean_box(body.get("cam")), facecam.clean_box(body.get("game"))
    except ValueError as e:
        raise HTTPException(400, str(e))
    with jobs._lock:
        if cam:
            job["webcam"] = {"cam": cam, "game": game, "how": "drawn"}
        else:
            job.pop("webcam", None)
    jobs.save(job)
    redo, busy = [], job.get("status") in ("queued", "running")
    if not busy and body.get("remake", True) is not False and not job.get("source_gone"):
        for c in list(job["clips"]):
            wants = c.get("layout") == "split" or "Facecam split" in (c.get("layout_note") or "")
            if c.get("kind") == "reel" or not wants or c.get("status") not in ("done", "error"):
                continue
            try:
                jobs.request_render(jid, c["id"], {"layout": "split"})
                redo.append(c["id"])
            except (jobs.Busy, ValueError, TypeError):
                continue
    ctx.bump()
    return {"webcam": job.get("webcam") or None, "remade": len(redo), "job": jobs.public(job)}


# ---------------------------------------------------------------- marking the webcam before a video starts
# The setup page (a pasted link or the person's own file) asks for the Facecam split's webcam box before anything is
# made. For a link, a few seconds of the video are fetched (studio/peek.py) to show one real picture and to look in;
# the person's own file never has to leave their browser for this: the page takes the picture from it and, for "Find
# it for me", sends a handful of small frames. Both need the account's Facecam split and webcam drawing ticks. Every
# piece belongs to the person who asked: nobody else can see it or look in it.
PEEK_LIMIT = (12, 600)               # links one person may fetch a piece of in ten minutes (a piece kept is free)
FIND_FRAMES = 16                     # frames "Find it for me" takes from the person's own file, at most
FRAME_BYTES = 700_000                # ...each at most this big (a JPEG about 960 pixels wide is far smaller)
PEEK_FAIL = ("Couldn't take a picture from this video. It may be private, members-only, age-restricted or refused "
             "the download. Upload a screenshot instead, or let the webcam be found when the video starts.")


def _peek_url(body: dict) -> str:
    _need("split")
    _need("webcam")
    url = str((body or {}).get("url", "")).strip()[:500]
    if not media.site_allowed(url):
        raise HTTPException(400, "Paste a full link to a YouTube, Twitch, Kick or Bilibili video.")
    return _expand(url)


def _peek(url: str) -> dict:
    """The piece of this link for the person asking (studio/peek.py): fetched now, waiting for a free slot like a
    clip, or the one fetched a moment ago. Plain errors only."""
    from . import lanes, peek
    piece = peek.cached(ctx.uid(), url)
    if not piece:
        _throttle("peek:" + ctx.uid(), *PEEK_LIMIT, "That's a lot of pictures in a short time. Wait a few minutes.")
        try:
            media.check_youtube(url)
            seen = media._PREVIEWS.get(url) or _lookup(media.preview, url)
            with lanes.render.turn(ctx.uid() or "-", live=False):
                piece = peek.get(ctx.uid(), url, float(seen.get("duration") or 0), bool(seen.get("is_live")))
        except HTTPException:
            raise
        except media.YouTubeBlocked as e:
            raise HTTPException(503, str(e))
        except peek.Refused as e:
            raise HTTPException(422, str(e))
        except Exception as e:  # noqa: BLE001 - private, removed, refused, too slow: one plain answer
            from . import reach
            raise HTTPException(422, str(e) if isinstance(e, reach.GeoBlocked) else PEEK_FAIL)
    if piece["h"] >= piece["w"]:
        raise HTTPException(400, "This video is already vertical, so it has no webcam corner to split.")
    return piece


@app.post("/api/setup/frame")
def setup_frame(body: dict = Body(...)):
    """One still picture (JPEG) of a pasted link, before the video is started, to mark the webcam box on."""
    _rate("media")
    url = _peek_url(body)
    piece = _peek(url)
    return _still_of("peek:" + url, Path(piece["file"]), piece["dur"])


@app.post("/api/setup/find-webcam")
def setup_find_webcam(body: dict = Body(...)):
    """"Find it for me" on the setup page, for a pasted link: looks in its piece. Nothing is saved."""
    url = _peek_url(body)
    piece = _peek(url)
    return _find_in(Path(piece["file"]), piece["dur"], piece["w"], piece["h"])


@app.post("/api/setup/find-webcam-frames")
def setup_find_webcam_frames(frames: list[UploadFile] = File(...)):
    """"Find it for me" on the setup page, for the person's own file: the page sends a few frames (JPEG) taken a
    second or two apart, and the webcam is looked for in them the same way as in a video. Nothing is kept."""
    _need("split")
    _need("webcam")
    if not 4 <= len(frames) <= FIND_FRAMES:
        raise HTTPException(400, f"Send between 4 and {FIND_FRAMES} pictures.")
    pics = []
    for f in frames:
        data = f.file.read(FRAME_BYTES + 1)
        if len(data) > FRAME_BYTES or data[:2] != b"\xff\xd8":
            raise HTTPException(400, "Those pictures can't be read. Try again, or draw the box by hand.")
        pics.append(data)
    _throttle("findcam:" + ctx.uid(), 10, 600, "That's a lot of searches in a short time. Wait a few minutes.")
    from . import facecam, facetrack, lanes
    if not facetrack.available():
        return {"cam": None, "note": "The face finder is not installed on this server. Draw the box by hand."}
    import cv2
    import numpy as np
    imgs = []
    for data in pics:
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if img is None or img.shape[0] < 16 or img.shape[1] < 16:
            raise HTTPException(400, "Those pictures can't be read. Try again, or draw the box by hand.")
        if img.shape[0] >= img.shape[1]:
            raise HTTPException(400, "This video is already vertical, so it has no webcam corner to split.")
        if not imgs and img.shape[1] > facecam.SCAN_W:      # read at the face finder's usual width
            img = cv2.resize(img, (facecam.SCAN_W, max(16, int(round(img.shape[0] * facecam.SCAN_W / img.shape[1])))))
        elif imgs and img.shape != imgs[0].shape:            # all one size, as the frames are compared with each other
            img = cv2.resize(img, (imgs[0].shape[1], imgs[0].shape[0]))
        imgs.append(img)
    with lanes.render.turn(ctx.uid() or "-", live=False):
        try:
            box = facecam.locate([facecam._grey_small(i) for i in imgs], [facetrack._faces(i) for i in imgs])
        except Exception:  # noqa: BLE001 - the finder is a help: trouble means "draw it by hand"
            box = None
    return {"cam": box, "note": "" if box else "No steady webcam was found. Draw the box by hand."}


@app.post("/api/creators/{cid}/live")
def go_live(cid: str, body: dict = Body(default={})):
    _need("live")
    _need_verified()
    _credits()
    try:
        c = creators.get(cid)
    except ValueError:
        c = None
    if not c:
        raise HTTPException(404, "No such creator")
    # the stream the user is watching, else where they are live right now, else the channel chosen in Setup
    on_air = [p["channel"] for k, p in (c.get("profiles") or {}).items() if p.get("live") and c["channels"].get(k) == p.get("channel")]
    asked = str((body or {}).get("channel") or "")
    url = asked if asked in c["channels"].values() else c["channel"] if c["channel"] in on_air or not on_air else on_air[0]
    try:
        return jobs.public(live.start_session(c, url))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/live/{jid}/stop")
def stop_live(jid: str):
    s = live.mine(jid)
    if not s:
        raise HTTPException(404, "This recording has already ended")
    s.stop()
    return {"ok": True}


@app.post("/api/live/{jid}/clip")
def clip_now(jid: str, body: dict = Body(...)):
    s = live.mine(jid)
    if not s or s.ended:
        raise HTTPException(404, "This recording has already ended")
    _throttle("clipnow:" + ctx.uid(), 6, 60, "Give it a moment: your last clips are still being made.")
    if len(s.manual) >= 3:
        raise HTTPException(429, "Give it a moment: your last clips are still being made.")
    try:
        s.clip_last(max(5, min(180, float(body.get("seconds", 30)))))
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


# ================================================================ plans (studio/plans.py)


@app.get("/api/edit")
def my_edit():
    """How this person's new clips are edited (the "Auto edit" page)."""
    from . import edl
    return {"edit": edl.prefs(ctx.uid()), "speeds": list(edl.SPEEDS)}


@app.put("/api/edit")
def save_edit(body: dict = Body(...)):
    from . import edl
    _throttle("edit:" + ctx.uid(), 60, 600)
    try:
        return {"edit": edl.save(body, ctx.uid()), "speeds": list(edl.SPEEDS)}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/my-usage")
def my_usage():
    """Everything this account uses against its limits: storage, live streams, videos today, kept days."""
    from . import plans
    uid = ctx.uid()
    cur = plans.of(uid)
    lim = plans.limits(cur["plan"])
    total = 0
    for root, _dirs, files in os.walk(config.user_dir(uid)):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    cap = _room(uid)
    n_streams, _plan, hours = live.plan_streams(uid)
    unl = bool(cur["plan"].get("unlimited"))
    return JSONResponse({
        "plan": cur["plan"].get("name"), "unlimited": unl, "renews_at": cur["renews_at"],
        "storage": {"used": total, "cap": None if cap >= 1e15 else cap},
        "streams": {"now": len(live.active_mine()), "cap": None if unl else n_streams, "hours": hours},
        "videos_today": {"now": jobs.made_today(uid), "cap": None if unl else lim["daily_videos"]},
        "videos_month": {"now": jobs.made_month(uid), "cap": None if unl else lim.get("monthly_videos")},
        "keep_days": lim["keep_days"]}, headers={"Cache-Control": "no-store"})


# ================================================================ AI usage
# ---------------------------------------------------------------- Schedule (studio/schedule.py)
@app.get("/api/schedule")
def schedule_list():
    from . import schedule
    _need("schedule")
    return schedule.items()


@app.get("/api/schedule/{jid}")
def schedule_video(jid: str):
    from . import schedule
    _need("schedule")
    try:
        job = schedule.get_video(jid)
    except schedule.Refused as e:
        raise HTTPException(404, str(e))
    return {"post_video": jobs.public(job), "warnings": schedule.warnings(job)}


@app.post("/api/schedule/{jid}/captions")
def schedule_captions(jid: str, body: dict = Body(...)):
    from . import schedule
    _need("schedule")
    _throttle("schedcap:" + ctx.uid(), 30, 600)
    try:
        return schedule.captions(jid, str(body.get("caption") or ""), str(body.get("title") or ""), body.get("platforms") or [])
    except schedule.Refused as e:
        raise HTTPException(404, str(e))


@app.post("/api/schedule/content")
def schedule_content(kind: str = Form(...), request_id: str = Form(...), text: str = Form(""), link: str = Form(""),
                     at: str = Form(""), permission: bool = Form(False), targets: list[str] = Form(...),
                     photo: UploadFile | None = File(None)):
    from . import schedule
    _need_verified()
    _need("schedule")
    _throttle("schedcontent:" + ctx.uid(), 30, 600)
    image = b""
    if photo is not None:
        image = photo.file.read(schedule.PHOTO_BYTES + 1)
        if len(image) > schedule.PHOTO_BYTES:
            raise HTTPException(413, "Choose a photo under 8 MB.")
        if not image:
            raise HTTPException(400, "The photo is empty.")
        _quota()
        uid = ctx.uid()
        if _disk.get(uid, (0, 0))[1] + _uploading(uid) + len(image) > _room(uid):
            raise HTTPException(507, _full_msg(uid))
    try:
        made = schedule.create_content(kind, text, link, image, permission, targets, at, request_id)
    except schedule.Refused as exc:
        raise HTTPException(400, str(exc)) from exc
    if photo is not None:
        _disk.pop(ctx.uid(), None)
    return {"scheduled": made}


@app.post("/api/schedule/{jid}")
def schedule_post(jid: str, body: dict = Body(...)):
    from . import schedule
    _need("schedule")
    _throttle("sched:" + ctx.uid(), 60, 600)
    try:
        made = schedule.schedule(jid, str(body.get("title") or ""), body.get("items") or [])
    except schedule.Refused as e:
        raise HTTPException(400, str(e))
    return {"scheduled": len(made)}


@app.put("/api/posts/{pid}/time")
def post_time(pid: str, body: dict = Body(...)):
    from . import schedule
    try:
        p = schedule.move(pid, float(body.get("at") or 0))
    except (schedule.Refused, ValueError, TypeError) as e:
        raise HTTPException(400, str(e) or "That time isn't valid.")
    return {"id": p["id"], "due_at": p["due_at"]}


@app.get("/api/views")
def views_report(days: int = 30):
    """Views of this person's posted clips: by studio, live stream, video, clip, platform and day (studio/views.py)."""
    from . import views
    _need("analytics")
    _rate("views")
    return views.report(int(days))


@app.get("/api/usage")
def ai_usage():
    return usage.summary({c["id"]: c["name"] for c in creators.all_creators()})


# ---------------------------------------------------------------- the AI key and model, set from the dashboard
# Only the owner reaches these. The key is never sent back to the page.
def _ai_error(e) -> str:
    return safe.friendly(e, 300).replace(ai.key() or "\0", "<key>")


def _ai_settings(request: Request):
    """Whose AI settings this request is about: the server's for the owner, their own for an account on a plan that
    brings its own key. Anyone else has no AI settings to see ("not found")."""
    from . import plans
    me_ = _me(request)
    if me_.is_admin:
        return ai.server_settings()
    if plans.own_key(me_.id):
        return ai.account_settings(me_.id)
    raise HTTPException(404)


@app.get("/api/ai")
def ai_get(request: Request):
    with _ai_settings(request):
        return ai.public()


@app.put("/api/ai")
def ai_put(request: Request, body: dict = Body(...)):
    k = body.get("key")
    try:
        with _ai_settings(request):
            out = ai.save(body.get("provider"), body.get("models"), body.get("base_url") or "",
                          None if k is None or (isinstance(k, str) and not k.strip() and not body.get("remove_key")) else str(k))
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))
    me_ = _me(request)
    if me_.is_admin:                      # the server's own engine: noted in the record of changes, never with the key
        from .setup_api import _note
        _note(me_, "ai:settings", f"{out.get('label') or out.get('provider')}: {', '.join(out.get('models') or []) or 'no model'}"
                                  + ("; key saved" if isinstance(k, str) and k.strip() else ""))
    usage.forget_all()
    ctx.bump()
    return out


@app.post("/api/ai/off")
def ai_off(request: Request):
    """Events finding without AI: moments are picked by loudness, pace, key phrases and strong openings."""
    with _ai_settings(request):
        out = ai.switch_off()
    usage.forget_all()
    ctx.bump()
    return out


@app.post("/api/ai/models")
def ai_models(request: Request, body: dict = Body(default={})):
    scope = _ai_settings(request)
    _throttle("aimodels:" + ctx.uid(), 30, 600)
    try:
        with scope:
            return {"models": ai.list_models(body.get("provider"), body.get("base_url"), body.get("key"))}
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "The service did not give its list of models. Check the key, or type the model yourself. " + _ai_error(e)[:160])


@app.post("/api/ai/test")
def ai_test(request: Request):
    scope = _ai_settings(request)
    _throttle("aitest:" + ctx.uid(), 20, 600)
    try:
        with scope:
            return ai.test()
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "The AI did not answer: " + _ai_error(e))


# ================================================================ posting, accounts, settings
@app.get("/api/overview")
def overview():
    return posting.overview()


@app.get("/api/settings")
def get_settings():
    return accounts.public_settings()


@app.put("/api/settings")
def put_settings(body: dict = Body(...)):
    try:
        accounts.save_settings(body)
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))
    return accounts.public_settings()


@app.get("/api/accounts")
def list_accounts():
    return accounts.list_accounts()


# ---------------------------------------------------------------- Test connection (studio/acctest.py)
# Read-only checks that a connected account can post, run with the account's own sign-in and app. Owner only (the
# account is looked up for whoever is signed in), never by API key (integrations.KEY_FORBIDDEN), Origin checked by the gate.
@app.post("/api/accounts/test")
def accounts_test_all(request: Request, platform: str = ""):
    if platform not in accounts.PLATFORM_NAMES:
        raise HTTPException(404, "Unknown platform.")
    _throttle("acctest:" + ctx.uid(), 10, 600, "Too many connection tests. Wait a few minutes.")
    admin = bool(getattr(_me(request), "is_admin", False))
    out = []
    for acc in [x for x in accounts._all() if x["platform"] == platform][:20]:
        res = acctest.run(acc, admin)
        accounts.save_test(acc, res)
        out.append(res)
    return {"results": out}


@app.post("/api/accounts/{aid}/test")
def account_test(request: Request, aid: str):
    acc = accounts.get(aid)
    if not acc:
        raise HTTPException(404, "That account isn't connected.")
    _throttle("acctest:" + ctx.uid(), 10, 600, "Too many connection tests. Wait a few minutes.")
    res = acctest.run(acc, bool(getattr(_me(request), "is_admin", False)))
    accounts.save_test(acc, res)
    return res


@app.get("/api/accounts/bilibili")
def bilibili_posting_info():
    """What the Bilibili card needs: the categories, whether the official Connect works on this server, and whether
    the cookie way may be used (admin switch and plan tick). Never a token or a cookie."""
    from . import bilipost
    return {"categories": [{"id": t, "name": n} for t, n in bilipost.CATEGORIES],
            "official": accounts.can_connect("bilibili"), "no_app": bilipost.NO_APP,
            "cookie": bilipost.cookie_allowed(ctx.uid()), "cookie_warning": bilipost.COOKIE_WARNING,
            "limits": {"title": bilipost.TITLE_MAX, "tags": bilipost.TAGS_MAX, "tag_len": bilipost.TAG_LEN,
                       "desc": bilipost.DESC_MAX}}


@app.post("/api/accounts/bilibili/cookie")
def bilibili_cookie_add(request: Request, body: dict = Body(...)):
    """Add a Bilibili account (or give one a new cookie) from the person's own pasted SESSDATA and bili_jct. The cookie
    is kept with the account and never sent back; the answer is the account as the list shows it."""
    from . import bilipost
    _throttle("blcookie:" + ctx.uid(), 10, 600, "Too many tries. Wait a few minutes.")
    try:
        acc = bilipost.add_cookie_account(ctx.uid(), body.get("sessdata"), body.get("bili_jct"))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(422, f"Couldn't check the cookie with Bilibili: {acctest.scrub(e)[:200]}")
    tested = accounts.get(acc["id"])
    if tested:
        try:
            accounts.save_test(tested, acctest.run(tested, bool(getattr(_me(request), "is_admin", False))))
        except Exception:  # noqa: BLE001 - the account is added either way
            pass
    return next((a for a in accounts.list_accounts() if a["id"] == acc["id"]), {"id": acc["id"]})


@app.put("/api/accounts/{aid}/bilibili")
def bilibili_choices(aid: str, body: dict = Body(...)):
    """One Bilibili account's choices: its category (tid) and whether clips are marked original or repost."""
    from . import bilipost
    acc = accounts.get(aid)
    if not acc or acc.get("platform") != "bilibili":
        raise HTTPException(404, "That Bilibili account isn't connected.")
    try:
        return bilipost.save_choices(acc, body or {})
    except (TypeError, ValueError) as e:
        raise HTTPException(400, str(e) or "Pick a category from the list.")


@app.get("/api/accounts/{aid}/test")
def account_test_last(aid: str):
    acc = accounts.get(aid)
    if not acc or not isinstance(acc.get("last_test"), dict):
        raise HTTPException(404, "Not tested yet.")
    return acc["last_test"]


@app.delete("/api/accounts/{aid}")
def remove_account(aid: str):
    accounts.remove(aid)
    return {"ok": True}


# ---------------------------------------------------------------- connecting YouTube, Instagram and TikTok
# Connect sends the browser to the platform's own sign-in page; the platform sends it back here, and the person lands
# on Settings, Connected apps, with the account added (or a message saying what went wrong).
def _back(**q):
    from urllib.parse import urlencode as _ue
    return RedirectResponse("/app/settings/apps?" + _ue(q), 303)


@app.get("/oauth/{platform}/start")
def connect_start(platform: str, via: str = ""):
    """via=facebook (Instagram only): "Continue with Facebook", through the Facebook app and its redirect address."""
    if platform not in accounts.PLATFORM_NAMES:
        raise HTTPException(404)
    via = "facebook" if via == "facebook" and platform == "instagram" else ""
    try:
        url = accounts.connect_url(platform, via)
    except ValueError as e:
        print(f"[connect] {platform}{' via facebook' if via else ''} could not start: {str(e)[:200]}", flush=True)
        return _back(connect_error=str(e))
    print(f"[connect] {platform}{' via facebook' if via else ''} started", flush=True)
    return RedirectResponse(url, 303)


@app.get("/oauth/{platform}/callback")
def connect_callback(request: Request, platform: str, code: str = "", state: str = "", error: str = "", error_description: str = "",
                     error_reason: str = ""):
    if platform not in accounts.PLATFORM_NAMES:
        raise HTTPException(404)
    # Instagram through Facebook comes back on the Facebook address: call it Instagram in what the person reads
    name = "Instagram" if platform == "facebook" and accounts.state_kind(state) == "ig_fb" else accounts.PLATFORM_NAMES[platform]
    kind = accounts.state_kind(state) or platform
    if error or not code:
        why = "you cancelled" if error in ("access_denied",) or error_reason == "user_denied" else (error_description or error or "no sign-in code came back")
        print(f"[connect] {kind} came back without a sign-in: {acctest.scrub(why)[:200]}", flush=True)
        return _back(connect_error=f"{name} was not connected: {why[:160]}.", platform=platform)
    try:
        _throttle("connect:" + ctx.uid(), 30, 600)
        acc = accounts.connect_finish(platform, code, state)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        print(f"[connect] {kind} failed: {acctest.scrub(e)[:300]}", flush=True)
        return _back(connect_error=f"{name} was not connected: {acctest.scrub(e)[:600]}", platform=platform)
    print(f"[connect] {kind} ok: {acc.get('platform')} {str(acc.get('name'))[:60]}", flush=True)
    tested = accounts.get(acc["id"])                       # test it straight away; the page shows the result
    if tested:
        try:
            accounts.save_test(tested, acctest.run(tested, bool(getattr(_me(request), "is_admin", False))))
        except Exception:  # noqa: BLE001 - the account is connected either way
            tested = None
    return _back(connected=acc.get("platform") or platform, name=acc["name"], **({"tested": acc["id"]} if tested else {}))


@app.get("/pub/{token}.mp4")
def public_clip(token: str):
    return _public_post_media(token, ".mp4", "video/mp4")


@app.get("/pub/{token}.jpg")
def public_photo(token: str):
    return _public_post_media(token, ".jpg", "image/jpeg")


def _public_post_media(token: str, extension: str, content_type: str):
    """One file for a publishing platform, available until its signed link expires."""
    got = accounts.read_clip_link(token)
    if not got:
        raise HTTPException(404)
    uid, job_id, name = got
    if not name.endswith(extension):
        raise HTTPException(404)
    with ctx.as_user(uid):
        job = jobs.get(job_id) if re.fullmatch(r"[\w\-]{8,60}", job_id) else None
        f = Path(job["dir"]) / "clips" / name if job else None
    if not f or not f.is_file():
        raise HTTPException(404)
    return FileResponse(f, media_type=content_type, headers={"Cache-Control": "private, no-store"})


@app.get("/api/apps")
def apps_get(request: Request):
    _admin(request)
    return accounts.apps_public()


@app.put("/api/apps")
def apps_put(request: Request, body: dict = Body(...)):
    _admin(request)
    try:
        return accounts.save_app(str(body.get("platform", "")), body.get("client_id"), body.get("client_secret"))
    except ValueError as e:
        raise HTTPException(400, str(e))


# ---------------------------------------------------------------- each user's own app with a platform ("bring your own app")
# Any signed-in user may register their own app with YouTube, Instagram, TikTok or Facebook and paste its id and
# secret here. It is used for their Connect and posting only, and the secret is never sent back to any page.
def _own_platform(platform: str) -> str:
    if platform not in accounts.PLATFORM_NAMES:
        raise HTTPException(404, "Unknown platform.")
    return platform


@app.get("/api/my-apps")
def my_apps_get():
    return accounts.my_apps_public(ctx.uid())


@app.put("/api/my-apps/{platform}")
def my_apps_put(platform: str, body: dict = Body(...)):
    _own_platform(platform)
    _throttle("myapps:" + ctx.uid(), 20, 600, "Too many changes to your apps. Wait a few minutes.")
    try:
        return accounts.save_own_app(ctx.uid(), platform, body.get("client_id"), body.get("client_secret"))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/my-apps/{platform}")
def my_apps_delete(platform: str):
    _own_platform(platform)
    _throttle("myapps:" + ctx.uid(), 20, 600, "Too many changes to your apps. Wait a few minutes.")
    return accounts.remove_own_app(ctx.uid(), platform)


@app.post("/api/my-apps/{platform}/test")
def my_apps_test(platform: str):
    _own_platform(platform)
    _throttle("myapps-test:" + ctx.uid(), 10, 600, "Too many checks. Wait a few minutes.")
    try:
        return accounts.check_own_app(ctx.uid(), platform)
    except ValueError as e:
        raise HTTPException(400, str(e))


# ---------------------------------------------------------------- each user's own keys ("bring your own key")
# Any signed-in user may add their own key for the AI, cloud speech, ElevenLabs dubbing and the fast dub's voice
# service. Their work then uses it. Keys are kept in their own folder and never sent
# back (studio/mykeys.py). API keys cannot reach these (integrations.KEY_FORBIDDEN); the gate checks the Origin.
MY_KEYS = ("ai", "stt", "dub", "tts")


NO_OWN_KEYS = "Keys are added in Settings, Models and Settings, Dubbing."


def _my_key(which: str) -> str:
    """Own keys were removed: every change or test is refused with a plain message (saved ones are ignored)."""
    raise HTTPException(410, NO_OWN_KEYS)


def _key_change(which: str):
    _throttle(f"mykeys:{which}:" + ctx.uid(), 20, 600, "Too many changes to your keys. Wait a few minutes.")


@app.get("/api/my-keys")
def my_keys_get():
    raise HTTPException(410, NO_OWN_KEYS)


@app.put("/api/my-keys/{which}")
def my_keys_put(which: str, body: dict = Body(...)):
    from . import cloud_asr, dub, mykeys
    _my_key(which)
    _key_change(which)
    uid = ctx.uid()
    k = body.get("key")
    k = None if k is None or (isinstance(k, str) and not k.strip()) else str(k)
    try:
        if which == "ai":
            with ai.account_settings(uid):
                ai.save(body.get("provider"), body.get("models"), body.get("base_url") or "", k)
            usage.forget(uid)
        elif which == "stt":
            if str(body.get("provider") or "").strip().lower() not in cloud_asr.PROVIDERS:
                raise ValueError("Choose one of the speech services in the list.")
            with ai.account_settings(uid):
                cloud_asr.save(body.get("provider"), body.get("model"), body.get("base_url") or "", k, body.get("language") or "")
        elif which == "dub":
            mykeys.save_elevenlabs(uid, k)
        else:
            mykeys.save_tts(uid, body.get("base_url"), body.get("model"), k, body.get("voices"))
    except (ValueError, TypeError, dub.Refused) as e:
        raise HTTPException(400, str(e))
    ctx.bump()
    return mykeys.public(uid)


@app.delete("/api/my-keys/{which}")
def my_keys_delete(which: str):
    from . import cloud_asr, mykeys
    _my_key(which)
    _key_change(which)
    uid = ctx.uid()
    if which == "ai":
        ai.remove_own(uid)
        usage.forget(uid)
    elif which == "stt":
        cloud_asr.remove_own(uid)
    else:
        mykeys.remove(uid, "elevenlabs" if which == "dub" else "tts")
    ctx.bump()
    return mykeys.public(uid)


@app.post("/api/my-keys/{which}/test")
def my_keys_test(which: str):
    from . import cloud_asr, dub, fast_dub, mykeys
    _my_key(which)
    _throttle("mykeys-test:" + ctx.uid(), 10, 600, "Too many checks. Wait a few minutes.")
    uid = ctx.uid()
    try:
        if which == "ai":
            if not ai.saved_own(uid):
                raise ValueError("Save your own AI key first.")
            with ai.account_settings(uid):
                r = ai.test()
            return {"ok": True, "message": f"Your AI service answered ({r['model']})."}
        if which == "stt":
            if not cloud_asr.saved_own(uid):
                raise ValueError("Save your own speech key first.")
            with ai.account_settings(uid):
                r = cloud_asr.test()
            return {"ok": True, "message": f"Your speech service answered ({r['model']})."}
        if which == "dub":
            key = mykeys.elevenlabs(uid)
            if not key:
                raise ValueError("Save your ElevenLabs key first.")
            r = dub.test_key(key)
            return {"ok": True, "message": "ElevenLabs accepted your key." + (" " + r["note"] if r.get("note") else "")}
        st = mykeys.tts(uid)
        if not st:
            raise ValueError("Save your voice service first.")
        r = fast_dub.test_key(st)
        return {"ok": True, "message": f"Your voice service read a test word with the voice {r['voice']}."}
    except ValueError as e:
        if isinstance(e, dub.Refused):
            raise HTTPException(502, str(e))
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001 - an own service's answer is never shown back: only its status
        m = re.search(r"HTTP \d{3}", str(e))
        what = {"ai": "Your AI service", "stt": "Your speech service"}.get(which, "The service")
        raise HTTPException(502, f"{what} did not accept the test" + (f" ({m.group(0)})" if m else "")
                            + ". Check the key, the model and the address.")


@app.post("/api/my-keys/ai/models")
def my_keys_models(body: dict = Body(default={})):
    _my_key("ai")
    _throttle("mykeys-models:" + ctx.uid(), 30, 600)
    try:
        with ai.account_settings(ctx.uid()):
            return {"models": ai.list_models(body.get("provider"), body.get("base_url"), body.get("key"))}
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        m = re.search(r"HTTP \d{3}", str(e))
        raise HTTPException(502, "The service did not give its list of models" + (f" ({m.group(0)})" if m else "")
                            + ". Check the key, or type the model yourself.")


@app.post("/api/posts")
def add_posts(body: dict = Body(...)):
    job = jobs.get(str(body.get("job")))
    clip = next((c for c in job["clips"] if c["id"] == body.get("clip")), None) if job else None
    if not clip or clip.get("status") != "done":
        raise HTTPException(404, "That clip is not ready")
    from . import adult
    if adult.flagged(clip):
        raise HTTPException(409, adult.REFUSED)
    at = None
    if not body.get("now") and body.get("at") not in (None, ""):        # a day and time the person picked
        try:
            at = float(body.get("at"))
        except (TypeError, ValueError):
            raise HTTPException(400, "That time isn't valid.")
        if not (time.time() - 120 <= at <= time.time() + 120 * 86400):
            raise HTTPException(400, "Pick a time from now to 120 days ahead.")
    made = posting.enqueue(job, clip, [str(a) for a in body.get("accounts", [])][:20], now=bool(body.get("now")), at=at)
    if not made:
        raise HTTPException(400, "Nothing was queued. Pick at least one account this clip has not already gone to.")
    return {"queued": len(made), "warning": posting.qa_warning(clip)}      # failed the quality check: still sent, with a word


@app.post("/api/posts/{pid}/{action}")
def post_action(pid: str, action: str):
    try:
        {"cancel": posting.cancel, "retry": posting.retry}[action](pid)
    except KeyError:
        raise HTTPException(404)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.post("/api/alerts/test")
def test_alert():
    if not alerts.configured():
        raise HTTPException(400, "Save a Discord webhook or Telegram details first.")
    auth_problem = None
    try:
        auth.throttle("alert:" + ctx.uid(), 10, 600)
    except auth.AuthError as e:
        auth_problem = str(e)
    if auth_problem:
        raise HTTPException(429, auth_problem)
    problems = alerts.send("Syno Clips: test message. Alerts are working.")
    if problems:
        raise HTTPException(400, "; ".join(problems))
    return {"ok": True}


# ================================================================ admin (only accounts marked as admin in the database)
# The gate above already answers "not found" to everyone else; each route checks again so neither can be forgotten.


def main():
    print(f"\n  Syno Clips is running:  {config.PUBLIC_URL}\n")
    if config.HTTPS or config.HOST not in ("127.0.0.1", "localhost", "::1"):
        print("  Other devices on the network can open it: they sign in with the email and password chosen at set-up.\n",
              flush=True)
    if config.env("SYNOFEX_AUTO_RELOAD") == "1":
        # restart by itself whenever the server code changes (pages in web/ never need a restart)
        uvicorn.run("studio.server:app", host=config.HOST, port=config.PORT, log_level="warning", backlog=4096, reload=True,
                    server_header=False,
                    reload_dirs=[str(config.ROOT / "studio")], reload_includes=["*.py"],
                    proxy_headers=bool(config.env("SYNOFEX_TRUST_PROXY")), forwarded_allow_ips="*")
        return
    uvicorn.run(app, host=config.HOST, port=config.PORT, log_level="warning", backlog=4096, server_header=False,
                proxy_headers=bool(config.env("SYNOFEX_TRUST_PROXY")), forwarded_allow_ips="*")


if __name__ == "__main__":
    main()
