"""Premium dubs say exactly what was said, and their captions follow the voice.

- The lines sent are the project's best caption text (the AI-checked Roman captions plus the person's own caption
  fixes), grouped by sentence and pause on the edited clock.
- Our own translation, one AI request (recorded with the project), checked for numbers and names: a line that turned
  "5.5" into "3.5" is asked again once, and the number is put back if it is still wrong.
- ElevenLabs is asked in manual mode (it only voices our lines, from a CSV), with the source language said outright;
  if it will not take manual mode the dub goes the automatic way, still with the source language, and the dub records
  which way it went. A translation that fails also goes the automatic way.
- The voiced text says numbers in words ("five point five"); the captions keep "5.5".
- The dub's captions are our exact words at the times the voice really said them (a stand-in speech-to-text hears
  the dub's sound), even when the voice starts 0.6 s late or runs longer than planned.
- The sound sent keeps its channels, rate and background; the export keeps the dub's background level.
Nothing real is called: the AI, ElevenLabs and the speech service are stand-ins."""
import csv
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-fdub2-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", GOOGLE_CLIENT_ID="",
                  GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="", SYNOFEX_CREDITS="", SYNOFEX_ENCODER="cpu",
                  SYNOFEX_ELEVENLABS_KEY="", SYNOFEX_TTS_KEY="", SYNOFEX_UPLOAD_PART_MB="5", SYNOFEX_MAX_UPLOAD_MB="64")
sys.path.insert(0, ".")
import httpx  # noqa: E402
import numpy as np  # noqa: E402
import sqlalchemy as sa  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from studio import admin as admins  # noqa: E402
from studio import ai, atomic, brain, db, dub, dubtext, editor, plans, server, transcribe, usage  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}
KEY = "sk_test_ELEVEN_abcdefghijklmnop9876"


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def client():
    return TestClient(server.app, base_url=BASE, follow_redirects=False)


def signup(email):
    c = client()
    r = __import__("_signup").signup(c, {"email": email, "password": "test-pass-123", "name": "Sam"}, ORIGIN)
    assert r.status_code == 200, r.text
    return c, r.json()["user"]["id"]


editor._submit = lambda fn: fn()
dub._thread = lambda fn: fn()
dub._sleep = lambda s: None

# ---- a 20 s stereo 48 kHz video: a voice-like tone in three lines over steady background noise
LINES = ((0.5, 3.5), (4.5, 7.5), (9.0, 12.0))
work = Path(tempfile.mkdtemp(prefix="pc-fdub2-v-"))
src = work / "talk.mp4"
talk = "+".join(f"between(t,{a},{b})" for a, b in LINES)
expr = f"0.35*sin(2*PI*180*t)*({talk})+0.04*(random(0)*2-1)"
subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=25:d=20", "-f", "lavfi",
                "-i", f"aevalsrc='{expr}|{expr}':s=48000:d=20", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "256k", "-shortest", str(src)], check=True)
HEARD = [(0.5, 3.5, "is ka 5.5 model choose karein."), (4.5, 7.5, "dkhre ki safaiyan ho rahi hain, bohat bheed hai."),
         (9.0, 12.0, "phir Cloud kholo aur dekho.")]
SAID = []
for a, b, text in HEARD:
    ws = text.split()
    step = (b - a) / len(ws)
    SAID += [{"w": w, "s": round(a + i * step, 2), "e": round(a + (i + 1) * step - 0.02, 2)} for i, w in enumerate(ws)]
transcribe.transcribe = lambda audio, on_progress=None, cloud=True: [dict(w) for w in SAID]

ann, ua = signup("ann@example.com")
boss, uboss = signup("boss@example.com")
admins.set_admin("boss@example.com", True)
pass  # (everyone has every feature now: no plan to put them on)
data = src.read_bytes()
up = ann.post("/api/upload/start", json={"name": "talk.mp4", "size": len(data), "purpose": "edit"}, headers=ORIGIN).json()
for n in range(up["parts"]):
    ann.put(f"/api/upload/{up['id']}/{n}", content=data[n * up["part"]:(n + 1) * up["part"]], headers=ORIGIN)
pid = ann.post(f"/api/upload/{up['id']}/finish", headers=ORIGIN).json()["project"]["id"]
check("the project is ready", editor.load(ua, pid)["status"], "ready")
folder = editor.folder(ua, pid)
# the AI-checked Roman captions fixed the mishearing ("dkhre" -> "bakre"); the person fixes "Cloud" -> "Claude" by hand
roman_words = [dict(w, w=w["w"].replace("dkhre", "bakre")) for w in SAID]
atomic.write_json(folder / "words_roman.json", roman_words)
editor.update(ua, pid, lambda x: x.update(lang="ur"))
cloud_at = next(w["s"] for w in SAID if w["w"] == "Cloud")
r = ann.put(f"/api/editor/{pid}", json={"edit": {"captions": {"script": "roman", "edits": {f"{cloud_at:.2f}": "Claude"}}}}, headers=ORIGIN)
check("the caption fix is saved", r.status_code, 200)

# ================================================================ the lines
p = editor.load(ua, pid)
got = dubtext.lines(p)
check("lines: one per sentence, on the edited clock", [(round(l["s"], 1), l["text"]) for l in got],
      [(0.5, "is ka 5.5 model choose karein."), (4.5, "bakre ki safaiyan ho rahi hain, bohat bheed hai."),
       (9.0, "phir Claude kholo aur dekho.")])
check("...from the AI-checked Roman captions, not the raw words", "dkhre" in json.dumps(got), False)
check("a person's caption fix changes the line sent for translation", got[2]["text"], "phir Claude kholo aur dekho.")
cut = json.loads(json.dumps(p))
cut["edit"]["segments"] = [[0.0, 4.0], [8.8, 20.0]]
check("...lines follow the cuts (a later line moves earlier by what was cut)", [round(l["s"], 2) for l in dubtext.lines(cut)], [0.5, 4.2])
long_ = dubtext.group([{"w": f"w{i}", "s": i * 0.5, "e": i * 0.5 + 0.4} for i in range(40)])
check("...never longer than 12 seconds", max(l["e"] - l["s"] for l in long_) <= 12.0, True)

# ================================================================ numbers and names kept
check("a changed number is found", dubtext.missing_tokens("is ka 5.5 model", "the 3.5 model"), ["5.5"])
check("a changed name is found", dubtext.missing_tokens("phir Claude kholo", "then open Sonnet"), ["Claude"])
check("a faithful line has nothing missing", dubtext.missing_tokens("is ka 5.5 model, Claude", "Claude's 5.5 model"), [])
asked = []


def stubborn(texts, target, source="", title="", keep=None):
    asked.append((list(texts), keep))
    return [t.replace("5.5", "3.5").replace("is ka", "choose the").replace("model", "model") for t in texts]


out, again = dubtext.translate(["is ka 5.5 model"], "English", "Urdu", "", ask=stubborn)
check("a line that loses a number is asked once more, saying what to keep", (len(asked), asked[1][1]), (2, {0: ["5.5"]}))
check("...still wrong: the spoken number is put back", (out[0], again), ("choose the 5.5 model", 1))
asked.clear()
dubtext.translate(["is ka 5.5 model"], "English", "Urdu", "", ask=lambda t, *a, **k: asked.append(1) or ["the 5.5 model"])
check("a faithful answer: one request only", len(asked), 1)
check("the voice reads numbers as people say them", dubtext.spoken("Choose the 5.5 model, it costs $20 (50% off) 🎉"),
      "Choose the five point five model, it costs twenty dollars fifty percent off")
check("...names as they are spelled", dubtext.spoken("Open Claude and GPT-4o"), "Open Claude and GPT four o")

# ================================================================ the stand-ins
TR = {"is ka 5.5 model choose karein.": ["Choose the 3.5 model.", "Choose the 5.5 model."],
      "bakre ki safaiyan ho rahi hain, bohat bheed hai.": ["The goats are being cleaned well, there is a big crowd."],
      "phir Claude kholo aur dekho.": ["Then open Claude and look."]}
AI = []


def fake_ask(prompt, schema=None, purpose="AI call"):
    body = prompt.rsplit("\nLines (", 1)[1].split("\n", 1)[1]
    lines = [l.split(": ", 1)[1].split("   [keep exactly:")[0] for l in body.splitlines() if ": " in l]
    AI.append((purpose, lines, "keep exactly" in prompt, prompt))
    if "French" in prompt:
        raise RuntimeError("The AI did not answer: busy")
    usage.record(120, 30, purpose, "fake-model")
    n = sum(1 for a in AI if a[0] == purpose and "keep exactly" in a[3]) if "keep exactly" in prompt else 0
    return [TR.get(l, ["WRONG SOURCE: " + l])[min(n, len(TR.get(l, [1])) - 1)] for l in lines], "fake-model", 150


brain.ask_ai = fake_ask
ai.ready = lambda *a, **k: True


class Resp:
    def __init__(self, code=200, body=None, content=b""):
        self.status_code, self._body = code, body
        self.content = content or (json.dumps(body).encode() if body is not None else b"")
        self.text = self.content.decode("utf-8", "replace")

    def json(self):
        return self._body if self._body is not None else json.loads(self.text)


CALLS = []
SCRIPT = {}


def fake(method, url, headers=None, timeout=None, files=None, data=None, params=None):
    path = url.replace(dub.API, "")
    f = {}
    for k, v in (files or {}).items():
        f[k] = v[1] if isinstance(v[1], bytes) else b"<file>"
    CALLS.append((method, path, dict(data or {}), f, dict(params or {})))
    for (m, prefix), answer in SCRIPT.items():
        if m == method and path.startswith(prefix):
            return answer(method, path, dict(data or {})) if callable(answer) else answer
    return Resp(404, {"detail": "nothing here"})


httpx.request = fake
boss.put("/api/setup/editor", json={"dubbing": True, "api_key": KEY}, headers=ORIGIN)

# the dub's sound: the voice starts 0.6 s later than planned, and the first line runs 1 s longer; background as before
LATE = 0.6
VOICED = [(0.5 + LATE, 4.5 + LATE), (4.5 + LATE, 7.5 + LATE), (9.0 + LATE, 12.0 + LATE)]
dub_mp3 = work / "dub-en.mp3"
vtalk = "+".join(f"between(t,{a},{b})" for a, b in VOICED)
vexpr = f"0.35*sin(2*PI*200*t)*({vtalk})+0.04*(random(0)*2-1)"
subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"aevalsrc='{vexpr}|{vexpr}':s=44100:d=20",
                "-c:a", "libmp3lame", "-b:a", "192k", str(dub_mp3)], check=True)
SPOKEN = {}          # what the stand-in speech-to-text hears in the dub: the English said as words, at the voice's times


def hear_stand_in(audio, lang):
    out = []
    for (a, b), text in zip(VOICED, SPOKEN.get(lang, [])):
        ws = text.split()
        step = (b - a) / len(ws)
        out += [{"w": w, "s": round(a + i * step, 3), "e": round(a + (i + 1) * step - 0.03, 3)} for i, w in enumerate(ws)]
    return out


dub._hear_dub = hear_stand_in
SPOKEN["en"] = ["choose the five point five model", "the goats are being cleaned well there is a big crowd", "then open cloud and look"]


def script_for(did, lang, manual_ok=True, srt=""):
    SCRIPT.clear()

    def start(m, path, data):
        if data.get("mode") == "manual" and not manual_ok:
            return Resp(422, {"detail": {"message": "manual mode is not available on this plan"}})
        return Resp(200, {"dubbing_id": did, "expected_duration_sec": 30})
    SCRIPT[("POST", "/dubbing")] = start
    SCRIPT[("GET", f"/dubbing/{did}/audio/{lang}")] = Resp(200, content=dub_mp3.read_bytes())
    SCRIPT[("GET", f"/dubbing/{did}/transcript/{lang}")] = Resp(200, content=srt.encode())
    SCRIPT[("GET", f"/dubbing/{did}")] = Resp(200, {"status": "dubbed"})
    SCRIPT[("DELETE", f"/dubbing/{did}")] = Resp(200, {})


# ================================================================ a premium dub in manual mode
script_for("dubEN1", "en")
CALLS.clear()
AI.clear()
r = ann.post(f"/api/editor/{pid}/dub", json={"lang": "en"}, headers=ORIGIN)
d = editor.load(ua, pid)["dubs"]["en"]
check("the dub is made", (r.status_code, d["status"], d.get("error")), (200, "ready", None))
check("...recorded as voiced from our lines (manual mode)", (d.get("mode"), d.get("lines")), ("manual", 3))
check("one translation request, plus one more for the line that changed 5.5",
      [(a[0], len(a[1]), a[2]) for a in AI], [("Dub translation", 3, False), ("Dub translation", 1, True)])
check("...the AI was given the corrected Roman lines", AI[0][1], [l["text"] for l in got])
check("...under the strict rules", all(x in AI[0][3] for x in ("Never add, drop", "5.5\" stays \"5.5\"", "Claude\" stays")), True)
with db.engine.connect() as c:
    rows = c.execute(sa.select(db.usage.c.purpose, db.usage.c.job_id).where(db.usage.c.purpose == "Dub translation")).fetchall()
check("...recorded with the project", (len(rows), {r_[1] for r_ in rows}), (2, {pid}))
post = next(c for c in CALLS if c[0] == "POST")
check("ElevenLabs is asked in manual mode: it only voices our lines, the source language said outright",
      {k: post[2].get(k) for k in ("mode", "dubbing_studio", "source_lang", "target_lang", "num_speakers", "watermark")},
      {"mode": "manual", "dubbing_studio": "true", "source_lang": "ur", "target_lang": "en", "num_speakers": "1", "watermark": "false"})
check("...the background kept, the speaker's own voice cloned", {k: post[2].get(k) for k in dub.KEEP_SOUND}, dub.KEEP_SOUND)
check("...with the sound and the CSV", sorted(post[3]), ["csv_file", "file"])
rows_ = list(csv.reader(io.StringIO(post[3]["csv_file"].decode("utf-8"))))
check("the CSV's columns", rows_[0], ["speaker", "start_time", "end_time", "transcription", "translation"])
check("...one row per line, times in seconds on the dub's clock", [(r_[1], r_[2]) for r_ in rows_[1:]],
      lambda xs: [float(a) for a, _ in xs] == [0.5, 4.5, 9.0] and all(float(b) > float(a) for a, b in xs))
check("...what was said (the corrected Roman text) and what the voice says",
      [(r_[3], r_[4]) for r_ in rows_[1:]],
      [("is ka 5.5 model choose karein.", "Choose the five point five model."),
       ("bakre ki safaiyan ho rahi hain, bohat bheed hai.", "The goats are being cleaned well, there is a big crowd."),
       ("phir Claude kholo aur dekho.", "Then open Claude and look.")])
check("ElevenLabs' own transcript is not used (our lines are what was voiced)", any("/transcript/" in c[1] for c in CALLS), False)
check("...and the dub is removed from ElevenLabs once downloaded", CALLS[-1][:2], ("DELETE", "/dubbing/dubEN1"))

# ---- the captions: our exact words, at the times the voice really said them
cw = atomic.read_json(folder / "dub-en.json", [])
check("the captions are our exact text (5.5 written, Claude spelled right)", " ".join(w["w"] for w in cw),
      "Choose the 5.5 model. The goats are being cleaned well, there is a big crowd. Then open Claude and look.")
heard = hear_stand_in(None, "en")


def heard_start(word, nth=0):
    return [h["s"] for h in heard if h["w"] == word][nth]


pairs = [("Choose", heard_start("choose")), ("5.5", heard_start("five")), ("model.", heard_start("model")),
         ("goats", heard_start("goats")), ("crowd.", heard_start("crowd")), ("Claude", heard_start("cloud")), ("look.", heard_start("look"))]
offs = [round(next(w["s"] for w in cw if w["w"] == a) - b, 3) for a, b in pairs]
check("each caption word starts within 0.1 s of the voice (never before it), though the voice came 0.6 s late",
      offs, lambda xs: all(0 <= x <= 0.1 for x in xs))
five = next(w for w in cw if w["w"] == "5.5")
check("...'5.5' lasts while 'five point five' is said", round(five["e"] - heard_start("five"), 2),
      lambda x: abs(x - (heard[4]["e"] - heard[2]["s"])) < 0.05)
check("...the dub records how well they matched", d.get("synced"), lambda x: x and x >= 0.8)
full = ann.get(f"/api/editor/{pid}?words=1").json()
r = ann.put(f"/api/editor/{pid}", json={"edit": {"audio": "dub:en"}}, headers=ORIGIN)
full = ann.get(f"/api/editor/{pid}").json()
check("the editor preview gets the same caption times", [w["s"] for w in full["dub_words"]], [w["s"] for w in cw])

# ---- what it says, and the pop-up's data
pl = ann.get(f"/api/editor/{pid}/dub/en/play").json()
check("the pop-up gets the video, the dub's sound, the kept parts and the speed",
      (pl["video"], pl["audio"], pl["segments"], pl["speed"], pl["stale"]),
      (f"/media/edit/{pid}/source", f"/media/edit/{pid}/dub-en", editor.load(ua, pid)["edit"]["segments"], 1.0, False))
check("...and what it says, original line by English line", [(x["src"], x["text"]) for x in pl["lines"]],
      [("is ka 5.5 model choose karein.", "Choose the 5.5 model."),
       ("bakre ki safaiyan ho rahi hain, bohat bheed hai.", "The goats are being cleaned well, there is a big crowd."),
       ("phir Claude kholo aur dekho.", "Then open Claude and look.")])
check("...and the same caption words", [w["s"] for w in pl["words"]], [w["s"] for w in cw])
check("someone else cannot see it", boss.get(f"/api/editor/{pid}/dub/en/play").status_code, 404)
check("a language never dubbed: 404", ann.get(f"/api/editor/{pid}/dub/de/play").status_code, 404)

# ================================================================ manual mode refused: the automatic way, source said
SRT = "1\n00:00:00,500 --> 00:00:03,500\nElige el modelo 5.5\n\n2\n00:00:04,500 --> 00:00:07,500\nHay mucha gente\n"
script_for("dubES1", "es", manual_ok=False, srt=SRT)
CALLS.clear()
SPOKEN["es"] = []
ann.post(f"/api/editor/{pid}/dub", json={"lang": "es"}, headers=ORIGIN)
d = editor.load(ua, pid)["dubs"]["es"]
posts = [c for c in CALLS if c[0] == "POST"]
check("manual mode refused: asked again the automatic way, once", [c[2].get("mode") for c in posts], ["manual", None])
check("...still with the source language (never auto when known), no CSV, background kept",
      (posts[1][2]["source_lang"], sorted(posts[1][3]), posts[1][2]["drop_background_audio"]), ("ur", ["file"], "false"))
check("...the dub is made and records the automatic way", (d["status"], d.get("mode")), ("ready", "automatic"))
check("...its captions are ElevenLabs' transcript (what it voiced)", [w["w"] for w in atomic.read_json(folder / "dub-es.json", [])][:4],
      ["Elige", "el", "modelo", "5.5"])

# ================================================================ the translation fails: the automatic way
script_for("dubFR1", "fr", srt=SRT)
CALLS.clear()
ann.post(f"/api/editor/{pid}/dub", json={"lang": "fr"}, headers=ORIGIN)
d = editor.load(ua, pid)["dubs"]["fr"]
posts = [c for c in CALLS if c[0] == "POST"]
check("a translation that fails: dubbed the automatic way, source language said",
      ([c[2].get("mode") for c in posts], posts[0][2]["source_lang"], d["status"], d.get("mode")), ([None], "ur", "ready", "automatic"))

# ================================================================ the sound: channels, rate, background level
def stats(f, a=None, b=None):
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                                      "stream=channels,sample_rate,bit_rate,codec_name", "-of", "json", str(f)],
                                     capture_output=True, text=True).stdout)["streams"][0]
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(f), "-vn", "-ac", "1", "-ar", "48000", "-f", "s16le", "-"],
                         capture_output=True, check=True).stdout
    x = np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32768
    seg = x[int(a * 48000):int(b * 48000)] if a is not None else x
    return info, 20 * np.log10(np.sqrt((seg ** 2).mean()) + 1e-12)


sent = work / "sent.mp3"
editor.edited_audio(editor.load(ua, pid), sent)
info, bg_sent = stats(sent, 13, 19)
_i0, bg_src = stats(folder / editor.load(ua, pid)["file"], 13, 19)
check("the sound sent to ElevenLabs keeps the source's stereo and 48 kHz", (info["channels"], info["sample_rate"]), (2, "48000"))
check("...at 256 kbit/s, not 64", int(info.get("bit_rate") or 0) >= 192000, True)
check("...and the background at its own level (no filtering)", round(abs(bg_sent - bg_src), 2), lambda x: x <= 1.0)
print(f"      background between lines: source {bg_src:.2f} dB, sent {bg_sent:.2f} dB")
ann.post(f"/api/editor/{pid}/export", json={"what": "mp4"}, headers=ORIGIN)
p = editor.load(ua, pid)
check("an export with the dub as its sound", p["export"]["status"], "ready")
einfo, bg_exp = stats(folder / p["export"]["file"], 13, 19)
_d0, bg_dub = stats(folder / "dub-en.mp3", 13, 19)
check("...keeps the dub's background level (no second loudness pass, no ducking)", round(abs(bg_exp - bg_dub), 2), lambda x: x <= 1.0)
check("...in stereo AAC at 48 kHz, 192 kbit/s", (einfo["codec_name"], einfo["channels"], einfo["sample_rate"],
                                                 int(einfo.get("bit_rate") or 0) >= 150000), ("aac", 2, "48000", True))
print(f"      background between lines: dub {bg_dub:.2f} dB, export {bg_exp:.2f} dB")

print("\nALL PASSED" if not fails else f"\n{len(fails)} failed")
sys.exit(1 if fails else 0)
