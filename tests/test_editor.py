"""The clip editor and caption looks: a person's own looks, the routes the editor calls, what a re-make accepts,
caption word changes, and the camera that follows whoever is speaking. No video is rendered and no face model is
needed: the camera test feeds it made-up faces."""
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-editor-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", GOOGLE_CLIENT_ID="",
                  GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="", SYNOFEX_CREDITS="")
sys.path.insert(0, ".")
import numpy as np  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from studio import ctx, db, facetrack as ft, jobs, looks, render, server  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def client():
    return TestClient(server.app, base_url=BASE, follow_redirects=False)


def signup(email):
    c = client()
    r = __import__("_signup").signup(c, {"email": email, "password": "test-pass-123", "name": "Sam Jones"}, ORIGIN)
    assert r.status_code == 200, r.text
    return c, r.json()["user"]


a, ua = signup("ann@example.com")
b, ub = signup("bob@example.com")
MINE = {"name": "My brand", "font": "Anton", "size": 150, "per": 2, "upper": True, "text": "#ffffff", "spoken": "#12D0F5",
        "keyword": "#FFE600", "outline": 8, "outline_color": "#0B1020", "shadow": 3, "pop": 112, "effect": "glow",
        "effect_color": "#1463FF", "hook_box": "#1463FF", "hook_text": "#fff", "spacing": 4, "plate": "#000000", "plate_opacity": 50}

# ---- the ready-made looks and fonts
cat = a.get("/api/looks").json()
check("there are many ready-made looks", len(cat["ready"]) >= 28, True)
check("...each drawn with a font the server has", all(x["font"] in render.FONT_FILES for x in cat["ready"]), True)
check("every font file is really there", [f for f in render.FONT_FILES.values() if not (Path(render.__file__).parent / "fonts" / f).is_file()], [])
check("every font can be measured", all(render._Font.get(n).width("Clip this", 120) > 50 for n in render.FONT_FILES), True)
check("the editor is told how big each font draws", all(0.3 < f["em"] < 0.9 and f["file"].endswith(".ttf") for f in cat["fonts"]), True)
check("colours reach the page the web way round", next(x for x in cat["ready"] if x["id"] == "spotlight")["effect_color"], "#1463FF")
check("a look with a bar says so", (next(x for x in cat["ready"] if x["id"] == "breaking")["plate"], next(x for x in cat["ready"] if x["id"] == "bounce")["plate"]), ("#E10600", None))
r = client().get("/fonts/Anton-Regular.ttf")
check("fonts are served for the preview", (r.status_code, r.headers["content-type"], len(r.content) > 20000), (200, "font/ttf", True))
check("...only the caption fonts", (client().get("/fonts/nope.ttf").status_code, client().get("/fonts/OFL-anton.txt").status_code), (404, 404))
check("every ready-made look builds captions", [k for k in render.STYLES if "Dialogue" not in render.build_ass(
    [{"w": "hello", "s": 0.1, "e": 0.5}, {"w": "there", "s": 0.5, "e": 0.9}], 0, 2, "HOOK", k, [], 300, 1380)], [])

# ---- a person's own looks
r = a.post("/api/looks", json=MINE, headers=ORIGIN)
mine = r.json()
check("a person can save a look", (r.status_code, mine["name"], mine["mine"], mine["spoken"], mine["effect"], mine["plate"], mine["plate_opacity"], mine["spacing"]),
      (200, "My brand", True, "#12D0F5", "glow", "#000000", 50, 4))
lid = mine["id"]
check("it is in their list of looks", (lid in a.get("/api/status").json()["styles"], [x["id"] for x in a.get("/api/looks").json()["mine"]]), (True, [lid]))
check("...and nobody else's", (lid in b.get("/api/status").json()["styles"], b.get("/api/looks").json()["mine"]), (False, []))
st = looks.style(lid, ua["id"])
ass = render.build_ass([{"w": "hello", "s": 0.1, "e": 0.5}, {"w": "there", "s": 0.5, "e": 0.9}], 0, 2, "HOOK", lid, [], 300, 1380, st)
cap = next(x for x in ass.splitlines() if x.startswith("Style: Cap,"))
check("the renderer gets it its own way round", ("Anton,150" in cap, "&H0020100B" in cap, ",4,0,1,8,3," in cap, "\\p1" in ass and "&H000000&" in ass), (True, True, True, True))
check("someone else's look falls back to Bounce", looks.style(lid, ub["id"])["label"], "Bounce")
r = a.put(f"/api/looks/{lid}", json={**MINE, "name": "Brand v2", "effect": "box", "plate": None}, headers=ORIGIN)
check("a look can be changed", (r.status_code, r.json()["name"], r.json()["effect"], r.json()["plate"]), (200, "Brand v2", "box", None))
check("another person cannot change it", b.put(f"/api/looks/{lid}", json=MINE, headers=ORIGIN).status_code, 404)
check("a look needs a name", a.post("/api/looks", json={**MINE, "name": " "}, headers=ORIGIN).status_code, 400)
check("...a real font", a.post("/api/looks", json={**MINE, "font": "Comic Sans"}, headers=ORIGIN).status_code, 400)
check("...and real colours", a.post("/api/looks", json={**MINE, "spoken": "red; x"}, headers=ORIGIN).status_code, 400)
big = a.post("/api/looks", json={**MINE, "size": 9000, "outline": -4, "per": 99}, headers=ORIGIN).json()
check("sizes are kept in range", (big["size"], big["outline"], big["per"]), (looks.RANGES["size"][1], 0, 6))
check("signed out: nothing", client().get("/api/looks").status_code, 401)

# ---- the editor's view of a clip
with ctx.as_user(ua["id"]):
    job = jobs.create({"type": "url", "url": "https://www.youtube.com/watch?v=abc", "name": "A talk"}, {"style": lid}, enqueue=False)
    check("their own look can be the look for a whole video", job["options"]["style"], lid)
    job.update(duration=600.0, width=1920, height=1080, status="done")
    job["clips"].append({"id": "clip01", "status": "done", "file": "clip01.mp4", "cover": "clip01.jpg", "title": "Best bit", "hook": "WOW",
                         "score": 88, "start": 100.0, "end": 120.0, "style": "bounce", "layout": "face", "version": 1, "highlight_words": ["wow"],
                         "track": {"keys": [[0.0, 0.2], [4.0, 0.2], [4.001, 0.8]], "people": 2, "cuts": [4.0], "start": 100.0}})
    jobs.save(job)
    words = [{"w": f"w{i}", "s": 60 + i * 0.5, "e": 60.4 + i * 0.5} for i in range(200)]
    (Path(job["dir"]) / "words.json").write_text(json.dumps(words), encoding="utf-8")
with ctx.as_user(ub["id"]):
    bad = jobs.create({"type": "url", "url": "https://www.youtube.com/watch?v=abc", "name": "x"}, {"style": lid}, enqueue=False)
    check("someone else's look is not accepted for a video", bad["options"]["style"], "soft")
jid = job["id"]
e = a.get(f"/api/jobs/{jid}/clips/clip01/editor").json()
check("the editor gets the words around the clip", (e["words"][0]["s"] >= 54, e["words"][-1]["s"] <= 166, len(e["words"]) > 150), (True, True, True))
check("...how far the ends can move", (e["min"], e["max"]), (55.0, 165.0))
check("...where each layout puts things", (e["frames"]["face"]["as"], e["frames"]["blur"]["fg_h"], e["frames"]["crop"]["cap_y"]), ("face", 608, 1380))
check("...the camera path of the last version", (e["track"]["people"], e["track"]["cuts"]), (2, [4.0]))
check("...no live video when the source file is gone", e["video"], None)
check("the camera path is not sent with every refresh", "track" in a.get(f"/api/jobs/{jid}").json()["clips"][0], False)
check("another person cannot open it", (b.get(f"/api/jobs/{jid}/clips/clip01/editor").status_code, b.get(f"/api/jobs/{jid}/clips/clip01/source").status_code), (404, 404))
check("an unknown clip is not found", a.get(f"/api/jobs/{jid}/clips/nope/editor").status_code, 404)

# ---- what "Save changes" accepts
def remake(body, who=a):
    for c in job["clips"]:
        if c.get("edit_render_pending"):
            c["version"] = c.get("version", 0) + 1
        c["status"] = "done"
        jobs._settle_edit_render(job, c)
    return who.post(f"/api/jobs/{jid}/clips/clip01/render", json=body, headers=ORIGIN)


r = remake({"start": 98.5, "end": 118.0, "hook": "NEW HOOK", "style": lid, "layout": "blur", "cap_y": 1500, "hook_y": 260,
            "caption_edits": {"100.00": "fixed", "101.5": "", "102": "  spaced  out  "}})
c = job["clips"][0]
check("a save takes the new ends, look, places and word fixes", (r.status_code, c["start"], c["end"], c["hook"], c["style"], c["layout"], c["cap_y"], c["hook_y"], c["status"]),
      (200, 98.5, 118.0, "NEW HOOK", lid, "blur", 1500, 260, "queued"))
check("...word fixes are tidied", c["caption_edits"], {"100.00": "fixed", "101.50": "", "102.00": "spaced out"})
r = remake({"cap_y": None, "hook_y": ""})
check("captions can go back to the layout's own place", (r.status_code, "cap_y" in c, "hook_y" in c), (200, False, False))
check("a place off the screen is pulled back on", (remake({"cap_y": 99999}).status_code, c["cap_y"]), (200, render.H - 110))
check("a look that is not theirs becomes the default look", (remake({"style": "my_0000000000"}).status_code, c["style"]), (200, "soft"))
check("nonsense word fixes are refused", (remake({"caption_edits": {"abc": "x"}}).status_code, remake({"caption_edits": [1]}).status_code), (400, 400))
check("a clip must stay 3 to 180 seconds", (remake({"start": 100, "end": 101}).status_code, remake({"start": 0, "end": 400}).status_code), (400, 400))
check("another person cannot save it", remake({"hook": "x"}, b).status_code, 404)
shown = jobs.edited([{"w": "one", "s": 1.0, "e": 1.2}, {"w": "too", "s": 1.2, "e": 1.5}, {"w": "um", "s": 1.5, "e": 1.7}, {"w": "three", "s": 1.7, "e": 2.0}],
                    {"1.22": "two", "1.50": ""})
check("fixed words are changed and removed words are gone", [w["w"] for w in shown], ["one", "two", "three"])
check("deleting a look that clips use is safe", (a.delete(f"/api/looks/{lid}", headers=ORIGIN).status_code, looks.style(lid, ua["id"])["label"],
                                                 b.delete(f"/api/looks/{big['id']}", headers=ORIGIN).status_code), (200, "Bounce", 404))

# ---- the camera follows whoever is speaking
rng = np.random.default_rng(7)
STILL = rng.normal(size=(14, 20)).astype(np.float32)


def face(x, talking, size=0.2):
    mouth = (STILL + rng.normal(scale=0.9 if talking else 0.02, size=STILL.shape)).astype(np.float32)
    return {"x": x, "y": 0.4, "size": size, "mouth": mouth, "eyes": (STILL + rng.normal(scale=0.02, size=STILL.shape)).astype(np.float32)}


N = int(ft.SAMPLE_FPS * 12)
half = N // 2
frames = [[face(0.25, i < half), face(0.75, i >= half)] for i in range(N)]
xs, cuts, people = ft._pick(frames)
check("two people are told apart", people, 2)
check("the camera starts on the one talking", abs(xs[int(ft.SAMPLE_FPS)] - 0.25) < 0.01, True)
check("...and cuts to the other when they take over", (len(cuts), abs(cuts[0] - half) <= ft.SAMPLE_FPS * 1.5 if cuts else None, abs(xs[-1] - 0.75) < 0.01), (1, True, True))
keys = ft._smooth(xs, cuts)
jump = max(abs(b[1] - a[1]) / max(b[0] - a[0], 1e-6) for a, b in zip(keys, keys[1:]))
check("the cut is a jump, not a pan across the room", jump > 50, True)
check("the path's clock only goes forward", all(b[0] > a[0] for a, b in zip(keys, keys[1:])), True)
quiet = [[face(0.25, False, 0.3), face(0.75, False, 0.15)] for _ in range(N)]
xs, cuts, _ = ft._pick(quiet)
check("with nobody talking it stays on the biggest face", (cuts, abs(xs[N // 2] - 0.25) < 0.01), ([], True))
listen = [[face(0.25, True), face(0.75, (i // 3) % 5 == 0)] for i in range(N)]            # the other one only mutters now and then
check("a few murmurs do not make it flick back and forth", ft._pick(listen)[1], [])
words = [{"w": "x", "s": 0.0, "e": 5.5}]                      # only the first half has speech
late = [[face(0.25, True), face(0.75, i >= half)] for i in range(N)]
check("mouths moving in silence do not count", ft._pick(late, words, 0.0)[1], [])
shots = [[face(0.3, True)] if i < half else [face(0.7, True)] for i in range(N)]              # the source itself cuts to another shot
xs, cuts, people = ft._pick(shots, breaks={half})
check("when the video itself cuts, the camera goes straight to the new face", (people, cuts, abs(xs[half + 1] - 0.7) < 0.01), (2, [half], True))
close = [[face(0.45, i < half, 0.12), face(0.55, i >= half, 0.12)] for i in range(N)]
check("people sitting close together share one shot", ft._pick(close)[1], [])
check("no faces at all: no tracking", ft._pick([[] for _ in range(N)]), ([None] * N, [], 0))
expr = ft._expr(keys, 1000, 1920, 608)
check("the path becomes one crop expression", (expr.startswith("if(lt(t,"), expr.count("if(") >= 2), (True, True))

print(f"\n{len(fails)} failed" if fails else "\nall passed")
sys.exit(1 if fails else 0)
