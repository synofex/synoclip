"""Fixes from the security audit: playlists posing as videos or music (ffmpeg would open whatever they name, on this
server's network or disk), yt-dlp kept to its readers for real video sites, and recording errors without
server paths."""
import os
import socket
import sys
import tempfile
from pathlib import Path

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-secaudit-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", GOOGLE_CLIENT_ID="",
                  GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="", SYNOFEX_CREDITS="", SYNOFEX_TRUST_PROXY="1",
                  SYNOFEX_UPLOAD_PART_MB="1", SYNOFEX_MAX_UPLOAD_MB="64")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import config, ctx, db, editor, media, safe, server  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}
ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="pc-secaudit-files-"))


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def client(ip):
    return TestClient(server.app, base_url=BASE, follow_redirects=False,
                      headers={"X-Forwarded-For": ip, "User-Agent": "Mozilla/5.0 test " + ip})


def signup(email, ip):
    c = client(ip)
    r = __import__("_signup").signup(c, {"email": email, "password": "test-pass-123", "name": "Sam Khan"}, ORIGIN)
    assert r.status_code == 200, r.text
    return c, r.json()["user"]


def file(name, data: bytes) -> Path:
    p = TMP / name
    p.write_bytes(data)
    return p


# ---- playlists posing as videos
HLS = b"#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:0\n#EXTINF:10.0,\nhttp://169.254.169.254/latest/meta-data/\n#EXT-X-ENDLIST\n"
CONCAT = b"ffconcat version 1.0\nfile '/etc/passwd'\n"
MP4 = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00isomiso2avc1mp41" + b"\x00" * 2000
check("an HLS playlist is seen as a playlist", media.is_playlist(file("a.mp4", HLS)), True)
check("...also with a byte-order mark and blank lines first", media.is_playlist(file("b.mp4", b"\xef\xbb\xbf\r\n  " + HLS)), True)
check("...also in lower case, or written as UTF-16", (media.is_playlist(file("c.ts", HLS.lower())),
                                                       media.is_playlist(file("d.mov", b"\xff\xfe" + HLS.decode().encode("utf-16-le")))), (True, True))
check("an ffconcat list is seen as a playlist", media.is_playlist(file("e.mkv", CONCAT)), True)
check("a real video's start is not", (media.is_playlist(file("f.mp4", MP4)), media.is_playlist(TMP / "missing.mp4")), (False, False))
try:
    media.probe(file("g.mp4", HLS))
    check("probing a playlist is refused before ffprobe opens it", "not refused", "refused")
except RuntimeError as e:
    check("probing a playlist is refused before ffprobe opens it", str(e), media.NOT_MEDIA)

a, ua = signup("ann@example.com", "1.1.1.1")
r = a.post("/api/upload", files={"file": ("clip.mp4", HLS, "video/mp4")}, data={"options": "{}"}, headers=ORIGIN)
check("a one-piece upload that is a playlist is refused", (r.status_code, r.json().get("detail")), (400, media.NOT_MEDIA))
check("...and leaves nothing behind", [p.name for p in (config.TMP_DIR / "uploads").glob("*.mp4")], [])
with ctx.as_user(ua["id"]):
    from studio import jobs
    check("...and no video was made from it", len(jobs.list_jobs()), 0)

body = HLS + b"#" * (1024 * 1024 + 50 - len(HLS))           # two pieces of 1 MB: the playlist is in the first
r = a.post("/api/upload/start", json={"name": "big.mp4", "size": len(body)}, headers=ORIGIN)
check("a big upload can be started", r.status_code, 200)
up = r.json()
for n in range(up["parts"]):
    piece = body[n * up["part"]:(n + 1) * up["part"]]
    a.put(f"/api/upload/{up['id']}/{n}", content=piece, headers=ORIGIN)
r = a.post(f"/api/upload/{up['id']}/finish", headers=ORIGIN)
check("an upload in pieces that is a playlist is refused when joined", (r.status_code, r.json().get("detail")), (400, media.NOT_MEDIA))
check("...and its pieces are gone", (config.TMP_DIR / "uploads" / f"up-{up['id']}").exists(), False)

# the video editor: music, and a video file (uploaded, or fetched from a direct link) checked before ffmpeg opens it
real_ready = editor._ready
editor._ready = lambda uid, pid: None
try:
    editor.set_music(ua["id"], "e0123456789", file("music-in.tmp", HLS), "song.mp3")
    check("music that is a playlist is refused", "not refused", "refused")
except editor.Refused as e:
    check("music that is a playlist is refused", "no sound we can read" in str(e), True)
finally:
    editor._ready = real_ready
src = Path(editor.__file__).read_text(encoding="utf-8")
fetch = src[src.index("def _fetch("):src.index("def _playable(")]
check("the editor checks its video for a playlist before ffmpeg first opens it",
      0 <= fetch.index("media.is_playlist(f)") < fetch.index("f = _playable(f)"), True)

# ---- yt-dlp: only its readers for real video sites, never the generic one that opens any address
check("yt-dlp is set up without its generic reader", media._ydl({}).params.get("allowed_extractors"), ["default", "-generic"])
for f in ("live.py", "profiles.py"):
    check(f"...also in {f}", "NO_GENERIC" in (ROOT / "studio" / f).read_text(encoding="utf-8"), True)
real = socket.create_connection, socket.getaddrinfo


def no_network(*a, **k):
    raise AssertionError("the network was used")


socket.create_connection = socket.getaddrinfo = no_network
try:
    with media._ydl({}) as y:
        y.extract_info("https://help.twitch.tv/s/redirect?to=http://169.254.169.254/", download=False)
    check("a page on an allowed site that no video reader knows is refused without fetching it", "fetched", "refused")
except Exception as e:  # noqa: BLE001
    check("a page on an allowed site that no video reader knows is refused without fetching it",
          "No suitable extractor" in str(e) or "Unsupported URL" in str(e), True)
finally:
    socket.create_connection, socket.getaddrinfo = real

# ---- a recording that cannot start says why, without the server's own paths
check("live recording errors go through safe.friendly",
      'f"Could not start recording: {safe.friendly(e, 400)}"' in (ROOT / "studio" / "live.py").read_text(encoding="utf-8"), True)
check("...which hides paths and addresses with passwords",
      safe.friendly("ERROR: Unable to connect to proxy http://user:secret@10.0.0.5:1080 /data/users/u_x/live/a.ts"),
      lambda s: "secret" not in s and "/data/users" not in s)


print("\n" + ("FAILED: " + ", ".join(fails) if fails else "All security audit checks passed."))
sys.exit(1 if fails else 0)
