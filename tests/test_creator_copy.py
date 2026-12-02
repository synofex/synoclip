"""Copying a studio's settings to other studios: every setting goes across, never the name, channels, picture or
running capture; the posting accounts only when asked; only between one person's own studios; the normal checks
still apply; each studio's activity says where its settings came from; at most 50 studios at once. No network."""
import os
import sys
import tempfile

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-copy-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", GOOGLE_CLIENT_ID="",
                  GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="", SYNOFEX_CREDITS="", SYNOFEX_MAX_CREATORS="80")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import creators, ctx, db, profiles, server  # noqa: E402

db.init()
profiles.refresh = lambda *a, **k: None          # channel lookups would reach the internet
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def signup(email):
    c = TestClient(server.app, base_url=BASE, follow_redirects=False)
    r = __import__("_signup").signup(c, {"email": email, "password": "test-pass-123", "name": "Sam Jones"}, ORIGIN)
    assert r.status_code == 200, r.text
    return c, r.json()["user"]


a, ua = signup("copy-ann@example.com")
b, ub = signup("copy-bob@example.com")


def studio(client, name, **extra):
    r = client.post("/api/creators", json={"name": name, **extra}, headers=ORIGIN)
    assert r.status_code == 200, r.text
    return r.json()["id"]


src = studio(a, "Ann plays", channel="https://www.twitch.tv/annplays")
t1 = studio(a, "Second show", channel="https://kick.com/second")
t2 = studio(a, "Third show")
mine_b = studio(b, "Bob plays")

SETTINGS = {"style": "bold", "layout": "full", "min_len": 20, "max_len": 90, "max_clips": 9, "min_score": 70,
            "auto_watch": True, "buffer_min": 30, "live_per_hour": 7, "ai_every_min": 5, "ai_only_on_spike": False,
            "auto_jump_pct": 120, "plan": "pro", "decide_mode": "either", "must_clip_min": 60, "min_gap_min": 4,
            "live_speech": "cloud", "reaction_clips": False, "reaction_min": 70, "live_lang": "ur", "show_screen": False,
            "trigger_words": "clip this", "autopost": True, "clip_mode": "ai", "ai_max_len": 45, "accounts": ["acc-1", "acc-2"], "post_min_score": 85,
            "post_gap_min": 90, "daily_cap": 3, "privacy": "unlisted", "post_footer": "Clipped by Ann",
            "rate_per_1k": 1.5, "niche": "gaming", "always_tags": ["AnnPlays"], "never_tags": ["Twitch"],
            "bleep": False, "bleep_sound": "silence", "bleep_caps": "hide", "bleep_skip": 10, "bleep_extra": ["heck"],
            "facecam_share": 35, "adult_check": "off", "adult_level": 90, "facecam_pos": "bottom", "facecam_sync": 200, "sfx": True, "post_order": "made",
            "music": "hype", "transitions": True, "color": "vivid"}
r = a.put(f"/api/creators/{src}", json=SETTINGS, headers=ORIGIN)
assert r.status_code == 200, r.text
source = r.json()
check("every setting the test sets is a real studio setting",
      sorted(set(creators.DEFAULTS) - set(SETTINGS) - set(creators.COPY_SKIP)), [])
r = a.put(f"/api/creators/{src}", json={"facecam_cam": "0, 70, 25, 30"}, headers=ORIGIN)    # this streamer's webcam box
check("a studio saves its webcam box as shares of the stream", r.json().get("facecam_cam"), [0.0, 0.7, 0.25, 0.3])
check("a webcam box off the stream is refused",
      a.put(f"/api/creators/{src}", json={"facecam_cam": "90, 0, 30, 30"}, headers=ORIGIN).status_code, 400)
a.put(f"/api/creators/{t1}", json={"accounts": ["keep-me"]}, headers=ORIGIN)
with ctx.as_user(ua["id"]):     # things that belong to the studio itself, never copied
    c1 = creators.get(t1)
    c1.update(profiles={"kick": {"name": "Second", "channel": "https://kick.com/second"}},
              profile={"name": "Second"}, live_job="job-x", created=123.0)
    creators._write(c1)

# ---- copy to others
r = a.post(f"/api/creators/{src}/copy", json={"to": [t1, t2]}, headers=ORIGIN)
check("copy to two studios", (r.status_code, r.json()), (200, {"updated": 2, "names": ["Second show", "Third show"]}))
got1, got2 = a.get("/api/creators").json(), None
by = {c["id"]: c for c in got1}
got1, got2 = by[t1], by[t2]
same = [k for k in SETTINGS if k not in ("accounts", "rate_per_1k") and got1[k] != source[k]]
check("every setting is copied", same, [])
check("...to every studio picked", [k for k in SETTINGS if k not in ("accounts", "rate_per_1k") and got2[k] != source[k]], [])
check("campaign pay per 1,000 views stays with each studio", (got1["rate_per_1k"] != source["rate_per_1k"], got2["rate_per_1k"] != source["rate_per_1k"]), (True, True))
check("the name, channels and picture stay",
      (got1["name"], got1["channel"], got1["channels"], got1["profile"].get("name"), got1["created"]),
      ("Second show", "https://kick.com/second", {"kick": "https://kick.com/second"}, "Second", 123.0))
with ctx.as_user(ua["id"]):
    check("...and so does a running capture's link", creators.get(t1).get("live_job"), "job-x")
check("a studio without a channel still has none", (got2["channel"], got2["channels"]), ("", {}))
check("the webcam box is not copied (each streamer's webcam is in another place)", (got1["facecam_cam"], got2["facecam_cam"]), (None, None))
check("posting accounts are not copied unless asked", (got1["accounts"], got2["accounts"]), (["keep-me"], []))
check("the source is unchanged", {k: by[src][k] for k in SETTINGS} == {k: source[k] for k in SETTINGS}, True)
check("each studio's activity says where its settings came from",
      (got1["log"][0]["msg"], got2["log"][0]["msg"]), ("Settings copied from Ann plays", "Settings copied from Ann plays"))

r = a.post(f"/api/creators/{src}/copy", json={"to": [t1], "accounts": True}, headers=ORIGIN)
check("accounts are copied when asked", (r.status_code, a.get("/api/creators").json() and
      {c["id"]: c for c in a.get("/api/creators").json()}[t1]["accounts"]), (200, ["acc-1", "acc-2"]))
r = a.post(f"/api/creators/{src}/copy", json={"to": [t2], "accounts": "yes"}, headers=ORIGIN)
check("only a real true counts as asking for accounts",
      (r.status_code, {c["id"]: c for c in a.get("/api/creators").json()}[t2]["accounts"]), (200, []))

# ---- "copy from": the same call made on the source, to the studio being edited
a.put(f"/api/creators/{t2}", json={"style": "soft", "max_clips": 2}, headers=ORIGIN)
r = a.post(f"/api/creators/{src}/copy", json={"to": [t2]}, headers=ORIGIN)
t2now = {c["id"]: c for c in a.get("/api/creators").json()}[t2]
check("copy from another studio brings its settings back", (r.json()["updated"], t2now["style"], t2now["max_clips"]), (1, "bold", 9))

# ---- only your own studios
r = b.post(f"/api/creators/{src}/copy", json={"to": [mine_b]}, headers=ORIGIN)
check("another person's studio as the source is 404", r.status_code, 404)
before_b = {c["id"]: c for c in b.get("/api/creators").json()}[mine_b]
r = a.post(f"/api/creators/{src}/copy", json={"to": [mine_b]}, headers=ORIGIN)
check("another person's studio as a target is 404", r.status_code, 404)
r = a.post(f"/api/creators/{src}/copy", json={"to": [t2, mine_b]}, headers=ORIGIN)
after_b = {c["id"]: c for c in b.get("/api/creators").json()}[mine_b]
check("...and nothing is changed, not even the own studios in the list",
      (r.status_code, after_b["style"], after_b == before_b, len({c["id"]: c for c in a.get("/api/creators").json()}[t2]["log"])),
      (404, before_b["style"], True, len(t2now["log"])))
check("a made-up studio is 404", a.post("/api/creators/nope/copy", json={"to": [t1]}, headers=ORIGIN).status_code, 404)
check("a bad studio id is 404", a.post("/api/creators/..%2Fx/copy", json={"to": [t1]}, headers=ORIGIN).status_code, 404)

# ---- the body
check("no studios picked is refused", a.post(f"/api/creators/{src}/copy", json={"to": []}, headers=ORIGIN).status_code, 400)
check("a list that is not names is refused", a.post(f"/api/creators/{src}/copy", json={"to": [1, 2]}, headers=ORIGIN).status_code, 400)
check("copying a studio onto itself only is refused", a.post(f"/api/creators/{src}/copy", json={"to": [src]}, headers=ORIGIN).status_code, 400)
check("more than 50 studios is refused", a.post(f"/api/creators/{src}/copy", json={"to": [f"s{i}" for i in range(51)]}, headers=ORIGIN).status_code, 400)
many = [studio(a, f"Extra {i}") for i in range(50)]
r = a.post(f"/api/creators/{src}/copy", json={"to": many}, headers=ORIGIN)
check("exactly 50 is fine", (r.status_code, r.json().get("updated")), (200, 50))
check("a change without our page as its Origin is refused",
      a.post(f"/api/creators/{src}/copy", json={"to": [t1]}, headers={"Origin": "https://evil.example"}).status_code, 403)

# ---- the normal checks still apply to what is copied
with ctx.as_user(ua["id"]):
    bad = creators.get(src)
    bad.update(max_clips=999, privacy="everyone", live_lang="xx", min_len=10, max_len=30)
    creators._write(bad)
r = a.post(f"/api/creators/{src}/copy", json={"to": [t2]}, headers=ORIGIN)
check("a setting that fails the checks stops the copy", (r.status_code, "language" in r.json().get("detail", "")), (400, True))
with ctx.as_user(ua["id"]):
    bad = creators.get(src)
    bad.update(live_lang="en")
    creators._write(bad)
r = a.post(f"/api/creators/{src}/copy", json={"to": [t2]}, headers=ORIGIN)
t2now = {c["id"]: c for c in a.get("/api/creators").json()}[t2]
check("numbers and choices are kept in range, as on a normal save", (r.status_code, t2now["max_clips"], t2now["privacy"]), (200, 20, "public"))
with ctx.as_user(ua["id"]):
    bad = creators.get(src)
    bad.update(min_len=60, max_len=30)
    creators._write(bad)
check("shortest clip longer than longest is refused", a.post(f"/api/creators/{src}/copy", json={"to": [t2]}, headers=ORIGIN).status_code, 400)

sys.exit(1 if fails else 0)
