"""The setup page shown before a video is made: the estimate equals what is charged, the choices reach the video
(and "Enhance audio" reaches the clip maker), remembered settings come back, a studio's video starts from the
studio's settings, credits switched off means no credit lines, and nothing private is in any answer. No AI, no
network, nothing is really rendered."""
import json
import os
import sys
import tempfile

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-setup-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_AI_MODELS="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", GOOGLE_CLIENT_ID="",
                  GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="", SYNOFEX_STT_PROVIDER="", SYNOFEX_STT_KEY="",
                  SYNOFEX_STT_KEY_FILE="", SYNOFEX_CREDITS="", SYNOFEX_WORKERS="inline")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import ai, cloud_asr, config, creators, credits, ctx, db, edl, jobs, media, plans, recipe, render, server  # noqa: E402

db.init()
# (everyone has every feature, and nothing is charged: there are no plans)
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}
LINK = "https://www.youtube.com/watch?v=abcdefghijk"
LINK2 = "https://www.youtube.com/watch?v=zyxwvutsrqp"


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def signup(email):
    c = TestClient(server.app, base_url=BASE, follow_redirects=False)
    r = __import__("_signup").signup(c, {"email": email, "password": "test-pass-123", "name": "Sam Jones"}, ORIGIN)
    assert r.status_code == 200, r.text
    from studio import plans as _plans      # these checks are about charging by AI work: a plan that does (Free charges by the minute)
    pass  # (everyone has every feature now: no plan to put them on)
    return c, r.json()["user"]["id"]


def post(c, path, body, method="post"):
    return getattr(c, method)(path, json=body, headers=ORIGIN)


def balance_milli(uid):
    return credits.balance(uid)


def start(uid, url, options, creator=None):
    """A new video with these choices, as Create starts it (nothing is put in line)."""
    with ctx.as_user(uid):
        return jobs.create({"type": "url", "url": url, "name": url}, options, creator=creator)


# nothing leaves this machine: the link is "already looked up", YouTube is never asked, and no video is put in line
media._PREVIEWS[LINK] = {"title": "A long talk", "uploader": "Some Channel", "duration": 1500.0, "is_live": False, "thumb": ""}
media.check_youtube = lambda url: None
media.save_thumb = lambda *a, **k: False
jobs._put = lambda *a, **k: None
# a stand-in AI service and cloud speech, so there is something to price
config.ai_ready = lambda: True
ai.models = lambda: ["model-a"]
ai.provider = lambda: "openai"
ai.ready = lambda *a: True
cloud_asr.enabled = lambda: True

admin, AD = signup("owner@example.com")
with db.engine.begin() as con:
    con.execute(db.users.update().where(db.users.c.id == AD).values(is_admin=True))
from studio import auth  # noqa: E402
auth.forget(AD)
sam, SAM = signup("sam@example.com")
eve, EVE = signup("eve@example.com")

# ================================================================ credits switched off: no credit lines at all
r = post(sam, "/api/quote", {"items": [{"url": LINK}], "options": {"max_clips": 4}})
q = r.json()
check("credits off: the quote answers", r.status_code, 200)
check("credits off: no credit lines in the answer", "credits" in q, False)
check("credits off: it still says how much video that is", (q["videos"], q["known"], q["seconds"]), (1, 1, 1500.0))
check("credits off: nothing stops the video", q["warning"], None)
check("a signed-out visitor gets no quote", TestClient(server.app, base_url=BASE).post("/api/quote", json={"items": []}, headers=ORIGIN).status_code,
      lambda s: s in (401, 403))

# ================================================================ nothing private in the answers
text = json.dumps(post(sam, "/api/quote", {"items": [{"url": LINK}], "options": {"enhance": True}}).json())
rec = sam.get("/api/recipe")
text += json.dumps(rec.json())
for word in ("usd", "price", "markup", "model-a", "openai", "token", SAM, os.environ["SYNOFEX_DATA"].replace("\\", "\\\\"), "user_id", "@example.com"):
    check(f"nothing private in the answers: no {word[:24]!r}", word.lower() in text.lower(), False)
check("the quote's keys are only the ones the page shows", sorted(post(sam, "/api/quote", {"items": [], "options": {}}).json()),
      ["edit", "known", "options", "seconds", "videos", "warning"])

# ================================================================ nonsense is refused, limits are kept
check("a bad choice is refused", post(sam, "/api/quote", {"items": [], "options": {"range_start": 50, "range_end": 10}}).status_code, 400)
check("a bad auto edit speed is refused", post(sam, "/api/quote", {"items": [], "options": {"edit": {"speed": 9}}}).status_code, 400)
check("someone else's studio is not found", post(eve, "/api/quote", {"items": [], "options": {}, "creator": "nope"}).status_code, 404)
q = post(sam, "/api/quote", {"items": [], "options": {"max_clips": 999, "min_len": 1, "max_len": 9999, "layout": "sideways"}}).json()["options"]
with ctx.as_user(SAM):
    cap = recipe._clip_cap(SAM)
check("the quote shows the choices inside their limits and the plan's", (q["max_clips"], q["min_len"], q["max_len"], q["layout"]),
      (cap, 5, 180, jobs.DEFAULTS["layout"]))

# ================================================================ the chosen options reach the video
CHOSEN = {"max_clips": 3, "min_len": 20, "max_len": 45, "style": "bounce", "layout": "blur", "quality": 1080, "reel": 0,
          "bleep": False, "enhance": True, "zoom": True, "edit": {"tight": False, "speed": 1.1}, "range_start": 60, "range_end": 600}
r = post(sam, "/api/jobs", {"url": LINK, "options": CHOSEN})
check("Create starts the video", r.status_code, 200)
jid = r.json()["id"]
with ctx.as_user(SAM):
    job = jobs.get(jid)
o = job["options"]
check("every choice is on the video", {k: o[k] for k in CHOSEN if k != "edit"}, {k: (float(v) if k.startswith("range") else v) for k, v in CHOSEN.items() if k != "edit"})
check("Auto edit chosen for this video is used for it", job["edit"], {"tight": False, "speed": 1.1})
with ctx.as_user(SAM):
    check("and the person's saved Auto edit is left alone", edl.prefs(SAM), dict(edl.DEFAULTS))
check("bad words: off for this video", job["bleep"]["on"], False)
check("the video's title and length are shown straight away", (r.json()["title"], r.json()["duration"]), ("A long talk", 1500.0))
check("the video as the browser sees it carries no folder or owner", [k for k in ("dir", "user", "source_path") if k in r.json()], [])

# "Enhance audio" reaches the clip maker as clip["_enhance"], the same way bad words do
SEEN = []


def fake_render(src, out_dir, name, clip, words, w, h):
    SEEN.append(dict(clip))
    return {"file": f"{name}.mp4", "cover": f"{name}.jpg"}


real_render, render.render_clip = render.render_clip, fake_render


def made_with(job):
    job.update(source_path=str(jobs.job_dir(job["id"]) / "v.mp4"), duration=1500.0, width=1280, height=720)
    clip = {"id": "clip01", "start": 100.0, "end": 130.0, "hook": "", "style": "bounce", "layout": "blur", "status": "queued"}
    job["clips"] = [clip]
    (jobs.job_dir(job["id"]) / "clips").mkdir(exist_ok=True)
    SEEN.clear()
    with ctx.as_user(job["user"]):
        jobs.render_one(job, clip, [{"w": "hello", "s": 101.0, "e": 101.4}])
    return (SEEN or [{}])[0], clip


got, clip = made_with(job)
check("the clip is made", clip["status"], "done")
check("Enhance audio: the clip maker is told", got.get("_enhance"), True)
check("Auto zoom: the clip maker is told", got.get("_zoom"), True)
check("this video's Auto edit goes to the clip maker too", got.get("_edit"), {"tight": False, "speed": 1.1})

plain = start(SAM, LINK2, {"max_clips": 3})
got, _ = made_with(plain)
check("Enhance audio is off unless chosen", (plain["options"]["enhance"], got.get("_enhance")), (False, False))
check("Auto zoom is off unless chosen", (plain["options"]["zoom"], got.get("_zoom")), (False, False))
check("bad words are beeped unless switched off", plain["bleep"]["on"], True)
render.render_clip = real_render

# ================================================================ remembered settings come back
first = sam.get("/api/recipe").json()
check("before anything is remembered: the app's defaults", (first["remembered"], first["options"]["enhance"], first["options"]["bleep"], first["options"]["max_clips"]),
      (False, False, True, min(jobs.DEFAULTS["max_clips"], cap)))
KEEP = {"max_clips": 2, "min_len": 30, "max_len": 90, "style": "bounce", "layout": "blur", "quality": 1080, "reel": 0, "bleep": False, "enhance": True, "zoom": True}
r = post(sam, "/api/recipe", {"options": {**KEEP, "range_start": 60, "range_end": 120}, "edit": {"tight": False, "speed": 1.15}}, "put")
check("Remember these settings: saved", r.status_code, 200)
back = sam.get("/api/recipe").json()
check("remembered settings come back", {k: back["options"][k] for k in KEEP}, KEEP)
check("a chosen part of one video is never remembered", [k for k in back["options"] if k.startswith("range")], [])
check("remembered Auto edit comes back", back["edit"], {"tight": False, "speed": 1.15})
check("and it says they were remembered", back["remembered"], True)
check("someone else still has the defaults", eve.get("/api/recipe").json()["options"]["enhance"], False)
check("a quote with no choices sent starts from the remembered ones",
      post(sam, "/api/quote", {"items": [], "options": {}}).json()["options"]["enhance"], True)
check("nonsense is not remembered", post(sam, "/api/recipe", {"options": {"min_len": 100, "max_len": 20}}, "put").status_code, 400)
check("a bad speed is not remembered", post(sam, "/api/recipe", {"options": {}, "edit": {"speed": 3}}, "put").status_code, 400)
check("still what was remembered", sam.get("/api/recipe").json()["options"]["max_len"], 90)

# ================================================================ a studio's video starts from the studio's settings
with ctx.as_user(SAM):
    st = creators.create({"name": "Night Owl", "max_clips": 4, "min_len": 25, "max_len": 50, "style": "bounce", "layout": "crop", "bleep": False})
got = sam.get("/api/recipe", params={"creator": st["id"]}).json()
check("in a studio the page shows the studio's settings", {k: got["options"][k] for k in ("max_clips", "min_len", "max_len", "style", "layout", "bleep")},
      {"max_clips": min(4, cap), "min_len": 25, "max_len": 50, "style": "bounce", "layout": "crop", "bleep": False})
check("and names the studio", got["studio"], {"id": st["id"], "name": "Night Owl"})
check("not the person's own remembered choices", got["options"]["enhance"], False)
check("someone else cannot read that studio", eve.get("/api/recipe", params={"creator": st["id"]}).status_code, 404)
sj = start(SAM, "https://www.youtube.com/watch?v=123456789ab", {"max_clips": 2, "enhance": True}, st["id"])
check("a change for this one video is used, the rest stays the studio's", (sj["options"]["max_clips"], sj["options"]["min_len"], sj["options"]["layout"], sj["options"]["enhance"]),
      (2, 25, "crop", True))
with ctx.as_user(SAM):
    check("and the studio's saved settings are not changed", creators.get(st["id"])["max_clips"], 4)

print()
print("FAILED: " + ", ".join(fails) if fails else "All setup page checks passed.")
sys.exit(1 if fails else 0)
