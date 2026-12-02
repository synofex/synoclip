"""The video editor and dubbing: a project made from an uploaded test video (speech replaced by a made-up word list),
edits checked, silences removed, captions as SRT and burned into exports at two shapes, only the owner can open its
files, plan limits, the admin's settings (the key never comes back), the dubbing price, the charge and the refund,
and out-of-date dubs. ElevenLabs is never contacted: a stand-in answers its calls."""
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-vedit-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", GOOGLE_CLIENT_ID="",
                  GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="", SYNOFEX_CREDITS="", SYNOFEX_ENCODER="cpu",
                  SYNOFEX_ELEVENLABS_KEY="", SYNOFEX_UPLOAD_PART_MB="5", SYNOFEX_MAX_UPLOAD_MB="64")
sys.path.insert(0, ".")
import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from studio import admin as admins  # noqa: E402
from studio import accounts, auth, credits, ctx, db, dub, editor, jobs, plans, posting, render, server, transcribe  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}
KEY = "sk_test_ELEVEN_abcdefghijklmnop9876"


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def near(x, tol=0.25):
    return lambda got: abs(got - x) <= tol


def client():
    return TestClient(server.app, base_url=BASE, follow_redirects=False)


def signup(email):
    c = client()
    r = __import__("_signup").signup(c, {"email": email, "password": "test-pass-123", "name": "Sam"}, ORIGIN)
    assert r.status_code == 200, r.text
    return c, r.json()["user"]["id"]


# everything runs straight away instead of on the worker and the dub's thread; no real waiting
editor._submit = lambda fn: fn()
dub._thread = lambda fn: fn()
dub._sleep = lambda s: None

# ---- a 20 s talking video: talk 0-4, quiet 4-7, talk 7-11, quiet 11-14.5, talk 14.5-20
work = Path(tempfile.mkdtemp(prefix="pc-vedit-v-"))
src = work / "talk.mp4"
tone = "if(lt(t,4)+between(t,7,11)+gte(t,14.5),0.4*sin(2*PI*220*t),0)"
subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=20", "-f", "lavfi",
                "-i", f"aevalsrc='{tone}':s=48000:d=20", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", str(src)], check=True)
SAID = []
for a, b, text in ((0.2, 3.8, "so the thing is that we are going to talk"), (7.2, 10.8, "and this is the part you want to see"),
                   (14.7, 19.7, "then it was over and we had a good time today")):
    ws = text.split()
    step = (b - a) / len(ws)
    SAID += [{"w": w, "s": round(a + i * step, 2), "e": round(a + (i + 1) * step - 0.05, 2)} for i, w in enumerate(ws)]
transcribe.transcribe = lambda audio, on_progress=None, cloud=True: [dict(w) for w in SAID]


def probe(f):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration",
                          "-of", "json", str(f)], capture_output=True, text=True).stdout
    d = json.loads(out)
    v = next(s for s in d["streams"] if s["codec_type"] == "video")
    return v["width"], v["height"], float(d["format"]["duration"]), any(s["codec_type"] == "audio" for s in d["streams"])


def upload(c, purpose="edit"):
    data = src.read_bytes()
    r = c.post("/api/upload/start", json={"name": "my talk.mp4", "size": len(data), "purpose": purpose}, headers=ORIGIN)
    if r.status_code != 200:
        return r
    up = r.json()
    for n in range(up["parts"]):
        c.put(f"/api/upload/{up['id']}/{n}", content=data[n * up["part"]:(n + 1) * up["part"]], headers=ORIGIN)
    return c.post(f"/api/upload/{up['id']}/finish", headers=ORIGIN)


ann, ua = signup("ann@example.com")            # on a paid plan: edits and dubs
fred, uf = signup("fred@example.com")          # on the free plan
bob, ub = signup("bob@example.com")            # someone else entirely
boss, uboss = signup("boss@example.com")
admins.set_admin("boss@example.com", True)
pass  # (everyone has every feature now: no plan to put them on)
g = ann.get("/api/editor").json()
check("the editor list starts empty", g["projects"], [])
check("settings: on, no dubbing until a key is added", (g["settings"]["enabled"], g["settings"]["dubbing"]), (True, False))
check("languages come with their names", {"code": "es", "name": "Spanish"} in g["settings"]["languages"], True)
check("what a credit is worth is never sent", "usd_per_credit" in json.dumps(g), False)

# ---- an upload for the editor
r = upload(ann)
check("an upload for the editor makes a project, not a clip job", (r.status_code, "project" in r.json()), (200, True))
P = r.json()["project"]
pid = P["id"]
check("...fetched and transcribed (speech replaced in this test)", (P["status"], P["width"], P["height"], round(P["duration"])),
      ("ready", 640, 360, 20))
check("...no clip job was made", ann.get("/api/jobs").json(), [])
check("...its title is the file's name", P["title"], "my talk")
check("an unknown upload purpose is refused", ann.post("/api/upload/start", json={"name": "a.mp4", "size": 10, "purpose": "x"},
                                                       headers=ORIGIN).status_code, 400)
check("the language is guessed from the words", P["lang"], "en")

full = ann.get(f"/api/editor/{pid}?words=1").json()
check("the project has everything the page needs", all(k in full for k in ("words", "video", "dubs", "export", "looks_default", "edit", "kept", "out")), True)
check("...words in seconds of the video", full["words"][:2], SAID[:2])
check("...the whole video is kept at first", full["edit"]["segments"], [[0.0, full["duration"]]])
check("...no owner id or server file name", ("user" in full, "file" in full), (False, False))
check("the list shows it", [x["id"] for x in ann.get("/api/editor").json()["projects"]], [pid])

# ---- only its owner can see it or its files
check("someone else cannot open it", bob.get(f"/api/editor/{pid}").status_code, 404)
check("...or its video", bob.get(f"/media/edit/{pid}/source").status_code, 404)
check("...or change it", bob.put(f"/api/editor/{pid}", json={"title": "mine"}, headers=ORIGIN).status_code, 404)
check("signed out: nothing", client().get(f"/media/edit/{pid}/source").status_code, 401)
r = ann.get(f"/media/edit/{pid}/source")
check("the owner gets the video", (r.status_code, r.headers["content-type"]), (200, "video/mp4"))
check("...and the picture", ann.get(f"/media/edit/{pid}/thumb").status_code, 200)
check("other files of the project are never served",
      [ann.get(f"/media/edit/{pid}/{n}").status_code for n in ("project.json", "words.json", "..%2Fproject.json", "dub-es", "source.mp4")],
      [404] * 5)
check("a made-up project id is not found", ann.get("/media/edit/..%2F..%2Fx/source").status_code, 404)

# ---- changing the edit
put = lambda body: ann.put(f"/api/editor/{pid}", json=body, headers=ORIGIN)   # noqa: E731
check("cuts must be a list", put({"edit": {"segments": "all"}}).status_code, 400)
check("almost nothing kept is refused", put({"edit": {"segments": [[0, 0.1]]}}).status_code, 400)
r = put({"edit": {"segments": [[5, 9], [0, 3], [2, 4], [18, 99]]}})
check("cuts are put in order, overlaps joined, kept inside the video", r.json()["edit"]["segments"], [[0.0, 4.0], [5.0, 9.0], [18.0, 20.0]])
check("...and the kept length follows", r.json()["kept"], near(10, 0.05))
check("a silly speed is refused", put({"edit": {"speed": 3}}).status_code, 400)
check("1.25 is one of the editor's speeds", put({"edit": {"speed": 1.25}}).json()["edit"]["speed"], 1.25)
check("an unknown shape is refused", put({"edit": {"crop": {"aspect": "2:1"}}}).status_code, 400)
check("the crop position stays between 0 and 1", put({"edit": {"crop": {"x": 5}}}).json()["edit"]["crop"], {"aspect": "original", "x": 1.0, "y": 0.5})
check("an unknown look is refused", put({"edit": {"captions": {"look": "nope"}}}).status_code, 400)
r = put({"edit": {"captions": {"look": "pill", "pos": 200}}})
check("a look is chosen; the position is kept on screen", (r.json()["edit"]["captions"]["look"], r.json()["edit"]["captions"]["pos"]), ("pill", 95.0))
check("English captions need translating first", put({"edit": {"captions": {"script": "english"}}}).status_code, 409)
check("a dub that does not exist cannot be the sound", put({"edit": {"audio": "dub:es"}}).status_code, 400)
check("bad caption changes are refused", put({"edit": {"captions": {"edits": {"abc": "x"}}}}).status_code, 400)
check("a project needs a name", put({"title": "  "}).status_code, 400)
check("it can be renamed", put({"title": "Podcast <one>"}).json()["title"], "Podcast one")
r = put({"edit": {"captions": {"edits": {f"{SAID[1]['s']:.2f}": "THE", f"{SAID[2]['s']:.2f}": ""}}}})
w = ann.get(f"/api/editor/{pid}?words=1").json()["words"]
check("a retyped word is changed and a removed word is gone", [x["w"] for x in w[:3]], ["so", "THE", "is"])

# ---- finer caption changes: words added, moved, split and joined, line breaks, highlights, emoji, all earlier or later
full = ann.get(f"/api/editor/{pid}?words=1").json()
check("the page gets the words before its changes, to put them on top live", [x["w"] for x in full["base_words"][:3]], ["so", "the", "thing"])
check("...and every kind of caption change, empty at first",
      {k: full["edit"]["captions"][k] for k in ("added", "timing", "breaks", "highlight", "emoji", "offset")},
      {"added": [], "timing": {}, "breaks": {}, "highlight": {}, "emoji": {}, "offset": 0.0})
K = lambda i: f"{SAID[i]['s']:.2f}"            # noqa: E731 - a word's key: where it starts
cap = lambda c: put({"edit": {"captions": c}})   # noqa: E731
check("a word moved more than 5 s is held at 5 s", cap({"timing": {K(3): [9, -9]}}).json()["edit"]["captions"]["timing"][K(3)], [5.0, -5.0])
check("a timing that isn't numbers is refused", cap({"timing": {K(3): "soon"}}).status_code, 400)
check("a line break is new or keep, nothing else", cap({"breaks": {K(3): "maybe"}}).status_code, 400)
check("a highlight is yes or no", cap({"highlight": {K(3): "yes"}}).status_code, 400)
check("an emoji with letters is refused", cap({"emoji": {K(3): "fire🔥"}}).status_code, 400)
check("an added word needs to be a list of words", cap({"added": {"w": "x"}}).status_code, 400)
check("no more than 1000 added words", cap({"added": [{"w": "x", "s": 1, "e": 1.2}] * 1001}).status_code, 400)
check("all the captions move at most a second", cap({"offset": -7}).json()["edit"]["captions"]["offset"], -1.0)
r = cap({"edits": {K(1): "THE", K(2): "", K(4): "th"},                    # "that" split into "th" + "at"
         "added": [{"id": "ad1", "w": "at <b>", "s": SAID[4]["s"] + 0.15, "e": SAID[4]["e"], "hl": True, "emoji": "🔥"},
                   {"w": "   ", "s": 1, "e": 2}],                       # an added word left empty is dropped
         "timing": {K(4): [0, -0.15], K(5): 0.1},                        # "we" a tenth of a second later
         "breaks": {K(5): "new"}, "highlight": {K(0): True}, "emoji": {K(0): "😂"}, "offset": 0.25})
c = r.json()["edit"]["captions"]
check("the changes are kept, cleaned", (r.status_code, [(a["id"], a["w"], a["hl"], a["emoji"]) for a in c["added"]], c["timing"][K(5)]),
      (200, [("ad1", "at b", True, "🔥")], [0.1, 0.1]))
p = editor.load(ua, pid)
cw = editor.caption_words(p)
check("caption words: the added word sits after the split one, in time order",
      [x["w"] for x in cw[:6]], ["so", "THE", "is", "th", "at b", "we"])
th = next(x for x in cw if x["w"] == "th")
check("...the split word ends where the added one starts (they share its time)", (th["e"], cw[4]["s"]), (round(SAID[4]["e"] - 0.15, 3), round(SAID[4]["s"] + 0.15, 3)))
we = next(x for x in cw if x["w"] == "we")
check("...a moved word is moved", (we["s"], we["e"]), (round(SAID[5]["s"] + 0.1, 3), round(SAID[5]["e"] + 0.1, 3)))
check("...marked words carry their marks", (cw[0].get("hl"), cw[0].get("emoji"), we.get("br"), cw[4].get("hl")), (True, "😂", "new", True))
fw = editor.final_words(p)
check("all captions 0.25 s later on the finished video", fw[0]["s"], round(editor.timeline(p).at(SAID[0]["s"]) + 0.25, 3))
ass = editor.captions_ass(p)
strong = render.STYLES["pill"]["strong"]
check("the export: a highlighted word in the keyword colour", bool(re.search(r"\\c&H" + strong + r"&[^\n]*\}so 😂", ass)), True)
check("...the emoji after its word", "at b 🔥" in ass, True)
we_shown = [round(int(m[0]) * 60 + float(m[1]), 2) for m in re.findall(r"Dialogue: \d,0:(\d+):([\d.]+),[^\n]*\}we\n", ass)]
we_at = round(editor.timeline(p).at(we["s"]) + 0.25 - render.CAPTION_LEAD, 2)
check("...a forced line break: \"we\" starts a new caption line, never shown early with the line before",
      (bool(we_shown), min(we_shown or [0]) >= we_at - 0.02), (True, True))
groups = render._groups([{"w": w, "s": i, "e": i + 0.9, **({"br": "keep"} if i in (3, 4) else {})} for i, w in enumerate("a b c d e f".split())], 3)
check("a word kept on the line before stays there", [[x["w"] for x in g] for g in groups], [["a", "b", "c", "d", "e"], ["f"]])
groups = render._groups([{"w": w, "s": i, "e": i + 0.9} for i, w in enumerate("a b c d".split())], 3)
check("...without marks, the look's own rule as before", [[x["w"] for x in g] for g in groups], [["a", "b", "c"], ["d"]])
srt = editor.srt_text(fw)
check("the SRT keeps the emoji, and the forced line break starts a cue", ("so 😂" in srt, any(c.splitlines()[2].startswith("we") for c in srt.strip().split("\n\n") if "-->" in c)), (True, True))
check("an emoji alone is fine", cap({"emoji": {K(0): "👍🏽"}}).status_code, 200)
r = cap({"edits": {K(1): "THE", K(2): ""}, "added": [], "timing": {}, "breaks": {}, "highlight": {}, "emoji": {}, "offset": 0})
check("every change can be taken off again: exactly as before", editor.caption_words(editor.load(ua, pid))[:3],
      [dict(SAID[0]), dict(SAID[1], w="THE"), dict(SAID[3])])

# ---- silences: the two quiet stretches go, on top of the person's own cut at 18 s
put({"edit": {"segments": [[0, 18]], "speed": 1.0, "captions": {"edits": {}, "pos": 78}}})
r = ann.post(f"/api/editor/{pid}/silences", json={}, headers=ORIGIN)
segs = r.json()["edit"]["segments"]
check("removing silences cuts both pauses", (r.status_code, len(segs)), (200, 3))
check("...about 6 seconds of quiet went", r.json()["removed_sec"], lambda x: 5.0 <= x <= 7.0)
check("...the person's own cut at 18 s stays", segs[-1][1], lambda x: x <= 18.0)
check("...words are never cut", all(any(a <= w["s"] and w["e"] <= b for a, b in segs) for w in SAID if w["e"] <= 18), True)
kept = r.json()["kept"]

# ---- SRT on the edited clock
r = ann.post(f"/api/editor/{pid}/export", json={"what": "srt"}, headers=ORIGIN)
srt = r.text
check("the SRT is a download", (r.status_code, "attachment" in r.headers.get("content-disposition", "")), (200, True))
cues = [c for c in srt.strip().split("\n\n") if "-->" in c]
check("...in cues of at most 7 words", (len(cues) >= 4, max(len(c.splitlines()[2].split()) for c in cues)), lambda g: g[0] and g[1] <= 7)
tl = editor.timeline(editor.load(ua, pid))
t_and = next(w["s"] for w in editor.final_words(editor.load(ua, pid)) if w["w"] == "and")
check("...\"and\" (said at 7.2 s) moved earlier by the cut before it", t_and, lambda t: abs(t - tl.at(7.2)) < 0.02 and t < 6.0)
last = re.findall(r"--> (\d+):(\d+):(\d+),(\d+)", srt)[-1]
check("...the last cue ends inside the edited video", int(last[1]) * 60 + int(last[2]) + int(last[3]) / 1000,
      lambda t: 10 < t <= tl.dur + 0.01)

# ---- export: 9:16 at 1.25x, captions burned in on the edited clock
put({"edit": {"crop": {"aspect": "9:16", "x": 0.5}, "speed": 1.25}})
p = editor.load(ua, pid)
ass = editor.captions_ass(p)
check("the export's captions are on a 1080-wide frame of the export's shape", re.search(r"PlayResX: (\d+)\nPlayResY: (\d+)", ass).groups(),
      ("1080", str(round(1080 * 718 / 404))))
said_at = [round(int(x[0]) * 60 + float(x[1]), 2) for x in re.findall(r"Dialogue: 2,0:(\d+):([\d.]+),[^\n]*?\}AND\b", ass, re.I)]
check("...\"and\" shows when it is said in the edited, faster video", said_at[:1], lambda g: g and abs(g[0] - (editor.timeline(p).at(7.2) - render.CAPTION_LEAD)) < 0.05)


def cap_x(a):                                  # where the first spoken caption word sits across the frame
    m = re.search(r"Dialogue: 2,[^\n]*?\\pos\((\d+),", a)
    return int(m.group(1)) if m else None


def cap_size(a):
    m = re.search(r"Dialogue: 2,[^\n]*?\\fs(\d+)", a)
    return int(m.group(1)) if m else None


mid_x, mid_size = cap_x(ass), cap_size(ass)
r = put({"edit": {"captions": {"x": 20, "size": 150}}})
check("the person can make captions bigger and move them sideways", (r.json()["edit"]["captions"]["x"], r.json()["edit"]["captions"]["size"]), (20, 150))
moved = editor.captions_ass(editor.load(ua, pid))
check("...the export puts them further left", cap_x(moved) < mid_x, True)
check("...and bigger", cap_size(moved) > mid_size, True)
check("size and place stay within limits", (lambda c: (c["x"], c["size"]))(put({"edit": {"captions": {"x": 500, "size": 9}}}).json()["edit"]["captions"]), (95, 50))
check("the ready-made look itself is never changed", render.STYLES[editor.load(ua, pid)["edit"]["captions"]["look"]]["size"],
      lambda v: v == render.PREMIUM.get(editor.load(ua, pid)["edit"]["captions"]["look"], render.STYLES[editor.load(ua, pid)["edit"]["captions"]["look"]])["size"])
put({"edit": {"captions": {"x": 50, "size": 100}}})
check("back in the middle at normal size: exactly as before", editor.captions_ass(editor.load(ua, pid)), ass)
r = ann.post(f"/api/editor/{pid}/export", json={"what": "mp4"}, headers=ORIGIN)
ex = ann.get(f"/api/editor/{pid}").json()["export"]
check("the export finishes", (r.status_code, ex["status"], ex["url"]), (200, "ready", f"/media/edit/{pid}/export"))
f = editor.folder(ua, pid) / editor.load(ua, pid)["export"]["file"]
w_, h_, d_, has_audio = probe(f)
check("9:16 from a small source: no more than twice its pixels, the right shape", (w_, h_), (404, 718))
check("...as long as the kept parts at 1.25x", d_, near(kept / 1.25, 0.2))
check("...with sound", has_audio, True)
put({"edit": {"crop": {"aspect": "original"}, "speed": 1.0}})
ann.post(f"/api/editor/{pid}/export", json={"what": "mp4"}, headers=ORIGIN)
p = editor.load(ua, pid)
w_, h_, d_, _a = probe(editor.folder(ua, pid) / p["export"]["file"])
check("original: the source's own size and the kept length", (w_, h_, round(d_, 1)), lambda g: g[:2] == (640, 360) and abs(g[2] - kept) < 0.2)
check("...the older export file is removed", sorted(x.name for x in editor.folder(ua, pid).glob("export-*.mp4")), ["export-2.mp4"])
r = ann.get(f"/media/edit/{pid}/export?download=1")
check("the export downloads for its owner", (r.status_code, "attachment" in r.headers.get("content-disposition", "")), (200, True))
check("...nobody else", bob.get(f"/media/edit/{pid}/export").status_code, 404)

# Publish the rebuilt MP4 to the existing queue, with a stable copy for the worker.
publish_url = f"/api/editor/{pid}/publish"
save_clip_url = f"/api/editor/{pid}/save-clip"
ex = ann.get(f"/api/editor/{pid}/status").json()["export"]
target = {"id": "test-account", "name": "Test channel", "platform": "youtube"}
request = {"export_at": ex["t"], "accounts": [target["id"]]}
check("the current MP4 can be published", ex["publish_ready"], True)
check("a different user cannot publish this project", bob.post(publish_url, json=request, headers=ORIGIN).status_code, 404)
check("a different user cannot save a Library clip", bob.post(save_clip_url, json=request, headers=ORIGIN).status_code, 404)
with patch.object(accounts, "get", side_effect=lambda aid: target if aid == target["id"] else None):
    check("a disconnected account is refused", ann.post(publish_url, json={**request, "accounts": ["missing"]}, headers=ORIGIN).status_code, 400)
    out = ann.post(publish_url, json=request, headers=ORIGIN)
    check("publishing queues one post", (out.status_code, out.json().get("queued")), (200, 1))
    check("repeating publish does not queue another post", ann.post(publish_url, json=request, headers=ORIGIN).status_code, 409)
    with ctx.as_user(ua):
        post = next(p for p in posting._mine() if p["account"] == target["id"])
        posted_job = jobs.get(post["job"])
    published_file = Path(posted_job["dir"]) / "clips" / "v1.mp4"
    check("the queued video contains the exact finished export", published_file.read_bytes() == r.content, True)
    saved = ann.post(save_clip_url, json={"export_at": ex["t"]}, headers=ORIGIN)
    check("saving to the Library reuses the exact same edited clip", (saved.status_code, saved.json()), (200, {"job": post["job"], "clip": "v1"}))
    check("the saved clip is included in the Library data", next(
        j.get("editor_library") for j in ann.get("/api/sync").json()["jobs"] if j["id"] == post["job"]), True)
    check("retrying save returns the same clip", ann.post(save_clip_url, json=request, headers=ORIGIN).json(), saved.json())
    with ctx.as_user(ua):
        check("saving does not enqueue an extra upload", sum(p["job"] == post["job"] for p in posting._mine()), 1)
    ann.put(f"/api/editor/{pid}", json={"edit": {"speed": 1.5}}, headers=ORIGIN)
    check("publishing refuses an export after another edit", ann.post(publish_url, json=request, headers=ORIGIN).status_code, 409)
    check("saving refuses an export after another edit", ann.post(save_clip_url, json=request, headers=ORIGIN).status_code, 409)
    ann.put(f"/api/editor/{pid}", json={"edit": {"speed": p["edit"]["speed"]}}, headers=ORIGIN)
    check("queued media still contains the original bytes", published_file.read_bytes() == r.content, True)

# The speaker crop works in the preview and the exact same source-clock path reaches FFmpeg.
ann.put(f"/api/editor/{pid}", json={"edit": {"crop": {"aspect": "9:16", "follow": True}}}, headers=ORIGIN)
from studio import facetrack  # noqa: E402
track = {"keys": [[0, 0.1], [4, 0.8], [8, 0.6]]}
with patch.object(facetrack, "ensure_model", return_value=True), patch.object(facetrack, "plan", return_value=track):
    r_track = ann.get(f"/api/editor/{pid}/speaker-track?at=3")
    check("the project returns source-clock speaker positions", (r_track.status_code, r_track.json()), (200, track))
    check("other users cannot read that camera path", bob.get(f"/api/editor/{pid}/speaker-track").status_code, 404)
    ann.post(f"/api/editor/{pid}/export", json={"what": "mp4"}, headers=ORIGIN)
    tracking_export = ann.get(f"/api/editor/{pid}/status").json()["export"]
    check("the moving crop exports successfully", (tracking_export["status"], tracking_export["error"]), ("ready", None))
ann.put(f"/api/editor/{pid}", json={"edit": {"crop": {**p["edit"]["crop"], "follow": False}}}, headers=ORIGIN)

# ---- splits: parts that only touch stay apart (a split), so a split made on the page survives a reload
r = put({"edit": {"segments": [[0, 2], [2, 10], [12, 18]]}})
check("a split is kept as two parts that touch", r.json()["edit"]["segments"], [[0.0, 2.0], [2.0, 10.0], [12.0, 18.0]])
check("...and comes back the same", ann.get(f"/api/editor/{pid}").json()["edit"]["segments"], [[0.0, 2.0], [2.0, 10.0], [12.0, 18.0]])
r = ann.post(f"/api/editor/{pid}/silences", json={}, headers=ORIGIN)
check("removing silences keeps the split at 2 s", any(abs(b - 2.0) < 0.01 for a, b in r.json()["edit"]["segments"]), True)
want_segs = r.json()["edit"]["segments"]

# ---- an older project with no measured sound: measured once in the background, then the same result
lv = editor.folder(ua, pid) / "levels.npy"
old_levels = editor.np.load(lv).astype("float32")
lv.unlink()
put({"edit": {"segments": [[0.0, 2.0], [2.0, 10.0], [12.0, 18.0]]}})
later = []
editor._background = lambda fn: later.append(fn)          # held back, to see the page's answer while it measures
r = ann.post(f"/api/editor/{pid}/silences", json={}, headers=ORIGIN)
check("no measured sound: answered at once, measuring in the background", (r.status_code, r.json()["measuring"]), (202, True))
check("...the page can ask how far it has got", ann.get(f"/api/editor/{pid}/silences").json()["measuring"], True)
check("...asking again does not start a second measuring", (ann.post(f"/api/editor/{pid}/silences", json={}, headers=ORIGIN).status_code, len(later)), (202, 1))
later[0]()
check("...when it is done it says so", ann.get(f"/api/editor/{pid}/silences").json(), {"measuring": False, "progress": 1.0, "error": None})
check("...measured in one pass, the same numbers as before", (lambda n, m: abs(len(n) - len(old_levels)) <= 3 and float(editor.np.median(abs(n[:m] - old_levels[:m]))) < 0.6)(editor.np.load(lv).astype("float32"), min(len(old_levels), len(editor.np.load(lv))) - 2), True)
r = ann.post(f"/api/editor/{pid}/silences", json={}, headers=ORIGIN)
check("...then silences are removed as before", (r.status_code, r.json()["edit"]["segments"]), (200, want_segs))
lv.unlink()
editor._background = lambda fn: fn()                      # a short video: measured straight away
r = ann.post(f"/api/editor/{pid}/silences", json={}, headers=ORIGIN)
check("...or straight away when measuring is quick", (r.status_code, r.json()["edit"]["segments"]), (200, want_segs))
real_measure = editor.measure_levels
lv.unlink()


def no_sound(*a, **k):
    raise RuntimeError("the sound could not be read")


editor.measure_levels = no_sound
r = ann.post(f"/api/editor/{pid}/silences", json={}, headers=ORIGIN)
check("a measuring that fails is said plainly (the page then resets its buttons)", (r.status_code, "Measuring the sound didn't work" in r.text), (502, True))
editor.measure_levels = real_measure
check("...and the next try starts again and works", ann.post(f"/api/editor/{pid}/silences", json={}, headers=ORIGIN).status_code, 200)

# ---- an older project, made before the newer tools: opened with "nothing changed", exported as before
f = editor.folder(ua, pid) / "project.json"
raw = json.loads(f.read_text(encoding="utf-8"))
for k in ("picture", "fade", "sound", "texts", "logo", "music"):
    raw["edit"].pop(k, None)
raw["edit"]["segments"] = [[0.0, 4.0], [7.0, 11.0]]
f.write_text(json.dumps(raw), encoding="utf-8")
old = ann.get(f"/api/editor/{pid}").json()
check("an older project gets the new settings as 'nothing changed'",
      (old["edit"]["picture"]["rotate"], old["edit"]["sound"]["volume"], old["edit"]["texts"], old["edit"]["logo"]["on"], old["assets"]),
      (0, 100, [], False, {"logo": None, "music": None}))
p_old = editor.load(ua, pid)
check("...its captions file is exactly what it was", editor.captions_ass(p_old), editor.captions_ass({**p_old, "edit": {k: v for k, v in p_old["edit"].items() if k not in ("texts",)}}))
check("...no picture or sound steps are added", (editor.picture_steps(p_old), editor.sound_steps(p_old, 8.0)), (("", ""), ([], [])))
ann.post(f"/api/editor/{pid}/export", json={"what": "mp4"}, headers=ORIGIN)
w_, h_, d_, a_ = probe(editor.folder(ua, pid) / editor.load(ua, pid)["export"]["file"])
check("...and exports as before: its own size, the kept length, with sound", (w_, h_, round(d_), a_), (640, 360, 8, True))

# ---- the newer settings are checked
check("a turn that isn't 90, 180 or 270 is refused", put({"edit": {"picture": {"rotate": 45}}}).status_code, 400)
check("a mirror setting must be yes or no", put({"edit": {"picture": {"flip": "yes"}}}).status_code, 400)
r = put({"edit": {"picture": {"brightness": 500, "contrast": -500}}})
check("brightness and contrast stay between -100 and 100", (r.json()["edit"]["picture"]["brightness"], r.json()["edit"]["picture"]["contrast"]), (100, -100))
r = put({"edit": {"sound": {"volume": 900, "fade_in": 60}, "fade": {"out": -3}}})
check("volume stops at 200%, fades at 5 s and at 0", (r.json()["edit"]["sound"]["volume"], r.json()["edit"]["sound"]["fade_in"], r.json()["edit"]["fade"]["out"]), (200, 5.0, 0.0))
check("cleaning up the sound must be yes or no", put({"edit": {"sound": {"clean": 1}}}).status_code, 400)
TXT = {"text": "Big {\\b1}news", "s": 1, "e": 3.5, "x": 50, "y": 20, "size": 110, "color": "#ffcc00", "font": "Anton", "style": "box"}
check("texts must be a list", put({"edit": {"texts": {"a": 1}}}).status_code, 400)
check("a text with no words is refused", put({"edit": {"texts": [{**TXT, "text": "  "}]}}).status_code, 400)
check("a bad text colour is refused", put({"edit": {"texts": [{**TXT, "color": "red"}]}}).status_code, 400)
check("an unknown font is refused", put({"edit": {"texts": [{**TXT, "font": "Comic Sans"}]}}).status_code, 400)
check("a text that ends before it starts is refused", put({"edit": {"texts": [{**TXT, "s": 3, "e": 3.05}]}}).status_code, 400)
check("no more than 40 texts", put({"edit": {"texts": [TXT] * 41}}).status_code, 400)
r = put({"edit": {"texts": [TXT, {**TXT, "id": "BAD id", "x": 400, "size": 5}]}})
tx = r.json()["edit"]["texts"]
check("texts are cleaned: no caption codes, an id, places and sizes kept in range",
      (tx[0]["text"], bool(tx[0]["id"]), tx[0]["color"], tx[1]["x"], tx[1]["size"], tx[0]["id"] != tx[1]["id"]), ("Big b1 news", True, "#FFCC00", 100.0, 24, True))
check("the logo can't be switched on before a picture is added", put({"edit": {"logo": {"on": True}}}).status_code, 409)
check("the music can't be switched on before a file is added", put({"edit": {"music": {"on": True}}}).status_code, 409)
check("a corner must be one of the four", put({"edit": {"logo": {"corner": "middle"}}}).status_code, 400)
check("music settings can't rename the file", put({"edit": {"music": {"name": "x", "volume": 50}}}).json()["edit"]["music"]["name"], "")

# ---- the logo and the music
logo_png = work / "logo.png"
from PIL import Image  # noqa: E402
Image.new("RGBA", (200, 100), (255, 220, 0, 255)).save(logo_png)
up = lambda kind, data, ctype, who=ann, extra=None: who.post(f"/api/editor/{pid}/{kind}", content=data,   # noqa: E731
                                                              headers={**ORIGIN, "Content-Type": ctype, **(extra or {})})
check("a file that isn't a picture is refused as a logo", up("logo", b"not a picture", "image/png").status_code, 400)
check("someone else cannot add a logo", up("logo", logo_png.read_bytes(), "image/png", bob).status_code, 404)
r = up("logo", logo_png.read_bytes(), "image/png")
check("a logo is added and switched on", (r.status_code, r.json()["edit"]["logo"]["on"], bool(r.json()["assets"]["logo"])), (200, True, True))
check("...the owner can see it, nobody else", (ann.get(f"/media/edit/{pid}/logo").status_code, bob.get(f"/media/edit/{pid}/logo").status_code), (200, 404))
song = work / "song.wav"
subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=f=330:d=6", str(song)], check=True)
check("a file with no sound is refused as music", up("music", logo_png.read_bytes(), "audio/mpeg").status_code, 400)
r = up("music", song.read_bytes(), "audio/wav", extra={"X-File-Name": "my%20song.wav"})
check("music is added, switched on and named after its file", (r.status_code, r.json()["edit"]["music"]["on"], r.json()["edit"]["music"]["name"], bool(r.json()["assets"]["music"])),
      (200, True, "my song", True))
check("...it is kept as an mp3 the page can play", ann.get(f"/media/edit/{pid}/music").headers["content-type"], "audio/mpeg")

# ---- an export with all of it, still in one pass: turned, mirrored, coloured, faded, louder, cleaned up, with text,
#      a logo and music that dips under speech
put({"edit": {"segments": [[0.0, 4.0], [7.0, 11.0]], "crop": {"aspect": "original"}, "speed": 1.0,
              "picture": {"rotate": 90, "flip": True, "brightness": 20, "contrast": 10, "saturation": -20},
              "fade": {"in": 0.5, "out": 1.0}, "sound": {"volume": 150, "clean": True, "fade_in": 0.5, "fade_out": 1.0},
              "texts": [{**TXT, "text": "Hello there", "s": 0.5, "e": 3.0}], "logo": {"corner": "tl", "size": 20, "opacity": 90},
              "music": {"volume": 30, "duck": True}}})
p = editor.load(ua, pid)
check("a quarter turn swaps the export's width and height", editor.out_size(p)[0], (360, 640))
ass = editor.captions_ass(p)
check("the text is in the captions file, centred where it was put, in its colour",
      bool(re.search(r"Dialogue: 5,0:00:00\.50,0:00:03\.00,TxtBox,[^\n]*\\pos\(540,\d+\)[^\n]*\\fnAnton[^\n]*\\c&H00CCFF&[^\n]*\}Hello there", ass)), True)
check("...with the captions still there", "Dialogue: 2," in ass, True)
turn, eq = editor.picture_steps(p)
check("the picture steps: turned, mirrored, coloured", (turn, eq.startswith("eq=brightness=0.050:contrast=1.050:saturation=0.800")), ("transpose=1,hflip", True))
r = ann.post(f"/api/editor/{pid}/export", json={"what": "mp4"}, headers=ORIGIN)
ex = ann.get(f"/api/editor/{pid}").json()["export"]
check("the export with every tool finishes", (r.status_code, ex["status"], ex["error"]), (200, "ready", None))
fx = editor.folder(ua, pid) / editor.load(ua, pid)["export"]["file"]
w_, h_, d_, a_ = probe(fx)
check("...turned upright: 360 x 640, the kept 8 seconds, with sound", (w_, h_, round(d_, 1), a_), (360, 640, 8.0, True))


def frame_rgb(f, t, crop):
    return subprocess.run(["ffmpeg", "-v", "error", "-ss", str(t), "-i", str(f), "-frames:v", "1", "-vf", crop, "-f", "rawvideo",
                           "-pix_fmt", "rgb24", "-"], capture_output=True).stdout


px = frame_rgb(fx, 4, "crop=60:30:14:14")
check("...the logo is in the top left corner", sum(1 for i in range(0, len(px), 3) if px[i] > 150 and px[i + 1] > 130 and px[i + 2] < 90) > 500, True)
px = frame_rgb(fx, 0.02, "scale=32:32")
check("...it starts from black", max(px) < 40, True)
loud = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(fx), "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True).stderr
check("...the sound is there and never clips", float(re.search(r"max_volume: (-?[\d.]+) dB", loud).group(1)), lambda v: -20 < v <= 0.0)
check("the page's summary of the export lists the extras", editor.public(editor.load(ua, pid))["assets"]["logo"] is not None, True)

# ---- taking the logo and music off
r = ann.delete(f"/api/editor/{pid}/logo", headers=ORIGIN)
check("the logo can be removed: off, and its file gone", (r.json()["edit"]["logo"]["on"], r.json()["assets"]["logo"], (editor.folder(ua, pid) / "logo.png").exists()),
      (False, None, False))
r = ann.delete(f"/api/editor/{pid}/music", headers=ORIGIN)
check("the music too", (r.json()["edit"]["music"]["on"], r.json()["edit"]["music"]["name"], r.json()["assets"]["music"]), (False, "", None))
check("only the logo or the music can be removed that way", ann.delete(f"/api/editor/{pid}/source", headers=ORIGIN).status_code, 404)
put({"edit": {"picture": {"rotate": 0, "flip": False, "brightness": 0, "contrast": 0, "saturation": 0}, "fade": {"in": 0, "out": 0},
              "sound": {"volume": 100, "clean": False, "fade_in": 0, "fade_out": 0}, "texts": []}})
check("everything back to 'nothing changed': no extra steps", (editor.picture_steps(editor.load(ua, pid)), editor.sound_steps(editor.load(ua, pid), 8.0)),
      (("", ""), ([], [])))

# ---- the admin's settings
check("the settings are only for the owner", fred.get("/api/setup/editor").status_code, 404)
v = boss.get("/api/setup/editor").json()
check("defaults: 0.50 a minute, 10% extra, no key", (v["settings"]["usd_per_min"], v["settings"]["extra"], v["settings"]["key_set"]), (0.5, 0.1, False))
check("a bad price is refused", boss.put("/api/setup/editor", json={"usd_per_min": -1}, headers=ORIGIN).status_code, 400)
check("a bad key is refused", boss.put("/api/setup/editor", json={"api_key": "x y"}, headers=ORIGIN).status_code, 400)
r = boss.put("/api/setup/editor", json={"api_key": KEY, "dubbing": True}, headers=ORIGIN)
check("the key is saved and only its end is shown", (r.json()["settings"]["key_set"], r.json()["settings"]["key_hint"]), (True, KEY[-4:]))
check("...the key itself never comes back", KEY in r.text or KEY in boss.get("/api/setup/editor").text, False)
check("...nor reaches a person's page", KEY in ann.get("/api/editor").text, False)
check("...it is kept in data/editor.json", json.loads(dub._file().read_text(encoding="utf-8"))["api_key"], KEY)
if os.name != "nt":
    check("...which only the server can read", oct(dub._file().stat().st_mode & 0o777), "0o600")
log = __import__("studio.admin", fromlist=["x"]).audit()["items"]
check("the change is in the admin log, without the key", (log[0]["action"], KEY in json.dumps(log)), ("editor:settings", False))

CALLS = []
SCRIPT = {}


class Resp:
    def __init__(self, code=200, body=None, content=b""):
        self.status_code, self._body = code, body
        self.content = content or (json.dumps(body).encode() if body is not None else b"")
        self.text = self.content.decode("utf-8", "replace")

    def json(self):
        return self._body if self._body is not None else json.loads(self.text)


def fake(method, url, headers=None, timeout=None, files=None, data=None, params=None):
    assert timeout, "every call has a time limit"
    path = url.replace(dub.API, "")
    CALLS.append((method, path, dict(headers or {}), dict(data or {}), bool(files), dict(params or {})))
    for (m, prefix), answer in SCRIPT.items():
        if m == method and path.startswith(prefix):
            return answer(path) if callable(answer) else answer
    return Resp(404, {"detail": "nothing here"})


real_request = httpx.request
httpx.request = fake
SCRIPT[("GET", "/user/subscription")] = Resp(200, {"tier": "creator", "character_count": 10, "character_limit": 100})
r = boss.post("/api/setup/editor/test", headers=ORIGIN)
check("the key test asks ElevenLabs for the subscription", (r.json(), CALLS[-1][1], CALLS[-1][2]["xi-api-key"]),
      ({"ok": True, "plan": "creator", "characters_left": 90}, "/user/subscription", KEY))
SCRIPT[("GET", "/user/subscription")] = Resp(401, {"detail": {"message": "invalid key " + KEY}})
r = boss.post("/api/setup/editor/test", headers=ORIGIN)
check("a refused key is said plainly, never shown", (r.status_code, "refused the key" in r.text, KEY in r.text), (502, True, False))
r = boss.delete("/api/setup/editor/key", headers=ORIGIN)
check("the key can be removed", (r.json()["settings"]["key_set"], ann.get("/api/editor").json()["settings"]["dubbing"]), (False, False))
boss.put("/api/setup/editor", json={"api_key": KEY}, headers=ORIGIN)
check("with a key, a paid plan may dub", ann.get("/api/editor").json()["settings"]["can_dub"], True)

# ---- the price
credits.save_settings({"enabled": True, "usd_per_credit": 0.01, "markup": 2.0, "admins_free": True})
credits._apply(ua, -credits.balance(ua), "deduct", purpose="Taken by an admin")    # the welcome credits gone
p = editor.load(ua, pid)
secs = math.ceil(editor.timeline(p).dur)
want = math.ceil(secs / 60 * 0.5 * 1.10 / 0.01 * 1000) / 1000
q = ann.get(f"/api/editor/{pid}/dub/quote?lang=es").json()
r = ann.post(f"/api/editor/{pid}/dub", json={"lang": "es"}, headers=ORIGIN)
check("an unlisted language is refused", ann.post(f"/api/editor/{pid}/dub", json={"lang": "xx"}, headers=ORIGIN).status_code, 400)
credits._apply(ua, 100_000, "grant", purpose="Added by an admin")

# ---- a dub that works
mp3 = work / "dub.mp3"
subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"sine=f=330:d={editor.timeline(p).dur:.2f}", "-c:a",
                "libmp3lame", "-b:a", "64k", str(mp3)], check=True)
SRT_ES = "1\n00:00:00,500 --> 00:00:02,000\nHola amigos\n\n2\n00:00:03,000 --> 00:00:04,500\n<i>Esto es</i> genial\n"
polls = iter(["dubbing", "dubbed"])
SCRIPT.clear()
SCRIPT[("POST", "/dubbing")] = Resp(200, {"dubbing_id": "dub123", "expected_duration_sec": 10})
SCRIPT[("GET", "/dubbing/dub123/audio/es")] = Resp(200, content=mp3.read_bytes())
SCRIPT[("GET", "/dubbing/dub123/transcript/es")] = Resp(200, content=SRT_ES.encode())
SCRIPT[("GET", "/dubbing/dub123")] = lambda path: Resp(200, {"status": next(polls)})
SCRIPT[("DELETE", "/dubbing/dub123")] = Resp(200, {})
CALLS.clear()
before = credits.balance(ua)
r = ann.post(f"/api/editor/{pid}/dub", json={"lang": "es"}, headers=ORIGIN)
d = ann.get(f"/api/editor/{pid}").json()["dubs"]["es"]
check("the dub is made", (r.status_code, d["status"], d["stale"], d["audio"]), (200, "ready", False, f"/media/edit/{pid}/dub-es"))
check("...marked as a premium dub", d["kind"], "premium")
start = next(c for c in CALLS if c[0] == "POST")
# No AI here, so no translation of our own: ElevenLabs translates (automatic), told the language that was spoken
check("ElevenLabs is asked the documented way", (start[1], start[2]["xi-api-key"], start[3], start[4]),
      ("/dubbing", KEY, {"target_lang": "es", "source_lang": "en", "num_speakers": "0", "watermark": "false",
                         "drop_background_audio": "false", "disable_voice_cloning": "false", "highest_resolution": "true"}, True))
check("...and the dub records the automatic way", editor.load(ua, pid)["dubs"]["es"].get("mode"), "automatic")
check("...asked until it was done, then the sound, captions as SRT, and tidied away",
      [c[:2] for c in CALLS[1:]], [("GET", "/dubbing/dub123"), ("GET", "/dubbing/dub123"), ("GET", "/dubbing/dub123/audio/es"),
                                   ("GET", "/dubbing/dub123/transcript/es"), ("DELETE", "/dubbing/dub123")])
check("...the captions as SRT", next(c[5] for c in CALLS if c[1].startswith("/dubbing/dub123/transcript")), {"format_type": "srt"})
check("the dub's sound is served to its owner", (ann.get(f"/media/edit/{pid}/dub-es").status_code, bob.get(f"/media/edit/{pid}/dub-es").status_code), (200, 404))
check("an SRT cue's words are spread over its time", dub.srt_words(SRT_ES)[:2],
      [{"w": "Hola", "s": 0.5, "e": 1.25}, {"w": "amigos", "s": 1.25, "e": 2.0}])
check("...without the formatting tags", [w["w"] for w in dub.srt_words(SRT_ES)[2:]], ["Esto", "es", "genial"])
r = put({"edit": {"audio": "dub:es"}})
full = ann.get(f"/api/editor/{pid}?words=1").json()
check("the dub can be the sound; its captions come with it", (r.status_code, full["dub_words"][0]["w"]), (200, "Hola"))
check("the SRT then has the dub's words", "Hola amigos" in ann.post(f"/api/editor/{pid}/export", json={"what": "srt"}, headers=ORIGIN).text, True)
ann.post(f"/api/editor/{pid}/export", json={"what": "mp4"}, headers=ORIGIN)
p = editor.load(ua, pid)
w_, h_, d_, a_ = probe(editor.folder(ua, pid) / p["export"]["file"])
check("an export with the dub as its sound", (p["export"]["status"], a_, abs(d_ - editor.timeline(p).dur) < 0.25), ("ready", True, True))

# ---- out of date: cut more after dubbing
segs = p["edit"]["segments"]
put({"edit": {"segments": [segs[0], *segs[1:-1], [segs[-1][0], segs[-1][1] - 1.0]]}})
d = ann.get(f"/api/editor/{pid}").json()["dubs"]["es"]
check("cutting after dubbing makes the dub out of date", d["stale"], True)
check("...exporting with it is refused", ann.post(f"/api/editor/{pid}/export", json={"what": "mp4"}, headers=ORIGIN).status_code, 409)
check("...so is its SRT", ann.post(f"/api/editor/{pid}/export", json={"what": "srt"}, headers=ORIGIN).status_code, 409)
check("speed counts too", dub.is_stale({"status": "ready", "segments_sig": dub.segments_sig([[0, 5]], 1.0)}, [[0, 5]], 1.1), True)
put({"edit": {"audio": "original"}})
check("with the original sound it exports again", ann.post(f"/api/editor/{pid}/export", json={"what": "srt"}, headers=ORIGIN).status_code, 200)

# ---- a dub that fails says why
SCRIPT.clear()
SCRIPT[("POST", "/dubbing")] = Resp(200, {"dubbing_id": "dub999"})
SCRIPT[("GET", "/dubbing/dub999")] = Resp(200, {"status": "failed", "error": "no speech found"})
SCRIPT[("DELETE", "/dubbing/dub999")] = Resp(200, {})
before = credits.balance(ua)
r = ann.post(f"/api/editor/{pid}/dub", json={"lang": "fr"}, headers=ORIGIN)
d = ann.get(f"/api/editor/{pid}").json()["dubs"]["fr"]
check("a failed dub says why", (r.status_code, d["status"], "no speech found" in (d["error"] or "")), (200, "error", True))
SCRIPT.clear()
SCRIPT[("POST", "/dubbing")] = Resp(401, {"detail": {"message": "bad key " + KEY}})
before = credits.balance(ua)
ann.post(f"/api/editor/{pid}/dub", json={"lang": "de"}, headers=ORIGIN)
d = ann.get(f"/api/editor/{pid}").json()["dubs"]["de"]
check("a refused key at the start: plain words, no key shown",
      (credits.balance(ua) == before, d["status"], "refused the key" in d["error"], KEY in json.dumps(d)), (True, "error", True, False))
httpx.request = real_request

v = boss.get("/api/setup/editor").json()
check("the admin sees totals and the last dubs, with who asked", (v["totals"]["projects"], v["totals"]["dubs"], v["dubs"][0]["who"]),
      (1, 1, "ann@example.com"))
check("...and never the key", KEY in json.dumps(v), False)

# ---- the caption builder: no frame height given, exactly as before
words = [{"w": "hello", "s": 0.1, "e": 0.5}, {"w": "there", "s": 0.5, "e": 0.9}]
check("build_ass without play_h is unchanged", render.build_ass(words, 0, 2, "HI", "soft", [], 300, 1380),
      render.build_ass(words, 0, 2, "HI", "soft", [], 300, 1380, play_h=None))
check("...and says 1080x1920", "PlayResX: 1080\nPlayResY: 1920\n" in render.build_ass(words, 0, 2, "", "soft", [], 300, 1380), True)

# ---- deleting
check("someone else cannot delete it", bob.delete(f"/api/editor/{pid}", headers=ORIGIN).status_code, 404)
check("the owner can", (ann.delete(f"/api/editor/{pid}", headers=ORIGIN).json(), editor.folder(ua, pid).exists()), ({"ok": True}, False))

print("\nALL PASSED" if not fails else f"\n{len(fails)} failed")
sys.exit(1 if fails else 0)
