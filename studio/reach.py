"""How this server reaches YouTube.

YouTube often refuses servers that live in a data centre ("Sign in to confirm you're not a bot"). Nothing is wrong
with the app when that happens: YouTube has decided not to answer that address. The fix is to send YouTube
requests out through another address, a proxy. The owner saves one or more in Settings (or sets
SYNOFEX_YT_PROXY in .env, separated by commas).

Each YouTube request is tried on the routes in turn: straight from this server first, then each proxy. A route
YouTube refuses rests for a while, so it is not tried again on every request, and the proxies take turns so the
work is spread over all of them. Only YouTube uses them. Twitch, Kick, Bilibili and uploaded files never do.

Some channels are blocked by YouTube in the server's own country ("not available in your country", in India often
"because of an order from the government"). For those, the country proxies (Settings, Proxies, or
SYNOFEX_GEO_PROXIES in .env) are tried one at a time, and the one that works is remembered for that channel."""
import json
import os
import re
import threading
import time
from urllib.parse import urlsplit, urlunsplit

from . import atomic, config

REST = 10 * 60               # a refused route is left alone this long
DIRECT_REST = 6 * 3600       # with proxies saved, the server's own address is tried again only now and then
MAX_PROXIES = 20
SCHEMES = ("http", "https", "socks5", "socks5h", "socks4", "socks4a")
HIDDEN = "•••"
BLOCKED = ("YouTube isn't letting Syno Clips download videos right now. Upload the video file instead, or use a "
           "Twitch, Kick or Bilibili link. You can retry this link when YouTube access returns.")
_BOT_CHECK = re.compile(r"not a bot|confirm you.?re not|sign in to confirm(?! your age)", re.I)
# YouTube answering "too many requests" (HTTP 429) to one address. Only the transcript fetch moves on to the next
# route for it (run(..., busy_next=True)); everything else treats it as before.
_BUSY = re.compile(r"\b429\b|too many requests", re.I)
_PROXY_DOWN = re.compile(r"proxy|tunnel connection failed|socks|407|remote end closed connection|connection (refused|reset|aborted)|timed out|unable to connect|name resolution|name or service not known|getaddrinfo failed", re.I)

REVIVE_GAP = 60             # our own WARP proxies are brought back at most once a minute
RING_WAIT = 75              # how long a WARP proxy may take to sign up again for a new address

_lock = threading.Lock()
_saved = {"at": None, "data": {}}
_resting: dict = {}          # route ("" is this server's own address) -> rests until
_turn = [0]
_revive_lock = threading.Lock()
_revived = [0.0]             # when our WARP proxies were last brought back


class YouTubeBlocked(RuntimeError):
    pass


def is_youtube(url: str) -> bool:
    host = (urlsplit((url or "").strip()).hostname or "").lower()
    return host in ("youtube.com", "youtu.be") or host.endswith((".youtube.com", ".youtu.be"))


# ---------------------------------------------------------------- what is saved
def _file():
    return config.DATA_DIR / "youtube.json"


def _read() -> dict:
    f = _file()
    try:
        at = f.stat().st_mtime_ns
    except OSError:
        at = 0
    if _saved["at"] != at:
        try:
            data = json.loads(f.read_text(encoding="utf-8")) if at else {}
        except (OSError, ValueError):
            data = {}
        _saved.update(at=at, data=data if isinstance(data, dict) else {})
    return _saved["data"]


def _clean(p: str) -> str:
    """One proxy address, checked. Raises ValueError in plain words."""
    p = str(p or "").strip()
    if not p:
        return ""
    if len(p) > 300 or re.search(r"\s", p):
        raise ValueError("A proxy address has no spaces: http://name:password@host:port")
    if "://" not in p:
        p = "http://" + p
    try:
        u = urlsplit(p)
        port = u.port
    except ValueError:
        raise ValueError(f"This proxy address is not valid: {mask(p)}")
    if u.scheme.lower() not in SCHEMES or not u.hostname or not port:
        raise ValueError("Write each proxy as http://name:password@host:port (socks5:// also works).")
    return urlunsplit((u.scheme.lower(), u.netloc, "", "", ""))


def mask(p: str) -> str:
    """The address with its password hidden: what Settings shows and what goes in the record of changes."""
    try:
        u = urlsplit(p)
        if u.password:
            host = u.hostname + (f":{u.port}" if u.port else "")
            return urlunsplit((u.scheme, f"{u.username or ''}:{HIDDEN}@{host}", "", "", ""))
    except ValueError:
        return "(not valid)"
    return p


def _from_env() -> list:
    out = []
    for p in os.environ.get("SYNOFEX_YT_PROXY", "").split(","):
        try:
            p = _clean(p)
        except ValueError:
            continue
        if p and p not in out:
            out.append(p)
    return out


def settings() -> dict:
    """The proxies in use and whether YouTube always goes through them. Saved in Settings, or else .env."""
    d = _read()
    here = "proxies" in d
    return {"proxies": list(d.get("proxies") or []) if here else _from_env(), "always": bool(d.get("always")),
            "saved_here": here}


def save(proxies, always=False) -> dict:
    """Save the list from Settings. A line that still shows a hidden password keeps the saved password."""
    if not isinstance(proxies, (list, tuple)):
        raise ValueError("Send the proxies as a list.")
    known = {mask(p): p for p in settings()["proxies"]}
    out = []
    for p in proxies:
        p = str(p or "").strip()
        p = known.get(p) or p
        if HIDDEN in p:
            raise ValueError("Type that proxy's password again: it was not saved before.")
        p = _clean(p)
        if p and p not in out:
            out.append(p)
    if len(out) > MAX_PROXIES:
        raise ValueError(f"Up to {MAX_PROXIES} proxies can be saved.")
    with _lock:
        f = _file()
        atomic.write_json(f, {"proxies": out, "always": bool(always) and bool(out)}, mode=0o600)
        _saved["at"] = None
        for r in list(_resting):
            if r and r not in out:
                _resting.pop(r, None)
    return public()


def forget():
    """Remove what was saved here, so SYNOFEX_YT_PROXY in .env is used again."""
    with _lock:
        try:
            _file().unlink()
        except OSError:
            pass
        _saved["at"] = None
        _resting.clear()


def public() -> dict:
    s, now = settings(), time.time()
    return {"proxies": [{"address": mask(p), "resting": max(0, int(_resting.get(p, 0) - now))} for p in s["proxies"]],
            "always": s["always"], "saved_here": s["saved_here"], "from_env": bool(_from_env()),
            "direct_resting": max(0, int(_resting.get("", 0) - now)), "blocked": blocked()}


# ---------------------------------------------------------------- which way to go
def routes(http_only=False) -> list:
    """The routes worth trying right now, in order. "" is this server's own address."""
    s, now = settings(), time.time()
    proxies = [p for p in s["proxies"] if _resting.get(p, 0) <= now
               and not (http_only and not p.startswith(("http://", "https://")))]
    if len(proxies) > 1:                     # the proxies take turns
        with _lock:
            _turn[0] = (_turn[0] + 1) % len(proxies)
            k = _turn[0]
        proxies = proxies[k:] + proxies[:k]
    direct = [] if (s["always"] and s["proxies"]) or _resting.get("", 0) > now else [""]
    return direct + proxies


def blocked() -> bool:
    """True when YouTube has refused every route, so there is no point trying a YouTube link just now."""
    return not routes()


def refused(route: str, proxy_down=False):
    """YouTube refused this route (or the proxy itself is not answering): leave it alone for a while."""
    rest = DIRECT_REST if route == "" and not proxy_down and settings()["proxies"] else REST
    _resting[route] = time.time() + rest
    if route and not proxy_down:
        _renew(route)


def is_warp(route: str) -> bool:
    """A Cloudflare WARP proxy container (named warp, warp2, warp3...)."""
    return bool(re.fullmatch(r"warp\d*", (urlsplit(route or "").hostname or "").lower()))


def _renew(route: str):
    """A WARP proxy was refused: ring its port 1081 so it signs up again and gets a
    new address. Any other proxy is simply rested. Never fails; returns the thread doing it (None for a proxy
    that is not ours), so revive() can wait for it."""
    if not is_warp(route):
        return None
    host = urlsplit(route).hostname.lower()

    def ring():
        import socket
        try:
            with socket.create_connection((host, 1081), timeout=5) as s:
                s.settimeout(RING_WAIT - 10)
                s.recv(64)
        except OSError:
            pass
    t = threading.Thread(target=ring, daemon=True, name="warp-renew")
    t.start()
    return t


def can_revive() -> bool:
    """Our own WARP proxies are in the list, so a refused moment can be brought back without the owner."""
    return any(is_warp(p) for p in settings()["proxies"])


def revive(http_only=False) -> bool:
    """YouTube has refused every route: do by itself what the owner does by hand when they save the proxy list.
    Every WARP proxy in the list is asked for a new address at once, and once they have answered (or the wait is
    over) they are taken off their rest, so the next try goes through them instead of turning the link away.
    One revival at a time: anyone else waits for it and then uses it. At most once a minute. Other proxies keep
    their rest (a new try on the same address would only be refused again). Returns True when a route is open."""
    warps = [p for p in settings()["proxies"] if is_warp(p)]
    if not warps:
        return False
    with _revive_lock:
        if time.time() - _revived[0] >= REVIVE_GAP:
            threads = [t for t in (_renew(w) for w in warps) if t]
            for t in threads:
                t.join(RING_WAIT)
            with _lock:
                for w in warps:
                    _resting.pop(w, None)
            _revived[0] = time.time()
    return bool(routes(http_only))


def revive_in_background():
    """The same, without waiting: for a check that only asks whether YouTube is open (live checks)."""
    if can_revive() and not _revive_lock.locked():
        threading.Thread(target=revive, daemon=True, name="warp-revive").start()


def is_busy(text: str) -> bool:
    """YouTube said "too many requests" (HTTP 429)."""
    return bool(_BUSY.search(str(text or "")))


def run(url: str, call, http_only=False, key: str = "", busy_next=False):
    """Do one thing with a link: call(route) is run on each route in turn until YouTube answers. `route` is ""
    for this server's own address or a proxy address. Links to other sites are always fetched directly.

    When YouTube says the channel or video is not available in this server's country, the country proxies are
    tried one at a time (the one that last worked for this channel first), and the one that works is remembered
    for about a week, so the next live check or recording goes straight to it. `key` names the channel; it is
    worked out from the link when not given.

    `busy_next`: when YouTube answers "too many requests" (HTTP 429) on one route, try the next one instead of
    giving up (used for the transcript). If every route says so, that 429 is raised, so the caller can wait and ask
    again.

    Bilibili links go straight out too, and Bilibili's refusals (a region block, a video that needs signing in)
    come back in plain words (studio/bili.py); a region block is a GeoBlocked like YouTube's."""
    from . import bili
    if bili.is_bilibili(url):
        return bili.run(call)
    if not is_youtube(url):
        return call("")
    k = key or route_key(url)
    pinned = _geo_pinned(k, http_only)
    if pinned:                                   # this channel only works from another country: go straight there
        try:
            out = call(pinned["url"])
            _geo_remember(k, pinned)
            return out
        except YouTubeBlocked:
            raise
        except Exception as e:  # noqa: BLE001
            text = str(e)
            if not (is_geo(text) or _BOT_CHECK.search(text) or _PROXY_DOWN.search(text)):
                raise
            _geo_forget(k)
    geo = busy = None
    for attempt in (1, 2):
        for route in routes(http_only):
            try:
                return call(route)
            except YouTubeBlocked:
                raise
            except Exception as e:  # noqa: BLE001
                text = str(e)
                if is_geo(text):
                    geo = e                  # every route here leaves from the same country: try another country
                    break
                if _BOT_CHECK.search(text):
                    refused(route)
                elif _PROXY_DOWN.search(text) and (route or settings()["proxies"]):
                    refused(route, proxy_down=True)
                elif busy_next and _BUSY.search(text):
                    busy = e                 # this address is asked too often just now: the next route may answer
                else:
                    raise
        # Every route was refused (or was already resting). Before turning the link away, bring our WARP proxies
        # back with new addresses and try once more, as the owner would by saving the list again.
        if geo is not None or attempt == 2 or not revive(http_only):
            break
    if geo is None:
        if busy is not None:
            raise busy
        raise YouTubeBlocked(BLOCKED)
    return _geo_try(k, call, http_only, skip=pinned)


# ---------------------------------------------------------------- channels YouTube blocks in this server's country
# Some channels and videos are blocked by YouTube in one country (in India, often "because of an order from the
# government"). A proxy in another country gets them. The owner adds these in Settings, Proxies, or in .env:
# SYNOFEX_GEO_PROXIES=us=http://name:password@host:port,ae=socks5://host:port. Passwords are never shown or logged.
# "The uploader has not made this video available in your country" is YouTube's wording for a single video.
GEO_RE = re.compile(r"not (?:made )?(?:this (?:video|content) |it )?available in your country|(?:unavailable|not available|blocked) in (?:this|your) country|"
                    r"order from the government|geo.?restrict|this content isn.?t available in your country", re.I)
GEO_MAX = 20
GEO_REMEMBER = 7 * 86400
_geo_saved = {"at": None, "data": {}}
_geo_mem: dict = {}            # channel key -> {"id", "at"}
_geo_mem_loaded = [False]


class GeoBlocked(ValueError):
    """YouTube blocks this channel or video in the server's country, and no country proxy got it."""


def server_country() -> str:
    return os.environ.get("SYNOFEX_SERVER_COUNTRY", "India").strip() or "India"


def geo_message(tried: int = 0) -> str:
    base = (f"YouTube blocks this channel in the server's country ({server_country()}). It can be added once a proxy "
            "in another country is set up.")
    if not tried:
        return base + " You can add a proxy in another country in Settings, Proxies."
    return (f"YouTube blocks this channel in the server's country ({server_country()}), and the "
            f"{'country proxy' if tried == 1 else f'{tried} country proxies'} could not reach it either. "
            "You can add a proxy in another country in Settings, Proxies.")


def is_geo(text: str) -> bool:
    return bool(GEO_RE.search(text or ""))


def route_key(url: str) -> str:
    """The channel (or video) a YouTube link is about, the same for every page of it: '@name', 'channel/UC…' or
    'v:<video id>'."""
    u = urlsplit((url or "").strip())
    m = re.search(r"(?:^|&)v=([\w-]{11})", u.query or "")
    if m:
        return "v:" + m.group(1)
    parts = [p for p in (u.path or "").split("/") if p]
    if (u.hostname or "").lower().endswith("youtu.be") and parts:
        return "v:" + parts[0][:11]
    if len(parts) >= 2 and parts[0] in ("live", "shorts", "embed") and re.fullmatch(r"[\w-]{11}", parts[1]):
        return "v:" + parts[1]
    if parts and parts[0].startswith("@"):
        return parts[0].lower()
    if len(parts) >= 2 and parts[0] in ("channel", "c", "user"):
        return f"{parts[0]}/{parts[1]}".lower() if parts[0] != "channel" else "channel/" + parts[1]
    return (u.path or "/").lower()


def scrub(text: str) -> str:
    """Error text with any address that carries a name or password taken out, so a proxy's login never lands in a
    log or on a page."""
    text = re.sub(r"\b[a-z][a-z0-9+.\-]*://[^\s/@]*@[^\s'\"]+", "(proxy)", str(text or ""), flags=re.I)
    for p in geo_proxies() + [{"url": x} for x in settings()["proxies"]]:
        u = urlsplit(p["url"])
        for secret in (u.password, p["url"]):
            if secret and len(secret) > 3:
                text = text.replace(secret, "•••")
    return text


def _geo_file():
    return config.DATA_DIR / "geo-proxies.json"


def _geo_routes_file():
    return config.DATA_DIR / "geo-routes.json"


def _geo_id(url: str) -> str:
    import hashlib
    return hashlib.sha256(url.encode()).hexdigest()[:12]


def _country(c) -> str:
    c = str(c or "").strip()
    if not re.fullmatch(r"[A-Za-z][A-Za-z .\-]{1,23}", c):
        raise ValueError("Give each country proxy a country, like us, ae or Singapore.")
    return c.upper() if len(c) == 2 else c


def _geo_entry(country, url, source) -> dict:
    url = _clean(url)
    if not url:
        raise ValueError("Write the proxy as http://name:password@host:port (socks5:// also works).")
    return {"country": _country(country), "url": url, "id": _geo_id(url), "source": source}


def _geo_env() -> list:
    out = []
    raw = os.environ.get("SYNOFEX_GEO_PROXIES", "")
    items = [x for x in raw.split(",") if x.strip()]
    one = os.environ.get("SYNOFEX_GEO_PROXY", "").strip()
    if one:
        items.append(one if re.match(r"^[A-Za-z][A-Za-z .\-]{1,23}=", one) else "Other=" + one)
    for item in items:
        country, _, url = item.strip().partition("=")
        if not url or "://" in country:          # "us=http://..." only; a bare address has no country
            country, url = "Other", item.strip()
        try:
            e = _geo_entry(country, url, "env")
        except ValueError:
            continue
        if all(x["id"] != e["id"] for x in out):
            out.append(e)
    return out


def _geo_read() -> list:
    f = _geo_file()
    try:
        at = f.stat().st_mtime_ns
    except OSError:
        at = 0
    if _geo_saved["at"] != at:
        data = atomic.read_json(f, {}) if at else {}
        _geo_saved.update(at=at, data=data if isinstance(data, dict) else {})
    out = []
    for p in _geo_saved["data"].get("proxies") or []:
        try:
            out.append(_geo_entry(p.get("country"), p.get("url"), "saved"))
        except (ValueError, AttributeError):
            continue
    return out


def geo_proxies() -> list:
    """Every country proxy: the ones saved in Settings, then the ones from .env."""
    out = _geo_read()
    seen = {p["id"] for p in out}
    return out + [p for p in _geo_env() if p["id"] not in seen]


def _geo_public_one(p: dict) -> dict:
    """What Settings may show: never the address with its name and password."""
    u = urlsplit(p["url"])
    host = (u.hostname or "") + (f":{u.port}" if u.port else "")
    return {"id": p["id"], "country": p["country"], "host": host, "kind": u.scheme,
            "secret": bool(u.username or u.password), "source": p["source"],
            "resting": max(0, int(_resting.get(p["url"], 0) - time.time()))}


def geo_public() -> dict:
    return {"proxies": [_geo_public_one(p) for p in geo_proxies()], "server_country": server_country(),
            "remembered": len(_geo_routes())}


def geo_add(country, url) -> dict:
    e = _geo_entry(country, url, "saved")
    with _lock:
        mine = [{"country": p["country"], "url": p["url"]} for p in _geo_read()]
        if any(_geo_id(p["url"]) == e["id"] for p in mine):
            raise ValueError("That proxy is already saved.")
        if len(mine) >= GEO_MAX:
            raise ValueError(f"Up to {GEO_MAX} country proxies can be saved.")
        mine.append({"country": e["country"], "url": e["url"]})
        atomic.write_json(_geo_file(), {"proxies": mine}, mode=0o600)
        _geo_saved["at"] = None
    return geo_public()


def geo_remove(pid: str) -> dict:
    with _lock:
        mine = [{"country": p["country"], "url": p["url"]} for p in _geo_read()]
        left = [p for p in mine if _geo_id(p["url"]) != pid]
        if len(left) == len(mine):
            if any(p["id"] == pid for p in _geo_env()):
                raise ValueError("That proxy comes from the server's .env file (SYNOFEX_GEO_PROXIES). Remove it there.")
            raise KeyError(pid)
        atomic.write_json(_geo_file(), {"proxies": left}, mode=0o600)
        _geo_saved["at"] = None
        for k in [k for k, v in _geo_routes().items() if v.get("id") == pid]:
            _geo_mem.pop(k, None)
    return geo_public()


def geo_get(pid: str):
    return next((p for p in geo_proxies() if p["id"] == pid), None)


def _geo_routes() -> dict:
    if not _geo_mem_loaded[0]:
        data = atomic.read_json(_geo_routes_file(), {})
        if isinstance(data, dict):
            now = time.time()
            _geo_mem.update({k: v for k, v in data.items() if isinstance(v, dict) and now - v.get("at", 0) < GEO_REMEMBER})
        _geo_mem_loaded[0] = True
    return _geo_mem


def _geo_save_routes():
    now = time.time()
    keep = dict(sorted(((k, v) for k, v in _geo_routes().items() if now - v.get("at", 0) < GEO_REMEMBER),
                       key=lambda kv: kv[1].get("at", 0))[-3000:])
    try:
        atomic.write_json(_geo_routes_file(), keep)          # only channel names and proxy ids: no addresses
    except OSError:
        pass


def _geo_pinned(k: str, http_only=False):
    got = _geo_routes().get(k)
    if not got or time.time() - got.get("at", 0) > GEO_REMEMBER:
        return None
    p = geo_get(got.get("id"))
    if not p or (http_only and not p["url"].startswith(("http://", "https://"))):
        return None
    return p


def _geo_remember(k: str, p: dict):
    old = _geo_routes().get(k)
    _geo_mem[k] = {"id": p["id"], "country": p["country"], "at": time.time()}
    if not old or old.get("id") != p["id"] or time.time() - old.get("at", 0) > 86400:
        _geo_save_routes()                    # written when it changes, and once a day to keep it fresh


def _geo_forget(k: str):
    if _geo_routes().pop(k, None):
        _geo_save_routes()


def remembered_country(url_or_key: str) -> str:
    k = url_or_key if not url_or_key.startswith("http") else route_key(url_or_key)
    p = _geo_pinned(k)
    return p["country"] if p else ""


def _geo_try(k: str, call, http_only=False, skip=None):
    """Try the country proxies one at a time. The first that YouTube answers is remembered for this channel."""
    order = [p for p in geo_proxies() if not (skip and p["id"] == skip["id"])
             and not (http_only and not p["url"].startswith(("http://", "https://")))]
    now = time.time()
    order.sort(key=lambda p: _resting.get(p["url"], 0) > now)        # resting ones last, not left out
    tried = 0
    for p in order:
        tried += 1
        try:
            out = call(p["url"])
        except YouTubeBlocked:
            raise
        except Exception as e:  # noqa: BLE001
            text = str(e)
            if is_geo(text) or _BOT_CHECK.search(text):
                continue
            if _PROXY_DOWN.search(text):
                _resting[p["url"]] = time.time() + REST
                continue
            raise
        _resting.pop(p["url"], None)
        _geo_remember(k, p)
        return out
    raise GeoBlocked(geo_message(tried + (1 if skip else 0)))


def geo_test(pid: str) -> dict:
    """Open YouTube's home page through one country proxy and say whether it answered, and from which country
    YouTube thinks the visit comes."""
    p = geo_get(pid)
    if not p:
        raise KeyError(pid)
    import yt_dlp
    from yt_dlp.networking import Request as _Req
    t0 = time.time()
    try:
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "proxy": p["url"], "socket_timeout": 15}) as y:
            r = y.urlopen(_Req("https://www.youtube.com/?hl=en", headers={"Accept-Language": "en-US,en;q=0.9"}))
            html = r.read(2_500_000).decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        text = re.sub(r"\S+://\S+", "", scrub(str(e)))
        text = re.sub(r"[^\s@]+@[^\s@]+", "", text)          # nothing that could be a name and password
        return {"ok": False, "country": "", "seconds": round(time.time() - t0, 1),
                "error": "The proxy did not answer." if _PROXY_DOWN.search(text) else (text[-160:].strip() or "No answer.")}
    m = re.search(r'"GL":"([A-Z]{2})"', html) or re.search(r'"countryCode":"([A-Z]{2})"', html)
    ok = "ytcfg" in html or "youtube" in html.lower()
    if ok:
        _resting.pop(p["url"], None)
    return {"ok": ok, "country": m.group(1) if m else "", "seconds": round(time.time() - t0, 1),
            "error": "" if ok else "YouTube sent back something unexpected."}


def test(check) -> list:
    """Try every saved route once, resting or not, and say which ones YouTube answers. `check(route)` fetches one
    video's details and raises if it cannot."""
    out = []
    for route in [""] + settings()["proxies"]:
        try:
            check(route)
            _resting.pop(route, None)
            out.append({"route": mask(route) if route else "", "ok": True, "error": ""})
        except Exception as e:  # noqa: BLE001
            text = str(e)
            bot = bool(_BOT_CHECK.search(text))
            if bot:
                refused(route)
            out.append({"route": mask(route) if route else "", "ok": False,
                        "error": "YouTube refuses this address." if bot else re.sub(r"\S+://\S+", "", text)[-200:].strip()})
    return out
