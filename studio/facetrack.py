"""Follow the speaker: finds the faces in a clip, works out who is talking, and turns that into a calm 9:16 crop
path that cuts to whoever speaks.

How it works, in plain steps:
1. Small frames are read from the clip, several per second (fast: no full-size decoding is kept).
2. Faces are found in each frame with YuNet, OpenCV's small neural-network face detector (a 230 KB model fetched
   once by `python -m studio.fetch_model`). Each face is followed from frame to frame, so the tracker knows
   "the person on the left" and "the person on the right" as two people.
3. For every person the mouth is watched: a small picture of the mouth, lined up on the face, is compared with
   the one from the frame before. A mouth that keeps changing while words are being said belongs to the speaker.
   The same is measured around the eyes, which do not move when talking, to cancel out head movement and noise.
4. The camera stays on one person until someone else has clearly been the one talking for a moment, then cuts
   to them, the way an editor would. It never flicks back and forth: every shot lasts a little while.
5. Within a shot the camera only moves when the face really moves (a dead zone), and then glides there, like a
   camera operator, instead of shaking with every head turn.
6. The path becomes a crop expression ffmpeg follows frame by frame.

If nobody's mouth can be read (faces too small, a voice-over), the biggest face is followed, as before. If
OpenCV is missing, or there is no face for most of the clip (a game, a screen share), this says so and the clip
is made with the blurred-fill layout instead."""
import subprocess
import threading

import numpy as np

from . import config
from .media import NO_WINDOW

FACE_MODEL = config.MODELS_DIR / "face_detection_yunet_2023mar.onnx"
FACE_MODEL_URL = ("https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/"
                  "face_detection_yunet/face_detection_yunet_2023mar.onnx")
MIN_CONFIDENCE = 0.6

SAMPLE_FPS = 8.0          # frames looked at per second of clip: enough to see a mouth open and close
SCAN_W = 960              # width those frames are shrunk to before looking for faces (wide enough to read a mouth)
MIN_FACE_SHARE = 0.45     # a face must be seen in at least this share of frames, else no tracking
DEAD_ZONE = 0.07          # the camera ignores moves smaller than this share of the source width
SETTLE = 0.6              # seconds a face must stay in its new place before the camera follows
GLIDE = 0.55              # seconds the camera takes to glide to the new place

SAME_PERSON = 0.11        # a face this close (share of the width) to where a person was is that person
LOST_AFTER = 1.0          # seconds a person may be unseen before a face there counts as someone new
MIN_SEEN = 0.5            # seconds a face must be on screen to count as a person at all
SCENE_CHANGE = 30.0       # how different two frames in a row must be (0..255) to be a new camera shot in the source
JUMPY = 0.45              # eyes that "moved" this much mean the picture changed, not that someone spoke
TALK_WINDOW = 0.6         # seconds either side over which mouth movement is averaged
TALK_LEAD = 1.5           # the other person must be moving their mouth this many times more to take over
TALK_FLOOR = 0.012        # ...and at least this much: below it nobody's mouth is really moving
SWITCH_AFTER = 0.75       # seconds someone else must have been the one talking before the camera cuts
MIN_SHOT = 1.6            # seconds a shot lasts at least
CUT_DISTANCE = 0.16       # people closer together than this share of the width share one shot: glide, no cut
PATCH = (20, 14)          # the mouth and eye pictures are shrunk to this many pixels

_local = threading.local()      # one detector per thread: several clips can render at once


def available() -> bool:
    try:
        import cv2
        return hasattr(cv2, "FaceDetectorYN") and FACE_MODEL.is_file()
    except Exception:  # noqa: BLE001
        return False


_fetch_lock = threading.Lock()
_fetch_tried = [0.0]
AUTO_FETCH = False       # switched on by the running server or worker (studio/jobs.py), never by a test or a script


def ensure_model() -> bool:
    """The face model, fetched by itself the first time a framing needs it (about 230 KB; tried at most once every ten
    minutes, so a server without internet is never held up). True when the face finder can be used."""
    if available():
        return True
    import time
    with _fetch_lock:
        if available():
            return True
        if not AUTO_FETCH or time.time() - _fetch_tried[0] < 600:
            return False
        _fetch_tried[0] = time.time()
        try:
            FACE_MODEL.parent.mkdir(parents=True, exist_ok=True)
            fetch_model()
        except Exception as e:  # noqa: BLE001
            print(f"The face model could not be fetched ({str(e)[:120]}): Facecam split and Follow speaker use Soft fill.", flush=True)
    return available()


def fetch_model():
    """Download the face model once (about 230 KB). Called by `python -m studio.fetch_model`."""
    if FACE_MODEL.is_file():
        return
    import urllib.request
    tmp = FACE_MODEL.with_suffix(".part")
    urllib.request.urlretrieve(FACE_MODEL_URL, tmp)
    if tmp.stat().st_size < 100_000:          # an error page, not the model
        tmp.unlink()
        raise RuntimeError("The face model did not download correctly.")
    tmp.replace(FACE_MODEL)


def _detector(w: int, h: int):
    import cv2
    det = getattr(_local, "det", None)
    if det is None:
        det = _local.det = cv2.FaceDetectorYN.create(str(FACE_MODEL), "", (w, h), MIN_CONFIDENCE, 0.3, 50)
    det.setInputSize((w, h))
    return det


def _frames(src, start: float, end: float, src_w: int, src_h: int):
    """Small colour frames (numpy arrays, BGR) from start to end, SAMPLE_FPS per second, one at a time so a long
    clip never sits in memory whole."""
    h = int(round(SCAN_W * src_h / src_w / 2)) * 2
    from .media import guarded, heavy, main_video
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{start:.2f}", "-t", f"{end - start:.2f}", "-i", str(src),
           "-map", main_video(src), "-vf", f"fps={SAMPLE_FPS},scale={SCAN_W}:{h}",
           "-pix_fmt", "bgr24", "-f", "rawvideo", "-"]
    size = SCAN_W * h * 3
    cmd, flags = heavy(cmd)
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=flags)
    try:
        with guarded(p, 300 + 4 * max(0.0, end - start)):     # a stuck scan is stopped; a clip's scan takes seconds
            while True:
                buf = p.stdout.read(size)
                if len(buf) < size:
                    break
                yield np.frombuffer(buf, np.uint8).reshape(h, SCAN_W, 3)
    finally:
        p.stdout.close()
        p.kill()
        p.wait(timeout=10)


def _patch(grey, cx: float, cy: float, w: float, h: float):
    """A small, evened-out picture of one part of a face, or None when it is too small or off the frame."""
    import cv2
    x0, y0, x1, y1 = int(cx - w / 2), int(cy - h / 2), int(cx + w / 2), int(cy + h / 2)
    if x1 - x0 < 6 or y1 - y0 < 4 or x0 < 0 or y0 < 0 or x1 > grey.shape[1] or y1 > grey.shape[0]:
        return None
    p = cv2.resize(grey[y0:y1, x0:x1], PATCH, interpolation=cv2.INTER_AREA).astype(np.float32)
    return (p - p.mean()) / (p.std() + 6.0)        # brightness and contrast changes do not count as movement


def _faces(img) -> list:
    """Every face in a frame: {"x", "y", "size"} as shares of the frame, plus small pictures of the mouth and of
    the eyes ("mouth", "eyes"; None when the face is too small to read)."""
    import cv2
    h, w = img.shape[:2]
    _, rows = _detector(w, h).detect(img)
    if rows is None:
        return []
    grey, out = None, []
    for r in rows:
        x, y, fw, fh = r[:4]
        if r[-1] < MIN_CONFIDENCE or fw < w / 45:
            continue
        face = {"x": float((x + fw / 2) / w), "y": float((y + fh / 2) / h), "size": float(fw / w), "mouth": None, "eyes": None}
        if len(r) >= 15:
            if grey is None:
                grey = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            (ex0, ey0), (ex1, ey1), (mx0, my0), (mx1, my1) = r[4:6], r[6:8], r[10:12], r[12:14]
            eye_gap = float(np.hypot(ex1 - ex0, ey1 - ey0))
            if eye_gap >= 9:                                         # smaller than this, a mouth is a few pixels
                face["mouth"] = _patch(grey, (mx0 + mx1) / 2, (my0 + my1) / 2 + 0.12 * eye_gap, 1.05 * eye_gap, 0.75 * eye_gap)
                face["eyes"] = _patch(grey, (ex0 + ex1) / 2, (ey0 + ey1) / 2, 1.5 * eye_gap, 0.5 * eye_gap)
        out.append(face)
    return out


def _thumb(img):
    """A tiny grey copy of a frame, to notice when the source cuts to another camera."""
    import cv2
    return cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (32, 18), interpolation=cv2.INTER_AREA).astype(np.float32)


def _scan(frames):
    """Look at every frame once: the faces in it, and whether the source cut to another shot just before it."""
    per_frame, breaks, prev = [], set(), None
    for img in frames:
        t = _thumb(img)
        if prev is not None and float(np.abs(t - prev).mean()) > SCENE_CHANGE:
            breaks.add(len(per_frame))
        prev = t
        per_frame.append(_faces(img))
    return per_frame, breaks


def _follow(per_frame: list, breaks=()) -> list:
    """Join the faces of each frame into people. Returns one dict per person: "x" and "size" (frame number ->
    value), "talk" (frame number -> how much the mouth moved since the frame before) and "last" (the last frame
    they were seen in). When the source cuts to another shot, everyone in it is somebody new."""
    people, live, lost = [], [], int(round(LOST_AFTER * SAMPLE_FPS))
    for i, faces in enumerate(per_frame):
        if i in breaks:
            live = []
        free = [p for p in live if i - p["last"] <= lost]
        for f in sorted(faces, key=lambda f: -f["size"]):
            near = [p for p in free if abs(p["at"] - f["x"]) < SAME_PERSON + f["size"] / 2]
            p = min(near, key=lambda p: abs(p["at"] - f["x"])) if near else None
            if p is None:
                p = {"x": {}, "size": {}, "talk": {}, "last": -99, "at": f["x"], "mouth": None, "eyes": None}
                people.append(p)
                live.append(p)
            else:
                free.remove(p)
            if p["last"] == i - 1 and f["mouth"] is not None and p["mouth"] is not None and f["eyes"] is not None and p["eyes"] is not None:
                moved = float(np.abs(f["mouth"] - p["mouth"]).mean())
                still = float(np.abs(f["eyes"] - p["eyes"]).mean())
                if still < JUMPY:                                    # otherwise the whole face changed: not speech
                    p["talk"][i] = max(0.0, moved - 1.2 * still)     # what the mouth did beyond what the whole head did
            p["x"][i], p["size"][i] = f["x"], f["size"]
            p.update(last=i, at=f["x"], mouth=f["mouth"], eyes=f["eyes"])
    return people


def _speech(n: int, words, start: float) -> np.ndarray:
    """True for every frame during which a word is being said. With no words to go by, every frame counts."""
    if not words:
        return np.ones(n, bool)
    on = np.zeros(n, bool)
    for w in words:
        a, b = int((w["s"] - start - 0.1) * SAMPLE_FPS), int((w["e"] - start + 0.1) * SAMPLE_FPS) + 1
        on[max(0, a):max(0, min(n, b))] = True
    return on if on.any() else np.ones(n, bool)


def _talking(p: dict, n: int, speech: np.ndarray) -> np.ndarray:
    """How much this person's mouth is moving around each frame (averaged over a short window, words only).
    -1 where they are not on screen."""
    raw = np.full(n, np.nan)
    for i, v in p["talk"].items():
        if speech[i]:
            raw[i] = v
    k = int(round(TALK_WINDOW * SAMPLE_FPS))
    out = np.full(n, -1.0)
    for i in range(n):
        if not any(j in p["x"] for j in range(max(0, i - 2), min(n, i + 3))):
            continue
        win = raw[max(0, i - k): i + k + 1]
        seen = win[~np.isnan(win)]
        out[i] = float(seen.mean()) if len(seen) >= 2 else 0.0
    return out


def _direct(people: list, n: int, speech: np.ndarray):
    """Who the camera is on in every frame: (person per frame, or None before anyone appears; [frame numbers
    where it changes person])."""
    talk = [_talking(p, n, speech) for p in people]
    ahead = int(round(1.5 * SAMPLE_FPS))
    need, shot, wait = int(round(SWITCH_AFTER * SAMPLE_FPS)), int(round(MIN_SHOT * SAMPLE_FPS)), int(round(0.4 * SAMPLE_FPS))

    def here(k, i):                                # on screen at this frame, or a moment either side of it
        return any(j in people[k]["x"] for j in range(i - 1, i + 2))

    def best_of(ks, i):
        """Of these people, the one talking most over the next moment; the biggest face if nobody clearly is."""
        def said(k):
            t = talk[k][i:i + ahead]
            t = t[t >= 0]
            return float(t.mean()) if len(t) else 0.0

        def size(k):
            got = [people[k]["size"][j] for j in range(i, i + ahead) if j in people[k]["size"]]
            return float(np.mean(got)) if got else 0.0
        top = max(ks, key=said)
        return top if said(top) >= TALK_FLOOR else max(ks, key=size)

    who, cuts = [], []
    cur, since, streak, streak_k = None, 0, 0, None
    for i in range(n):
        seen = [k for k in range(len(people)) if here(k, i) and people[k]["last"] >= i]
        if cur is None or i > people[cur]["last"] or (not here(cur, i) and i - max(j for j in people[cur]["x"] if j <= i) > wait):
            if seen:                               # nobody yet, or the person on camera is gone: go to who is there
                new = best_of(seen, i)
                if cur is not None:
                    cuts.append(i)
                cur, since, streak, streak_k = new, i, 0, None
            who.append(cur)
            continue
        others = [k for k in seen if k != cur]
        best = max(others, key=lambda k: talk[k][i]) if others else None
        if (best is not None and speech[i] and talk[best][i] >= TALK_FLOOR
                and talk[best][i] > TALK_LEAD * max(talk[cur][i], 0.0) + 0.004):
            streak = streak + 1 if streak_k == best else 1
            streak_k = best
        elif speech[i]:
            streak, streak_k = 0, None
        if streak_k is not None and streak >= need and i - since >= shot:
            at = max(since + shot, i - streak + 1)             # cut back at the moment they started talking
            for j in range(at, i):
                who[j] = streak_k
            cuts.append(at)
            cur, since, streak, streak_k = streak_k, at, 0, None
        who.append(cur)
    return who, cuts


def _pick(per_frame: list, words=None, start: float = 0.0, breaks=()):
    """One x (0..1) per frame for the person the camera should be on (None where they are not seen), the frame
    numbers where it cuts from one person to another, and how many people were followed."""
    n = len(per_frame)
    people = [p for p in _follow(per_frame, breaks) if len(p["x"]) >= max(2, int(MIN_SEEN * SAMPLE_FPS))]
    if not people:
        return [None] * n, [], 0
    who, cuts = _direct(people, n, _speech(n, words, start))
    xs = [people[k]["x"].get(i) if k is not None else None for i, k in enumerate(who)]
    real = []
    for c in cuts:                                  # people close together share a shot: glide, do not cut
        before = next((xs[j] for j in range(c - 1, -1, -1) if xs[j] is not None), None)
        after = next((xs[j] for j in range(c, n) if xs[j] is not None), None)
        if before is not None and after is not None and abs(after - before) >= CUT_DISTANCE:
            real.append(c)
    return xs, real, len({k for k in who if k is not None})


def _fill(xs: list) -> np.ndarray:
    known = [i for i, x in enumerate(xs) if x is not None]
    return np.array([xs[min(known, key=lambda k: abs(k - i))] for i in range(len(xs))], dtype=float)


def _glide(a: np.ndarray, t0: float) -> list:
    """One shot: remove one-frame jumps, then hold-and-glide like a calm camera operator."""
    n = len(a)
    if n >= 5:                                           # median of 5: a single wrong detection disappears
        pad = np.pad(a, 2, mode="edge")
        a = np.array([np.median(pad[i:i + 5]) for i in range(n)])
    step = 1.0 / SAMPLE_FPS
    settle = max(1, int(round(SETTLE / step)))
    cam = float(np.median(a[:max(1, min(n, settle))]))
    keys = [(t0, cam)]
    i = 0
    while i < n:
        if abs(a[i] - cam) > DEAD_ZONE and i + settle <= n and all(abs(a[k] - cam) > DEAD_ZONE for k in range(i, i + settle)):
            target = float(np.median(a[i:i + settle]))
            t = t0 + i * step
            keys.append((t, cam))                        # hold until here...
            keys.append((t + GLIDE, target))             # ...then glide
            cam = target
            i += settle
            continue
        i += 1
    return keys


def _smooth(xs: list, cuts=()) -> list:
    """Fill gaps, then smooth each shot by itself: the camera glides within a shot and jumps at a cut.
    Returns [(time in seconds, x 0..1), ...] keyframes."""
    n, step = len(xs), 1.0 / SAMPLE_FPS
    edges = [0] + [c for c in sorted(set(cuts)) if 0 < c < n] + [n]
    keys = []
    for a, b in zip(edges, edges[1:]):
        part = xs[a:b]
        if all(x is None for x in part):
            continue
        shot = _glide(_fill(part), a * step)
        end = b * step
        shot = [(min(t, end - 0.002), x) for t, x in shot]
        if keys:                                         # the cut: hold the old shot to the last instant, then jump
            keys.append((max(keys[-1][0] + 0.001, a * step - 0.002), keys[-1][1]))
        keys += shot
        if b < n:
            keys.append((end - 0.002, shot[-1][1]))
    out = []
    for t, x in keys:                                    # times must only go forward
        if out and t <= out[-1][0]:
            t = out[-1][0] + 0.001
        out.append((t, x))
    return out


def _expr(keys: list, x_max: int, src_w: int, crop_w: int) -> str:
    """A crop x expression: linear glides between keyframes, clamped inside the frame."""
    def px(x):
        return int(min(max(x * src_w - crop_w / 2, 0), x_max))
    pts = [(round(t, 3), px(x)) for t, x in keys]
    out = [(pts[0])]
    for p in pts[1:]:                                    # drop keyframes that change nothing
        if p[0] > out[-1][0] and (p[1] != out[-1][1] or p is pts[-1]):
            out.append(p)
    if len(out) == 1:
        return str(out[0][1])
    expr = str(out[-1][1])
    for (t0, x0), (t1, x1) in reversed(list(zip(out, out[1:]))):
        seg = str(x0) if x0 == x1 else f"{x0}+({x1 - x0})*(t-{t0})/{max(t1 - t0, 0.001):.3f}"
        expr = f"if(lt(t,{t1}),{seg},{expr})"
    return f"if(lt(t,{out[0][0]}),{out[0][1]},{expr})"


def plan(src, start: float, end: float, src_w: int, src_h: int, words=None):
    """The crop for a speaker-following clip, or None to fall back to the blurred fill. Returns {"w", "h", "x"}
    (x is an ffmpeg expression), plus what the editor shows: "keys" (the camera path as [seconds, left edge as a
    share of the room to move]), "people" (how many were followed) and "cuts" (the seconds where it cuts).
    `words` are the words said, with times on the source's clock, so mouth movement only counts while someone
    is talking."""
    if not ensure_model() or src_w <= src_h:
        return None
    crop_w = int(src_h * 9 / 16) // 2 * 2
    if crop_w >= src_w:
        return None
    try:
        per_frame, breaks = _scan(_frames(src, start, end, src_w, src_h))
        if len(per_frame) < 2:
            return None
        xs, cuts, people = _pick(per_frame, words, start, breaks)
    except Exception:  # noqa: BLE001 - tracking is a bonus: any trouble means the safe layout
        return None
    if sum(x is not None for x in xs) < MIN_FACE_SHARE * len(xs):
        return None
    keys = _smooth(xs, cuts)
    room = src_w - crop_w
    left = lambda x: round(min(max(x * src_w - crop_w / 2, 0), room) / room, 4)      # noqa: E731
    return {"w": crop_w, "h": src_h // 2 * 2, "x": _expr(keys, room, src_w, crop_w),
            "keys": [[round(t, 3), left(x)] for t, x in keys], "people": people,
            "cuts": [round(c / SAMPLE_FPS, 2) for c in cuts]}
