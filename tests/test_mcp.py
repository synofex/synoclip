"""AI assistants: the MCP server at /mcp and the OAuth 2.1 sign-in for it (studio/assistants.py, studio/oauth.py).
Runs against the code directly, with its own empty data folder. Downloads, AI, live recording, the platforms and the
editor's video work are replaced by stand-ins: nothing outside this machine is touched."""
import base64
import hashlib
import json
import os
import re
import secrets
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-mcp-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_AI_MODELS="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", GOOGLE_CLIENT_ID="",
                  GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="")
sys.path.insert(0, ".")
import sqlalchemy as sa  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from studio import (accounts, assistants, config, creators, ctx, db, jobs, live, media, oauth, plans, posting,  # noqa: E402
                    ratelimit, server)

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}
MCP = BASE + "/mcp"


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def client():
    return TestClient(server.app, base_url=BASE, follow_redirects=False)


def signup(email):
    c = client()
    r = __import__("_signup").signup(c, {"email": email, "password": "test-pass-123", "name": email.split("@")[0]}, ORIGIN)
    assert r.status_code == 200, r.text
    return c, r.json()["user"]["id"]


a, ua = signup("alice@example.com")
b, ub = signup("bob@example.com")
pass  # (everyone has every feature now: no plan to put them on)

# this file makes far more calls in a minute than a person would: the limits are tested on their own further down
assistants.CALLS_PER_MIN = 100000
server.RATE_SCALE = 50
# ---- stand-ins: no downloads, no profile lookups, no platforms
media.check_youtube = lambda url: None
server.profiles.refresh = lambda *x, **k: None
server.live.check_now = lambda *x, **k: None


def make_job(uid, jid, clips, **more):
    jd = config.user_dir(uid) / "jobs" / jid
    (jd / "clips").mkdir(parents=True, exist_ok=True)
    rec = {"id": jid, "user": uid, "dir": str(jd), "status": "done", "creator": None, "created": time.time(), "options": {},
           "source": {"type": "url", "url": "https://www.youtube.com/watch?v=abc"}, "title": f"Video {jid}", "width": 1920,
           "height": 1080, "duration": 600, "clips": clips, **more}
    (jd / "job.json").write_text(json.dumps(rec), encoding="utf-8")
    for c in clips:
        if c.get("file"):
            (jd / "clips" / c["file"]).write_bytes(b"\x00" * 2000)
    jobs.load_user(uid, ())
    return jd


def clip(cid, score, **more):
    return {"id": cid, "status": "done", "file": f"{cid}.mp4", "title": f"Clip {cid}", "hook": f"Hook {cid}", "score": score,
            "start": 10.0, "end": 40.0, "style": "soft", "layout": "face", **more}


jd = make_job(ua, "job-alice0001", [clip("c1", 71), clip("c2", 93), clip("c3", 55)])
(jd / "words.json").write_text(json.dumps([{"w": w, "s": 10.0 + i, "e": 10.5 + i} for i, w in enumerate("hello there this is a test".split())]), encoding="utf-8")
make_job(ua, "job-alice0002", [clip("d1", 60)])
make_job(ua, "job-alice0003", [clip("f1", 77)])
make_job(ua, "job-alice0004", [clip("g1", 40)])
make_job(ub, "job-bob00001", [clip("e1", 80)])
for uid, aid, name in ((ua, "yt_alice", "Alice YT"), (ub, "yt_bob", "Bob YT")):
    accounts._put({"id": aid, "platform": "youtube", "name": name, "token": "t-" + aid, "token_time": time.time(), "owner": uid,
                   "app": "server", "added": time.time()})


# ================================================================ helpers
def rpc(token, method, params=None, mid=1, sid=None, extra=None, cl=None):
    h = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    if token:
        h["Authorization"] = "Bearer " + token
    if sid:
        h["Mcp-Session-Id"] = sid
    h.update(extra or {})
    body = {"jsonrpc": "2.0", "method": method, **({"id": mid} if mid is not None else {}), **({"params": params} if params is not None else {})}
    return (cl or client()).post("/mcp", content=json.dumps(body), headers=h)


def call(token, name, args=None):
    r = rpc(token, "tools/call", {"name": name, "arguments": args or {}})
    assert r.status_code == 200, r.text
    return r.json()["result"]


def ok(res):
    return res.get("isError") is False


def text(res):
    return res["content"][0]["text"]


def pkce():
    v = secrets.token_urlsafe(48)
    return v, base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()


# ================================================================ discovery and the 401
r = client().get("/.well-known/oauth-protected-resource/mcp")
check("protected resource metadata names /mcp and this site as its sign-in server",
      (r.status_code, r.json()["resource"], r.json()["authorization_servers"]), (200, MCP, [BASE]))
check("...also at the plain address", client().get("/.well-known/oauth-protected-resource").json()["resource"], MCP)
m = client().get("/.well-known/oauth-authorization-server").json()
check("authorization server metadata: endpoints, code flow, PKCE S256 only, refresh",
      (m["issuer"], m["authorization_endpoint"], m["token_endpoint"], m["registration_endpoint"], m["revocation_endpoint"],
       m["response_types_supported"], m["code_challenge_methods_supported"], "refresh_token" in m["grant_types_supported"]),
      (BASE, BASE + "/oauth/authorize", BASE + "/oauth/token", BASE + "/oauth/register", BASE + "/oauth/revoke", ["code"], ["S256"], True))
r = rpc(None, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
www = r.headers.get("www-authenticate", "")
check("no token: 401 with WWW-Authenticate pointing at the resource metadata",
      (r.status_code, 'resource_metadata="' + BASE + '/.well-known/oauth-protected-resource/mcp"' in www, www.startswith("Bearer")), (401, True, True))
check("...and the browser can read that header (CORS)", "WWW-Authenticate" in r.headers.get("access-control-expose-headers", ""), True)
r = rpc(None, "initialize", {"protocolVersion": "2025-06-18"}, cl=a)
check("a signed-in browser's cookie is not enough for /mcp", r.status_code, 401)
r = rpc("syno_at_made-up-token-1234567890", "ping")
check("a made-up token: 401 invalid_token", (r.status_code, 'error="invalid_token"' in r.headers.get("www-authenticate", "")), (401, True))
r = client().options("/mcp", headers={"Origin": "https://claude.ai", "Access-Control-Request-Method": "POST"})
check("CORS preflight for /mcp answers without a token", (r.status_code, r.headers.get("access-control-allow-origin")), (204, "*"))

# ================================================================ API key as a Bearer token
key = a.post("/api/keys", json={"name": "Claude Code"}, headers=ORIGIN).json()["key"]
bkey = b.post("/api/keys", json={"name": "Codex"}, headers=ORIGIN).json()["key"]
r = rpc(key, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "claude-code", "version": "1"}})
init = r.json()["result"]
sid = r.headers.get("mcp-session-id")
check("initialize with an API key: the version asked for, tools, server info, a session id",
      (r.status_code, init["protocolVersion"], "tools" in init["capabilities"], init["serverInfo"]["name"], bool(sid)),
      (200, "2025-06-18", True, "syno-clips", True))
check("an unknown version gets the newest one offered", rpc(key, "initialize", {"protocolVersion": "1999-01-01"}).json()["result"]["protocolVersion"],
      assistants.PROTOCOLS[0])
r = rpc(key, "notifications/initialized", mid=None, sid=sid)
check("a notification is accepted with 202 and no body", (r.status_code, r.content), (202, b""))
check("ping", rpc(key, "ping", sid=sid).json()["result"], {})
tl = rpc(key, "tools/list", sid=sid).json()["result"]["tools"]
names = {t["name"] for t in tl}
check("tools/list has the whole workflow", {"create_clips_from_link", "get_video_status", "list_videos", "list_clips", "get_clip",
                                            "rename_or_retitle_clip", "edit_clip", "list_accounts", "schedule_clip", "publish_clip_now",
                                            "list_scheduled_posts", "cancel_scheduled_post", "list_streamers", "start_live_capture",
                                            "stop_live_capture", "get_account_limits", "dub_clip", "get_analytics", "delete_video"} <= names, True)
check("every tool has a JSON Schema input, a description and annotations",
      all(t["inputSchema"]["type"] == "object" and t["description"] and set(t["annotations"]) >= {"readOnlyHint", "destructiveHint", "openWorldHint"} for t in tl), True)
ann = {t["name"]: t["annotations"] for t in tl}
check("posting and deleting are marked destructive; reading is read-only",
      ([ann[n]["destructiveHint"] for n in ("schedule_clip", "publish_clip_now", "cancel_scheduled_post", "retry_post", "delete_video")],
       [ann[n]["readOnlyHint"] for n in ("list_videos", "get_clip", "get_account_limits")], ann["publish_clip_now"]["openWorldHint"]),
      ([True] * 5, [True] * 3, True))
check("resources and prompts: empty lists, not errors", (rpc(key, "resources/list").json()["result"], rpc(key, "prompts/list").json()["result"]),
      ({"resources": []}, {"prompts": []}))
check("an unknown method: -32601", rpc(key, "nope/nothing").json()["error"]["code"], -32601)
check("an unknown tool: -32602", rpc(key, "tools/call", {"name": "rm_rf", "arguments": {}}).json()["error"]["code"], -32602)
check("a wrong protocol version header: 400", rpc(key, "ping", extra={"MCP-Protocol-Version": "1990-01-01"}).status_code, 400)
check("GET (no server stream offered): 405", client().get("/mcp", headers={"Authorization": "Bearer " + key}).status_code, 405)
check("a body that is not JSON: parse error", client().post("/mcp", content=b"{nope", headers={"Authorization": "Bearer " + key,
                                                                                                "Content-Type": "application/json"}).json()["error"]["code"], -32700)
check("a session id from someone else: 404", rpc(bkey, "ping", sid=sid).status_code, 404)
d = client().delete("/mcp", headers={"Authorization": "Bearer " + key, "Mcp-Session-Id": sid})
check("DELETE ends the session; it is then unknown", (d.status_code, rpc(key, "ping", sid=sid).status_code), (204, 404))
check("without a session id a client still works (a restart never strands it)", rpc(key, "ping").status_code, 200)

# ================================================================ tools against stand-ins
r = call(key, "list_videos")
check("list_videos: only this person's videos", (ok(r), sorted(v["video_id"] for v in r["structuredContent"]["videos"])),
      (True, ["job-alice0001", "job-alice0002", "job-alice0003", "job-alice0004"]))
r = call(key, "get_video_status", {"video_id": "job-alice0001"})
cs = r["structuredContent"]["clips"]
check("get_video_status: done, clips best first, with links", (ok(r), r["structuredContent"]["status"], [c["clip_id"] for c in cs],
                                                                cs[0]["view_url"]), (True, "done", ["c2", "c1", "c3"], BASE + "/media/job-alice0001/c2.mp4"))
check("...said in plain words", "is finished: 3 of 3 clips ready" in text(r), True)
r = call(key, "list_clips", {"sort": "best", "limit": 2})
check("list_clips across videos: best first", [(c["video_id"], c["clip_id"], c["score"]) for c in r["structuredContent"]["clips"]],
      [("job-alice0001", "c2", 93), ("job-alice0003", "f1", 77)])
r = call(key, "list_clips", {"video_id": "job-alice0001", "min_score": 60})
check("list_clips for one video, with a lowest score", [c["clip_id"] for c in r["structuredContent"]["clips"]], ["c2", "c1"])
r = call(key, "get_clip", {"video_id": "job-alice0001", "clip_id": "c2"})
check("get_clip", (ok(r), r["structuredContent"]["title"], r["structuredContent"]["download_url"].endswith("?download=1")), (True, "Clip c2", True))
r = call(key, "get_clip_transcript", {"video_id": "job-alice0001", "clip_id": "c1"})
check("get_clip_transcript: the words with their times", (ok(r), r["structuredContent"]["text"], r["structuredContent"]["words"][1]),
      (True, "hello there this is a test", {"at": 11.0, "word": "there"}))
r = call(key, "set_clip_hashtags", {"video_id": "job-alice0001", "clip_id": "c2", "hashtags": ["#gaming", "funny"]})
check("set_clip_hashtags", (ok(r), r["structuredContent"]["hashtags"]), (True, ["gaming", "funny"]))
r = call(key, "get_clip_caption_text", {"video_id": "job-alice0001", "clip_id": "c2", "platform": "youtube"})
check("get_clip_caption_text: the post text with the hashtags", ok(r) and "#gaming" in r["structuredContent"]["post_text"]["youtube"], True)
r = call(key, "edit_clip", {"video_id": "job-alice0001", "clip_id": "c1", "hook": "New hook", "layout": "blur",
                            "caption_fixes": [{"at": 11.0, "text": "THERE"}]})
with ctx.as_user(ua):
    c1 = next(c for c in jobs.get("job-alice0001")["clips"] if c["id"] == "c1")
check("edit_clip goes through the clip editor's save: changed and queued to be made again",
      (ok(r), c1["hook"], c1["layout"], c1["status"], c1.get("caption_edits")), (True, "New hook", "blur", "queued", {"11.00": "THERE"}))
r = call(key, "edit_clip", {"video_id": "job-alice0001", "clip_id": "c1", "title": "again"})
check("...the same rules: a clip being made can't be changed", (r["isError"], "still being made" in text(r)), (True, True))
r = call(key, "edit_clip", {"video_id": "job-alice0001", "clip_id": "c3", "start": 10, "end": 500})
check("...and times are checked as on the website", (r["isError"], "3 to 180 seconds" in text(r)), (True, True))
r = call(key, "rename_or_retitle_clip", {"video_id": "job-alice0001", "clip_id": "c3", "title": "A better title"})
check("rename_or_retitle_clip", ok(r), True)
r = call(key, "remake_clips", {"video_id": "job-alice0002", "caption_style": "soft"})
check("remake_clips: every finished clip made again", (ok(r), r["structuredContent"]["remaking"]), (True, ["d1"]))
server.reel.create = lambda job, n: None
r = call(key, "make_highlight_reel", {"video_id": "job-alice0001", "seconds": 45})
check("make_highlight_reel", ok(r), True)
r = call(key, "set_webcam_box", {"video_id": "job-alice0001", "webcam": "70, 5, 25, 25"})
with ctx.as_user(ua):
    cam = (jobs.get("job-alice0001").get("webcam") or {}).get("cam")
check("set_webcam_box: a box as numbers instead of drawing it", (ok(r), [round(x, 2) for x in cam or []]), (True, [0.7, 0.05, 0.25, 0.25]))
r = call(key, "set_webcam_box", {"video_id": "job-alice0001", "webcam": "nonsense"})
check("...a box that isn't one is refused", r["isError"], True)
r = call(key, "get_clip_options")
check("get_clip_options: framings and caption looks", ok(r) and "split" in r["structuredContent"]["layouts"] and bool(r["structuredContent"]["caption_styles"]), True)

# ---- making clips from a link
r = call(key, "create_clips_from_link", {"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "count": 5, "layout": "split", "facecam_position": "bottom"})
v = r["structuredContent"]
with ctx.as_user(ua):
    nj = jobs.get(v["video_id"])
check("create_clips_from_link: a new video in line, with the choices given", (ok(r), nj["status"], nj["options"].get("max_clips"),
                                                                               nj["options"].get("clip_mode"), nj["options"].get("layout"), nj["options"].get("facecam_pos")),
      (True, "queued", 5, "custom", "split", "bottom"))
r = call(key, "create_clips_from_link", {"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"})
check("...a video already in line is refused", (r["isError"], "already queued" in text(r)), (True, True))
r = call(key, "create_clips_from_link", {"url": "https://www.youtube.com/watch?v=abcdefghijk"})
with ctx.as_user(ua):
    check("...with no numbers the AI decides", jobs.get(r["structuredContent"]["video_id"])["options"].get("clip_mode"), "ai")
for bad in ("http://169.254.169.254/latest/meta-data", "file:///etc/passwd", "https://evil.example.com/video"):
    r = call(key, "create_clips_from_link", {"url": bad})
    check(f"...a link that isn't a known video site is refused ({bad[:24]})", (r["isError"], "YouTube, Twitch or Kick" in text(r)), (True, True))
r = call(key, "create_clips_from_link", {"url": "https://www.youtube.com/watch?v=x", "count": 99})
check("arguments are checked against the schema", (r["isError"], "between 1 and 20" in text(r)), (True, True))
r = call(key, "create_clips_from_link", {"url": "https://www.youtube.com/watch?v=x", "user_id": ub})
check("an argument trying to name another user is refused", (r["isError"], "Unknown argument 'user_id'" in text(r)), (True, True))
r = call(key, "get_video_status", {})
check("a missing required argument", (r["isError"], "'video_id' is required" in text(r)), (True, True))

# ---- uploading a file: a private link, never the video's bytes inside a tool call
from studio import uploadlink  # noqa: E402
r = call(key, "get_video_upload_link", {"count": 3, "layout": "zoom"})
d = r["structuredContent"]
tok = d["upload_link"].split("#t=")[-1]
check("get_video_upload_link: a link on this site with a ticket, and a shell script", (ok(r), d["upload_link"].startswith(BASE + "/upload#t=syno_up_"),
                                                                                        "split -b" in d["shell_script"], tok in d["shell_script"]), (True,) * 4)
pg = client().get("/upload")
check("the upload page opens without signing in", (pg.status_code, "Drop a video" in pg.text, "noindex" in pg.text), (200, True, True))
H = {"Authorization": "Bearer " + tok}
anon = client()                                                   # no cookie: the ticket alone says who this is
r = anon.post("/api/upload/link/start", json={"name": "talk.mp4", "size": 3000, "options": {"layout": "face", "max_clips": 9}, "purpose": "edit"}, headers=H)
check("the ticket starts an upload with no sign-in", r.status_code, 200)
up = r.json()
data = os.urandom(3000)
OCT = {**H, "Content-Type": "application/octet-stream"}
check("...and sends its piece", anon.put(f"/api/upload/{up['id']}/0", content=data, headers=OCT).status_code, 200)
r = anon.post(f"/api/upload/{up['id']}/finish", json={}, headers=H)
check("...and joins it into a video", (r.status_code, bool(r.json().get("id"))), (200, True))
with ctx.as_user(ua):
    uj = jobs.get(r.json()["id"])
check("the video is Alice's, made with the settings from the link (the page cannot change them)",
      (uj["user"], uj["options"].get("layout"), uj["options"].get("max_clips"), uj["options"].get("clip_mode")), (ua, "zoom", 3, "custom"))
check("...and the file is all there", (Path(uj["dir"]) / "source.mp4").read_bytes(), data)
for what, method, path, body in (("the video list", "GET", "/api/jobs", None), ("starting any upload", "POST", "/api/upload/start", {"name": "x.mp4", "size": 10}),
                                 ("the account", "GET", "/api/auth/me", None), ("an API key list", "GET", "/api/keys", None),
                                 ("the AI assistants door", "POST", "/mcp", {})):
    got = anon.request(method, path, json=body, headers=H).status_code
    check(f"a ticket opens nothing else ({what})", got in (401, 403, 404), True)
check("a ticket changed by one letter is refused", anon.post("/api/upload/link/start", json={"name": "a.mp4", "size": 10}, headers={"Authorization": "Bearer " + tok[:-2] + "xx"}).status_code, 401)
_t = uploadlink.time.time
uploadlink.time.time = lambda: _t() - 7200
old = uploadlink.make(ua)
uploadlink.time.time = _t
check("an old ticket (over an hour) is refused", anon.post("/api/upload/link/start", json={"name": "a.mp4", "size": 10}, headers={"Authorization": "Bearer " + old}).status_code, 401)
_m = b.post("/api/upload/start", json={"name": "m.mp4", "size": 100}, headers=ORIGIN)
check("(setup) Bob can start an upload of his own", _m.status_code, 200)
check("Alice's ticket cannot fill Bob's upload", anon.put(f"/api/upload/{_m.json()['id']}/0", content=b"x" * 100, headers=OCT).status_code, 404)
r = call(key, "get_video_upload_link", {"count": 99})
check("the upload link tool checks its arguments", (r["isError"], "between 1 and 20" in text(r)), (True, True))
r = call(key, "get_video_upload_link", {"streamer_id": "nope"})
check("...and the streamer", (r["isError"], "No such streamer" in text(r)), (True, True))

# ---- posting goes through the normal checks
r = call(key, "list_accounts")
check("list_accounts: only this person's accounts, no tokens", (ok(r), r["structuredContent"]["accounts"], "t-yt_alice" in json.dumps(r)),
      (True, [{"account_id": "yt_alice", "platform": "youtube", "name": "Alice YT"}], False))
r = call(key, "schedule_clip", {"video_id": "job-alice0001", "clip_id": "c2", "account_ids": ["yt_alice"], "time": "2030-01-01T09:00:00"})
check("schedule_clip: a time without a zone is refused", (r["isError"], "time zone" in text(r)), (True, True))
r = call(key, "schedule_clip", {"video_id": "job-alice0001", "clip_id": "c2", "account_ids": ["yt_alice"], "time": "2040-01-01T09:00:00+00:00"})
check("...the website's own limit (120 days ahead) applies", (r["isError"], "120 days" in text(r)), (True, True))
r = call(key, "schedule_clip", {"video_id": "job-alice0001", "clip_id": "c2", "account_ids": ["yt_bob"],
                                "time": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() + 86400))})
check("...someone else's account is never used", (r["isError"], "Nothing was queued" in text(r)), (True, True))
at = time.time() + 86400
r = call(key, "schedule_clip", {"video_id": "job-alice0001", "clip_id": "c2", "account_ids": ["yt_alice"],
                                "time": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(at))})
with ctx.as_user(ua):
    mine = [p for p in posting._mine() if p["clip"] == "c2"]
check("schedule_clip: lined up for that account at that time", (ok(r), len(mine), abs(mine[0]["due_at"] - at) < 2 if mine else None), (True, 1, True))
r = call(key, "schedule_clip", {"video_id": "job-alice0001", "clip_id": "c2", "account_ids": ["yt_alice"],
                                "time": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(at))})
check("...never twice to the same account", r["isError"], True)
r = call(key, "list_scheduled_posts")
pid = r["structuredContent"]["posts"][0]["post_id"] if r["structuredContent"]["posts"] else ""
check("list_scheduled_posts", (ok(r), [p["clip_id"] for p in r["structuredContent"]["posts"]]), (True, ["c2"]))
r = call(key, "change_post_time", {"post_id": pid, "time": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(at + 3600))})
check("change_post_time", ok(r), True)
r = call(key, "cancel_scheduled_post", {"post_id": pid})
check("cancel_scheduled_post", (ok(r), mine[0]["status"]), (True, "cancelled"))
with ctx.as_user(ua):
    held = next(c for c in jobs.get("job-alice0001")["clips"] if c["id"] == "c3")
    held["adult"] = {"flag": True}
r = call(key, "publish_clip_now", {"video_id": "job-alice0001", "clip_id": "c3", "account_ids": ["yt_alice"]})
check("publish_clip_now: a clip held back as 18+ is refused, as on the website", r["isError"], True)
held["adult"] = {}
r = call(key, "publish_clip_now", {"video_id": "job-alice0003", "clip_id": "f1", "account_ids": ["yt_alice"]})
with ctx.as_user(ua):
    p_now = next(p for p in posting._mine() if p["clip"] == "f1")
check("publish_clip_now: lined up to go now", (ok(r), p_now["status"], p_now["due_at"] <= time.time() + 1), (True, "scheduled", True))
p_now.update(status="failed", error="The platform said no.")
r = call(key, "list_posts", {"status": "failed"})
check("list_posts: failures with the reason", (ok(r), r["structuredContent"]["posts"][0].get("error")), (True, "The platform said no."))
r = call(key, "retry_post", {"post_id": p_now["id"]})
check("retry_post", (ok(r), p_now["status"]), (True, "scheduled"))

# ---- uploading a finished video to post it as it is (the Schedule page), not to make clips
from studio import schedule  # noqa: E402
r = call(key, "get_video_upload_link", {"purpose": "post", "count": 3})
d = r["structuredContent"]
ptok = d["upload_link"].split("#t=")[-1]
check("get_video_upload_link purpose post: a link for a video to post, and it says how to post it next",
      (ok(r), d["purpose"], "schedule_uploaded_video" in text(r), "settings" in d, "ready to post" in d["shell_script"]),
      (True, "post", True, False, True))
held_t = uploadlink.check(ptok, "POST", "/api/upload/link/start")
check("...the ticket is for posting and carries no clip settings", (held_t["p"], held_t["o"], held_t["c"]), ("schedule", {}, ""))
check("...a clips link stays a clips link", uploadlink.check(tok, "POST", "/api/upload/link/start").get("p"), "clips")
made_post = []


def fake_post_video(name, parts, ext):
    """schedule.create without ffmpeg: a finished "post" video of one clip."""
    jid = "job-post" + os.urandom(3).hex()
    made_post.append(b"".join(Path(x).read_bytes() for x in parts))
    make_job(ctx.uid(), jid, [clip("v1", 0, title="My trip")], kind="post", title="My trip", width=1080, height=1920, duration=30)
    return jobs.get(jid)


_create, schedule.create = schedule.create, fake_post_video
PH = {"Authorization": "Bearer " + ptok}
r = anon.post("/api/upload/link/start", json={"name": "trip.mp4", "size": 2000, "purpose": "clips", "options": {"max_clips": 9}}, headers=PH)
check("a post ticket starts an upload with no sign-in", r.status_code, 200)
up = r.json()
pdata = os.urandom(2000)
check("...sends its piece", anon.put(f"/api/upload/{up['id']}/0", content=pdata, headers={**PH, "Content-Type": "application/octet-stream"}).status_code, 200)
r = anon.post(f"/api/upload/{up['id']}/finish", json={}, headers=PH)
schedule.create = _create
pv = (r.json().get("post_video") or {}).get("id", "")
check("...and the video goes to the Schedule page, not to clipping (the page cannot change that)",
      (r.status_code, bool(pv), made_post == [pdata]), (200, True, True))
r = call(key, "list_uploaded_videos")
check("list_uploaded_videos: the uploaded video, no clip videos", (ok(r), [v["video_id"] for v in r["structuredContent"]["videos"]]), (True, [pv]))
r = call(key, "schedule_uploaded_video", {"video_id": pv, "account_ids": ["yt_bob"]})
check("schedule_uploaded_video: someone else's account is refused", (r["isError"], "No such connected account" in text(r)), (True, True))
r = call(key, "schedule_uploaded_video", {"video_id": "job-alice0001", "account_ids": ["yt_alice"]})
check("...a clip video is not an uploaded video", (r["isError"], "not in your schedule" in text(r)), (True, True))
r = call(bkey, "schedule_uploaded_video", {"video_id": pv, "account_ids": ["yt_bob"]})
check("...Bob cannot post Alice's video", r["isError"], True)
r = call(key, "schedule_uploaded_video", {"video_id": pv, "account_ids": ["yt_alice"], "time": "2030-01-01T09:00:00"})
check("...a time without a zone is refused", (r["isError"], "time zone" in text(r)), (True, True))
r = call(key, "schedule_uploaded_video", {"video_id": pv, "account_ids": ["yt_alice"], "captions": {"youtube": 5, "x": "y"}})
check("...captions are checked", r["isError"], True)
at2 = time.time() + 2 * 86400
r = call(key, "schedule_uploaded_video", {"video_id": pv, "account_ids": ["yt_alice"], "title": "Trip day", "caption": "For everyone",
                                          "captions": {"youtube": "Our trip #Shorts"},
                                          "time": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(at2))})
with ctx.as_user(ua):
    pp = [p for p in posting._mine() if p["job"] == pv]
    cap = jobs.get(pv)["clips"][0].get("captions", {}).get("youtube", {})
check("schedule_uploaded_video: lined up at that time with the platform's own text and the title",
      (ok(r), r["structuredContent"]["scheduled"], len(pp), abs(pp[0]["due_at"] - at2) < 2 if pp else None, cap.get("text"), cap.get("title")),
      (True, 1, 1, True, "Our trip #Shorts", "Trip day"))
r = call(key, "list_uploaded_videos")
check("...and the list counts its post", r["structuredContent"]["videos"][0]["posts"], 1)
for p in pp:
    p["status"] = "cancelled"
r = call(key, "schedule_uploaded_video", {"video_id": pv, "account_ids": ["yt_alice"]})
with ctx.as_user(ua):
    pn = [p for p in posting._mine() if p["job"] == pv and p["status"] == "scheduled"]
check("...with no time it goes now", (ok(r), "now" in text(r), len(pn), pn[0]["due_at"] <= time.time() + 1 if pn else None), (True, True, 1, True))
for p in pn:
    p["status"] = "cancelled"
check("tools/list has the new upload-to-post tools", {"list_uploaded_videos", "schedule_uploaded_video"} <= {t["name"] for t in rpc(key, "tools/list").json()["result"]["tools"]}, True)

# ---- streamers and live
r = call(key, "add_streamer", {"name": "xQc", "channel_url": "https://www.twitch.tv/xqc", "clip_mode": "ai", "layout": "split"})
sid_x = r["structuredContent"]["streamer_id"]
check("add_streamer", (ok(r), r["structuredContent"]["layout"], r["structuredContent"]["clip_mode"]), (True, "split", "ai"))
r = call(key, "add_streamer", {"name": "Bad", "channel_url": "https://evil.example.com/me"})
check("...only YouTube, Twitch or Kick channels", r["isError"], True)
r = call(key, "update_streamer_settings", {"streamer_id": sid_x, "auto_record": True, "autopost": True, "account_ids": ["yt_alice"],
                                           "facecam_position": "bottom", "post_gap_minutes": 90, "webcam_box": "70, 5, 25, 25"})
with ctx.as_user(ua):
    cx = creators.get(sid_x)
check("update_streamer_settings: auto-record, autopost, accounts, webcam, gaps",
      (ok(r), cx["auto_watch"], cx["autopost"], cx["accounts"], cx["facecam_pos"], cx["post_gap_min"], bool(cx["facecam_cam"])),
      (True, True, True, ["yt_alice"], "bottom", 90, True))
r = call(key, "list_streamers")
check("list_streamers", (ok(r), [s["name"] for s in r["structuredContent"]["streamers"]]), (True, ["xQc"]))
check("list_live_now: nobody live", call(key, "list_live_now")["structuredContent"]["live"], [])
with ctx.as_user(ua):
    live_job = jobs.get("job-alice0002")
server.live.start_session = lambda c, url: live_job
r = call(key, "start_live_capture", {"streamer_id": sid_x})
check("start_live_capture", (ok(r), r["structuredContent"]["video_id"]), (True, "job-alice0002"))


class FakeSession:
    stopped = False

    def stop(self):
        FakeSession.stopped = True


server.live.mine = lambda jid: FakeSession() if jid == "job-alice0002" else None
r = call(key, "stop_live_capture", {"video_id": "job-alice0002"})
check("stop_live_capture", (ok(r), FakeSession.stopped), (True, True))
check("...a recording that isn't there", call(key, "stop_live_capture", {"video_id": "job-nothing01"})["isError"], True)
r = call(key, "get_stream_highlights", {"video_id": "job-alice0001"})
check("get_stream_highlights: only for live recordings", r["isError"], True)

# ---- the rest runs on Business
pass  # (everyone has every feature now: no plan to put them on)
from studio import editor, fast_dub  # noqa: E402
editor.begin = lambda uid, pid: None
r = call(key, "dub_clip", {"video_id": "job-alice0003", "clip_id": "f1", "language": "es"})
pid_ed = r["structuredContent"].get("project_id")
check("dub_clip: first the clip is made into a project", (ok(r), bool(pid_ed), "being prepared" in text(r)), (True, True, True))
p = editor.load(ua, pid_ed)
p["status"] = "ready"
editor._save(p)
started = []


def fake_fast(uid, pid, lang, voice):
    started.append((uid, pid, lang))
    q = editor.load(uid, pid)
    q.setdefault("dubs", {})[lang] = {"status": "queued", "kind": "fast"}
    return q


fast_dub.start = fake_fast
editor.public = (lambda real: (lambda p, full=False, words=True: {**{k: v for k, v in p.items() if k not in ("user", "file")},
                                                                  "dubs": p.get("dubs") or {}}))(editor.public)
r = call(key, "dub_clip", {"video_id": "job-alice0003", "clip_id": "f1", "language": "es"})
check("...then the dub starts, for this person's project", (ok(r), started), (True, [(ua, pid_ed, "es")]))

# ---- account
r = call(key, "get_account_limits")
check("get_account_limits: the account and its features", (ok(r), r["structuredContent"]["plan"], r["structuredContent"]["features"]["AI assistants"]),
      (True, "Unlimited", True))
check("get_usage", ok(call(key, "get_usage")), True)
check("get_analytics", ok(call(key, "get_analytics", {"days": 30})), True)

# ================================================================ one user never sees another's data
pass  # (everyone has every feature now: no plan to put them on)
r = call(bkey, "list_videos")
check("Bob sees only his own videos", [v["video_id"] for v in r["structuredContent"]["videos"]], ["job-bob00001"])
check("Bob can't read Alice's video", call(bkey, "get_video_status", {"video_id": "job-alice0001"})["isError"], True)
check("...nor change her clip", call(bkey, "edit_clip", {"video_id": "job-alice0001", "clip_id": "c2", "title": "pwned"})["isError"], True)
check("...nor post it", call(bkey, "publish_clip_now", {"video_id": "job-alice0001", "clip_id": "c2", "account_ids": ["yt_bob"]})["isError"], True)
check("...nor delete it", call(bkey, "delete_video", {"video_id": "job-alice0001"})["isError"], True)
check("...nor touch her streamer", call(bkey, "update_streamer_settings", {"streamer_id": sid_x, "autopost": False})["isError"], True)
check("...nor her posts", call(bkey, "retry_post", {"post_id": p_now["id"]})["isError"], True)
check("...his account list is his own", [x["account_id"] for x in call(bkey, "list_accounts")["structuredContent"]["accounts"]], ["yt_bob"])
r = client().get("/api/jobs", headers={"syno.as_user": ua})
check("a request can't claim to be an internal tool call", r.status_code, 401)
r = call(key, "delete_video", {"video_id": "job-alice0001"})
check("delete_video: refused while its clips are being made, as on the website", r["isError"], True)
r = call(key, "delete_video", {"video_id": "job-alice0004"})
with ctx.as_user(ua):
    check("delete_video (Alice, her own)", (ok(r), jobs.get("job-alice0004")), (True, None))

# ================================================================ rate limit and the activity record
assistants.CALLS_PER_MIN = 3
ratelimit.reset("mcp:" + ub)
got = [call(bkey, "get_clip_options").get("isError") for _ in range(4)]
check("tool calls are limited per account each minute", got, [False, False, False, True])
assistants.CALLS_PER_MIN = 60
ratelimit.reset("mcp:" + ub)
check("the limit is 60 tool calls a minute", assistants.CALLS_PER_MIN, 60)
assistants.CALLS_PER_MIN = 100000
act = a.get("/api/assistants").json()
check("recent assistant activity: tool, success, which key", (act["activity"][0]["tool"], act["activity"][0]["ok"], act["activity"][0]["client"]),
      ("delete_video", True, "Key: Claude Code"))
check("...failures are recorded with their reason", any(not x["ok"] and x["note"] for x in act["activity"]), True)
with db.engine.connect() as c:
    logged = json.dumps([list(r) for r in c.execute(sa.select(db.mcp_log)).all()])
check("...no key, token or argument is ever written down", (key in logged, "dQw4w9WgXcQ" in logged, "Why the sky" in logged), (False, False, False))
check("API keys can't reach the activity page", client().get("/api/assistants", headers={"Authorization": "Bearer " + key}).status_code, 403)
kid = next(k["id"] for k in a.get("/api/keys").json() if k["name"] == "Claude Code")
a.delete(f"/api/keys/{kid}", headers=ORIGIN)
check("a revoked key stops working at once (401)", rpc(key, "ping").status_code, 401)

# ================================================================ OAuth 2.1: register, consent, code + PKCE, refresh, revoke
ext = client()
CB, LOCAL = "https://chat.example.com/oauth/callback", "http://localhost:33418/callback"
for bad in ("http://evil.example.com/cb", "javascript:alert(1)", "https://x.example.com/cb#frag", "https://user:pw@x.example.com/cb"):
    r = ext.post("/oauth/register", json={"client_name": "Bad", "redirect_uris": [bad]})
    check(f"register refuses the redirect {bad[:28]}", (r.status_code, r.json().get("error")), (400, "invalid_redirect_uri"))
r = ext.post("/oauth/register", json={"client_name": "ChatGPT", "redirect_uris": [CB, LOCAL], "token_endpoint_auth_method": "none"})
reg = r.json()
check("dynamic client registration: a public app gets a client id, no secret",
      (r.status_code, reg["client_id"].startswith("syno_"), "client_secret" not in reg, reg["redirect_uris"]), (201, True, True, [CB, LOCAL]))
CID = reg["client_id"]


def authorize_url(redirect=CB, challenge=None, **more):
    q = {"response_type": "code", "client_id": CID, "redirect_uri": redirect, "code_challenge": challenge, "code_challenge_method": "S256",
         "state": "st-123", "scope": "clips", "resource": MCP, **more}
    return "/oauth/authorize?" + urlencode({k: v for k, v in q.items() if v is not None})


def consent(cl, url):
    r = cl.get(url)
    m_ = re.search(r"window\.CONSENT=(\{.*?\});", r.text)
    return r, (json.loads(m_.group(1)) if m_ else None)


def get_code(cl=a, redirect=CB):
    ver, chal = pkce()
    r, cs = consent(cl, authorize_url(redirect, chal))
    d = cl.post("/oauth/authorize/decide", json={**cs, "allow": True}, headers=ORIGIN).json()
    q = parse_qs(urlparse(d["redirect"]).query)
    return ver, q["code"][0], d["redirect"]


def exchange(code, ver, redirect=CB, cid=None, **more):
    return ext.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": redirect,
                                          "client_id": cid or CID, "code_verifier": ver, "resource": MCP, **more})


ver, chal = pkce()
r = client().get(authorize_url(CB, chal))
check("authorize when signed out: off to sign in, then back here", (r.status_code, r.headers["location"].startswith("/login?next=%2Foauth%2Fauthorize")), (303, True))
r = a.get(authorize_url(CB, None))
check("authorize without PKCE: sent back with invalid_request", (r.status_code, "error=invalid_request" in r.headers.get("location", "")), (303, True))
r = a.get(authorize_url("https://attacker.example.com/cb", chal))
check("authorize with an address the app didn't register: an error page, never a redirect", (r.status_code, "location" in r.headers), (400, False))
r = a.get(authorize_url(CB, chal, resource="https://other.example.com/mcp"))
check("authorize for another resource: invalid_target", "error=invalid_target" in r.headers.get("location", ""), True)
r, cs = consent(a, authorize_url(CB, chal))
check("the consent page: the app's name, the account, what it may and may not do",
      (r.status_code, "ChatGPT" in r.text, "alice@example.com" in r.text, "will not be able to" in r.text, bool(cs), r.headers.get("x-frame-options")),
      (200, True, True, True, True, "DENY"))
check("consent from another website is refused (Origin)", a.post("/oauth/authorize/decide", json={**cs, "allow": True},
                                                                  headers={"Origin": "https://evil.example.com"}).status_code, 403)
check("consent with a wrong token is refused (CSRF)", a.post("/oauth/authorize/decide", json={**cs, "csrf": "x", "allow": True}, headers=ORIGIN).status_code, 400)
check("consent for someone else's page is refused", b.post("/oauth/authorize/decide", json={**cs, "allow": True}, headers=ORIGIN).status_code, 400)
d = a.post("/oauth/authorize/decide", json={**cs, "allow": True}, headers=ORIGIN).json()
q = parse_qs(urlparse(d["redirect"]).query)
check("Allow: back to the app with a code, its state and the issuer", (d["redirect"].startswith(CB + "?"), q["state"], q["iss"], q["code"][0][:8]),
      (True, ["st-123"], [BASE], "syno_ac_"))
code = q["code"][0]
check("the same consent page can't be used twice", a.post("/oauth/authorize/decide", json={**cs, "allow": True}, headers=ORIGIN).status_code, 400)
r = exchange(code, pkce()[0])
check("token: a wrong code verifier is refused", (r.status_code, r.json()["error"]), (400, "invalid_grant"))
r = exchange(code, ver, redirect=LOCAL)
check("token: a different redirect address is refused", (r.status_code, r.json()["error"]), (400, "invalid_grant"))
r = exchange(code, ver)
tok = r.json()
check("token: code + verifier give an access token (1 hour) and a refresh token, not kept by caches",
      (r.status_code, tok["token_type"], tok["expires_in"], tok["access_token"][:8], tok["refresh_token"][:8], r.headers.get("cache-control")),
      (200, "Bearer", 3600, "syno_at_", "syno_rt_", "no-store"))
r = rpc(tok["access_token"], "tools/call", {"name": "list_videos", "arguments": {}})
vids = [v["video_id"] for v in r.json()["result"]["structuredContent"]["videos"]]
check("the OAuth token works on /mcp as Alice", (r.status_code, "job-alice0002" in vids, "job-bob00001" in vids), (200, True, False))
r = exchange(code, ver)
check("a code used again is refused...", (r.status_code, r.json()["error"]), (400, "invalid_grant"))
check("...and the connection made with it ends (the code was copied)", rpc(tok["access_token"], "ping").status_code, 401)

ver, code, _ = get_code()
tok = exchange(code, ver).json()
with db.engine.connect() as c:
    stored = json.dumps([list(map(str, r)) for r in c.execute(sa.select(db.oauth_grants)).all()] +
                        [list(map(str, r)) for r in c.execute(sa.select(db.oauth_codes)).all()])
check("tokens and codes are stored only as hashes", (tok["access_token"] in stored, tok["refresh_token"] in stored, code in stored), (False, False, False))
r = ext.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": CID})
tok2 = r.json()
check("refresh: new tokens, and the refresh token changes", (r.status_code, tok2["refresh_token"] != tok["refresh_token"]), (200, True))
check("...the old access token stops working, the new one works", (rpc(tok["access_token"], "ping").status_code, rpc(tok2["access_token"], "ping").status_code), (401, 200))
r = ext.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": CID})
check("an old refresh token shown again is refused...", (r.status_code, r.json()["error"]), (400, "invalid_grant"))
check("...and ends the connection", rpc(tok2["access_token"], "ping").status_code, 401)

ver, code, _ = get_code(redirect="http://localhost:5555/callback")
check("a desktop app on this computer may come back on any port", exchange(code, ver, redirect="http://localhost:5555/callback").status_code, 200)
ver, code, _ = get_code()
tok = exchange(code, ver).json()
r = ext.post("/oauth/revoke", data={"token": tok["access_token"], "client_id": CID})
check("revoke: OK, and the token stops working", (r.status_code, rpc(tok["access_token"], "ping").status_code), (200, 401))
check("...its refresh token too", ext.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                                                                 "client_id": CID}).status_code, 400)

ver, code, _ = get_code()
tok = exchange(code, ver).json()
apps = a.get("/api/assistants").json()["apps"]
check("connected apps are listed on the Integrations page", [x["name"] for x in apps], lambda n: "ChatGPT" in n)
gid = apps[0]["id"]
check("Bob can't disconnect Alice's app", b.delete(f"/api/assistants/apps/{gid}", headers=ORIGIN).status_code, 404)
check("disconnecting it there ends it at once", (a.delete(f"/api/assistants/apps/{gid}", headers=ORIGIN).status_code,
                                                 rpc(tok["access_token"], "ping").status_code), (200, 401))

ver, chal = pkce()
r, cs = consent(a, authorize_url(CB, chal))
d = a.post("/oauth/authorize/decide", json={**cs, "allow": False}, headers=ORIGIN).json()
check("Deny: back to the app with access_denied", "error=access_denied" in d["redirect"] and "code=" not in d["redirect"], True)

r = ext.post("/oauth/register", json={"client_name": "Server app", "redirect_uris": [CB], "token_endpoint_auth_method": "client_secret_post"})
conf = r.json()
check("an app with a secret gets one, once", (r.status_code, conf.get("client_secret", "")[:8]), (201, "syno_cs_"))
CID_OLD, CID = CID, conf["client_id"]
ver, code, _ = get_code()
check("...its code needs its secret", exchange(code, ver).status_code, 401)
check("...and works with it", exchange(code, ver, client_secret=conf["client_secret"]).status_code, 200)
CID = CID_OLD

print("ALL PASSED" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
