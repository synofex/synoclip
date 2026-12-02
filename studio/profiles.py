"""A creator's public profile, read from their channel link: display name, picture and follower count.

YouTube and Twitch put the name and picture in the channel page's share tags (YouTube also shows the subscriber
count there); Kick has a public JSON endpoint with all three, and so does Bilibili (its live API, studio/bili.py).
Twitch does not show followers publicly, so that one comes back without a count. Everything here is best effort: a
creator works the same without a profile."""
import base64
import json
import re
import threading
import time
import urllib.request
from urllib.parse import urlparse

from . import bili, creators, ctx

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
      "Accept-Language": "en-US,en;q=0.9"}
PIC_HOSTS = ("yt3.googleusercontent.com", "yt3.ggpht.com", "static-cdn.jtvnw.net", "files.kick.com",
             "i0.hdslb.com", "i1.hdslb.com", "i2.hdslb.com")      # the last three: Bilibili's pictures
MAX_PIC = 600_000

from concurrent.futures import ThreadPoolExecutor

_pool = ThreadPoolExecutor(max_workers=16, thread_name_prefix="profiles")   # lookups never pile up as thousands of threads
_live: dict = {}          # channel link -> (when, result): everyone watching the same channel shares one check
_live_locks: dict = {}
LIVE_SHARED_FOR = 75      # seconds a live check is reused for every user

_cache: dict = {}
_busy: set = set()
_tried: dict = {}
_again: set = set()
_lock = threading.Lock()


def _get(url: str, accept: str = "text/html", limit: int = 3_000_000):
    req = urllib.request.Request(url, headers={**UA, "Accept": accept})
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.headers.get("Content-Type") or "", r.read(limit)


def _meta(html: str, prop: str):
    m = re.search(r'<meta[^>]+(?:property|name)="%s"[^>]+content="([^"]*)"' % re.escape(prop), html)
    return m.group(1).replace("&amp;", "&") if m else ""


def _picture(url: str):
    """The picture as (bytes, type), only from the platforms' own image hosts."""
    u = urlparse(url or "")
    if u.scheme != "https" or (u.hostname or "") not in PIC_HOSTS:
        return None
    ctype, data = _get(url, "image/*", MAX_PIC + 1)
    ctype = ctype.split(";")[0].strip()
    if ctype not in ("image/jpeg", "image/png", "image/webp") or len(data) > MAX_PIC:
        return None
    return data, ctype


def _short(n: int) -> str:
    for d, s in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if n >= d:
            v = n / d
            return (f"{v:.1f}".rstrip("0").rstrip(".") if v < 100 else f"{v:.0f}") + s
    return str(n)


def platform_of(url: str) -> str:
    h = (urlparse(url if "://" in url else "https://" + url).hostname or "").lower()
    return ("YouTube" if "youtube" in h or h == "youtu.be" else "Twitch" if "twitch" in h else "Kick" if "kick" in h
            else "Bilibili" if h in ("bilibili.com", "b23.tv") or h.endswith((".bilibili.com", ".b23.tv")) else "")


def fetch(channel: str) -> dict:
    """{platform, name, followers, pic: (bytes, type) | None}. Raises if the channel can't be read: ValueError when
    the answer is clear (no such channel, blocked in this country), anything else when it may work in a moment."""
    url = channel.strip()
    if "://" not in url:
        url = "https://" + url
    if platform_of(url) == "YouTube" and yt_video_id(url):
        ch = channel_of(url)                     # a video link: the channel that posted it
        if not ch:
            raise ValueError("Couldn't find the channel of that video. Paste the channel link instead.")
        url = ch["url"]
    if platform_of(url) == "Bilibili":
        url = bili.expand(url)                   # a b23.tv short link opened; a channel's /video page is the channel
    url = re.sub(r"/(live|videos|streams|featured)/?$", "", url.split("?")[0].rstrip("/"))
    plat = platform_of(url)
    got = _cache.get(url)
    if got and time.time() - got[0] < (3600 if got[1] else 60):
        if got[1] is None:       # it failed a moment ago for someone: don't ask the platform again for every user
            raise ValueError(got[2] if len(got) > 2 else "Couldn't find that channel. Check the link.")
        return got[1]
    try:
        return _fetch(url, plat)
    except ValueError as e:      # a clear answer: remember it for a minute. A hiccup (network, proxy) is not kept.
        _cache[url] = (time.time(), None, str(e))
        raise


def _fetch(url: str, plat: str) -> dict:
    if plat == "Kick":
        slug = urlparse(url).path.strip("/").split("/")[0]
        if not re.fullmatch(r"[\w\-]{2,40}", slug):
            raise ValueError("That doesn't look like a Kick channel link.")
        _, raw = _get(f"https://kick.com/api/v2/channels/{slug}", "application/json")
        d = json.loads(raw)
        user = d.get("user") or {}
        n = str(d.get("followers_count") or "").strip()  # Kick sends this as text
        out = {"platform": plat, "name": user.get("username") or slug,
               "followers": f"{_short(int(n))} followers" if n.isdigit() else "", "pic_url": user.get("profile_pic") or ""}
    elif plat == "Bilibili":                     # Bilibili's public live API: name, picture and followers
        out = bili.profile(url)
        out.pop("uid", None)
    elif plat == "Twitch" and (tw := _twitch_profile(url)):
        out = tw
    elif plat == "YouTube":
        out = _yt_profile(url)
    elif plat == "Twitch":
        _, raw = _get(url)
        html = raw.decode("utf-8", "replace")
        name = re.sub(r"\s*-\s*(Live on )?Twitch\s*$", "", _meta(html, "og:title"))
        if not name or name.lower() == "twitch":
            raise ValueError("Couldn't find that channel. Check the link.")
        out = {"platform": plat, "name": name[:80], "followers": "", "pic_url": _meta(html, "og:image")}
    else:
        raise ValueError("Channel links must be from YouTube, Twitch, Kick or Bilibili.")
    try:
        out["pic"] = _picture(out.pop("pic_url"))
    except Exception:
        out["pic"] = None
    _cache[url] = (time.time(), out)
    if len(_cache) > 3000:
        _cache.pop(next(iter(_cache)))
    return out


def preview(channel: str) -> dict:
    """For the browser: the same, with the picture inline. A YouTube video link is looked up as the channel that
    posted it; `channel` then says which link is used, and `note` says so in words."""
    url = channel.strip()
    full = url if "://" in url else "https://" + url
    p = fetch(url)
    out = {"platform": p["platform"], "name": p["name"], "followers": p["followers"],
           "pic": f"data:{p['pic'][1]};base64," + base64.b64encode(p["pic"][0]).decode() if p.get("pic") else ""}
    if platform_of(full) == "Bilibili":
        plain = bili.expand(full)               # the link that will be saved (a short link opened)
        if plain.rstrip("/") != full.rstrip("/"):
            out["channel"] = plain
    if platform_of(full) == "YouTube" and yt_video_id(full):
        ch = channel_of(full)
        if ch:
            out.update(channel=ch["url"], note=f"Using the channel {p['name'] or ch['name']}")
    return out


OFF = {"live": False, "viewers": None, "title": "", "started": None, "embed": "", "upcoming": False, "starts": None}
LIVE_EVERY = 120        # seconds between "are they live?" checks while the app is open
PROFILE_EVERY = 86400   # name, picture and followers change rarely


# The public client id Twitch's own website uses (yt-dlp uses it too). Asks one question, gets the answer in ~1s;
# going through yt-dlp took over ten.
_TWITCH_WEB = "kimne78kx3ncx6brgo4mv6wki5h1ko"


def _twitch_live(login: str, off: dict) -> dict:
    import calendar
    import httpx
    q = 'query($l:String!){user(login:$l){login stream{title viewersCount createdAt type}}}'
    r = httpx.post("https://gql.twitch.tv/gql", json={"query": q, "variables": {"l": login}},
                   headers={"Client-ID": _TWITCH_WEB, **UA}, timeout=8)
    r.raise_for_status()
    user = ((r.json() or {}).get("data") or {}).get("user")
    if user is None:
        return off                                   # no such channel
    st = user.get("stream")
    if not st or st.get("type") != "live":
        return off
    started = None
    try:
        started = calendar.timegm(time.strptime(st["createdAt"], "%Y-%m-%dT%H:%M:%SZ"))
    except Exception:  # noqa: BLE001
        pass
    return {"live": True, "viewers": st.get("viewersCount"), "title": (st.get("title") or "")[:140], "started": started,
            "embed": (user.get("login") or login).lower()}


def _twitch_profile(url: str):
    """Name, picture and followers from Twitch's web API (about a second; the channel page can take 30+)."""
    login = (urlparse(url).path.strip("/").split("/") or [""])[0].lower()
    if not re.fullmatch(r"\w{2,40}", login):
        return None
    try:
        import httpx
        q = 'query($l:String!){user(login:$l){login displayName profileImageURL(width:300) followers{totalCount}}}'
        r = httpx.post("https://gql.twitch.tv/gql", json={"query": q, "variables": {"l": login}},
                       headers={"Client-ID": _TWITCH_WEB, **UA}, timeout=8)
        r.raise_for_status()
        u = ((r.json() or {}).get("data") or {}).get("user")
    except Exception:  # noqa: BLE001 - the channel page is read instead
        return None
    if not u:
        return None
    n = (u.get("followers") or {}).get("totalCount")
    out = {"platform": "Twitch", "name": (u.get("displayName") or login)[:80],
           "followers": f"{_short(int(n))} followers" if isinstance(n, int) else "", "pic_url": u.get("profileImageURL") or ""}
    return out


def _ydl_info(url: str) -> dict:
    """Live details from yt-dlp without downloading anything. A stream that has not started yet comes back with
    live_status "is_upcoming" instead of an error."""
    import yt_dlp
    from .live import _Quiet
    from . import reach

    def go(route):
        from .media import NO_GENERIC
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True, **NO_GENERIC,
                               "ignore_no_formats_error": True, "logger": _Quiet(), "socket_timeout": 10,
                               **({"proxy": route} if route else {})}) as y:
            return y.extract_info(url, download=False) or {}

    return reach.run(url, go)


def _ydl_channel(url: str) -> dict:
    """A YouTube channel's name, followers and pictures from yt-dlp, without walking its videos."""
    from . import media, reach

    def go(route):
        with media._ydl({"socket_timeout": 10}, route) as y:
            return y.extract_info(url, download=False) or {}

    return reach.run(url, go)


# ---------------------------------------------------------------- YouTube: pages, live state, video links
# YouTube changes its pages often, so nothing here leans on one marker. The page's own player data
# (ytInitialPlayerResponse) is read as JSON first: videoDetails says which video it is and whether it is live,
# microformat.liveBroadcastDetails says whether it is live now and since when. Only when that is missing are the
# loose markers looked at ("isLive":true with a LIVE badge or "watching now"), and then yt-dlp is asked to confirm.
_YT_VID = re.compile(r"(?:[?&]v=|youtu\.be/|youtube\.com/(?:live|shorts|embed)/)([\w-]{11})(?![\w-])")
_owner: dict = {}             # video id -> (when, {"url", "name"} | None): which channel posted a video
_ydl_memo: dict = {}          # page -> (when, answer): yt-dlp is slow, so its answer is reused for a while
YDL_EVERY = 300               # an "offline" from yt-dlp is reused this long; a "live" one for a minute


def yt_video_id(url: str) -> str:
    """The video id when a YouTube link is one video (watch?v=, youtu.be/, /live/<id>, /shorts/<id>), else ""."""
    m = _YT_VID.search(url or "")
    return m.group(1) if m and platform_of(url) == "YouTube" else ""


def _get_via(url: str, route: str, accept: str = "text/html", limit: int = 3_000_000):
    """Like _get, through a proxy when `route` names one (http or socks, the way yt-dlp does it)."""
    if not route:
        return _get(url, accept, limit)
    import yt_dlp
    from yt_dlp.networking import Request as _Req
    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "proxy": route, "socket_timeout": 10}) as y:
        r = y.urlopen(_Req(url, headers={**UA, "Accept": accept}))
        return r.headers.get("Content-Type") or "", r.read(limit)


def _geo_page(html: str) -> bool:
    """A page saying this channel or video is not shown in this country (not a page that merely mentions it)."""
    from . import reach
    if '"channelMetadataRenderer"' in html or '"videoDetails"' in html:
        return False
    return reach.is_geo(html)


def _yt_html(url: str) -> str:
    """A YouTube page, through the proxies when YouTube refuses this server or blocks the channel here."""
    from . import reach

    def go(route):
        _, raw = _get_via(url, route)
        html = raw.decode("utf-8", "replace")
        if _geo_page(html):
            raise RuntimeError("This content isn't available in your country")
        return html

    return reach.run(url, go)


def _json_var(html: str, name: str):
    """The JSON object a page assigns to `name` (var ytInitialPlayerResponse = {...};), or None."""
    dec = json.JSONDecoder()
    for m in re.finditer(r"\b%s\s*=\s*(?=\{)" % re.escape(name), html or ""):
        try:
            got = dec.raw_decode(html, m.end())[0]
        except ValueError:
            continue
        if isinstance(got, dict):
            return got
    return None


def _when(v):
    """A time YouTube wrote as ISO text or as seconds, as unix seconds."""
    if v in (None, ""):
        return None
    try:
        return int(float(v))
    except (TypeError, ValueError):
        pass
    try:
        from datetime import datetime
        return int(datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def _watching(html: str):
    m = (re.search(r'"text":"([\d,.\s]+)"\},\{"text":" watching(?: now)?"', html)
         or re.search(r'"(?:simpleText|text)":"([\d,.]+) watching(?: now)?"', html)
         or re.search(r'([\d,]+) watching now', html))
    if not m:
        return None
    try:
        return int(re.sub(r"[^\d]", "", m.group(1)))
    except ValueError:
        return None


def _yt_state(html: str):
    """What a channel's /live page (or a watch page) says: a dict like OFF, or None when it does not say clearly.
    `guess` is True when only the loose markers were found, so yt-dlp should confirm."""
    pr = _json_var(html, "ytInitialPlayerResponse") or {}
    vd = pr.get("videoDetails") or {}
    mf = ((pr.get("microformat") or {}).get("playerMicroformatRenderer")) or {}
    lb = mf.get("liveBroadcastDetails") or {}
    ps = pr.get("playabilityStatus") or {}
    out = dict(OFF, guess=False)
    if vd.get("videoId"):
        vid = vd["videoId"]
        slate = ((((ps.get("liveStreamability") or {}).get("liveStreamabilityRenderer") or {}).get("offlineSlate") or {})
                 .get("liveStreamOfflineSlateRenderer") or {})
        if vd.get("isUpcoming") or (ps.get("status") == "LIVE_STREAM_OFFLINE" and not lb.get("isLiveNow")):
            out.update(upcoming=True, starts=_when(slate.get("scheduledStartTime")) or _when(lb.get("startTimestamp")),
                       title=(vd.get("title") or "")[:140], embed=vid)
            return out
        if lb.get("isLiveNow") or (vd.get("isLive") and not lb.get("endTimestamp")):
            out.update(live=True, embed=vid, title=(vd.get("title") or "")[:140], viewers=_watching(html),
                       started=_when(lb.get("startTimestamp")))
            return out
        return out                                     # an ordinary video, or a stream that has ended
    # no player data: look for the loose markers
    if '"isLiveNow":true' in html or ('"isLive":true' in html and ('"style":"LIVE"' in html or "watching now" in html)):
        m = (re.search(r'"videoDetails":\{"videoId":"([\w-]{11})"', html)
             or re.search(r'<link rel="canonical" href="https://www\.youtube\.com/watch\?v=([\w-]{11})"', html)
             or re.search(r'<link rel="shortlinkUrl" href="https://youtu\.be/([\w-]{11})"', html))
        out.update(live=True, guess=True, embed=m.group(1) if m else "", viewers=_watching(html),
                   title=_meta(html, "og:title")[:140])
        return out
    if '"isUpcoming":true' in html or re.search(r"[Ww]ill begin in|Scheduled for", html):
        out.update(upcoming=True, guess=True)
        return out
    if '"channelMetadataRenderer"' in html or '"c4TabbedHeaderRenderer"' in html or '"pageHeaderRenderer"' in html:
        return out                                     # /live sent us to the channel's own page: not live
    return None


def _ydl_state(url: str) -> dict:
    """Live state from yt-dlp. Raises when it could not tell (network, proxy); a geo block comes back as off."""
    from . import reach
    out = dict(OFF)
    try:
        i = _ydl_info(url)
    except reach.GeoBlocked:
        return dict(out, geo=True)
    except Exception as e:  # noqa: BLE001
        text = str(e)
        if re.search(r"will begin|premieres? in|scheduled for|upcoming", text, re.I):
            return dict(out, upcoming=True)
        if re.search(r"not currently live|is not live|no live|not live now|has no (?:live|stream)|offline", text, re.I):
            return out
        raise
    status = i.get("live_status")
    if i.get("is_live") or status == "is_live":
        out.update(live=True, embed=i.get("id") or "", title=_no_date(i.get("title"))[:140],
                   viewers=i.get("concurrent_view_count"), started=i.get("release_timestamp") or i.get("timestamp"))
    elif status == "is_upcoming":
        out.update(upcoming=True, embed=i.get("id") or "", title=_no_date(i.get("title"))[:140],
                   starts=i.get("release_timestamp"))
    elif status is None and i.get("is_live") is None and i.get("id") and re.search(r"/live/?$", url.split("?")[0]):
        # Seen on the server: YouTube answers a datacenter address with "confirm you're not a bot", so yt-dlp gets
        # the stream's video but not its live state. A channel's /live address only leads to a video while a stream
        # is on (when it is off, yt-dlp says "not currently live"), so a video here is the live stream.
        out.update(live=True, embed=i["id"], title=_no_date(i.get("title"))[:140],
                   viewers=i.get("concurrent_view_count"), started=i.get("release_timestamp") or i.get("timestamp"))
    return out


def _ydl_cached(url: str):
    """_ydl_state, reused for a minute when live and five when not, so a channel is not asked every round."""
    got = _ydl_memo.get(url)
    if got and time.time() - got[0] < (60 if got[1]["live"] else YDL_EVERY):
        return dict(got[1])
    try:
        out = _ydl_state(url)
    except Exception:  # noqa: BLE001
        return None
    _ydl_memo[url] = (time.time(), out)
    if len(_ydl_memo) > 3000:
        for k in [k for k, v in list(_ydl_memo.items()) if time.time() - v[0] > 900]:
            _ydl_memo.pop(k, None)
    return dict(out)


def channel_of(url: str):
    """The channel that posted a YouTube video: {"url", "name"}, or None if it can't be found. Kept for a day."""
    from . import reach
    vid = yt_video_id(url)
    if not vid:
        return None
    got = _owner.get(vid)
    if got and time.time() - got[0] < (86400 if got[1] else 120):
        return got[1]
    out, watch = None, f"https://www.youtube.com/watch?v={vid}"
    try:
        html = _yt_html(watch)
        pr = _json_var(html, "ytInitialPlayerResponse") or {}
        vd = pr.get("videoDetails") or {}
        mf = ((pr.get("microformat") or {}).get("playerMicroformatRenderer")) or {}
        m = re.search(r"youtube\.com/(@[^/?#\"\s]+)", mf.get("ownerProfileUrl") or "") or \
            re.search(r'"ownerProfileUrl":"https?://www\.youtube\.com/(@[^"/?#]+)"', html)
        cid = vd.get("channelId") or mf.get("externalChannelId") or ""
        link = f"https://www.youtube.com/{m.group(1)}" if m else f"https://www.youtube.com/channel/{cid}" if cid else ""
        if link:
            out = {"url": link, "name": (vd.get("author") or mf.get("ownerChannelName") or "")[:80]}
    except reach.GeoBlocked:
        raise
    except Exception:  # noqa: BLE001 - yt-dlp is asked instead
        pass
    if not out:
        try:
            i = _ydl_info(watch)
        except reach.GeoBlocked:
            raise
        except Exception:  # noqa: BLE001
            i = {}
        link = str(i.get("uploader_url") or i.get("channel_url") or "")
        if re.match(r"^https?://(?:www\.)?youtube\.com/(?:@|channel/)", link):
            out = {"url": "https://" + link.split("://", 1)[1].replace("youtube.com", "www.youtube.com", 1).replace("www.www.", "www."),
                   "name": (i.get("channel") or i.get("uploader") or "")[:80]}
    _owner[vid] = (time.time(), out)
    if len(_owner) > 3000:
        _owner.pop(next(iter(_owner)))
    return out


def _yt_live(url: str) -> dict:
    """Is this YouTube channel (or video) live? The channel's /live page is read first, which is quick; yt-dlp
    confirms only when the page is unclear, and its answer is reused for a while."""
    from . import reach
    url = url.split("#")[0]
    vid = yt_video_id(url)
    if vid:
        try:
            ch = channel_of(url)
        except reach.GeoBlocked:
            ch = None
        page = ch["url"] + "/live" if ch else f"https://www.youtube.com/watch?v={vid}"
    else:
        page = re.sub(r"/(live|videos|streams|featured)$", "", url.split("?")[0].rstrip("/")) + "/live"
    st = None
    try:
        st = _yt_state(_yt_html(page))
    except reach.GeoBlocked:
        return dict(OFF, geo=True)
    except Exception:  # noqa: BLE001 - the page could not be read: yt-dlp is asked below
        st = None
    if st is not None and not st.pop("guess"):
        return st                                  # the player data said it clearly
    y = _ydl_cached(page)
    if y is not None:
        if st and st["live"] and y["live"]:
            y.update(title=y["title"] or st["title"], viewers=y["viewers"] or st["viewers"], embed=y["embed"] or st["embed"])
        return y
    return st if st is not None else dict(OFF)


def _yt_profile(url: str) -> dict:
    """A YouTube channel's name, subscribers and picture: from the page's share tags, else from the page's own
    data (channelMetadataRenderer), else from yt-dlp. Raises ValueError when the channel clearly isn't there or is
    blocked in this country; anything else means "try again in a moment"."""
    from . import reach
    html, err = "", None
    try:
        html = _yt_html(url)
    except reach.GeoBlocked:
        raise
    except Exception as e:  # noqa: BLE001
        err = e
    name, pic = _meta(html, "og:title"), _meta(html, "og:image")
    if name.lower() == "youtube":
        name = ""
    if html and not name:
        cmr = ((_json_var(html, "ytInitialData") or {}).get("metadata") or {}).get("channelMetadataRenderer") or {}
        name = cmr.get("title") or ""
        thumbs = (cmr.get("avatar") or {}).get("thumbnails") or []
        pic = (thumbs[-1].get("url") if thumbs else "") or pic
        if not name:
            m = re.search(r'"channelMetadataRenderer":\{"title":"((?:[^"\\]|\\.)*)"', html)
            if m:
                try:
                    name = json.loads('"' + m.group(1) + '"')
                except ValueError:
                    name = m.group(1)
    subs = ""
    if html:
        m = (re.search(r'"content":"([\d.,]+[KMB]?) subscribers"', html)
             or re.search(r'"simpleText":"([\d.,]+[KMB]?) subscribers"', html) or re.search(r'([\d.,]+[KMB]?) subscribers', html))
        subs = f"{m.group(1)} subscribers" if m else ""
    if not name:
        try:
            i = _ydl_channel(url)
        except reach.GeoBlocked:
            raise
        except Exception as e:  # noqa: BLE001
            text = str(e)
            if reach.is_geo(text):
                raise reach.GeoBlocked(reach.geo_message())
            if err is not None or not re.search(r"does not exist|not found|404|unavailable|terminated|no longer", text, re.I):
                raise RuntimeError("YouTube did not answer just now.") from e
            raise ValueError("Couldn't find that channel. Check the link.") from e
        name = i.get("channel") or i.get("uploader") or re.sub(r"\s*-\s*\w+$", "", i.get("title") or "")
        n = i.get("channel_follower_count")
        subs = f"{_short(int(n))} subscribers" if isinstance(n, int) else subs
        thumbs = [t for t in i.get("thumbnails") or [] if t.get("url")]
        best = next((t for t in thumbs if t.get("id") == "avatar_uncropped"), None) or (thumbs[-1] if thumbs else {})
        pic = best.get("url") or pic
    if not name:
        raise ValueError("Couldn't find that channel. Check the link.")
    return {"platform": "YouTube", "name": str(name)[:80], "followers": subs, "pic_url": pic}


def _no_date(title: str) -> str:
    """yt-dlp adds the date and time to live titles; people never see that on the platform."""
    return re.sub(r"\s*\(live\)\s*\d{4}-\d{2}-\d{2} \d{2}:\d{2}$|\s+\d{4}-\d{2}-\d{2} \d{2}:\d{2}$", "", title or "").strip()


def live_now(platform: str, url: str) -> dict:
    """{live, viewers, title, started (unix time), embed}. `embed` is what the platform's own player needs:
    the Twitch login, the YouTube video id, the Kick channel name or the Bilibili live room number."""
    url = url.rstrip("/")
    off = dict(OFF)
    path = urlparse(url).path.strip("/").split("/")
    if platform == "Kick":
        slug = path[0]
        _, raw = _get(f"https://kick.com/api/v2/channels/{slug}", "application/json")
        ls = json.loads(raw).get("livestream")
        if not ls:
            return off
        started = None
        try:
            import calendar
            started = calendar.timegm(time.strptime(ls.get("start_time") or ls.get("created_at"), "%Y-%m-%d %H:%M:%S"))
        except Exception:
            pass
        return {"live": True, "viewers": ls.get("viewer_count"), "title": ls.get("session_title") or "", "started": started, "embed": slug}
    if platform == "YouTube":
        return _yt_live(url)
    if platform == "Bilibili":                   # the room's state from Bilibili's public live API (about a second)
        return bili.live_state(bili.expand(url))
    if platform == "Twitch":
        login = (path[0] if path else "").lower()
        if re.fullmatch(r"\w{2,40}", login):
            try:
                return _twitch_live(login, off)
            except Exception:  # noqa: BLE001 - fall back to the slower way below
                pass
        try:
            i = _ydl_info(url)
        except Exception:
            return off
        if not i.get("is_live"):
            return off
        title = _no_date(i.get("title"))
        if (not title or title.lower() == (i.get("uploader_id") or "").lower()) and i.get("description"):
            title = str(i["description"]).splitlines()[0][:140]   # Twitch keeps the real stream title here
        return {"live": True, "viewers": i.get("concurrent_view_count"), "title": title,
                "started": i.get("timestamp"), "embed": (i.get("uploader_id") or path[0]).lower()}
    return off


def live_shared(platform: str, url: str) -> dict:
    """live_now, asked at most once per channel every LIVE_SHARED_FOR seconds however many people follow it.
    If a thousand users have the same creator, the platform is asked once, not a thousand times."""
    key = url.rstrip("/").lower()
    got = _live.get(key)
    if got and time.time() - got[0] < LIVE_SHARED_FOR:
        return dict(got[1])
    with _lock:
        lock = _live_locks.setdefault(key, threading.Lock())
    with lock:                                   # the first asker looks it up; the rest wait for that answer
        got = _live.get(key)
        if got and time.time() - got[0] < LIVE_SHARED_FOR:
            return dict(got[1])
        try:
            out = live_now(platform, url)
        except Exception:
            # the platform hiccuped, or the channel does not exist: keep the last answer (or "offline") for a
            # short while, so one bad channel is not asked about again for every person who follows it
            out = got[1] if got else dict(OFF)
            _live[key] = (time.time() - LIVE_SHARED_FOR + 45, out)
            return dict(out)
        _live[key] = (time.time(), out)
        if len(_live) > 5000:
            for k in [k for k, v in list(_live.items()) if time.time() - v[0] > 600]:
                _live.pop(k, None)
                _live_locks.pop(k, None)
        return dict(out)


def _clean_name(c: dict) -> dict:
    """Names auto-filled while a Twitch channel was live came with ' - Live on Twitch' on the end."""
    m = re.match(r"^(.*?)\s*-\s*(Live on )?Twitch$", c.get("name") or "")
    return {"name": m.group(1)} if m and m.group(1) else {}


def _profiles(cid, c, old, lives, force, now) -> dict:
    out = {}
    for key_, url in c["channels"].items():
        prev = old.get(key_) or {}
        p = dict(prev) if prev.get("channel") == url else {}
        try:
            if force or not p or now - p.get("at", 0) > PROFILE_EVERY:
                f = fetch(url)
                pic = f.get("pic")
                if pic:
                    (creators.root(cid) / f"avatar-{key_}.img").write_bytes(pic[0])
                p.update(platform=f["platform"], name=f["name"], followers=f["followers"],
                         pic=pic[1] if pic else p.get("pic", ""), channel=url, at=now)
        except Exception:
            p.setdefault("platform", platform_of(url))
            p.setdefault("channel", url)
        try:
            p.update(lives[key_].result(timeout=30))
        except Exception:
            pass
        p["live_at"] = now
        out[key_] = p
    return out


def refresh(cid: str, force: bool = False):
    """Update every channel of a creator: profile once a day, live state every couple of minutes.
    Runs on its own thread, so it is safe to call from a request."""
    uid = ctx.uid()
    key = (uid, cid)
    with _lock:
        if key in _busy:
            if force:
                _again.add(key)  # channels changed mid-lookup: look again once this one finishes
            return
        if not force and time.time() - _tried.get(key, 0) < LIVE_EVERY - 5:
            return
        _busy.add(key)
        _tried[key] = time.time()

    def work():
        with ctx.as_user(uid):
            try:
                c = creators.get(cid)
                if not c:
                    return
                old = c.get("profiles") or {}
                out, now = {}, time.time()
                if force:
                    for url in c["channels"].values():
                        _live.pop(url.rstrip("/").lower(), None)   # asked for now: don't use an answer from before
                # "are they live?" for every channel at once, while the pictures are fetched below
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(max(1, len(c["channels"]))) as ex:
                    lives = {k: ex.submit(live_shared, platform_of(u), u) for k, u in c["channels"].items()}
                    out = _profiles(cid, c, old, lives, force, now)
                creators.set_profiles(cid, out, _clean_name(c))
            except Exception:
                pass
            finally:
                with _lock:
                    _busy.discard(key)
                    rerun = key in _again
                    _again.discard(key)
                if rerun:
                    refresh(cid, force=True)

    _pool.submit(work)


def needs_refresh(c: dict) -> bool:
    ps = c.get("profiles") or {}
    now = time.time()
    for k, url in (c.get("channels") or {}).items():
        p = ps.get(k) or {}
        if p.get("channel") != url or now - p.get("at", 0) > PROFILE_EVERY or now - p.get("live_at", 0) > LIVE_EVERY:
            return True
    return False
