"""Schedule (studio/schedule.py): a finished video uploaded once is kept ready to post; the AI writes each platform's
text from one caption (YouTube's title and description, the others' captions), or the person's own caption is used
without the AI; each ticked account posts it at its own time with its own text; a waiting post can be moved or
cancelled; nobody else can touch it. No platform is called: stand-ins take the uploads. Needs ffmpeg."""
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-sched-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765")
sys.path.insert(0, ".")
fails = []


def check(n, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}"))
    ok or fails.append(n)


if not shutil.which("ffmpeg"):
    print("ffmpeg is not installed here: skipped"); print("ALL PASSED"); sys.exit(0)

from fastapi.testclient import TestClient  # noqa: E402

from post_fixture import send_reviewed_fixture
from studio import accounts, adult, brain, ctx, db, jobs, media, posting, schedule, server  # noqa: E402

db.init()
BASE, O = "http://127.0.0.1:8765", {"Origin": "http://127.0.0.1:8765"}


def signup(email):
    cl = TestClient(server.app, base_url=BASE, follow_redirects=False)
    r = __import__("_signup").signup(cl, {"email": email, "password": "test-pass-123", "name": email.split("@")[0]}, O)
    assert r.status_code == 200, r.text
    return cl, r.json()["user"]["id"]


ann, ua = signup("ann@example.com")
eve, ue = signup("eve@example.com")
ACC = {"yt": {"id": "yt", "name": "Ann YT", "platform": "youtube"}, "ig": {"id": "ig", "name": "@ann", "platform": "instagram"},
       "tt": {"id": "tt", "name": "@ann.tt", "platform": "tiktok"}, "yt2": {"id": "yt2", "name": "Ann second", "platform": "youtube"}}
accounts.get = lambda aid, uid=None: ACC.get(aid)
posting._save = lambda: None

work = Path(tempfile.mkdtemp(prefix="pc-sched-w-"))
vid = work / "my reel.mp4"
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=360x640:rate=30:duration=4", "-f", "lavfi",
                "-i", "sine=frequency=330:sample_rate=48000:duration=4", "-c:v", "libx264", "-c:a", "aac", "-shortest", str(vid)], check=True)


def upload(cl, path, purpose="schedule", name=None):
    data = path.read_bytes()
    s = cl.post("/api/upload/start", json={"name": name or path.name, "size": len(data), "purpose": purpose}, headers=O)
    assert s.status_code == 200, s.text
    s = s.json()
    for i in range(s["parts"]):
        r = cl.put(f"/api/upload/{s['id']}/{i}", content=data[i * s["part"]:(i + 1) * s["part"]], headers=dict(O, **{"Content-Type": "application/octet-stream"}))
        assert r.status_code < 300, r.text
    return cl.post(f"/api/upload/{s['id']}/finish", headers=O)


r = upload(ann, vid)
check("a finished video is uploaded for the schedule", r.status_code, 200)
v = r.json()["post_video"]
with ctx.as_user(ua):
    job = jobs.get(v["id"])
check("...kept ready to post: one finished clip, nothing to clip or transcribe",
      (job["kind"], job["status"], len(job["clips"]), job["clips"][0]["status"], (Path(job["dir"]) / "clips" / "v1.mp4").is_file()),
      ("post", "done", 1, "done", True))
check("...a vertical video under 3 minutes: no warnings", r.json()["warnings"], [])
check("...titled from the file name", job["title"], "my reel")

# ---- the post text for each platform
r = ann.post(f"/api/schedule/{v['id']}/captions", json={"caption": "Speed meets the Hulk", "title": "Hulk time", "platforms": ["youtube", "instagram"]}, headers=O)
c = r.json()
check("without the AI: the person's own caption for each platform asked for, with that platform's tag",
      (c["ai"], sorted(c["captions"]), c["captions"]["youtube"]["title"], "#Shorts" in c["captions"]["youtube"]["text"]),
      (False, ["instagram", "youtube"], "Hulk time", True))
seen = {}


def fake_ai(prompt, schema=None, purpose="", images=None):
    seen["prompt"], seen["purpose"] = prompt, purpose
    return ({"youtube": {"title": "Speed Hugs the Red Hulk" + "!" * 200, "text": "He really did it. #Shorts #GTA6 #IShowSpeed"},
             "instagram": {"text": "Would you hug him? 😳\n#gta6 #ishowspeed #gaming"},
             "tiktok": {"text": "never hugging a hulk again #gta6"}}, "m", 10)


real_ask, brain.ask_ai = brain.ask_ai, fake_ai
c = ann.post(f"/api/schedule/{v['id']}/captions", json={"caption": "Speed meets the Hulk", "platforms": ["youtube", "instagram", "tiktok"]}, headers=O).json()
brain.ask_ai = real_ask
check("with the AI: each platform's own text, from one caption", (c["ai"], sorted(c["captions"])), (True, ["instagram", "tiktok", "youtube"]))
check("...YouTube's title is kept within its limit", len(c["captions"]["youtube"]["title"]) <= 100, True)
check("...the person's caption reaches the AI as data, under its own purpose", ("Speed meets the Hulk" in seen["prompt"], seen["purpose"]), (True, "Schedule: captions"))
check("someone else can't have captions written for my video",
      eve.post(f"/api/schedule/{v['id']}/captions", json={"caption": "x"}, headers=O).status_code, 404)

# ---- scheduling: each account its own time and text
t0 = time.time() + 3600
items = [{"account": "yt", "at": t0, "title": "Speed Hugs the Red Hulk", "text": c["captions"]["youtube"]["text"]},
         {"account": "ig", "at": t0 + 1800, "text": c["captions"]["instagram"]["text"]},
         {"account": "tt", "at": t0 + 3600, "text": c["captions"]["tiktok"]["text"]}]
post_url = f"/api/schedule/{v['id']}"
rights_url = f"/api/jobs/{v['id']}/clips/v1/live-rights"
check("others cannot reopen the upload", eve.get(post_url).status_code, 404)
r = ann.post(f"/api/schedule/{v['id']}", json={"title": "Hulk time", "items": items}, headers=O)
check("scheduled on three accounts without a separate rights review", (r.status_code, r.json().get("scheduled")), (200, 3))
review = {"footage": True, "audio": "licensed", "version": 1}
check("only the owner can confirm rights", eve.put(rights_url, json=review, headers=O).status_code, 404)
check("the owner can review the finished upload", ann.put(rights_url, json=review, headers=O).status_code, 200)
check("a saved upload can reopen with its review",
      ann.get(post_url).json()["post_video"]["clips"][0]["live_rights"]["audio"], "licensed")
with ctx.as_user(ua):
    ps = sorted((p for p in posting._mine() if p["job"] == v["id"]), key=lambda p: p["due_at"])
check("...each at the time picked for it, half an hour apart", [round(p["due_at"] - t0) for p in ps], [0, 1800, 3600])
check("...and never moved by best-first re-ordering", all(p.get("fixed") for p in ps), True)
r = eve.post(f"/api/schedule/{v['id']}", json={"items": [{"account": "yt", "at": t0}]}, headers=O)
check("someone else can't schedule my video", r.status_code, 400)
r = ann.post(f"/api/schedule/{v['id']}", json={"items": [{"account": "yt", "at": time.time() + 400 * 86400}]}, headers=O)
check("a time too far ahead is refused", r.status_code, 400)

# ---- what goes out: the text written for each platform, nothing added
sent = {}
accounts.youtube_upload = lambda acc, path, title, desc, tags, privacy: (sent.update(yt=(title, desc, Path(path).name)), ("r1", "https://youtu.be/x"))[1]
accounts.instagram_upload = lambda acc, path, cap, jid: (sent.update(ig=cap), ("r2", "https://instagram.com/p/x"))[1]
accounts.tiktok_upload = lambda acc, path, cap, privacy: (sent.update(tt=cap), ("r3", "https://tiktok.com/x"))[1]
with ctx.as_user(ua):
    for p in ps:
        p["status"] = "posting"
        send_reviewed_fixture(p)
check("YouTube gets its own title and description, and the uploaded file itself",
      sent["yt"], ("Speed Hugs the Red Hulk", "He really did it. #Shorts #GTA6 #IShowSpeed", "v1.mp4"))
check("Instagram and TikTok get exactly their own caption (no title stuck in front)",
      (sent["ig"], sent["tt"]), (c["captions"]["instagram"]["text"], c["captions"]["tiktok"]["text"]))
check("...and every post is marked posted", [p["status"] for p in ps], ["posted"] * 3)

# ---- moving and cancelling a waiting post
with ctx.as_user(ua):
    more = posting.enqueue(job, job["clips"][0], ["yt2"], at=time.time() + 7200)    # the same video never goes twice to one account
pid = more[0]["id"]
r = ann.put(f"/api/posts/{pid}/time", json={"at": time.time() + 600}, headers=O)
check("a waiting post can be given a new time", (r.status_code, abs(r.json()["due_at"] - (time.time() + 600)) < 5), (200, True))
check("...but not a time in the past", ann.put(f"/api/posts/{pid}/time", json={"at": time.time() - 3600}, headers=O).status_code, 400)
check("...and not by someone else", eve.put(f"/api/posts/{pid}/time", json={"at": time.time() + 900}, headers=O).status_code, 400)

# ---- Schedule on a clip: the day and time the person picked, never "right away"
when = time.time() + 5 * 3600
ACC["ig2"] = {"id": "ig2", "name": "@ann.two", "platform": "instagram"}
r = ann.post("/api/posts", json={"job": v["id"], "clip": "v1", "accounts": ["ig2"], "at": when}, headers=O)
check("Schedule with a picked time is accepted", r.status_code, 200)
with ctx.as_user(ua):
    got = next(p for p in posting._mine() if p["account"] == "ig2")
check("...it goes out at exactly that time, kept there by best-first re-ordering", (abs(got["due_at"] - when) < 2, got.get("fixed")), (True, True))
ACC["tt2"] = {"id": "tt2", "name": "@ann.three", "platform": "tiktok"}
check("a time in the past is refused", ann.post("/api/posts", json={"job": v["id"], "clip": "v1", "accounts": ["tt2"], "at": time.time() - 7200},
                                                headers=O).status_code, 400)
check("...and one more than 120 days ahead", ann.post("/api/posts", json={"job": v["id"], "clip": "v1", "accounts": ["tt2"], "at": time.time() + 200 * 86400},
                                                     headers=O).status_code, 400)
check("...and nonsense", ann.post("/api/posts", json={"job": v["id"], "clip": "v1", "accounts": ["tt2"], "at": "soon"}, headers=O).status_code, 400)

# ---- the page's list
lst = ann.get("/api/schedule").json()
check("the Schedule page lists what is coming up and what went out, and the scheduled video",
      (len(lst["upcoming"]) >= 1, len(lst["recent"]) >= 3, [x["id"] for x in lst["videos"]]), (True, True, [v["id"]]))
check("...the recent upload shows the clip's edited title", lst["videos"][0]["clip_title"], "Hulk time")
cover = lst["videos"][0]["cover"]
check("...the recent upload's thumbnail can be opened", (cover, ann.get(cover).status_code), (f"/media/{v['id']}/v1.jpg", 200))
check("...an upcoming post shows its own text", any(x["text"] for x in lst["recent"]), True)
check("someone else sees none of it", eve.get("/api/schedule").json()["videos"], [])

# ---- warnings before scheduling
wide = work / "wide.mp4"
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=2", "-c:v", "libx264", str(wide)], check=True)
r = upload(ann, wide)
check("a wide, silent video is accepted (it is posted as it is), with a plain warning about Shorts and Reels", any("wider than it is tall" in w for w in r.json()["warnings"]), True)
# A complete five-minute podcast stays five minutes, with only the marked audio removed for publishing.
from array import array
from unittest.mock import patch

long = work / "video podcast.mp4"
subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=navy:s=160x90:r=5:d=300",
                "-f", "lavfi", "-i", "sine=f=440:r=16000:d=300", "-f", "lavfi", "-i", "sine=f=280:r=16000:d=300",
                "-map", "0:v", "-map", "1:a", "-map", "2:a",
                "-vf", "drawbox=color=red:t=fill:enable='between(t,239.25,247.5)'", "-c:v", "libx264", "-c:a", "aac",
                "-shortest", str(long)], check=True)
response = upload(ann, long)
video = response.json()["post_video"]
with ctx.as_user(ua):
    long_job = jobs.get(video["id"])
    long_clip = long_job["clips"][0]
    original = (Path(long_job["dir"]) / "clips" / long_clip["file"]).read_bytes()
    queued = ann.post("/api/posts", json={"job": video["id"], "clip": "v1", "accounts": ["yt"]}, headers=O)
    check("the general posting route queues an upload without a separate rights review", queued.status_code, 200)
    old = next(p for p in posting._mine() if p["job"] == video["id"])
    old.update(status="held", error="Review the footage and audio rights before publishing this video.")
    check("the scheduler surfaces old copyright holds for retry",
          any(p.get("rights_hold") and p["id"] == old["id"] for p in ann.get("/api/schedule").json()["upcoming"]))

review = {"footage": True, "audio": "ranges", "version": 1, "ranges": [{"cutIn": 239.25, "cutOut": 247.5}]}
r = ann.put(f"/api/jobs/{video['id']}/clips/v1/live-rights", json=review, headers=O)
check("a range late in the five-minute podcast can be reviewed", r.status_code, 200)

def peak(path, sec, track):
    output = subprocess.check_output(["ffmpeg", "-v", "error", "-ss", str(sec), "-i", str(path),
                                      "-map", f"0:a:{track}", "-t", "0.2", "-ac", "1", "-f", "s16le", "-"])
    return max(abs(x) for x in array("h", output))

def send_podcast(acc, path, *args):
    check("the uploaded copy retains the full five minutes", abs(media.probe(path)["duration"] - 300) < 0.25)
    for track in (0, 1):
        check(f"track {track}: the marked portion is silent and audio before and after it remains",
              (peak(path, 240, track), peak(path, 238, track) > 100, peak(path, 248, track) > 100), (0, True, True))
    return "r-long", "https://youtu.be/long"

with ctx.as_user(ua), patch.object(adult, "_screen_video", return_value={"score": 0, "why": "", "flag": False}), \
        patch.object(accounts, "youtube_upload", side_effect=send_podcast):
    posting.retry(old["id"])
    posting._post(old)
    check("the reviewed podcast goes through the real upload worker", old["status"], "posted")
    check("the private recording is unchanged", (Path(long_job["dir"]) / "clips" / long_clip["file"]).read_bytes() == original)

cut_url = f"/api/jobs/{video['id']}/clips/v1/live-rights"
whole = review | {"audio": "cut", "ranges": [{"cutIn": 0, "cutOut": 300}]}
check("a cut must leave some video", ann.put(cut_url, json=whole, headers=O).status_code, 409)
check("the same timestamps can be saved as a full audio and video cut",
      ann.put(cut_url, json=review | {"audio":"cut"}, headers=O).status_code, 200)

def red_frames(path):
    pixels = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path), "-vf", "scale=2:2",
                                      "-pix_fmt", "rgb24", "-an", "-f", "rawvideo", "-"])
    return sum(r > b + 55 for r, b in zip(pixels[::12], pixels[2::12]))

def send_cut(acc, path, *args):
    info = media.probe(path)
    check("the upload is shorter by the length of the cut", 291.2 <= info["duration"] <= 292.0)
    check("the marked red segment is gone from the video", red_frames(path), 0)
    check("audio on both tracks lines up after the cut", all(peak(path, 240, j) > 100 for j in (0, 1)))
    return "r-cut", "https://youtu.be/cut"

check("the source contains the marked red footage", red_frames(long) > 25)
with ctx.as_user(ua), patch.object(adult, "_screen_video", return_value={"score": 0, "why": "", "flag": False}), \
        patch.object(accounts, "youtube_upload", side_effect=send_cut):
    cut = posting.enqueue(long_job, long_clip, ["yt2"], now=True)[0]
    posting._post(cut)
    check("the cut reaches the upload worker without changing the source", cut["status"], "posted")

bad = work / "fake.mp4"
bad.write_bytes(b"not a video at all" * 100)
check("a file that isn't a video is refused", upload(ann, bad).status_code, 400)

# Finished uploads use their own intake, even while the account's clip processing slots are full.
from fastapi import HTTPException
with patch.object(server, "_job_slots", side_effect=HTTPException(429, "All clipping slots are in use")):
    check("full clipping slots do not block finished-video uploads", upload(ann, vid).status_code, 200)
    r = ann.post("/api/upload/start", json={"name":"clip.mp4","size":100,"purpose":"clips"}, headers=O)
    check("clip uploads still observe their clipping slots", r.status_code, 429)

before = {v["id"] for v in ann.get("/api/schedule").json()["videos"]}
real_media_run = media.run

def failed_conversion(cmd, *args, **kwargs):
    if cmd[0] == "ffmpeg":
        raise RuntimeError("The converter stopped")
    return real_media_run(cmd, *args, **kwargs)

with patch.object(media, "run", side_effect=failed_conversion):
    r = upload(ann, vid, name="failed conversion.mov")
    check("conversion failure gives a useful file-level error", (r.status_code, "MP4" in r.json()["detail"]), (400, True))
check("conversion failure leaves no empty Schedule job", {v["id"] for v in ann.get("/api/schedule").json()["videos"]}, before)
r = upload(ann, vid, name="podcast " + "a" * 140 + ".MP4")
check("another upload works after a failure, including a long filename", r.status_code, 200)

# ---- text, links and photo feed posts use the same timed queue without creating videos
import io
import uuid
from urllib.parse import urlsplit
import httpx
from PIL import Image
from studio import config

ACC["fb"] = {"id":"fb","name":"Ann's Page","platform":"facebook","page_id":"123","token":"fake"}
raw = io.BytesIO()
Image.new("RGB", (320, 540), "navy").save(raw, "PNG")
png = raw.getvalue()
def content(kind, targets, text="", link="", photo=None, permission=False, request_id=None):
    fields = {"kind": kind, "request_id": request_id or uuid.uuid4().hex, "text": text, "link": link,
              "permission": str(permission), "at": str(t0), "targets": targets}
    return ann.post("/api/schedule/content", data=fields,
                    files={"photo": ("test.png", photo, "image/png")} if photo is not None else None, headers=O)

check("a text post cannot use a video-only destination", content("text", ["yt"], "Example").status_code, 400)
check("photo upload needs permission", content("photo", ["fb"], photo=png).status_code, 400)
check("an invalid photo cannot become a post", content("photo", ["fb"], photo=b"bad", permission=True).status_code, 400)
check("an invalid link cannot become a post", content("text", ["fb"], link="javascript:alert(1)").status_code, 400)
tag = uuid.uuid4().hex
for _ in range(2):
    r = content("text", ["fb"], "Stream tonight!", "https://example.org/live", request_id=tag)
    check("text and link accepted", (r.status_code, r.json().get("scheduled")), (200, 1))
with ctx.as_user(ua):
    text_posts = [p for p in posting._mine() if p.get("post_type") == "text"]
    check("repeating the same request queues one post", len(text_posts), 1)
    with patch.object(accounts, "facebook_feed", return_value=("text-1","https://www.facebook.com/text-1")) as fb:
        posting._post(text_posts[0])
        check("the Facebook worker gets the exact text and link",
              (text_posts[0]["status"], fb.call_args.args[1], fb.call_args.kwargs["link"]),
              ("posted", "Stream tonight!", "https://example.org/live"))

with patch.object(accounts, "feed_platforms", return_value={"text":["facebook"],"photo":["facebook","instagram"]}):
    r = content("photo", ["fb","ig"], text="A photo caption", photo=png, permission=True)
    check("a photo can queue for Facebook and Instagram", (r.status_code,r.json().get("scheduled")), (200,2))
    with ctx.as_user(ua):
        photo_posts = [p for p in posting._mine() if p.get("post_type") == "photo"]
        photo_job = jobs.get(photo_posts[0]["job"])
        prepared = Path(photo_job["dir"])/"clips"/"photo.jpg"
        check("photo is saved as a feed-sized JPEG", Image.open(prepared).format, "JPEG")
        url = urlsplit(accounts.clip_link(photo_job["id"], "photo.jpg")).path
        check("a photo link is typed as JPEG", ann.get(url).headers.get("content-type"), "image/jpeg")
        check("a photo token cannot be used at the video URL", ann.get(url[:-4]+".mp4").status_code, 404)
        def accepted(*args, **kwargs):
            path = kwargs.get("photo") or args[1]
            check("the worker sends the checked photo copy", path.name.startswith("publish-") and path.read_bytes()==prepared.read_bytes())
            return "photo-id","https://www.facebook.com/photo-id"
        with patch.object(adult, "_verdict", return_value={"score":0,"flag":False,"why":""}) as review, \
                patch.object(accounts, "facebook_feed", side_effect=accepted), patch.object(accounts, "instagram_photo", side_effect=accepted):
            for p in photo_posts:
                posting._post(p)
            check("both photo posts are published and share the exact-file approval",
                  ([p["status"] for p in photo_posts],review.call_count), (["posted","posted"],1))
    r = content("photo", ["fb"], text="Held photo", photo=png, permission=True)
    check("a new photo needs its own review", r.status_code,200)
    with ctx.as_user(ua), patch.object(adult, "_verdict", return_value={"score":99,"flag":True,"why":"Flagged"}), \
            patch.object(accounts, "facebook_feed") as fb:
        held = next(p for p in posting._mine() if p["title"]=="Held photo")
        posting._post(held)
        check("a flagged photo never reaches Facebook", (held["status"],fb.called),("held",False))

# Verify the public APIs each adapter calls without opening a real social account.
with patch.object(accounts.httpx, "post", return_value=httpx.Response(200,json={"id":"fb-id"})) as send:
    accounts.facebook_feed(ACC["fb"], "Plain message", link="https://example.org")
    check("Facebook text uses the Page feed", send.call_args.args[0].endswith("/123/feed"))
    accounts.facebook_feed(ACC["fb"], "Photo caption", photo=prepared)
    check("Facebook photos use a multipart JPEG", (send.call_args.args[0].endswith("/123/photos"),
                                                    send.call_args.kwargs["files"]["source"][2]), (True,"image/jpeg"))
def ig_reply(**body):
    return httpx.Response(200, json=body, request=httpx.Request("GET","https://graph.instagram.com/status"))

with ctx.as_user(ua), patch.object(config,"PUBLIC_URL","https://example.org"), \
        patch.object(accounts.httpx,"post",side_effect=[ig_reply(id="box"),ig_reply(id="photo-id")]) as send, \
        patch.object(accounts.httpx,"get",side_effect=[ig_reply(status_code="FINISHED"),ig_reply(permalink="https://www.instagram.com/p/test/")]):
    ig = {"platform":"instagram","user_id":"456","token":"fake","token_time":time.time()}
    result = accounts.instagram_photo(ig,prepared,"Photo caption",photo_job["id"])
    photo_request, publish_request = send.call_args_list
    check("Instagram publishes a photo container with a signed image URL",
          (photo_request.kwargs["data"]["image_url"].endswith(".jpg"),publish_request.kwargs["data"]["creation_id"],result[0]),
          (True,"box","photo-id"))

with ctx.as_user(ua), patch.object(config,"PUBLIC_URL","https://example.org"), \
        patch.object(accounts.httpx,"post",side_effect=[ig_reply(id="box"),ig_reply()]), \
        patch.object(accounts.httpx,"get",return_value=ig_reply(status_code="FINISHED")):
    try:
        accounts.instagram_photo(ig,prepared,"Photo caption",photo_job["id"])
    except accounts.Unsure:
        check("Instagram reconciles an unconfirmed photo publish before retrying",True,True)
    else:
        check("Instagram reconciles an unconfirmed photo publish before retrying",False,True)

shutil.rmtree(work, ignore_errors=True)
print("ALL PASSED" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
