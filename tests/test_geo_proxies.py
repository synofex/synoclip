"""Channels YouTube blocks in the server's country: the country proxies are tried one at a time until one works,
the one that worked is remembered for the channel (and used first next time), passwords never show, the admin
routes are for admins only, and a video link pasted as a channel becomes its channel. YouTube is never contacted."""
import os
import sys
import tempfile

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-geo-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", GOOGLE_CLIENT_ID="",
                  GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="", SYNOFEX_CREDITS="", SYNOFEX_YT_PROXY="",
                  SYNOFEX_GEO_PROXIES="", SYNOFEX_GEO_PROXY="", SYNOFEX_SERVER_COUNTRY="")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import db, profiles, reach, server  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}
URL = "https://www.youtube.com/@MrJayPlays/live"
GEO = "ERROR: [youtube] x: This content is currently unavailable in this country because of an order from the government"
G1 = "http://gus:geo-secret-one@us.example.com:8000"
G2 = "http://gae:geo-secret-two@ae.example.com:8000"
G3 = "socks5://gsg:geo-secret-three@sg.example.com:1080"


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def raises(fn, kind=Exception):
    try:
        fn()
    except kind as e:
        return str(e) or True
    return False


def answer(works=()):
    """A stand-in YouTube: blocked in this country except through the routes named."""
    tried = []

    def call(route):
        tried.append(route)
        if route in works:
            return "ok via " + route
        raise RuntimeError(GEO)
    return call, tried


# ---- no country proxy: the clear message
reach._resting.clear()
call, tried = answer()
msg = raises(lambda: reach.run(URL, call), reach.GeoBlocked)
check("blocked here with no country proxy: the clear message",
      msg, "YouTube blocks this channel in the server's country (India). It can be added once a proxy in another country "
           "is set up. You can add a proxy in another country in Settings, Proxies.")
check("...after one try from this server", tried, [""])
check("the message names another country when the server is elsewhere",
      (os.environ.update(SYNOFEX_SERVER_COUNTRY="Germany"), reach.geo_message())[1], lambda m: "(Germany)" in m)
os.environ["SYNOFEX_SERVER_COUNTRY"] = ""

# ---- from .env: blocked here, the first proxy blocked too, the second works
os.environ["SYNOFEX_GEO_PROXIES"] = f"us={G1},ae={G2},sg={G3}"
check("country proxies come from .env with their countries", [(p["country"], p["source"]) for p in reach.geo_proxies()],
      [("US", "env"), ("AE", "env"), ("SG", "env")])
call, tried = answer(works=[G2])
check("blocked here and through the first proxy: the second gets it", reach.run(URL, call), "ok via " + G2)
check("...tried in turn: here, US, AE", tried, ["", G1, G2])
key = reach.route_key(URL)
check("...and remembered for this channel", (key, reach._geo_routes()[key]["country"]), ("@mrjayplays", "AE"))
saved = open(reach._geo_routes_file(), encoding="utf-8").read()
check("...in a small file, with no address or password in it", ("@mrjayplays" in saved, "geo-secret" in saved, "example.com" in saved), (True, False, False))
call, tried = answer(works=[G2])
reach.run("https://www.youtube.com/@MrJayPlays", call)
check("the next request for the channel goes straight to that country", tried, [G2])
reach._geo_mem.clear()
reach._geo_mem_loaded[0] = False
call, tried = answer(works=[G2])
reach.run(URL, call)
check("...also after a restart (read back from the file)", tried, [G2])
check("the remembered country can be asked for", reach.remembered_country(URL), "AE")
call, tried = answer(works=[G1])
check("if the remembered one stops working, the others are tried", (reach.run(URL, call), tried), ("ok via " + G1, [G2, "", G1]))
check("...and the new one is remembered", reach._geo_routes()[key]["country"], "US")
call, tried = answer(works=[G3])
check("a live recording only uses http country proxies (ffmpeg can't use socks)",
      (raises(lambda: reach.run("https://www.youtube.com/@Other/live", call, http_only=True), reach.GeoBlocked) is not False, G3 in tried), (True, False))
call, tried = answer()
msg = raises(lambda: reach.run("https://www.youtube.com/@Nowhere", call), reach.GeoBlocked)
check("every country blocked: says so, and how many were tried", (bool(msg) and "3 country proxies" in msg, "geo-secret" in str(msg)), (True, False))
check("an ordinary error is passed on, not treated as a block",
      raises(lambda: reach.run(URL, lambda r: (_ for _ in ()).throw(RuntimeError("Video unavailable")))), "Video unavailable")
check("error text never carries a proxy's login", reach.scrub(f"Unable to connect to proxy {G1}: refused"), lambda t: "geo-secret" not in t and "gus" not in t)

# ---- the route a live recording uses is the one that worked (ffmpeg -http_proxy gets it)
import studio.live as live  # noqa: E402
import yt_dlp  # noqa: E402


class FakeYDL:
    def __init__(self, opts):
        self.opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def extract_info(self, url, download=False):
        if self.opts.get("proxy") != G2:
            raise RuntimeError(GEO)
        return {"is_live": True, "id": "XuYm5c0Xfs4", "title": "t", "url": "https://manifest.example/x.m3u8"}

    def urlopen(self, req):
        class R:
            headers = {}

            def read(self, n=-1):
                return b'<script>ytcfg.set({"GL":"AE","INNERTUBE":1})</script>'
        return R()


real = yt_dlp.YoutubeDL
yt_dlp.YoutubeDL = FakeYDL
try:
    reach._geo_mem.clear()
    info = live.resolve("https://www.youtube.com/@Blockedlive/live")
    check("a geo-blocked live stream is recorded through the proxy that works", (info["proxy"], info["urls"], info["id"]),
          (G2, ["https://manifest.example/x.m3u8"], "XuYm5c0Xfs4"))

    # ---- the admin routes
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
    check("not an admin: the country proxy routes are not there",
          (b.get("/api/setup/geo").status_code, b.post("/api/setup/geo", json={"country": "us", "url": G1}, headers=ORIGIN).status_code,
           b.post("/api/setup/geo/x/test", headers=ORIGIN).status_code, b.delete("/api/setup/geo/x", headers=ORIGIN).status_code),
          (404, 404, 404, 404))
    v = a.get("/api/setup/geo").json()
    check("the admin sees country and host, never the login", ([(p["country"], p["host"], p["secret"]) for p in v["proxies"]][:1],
                                                                 "geo-secret" in str(v), "gus" in str(v)),
          ([("US", "us.example.com:8000", True)], False, False))
    r = a.post("/api/setup/geo", json={"country": "sg", "url": "http://kim:geo-secret-four@sg2.example.com:3128"}, headers=ORIGIN)
    check("the admin can add one", (r.status_code, "geo-secret" in r.text, any(p["host"] == "sg2.example.com:3128" and p["source"] == "saved" for p in r.json()["proxies"])),
          (200, False, True))
    check("...a bad address is explained", a.post("/api/setup/geo", json={"country": "us", "url": "nope"}, headers=ORIGIN).status_code, 400)
    check("...a country is needed", a.post("/api/setup/geo", json={"country": "", "url": G1}, headers=ORIGIN).status_code, 400)
    new = next(p for p in a.get("/api/setup/geo").json()["proxies"] if p["host"] == "sg2.example.com:3128")
    t = a.post(f"/api/setup/geo/{new['id']}/test", headers=ORIGIN).json()
    check("the test opens YouTube through it and says from which country", (t["result"]["ok"], t["result"]["country"]), (True, "AE"))
    env_one = next(p for p in a.get("/api/setup/geo").json()["proxies"] if p["source"] == "env")
    check("one from .env can't be removed here (it says where it is)", a.delete(f"/api/setup/geo/{env_one['id']}", headers=ORIGIN).status_code, 400)
    r = a.delete(f"/api/setup/geo/{new['id']}", headers=ORIGIN)
    check("a saved one can be removed", (r.status_code, any(p["id"] == new["id"] for p in r.json()["proxies"])), (200, False))
    log = __import__("studio.admin", fromlist=["x"]).audit()
    check("the admin log names country and host, never the password", ("sg2.example.com" in str(log), "geo-secret" in str(log)), (True, False))
    check("the saved file is the server's own", reach._geo_file().exists(), True)

    # ---- a video link pasted as the channel: its channel is used, and the studio says so
    profiles.channel_of = lambda u: {"url": "https://www.youtube.com/@DuckyReloaded1", "name": "Ducky Reloaded"} if profiles.yt_video_id(u) else None
    profiles.refresh = lambda *a, **k: None
    r = a.post("/api/creators", json={"name": "Ducky", "channel": "https://www.youtube.com/live/XuYm5c0Xfs4?si=abc"}, headers=ORIGIN)
    c = r.json()
    check("New studio with a live video link: the channel is used", (r.status_code, c["channel"], c["channels"], c.get("note")),
          (200, "https://www.youtube.com/@DuckyReloaded1", {"youtube": "https://www.youtube.com/@DuckyReloaded1"}, "Using the channel Ducky Reloaded"))
    r = a.put(f"/api/creators/{c['id']}", json={"channels": {"youtube": "https://youtu.be/XuYm5c0Xfs4"}}, headers=ORIGIN)
    check("Link with a video link: the same", (r.status_code, r.json()["channels"]["youtube"], r.json().get("note")),
          (200, "https://www.youtube.com/@DuckyReloaded1", "Using the channel Ducky Reloaded"))
    r = a.put(f"/api/creators/{c['id']}", json={"show_screen": False}, headers=ORIGIN)
    check("'Show the live screen' is saved per studio", (r.status_code, r.json()["show_screen"], "note" in r.json()), (200, False, False))
    check("a made-up speech language is refused", a.put(f"/api/creators/{c['id']}", json={"live_lang": "xx"}, headers=ORIGIN).status_code, 400)
    rows = a.get("/api/creators").json()
    check("studio rows say what is being recorded (nothing now)", [x.get("live_rec") for x in rows], [None])
finally:
    yt_dlp.YoutubeDL = real

print(f"\n{len(fails)} failed" if fails else "\nall passed")
sys.exit(1 if fails else 0)
