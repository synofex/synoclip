"""Bilibili as a source and a place to post: links (BV videos, ?p= parts, m., /en/, b23.tv short links that may only
lead to Bilibili), streamer channels (space and live room links), live state from the public live API (live, offline,
a round of replays), the channel-to-room lookup, channel profiles, region blocks and other refusals in plain words,
the admin's download cookie (never on the page, only ever for bilibili.com), Chinese captions drawn without
missing-letter boxes, and posting: the official Open Platform (connect, renewal, signed upload sequence) and the
optional cookie way (plan tick and admin switch, the web upload sequence, an expired cookie stopping at once).
yt-dlp, Bilibili's APIs and b23.tv are all stand-ins: nothing here touches the network."""
import contextlib
import hashlib
import hmac
import io
import json
import os
import sys
import tempfile
import time

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-bili-")
os.environ.update(DATABASE_URL="", SYNOFEX_PUBLIC_URL="https://clips.example.com",                   GOOGLE_CLIENT_ID="", GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="", SYNOFEX_AI_KEY="",
                  SYNOFEX_BILIBILI_SESSDATA="", SYNOFEX_BILIBILI_SESSDATA_FILE="", SYNOFEX_BILIBILI_CLIENT_ID="",
                  SYNOFEX_BILIBILI_CLIENT_SECRET="", SYNOFEX_YT_PROXY="", SYNOFEX_GEO_PROXIES="", SYNOFEX_GEO_PROXY="")
sys.path.insert(0, ".")
from urllib.parse import parse_qs, urlparse  # noqa: E402

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from post_fixture import send_reviewed_fixture
from studio import (accounts, acctest, auth, bili, bilipost, config, creators, ctx, db, live, media, plans,  # noqa: E402
                    posting, profiles, reach, render, server)

db.init()
fails = []
BASE = "https://clips.example.com"
ORIGIN = {"Origin": BASE}


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def raises(fn, kind=Exception):
    try:
        fn()
    except kind as e:
        return e
    return None


# ================================================================ no network anywhere: every way out is a stand-in
def no_net(*a, **k):
    raise AssertionError(f"tried to use the network: {a[:2]}")


httpx.get = httpx.post = httpx.request = no_net
profiles._get = lambda url, accept="text/html", limit=0: ("image/jpeg", b"\xff\xd8jpeg")    # pictures only

SHORT = {   # b23.tv short link -> (status, Location)
    "/good": (302, "https://www.bilibili.com/video/BV1xx411c7mD?p=2&spm_id_from=333.1007&vd_source=abc"),
    "/hop": (301, "https://b23.tv/good"),
    "/space": (302, "https://m.bilibili.com/space/2?share_source=copy"),
    "/evil": (302, "http://127.0.0.1:8080/admin"),
    "/lookalike": (302, "https://www.bilibili.com.evil.example/video/BV1xx411c7mD"),
    "/userinfo": (302, "https://evil.example@www.bilibili.com/video/BV1xx411c7mD"),
    "/page": (200, ""),
}
asked_short = []


def fake_location(url):
    u = urlparse(url)
    asked_short.append(u.hostname)
    return SHORT.get(u.path, (404, ""))


bili._location = fake_location

API = {}      # path -> data (or an Exception, or {"__code": n})
api_calls = []


def fake_http_get(url, hdrs):
    u = urlparse(url)
    api_calls.append((u.hostname, u.path, dict(parse_qs(u.query)), dict(hdrs)))
    key = u.path + "?" + u.query
    v = API.get(key, API.get(u.path))
    if v is None:
        return json.dumps({"code": -404, "message": "not in the stand-in"}).encode()
    if isinstance(v, Exception):
        raise v
    if isinstance(v, dict) and "__code" in v:
        return json.dumps({"code": v["__code"], "message": "refused"}).encode()
    return json.dumps({"code": 0, "message": "0", "data": v}).encode()


bili._http_get = fake_http_get

# ================================================================ links
C = bili.canonical
check("a BV video link is kept as it is", C("https://www.bilibili.com/video/BV1xx411c7mD"), "https://www.bilibili.com/video/BV1xx411c7mD/")
check("a part of a video in several parts (?p=3) is kept; tracking is dropped",
      C("https://www.bilibili.com/video/BV1xx411c7mD/?p=3&spm_id_from=333.788&vd_source=x"), "https://www.bilibili.com/video/BV1xx411c7mD/?p=3")
check("?p=1 is the first part: the plain link", C("https://www.bilibili.com/video/BV1xx411c7mD?p=1"), "https://www.bilibili.com/video/BV1xx411c7mD/")
check("the phone site (m.) becomes www", C("https://m.bilibili.com/video/BV1xx411c7mD?p=2"), "https://www.bilibili.com/video/BV1xx411c7mD/?p=2")
check("a language part (/en/) is dropped", C("https://www.bilibili.com/en/video/BV1xx411c7mD"), "https://www.bilibili.com/video/BV1xx411c7mD/")
check("bilibili.com without www", C("bilibili.com/video/av170001"), "https://www.bilibili.com/video/av170001/")
check("a lower-case bv prefix is fixed, the id's own letters are not", C("https://www.bilibili.com/video/bv1xX411c7mD"),
      "https://www.bilibili.com/video/BV1xX411c7mD/")
check("the international site stays itself", C("https://www.bilibili.tv/en/video/2009012345?x=1"), "https://www.bilibili.tv/en/video/2009012345")
check("a space link (channel), also with /video on the end", (C("https://space.bilibili.com/2/video?tid=0"), C("space.bilibili.com/2")),
      ("https://space.bilibili.com/2", "https://space.bilibili.com/2"))
check("a live room link, also the phone (h5) one", (C("https://live.bilibili.com/21452505?broadcast_type=0"), C("https://live.bilibili.com/h5/22")),
      ("https://live.bilibili.com/21452505", "https://live.bilibili.com/22"))
for u in ("https://www.bilibili.com/video/BV1xx411c7mD", "https://b23.tv/good", "https://m.bilibili.com/video/BV1xx411c7mD",
          "https://live.bilibili.com/22", "https://space.bilibili.com/2", "https://www.bilibili.tv/en/video/1"):
    check(f"accepted as a video site: {u}", media.site_allowed(u))
check("not Bilibili: refused", [media.site_allowed(u) for u in ("https://bilibili.com.evil.example/video/x", "https://evilbilibili.com/x",
                                                                 "ftp://www.bilibili.com/video/x")], [False, False, False])

asked_short.clear()
check("b23.tv: opened to the Bilibili page it leads to", bili.expand("https://b23.tv/good"), "https://www.bilibili.com/video/BV1xx411c7mD/?p=2")
check("b23.tv through another b23.tv", bili.expand("b23.tv/hop"), "https://www.bilibili.com/video/BV1xx411c7mD/?p=2")
check("b23.tv to a phone space link: the channel", bili.expand("https://b23.tv/space"), "https://space.bilibili.com/2")
for path in ("/evil", "/lookalike", "/userinfo", "/page", "/missing"):
    e = raises(lambda p=path: bili.expand("https://b23.tv" + p), ValueError)
    check(f"b23.tv{path}: refused in plain words, never followed", bool(e) and "Bilibili" in str(e))
check("only b23.tv itself was ever asked (the answers were read, never opened)", set(asked_short), {"b23.tv"})
check("media.expand_link leaves other sites alone", media.expand_link(" https://www.youtube.com/watch?v=abcdefghijk "),
      "https://www.youtube.com/watch?v=abcdefghijk")

check("platform keys: space, live room, short link, video", [creators.platform_key(u) for u in (
    "https://space.bilibili.com/2", "live.bilibili.com/22", "https://b23.tv/x", "https://www.bilibili.com/video/BV1xx411c7mD",
    "https://evilbilibili.com/2")], ["bilibili", "bilibili", "bilibili", "bilibili", ""])
check("Bilibili is a creator platform", "bilibili" in creators.PLATFORMS)
check("profiles names it", profiles.platform_of("https://space.bilibili.com/2"), "Bilibili")
check("live recording keeps a Bilibili link plain", live.normalize("space.bilibili.com/2/video"), "https://space.bilibili.com/2")
check("channel or room, not a video", [bili.is_channel(u) for u in ("https://space.bilibili.com/2", "https://live.bilibili.com/22",
                                                                     "https://www.bilibili.com/video/BV1xx411c7mD")], [True, True, False])

# ================================================================ live state, the channel's room, profiles
ROOM_LIVE = {"uid": 2, "room_id": 21452505, "short_id": 22, "live_status": 1, "online": 4567, "title": "今晚打游戏",
             "live_time": "2025-03-01 20:00:00", "attention": 1000}
check("live: title, viewers, start time (Beijing time read as UTC+8) and the room for the player",
      bili.parse_room(ROOM_LIVE), {"live": True, "viewers": 4567, "title": "今晚打游戏", "started": 1740830400, "embed": "21452505",
                                   "upcoming": False, "starts": None})
check("offline", bili.parse_room(dict(ROOM_LIVE, live_status=0, live_time="0000-00-00 00:00:00"))["live"], False)
check("a round of old videos (轮播, live_status 2) is not live", bili.parse_room(dict(ROOM_LIVE, live_status=2))["live"], False)

API.clear()
API["/room/v1/Room/getRoomInfoOld"] = {"roomStatus": 1, "liveStatus": 1, "roomid": 21452505, "title": "x"}
API["/room/v1/Room/get_info"] = ROOM_LIVE
api_calls.clear()
st = bili.live_state("https://space.bilibili.com/2")
check("a channel (space) link: its room is found, then asked whether it is live", (st["live"], st["viewers"], [c[1] for c in api_calls]),
      (True, 4567, ["/room/v1/Room/getRoomInfoOld", "/room/v1/Room/get_info"]))
check("...the room lookup is remembered (asked again: only the live state)",
      (bili.live_state("https://space.bilibili.com/2")["live"], [c[1] for c in api_calls][2:]), (True, ["/room/v1/Room/get_info"]))
check("...polite requests: a plain browser User-Agent, Bilibili as the Referer, no cookie, only the live API host",
      all(h == "api.live.bilibili.com" and "Mozilla/5.0" in hd["User-Agent"] and hd["Referer"] == "https://www.bilibili.com/"
          and "Cookie" not in hd for h, _, _, hd in api_calls))
API["/room/v1/Room/getRoomInfoOld"] = RuntimeError("gone")
API["/live_user/v1/Master/info"] = {"info": {"uid": 7, "uname": "某主播", "face": "http://i0.hdslb.com/bfs/face/a.jpg"},
                                    "follower_num": 1234567, "room_id": 777}
check("the older room lookup fails: the other address is asked", bili.room_of_uid(7), 777)
API["/live_user/v1/Master/info"] = {"info": {"uid": 8, "uname": "x"}, "room_id": 0}
check("a channel without a live room", (bili.room_of_uid(8), bili.live_state("https://space.bilibili.com/8")["live"]), (0, False))
API["/room/v1/Room/get_info"] = dict(ROOM_LIVE, live_status=0)
check("profiles: Bilibili's live check (offline)", profiles.live_now("Bilibili", "https://live.bilibili.com/22")["live"], False)
API["/room/v1/Room/get_info"] = ROOM_LIVE

API["/live_user/v1/Master/info"] = {"info": {"uid": 2, "uname": "碧诗", "face": "http://i0.hdslb.com/bfs/face/a.jpg"},
                                    "follower_num": 1234567, "room_id": 21452505}
pf = bili.profile("https://space.bilibili.com/2")
check("profile: name, followers and the picture on https", (pf["name"], pf["followers"], pf["pic_url"]),
      ("碧诗", "1.2M followers", "https://i0.hdslb.com/bfs/face/a.jpg"))
p2 = profiles.fetch("https://live.bilibili.com/22")
check("a live room link: the room's owner is the channel, with the picture from Bilibili's picture host",
      (p2["platform"], p2["name"], bool(p2["pic"])), ("Bilibili", "碧诗", True))
check("Bilibili's picture hosts are allowed, nothing else new", ("i0.hdslb.com" in profiles.PIC_HOSTS, "evil.hdslb.com" in profiles.PIC_HOSTS), (True, False))
check("a video link is not a channel", bool(raises(lambda: bili.profile("https://www.bilibili.com/video/BV1xx411c7mD"), ValueError)))
check("profile parsing without a name: plain refusal", bool(raises(lambda: bili.parse_profile({"info": {}}, 3), ValueError)))


# ================================================================ yt-dlp stand-in: preview, newest video, errors
class FakeYDL:
    answer, asked = None, []

    def __init__(self, *a, **k):
        self.cookiejar = __import__("http.cookiejar").cookiejar.CookieJar()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def extract_info(self, url, download=False):
        FakeYDL.asked.append(url)
        if isinstance(FakeYDL.answer, Exception):
            raise FakeYDL.answer
        return FakeYDL.answer(url) if callable(FakeYDL.answer) else FakeYDL.answer


real_ydl = media._ydl
media._ydl = lambda opts, route="": FakeYDL()
FakeYDL.answer = {"title": "【游戏】精彩集锦 p02 第二集", "uploader": "碧诗", "duration": 612.0, "is_live": False, "thumbnail": "", "_type": "video"}
pv = media.preview("https://b23.tv/good")
check("preview of a b23.tv link: title and length, asked of the full Bilibili link",
      (pv["title"], pv["duration"], FakeYDL.asked[-1]), ("【游戏】精彩集锦 p02 第二集", 612.0, "https://www.bilibili.com/video/BV1xx411c7mD/?p=2"))
check("...remembered under both links", media._PREVIEWS.get("https://b23.tv/good") is media._PREVIEWS.get("https://www.bilibili.com/video/BV1xx411c7mD/?p=2"))

FakeYDL.answer = {"_type": "playlist", "entries": [
    {"url": "https://space.bilibili.com/2/lists/9?type=season"}, {"url": "https://www.bilibili.com/video/BV1aa411c7mD", "title": "新视频"}]}
FakeYDL.asked.clear()
API["/room/v1/Room/get_info"] = ROOM_LIVE
check("newest finished video of a live room's owner: the channel's video list, collections skipped",
      (media.newest_video("https://live.bilibili.com/22"), FakeYDL.asked), ("https://www.bilibili.com/video/BV1aa411c7mD", ["https://space.bilibili.com/2/video"]))

GEO_TEXT = "ERROR: [BiliBili] BV1xx411c7mD: This video may be deleted or geo-restricted. You might want to try a VPN or a proxy server"
FakeYDL.answer = Exception(GEO_TEXT)
e = raises(lambda: media.info("https://www.bilibili.com/video/BV1xx411c7mD"))
check("a region block comes back in plain words, as a country block like YouTube's",
      (isinstance(e, reach.GeoBlocked), str(e)), (True, "This Bilibili video isn't available from our server's region."))
for text, want in (("抱歉您所在地区不可观看！ (-10403)", bili.GEO), ("This video is only available for registered users. Use --cookies", bili.LOGIN),
                   ("该视频为大会员专享", bili.LOGIN), ("啊叻？视频不见了？ (-404)", bili.GONE), ("Request is rejected by server (352)", bili.BUSY)):
    FakeYDL.answer = Exception(text)
    check(f"plain words for: {text[:30]}", str(raises(lambda: media.info("https://www.bilibili.com/video/BV1xx411c7mD"))), want)
FakeYDL.answer = media.TooBig("That video file is much bigger than its length allows, so it was not downloaded.")
check("our own refusals pass through unchanged", isinstance(raises(lambda: media.info("https://www.bilibili.com/video/BV1xx411c7mD")), media.TooBig))
check("a YouTube error is never turned into Bilibili words", bili.plain_error(RuntimeError("boom")).args, ("boom",))
media._ydl = real_ydl

# live recording: offline rooms are told apart without yt-dlp; a live one records with Bilibili's Referer
API["/room/v1/Room/get_info"] = dict(ROOM_LIVE, live_status=0)
e = raises(lambda: live.resolve("https://space.bilibili.com/2"), live.NotLive)
check("recording an offline Bilibili channel: not live (yt-dlp not asked)", str(e), "This channel is not live right now.")
API["/room/v1/Room/get_info"] = ROOM_LIVE
import yt_dlp  # noqa: E402
real_y = yt_dlp.YoutubeDL
FakeYDL.answer = {"is_live": True, "id": "21452505", "title": "今晚打游戏", "uploader": "碧诗", "http_headers": {"Referer": "https://live.bilibili.com/21452505"},
                  "url": "https://cn-gotcha.bilivideo.com/live/abc.flv?x=1"}
yt_dlp.YoutubeDL = FakeYDL
FakeYDL.asked.clear()
got = live.resolve("https://space.bilibili.com/2")
yt_dlp.YoutubeDL = real_y
check("a live Bilibili channel: yt-dlp is asked for the room, with the stream's headers kept",
      (FakeYDL.asked, got["urls"], got["headers"]["Referer"]), (["https://live.bilibili.com/21452505"], ["https://cn-gotcha.bilivideo.com/live/abc.flv?x=1"],
                                                                "https://live.bilibili.com/21452505"))
cmd = live.record_cmd(got["urls"], None, 0.0, "p01", headers=dict(got["headers"], Cookie="nope", Evil="x\r\nInjected: 1"))
hd = cmd[cmd.index("-headers") + 1]
check("ffmpeg records it with only the Referer and User-Agent headers", (hd.startswith("Referer: https://live.bilibili.com/"), "Cookie" not in hd, "Injected" not in hd),
      (True, True, True))
check("the room number is what the live screen knows", live._embed_of("https://space.bilibili.com/2", {"id": "21452505"}), "21452505")
check("a Chinese-only answer is heard as Chinese", __import__("studio.cloud_asr", fromlist=["x"]).guess_lang([{"w": "大家好"}, {"w": "今天"}]), "zh")

# ================================================================ the admin's download cookie
SESS = "abcd1234%2C1790000000%2Cef56*b1SECRETSESSDATA"
check("a pasted cookie line: the SESSDATA value is taken", bili.clean_cookie(f"buvid3=x; SESSDATA={SESS}; bili_jct=123"), SESS)
check("nonsense is refused", bool(raises(lambda: bili.clean_cookie("hello world"), ValueError)))
bili.save_cookie(SESS)
pub = bili.public()
check("the admin view says it is saved, never what it is", (pub["cookie_set"], pub["quality"], SESS in json.dumps(pub)), (True, "up to 1080p", False))
y = real_ydl({}, "")
import urllib.request  # noqa: E402


def cookie_for(url):
    req = urllib.request.Request(url)
    y.cookiejar.add_cookie_header(req)
    return req.get_header("Cookie") or ""


check("yt-dlp sends it to bilibili.com addresses", SESS in cookie_for("https://www.bilibili.com/video/BV1xx411c7mD") and SESS in cookie_for("https://api.bilibili.com/x/player"))
check("...and nowhere else: not Bilibili's video servers, not a look-alike, not plain http",
      [SESS in cookie_for(u) for u in ("https://upos-sz-mirrorcos.bilivideo.com/x.m4s", "https://bilibili.com.evil.example/",
                                       "https://www.youtube.com/", "http://www.bilibili.com/")], [False, False, False, False])
check("headers this server sends itself: the cookie only for bilibili.com", ("Cookie" in bili.headers_for("https://www.bilibili.com/x"),
                                                                               "Cookie" in bili.headers_for("https://evil.example/")), (True, False))
api_calls.clear()
bili.live_state("https://live.bilibili.com/22")
check("the public live API never gets the cookie", all("Cookie" not in c[3] for c in api_calls))


def person(email, admin=False):
    u, _ = auth._create(email, email.split("@")[0], password_hash="x")
    if admin:
        with db.engine.begin() as c:
            c.execute(db.users.update().where(db.users.c.id == u.id).values(is_admin=True))
    cl = TestClient(server.app, base_url=BASE, follow_redirects=False)
    cl.cookies.set(auth.COOKIE, auth.start_session(u.id))
    return auth.get_user(u.id), cl


boss, B = person("boss@example.com", admin=True)
alice, A = person("alice@example.com")
check("the download cookie is saved, and what is shown never has the value", (bili.public()["cookie_set"], SESS in json.dumps(bili.public())), (True, False))
try:
    bili.save_cookie("x y")
    bad = False
except ValueError:
    bad = True
check("a wrong download cookie is refused", bad, True)
check("there is no Bilibili admin page", A.get("/api/admin/bilibili").status_code in (401, 403, 404), True)
for path in ("/api/status", "/api/accounts", "/api/accounts/bilibili"):
    check(f"the page never gets the cookie: {path}", SESS not in A.get(path).text)

# ================================================================ a streamer's Bilibili channel row
r = A.post("/api/creators", json={"name": "碧诗", "channels": {"bilibili": "https://b23.tv/space"}}, headers=ORIGIN)
check("a b23.tv channel link is saved as the space link", (r.status_code, r.json().get("channels", {}).get("bilibili")), (200, "https://space.bilibili.com/2"))
cid = r.json().get("id")
r = A.put(f"/api/creators/{cid}", json={"channels": {"bilibili": "https://live.bilibili.com/h5/22?x=1"}}, headers=ORIGIN)
check("a live room link is saved plainly", (r.status_code, r.json().get("channels", {}).get("bilibili")), (200, "https://live.bilibili.com/22"))
r = A.put(f"/api/creators/{cid}", json={"channels": {"bilibili": "https://www.bilibili.com/video/BV1xx411c7mD"}}, headers=ORIGIN)
check("a video link is not a channel: refused", (r.status_code, "channel" in r.text), (400, True))
r = A.put(f"/api/creators/{cid}", json={"channels": {"bilibili": "https://b23.tv/evil"}}, headers=ORIGIN)
check("a short link leading off Bilibili: refused", r.status_code, 400)
r = A.put(f"/api/creators/{cid}", json={"channels": {"bilibili": "https://www.youtube.com/@x"}}, headers=ORIGIN)
check("a YouTube link in the Bilibili row: refused", r.status_code, 400)
r = A.get("/api/preview", params={"url": "https://b23.tv/evil"})
check("pasting a hostile short link on the home page: a plain refusal", (r.status_code, "Bilibili" in r.text), (422, True))

# ================================================================ Chinese captions: drawn, no missing-letter boxes
from PIL import ImageFont  # noqa: E402
words = [{"w": w, "s": i * 0.5, "e": i * 0.5 + 0.45} for i, w in enumerate(["大家好", "今天", "我们", "來玩", "這個", "遊戲", "OK"])]
ass = render.build_ass(words, 0, 5, "这是最精彩的一刻我们一起看看", "bounce", [], 300, 1500)
check("captions with Chinese use the Chinese font, for the words and the heading",
      (f"Style: Cap,{render.CJK_FONT}," in ass, f"Style: Hook,{render.CJK_FONT}," in ass), (True, True))
check("English captions keep their look's font", f"Style: Cap,{render.STYLES['bounce']['font']}," in
      render.build_ass([{"w": "hello", "s": 0, "e": 0.4}], 0, 1, "hook", "bounce", [], 300, 1500))
font_file = str(config.ROOT / "studio" / "fonts" / render.EXTRA_FONTS[render.CJK_FONT])


def boxes(path, text):
    from PIL import Image, ImageDraw
    f = ImageFont.truetype(path, 64)

    def draw(ch):
        im = Image.new("L", (96, 96))
        ImageDraw.Draw(im).text((8, 8), ch, font=f, fill=255)
        return im.tobytes()
    tofu = draw(chr(0xE000))              # a private-use letter no font has: the missing-letter box
    return [ch for ch in text if ch.strip() and draw(ch) == tofu]


said = "".join(w["w"] for w in words) + "这是最精彩的一刻我们一起看看，太厉害了！"
check("every Chinese character (simplified and traditional) is drawn", boxes(font_file, said), [])
check("...which the looks' own fonts could not do (this check would notice)", len(boxes(
    str(config.ROOT / "studio" / "fonts" / render.FONT_FILES["Poppins ExtraBold"]), "大家好")) == 3)
check("the Chinese font is not offered as a look's font or sent to the page", render.CJK_FONT not in render.FONT_FILES)
check("the font is small enough for the repository (under 4 MB) and has its licence",
      (os.path.getsize(font_file) < 4_000_000, (config.ROOT / "studio" / "fonts" / "OFL-notosanssc.txt").is_file()), (True, True))
check("Chinese lines are short (no run-off) with no spaces between words", "chars" not in ass and ass.count("\\pos(") > 3)

# ================================================================ posting: the official Open Platform
CID, CSECRET = "bilicid01abc", "bilisecretvalue0123456789abcdef"
TOK = {"a1": "bl-access-SECRET-one", "r1": "bl-refresh-SECRET-one", "a2": "bl-access-SECRET-two", "r2": "bl-refresh-SECRET-two"}
COOKIE_S, COOKIE_J = "cookieSESSDATAvalue%2C17%2Csecret", "0123456789abcdef0123456789abcdef"
SECRETS = (CSECRET, *TOK.values(), COOKIE_S, COOKIE_J, SESS)
sent = []          # (method, host, path, params, headers, body)
WEBA = {}          # overrides: (host, path) -> (status, json)


def R(status, data, method="GET", url="https://x/"):
    return httpx.Response(status, json=data, request=httpx.Request(method, url))


def fake_send(method, url, **kw):
    u = urlparse(url)
    body = kw.get("json") if kw.get("json") is not None else kw.get("content") or kw.get("data") or kw.get("files")
    if isinstance(body, bytes) and body[:1] == b"{":
        body = json.loads(body)                       # a signed Open Platform request sends its JSON as bytes
    sent.append((method, u.hostname, u.path, dict(kw.get("params") or {}), dict(kw.get("headers") or {}), body))
    k = (u.hostname, u.path)
    if k in WEBA:
        v = WEBA[k]
        if isinstance(v, Exception):
            raise v
        return R(*v, method=method, url=url)
    if u.path == "/x/account-oauth2/v1/token":
        return R(200, {"code": 0, "data": {"access_token": TOK["a1"], "refresh_token": TOK["r1"], "expires_in": 2592000}})
    if u.path == "/x/account-oauth2/v1/refresh_token":
        return R(200, {"code": 0, "data": {"access_token": TOK["a2"], "refresh_token": TOK["r2"], "expires_in": 2592000}})
    if u.path == "/arcopen/fn/user/account/info":
        return R(200, {"code": 0, "data": {"name": "碧诗official", "openid": "open-abc", "face": ""}})
    if u.path == "/arcopen/fn/archive/video/init":
        return R(200, {"code": 0, "data": {"upload_token": "ut-123"}})
    if u.hostname == "openupos.bilivideo.com":
        return R(200, {"code": 0, "message": "0"})
    if u.path in ("/arcopen/fn/archive/video/complete",):
        return R(200, {"code": 0, "data": {}})
    if u.path == "/arcopen/fn/archive/cover/upload":
        return R(200, {"code": 0, "data": {"url": "https://archive.biliimg.com/c.jpg"}})
    if u.path == "/arcopen/fn/archive/add-by-utoken":
        return R(200, {"code": 0, "data": {"resource_id": "BV1zz411c7mD"}})
    if u.path == "/x/web-interface/nav":
        return R(200, {"code": 0, "data": {"isLogin": True, "uname": "碧诗cookie", "mid": 99}})
    if u.path == "/preupload":
        return R(200, {"OK": 1, "endpoint": "//upos-cs-upcdnbda2.bilivideo.com", "upos_uri": "upos://ugcboss/n2501abc.mp4",
                       "auth": "upos-auth-value", "biz_id": 4242, "chunk_size": 1000})
    if u.hostname == "upos-cs-upcdnbda2.bilivideo.com":
        if method == "POST" and "uploadId" not in (kw.get("params") or {}):
            return R(200, {"upload_id": "up-1", "OK": 1})
        return R(200, {"OK": 1})
    if u.path == "/x/vu/web/cover/up":
        return R(200, {"code": 0, "data": {"url": "https://archive.biliimg.com/w.jpg"}})
    if u.path == "/x/vu/web/add/v3":
        return R(200, {"code": 0, "data": {"aid": 1, "bvid": "BV1yy411c7mD"}})
    return R(404, {"code": -404, "message": "not in the stand-in"})


bilipost._send = fake_send
check("without the server's app: Connect explains the admin must register at open.bilibili.com",
      "open.bilibili.com" in parse_qs(urlparse(A.get("/oauth/bilibili/start").headers["location"]).query).get("connect_error", [""])[0])
accounts.save_app("bilibili", CID, CSECRET)
r = A.get("/oauth/bilibili/start")
loc = urlparse(r.headers["location"])
q = parse_qs(loc.query)
check("Connect Bilibili goes to Bilibili's sign-in page with our callback",
      (loc.scheme + "://" + loc.hostname + loc.path, q["client_id"], q["gourl"]), (bilipost.AUTH_PAGE, [CID], ["https://clips.example.com/oauth/bilibili/callback"]))
sent.clear()
r = A.get("/oauth/bilibili/callback", params={"code": "the-code", "state": q["state"][0]})
back = parse_qs(urlparse(r.headers["location"]).query)
check("Bilibili sends the person back: connected and tested", (back.get("connected"), back.get("tested")), (["bilibili"], ["bl_open-abc"]))
check("...the code was turned into tokens with the app's id and secret", (sent[0][2], sent[0][3].get("code"), sent[0][3].get("client_id")),
      ("/x/account-oauth2/v1/token", "the-code", CID))
acc = accounts.get("bl_open-abc", uid=alice.id)
check("...the tokens are kept with the account", (acc["method"], acc["refresh_token"] in (TOK["r1"], TOK["r2"])), ("open", True))
lst = A.get("/api/accounts").text
check("the account list shows Bilibili, never a token", ('"bilibili"' in lst, [s for s in SECRETS if s in lst]), (True, []))
check("the same state cannot be used twice", "connect_error" in parse_qs(urlparse(A.get("/oauth/bilibili/callback", params={"code": "c", "state": q["state"][0]}).headers["location"]).query))

info_call = next(c for c in sent if c[2] == "/arcopen/fn/user/account/info")
h = info_call[4]
want = hmac.new(CSECRET.encode(), "\n".join(f"{k}:{h[k]}" for k in sorted(k for k in h if k.startswith("x-bili-"))).encode(), hashlib.sha256).hexdigest()
check("Open Platform requests are signed (HMAC-SHA256 over the x-bili-* headers) and carry the access token",
      (h["Authorization"] == want, h["x-bili-accesskeyid"], h["access-token"] in TOK.values(), h["x-bili-content-md5"] == hashlib.md5(b"").hexdigest()),
      (True, CID, True, True))
acc["expires"] = time.time() - 10
accounts._put(acc)
sent.clear()
check("an expired sign-in is renewed with the refresh token, and the new ones kept",
      (bilipost._token(acc), sent[0][2], accounts.get("bl_open-abc", uid=alice.id)["refresh_token"]), (TOK["a2"], "/x/account-oauth2/v1/refresh_token", TOK["r2"]))
r = A.post("/api/accounts/bl_open-abc/test", headers=ORIGIN)
check("Test connection works for Bilibili, without posting, without tokens",
      (r.json()["ok"], any(c[2].startswith("/arcopen/fn/archive") for c in sent), [s for s in SECRETS if s in r.text]), (True, False, []))

m = bilipost.meta("T" * 120, "第一行 #游戏 #精彩 #" + "x" * 40 + "\n更多", ["L" * 30] + [f"tag{i}" for i in range(15)], {"name": "碧诗", "niche": "gaming"}, {}, "https://live.bilibili.com/22")
check("Bilibili's limits: title 80, up to 10 tags of up to 20 characters, hashtags out of the description",
      (len(m["title"]), len(m["tags"]), max(len(t) for t in m["tags"]), "#" in m["desc"]), (80, 10, 20, False))
check("someone else's stream: repost (2) with the source link, gaming niche: a games category",
      (m["copyright"], m["source"], m["tid"], m["no_reprint"]), (2, "https://live.bilibili.com/22", 17, 0))
m2 = bilipost.meta("Mine", "", [], {"niche": "other"}, {"tid": 201, "copyright": "original"}, "https://live.bilibili.com/22")
check("the account's own choices: its category, marked original with the no-repost flag", (m2["copyright"], m2["source"], m2["tid"], m2["no_reprint"], m2["tags"]),
      (1, "", 201, 1, ["clips"]))
r = A.put("/api/accounts/bl_open-abc/bilibili", json={"tid": 99999}, headers=ORIGIN)
check("a category not in the list is refused", r.status_code, 400)
r = A.put("/api/accounts/bl_open-abc/bilibili", json={"tid": 171, "copyright": "auto"}, headers=ORIGIN)
check("a category from the list is saved", (r.status_code, r.json()["tid"]), (200, 171))

# a finished clip to post
from studio import jobs  # noqa: E402
jd = config.user_dir(alice.id) / "jobs" / "job-bili0001"
(jd / "clips").mkdir(parents=True)
(jd / "job.json").write_text(json.dumps({
    "id": "job-bili0001", "user": alice.id, "dir": str(jd), "status": "done", "creator": None, "created": time.time(), "options": {},
    "source": {"type": "url", "url": "https://www.bilibili.com/video/BV1xx411c7mD/"},
    "clips": [{"id": f"c{i}", "status": "done", "file": f"c{i}.mp4", "cover": f"c{i}.jpg", "title": f"精彩片段 {i}", "start": 10, "end": 40,
               "description": "太厉害了", "score": 90} for i in range(1, 5)]}), encoding="utf-8")
for i in range(1, 5):
    (jd / "clips" / f"c{i}.mp4").write_bytes(b"\x00" * 2500)
    (jd / "clips" / f"c{i}.jpg").write_bytes(b"\xff\xd8jpeg")
jobs.load_user(alice.id)
bilipost.PART = 1000
out = io.StringIO()


def post_now(aid, clip="c1", **kw):
    with ctx.as_user(alice.id), contextlib.redirect_stdout(out):
        job = jobs.get("job-bili0001")
        posting._posts[:] = [p for p in posting._posts if p["user"] != alice.id]
        p = posting.enqueue(job, next(c for c in job["clips"] if c["id"] == clip), [aid], now=True, **kw)[0]
        p["status"] = "posting"
        send_reviewed_fixture(p)
    return p


sent.clear()
p = post_now("bl_open-abc")
order = [c[2] for c in sent if c[1] in ("member.bilibili.com", "openupos.bilivideo.com")]
check("official upload: init, the file in parts, complete, cover, then the submission",
      order, ["/arcopen/fn/archive/video/init", "/video/v2/part/upload", "/video/v2/part/upload", "/video/v2/part/upload",
              "/arcopen/fn/archive/video/complete", "/arcopen/fn/archive/cover/upload", "/arcopen/fn/archive/add-by-utoken"])
sub = next(c for c in sent if c[2] == "/arcopen/fn/archive/add-by-utoken")
check("...the submission: title, category, tags, repost with the source, the cover",
      (sub[5]["title"], sub[5]["tid"], sub[5]["copyright"], sub[5]["source"], sub[5]["cover"], sub[3]["upload_token"]),
      ("精彩片段 1", 171, 2, "https://www.bilibili.com/video/BV1xx411c7mD/", "https://archive.biliimg.com/c.jpg", "ut-123"))
check("...posted, with the link", (p["status"], p["remote_id"], p["url"]), ("posted", "BV1zz411c7mD", "https://www.bilibili.com/video/BV1zz411c7mD"))

# the normal queue: gaps, daily caps and picked times
with ctx.as_user(alice.id):
    posting._posts[:] = [x for x in posting._posts if x["user"] != alice.id]
    job = jobs.get("job-bili0001")
    q1 = posting.enqueue(job, job["clips"][1], ["bl_open-abc"])[0]
    q2 = posting.enqueue(job, job["clips"][2], ["bl_open-abc"])[0]
    at = time.time() + 3 * 3600
    q3 = posting.enqueue(job, job["clips"][3], ["bl_open-abc"], at=at)[0]
check("scheduled through the normal queue: spaced by the posting gap", (q1["status"], q2["due_at"] - q1["due_at"] >= 45 * 60 - 1), ("scheduled", True))
check("a picked time is kept (Schedule)", (q3["due_at"] == at, q3.get("fixed")), (True, True))
q1["due_at"] = time.time() - 1
sent.clear()
with contextlib.redirect_stdout(out):
    for x in [x for x in list(posting._posts) if x["status"] == "scheduled" and x["due_at"] <= time.time() and x["user"] == alice.id]:
        with ctx.as_user(x["user"]):
            x["status"] = "posting"
            send_reviewed_fixture(x)
check("the queue posts it when due", (q1["status"], q2["status"]), ("posted", "scheduled"))

# retries and the red reason
WEBA[("member.bilibili.com", "/arcopen/fn/archive/add-by-utoken")] = (200, {"code": 21070, "message": "投稿过于频繁"})
p = post_now("bl_open-abc", "c2")
check("Bilibili's 'too many submissions': waits and tries later without using a try",
      (p["status"], p["problem"]["code"], p["tries"]), ("scheduled", "rate_limit", 0))
WEBA[("member.bilibili.com", "/arcopen/fn/archive/add-by-utoken")] = (200, {"code": 21999, "message": "稿件信息不合法"})
p = post_now("bl_open-abc", "c2")
for _ in range(2):
    p["status"] = "posting"
    with ctx.as_user(alice.id), contextlib.redirect_stdout(out):
        send_reviewed_fixture(p)
check("a refusal: tried 3 times in all, then failed with the reason shown", (p["status"], p["tries"], "21999" in p["error"]), ("failed", 3, True))
WEBA.clear()

# ================================================================ posting: the cookie way (unofficial, off by default)
r = A.post("/api/accounts/bilibili/cookie", json={"sessdata": COOKIE_S, "bili_jct": COOKIE_J}, headers=ORIGIN)
check("cookie posting is off by default: refused in plain words", (r.status_code, "switched off" in r.text), (400, True))
bilipost.cookie_upload_switch(True)         # switched on on the server (there is no page for it)
check("switched on: every account may use it", plans.has(alice.id, "bilibili_cookie"))
r = A.post("/api/accounts/bilibili/cookie", json={"sessdata": "x", "bili_jct": COOKIE_J}, headers=ORIGIN)
check("a wrong SESSDATA is refused", r.status_code, 400)
sent.clear()
r = A.post("/api/accounts/bilibili/cookie", json={"sessdata": COOKIE_S, "bili_jct": COOKIE_J}, headers=ORIGIN)
check("the cookie is checked with Bilibili, the account added, the cookie never sent back",
      (r.status_code, r.json().get("bilibili", {}).get("method"), [s for s in SECRETS if s in r.text], sent[0][2]),
      (200, "cookie", [], "/x/web-interface/nav"))
caid = r.json()["id"]
lst = A.get("/api/accounts").text
check("the list says 'saved · last used', never the cookie", ('"cookie_saved"' in lst, [s for s in SECRETS if s in lst]), (True, []))
r = A.post(f"/api/accounts/{caid}/test", headers=ORIGIN)
check("Test connection for a cookie account says it is unofficial", (r.json()["ok"], "Unofficial" in r.text, [s for s in SECRETS if s in r.text]), (True, True, []))
info = A.get("/api/accounts/bilibili").json()
check("the page is told the cookie way may be used, with the warning",
      (info["cookie"], info["cookie_warning"].startswith("Unofficial. Can stop working")), (True, True))

sent.clear()
p = post_now(caid, "c3")
seq = [(c[0], c[1], c[2]) for c in sent]
check("cookie upload: preupload, UPOS start, parts, complete, cover, then the web submission", [s[2] if s[1] != "upos-cs-upcdnbda2.bilivideo.com" else s[0] for s in seq],
      ["/preupload", "POST", "PUT", "PUT", "PUT", "POST", "/x/vu/web/cover/up", "/x/vu/web/add/v3"])
add = next(c for c in sent if c[2] == "/x/vu/web/add/v3")
check("...the submission has the csrf (bili_jct), the uploaded file's name and the part id",
      (add[3]["csrf"] == COOKIE_J, add[5]["csrf"] == COOKIE_J, add[5]["videos"][0]["filename"], add[5]["videos"][0]["cid"]), (True, True, "n2501abc", 4242))
check("...the cookie only went to bilibili.com, the upload servers only got their upload key",
      all(("Cookie" in c[4]) == c[1].endswith("bilibili.com") for c in sent) and all(c[4].get("X-Upos-Auth") == "upos-auth-value"
                                                                                    for c in sent if c[1].endswith("bilivideo.com")))
check("...posted with the link, 'last used' written down", (p["status"], p["url"], bool(accounts.get(caid, uid=alice.id)["last_used"])),
      ("posted", "https://www.bilibili.com/video/BV1yy411c7mD", True))

WEBA[("member.bilibili.com", "/preupload")] = (200, {"OK": 1, "endpoint": "//evil.example.com", "upos_uri": "upos://x/y.mp4", "auth": "a", "biz_id": 1})
sent.clear()
p = post_now(caid, "c4")
check("an upload address that isn't Bilibili's is never contacted", (p["status"] != "posted", any(c[1] == "evil.example.com" for c in sent)), (True, False))
WEBA.clear()

WEBA[("member.bilibili.com", "/x/vu/web/add/v3")] = (200, {"code": -101, "message": "账号未登录"})
p = post_now(caid, "c4")
check("an expired cookie: the post stops at once (no pointless retries) with a plain red reason",
      (p["status"], p["tries"], p["problem"]["code"], p["problem"]["title"]), ("failed", 1, "cookie_expired", "Paste a new Bilibili cookie"))
check("...the account says a new cookie is needed", accounts.get(caid, uid=alice.id).get("reconnect"), True)
WEBA.clear()
sent.clear()
p2 = post_now(caid, "c2")
check("...its other posts stop at once too, without asking Bilibili", (p2["status"], p2["problem"]["code"], sent), ("failed", "cookie_expired", []))
r = A.post("/api/accounts/bilibili/cookie", json={"sessdata": COOKIE_S + "new", "bili_jct": COOKIE_J}, headers=ORIGIN)
check("pasting a new cookie fixes the account", (r.status_code, accounts.get(caid, uid=alice.id).get("reconnect")), (200, False))
bilipost.cookie_upload_switch(False)
sent.clear()
p = post_now(caid, "c2")
check("the admin switches cookie posting off: posts stop at once, saying so", (p["status"], p["problem"]["code"], sent), ("failed", "cookie_off", []))

# adult (18+) hold: never posted by itself
from studio import adult  # noqa: E402
with ctx.as_user(alice.id):
    c = creators.create({"name": "Holder", "autopost": True, "accounts": ["bl_open-abc"], "post_min_score": 10})
    job = jobs.get("job-bili0001")
    job["creator"] = c["id"]
    posting._posts[:] = [x for x in posting._posts if x["user"] != alice.id]
    real_held, real_lim = adult.held_reason, plans.limits_for
    adult.held_reason = lambda clip: "Held back: this clip looks 18+"
    plans.limits_for = lambda uid: {"auto_publish": True}
    sent.clear()
    posting.on_clip_ready(job, job["clips"][0])
    adult.held_reason, plans.limits_for = real_held, real_lim
    held = [x for x in posting._posts if x["user"] == alice.id]
check("an 18+ clip is held, never sent to Bilibili", ([x["status"] for x in held], sent), (["held"], []))

stored = (config.DATA_DIR / "posts.json").read_text(encoding="utf-8") + json.dumps(posting._posts, default=str)
check("no token or cookie in the posts, the post errors or what was printed", [s for s in SECRETS if s in stored + out.getvalue()], [])
scrubbed = acctest.scrub(f"failed: Cookie: SESSDATA={COOKIE_S}; bili_jct={COOKIE_J} access_token={TOK['a2']}", accounts.get(caid, uid=alice.id))
check("platform messages are cleaned of cookies and tokens", [s for s in SECRETS if s in scrubbed], [])

print("ALL PASSED" if not fails else f"{len(fails)} failed")
import shutil  # noqa: E402
db.engine.dispose()
shutil.rmtree(os.environ["SYNOFEX_DATA"], ignore_errors=True)
sys.exit(1 if fails else 0)
