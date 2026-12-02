"""Facecam split: finds the streamer's webcam box in a gaming or live stream, so the clip can show the webcam
enlarged on top and the middle of the game below (the "split" layout in studio/render.py).

How the webcam box is found, in plain steps:
1. A few small frames (16) are read, spread over the clip.
2. Faces are looked for in each with the face finder of studio/facetrack.py. A webcam is a face that stays in about
   the same small place in most of the frames. A face that jumps around (the streamer moved the webcam, or it is a
   face in the game) or is seen only now and then does not count.
3. The frames are compared with each other. The game behind the webcam changes all the time, but the webcam's own
   room and its border hardly change. Starting from the face, a rectangle grows outwards for as long as the
   picture it takes in stays still, and stops where the moving game starts. That rectangle is the webcam box.
4. A box that ends up too big (a picture that hardly moves at all: a menu, a talking head) or of an odd shape is not
   trusted. Then nothing is returned and the clip is made with the blurred fill instead.

A studio can also save its webcam box (and the part of the game to show) once in its settings, drawn over a still
picture of its latest stream; and a box can be drawn on one video alone (job["webcam"] with "how": "drawn"). Then
nothing is looked for, and the drawn box of a video comes before the studio's. All boxes are [left, top, width, height] as shares of the frame (0..1)."""
import math
import subprocess

import numpy as np

SHARES = (35, 40, 50)        # how much of the 9:16 frame the webcam part may take, in percent
SHARE = 40                   # ...and the usual one
SAMPLES = 16                 # frames looked at per clip
SCAN_W = 960                 # width the frames are read at, for the face finder (a small webcam face stays readable)
MAP_W = 320                  # width of the still-or-moving map
STEADY = 0.04                # a face this close (share of the frame) to its usual place is "in the same place"
STEADY_SHARE = 0.6           # ...in at least this share of the frames
PINNED = 0.012               # or: a face at almost exactly the same spot (a webcam overlay does not move at all)...
PINNED_SHARE = 0.3           # ...in at least this share of the frames (a small webcam face is often missed)
MAX_FACE = 0.2               # a face wider than this share of the frame is a camera shot, not a small webcam
MOVING = 0.4                 # a spot is "moving" when it changes more than this share of the picture's usual change
GROW_STOP = 0.55             # the box stops growing on a side where more than this share of the new strip moves
MAX_AREA = 0.35              # a webcam box takes at most this share of the frame
MIN_AREA = 0.004             # ...and at least this
CAM_FACE = 2.5               # a webcam box is at least this many face-widths wide (a real one: about 5)
CAM_TRIM = 0.03             # share of the webcam box trimmed off each side before it is enlarged
GAME_H = 0.92                # the middle of the game: this share of the frame's height (leaves out edge bars)


def clean_box(v):
    """A box made safe: [left, top, width, height] as shares of the frame, or None for "no box" (empty).
    Accepts a list of shares (0..1) or text with four percentages ("70, 5, 25, 25"). Raises ValueError on
    anything that is not a box inside the frame."""
    if v is None or v == "" or v == []:
        return None
    if isinstance(v, str):
        parts = [p for p in v.replace(";", ",").replace("%", "").split(",") if p.strip()]
        if not parts:
            return None
        try:
            nums = [float(p) / 100 for p in parts]
        except ValueError:
            raise ValueError("Write the box as four numbers: left, top, width, height (in % of the stream).") from None
    elif isinstance(v, (list, tuple)):
        try:
            nums = [float(x) for x in v]
        except (TypeError, ValueError):
            raise ValueError("A box is four numbers.") from None
    else:
        raise ValueError("A box is four numbers.")
    if len(nums) != 4 or not all(math.isfinite(x) for x in nums):
        raise ValueError("Write the box as four numbers: left, top, width, height (in % of the stream).")
    x, y, w, h = (round(n, 4) for n in nums)
    if x < 0 or y < 0 or w < 0.03 or h < 0.03 or x + w > 1.0001 or y + h > 1.0001:
        raise ValueError("The box must be inside the stream, at least 3% wide and high.")
    return [x, y, w, h]


def clean_share(v) -> int:
    try:
        v = int(float(v))
    except (TypeError, ValueError):
        return SHARE
    return v if v in SHARES else SHARE


SYNC_MAX = 500               # the webcam picture can be shifted this many milliseconds either way


def clean_sync(v) -> int:
    """Webcam sync in milliseconds, -500 to 500: positive shows the webcam picture later, negative earlier. Many
    streams send the webcam a little ahead of (or behind) the microphone; in a split the face is big enough to see it."""
    try:
        v = int(round(float(v)))
    except (TypeError, ValueError):
        return 0
    return max(-SYNC_MAX, min(SYNC_MAX, v))


def settings(c: dict) -> dict:
    """What a studio saved, as the render wants it: {"cam", "game", "share"}."""
    c = c or {}
    try:
        cam, game = clean_box(c.get("facecam_cam")), clean_box(c.get("facecam_game"))
    except ValueError:
        cam = game = None
    return {"cam": cam, "game": game, "share": clean_share(c.get("facecam_share", SHARE)),
            "pos": "bottom" if c.get("facecam_pos") == "bottom" else "top", "sync": clean_sync(c.get("facecam_sync", 0))}


# ---------------------------------------------------------------- finding the box

def locate(frames: list, faces: list):
    """The webcam box in a few frames, or None. `frames` are grey pictures (2-D arrays, all one size) spread over
    the clip; `faces` holds, for each frame, the faces in it ({"x", "y", "size"} as shares of the frame)."""
    n = len(frames)
    if n < 4 or len(faces) != n:
        return None
    # 1. a face that stays put
    small = [(f["x"], f["y"]) for fs in faces for f in fs if f.get("size", 0) <= MAX_FACE]
    if not small:
        return None
    # The webcam's face comes back at the very same spot frame after frame; faces in the game (or a camera shot)
    # wander. So the spot seen in the most frames wins, not the middle of all faces (seen on a real GTA stream: the
    # streamer's small webcam face found in 5 of 16 frames, game characters' faces all over the rest).
    def hits(px, py, r):
        return sum(any(f.get("size", 0) <= MAX_FACE and abs(f["x"] - px) <= r and abs(f["y"] - py) <= r for f in fs)
                   for fs in faces)
    mx, my = max(small, key=lambda p: (hits(p[0], p[1], PINNED), hits(p[0], p[1], STEADY)))
    near = [[f for f in fs if f.get("size", 0) <= MAX_FACE and abs(f["x"] - mx) <= STEADY and abs(f["y"] - my) <= STEADY]
            for fs in faces]
    pinned = hits(mx, my, PINNED)
    if not (sum(bool(fs) for fs in near) >= STEADY_SHARE * n or pinned >= max(4, PINNED_SHARE * n)):
        return None
    # A second spot where a face also sits still, nearly as often: the webcam moved during the clip. No single box
    # fits the whole clip, so none is given (the clip uses the safe layout).
    other = [p for p in small if abs(p[0] - mx) > 2 * STEADY or abs(p[1] - my) > 2 * STEADY]
    if other and max(hits(p[0], p[1], PINNED) for p in other) >= max(3, 0.5 * pinned):
        return None
    near = [[f for f in fs if abs(f["x"] - mx) <= PINNED and abs(f["y"] - my) <= PINNED] for fs in near]
    mx = float(np.median([f["x"] for fs in near for f in fs]))
    my = float(np.median([f["y"] for fs in near for f in fs]))
    size = float(np.median([f["size"] for fs in near for f in fs]))
    # 2. what moves: the average change between frames, compared with how much the picture changes as a whole
    stack = np.stack([np.asarray(f, np.float32) for f in frames])
    change = np.abs(np.diff(stack, axis=0)).mean(axis=0)
    level = float(np.median(change))
    moving = change > max(4.0, MOVING * level)
    fh, fw = moving.shape
    # 3. grow a rectangle from the face while the strip it takes in stays still
    half = max(3, int(round(size * fw * 0.75)))
    cx, cy = int(round(mx * fw)), int(round(my * fh))
    x0, x1 = max(0, cx - half), min(fw, cx + half)
    y0, y1 = max(0, cy - half), min(fh, cy + half)
    grew = True
    while grew:
        grew = False
        if x0 > 0 and moving[y0:y1, x0 - 1].mean() <= GROW_STOP:
            x0 -= 1
            grew = True
        if x1 < fw and moving[y0:y1, x1].mean() <= GROW_STOP:
            x1 += 1
            grew = True
        if y0 > 0 and moving[y0 - 1, x0:x1].mean() <= GROW_STOP:
            y0 -= 1
            grew = True
        if y1 < fh and moving[y1, x0:x1].mean() <= GROW_STOP:
            y1 += 1
            grew = True
    # 3b. a still overlay touching the webcam (a counter, a banner) is "not moving" too, so the box can grow into it.
    # The webcam's own border is a straight edge across the whole box in the averaged picture: the box is pulled
    # back to such an edge when one lies near a side (seen: a subscriber counter shown under the webcam).
    x0, y0, x1, y1 = _snap(stack.mean(axis=0), x0, y0, x1, y1)
    # 4. only a box that looks like a webcam overlay, with a moving game around it
    w, h = x1 - x0, y1 - y0
    area = w * h / (fw * fh)
    if not (MIN_AREA <= area <= MAX_AREA) or not (0.5 <= w / max(h, 1) <= 3.0) or w >= 0.9 * fw or h >= 0.9 * fh:
        return None
    if w < CAM_FACE * size * fw:          # hardly bigger than the face: the box did not grow to the webcam's edges, and
        return None                       # the face alone blown up to the full width would look badly zoomed
    rest = np.ones_like(moving)
    rest[y0:y1, x0:x1] = False
    if moving[rest].mean() < 0.3:              # the picture around it hardly moves: no game to tell the box from
        return None
    return [round(x0 / fw, 4), round(y0 / fh, 4), round(w / fw, 4), round(h / fh, 4)]


EDGE = 12.0                  # a step in brightness this big between two rows (or columns) of the averaged picture...
EDGE_SHARE = 0.85            # ...across at least this share of the box is the webcam's border
EDGE_REACH = 0.25            # looked for within this share of the box from each side
EDGE_MIN = 3                 # rows (or columns) of the small map a strip must have to be taken off


def _snap(mean, x0: int, y0: int, x1: int, y1: int) -> tuple:
    """Pull each side of the box in to a straight border lying just inside it, when there is one."""
    w, h = x1 - x0, y1 - y0
    if w < 8 or h < 8:
        return x0, y0, x1, y1
    gy = np.abs(np.diff(mean[y0:y1, x0:x1], axis=0))          # row r: the step between rows r and r+1
    gx = np.abs(np.diff(mean[y0:y1, x0:x1], axis=1))
    rows, cols = (gy > EDGE).mean(axis=1), (gx > EDGE).mean(axis=0)
    ry, rx = max(2, int(h * EDGE_REACH)), max(2, int(w * EDGE_REACH))

    def last(shares, lo, hi):          # the strongest full-width edge in lo..hi, or None
        best = max(range(lo, hi), key=lambda i: shares[i], default=None)
        return best if best is not None and shares[best] >= EDGE_SHARE else None

    b = last(rows, len(rows) - ry, len(rows))                  # near the bottom
    t = last(rows, 1, ry)                                      # near the top (row 0 is the box's own edge)
    r = last(cols, len(cols) - rx, len(cols))
    le = last(cols, 1, rx)
    # only a real strip is taken off (EDGE_MIN rows or more): the webcam's own thin border is trimmed later anyway
    ny1 = y0 + b + 1 if b is not None and h - (b + 1) >= EDGE_MIN else y1
    ny0 = y0 + t + 1 if t is not None and t + 1 >= EDGE_MIN else y0
    nx1 = x0 + r + 1 if r is not None and w - (r + 1) >= EDGE_MIN else x1
    nx0 = x0 + le + 1 if le is not None and le + 1 >= EDGE_MIN else x0
    if nx1 - nx0 < 0.6 * w or ny1 - ny0 < 0.6 * h:             # too much taken off: not a border, a line in the room
        return x0, y0, x1, y1
    return nx0, ny0, nx1, ny1


def together(boxes: list):
    """One box from the boxes found in several stretches of a video: the middle value of each side, so one stretch
    that caught a bit too much (or too little) does not decide. None when there are none."""
    boxes = [b for b in boxes if b]
    if not boxes:
        return None
    a = np.array([[b[0], b[1], b[0] + b[2], b[1] + b[3]] for b in boxes], np.float64)
    x0, y0, x1, y1 = (float(np.median(a[:, i])) for i in range(4))
    return [round(x0, 4), round(y0, 4), round(x1 - x0, 4), round(y1 - y0, 4)]


def _grey_small(img):
    """A frame (colour, BGR) as a small grey picture MAP_W wide, by averaging blocks of pixels."""
    grey = img.astype(np.float32) @ np.array([0.114, 0.587, 0.299], np.float32)
    k = max(1, grey.shape[1] // MAP_W)
    h, w = grey.shape[0] // k * k, grey.shape[1] // k * k
    return grey[:h, :w].reshape(h // k, k, w // k, k).mean(axis=(1, 3))


def _sample(src, start: float, end: float, src_w: int, src_h: int, n: int = SAMPLES):
    """`n` (SAMPLES) small colour frames spread over start..end."""
    from .media import guarded, heavy
    sw = min(SCAN_W, src_w // 2 * 2)
    sh = int(round(sw * src_h / src_w / 2)) * 2
    dur = max(0.5, end - start)
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{start:.2f}", "-t", f"{dur:.2f}", "-i", str(src),
           "-vf", f"fps={n / dur:.5f},scale={sw}:{sh}", "-frames:v", str(n),
           "-pix_fmt", "bgr24", "-f", "rawvideo", "-"]
    cmd, flags = heavy(cmd)
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=flags)
    out, size = [], sw * sh * 3
    try:
        with guarded(p, 120 + 2 * dur):
            while len(out) < n:
                buf = p.stdout.read(size)
                if len(buf) < size:
                    break
                out.append(np.frombuffer(buf, np.uint8).reshape(sh, sw, 3))
    finally:
        p.stdout.close()
        p.kill()
        p.wait(timeout=10)
    return out


def find(src, start: float, end: float, src_w: int, src_h: int, faces=None, samples: int = SAMPLES):
    """The webcam box of a clip, or None when no steady webcam is seen. `faces` finds the faces in one frame
    (default: the face finder of studio/facetrack.py; without its model nothing is found). Never raises."""
    if faces is None:
        from . import facetrack
        if not facetrack.ensure_model():
            return None
        faces = facetrack._faces
    try:
        imgs = _sample(src, start, end, src_w, src_h, samples)
        if len(imgs) < 4:
            return None
        return locate([_grey_small(i) for i in imgs], [faces(i) for i in imgs])
    except Exception:  # noqa: BLE001 - the split is a bonus: any trouble means the safe layout
        return None


def choose(src, start: float, end: float, src_w: int, src_h: int, saved: dict, cached):
    """The boxes one clip uses: {"cam", "game", "how"} with "how" one of "drawn" (drawn by hand on this video),
    "saved" (the studio's own), "found" (looked for in this clip, now or in an earlier version of it), or None when
    there is no steady webcam. A box drawn or saved by a person always wins over one that was looked for."""
    saved = saved or {}
    game = saved.get("game")
    if saved.get("cam"):
        return {"cam": list(saved["cam"]), "game": game, "how": "drawn" if saved.get("how") == "drawn" else "saved"}
    if isinstance(cached, dict) and cached.get("how") == "found":
        try:
            cam = clean_box(cached.get("cam"))
        except ValueError:
            cam = None
        if cam:
            return {"cam": cam, "game": game, "how": "found"}
    cam = find(src, start, end, src_w, src_h)
    return {"cam": cam, "game": game, "how": "found"} if cam else None


# ---------------------------------------------------------------- boxes into pixels

def _even(v) -> int:
    return int(v) // 2 * 2


def _px(box, src_w: int, src_h: int) -> list:
    x, y, w, h = box
    pw, ph = max(2, _even(w * src_w)), max(2, _even(h * src_h))
    pw, ph = min(pw, src_w // 2 * 2), min(ph, src_h // 2 * 2)
    px, py = min(_even(x * src_w), src_w - pw), min(_even(y * src_h), src_h - ph)
    return [max(0, _even(px)), max(0, _even(py)), pw, ph]


def _fit(aspect: float, rx0, ry0, rx1, ry1, src_w, src_h) -> list:
    """The biggest box of `aspect` (width / height) inside a free region, as near the middle of the frame as it goes."""
    gh = min(GAME_H * src_h, ry1 - ry0, (rx1 - rx0) / aspect)
    gw = gh * aspect
    gx = min(max(src_w / 2 - gw / 2, rx0), rx1 - gw)
    gy = min(max(src_h / 2 - gh / 2, ry0), ry1 - gh)
    return [gx, gy, gw, gh]


def _overlap(a, b) -> bool:
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def pixels(boxes: dict, src_w: int, src_h: int, out_w: int, top_h: int, bottom_h: int) -> dict:
    """The boxes in source pixels (even numbers, inside the frame) for the ffmpeg steps: {"cam", "game", "line"}.
    With no saved game box, the game part is the middle of the picture in the bottom part's shape; when the webcam
    sits in that middle, the game part moves to the biggest free side so the face is not shown twice."""
    x, y, w, h = boxes["cam"]
    # trimmed a little on every side: hides the webcam's border and zooms slightly onto the face
    cam = _px([x + CAM_TRIM * w, y + CAM_TRIM * h, w * (1 - 2 * CAM_TRIM), h * (1 - 2 * CAM_TRIM)], src_w, src_h)
    whole = _px(boxes["cam"], src_w, src_h)            # the game part keeps clear of the whole box, border and all
    if boxes.get("game"):
        game = _px(boxes["game"], src_w, src_h)
    else:
        aspect = out_w / bottom_h
        g = _fit(aspect, 0, 0, src_w, src_h, src_w, src_h)
        if _overlap(g, whole):
            cx, cy, cw, ch = whole
            # first: slide the middle aside just past the webcam, keeping its size; else the biggest free side
            slides = [x for x in (cx + cw, cx - g[2]) if 0 <= x <= src_w - g[2]]
            if slides:
                g = [min(slides, key=lambda x: abs(x - g[0])), g[1], g[2], g[3]]
        if _overlap(g, whole):
            cx, cy, cw, ch = whole
            sides = [(cx + cw, 0, src_w, src_h), (0, 0, cx, src_h), (0, cy + ch, src_w, src_h), (0, 0, src_w, cy)]
            fits = [_fit(aspect, *s, src_w, src_h) for s in sides if s[2] - s[0] > 16 and s[3] - s[1] > 16]
            fits = [f for f in fits if f[2] > 0 and f[3] > 0]
            if fits:
                g = max(fits, key=lambda f: f[2] * f[3])
        gw, gh = max(2, min(_even(g[2]), src_w // 2 * 2)), max(2, min(_even(g[3]), src_h // 2 * 2))
        gx, gy = min(math.ceil(g[0] / 2) * 2, src_w - gw), min(math.ceil(g[1] / 2) * 2, src_h - gh)
        game = [max(0, _even(gx)), max(0, _even(gy)), gw, gh]
    return {"cam": cam, "game": game, "line": bool(boxes.get("line"))}
