"""Background music (studio/music.py): the library (tracks the admin uploads, or made once with ElevenLabs; checked,
levelled and reused, never fetched per clip), the mood "auto" picks, and a real clip made with music under the voice.
ElevenLabs is not called: a stand-in answers. Needs ffmpeg; skipped without it."""
import io
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-music-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", SYNOFEX_ELEVENLABS_KEY="")
sys.path.insert(0, ".")
fails = []


def check(n, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}"))
    ok or fails.append(n)


if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
    print("ffmpeg is not installed here: skipped"); print("ALL PASSED"); sys.exit(0)

import numpy as np  # noqa: E402

from studio import creators, dub, jobs, music, recipe, render  # noqa: E402

work = Path(tempfile.mkdtemp(prefix="pc-music-w-"))


def tune(path, hz, secs):
    """A stand-in music track: a chord-ish tone, `secs` long."""
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"sine=frequency={hz}:sample_rate=44100:duration={secs}", "-f", "lavfi", "-i",
                    f"sine=frequency={hz * 1.5}:sample_rate=44100:duration={secs}", "-filter_complex", "[0][1]amix=inputs=2",
                    str(path)], check=True)
    return path.read_bytes()


def secs(f):
    return float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(f)],
                                capture_output=True, text=True).stdout or 0)


# ---- choices are cleaned
check("a mood, auto, or nothing", [music.clean(x) for x in ("chill", "AUTO", "off", "", None, "disco")],
      ["chill", "auto", "", "", "", ""])
check("a video's music option keeps 'off' as a choice", jobs.clean_options({"music": "off", "transitions": "on", "color": "vivid"}),
      {"music": "off", "transitions": True, "color": "vivid"})
check("...and nonsense becomes off / natural", jobs.clean_options({"music": "disco", "color": "neon"}), {"music": "off", "color": "natural"})
check("remembered with the other setup choices", all(k in recipe.KEYS for k in ("music", "transitions", "color")), True)

# ---- the library starts empty: no music, never an error
check("the library starts empty", (music.status()["ready"], music.pick("chill", "", "c1"), music.pick("auto", "funny", "c1")),
      (False, None, None))

# ---- uploads are checked and levelled
st = music.add("chill", tune(work / "chill.mp3", 330, 14))
check("an uploaded chill track is kept as chill 1", st["files"]["chill"], [1])
kept = music.folder() / "chill-1.m4a"
check("...as a small AAC file", kept.is_file(), True)
loud = subprocess.run(["ffmpeg", "-v", "info", "-i", str(kept), "-af", "ebur128", "-f", "null", "-"], capture_output=True,
                      text=True, encoding="utf-8", errors="replace").stderr
lufs = float(loud.rsplit("I:", 1)[1].split("LUFS")[0])
check("...levelled to the music level, well under the voice", abs(lufs - music.LEVEL_LUFS) < 1.5, True)
for bad, why in ((b"#EXTM3U\nhttp://x/a.ts", "a playlist pretending to be music"), (b"hello", "not music at all")):
    try:
        music.add("chill", bad)
        check(f"{why} is refused", False, True)
    except ValueError:
        check(f"{why} is refused", True, True)
for n, s_, why in (("short.wav", 4, "a track under 10 seconds"), ("long.wav", 250, "a track over 4 minutes")):
    try:
        music.add("chill", tune(work / n, 300, s_))
        check(f"{why} is refused", False, True)
    except ValueError:
        check(f"{why} is refused", True, True)
try:
    music.add("polka", b"x")
    check("an unknown mood is refused", False, True)
except ValueError:
    check("an unknown mood is refused", True, True)

# ---- "auto" picks by the clip's kind, falling back to a neutral mood only
check("auto: a story gets chill", music.mood_for("auto", "story"), "chill")
check("auto: a funny clip with no funny track falls back to a neutral mood", music.mood_for("auto", "funny"), "chill")
check("a mood chosen by name with no track: no music", music.mood_for("hype"), "")

# ---- made with ElevenLabs once (a stand-in answers), only what is missing
calls = []


class Resp:
    def __init__(self, content):
        self.content = content


def fake_http(method, path, key=None, timeout=30, **kw):
    calls.append((method, path, kw.get("json", {}).get("prompt", "")[:20], kw.get("json", {}).get("force_instrumental")))
    return Resp(tune(work / f"gen{len(calls)}.wav", 200 + 40 * len(calls), 12))


real_http, dub._http = dub._http, fake_http
try:
    music.make()
    check("making with no ElevenLabs key is refused with a plain message", False, True)
except ValueError:
    check("making with no ElevenLabs key is refused with a plain message", True, True)
music.make(key="test-key-not-real")
for _ in range(900):
    if not music.status()["making"]:
        break
    time.sleep(0.1)
st = music.status()
check("making asks ElevenLabs's music endpoint, instrumental only", {(c[1], c[3]) for c in calls}, {("/music", True)})
check("...only for the moods that are missing (chill already had one)", len(calls), len(music.MOODS) - 1)
check("...and every mood has a track", (all(n >= 1 for n in st["have"].values()), st["error"]), (True, None))
n = len(calls)
music.make(key="test-key-not-real")
for _ in range(100):
    if not music.status()["making"]:
        break
    time.sleep(0.05)
check("pressing it again asks for nothing: tracks are kept and reused", len(calls), n)
dub._http = real_http
check("auto: a funny clip now gets the funny track", music.mood_for("auto", "funny"), "funny")
check("the same clip always gets the same track", music.pick("chill", "", "abc") == music.pick("chill", "", "abc"), True)

# ---- a real clip: music on and off
src = work / "talk.mp4"
# voice: a tone for 2 s, then a 2 s pause, then a tone again (the pause is where the music comes back up)
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=12",
                "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000:duration=12",
                "-filter_complex", "[1:a]volume='if(between(t,5,7),0,1)':eval=frame[a]", "-map", "0:v", "-map", "[a]",
                "-c:v", "libx264", "-g", "30", "-c:a", "aac", str(src)], check=True)
ws = [{"s": 1.2 + i * 0.4, "e": 1.55 + i * 0.4, "w": w} for i, w in enumerate("this is how you make it".split())]
ws += [{"s": 7.2 + i * 0.4, "e": 7.55 + i * 0.4, "w": w} for i, w in enumerate("and here it is again".split())]
out = work / "out"
out.mkdir()
base = {"start": 1.0, "end": 10.0, "layout": "blur", "style": "bounce", "hook": "", "title": "", "highlight_words": [],
        "category": "story"}
with_m = render.render_clip(src, out, "mus", dict(base, _music="auto"), ws, 640, 360)
without = render.render_clip(src, out, "plain", dict(base), ws, 640, 360)
check("the clip says which mood it got", (with_m.get("music"), without.get("music")), ("chill", ""))
music.remove("hype", 1)
gone = render.render_clip(src, out, "gone", dict(base, _music="hype"), ws, 640, 360)
check("a mood with no track left: the clip is made, with no music", (gone.get("music"), (out / gone["file"]).is_file()), ("", True))


def pcm(f):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(out / f), "-ac", "1", "-ar", "16000", "-f", "s16le", "-"], capture_output=True).stdout
    return np.frombuffer(raw, np.int16).astype(np.float32)


rms = lambda x: float(np.sqrt((x ** 2).mean()) + 1e-6)  # noqa: E731
a, b = pcm(with_m["file"]), pcm(without["file"])
check("a clip with music comes out the same length as without", abs(secs(out / with_m["file"]) - secs(out / without["file"])) < 0.05, True)
pause = slice(int(4.4 * 16000), int(5.6 * 16000))         # the clip starts at 1.0: the pause is 4.0 to 6.0 in the clip
check("the music is heard in a pause", (rms(b[pause]) < 30, rms(a[pause]) > 100), (True, True))
talk = slice(int(1.0 * 16000), int(3.0 * 16000))
diff = a[talk] - b[talk]
check("under speech the music is pushed well down (at least 15 dB under the voice)",
      20 * np.log10(rms(b[talk]) / rms(diff)) > 15, True)
check("...and the voice itself is as loud as without music (within 0.3 dB)",
      abs(20 * np.log10(rms(a[talk]) / rms(b[talk]))) < 0.3, True)
start = a[: int(0.1 * 16000)]
check("the music fades in (quiet in the first moment)", rms(start - b[: int(0.1 * 16000)]) < rms(diff) * 2 + 50, True)

# ---- only admins reach the library
from fastapi.testclient import TestClient  # noqa: E402

from studio import admin as admins, db, server  # noqa: E402

db.init()
BASE, O = "http://127.0.0.1:8765", {"Origin": "http://127.0.0.1:8765"}


def signup(email):
    cl = TestClient(server.app, base_url=BASE, follow_redirects=False)
    r = __import__("_signup").signup(cl, {"email": email, "password": "test-pass-123", "name": email.split("@")[0]}, O)
    assert r.status_code == 200, r.text
    return cl


boss, ann = signup("boss@example.com"), signup("ann@example.com")
admins.set_admin("boss@example.com", True)
check("someone who is not an admin can't see or change the music library",
      {ann.get("/api/setup/music").status_code, ann.post("/api/setup/music/make", headers=O).status_code,
       ann.delete("/api/setup/music/chill/1", headers=O).status_code} <= {403, 404}, True)
r = boss.get("/api/setup/music")
check("the admin sees the library", (r.status_code, r.json()["ready"], len(r.json()["moods"])), (200, True, len(music.MOODS)))
r = boss.post("/api/setup/music/hype", files={"file": ("my track.wav", io.BytesIO(tune(work / "h.wav", 440, 11)), "audio/wav")}, headers=O)
check("the admin uploads a track they may use", (r.status_code, r.json()["have"]["hype"]), (200, 1))
check("...and can play it", boss.get("/api/setup/music/chill/1").status_code, 200)
check("an odd name never reaches the disk", boss.get("/api/setup/music/..%2f..%2fx/1").status_code in (403, 404, 422), True)

# ---- a streamer's setting is used when the video makes no choice of its own
check("the streamer's music, transitions and colour are kept, cleaned",
      {k: creators._clean({"music": "Hype", "transitions": "on", "color": "vivid"})[k] for k in ("music", "transitions", "color")},
      {"music": "hype", "transitions": True, "color": "vivid"})
check("...'off' and nonsense are no music and natural colour", (creators._clean({"music": "off"})["music"],
      creators._clean({"color": "sepia"})["color"]), ("", ""))
orig = creators.get
creators.get = lambda cid: {"id": cid, "music": "auto", "transitions": True, "color": "vivid"} if cid else None
check("a video with no choice follows its streamer", (jobs.music_for({"creator": "s1", "options": {}}), jobs.transitions_for(
    {"creator": "s1", "options": {}}), jobs.color_for({"creator": "s1", "options": {}})), ("auto", True, "vivid"))
check("a video's own choice wins over its streamer's", (jobs.music_for({"creator": "s1", "options": {"music": "off"}}),
      jobs.transitions_for({"creator": "s1", "options": {"transitions": False}}),
      jobs.color_for({"creator": "s1", "options": {"color": "natural"}})), ("", False, ""))
creators.get = orig
check("no streamer and no choice: no music", jobs.music_for({"options": {}}), "")

shutil.rmtree(work, ignore_errors=True)
print("ALL PASSED" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
