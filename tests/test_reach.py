"""How the server reaches YouTube when YouTube refuses its address: the saved proxies, the order routes are tried
in, resting a refused route, and the admin page's routes. YouTube itself is never contacted: a stand-in answers."""
import os
import sys
import tempfile
import time

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-reach-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", GOOGLE_CLIENT_ID="",
                  GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="", SYNOFEX_CREDITS="", SYNOFEX_YT_PROXY="")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import db, media, reach, server  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}
YT = "https://www.youtube.com/watch?v=abcdefghijk"
BOT = "ERROR: [youtube] abc: Sign in to confirm you're not a bot. This helps protect our community."
P1, P2 = "http://sam:secret-one@proxy-a.example.com:8000", "socks5://proxy-b.example.com:1080"


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def raises(fn, kind=ValueError):
    try:
        fn()
    except kind as e:
        return str(e) or True
    return False


def fresh(proxies=(), always=False):
    reach._resting.clear()
    reach.save(list(proxies), always)


def answer(refuse=(), down=()):
    """A stand-in for one YouTube request: refuses the routes named, answers on the others. Keeps what was tried."""
    tried = []

    def call(route):
        tried.append(route)
        if route in refuse:
            raise RuntimeError(BOT)
        if route in down:
            raise RuntimeError("Unable to connect to proxy: connection refused")
        return "ok via " + (route or "direct")
    return call, tried


# ---- with nothing saved: this server's own address, as before
check("with no proxy, YouTube goes straight out", reach.routes(), [""])
call, tried = answer()
check("...and a link that works just works", (reach.run(YT, call), tried), ("ok via direct", [""]))
call, tried = answer(refuse=[""])
check("a refusal with no proxy is the clear message", raises(lambda: reach.run(YT, call), reach.YouTubeBlocked), reach.BLOCKED)
check("...and YouTube links are turned away for a while", (media.youtube_paused(), raises(lambda: media.check_youtube(YT), media.YouTubeBlocked) is not False), (True, True))
check("...for about ten minutes, not hours", 0 < reach._resting[""] - time.time() <= reach.REST, True)
call, tried = answer()
check("other sites are never held back", (reach.run("https://www.twitch.tv/videos/1", call), tried), ("ok via direct", [""]))
reach._resting.clear()
check("an ordinary error is passed on, not swallowed",
      raises(lambda: reach.run(YT, lambda r: (_ for _ in ()).throw(RuntimeError("Video unavailable"))), RuntimeError), "Video unavailable")

# ---- saving proxies
fresh([P1, "  proxy-c.example.com:3128  ", P1])
check("proxies are saved once each, http:// assumed", reach.settings()["proxies"], [P1, "http://proxy-c.example.com:3128"])
check("the password is hidden when shown", reach.public()["proxies"][0]["address"], "http://sam:" + reach.HIDDEN + "@proxy-a.example.com:8000")
check("a line without a port is refused", raises(lambda: reach.save(["http://proxy.example.com"])), lambda m: m and "host:port" in m)
check("an odd kind of address is refused", raises(lambda: reach.save(["ftp://proxy.example.com:21"])), lambda m: bool(m))
check("spaces are refused", raises(lambda: reach.save(["http://a b:1"])), lambda m: bool(m))
check("too many are refused", raises(lambda: reach.save([f"http://p{i}.example.com:80" for i in range(reach.MAX_PROXIES + 1)])), lambda m: bool(m))
reach.save([reach.mask(P1), P2])
check("a line still showing the hidden password keeps the saved one", reach.settings()["proxies"], [P1, P2])
check("a hidden password that was never saved is refused",
      raises(lambda: reach.save(["http://kim:" + reach.HIDDEN + "@other.example.com:1"])), lambda m: m and "again" in m)
check("the saved file is the server's own", (reach._file().name, reach._file().exists()), ("youtube.json", True))

# ---- the order routes are tried in
fresh([P1, P2])
call, tried = answer()
check("the server's own address is tried first", (reach.run(YT, call), tried), ("ok via direct", [""]))
call, tried = answer(refuse=[""])
got = reach.run(YT, call)
check("when YouTube refuses it, a proxy carries the request", (got.startswith("ok via "), tried[0], tried[1] in (P1, P2), len(tried)), (True, "", True, 2))
check("...and YouTube is not 'paused' for anyone", media.youtube_paused(), False)
check("...the refused address rests for hours while proxies exist", reach._resting[""] - time.time() > reach.REST, True)
call, tried = answer()
reach.run(YT, call)
check("...so the next link goes to a proxy at once", tried[0] in (P1, P2), True)
used = set()
for _ in range(6):
    call, tried = answer()
    reach.run(YT, call)
    used.add(tried[0])
check("the proxies take turns", used, {P1, P2})
fresh([P1], always=False)
tried = []
def temporary_dns(route):
    tried.append(route)
    if len(tried) == 1:
        raise RuntimeError("Unable to download API page: [Errno -3] Temporary failure in name resolution")
    return "ok"
check("direct DNS failure falls through to a configured proxy", (reach.run(YT, temporary_dns), tried), ("ok", ["", P1]))
fresh([P1, P2], always=True)
tried.clear()
check("proxy DNS failure falls through to the next configured route",
      (reach.run(YT, temporary_dns), set(tried)), ("ok", {P1, P2}))
fresh([P1, P2], always=True)
call, tried = answer(refuse=[P1], down=[P2])
check("every route refused: the clear message", raises(lambda: reach.run(YT, call), reach.YouTubeBlocked), reach.BLOCKED)
check("...each proxy was tried once", sorted(tried), sorted([P1, P2]))
check("...and now YouTube links are turned away", media.youtube_paused(), True)
check("...the admin page says so", (reach.public()["blocked"], all(p["resting"] > 0 for p in reach.public()["proxies"])), (True, True))
reach._resting[P1] = time.time() - 1
check("a rested proxy is used again when its time is up", reach.routes(), [P1])
fresh([P1, P2], always=True)
call, tried = answer()
reach.run(YT, call)
check("'always use the proxies' skips the server's own address", "" in tried, False)
check("a live recording only uses http proxies (ffmpeg cannot use the others)", reach.routes(http_only=True), [P1])
fresh([P2], always=True)
check("...and says it is blocked when there are none", raises(lambda: reach.run(YT, answer()[0], http_only=True), reach.YouTubeBlocked), reach.BLOCKED)

# ---- .env
fresh()
reach.forget()
os.environ["SYNOFEX_YT_PROXY"] = P1 + ", nonsense, " + P2
check("proxies can come from .env", (reach.settings()["proxies"], reach.settings()["saved_here"]), ([P1, P2], False))
reach.save([P2])
check("what is saved on the admin page takes over", (reach.settings()["proxies"], reach.settings()["saved_here"]), ([P2], True))
reach.forget()
check("removing it goes back to .env", reach.settings()["proxies"], [P1, P2])
os.environ["SYNOFEX_YT_PROXY"] = ""

# ---- downloads really go by the route
seen = []


class FakeYDL:
    def __init__(self, opts):
        self.opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def extract_info(self, url, download=False):
        seen.append(self.opts.get("proxy", ""))
        if not self.opts.get("proxy"):
            raise RuntimeError(BOT)
        return {"title": "A video", "uploader": "Someone", "duration": 61}


import yt_dlp  # noqa: E402
real = yt_dlp.YoutubeDL
yt_dlp.YoutubeDL = FakeYDL
try:
    fresh([P1])
    i = media.info(YT)
    check("a video's details arrive through the proxy after a refusal", (i["title"], seen), ("A video", ["", P1]))

    # ---- the admin page's routes
    def client():
        return TestClient(server.app, base_url=BASE, follow_redirects=False)

    def signup(email):
        c = client()
        r = __import__("_signup").signup(c, {"email": email, "password": "test-pass-123", "name": "Sam Jones"}, ORIGIN)
        assert r.status_code == 200, r.text
        return c, r.json()["user"]

    a, ua = signup("boss@example.com")
    with db.engine.begin() as c:
        c.execute(db.users.update().where(db.users.c.id == ua["id"]).values(is_admin=True))
    b, _ = signup("sam@example.com")
    check("not an admin: not found", (b.get("/api/setup/youtube").status_code,
                                     b.post("/api/setup/youtube/settings", json={"proxies": [P2]}, headers=ORIGIN).status_code), (404, 404))
    v = a.get("/api/setup/youtube").json()
    check("the admin sees the routes, passwords hidden", (len(v["proxies"]), "secret-one" in str(v)), (1, False))
    r = a.post("/api/setup/youtube/settings", json={"proxies": [v["proxies"][0]["address"], P2], "always": True}, headers=ORIGIN)
    check("the admin can save", (r.status_code, len(r.json()["proxies"]), r.json()["always"], reach.settings()["proxies"]), (200, 2, True, [P1, P2]))
    check("a bad line is explained", a.post("/api/setup/youtube/settings", json={"proxies": ["nope"]}, headers=ORIGIN).status_code, 400)
    check("a change needs our own page", a.post("/api/setup/youtube/settings", json={"proxies": []}).status_code, lambda s: s in (400, 403))
    t = a.post("/api/setup/youtube/test", headers=ORIGIN).json()
    check("the test tries every route and says which work", [(x["route"] == "", x["ok"]) for x in t["results"]], [(True, False), (False, True), (False, True)])
    check("...in plain words, with no password", ("refuses" in t["results"][0]["error"], "secret-one" in str(t)), (True, False))
    log = __import__("studio.admin", fromlist=["x"]).audit()["items"]
    check("the change is in the admin log, password hidden", (any(x["action"].startswith("Changed how the server reaches YouTube") or "YouTube" in str(x) for x in log), "secret-one" in str(log)), (True, False))
    r = a.post("/api/setup/youtube/forget", headers=ORIGIN)
    check("the saved proxies can be removed", (r.status_code, r.json()["proxies"]), (200, []))
finally:
    yt_dlp.YoutubeDL = real

# ---- our own WARP proxies: when every route is refused they are brought back with new addresses, not given up on
W = ["http://warp:1080", "http://warp2:1080"]
rung = []
real_renew = reach._renew
reach._renew = lambda r: rung.append(r) if reach.is_warp(r) else None
try:
    def warp_fresh():
        fresh(W)
        reach._revived[0] = 0
        rung.clear()

    warp_fresh()
    tried = []

    def first_refused(route):
        tried.append(route)
        if len(tried) <= 3:                  # the server's address and both WARP proxies refuse the first time
            raise RuntimeError(BOT)
        return "ok via " + route
    check("WARP: every route refused, they get new addresses and the link still works",
          reach.run(YT, first_refused).startswith("ok via http://warp"), True)
    check("...each WARP proxy asked for a new address", sorted(set(rung)), sorted(W))

    warp_fresh()
    for r in ["", *W]:
        reach.refused(r)
    check("WARP: all resting, the link is not turned away before it is tried",
          raises(lambda: media.check_youtube(YT), media.YouTubeBlocked), False)
    check("...and it downloads once they are back", reach.run(YT, answer()[0]).startswith("ok via http://warp"), True)

    warp_fresh()
    call, tried = answer(refuse=["", *W])
    check("WARP: still refused with new addresses, the clear message", raises(lambda: reach.run(YT, call), reach.YouTubeBlocked), reach.BLOCKED)
    check("...after one more try, not a loop", len(tried), 5)
    before = reach._revived[0]
    call, tried = answer()
    check("...and not brought back again within a minute", (raises(lambda: reach.run(YT, call), reach.YouTubeBlocked), reach._revived[0], tried),
          (reach.BLOCKED, before, []))
finally:
    reach._renew = real_renew
    reach._resting.clear()

check("YouTube's single-video country block is read as a country block",
      reach.is_geo("The uploader has not made this video available in your country"), True)

print(f"\n{len(fails)} failed" if fails else "\nall passed")
sys.exit(1 if fails else 0)
