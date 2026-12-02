"""Upload links: how an AI assistant gets a video INTO Syno Clips.

An assistant can't carry a video inside a tool call (it would be pages of text), so its tool
(`get_video_upload_link` in studio/assistants.py) hands the person a link instead:

    https://<site>/upload#t=<ticket>        open it, drop the mp4 on the page, and the clips start.

A link is for one of two things, fixed in the ticket: making clips from the video ("clips"), or keeping the
finished video as it is to post or schedule it to the connected accounts ("schedule", the website's Schedule page).

Claude Code and Codex, which have a shell, are also given a short `curl` script that sends a file from the
computer with the same ticket.

The ticket is a signed token that can do three things for one account, for one hour, and nothing else:
  POST /api/upload/link/start      start an upload (the clip settings come from the ticket, not from the page)
  PUT  /api/upload/{id}/{n}        send one piece of it
  POST /api/upload/{id}/finish     join the pieces and start the clips
The pieces and the finish still go through the website's own upload routes, so their size, storage, plan, credit
and "your own uploads only" checks all apply. A ticket opens nothing else: not sign-in, not the account, not the
rest of the API. It is signed with the server's own secret, so it cannot be made up, and it is read from the
`Authorization: Bearer` header (the page keeps it in the address after the #, which a browser never sends)."""
import base64
import hashlib
import hmac
import json
import re
import time

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import HTMLResponse

from . import auth, config

router = APIRouter()

PREFIX = "syno_up_"
TTL = 3600                                   # a link works for an hour
PURPOSES = ("clips", "schedule")             # make clips from the video, or post the video as it is (the Schedule page)
_ROUTES = (("POST", re.compile(r"/api/upload/link/start")),
           ("PUT", re.compile(r"/api/upload/[0-9a-f]{24}/\d{1,5}")),
           ("POST", re.compile(r"/api/upload/[0-9a-f]{24}/finish")))


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(body: str) -> str:
    return _b64(hmac.new(auth._pepper(), b"upload-link|" + body.encode(), hashlib.sha256).digest())


def make(uid: str, options: dict | None = None, creator: str = "", purpose: str = "clips") -> str:
    """A ticket for this account. `options` are the clip settings the video will be made with; with purpose
    "schedule" the video is kept as it is for posting, so it carries no clip settings."""
    if purpose not in PURPOSES:
        raise ValueError("purpose")
    clips = purpose == "clips"
    body = _b64(json.dumps({"u": uid, "e": int(time.time()) + TTL, "o": (options or {}) if clips else {},
                            "c": (creator or "") if clips else "", "p": purpose}, separators=(",", ":")).encode())
    return f"{PREFIX}{body}.{_sign(body)}"


def check(token: str, method: str, path: str):
    """The ticket's content ({"u", "e", "o", "c", "p"}) when it is genuine, still fresh, and the request is one of the
    three things a ticket may do. None otherwise."""
    if not token.startswith(PREFIX) or len(token) > 4000:
        return None
    body, _, sig = token[len(PREFIX):].partition(".")
    if not body or not hmac.compare_digest(sig, _sign(body)):
        return None
    if not any(method == m and rx.fullmatch(path) for m, rx in _ROUTES):
        return None
    try:
        got = json.loads(_unb64(body))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(got, dict) or not isinstance(got.get("u"), str) or time.time() > float(got.get("e") or 0):
        return None
    if (got.get("p") or "clips") not in PURPOSES:
        return None
    return got


def link(token: str) -> str:
    return f"{config.PUBLIC_URL.rstrip('/')}/upload#t={token}"


def curl_script(token: str, name_hint: str = "video.mp4", purpose: str = "clips") -> str:
    """For an assistant with a shell: send a file from this computer. Needs bash, curl and split (Git Bash on Windows has them)."""
    base = config.PUBLIC_URL.rstrip("/")
    return (
        f'F="/path/to/{name_hint}"; T="{token}"; B="{base}"\n'
        'SIZE=$(wc -c < "$F" | tr -d " "); NAME=$(basename "$F")\n'
        'R=$(curl -sf -X POST "$B/api/upload/link/start" -H "Authorization: Bearer $T" -H "Content-Type: application/json" '
        '-d "{\\"name\\":\\"$NAME\\",\\"size\\":$SIZE}") || { echo "Could not start the upload"; exit 1; }\n'
        'ID=$(echo "$R" | sed -E \'s/.*"id": *"([0-9a-f]+)".*/\\1/\'); PART=$(echo "$R" | sed -E \'s/.*"part": *([0-9]+).*/\\1/\')\n'
        'D=$(mktemp -d); split -b "$PART" -d -a 5 "$F" "$D/p_"; N=0\n'
        'for P in "$D"/p_*; do curl -sf -X PUT "$B/api/upload/$ID/$N" -H "Authorization: Bearer $T" --data-binary @"$P" '
        '|| { echo "Piece $N failed"; rm -rf "$D"; exit 1; }; N=$((N+1)); done\n'
        'curl -sf -X POST "$B/api/upload/$ID/finish" -H "Authorization: Bearer $T" -d "{}" && echo " - uploaded, '
        + ('ready to post' if purpose == "schedule" else 'clips are starting') + '"; rm -rf "$D"')


# ---------------------------------------------------------------- the routes
@router.post("/api/upload/link/start")
def link_start(request: Request, body: dict = Body(...)):
    """Start an upload for the account the ticket belongs to. What the video is for (clips, or a video to post) and
    the clip settings are the ticket's, so the page cannot ask for anything else (an edit project, other settings)."""
    held = getattr(request.state, "upload_link", None)
    if not held:
        raise HTTPException(403, "Use the upload link your assistant gave you.")
    from . import server
    purpose = held.get("p") or "clips"
    if purpose == "schedule":
        return server.upload_start({"name": body.get("name"), "size": body.get("size"), "purpose": "schedule"})
    return server.upload_start({"name": body.get("name"), "size": body.get("size"), "options": held.get("o") or {},
                                "creator": held.get("c") or "", "purpose": "clips"})


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow"><title>Upload a video - Syno Clips</title><style>
body{margin:0;min-height:100vh;display:grid;place-items:center;background:#EEF2F8;font:16px/1.5 system-ui,Segoe UI,sans-serif;color:#14203A}
main{width:min(520px,92vw);background:#fff;border-radius:18px;padding:28px;box-shadow:0 1px 0 #fff inset,0 2px 0 #DCE1EB,0 18px 40px -22px rgba(16,24,48,.35)}
h1{margin:0 0 6px;font-size:22px}p{margin:0 0 16px;color:#52607A}
#drop{display:block;border:2px dashed #B9C4DA;border-radius:14px;padding:34px 16px;text-align:center;cursor:pointer;background:#F7F9FD}
#drop.over,#drop:focus-within{border-color:#1E7BFF;background:#EDF4FF}#drop b{display:block;font-size:17px}
input[type=file]{position:absolute;opacity:0;width:1px;height:1px}
.bar{height:10px;border-radius:99px;background:#E4EAF5;overflow:hidden;margin:18px 0 8px;display:none}.bar i{display:block;height:100%;width:0;background:linear-gradient(90deg,#12D0F5,#1E7BFF);transition:width .2s}
#msg{min-height:24px;margin:8px 0 0;font-weight:600}.bad{color:#B3261E}.ok{color:#0B7A3B}
a.btn{display:inline-block;margin-top:14px;padding:11px 18px;border-radius:12px;background:linear-gradient(#3B8CFF,#1E5BFF);color:#fff;text-decoration:none;font-weight:600}
</style></head><body><main>
<h1>Upload a video</h1><p id="intro">Choose the video file your assistant is waiting for. Once it has arrived, Syno Clips starts making the clips.</p>
<label id="drop" tabindex="-1"><input id="f" type="file" accept="video/*,.mp4,.mov,.mkv,.webm,.m4v"><b>Drop a video here, or click to choose</b>mp4, mov, mkv or webm</label>
<div class="bar" id="bar"><i id="fill"></i></div><div id="msg" role="status" aria-live="polite"></div>
</main><script>
const T = new URLSearchParams(location.hash.slice(1)).get("t") || "", $ = id => document.getElementById(id);
const say = (t, c) => { $("msg").textContent = t; $("msg").className = c || ""; };
const auth = {Authorization: "Bearer " + T};
if (!T) say("This link is incomplete. Ask your assistant for a new upload link.", "bad");
// What this link is for is written in the ticket (the server checks it; this only picks the words on the page).
let POST = false;
try { POST = JSON.parse(atob(T.slice(8).split(".")[0].replace(/-/g, "+").replace(/_/g, "/"))).p === "schedule"; } catch (e) {}
if (POST) $("intro").textContent = "Choose the video file your assistant is waiting for. It is kept as it is, ready for your assistant to post or schedule it.";
const wait = i => new Promise(r => setTimeout(r, 800 * (i + 1)));
// A dropped connection or a server hiccup is tried again (pieces only); a refusal says why and stops.
async function call(url, opt, tries) {
  for (let i = 0; ; i++) {
    let r;
    try { r = await fetch(url, {...opt, headers: {...auth, ...(opt.headers || {})}}); }
    catch (e) { if (i >= tries) throw new Error("The connection dropped. Choose the file again to retry."); await wait(i); continue; }
    if (r.ok) return r.json();
    const d = await r.json().catch(() => ({}));
    if (r.status < 500 || i >= tries) throw new Error(d.detail || "That did not work (" + r.status + ").");
    await wait(i);
  }
}
async function go(file) {
  if (!T || !file) return;
  $("f").disabled = true; $("bar").style.display = "block"; say("Starting...");
  try {
    const s = await call("/api/upload/link/start", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({name: file.name, size: file.size})}, 0);
    for (let n = 0; n < s.parts; n++) {
      say("Uploading... " + Math.round(100 * n / s.parts) + "%"); $("fill").style.width = (100 * n / s.parts) + "%";
      await call("/api/upload/" + s.id + "/" + n, {method: "PUT", headers: {"Content-Type": "application/octet-stream"}, body: file.slice(n * s.part, (n + 1) * s.part)}, 3);
    }
    say("Finishing...");
    await call("/api/upload/" + s.id + "/finish", {method: "POST", headers: {"Content-Type": "application/json"}, body: "{}"}, 0);
    $("fill").style.width = "100%";
    if (POST) say("Done. Your video is ready to post. Go back to your assistant and tell it where and when to post it.", "ok");
    else say("Done. Your clips are being made. Go back to your assistant and ask how the video is doing.", "ok");
    $("msg").insertAdjacentHTML("afterend", POST ? '<a class="btn" href="/app/schedule">Open my schedule</a>' : '<a class="btn" href="/app/videos">Open my videos</a>');
  } catch (e) { say(e.message, "bad"); $("f").disabled = false; }
}
$("f").addEventListener("change", e => go(e.target.files[0]));
const d = $("drop");
["dragenter", "dragover"].forEach(t => d.addEventListener(t, e => { e.preventDefault(); d.classList.add("over"); }));
["dragleave", "drop"].forEach(t => d.addEventListener(t, e => { e.preventDefault(); d.classList.remove("over"); }));
d.addEventListener("drop", e => go(e.dataTransfer.files[0]));
</script></body></html>"""


@router.get("/upload")
def upload_page():
    return HTMLResponse(PAGE, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
