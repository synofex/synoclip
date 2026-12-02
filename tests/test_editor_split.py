"""Facecam split in the Video editor (studio/editor.py): the shape is accepted, a found webcam gives the two parts of
a 1080x1920 picture (top or bottom), no webcam falls back to an ordinary 9:16 crop, and nothing is cut when the shape
is something else. No video is made here (the export was checked by hand on a real stream)."""
import os
import sys
import tempfile

os.environ.setdefault("SYNOFEX_DATA", tempfile.mkdtemp(prefix="pc-edsplit-"))
sys.path.insert(0, ".")
from studio import editor  # noqa: E402

fails = []


def check(n, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}"))
    ok or fails.append(n)


def project(aspect, webcam=None, pos=None):
    p = {"width": 1920, "height": 1080, "edit": {"crop": {"aspect": aspect, "x": 0.5, "y": 0.5}, "picture": dict(editor.PICTURE)}}
    if pos:
        p["edit"]["crop"]["pos"] = pos
    if webcam is not None:
        p["webcam"] = webcam
    return p


cam = {"cam": [0.0, 0.4278, 0.2031, 0.2222]}
check("Facecam split is one of the shapes", "split" in editor.ASPECTS, True)
sb = editor.split_boxes(project("split", cam))
check("with a webcam: the export is 1080x1920 and the whole picture is kept for the two cut-outs",
      editor.out_size(project("split", cam)), ((1080, 1920), (0, 0, 1920, 1080)))
check("...the webcam part is 40% of the height, on top by default", (sb["top_h"], sb["pos"]), (768, "top"))
check("...the webcam cut-out sits where the webcam is (a little trimmed)", sb["cam"][0] <= 12 and 460 <= sb["cam"][1] <= 475, True)
check("...and the game part keeps clear of it", sb["game"][0] >= sb["cam"][0] + sb["cam"][2] - 1, True)
check("webcam at the bottom when chosen", editor.split_boxes(project("split", cam, "bottom"))["pos"], "bottom")
check("no webcam found: an ordinary 9:16 crop instead", (editor.split_boxes(project("split", {})), editor.out_size(project("split", {}))),
      (None, editor.out_size(project("9:16"))))
check("another shape never splits", editor.split_boxes(project("9:16", cam)), None)
p = project("original")
p.update(status="ready", duration=10, id="t1", user="u_test")
editor._apply(p, {"crop": {"aspect": "split", "pos": "bottom"}}, "u_test")
check("the shape and the webcam side are saved", (p["edit"]["crop"]["aspect"], p["edit"]["crop"]["pos"]), ("split", "bottom"))
editor._apply(p, {"crop": {"pos": "sideways"}}, "u_test")
check("an odd webcam side becomes top", p["edit"]["crop"]["pos"], "top")

print("ALL PASSED" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
