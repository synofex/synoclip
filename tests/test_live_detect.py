"""Is a YouTube channel live? Saved bits of YouTube's pages (the old marker, today's player data, the loose markers,
a stream that has not started, a channel that is not live), yt-dlp stand-ins (live, starting soon, blocked in this
country), video links used as channels, a channel's name read from the page's own data, the live language
(Urdu told from Hindi, a chosen language sent with every piece, Roman Urdu and Roman Hindi spelling), and the
studio's "Show the live screen" setting. YouTube itself is never contacted: stand-ins answer."""
import json
import os
import sys
import tempfile
from unittest.mock import patch

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-livedetect-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="", SYNOFEX_AI_KEY_FILE="", SYNOFEX_AI_MODELS="",
                  SYNOFEX_STT_PROVIDER="", SYNOFEX_STT_KEY="", SYNOFEX_STT_KEY_FILE="", SYNOFEX_CREDITS="",
                  SYNOFEX_YT_PROXY="", SYNOFEX_GEO_PROXIES="", SYNOFEX_GEO_PROXY="", SYNOFEX_SERVER_COUNTRY="",
                  SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765")
sys.path.insert(0, ".")
import numpy as np  # noqa: E402

from studio import auth, cloud_asr, creators, ctx, db, jobs, live, profiles, reach, roman, transcribe  # noqa: E402

db.init()
fails = []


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


# ================================================================ stand-ins for YouTube and yt-dlp
PAGES, ASKED, YDL = {}, [], {}
GEO_TXT = ("ERROR: [youtube] abc: This content is currently unavailable in this country because of an order from "
           "the government")


def fake_html(url):
    ASKED.append(url)
    if url not in PAGES:
        raise RuntimeError("timed out")
    got = PAGES[url]
    if isinstance(got, Exception):
        raise got
    return got


def fake_ydl(url):
    YDL.setdefault("asked", []).append(url)
    got = YDL.get(url, RuntimeError("Unable to connect: timed out"))
    if isinstance(got, Exception):
        raise got
    return got


profiles._yt_html = fake_html
profiles._ydl_info = fake_ydl
profiles._picture = lambda url: None


def player(vd, lb=None, ps=None, before="", after="", owner=""):
    pr = {"playabilityStatus": ps or {"status": "OK"}, "videoDetails": vd,
          "microformat": {"playerMicroformatRenderer": {**({"liveBroadcastDetails": lb} if lb else {}),
                                                        **({"ownerProfileUrl": owner} if owner else {})}}}
    return (f'<html><head><link rel="canonical" href="undefined"></head><body>{before}'
            f'<script>var ytInitialPlayerResponse = {json.dumps(pr)};var meta = 1;</script>{after}</body></html>')


WATCHING = '"viewCount":{"runs":[{"text":"29,975"},{"text":" watching now"}]},"isLive":true'

# ---- today's page: the player data says it clearly
html = player({"videoId": "XuYm5c0Xfs4", "title": "Playing GTA 6", "isLive": True, "isLiveContent": True},
              {"isLiveNow": True, "startTimestamp": "2026-11-18T10:00:09+00:00"},
              before='<a href="/watch?v=ZZZZZZZZZZZ">"videoId":"ZZZZZZZZZZZ"</a>', after=WATCHING)
st = profiles._yt_state(html)
check("the player data says live", (st["live"], st["guess"]), (True, False))
check("...the video id is the playing one, not the first one on the page", st["embed"], "XuYm5c0Xfs4")
check("...with its title, viewers and start time", (st["title"], st["viewers"], st["started"]), ("Playing GTA 6", 29975, 1794996009))
html_live_no_now = player({"videoId": "AAAAAAAAAAA", "title": "x", "isLive": True}, {"startTimestamp": "2026-11-18T10:00:09Z"})
check("isLive in videoDetails is enough when isLiveNow is missing", profiles._yt_state(html_live_no_now)["live"], True)

# ---- a stream that starts later
up = player({"videoId": "BBBBBBBBBBB", "title": "Big stream", "isUpcoming": True, "isLiveContent": True},
            {"isLiveNow": False, "startTimestamp": "2026-11-20T15:00:00+00:00"},
            ps={"status": "LIVE_STREAM_OFFLINE", "reason": "Live stream offline", "liveStreamability": {"liveStreamabilityRenderer": {
                "offlineSlate": {"liveStreamOfflineSlateRenderer": {"scheduledStartTime": "1795186800"}}}}})
st = profiles._yt_state(up)
check("'will begin soon' is not live, but upcoming with its start time", (st["live"], st["upcoming"], st["starts"]), (False, True, 1795186800))

# ---- an ended stream or an ordinary video
st = profiles._yt_state(player({"videoId": "CCCCCCCCCCC", "title": "Old stream", "isLiveContent": True},
                               {"isLiveNow": False, "startTimestamp": "2026-01-01T00:00:00Z", "endTimestamp": "2026-01-01T03:00:00Z"}))
check("an ended stream is not live", (st["live"], st["upcoming"], st["guess"]), (False, False, False))

# ---- the old marker, with no player data
old = '<html><link rel="canonical" href="https://www.youtube.com/watch?v=DDDDDDDDDDD"><script>x={"isLiveNow":true}</script></html>'
st = profiles._yt_state(old)
check("the old marker alone still counts (to be confirmed)", (st["live"], st["guess"], st["embed"]), (True, True, "DDDDDDDDDDD"))

# ---- the page the server saw: no isLiveNow, canonical "undefined", no og:title; isLive, a LIVE badge, watching now
odd = ('<html><link rel="canonical" href="undefined"><meta property="og:title" content="">'
       '<script>y={"thumbnailOverlayTimeStatusRenderer":{"style":"LIVE"},"isLive":true,'
       '"videoDetails":{"videoId":"XuYm5c0Xfs4","title":"t"}}</script><span>12,345 watching now</span></html>')
st = profiles._yt_state(odd)
check("the new loose markers are seen", (st["live"], st["guess"], st["embed"], st["viewers"]), (True, True, "XuYm5c0Xfs4", 12345))
check("an empty page says nothing clearly", profiles._yt_state("<html></html>"), None)
chan = '<html><script>var ytInitialData = {"metadata":{"channelMetadataRenderer":{"title":"Someone"}}};</script></html>'
check("/live that lands on the channel page means not live", profiles._yt_state(chan)["live"], False)

# ================================================================ live_now for YouTube, end to end
PAGES["https://www.youtube.com/@Clear/live"] = html
ASKED.clear(); YDL.clear()
got = profiles.live_now("YouTube", "https://www.youtube.com/@Clear")
check("a clear page: live, with the video id for the player", (got["live"], got["embed"]), (True, "XuYm5c0Xfs4"))
check("...without asking yt-dlp (fast)", YDL.get("asked"), None)
PAGES["https://www.youtube.com/@Off/live"] = chan
check("a channel that is not live is offline", profiles.live_now("YouTube", "https://www.youtube.com/@Off/live")["live"], False)
check("...still without yt-dlp", YDL.get("asked"), None)

PAGES["https://www.youtube.com/@Odd/live"] = odd
YDL["https://www.youtube.com/@Odd/live"] = {"id": "XuYm5c0Xfs4", "live_status": "is_live", "is_live": True,
                                            "title": "Playing GTA 6 2026-11-18 10:00", "concurrent_view_count": 30001,
                                            "release_timestamp": 1794996009}
got = profiles.live_now("YouTube", "https://www.youtube.com/@Odd")
check("loose markers: yt-dlp confirms, and its details are used", (got["live"], got["embed"], got["viewers"], got["title"]),
      (True, "XuYm5c0Xfs4", 30001, "Playing GTA 6"))
YDL["https://www.youtube.com/@Odd/live"] = {"id": "XuYm5c0Xfs4", "live_status": "was_live"}
profiles._ydl_memo.clear()
check("...and if yt-dlp says it is over, it is offline", profiles.live_now("YouTube", "https://www.youtube.com/@Odd")["live"], False)
profiles._ydl_memo.clear()
YDL["https://www.youtube.com/@Odd/live"] = RuntimeError("Unable to connect: timed out")
got = profiles.live_now("YouTube", "https://www.youtube.com/@Odd")
check("...if yt-dlp cannot answer, the page's word counts", (got["live"], got["embed"]), (True, "XuYm5c0Xfs4"))

PAGES["https://www.youtube.com/@Soon/live"] = "<html></html>"
YDL["https://www.youtube.com/@Soon/live"] = {"id": "EEEEEEEEEEE", "live_status": "is_upcoming", "release_timestamp": 1795186800, "title": "Soon"}
got = profiles.live_now("YouTube", "https://www.youtube.com/@Soon")
check("yt-dlp: a stream starting later is upcoming, not live", (got["live"], got["upcoming"], got["starts"]), (False, True, 1795186800))
n = len(YDL["asked"])
profiles.live_now("YouTube", "https://www.youtube.com/@Soon")
check("...and yt-dlp is not asked again for a while", len(YDL["asked"]), n)

YDL["https://www.youtube.com/@Gone/live"] = RuntimeError("ERROR: [youtube] @Gone: The channel is not currently live")
check("yt-dlp 'not currently live' is offline, not an error", profiles.live_now("YouTube", "https://www.youtube.com/@Gone")["live"], False)
YDL["https://www.youtube.com/@Later/live"] = RuntimeError("ERROR: [youtube] x: This live event will begin in 3 hours.")
check("yt-dlp 'will begin in' is upcoming", profiles.live_now("YouTube", "https://www.youtube.com/@Later")["upcoming"], True)
YDL["https://www.youtube.com/@Blocked/live"] = reach.GeoBlocked(reach.geo_message())
got = profiles.live_now("YouTube", "https://www.youtube.com/@Blocked")
check("yt-dlp blocked in this country: offline, marked as blocked", (got["live"], got.get("geo")), (False, True))

# ================================================================ video links used as channels
WATCH = "https://www.youtube.com/watch?v=XuYm5c0Xfs4"
PAGES[WATCH] = player({"videoId": "XuYm5c0Xfs4", "title": "Playing GTA 6", "isLive": True, "author": "Ducky Reloaded",
                       "channelId": "UCswWwr0x1LIY-9V22r1wRbQ"}, {"isLiveNow": True}, owner="http://www.youtube.com/@DuckyReloaded1")
check("video ids are found in every kind of video link",
      [profiles.yt_video_id(u) for u in ("https://www.youtube.com/live/XuYm5c0Xfs4?si=abc", "https://youtu.be/XuYm5c0Xfs4",
                                         WATCH, "https://www.youtube.com/shorts/XuYm5c0Xfs4", "https://www.youtube.com/@DuckyReloaded1",
                                         "https://www.twitch.tv/videos/12345678901")],
      ["XuYm5c0Xfs4"] * 4 + ["", ""])
check("a live video link is resolved to the channel that posted it",
      profiles.channel_of("https://www.youtube.com/live/XuYm5c0Xfs4?si=abc"), {"url": "https://www.youtube.com/@DuckyReloaded1", "name": "Ducky Reloaded"})
PAGES["https://www.youtube.com/@DuckyReloaded1/live"] = html
ASKED.clear()
got = profiles.live_now("YouTube", "https://www.youtube.com/live/XuYm5c0Xfs4?si=abc")
check("...and its live check looks at that channel, not at '<video link>/live'",
      (got["live"], ASKED, any("XuYm5c0Xfs4/live" in u for u in ASKED)), (True, ["https://www.youtube.com/@DuckyReloaded1/live"], False))
PAGES["https://www.youtube.com/watch?v=FFFFFFFFFFF"] = player({"videoId": "FFFFFFFFFFF", "title": "x", "isLive": True}, {"isLiveNow": True})
YDL["https://www.youtube.com/watch?v=FFFFFFFFFFF"] = RuntimeError("Unable to connect")
got = profiles.live_now("YouTube", "https://youtu.be/FFFFFFFFFFF")
check("a video whose channel can't be found: that video's own live state is checked", (got["live"], got["embed"]), (True, "FFFFFFFFFFF"))
YDL["https://www.youtube.com/watch?v=GGGGGGGGGGG"] = {"id": "GGGGGGGGGGG", "uploader_url": "https://www.youtube.com/@Owner", "channel": "Owner"}
check("...yt-dlp names the channel when the page does not", profiles.channel_of("https://youtu.be/GGGGGGGGGGG"),
      {"url": "https://www.youtube.com/@Owner", "name": "Owner"})

# ---- the channel's profile, and the preview the New studio dialog shows
PAGES["https://www.youtube.com/@DuckyReloaded1"] = ('<html><meta property="og:title" content="Ducky Reloaded">'
                                                   '<meta property="og:image" content="https://yt3.googleusercontent.com/a=s900">'
                                                   '<script>{"content":"428K subscribers"}</script></html>')
p = profiles.preview("https://www.youtube.com/live/XuYm5c0Xfs4?si=abc")
check("preview of a video link shows the channel and says so",
      (p["name"], p["followers"], p["channel"], p["note"]), ("Ducky Reloaded", "428K subscribers", "https://www.youtube.com/@DuckyReloaded1", "Using the channel Ducky Reloaded"))

# ---- the name from the page's own data when the share tags are empty
PAGES["https://www.youtube.com/@MrJayPlays"] = ('<html><meta property="og:title" content=""><script>var ytInitialData = '
    + json.dumps({"metadata": {"channelMetadataRenderer": {"title": "MrJayPlays", "avatar": {"thumbnails": [{"url": "https://yt3.googleusercontent.com/s88"},
                                                                                                      {"url": "https://yt3.googleusercontent.com/s900"}]}}}})
    + ';</script><span>{"content":"945K subscribers"}</span></html>')
PICS = []
profiles._picture = lambda url: (PICS.append(url), None)[1]
f = profiles.fetch("https://www.youtube.com/@MrJayPlays")
check("no og:title: the name comes from channelMetadataRenderer", (f["name"], f["followers"]), ("MrJayPlays", "945K subscribers"))
check("...with the biggest avatar", PICS[-1], "https://yt3.googleusercontent.com/s900")

# ---- yt-dlp's channel details when the page has nothing
PAGES["https://www.youtube.com/@Bare"] = "<html></html>"
profiles._ydl_channel = lambda url: {"channel": "Bare Channel", "channel_follower_count": 15800,
                                     "thumbnails": [{"url": "https://yt3.googleusercontent.com/banner", "id": "banner_uncropped"},
                                                    {"url": "https://yt3.googleusercontent.com/avatar", "id": "avatar_uncropped"}]}
f = profiles.fetch("https://www.youtube.com/@Bare")
check("an empty page: name, followers and avatar from yt-dlp", (f["name"], f["followers"], PICS[-1]),
      ("Bare Channel", "15.8K subscribers", "https://yt3.googleusercontent.com/avatar"))

# ---- blocked in this country: the clear message, and a hiccup is not remembered
PAGES["https://www.youtube.com/@Geo"] = "<html></html>"
profiles._ydl_channel = lambda url: reach.run(url, lambda route: (_ for _ in ()).throw(RuntimeError(GEO_TXT)))
msg = raises(lambda: profiles.fetch("https://www.youtube.com/@Geo"), ValueError)
check("a geo-blocked channel gets the clear message",
      msg, "YouTube blocks this channel in the server's country (India). It can be added once a proxy in another country "
           "is set up. You can add a proxy in another country in Settings, Proxies.")
check("...which is remembered for a minute (a clear answer)", profiles._cache.get("https://www.youtube.com/@Geo", (0, 1))[1], None)
profiles._ydl_channel = lambda url: (_ for _ in ()).throw(RuntimeError("Connection reset by peer"))
check("a hiccup (network or proxy) is passed on", bool(raises(lambda: profiles.fetch("https://www.youtube.com/@Hiccup"), RuntimeError)), True)
check("...and not remembered, so the next try asks again", "https://www.youtube.com/@Hiccup" in profiles._cache, False)

# ================================================================ the studio's settings
check("'Show the live screen' is on by default", creators.DEFAULTS["show_screen"], True)
check("...and saved as yes or no, whatever is sent", [creators._clean({"show_screen": v})["show_screen"] for v in (False, "false", "0", "1", True, "on")],
      [False, False, False, True, True, True])
check("the speech language: Automatic by default", creators.DEFAULTS["live_lang"], "auto")
check("...a known language is kept", creators._clean({"live_lang": "UR"})["live_lang"], "ur")
check("...anything else is refused", bool(raises(lambda: creators._clean({"live_lang": "klingon"}), ValueError)), True)

# ================================================================ live speech: Urdu told from Hindi, chosen languages, Roman spelling
SR = 16000
SENT = []                                  # the language sent with each piece ("" = none)
SAY = {"lang": "hindi", "words": ["अस्सलाम", "अलैकुम", "यार", "बहुत", "अच्छा", "इंशाअल्लाह", "शुक्रिया", "पाकिस्तान"]}
cloud_asr.encode = lambda samples: int(len(samples)).to_bytes(8, "little")


def fake_send(body, c, tries=None):
    secs = int.from_bytes(body, "little") / SR
    SENT.append(c.get("language") or "")
    ws = SAY["words"]
    return {"language": SAY["lang"], "duration": secs,
            "words": [{"word": ws[i % len(ws)], "start": i + 0.1, "end": i + 0.6} for i in range(int(secs))]}


cloud_asr._send = fake_send
transcribe.transcribe = lambda audio, on_progress=None, cloud=True, language=None: []
live.creators.log = lambda *a, **k: None
ME = auth.local_user().id
cloud_asr.save("groq", "whisper-large-v3-turbo", "", "gsk_test_key_123456789")
rng = np.random.default_rng(3)


def noise(seconds):
    x = rng.normal(0, 3000, int(seconds * SR))
    for t in range(0, int(seconds), 5):
        x[t * SR: t * SR + SR // 5] *= 0.02
    return np.clip(x, -32768, 32767).astype(np.int16)


def session(**over):
    with ctx.as_user(ME):
        job = jobs.create({"type": "live", "url": "https://www.youtube.com/@DuckyReloaded1/live", "name": "Ducky live"}, {},
                          enqueue=False, kind="live")
    s = live.Session(job, {**creators.DEFAULTS, **over})
    s.PICK_EVERY = 0
    return s


def feed_and_drain(s, seconds):
    data = noise(seconds).tobytes()
    with s.lock:
        s.pending += data
        s.samples += len(data) // 2
    with ctx.as_user(ME):
        idle = 0
        for _ in range(400):
            if s._transcribe_step():
                idle = 0
            elif s._cloud is None:
                idle += 1
                if idle >= 2:
                    return
    raise AssertionError("transcription never settled")


SENT.clear()
s = session()
feed_and_drain(s, 50)
check("auto: Urdu heard as 'Hindi' is shown as Hindi at first", (s.lang, s.lang_pinned), ("hi", False))
s._publish()
check("...the card says the language is still being checked", (s.job["live"]["lang"], s.job["live"]["lang_pinned"]), ("hi", False))
feed_and_drain(s, 60)
check("after the evidence window, the words decide: Urdu, pinned", (s.lang, s.lang_pinned, s.job["lang"], s.job["cap_style"]), ("ur", True, "ur", "pk"))
before = len(SENT)
feed_and_drain(s, 60)
check("...and later pieces are sent with language=ur", SENT[before:] and all(x == "ur" for x in SENT[before:]), True)
check("...pieces before the decision were sent without a language", SENT[0], "")
SAY["words"] = ["नमस्ते", "भारत", "धन्यवाद", "जी"]
feed_and_drain(s, 60)
check("never flip-flops: Hindi-sounding words later do not change it", (s.lang, s.job["cap_style"]), ("ur", "pk"))
s._publish()
said = " ".join(x["text"] for x in s.job["live"]["said"])
check("the live transcript is in Roman letters, not Devanagari", (bool(said), roman.needs_roman(said)), (True, False))
check("the card says Urdu, Roman Urdu", (s.job["live"]["lang"], s.job["live"]["style"]), ("ur", "pk"))

SAY["words"] = ["यार", "बहुत", "अच्छा", "नहीं", "है"]
SENT.clear()
s = session(live_lang="hi")
feed_and_drain(s, 80)
check("a chosen language is sent with every piece", (len(SENT) >= 2, set(SENT)), (True, {"hi"}))
check("...and shown from the start", (s.lang, s.lang_pinned, s.job["cap_style"]), ("hi", True, "in"))
s._publish()
hindi_said = " ".join(x["text"] for x in s.job["live"]["said"]).lower()
check("Hindi: the transcript is Roman Hindi (bahut, accha, nahin)", all(w in hindi_said for w in ("bahut", "accha", "nahin")), True)
s.settings = {**s.settings, "live_lang": "ur"}       # the person picks Urdu on the card's language pill
SENT.clear()
feed_and_drain(s, 60)
check("choosing another language mid-stream takes effect on the next pieces", (s.lang, set(SENT), s.job["cap_style"]), ("ur", {"ur"}, "pk"))
s._publish()
urdu_said = " ".join(x["text"] for x in s.job["live"]["said"]).lower()
check("...the same Devanagari now shows as Roman Urdu (bohat, acha, nahi)",
      (all(w in urdu_said for w in ("bohat", "acha", "nahi")), "bahut" in urdu_said, "nahin" in urdu_said), (True, False, False))

ws = [{"w": w, "s": float(i), "e": i + 0.5} for i, w in enumerate(["यार", "बहुत", "अच्छा", "है,", "नहीं", "क्या"])]
check("transcript lines: Roman Urdu when the studio is Urdu",
      live.transcript_lines(ws, 6, "pk")[0]["text"].lower(), lambda t: "bohat acha" in t and "nahi " in t + " ")
check("transcript lines: Roman Hindi when it is Hindi",
      live.transcript_lines(ws, 6, "in")[0]["text"].lower(), lambda t: "bahut accha" in t and "nahin" in t)
check("clip captions follow the same spelling", ([w["w"] for w in roman.words(ws, "pk")][1:3], [w["w"] for w in roman.words(ws, "in")][1:3]),
      (["bohat", "acha"], ["bahut", "accha"]))

# ================================================================ the recording's own video id for the live screen
check("the recording's player id: YouTube video id, Twitch login, Kick channel",
      [live._embed_of("https://www.youtube.com/@x/live", {"id": "XuYm5c0Xfs4"}), live._embed_of("https://www.twitch.tv/SomeOne", {}),
       live._embed_of("https://kick.com/some-one", {}), live._embed_of("https://www.youtube.com/@x/live", {"id": "bad"})],
      ["XuYm5c0Xfs4", "someone", "some-one", ""])

# seen live: "This live event will begin in a few moments" was logged as a failed recording; it now waits
s_up = session()
_resolve, _calls, _waits = live.resolve, [], []
def _not_yet(url):
    _calls.append(url)
    if len(_calls) >= 3:
        s_up.stop_flag.set()               # end the test after the third look
    raise live.NotLive("ERROR: [youtube] XuYm5c0Xfs4: This live event will begin in a few moments.")
live.resolve = _not_yet
s_up.stop_flag.wait = lambda t=None: _waits.append(t) or s_up.stop_flag.is_set()
s_up._ingest()
live.resolve = _resolve
check("an announced stream is waited for (looked at again every minute), not logged as a failed recording",
      (len(_calls), _waits[:2], bool(s_up.job.get("error")), "Waiting for the stream to start" in (s_up.job.get("stage") or "")),
      (3, [60, 60], False, True))

# seen live: a recording started just as the stream ended showed a red "Recording failed"
s_end = session()
def _ended(url):
    raise live.NotLive("ERROR: [youtube:tab] @GamerFleet: The channel is not currently live")
live.resolve = _ended
s_end.stop_flag.wait = lambda t=None: s_end.stop_flag.is_set()
s_end._ingest()
live.resolve = _resolve
check("a stream that had already ended is noted quietly, not as a failed recording",
      (s_end.job.get("not_live"), bool(s_end.job.get("error"))), (True, False))

kick = "https://kick.com/coringa"
creator = {"id": "coringa", "name": "Coringa", "channel": kick, "channels": {"kick": kick}}
playable = {"urls": ["https://example.com/live.m3u8"], "title": "Coringa is live", "uploader": "coringa"}
from studio import plans
with ctx.as_user(auth.local_user().id), patch.object(live.credits, "short", return_value=False), \
        patch.object(plans, "has", return_value=True), patch.object(profiles, "live_shared", return_value={"live": True}), \
        patch.object(live, "resolve", side_effect=[live.NotLive("Failed to download m3u8: 404"), playable]), \
        patch.object(live, "start_session") as start, patch.object(live.alerts, "notify"), patch.object(creators, "log"):
    live._watch_one(creator)
    check("a stale Kick live status with a missing playlist never creates a recording", start.call_count, 0)
    live._watch_one(creator)
    check("a playable Kick stream is handed directly to the recording", (start.call_count, start.call_args.kwargs),
          (1, {"stream": playable}))

# seen on the server: YouTube's "confirm you're not a bot" page, and yt-dlp finds the stream's video but no live state
YDL["https://www.youtube.com/@botcheck/live"] = {"id": "XuYm5c0Xfs4", "title": "GTA 6 Marathon", "is_live": None, "live_status": None}
st = profiles._ydl_state("https://www.youtube.com/@botcheck/live")
check("bot check: a video on a channel's /live page counts as live, with its id for the screen", (st["live"], st["embed"]), (True, "XuYm5c0Xfs4"))
YDL["https://www.youtube.com/watch?v=AAAAAAAAAAA"] = {"id": "AAAAAAAAAAA", "title": "old video", "is_live": None, "live_status": None}
check("...but an ordinary video link with no live state is not taken as live", profiles._ydl_state("https://www.youtube.com/watch?v=AAAAAAAAAAA")["live"], False)

print(f"\n{len(fails)} failed" if fails else "\nall passed")
sys.exit(1 if fails else 0)
