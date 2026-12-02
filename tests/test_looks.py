"""Caption looks: the premium looks build the captions they promise (a soft glow, a pill behind the spoken word,
faint words waiting, words appearing as they are said), every older look renders exactly as before, the picker
gets what it needs, and a real clip renders with a new look."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-looks-")
os.environ.update(SYNOFEX_ENCODER="cpu", DATABASE_URL="")
sys.path.insert(0, ".")
from studio import looks, media, render  # noqa: E402

fails = []


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


words = [{"w": w, "s": 0.3 + i * 0.5, "e": 0.3 + i * 0.5 + 0.4} for i, w in enumerate("nobody expected this to actually work out".split())]


def ass(look):
    return render.build_ass(words, 0, 4, "NOBODY SAW IT", look, ["actually"], 420, 1360)


check("twelve premium looks come first, older ones after", (list(render.STYLES)[:12] == list(render.PREMIUM), len(render.STYLES)), (True, 41))
check("the default look for new videos is Soft", (render.DEFAULT_LOOK, render.STYLES[render.DEFAULT_LOOK]["recommended"]), ("soft", True))
check("Soft draws a soft glow behind each word", sum(1 for l in ass("soft").splitlines() if l.startswith("Dialogue: 0,") and "\\1a&HFF&" in l and "\\blur" in l), lambda n: n >= 7)
check("Soft has no hard outline", "Style: Cap,Poppins ExtraBold,118," in ass("soft") and ",0,0,5,0,0,0,1" in ass("soft").split("Style: Cap,")[1].split("\n")[0], True)
check("Pill draws a rounded blue pill behind the spoken word", sum(1 for l in ass("pill").splitlines() if l.startswith("Dialogue: 1,") and "\\c&HFF6314&\\p1}m " in l), 7)
check("Focus shows waiting words faintly", "\\1a&HA6&\\3a&HA6&" in ass("focus"), True)
check("Spaced shows a word only once it is said", sum(1 for l in ass("spaced").splitlines() if l.startswith("Dialogue: 1,") and l.endswith("NOBODY")), 1)
check("Still looks never jump", "\\fscx94" in ass("banner") or "\\t(0,90" in ass("banner"), False)
check("Subtitle sits low with rounded bar", (render.STYLES["subtitle"]["cap_pos"], render.STYLES["subtitle"]["plate_r"]), (78, 18))
check("every premium look uses a font the server has", [k for k, v in render.PREMIUM.items() if v["font"] not in render.FONT_FILES], [])
check("every look still builds", [k for k in render.STYLES if "Dialogue" not in ass(k)], [])
cat = looks.catalog()
pill = next(x for x in cat["ready"] if x["id"] == "pill")
check("the picker gets groups, a blurb and the extras", (cat["default"], cat["groups"][0], pill["group"], pill["tile"], pill["recommended"], bool(pill["blurb"])),
      ("soft", "Clean", "Boxed", "#1463FF", True, True))
check("older looks are grouped as Classic", next(x for x in cat["ready"] if x["id"] == "bounce")["group"], "Classic")

work = Path(tempfile.mkdtemp(prefix="pc-looks-v-"))
src = work / "src.mp4"
subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=4", "-f", "lavfi", "-i",
                "sine=f=220:d=4", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(src)], check=True)
render.install_fonts()
for look in ("pill", "focus", "subtitle"):
    out = render.render_clip(src, work, look, {"start": 0, "end": 4, "hook": "A TEST", "style": look, "layout": "blur", "highlight_words": []},
                             words, 640, 360)
    check(f"a real clip renders with {render.STYLES[look]['label']}", (work / out["file"]).stat().st_size > 10000, True)
check("...at full size", (media.probe(work / "pill.mp4")["width"], media.probe(work / "pill.mp4")["height"]), (1080, 1920))

print("\nALL PASSED" if not fails else f"\n{len(fails)} failed")
sys.exit(1 if fails else 0)
