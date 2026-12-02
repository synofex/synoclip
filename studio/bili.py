"""Bilibili (bilibili.com), China's big video and live streaming site, as a source like YouTube, Twitch and Kick.

- Links: a video (www.bilibili.com/video/BV..., also m.bilibili.com, a language part like /en/, and ?p=2 for the
  second part of a video in several parts), a channel (space.bilibili.com/<uid>) and a live room
  (live.bilibili.com/<room>). Each is turned into one plain form (canonical) before it is saved or fetched.
- Short links (b23.tv) are opened by asking b23.tv where they lead, without following the answer. Only an answer
  that is on Bilibili is used; anything else is refused, so a short link can never send the server elsewhere.
- Videos are fetched by yt-dlp's own Bilibili readers, through studio/media.py, like every other site.
- Live rooms, channel profiles and "which room belongs to this channel" come from Bilibili's public live API
  (api.live.bilibili.com), which answers in about a second without signing in. Requests carry a plain browser
  User-Agent and a Referer of https://www.bilibili.com, and nothing about the person.
- Without signing in, Bilibili hands out videos at a lower quality (usually up to 480p, sometimes 720p).
  The owner may save a Bilibili sign-in cookie (SESSDATA) in Settings for up to 1080p. It is kept on the
  server, never sent to the page, and only ever sent to bilibili.com addresses.
- Some videos are only shown in some countries. Bilibili's refusals come back as plain words (plain_error).
- Posting clips to Bilibili is in studio/bilipost.py (the official Open Platform, and an optional cookie way)."""
import json
import re
import threading
import time
from urllib.parse import parse_qsl, urljoin, urlsplit, urlunsplit

from . import atomic, config, reach

HOSTS = ("bilibili.com", "b23.tv", "bili2233.cn", "bilibili.tv")
SHORT_HOSTS = ("b23.tv", "bili2233.cn")
API = "https://api.live.bilibili.com"
API_HOSTS = ("api.live.bilibili.com",)       # the only addresses this file asks for data itself
COOKIE_DOMAIN = ".bilibili.com"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
HEADERS = {"User-Agent": UA, "Referer": "https://www.bilibili.com/", "Accept": "application/json, text/plain, */*",
           "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8"}

NOT_BILI = "That short link doesn't lead to a Bilibili video, so it wasn't opened."
GEO = "This Bilibili video isn't available from our server's region."
GEO_LIVE = "This Bilibili stream isn't available from our server's region."
LOGIN = ("This Bilibili video can only be watched when signed in (or with a Bilibili premium membership), "
         "so Syno Clips can't fetch it.")
GONE = "This Bilibili video was removed, made private, or the link is wrong."
BUSY = "Bilibili is turning away requests from our server right now. Try again in a few minutes."
QUALITY_NOTE = ("Without a Bilibili sign-in, Bilibili gives videos at up to 480p (sometimes 720p). A Bilibili "
                "cookie gives up to 1080p.")


def _host(url: str) -> str:
    try:
        return (urlsplit(str(url or "").strip()).hostname or "").lower()
    except ValueError:
        return ""


def _on(host: str, names) -> bool:
    return any(host == n or host.endswith("." + n) for n in names)


def is_bilibili(url: str) -> bool:
    u = str(url or "").strip()
    return _on(_host(u if "://" in u else "https://" + u), HOSTS)


def is_short(url: str) -> bool:
    u = str(url or "").strip()
    return _on(_host(u if "://" in u else "https://" + u), SHORT_HOSTS)


# ---------------------------------------------------------------- links
_VID = re.compile(r"^(?:BV[0-9A-Za-z]{10}|av\d{1,12})$", re.I)


def canonical(url: str) -> str:
    """The one plain form of a Bilibili link. Tracking parts (spm_id_from, vd_source...) are left off; a video's
    part number (?p=2) is kept. Short links are not opened here (expand does that)."""
    url = str(url or "").strip()
    if "://" not in url:
        url = "https://" + url
    try:
        u = urlsplit(url)
    except ValueError:
        return url
    host = (u.hostname or "").lower()
    parts = [p for p in (u.path or "").split("/") if p]
    q = dict(parse_qsl(u.query or ""))
    if _on(host, SHORT_HOSTS) or not _on(host, HOSTS):
        return url
    if _on(host, ("bilibili.tv",)):                      # Bilibili's international site: its own reader in yt-dlp
        return urlunsplit(("https", "www.bilibili.tv", "/" + "/".join(parts), "", ""))
    if host == "space.bilibili.com" and parts and parts[0].isdigit():
        return f"https://space.bilibili.com/{int(parts[0])}"
    if host == "live.bilibili.com":
        rest = parts[1:] if parts and parts[0] in ("h5", "blanc") else parts
        if rest and rest[0].isdigit():
            return f"https://live.bilibili.com/{int(rest[0])}"
        return urlunsplit(("https", host, "/" + "/".join(parts), "", ""))
    if host in ("bilibili.com", "www.bilibili.com", "m.bilibili.com"):
        if parts and re.fullmatch(r"[a-z]{2}(?:-[a-z]{2,4})?", parts[0], re.I) and len(parts) > 1:
            parts = parts[1:]                            # a language part: /en/video/BV...
        if host == "m.bilibili.com" and len(parts) >= 2 and parts[0] == "space" and parts[1].isdigit():
            return f"https://space.bilibili.com/{int(parts[1])}"
        if len(parts) >= 2 and parts[0] == "video" and _VID.match(parts[1]):
            vid = parts[1]
            vid = "BV" + vid[2:] if vid[:2].lower() == "bv" else "av" + vid[2:]
            p = str(q.get("p") or "")
            return f"https://www.bilibili.com/video/{vid}/" + (f"?p={int(p)}" if p.isdigit() and 1 < int(p) < 10000 else "")
        return urlunsplit(("https", "www.bilibili.com", "/" + "/".join(parts), "", ""))
    return url


def _location(url: str):
    """Ask a short-link address where it leads: (HTTP status, Location header). The answer is only read, never
    followed. Only ever called for a b23.tv (or bili2233.cn) address over https."""
    import http.client
    u = urlsplit(url)
    host = (u.hostname or "").lower()
    if u.scheme != "https" or host not in SHORT_HOSTS:
        raise ValueError(NOT_BILI)
    conn = http.client.HTTPSConnection(host, 443, timeout=8)
    try:
        conn.request("GET", (u.path or "/") + (f"?{u.query}" if u.query else ""), headers={"User-Agent": UA})
        r = conn.getresponse()
        return r.status, r.getheader("Location") or ""
    finally:
        conn.close()


_short: dict = {}            # short link -> (when, full link)


def expand(url: str) -> str:
    """A Bilibili link in its plain form, with a short link (b23.tv/xxxx) opened to the Bilibili page it leads to.
    Raises ValueError in plain words when a short link leads anywhere but Bilibili, or nowhere. Any other link is
    given back as it is."""
    url = str(url or "").strip()
    if not is_bilibili(url):
        return url
    if not is_short(url):
        return canonical(url)
    hit = _short.get(url)
    if hit and time.time() - hit[0] < 86400:
        return hit[1]
    cur = url if "://" in url else "https://" + url
    for _ in range(4):
        try:
            u = urlsplit(cur)
            port = u.port
        except ValueError:
            raise ValueError(NOT_BILI)
        host = (u.hostname or "").lower()
        if u.scheme not in ("http", "https") or u.username or u.password or port not in (None, 80, 443):
            raise ValueError(NOT_BILI)
        if host not in SHORT_HOSTS:
            raise ValueError(NOT_BILI)
        try:
            status, loc = _location(urlunsplit(("https", host, u.path or "/", u.query, "")))
        except ValueError:
            raise
        except Exception as e:  # noqa: BLE001 - b23.tv did not answer
            raise ValueError("Couldn't open that Bilibili short link just now. Paste the full bilibili.com link instead.") from e
        if status not in (301, 302, 303, 307, 308) or not loc:
            raise ValueError("That Bilibili short link doesn't lead to a video. Check the link.")
        nxt = urljoin(cur, loc.strip())
        try:
            n = urlsplit(nxt)
            nport = n.port
        except ValueError:
            raise ValueError(NOT_BILI)
        nhost = (n.hostname or "").lower()
        if n.scheme not in ("http", "https") or n.username or n.password or nport not in (None, 80, 443) \
                or not _on(nhost, HOSTS):
            raise ValueError(NOT_BILI)
        if nhost in SHORT_HOSTS:
            cur = nxt
            continue
        out = canonical(nxt)
        _short[url] = (time.time(), out)
        if len(_short) > 2000:
            _short.pop(next(iter(_short)))
        return out
    raise ValueError(NOT_BILI)


def space_uid(url: str) -> int:
    """The channel number of a space.bilibili.com link, or 0."""
    m = re.match(r"^https?://space\.bilibili\.com/(\d{1,15})(?:[/?#]|$)", canonical(url))
    return int(m.group(1)) if m else 0


def live_room(url: str) -> int:
    """The room number of a live.bilibili.com link, or 0."""
    m = re.match(r"^https?://live\.bilibili\.com/(\d{1,15})(?:[/?#]|$)", canonical(url))
    return int(m.group(1)) if m else 0


def is_channel(url: str) -> bool:
    """A link a streamer can be followed by: their space (channel) page or their live room."""
    return bool(space_uid(url) or live_room(url))


# ---------------------------------------------------------------- the sign-in cookie (admin only, optional)
def _file():
    return config.DATA_DIR / "bilibili.json"


_saved = {"at": None, "data": {}}
_lock = threading.Lock()


def _read() -> dict:
    f = _file()
    try:
        at = f.stat().st_mtime_ns
    except OSError:
        at = 0
    if _saved["at"] != at:
        data = atomic.read_json(f, {}) if at else {}
        _saved.update(at=at, data=data if isinstance(data, dict) else {})
    return _saved["data"]


def clean_cookie(value) -> str:
    """The SESSDATA value from what the owner pasted: the bare value, "SESSDATA=...", or a whole cookie line.
    Raises ValueError in plain words."""
    v = str(value or "").strip()
    if not v:
        return ""
    m = re.search(r"(?:^|[;\s])SESSDATA=([^;\s]+)", v)
    if m:
        v = m.group(1)
    elif "=" in v or ";" in v:
        raise ValueError("Paste the value of the SESSDATA cookie (or a cookie line that has SESSDATA= in it).")
    if not re.fullmatch(r"[A-Za-z0-9%,*_.\-]{16,600}", v):
        raise ValueError("That doesn't look like a Bilibili SESSDATA value.")
    return v


def _from_env() -> str:
    v = config.env("SYNOFEX_BILIBILI_SESSDATA", "") or ""
    f = config.env("SYNOFEX_BILIBILI_SESSDATA_FILE", "") or ""
    if not v and f:
        try:
            from pathlib import Path
            v = Path(f).read_text(encoding="utf-8").strip()
        except OSError:
            v = ""
    try:
        return clean_cookie(v)
    except ValueError:
        return ""


def cookie() -> str:
    """The saved SESSDATA (admin page first, then SYNOFEX_BILIBILI_SESSDATA or its _FILE), or "" for none."""
    d = _read()
    return str(d.get("sessdata") or "") if "sessdata" in d else _from_env()


def save_cookie(value) -> dict:
    """Save (or with "" clear) the cookie from Settings. Returns public()."""
    v = clean_cookie(value)
    with _lock:
        atomic.write_json(_file(), {**_read(), "sessdata": v, "at": time.time()}, mode=0o600)
        _saved["at"] = None
    return public()


def forget() -> dict:
    """Remove what was saved here, so the .env setting (if any) is used again."""
    with _lock:
        rest = {k: v for k, v in _read().items() if k not in ("sessdata", "at")}
        atomic.write_json(_file(), rest, mode=0o600)
        _saved["at"] = None
    return public()


def public() -> dict:
    """What Settings may see: whether a cookie is set and where from. Never the cookie itself."""
    d = _read()
    here = "sessdata" in d
    return {"cookie_set": bool(cookie()), "saved_here": here and bool(d.get("sessdata")), "from_env": bool(_from_env()),
            "quality": "up to 1080p" if cookie() else "up to 480p (sometimes 720p)", "note": QUALITY_NOTE,
            "cookie_upload": bool(d.get("cookie_upload"))}


def add_cookie(ydl):
    """Give a yt-dlp session the cookie, if one is saved. It is set for bilibili.com only, so it can never be sent
    to any other site (not even Bilibili's video servers on other names)."""
    c = cookie()
    if not c:
        return ydl
    from http.cookiejar import Cookie
    ydl.cookiejar.set_cookie(Cookie(0, "SESSDATA", c, None, False, COOKIE_DOMAIN, True, True, "/", True, True,
                                    int(time.time()) + 86400 * 30, False, None, None, {}))
    return ydl


def headers_for(url: str) -> dict:
    """The request headers for one address this server asks itself: the cookie only for bilibili.com addresses."""
    h = dict(HEADERS)
    if _on(_host(url), ("bilibili.com",)) and cookie():
        h["Cookie"] = "SESSDATA=" + cookie()
    return h


# ---------------------------------------------------------------- plain words for Bilibili's refusals
_GEO_RE = re.compile(r"geo.?restrict|not available (?:in|from) your (?:country|region|location)|地区|區域|区域|"
                     r"-10403\b|only available in mainland|region.?(?:lock|restrict|block)", re.I)
_LOGIN_RE = re.compile(r"大会员|會員|premium|\bvip\b|-101\b|need(?:s)? to (?:log|sign) ?in|login required|logged.in|"
                       r"use --cookies|cookies? (?:are|is) (?:needed|required)|付费", re.I)
_GONE_RE = re.compile(r"-404\b|-403\b|62002|62004|啊叻|视频不见了|video (?:is )?(?:deleted|removed|unavailable|not found)|"
                      r"\b404\b|does not exist", re.I)
_BUSY_RE = re.compile(r"-352\b|-412\b|\b412\b|\(352\)|rejected by server|risk control|风控|too many requests|\b429\b", re.I)


class Geo(reach.GeoBlocked):
    """Bilibili does not show this video or stream in the server's region."""


def plain_error(e: Exception, live: bool = False) -> Exception:
    """Bilibili's (and yt-dlp's) answer as an error with plain words, or the same error when it says nothing
    Bilibili-specific. A region block comes back as Geo, which is a reach.GeoBlocked, so every place that already
    handles YouTube's country blocks shows it the same way."""
    text = str(e or "")
    if isinstance(e, Geo):
        return e
    if _GEO_RE.search(text):
        return Geo(GEO_LIVE if live else GEO)
    if _BUSY_RE.search(text):
        return RuntimeError(BUSY)
    if _LOGIN_RE.search(text):
        return ValueError(LOGIN)
    if _GONE_RE.search(text):
        return ValueError(GONE)
    return e


def run(call):
    """Do one thing with a Bilibili link (call(route) as in studio/reach.py, always straight from this server) and
    turn Bilibili's refusals into plain words."""
    try:
        return call("")
    except Exception as e:  # noqa: BLE001
        nice = plain_error(e)
        if nice is e:
            raise
        raise nice from e


# ---------------------------------------------------------------- the public live API
def _http_get(url: str, hdrs: dict) -> bytes:
    """GET one address of the live API. Tests replace this; nothing else in this file touches the network for it."""
    import httpx
    r = httpx.get(url, headers=hdrs, timeout=8, follow_redirects=False)
    r.raise_for_status()
    return r.content[:2_000_000]


def api(path: str, **params) -> dict:
    """One answer of Bilibili's public live API: its "data". Raises when Bilibili answers with an error code."""
    from urllib.parse import urlencode
    url = f"{API}/{path.lstrip('/')}" + (("?" + urlencode(params)) if params else "")
    if _host(url) not in API_HOSTS:
        raise ValueError("Not a Bilibili address.")
    raw = _http_get(url, dict(HEADERS))           # the public API needs no cookie: none is sent
    d = json.loads(raw)
    if not isinstance(d, dict):
        raise RuntimeError("Bilibili sent back something unexpected.")
    if d.get("code") not in (0, "0"):
        raise RuntimeError(f"Bilibili answered {d.get('code')}: {str(d.get('message') or d.get('msg') or '')[:80]}")
    return d.get("data") or {}


_rooms: dict = {}            # channel uid -> (when, room id): which live room a channel has


def room_of_uid(uid: int) -> int:
    """The live room of a channel, or 0 when it has none. Kept for a day."""
    uid = int(uid or 0)
    if uid <= 0:
        return 0
    hit = _rooms.get(uid)
    if hit and time.time() - hit[0] < 86400:
        return hit[1]
    room = 0
    try:
        d = api("room/v1/Room/getRoomInfoOld", mid=uid)
        room = int(d.get("roomid") or 0) if int(d.get("roomStatus") or 0) == 1 or d.get("roomid") else 0
    except Exception:  # noqa: BLE001 - the older address is gone or refused: ask the other one
        d = None
    if not room:
        try:
            room = int(api("live_user/v1/Master/info", uid=uid).get("room_id") or 0)
        except Exception:  # noqa: BLE001
            if d is None:
                raise
    _rooms[uid] = (time.time(), room)
    if len(_rooms) > 5000:
        _rooms.pop(next(iter(_rooms)))
    return room


def _room_info(room: int) -> dict:
    return api("room/v1/Room/get_info", room_id=int(room))


def _beijing(text) -> int | None:
    """Bilibili writes times as Beijing time (UTC+8), "2025-01-31 20:00:00"; as unix seconds."""
    s = str(text or "").strip()
    if not s or s.startswith("0000"):
        return None
    try:
        import calendar
        return calendar.timegm(time.strptime(s, "%Y-%m-%d %H:%M:%S")) - 8 * 3600
    except ValueError:
        try:
            return int(float(s))
        except ValueError:
            return None


def room_url(url: str) -> str:
    """The live room address for a channel or room link: what yt-dlp records from. "" when the channel has no room."""
    room = live_room(url) or room_of_uid(space_uid(url))
    return f"https://live.bilibili.com/{room}" if room else ""


def parse_room(d: dict) -> dict:
    """get_info's answer as {live, viewers, title, started, embed}. live_status: 0 off, 1 live, 2 a round of old
    videos played while the streamer is away (not live)."""
    off = {"live": False, "viewers": None, "title": "", "started": None, "embed": "", "upcoming": False, "starts": None}
    if int(d.get("live_status") or 0) != 1:
        return off
    room = int(d.get("room_id") or 0)
    v = d.get("online")
    return {**off, "live": True, "viewers": int(v) if str(v or "").isdigit() else None,
            "title": str(d.get("title") or "")[:140], "started": _beijing(d.get("live_time")),
            "embed": str(room) if room else ""}


def live_state(url: str) -> dict:
    """Is this Bilibili channel (or room) live right now? Like profiles.OFF. Raises when Bilibili did not answer."""
    room = live_room(url) or room_of_uid(space_uid(url))
    if not room:
        return parse_room({})
    return parse_room(_room_info(room))


def uid_of(url: str) -> int:
    """The channel number behind a channel or room link (a room is asked for its owner), or 0."""
    uid = space_uid(url)
    if uid:
        return uid
    room = live_room(url)
    if room:
        try:
            return int(_room_info(room).get("uid") or 0)
        except Exception:  # noqa: BLE001
            return 0
    return 0


def _short_n(n: int) -> str:
    for d, s in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if n >= d:
            v = n / d
            return (f"{v:.1f}".rstrip("0").rstrip(".") if v < 100 else f"{v:.0f}") + s
    return str(n)


def parse_profile(d: dict, uid: int) -> dict:
    """Master/info's answer as {platform, name, followers, pic_url}."""
    info = d.get("info") or {}
    name = str(info.get("uname") or "").strip()
    if not name:
        raise ValueError("Couldn't find that Bilibili channel. Check the link.")
    n = d.get("follower_num")
    pic = str(info.get("face") or "")
    if pic.startswith("//"):
        pic = "https:" + pic
    elif pic.startswith("http://"):
        pic = "https://" + pic[7:]
    return {"platform": "Bilibili", "name": name[:80],
            "followers": f"{_short_n(int(n))} followers" if isinstance(n, int) or str(n or "").isdigit() else "",
            "pic_url": pic, "uid": uid}


def profile(url: str) -> dict:
    """A Bilibili channel's name, picture and followers. Raises ValueError when the link clearly isn't a channel."""
    uid = uid_of(url)
    if not uid:
        if not is_channel(url):
            raise ValueError("Paste a Bilibili channel link (space.bilibili.com/...) or a live room link "
                             "(live.bilibili.com/...).")
        raise ValueError("Couldn't find that Bilibili channel. Check the link.")
    return parse_profile(api("live_user/v1/Master/info", uid=uid), uid)


def videos_page(url: str) -> str:
    """The page that lists a channel's videos (newest first), for media.newest_video. "" when unknown."""
    uid = uid_of(url)
    return f"https://space.bilibili.com/{uid}/video" if uid else ""
