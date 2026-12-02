"""The edit plan of a clip: which stretches of the source are kept, and how fast they play.

A clip used to be one unbroken stretch of the video. With an edit plan it is a list of kept stretches
("segments") played back to back, so dead air between sentences is gone, optionally a little faster. The
renderer (studio/render.py) builds the picture, the sound and the captions from the same plan, so they always
agree. Every later editing feature (zooms, music, sound effects, cutting a line out by hand) adds a field here.

Pauses are only cut where BOTH are true: nobody is saying a word there (the word timings) and the sound really
is quiet there (measured). A laugh, a crowd or a game sound with no words is loud, so it is never cut.

Each person sets how their new clips are edited on the "Auto edit" page; it is kept in their own folder
(edit.json). A video remembers the settings it started with, so a clip looks the same when it is made again."""
import json
import os
import subprocess

import numpy as np

from . import atomic, config, ctx
from .media import NO_WINDOW, heavy  # noqa: F401

DEFAULTS = {"tight": True, "speed": 1.0}
SPEEDS = (1.0, 1.05, 1.1, 1.15, 1.2)

FRAME = 0.02            # the sound is measured in steps of this many seconds
QUIET_BELOW = 26.0      # quiet = this many dB under the clip's loud level (its 90th percentile)
MIN_PAUSE = 0.55        # shorter pauses are left alone: they are the rhythm of speech
BREATH = 0.14           # kept on each side of a cut, so words never sound clipped (word timings are ±0.15 s)
WORD_PAD = 0.10         # never cut closer than this to a word
MIN_KEEP = 0.30         # a kept stretch shorter than this is joined to its neighbour
MAX_CUT_SHARE = 0.45    # more than this much of a clip being "pauses" means the measuring is wrong: cut nothing


def clean(d) -> dict:
    """Only known settings, each a sensible value."""
    d = d if isinstance(d, dict) else {}
    out = dict(DEFAULTS)
    if "tight" in d:
        out["tight"] = bool(d["tight"])
    if "speed" in d:
        try:
            v = round(float(d["speed"]), 2)
        except (TypeError, ValueError):
            raise ValueError("That speed isn't valid.")
        if v not in SPEEDS:
            raise ValueError("Pick one of the listed speeds.")
        out["speed"] = v
    return out


def _path(uid=None):
    return config.user_dir(uid or ctx.uid()) / "edit.json"


def prefs(uid=None) -> dict:
    """How this person's new clips are edited."""
    try:
        return clean(json.loads(_path(uid).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return dict(DEFAULTS)


def save(body, uid=None) -> dict:
    new = clean({**prefs(uid), **(body if isinstance(body, dict) else {})})
    p = _path(uid)
    p.parent.mkdir(parents=True, exist_ok=True)
    atomic.write_json(p, new)
    return new


# ---------------------------------------------------------------- measuring the sound
def levels(src, start: float, end: float) -> np.ndarray:
    """How loud the clip is, in dB, for every 20 ms. Empty when the sound cannot be read."""
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{start:.2f}", "-t", f"{end - start:.2f}", "-i", str(src), "-vn",
           "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"]
    try:
        cmd, flags = heavy(cmd)
        p = subprocess.run(cmd, capture_output=True, creationflags=flags, timeout=300)
    except (OSError, subprocess.TimeoutExpired):
        return np.zeros(0, dtype=np.float32)
    if p.returncode != 0 or len(p.stdout) < 3200:
        return np.zeros(0, dtype=np.float32)
    x = np.frombuffer(p.stdout[: len(p.stdout) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768.0
    step = int(16000 * FRAME)
    n = len(x) // step
    rms = np.sqrt((x[: n * step].reshape(n, step) ** 2).mean(axis=1) + 1e-10)
    return (20 * np.log10(rms)).astype(np.float32)


def quiet_spans(db: np.ndarray) -> list:
    """The stretches where the sound is quiet, as (from, to) in seconds from the start of the clip."""
    if len(db) < 25:
        return []
    low = db < float(np.percentile(db, 90)) - QUIET_BELOW
    out, a = [], None
    for i, q in enumerate(low):
        if q and a is None:
            a = i
        elif not q and a is not None:
            out.append((a * FRAME, i * FRAME))
            a = None
    if a is not None:
        out.append((a * FRAME, len(low) * FRAME))
    return out


# ---------------------------------------------------------------- the plan
def tighten(words: list, dur: float, quiet: list) -> list:
    """The kept stretches of a clip `dur` seconds long, as [[from, to], ...] in seconds from its start, with the
    pauses taken out. `words` are the clip's words ({"s", "e"}, seconds from its start); `quiet` from quiet_spans.
    One stretch covering everything when there is nothing worth cutting."""
    whole = [[0.0, round(dur, 3)]]
    said = sorted((max(0.0, w["s"] - WORD_PAD), min(dur, w["e"] + WORD_PAD)) for w in words if w["e"] > 0 and w["s"] < dur)
    cuts = []
    for a, b in quiet:
        a, b = max(0.0, a), min(dur, b)
        for s, e in said:                       # a pause never reaches into a word
            if e <= a or s >= b:
                continue
            if s <= a < e:
                a = e
            elif s < b <= e:
                b = s
            elif a < s and e < b:               # a word inside the quiet stretch (a whisper): keep everything from it on
                b = s
        if a > 0:
            a += BREATH                         # the clip's own first moment needs no breath before it
        if b < dur:
            b -= BREATH
        if b - a >= MIN_PAUSE - 2 * BREATH:
            cuts.append((a, b))
    if not cuts:
        return whole
    cuts.sort()
    keep, at = [], 0.0
    for a, b in cuts:
        if a > at:
            keep.append([at, a])
        at = max(at, b)
    if at < dur:
        keep.append([at, dur])
    merged = []
    for seg in keep:                            # a sliver between two cuts is not worth a jump
        if merged and (seg[1] - seg[0] < MIN_KEEP or merged[-1][1] - merged[-1][0] < MIN_KEEP):
            merged[-1][1] = seg[1]
        else:
            merged.append(seg)
    kept = sum(b - a for a, b in merged)
    if len(merged) < 2 and kept >= dur - 0.05 or dur - kept > dur * MAX_CUT_SHARE or kept < 3:
        return whole
    return [[round(a, 3), round(b, 3)] for a, b in merged]


class Timeline:
    """Where a moment of the uncut clip lands in the finished one."""

    def __init__(self, segments: list, speed: float = 1.0, whole: float = None):
        self.segments, self.speed, self.whole = segments, speed, whole
        self._at, t = [], 0.0
        for a, b in segments:
            self._at.append(t)
            t += b - a
        self.kept = t
        self.dur = t / speed

    def at(self, t: float) -> float:
        """Seconds into the finished clip. A moment that was cut out lands where the cut is."""
        for (a, b), base in zip(self.segments, self._at):
            if t < a:
                return base / self.speed
            if t <= b:
                return (base + t - a) / self.speed
        return self.dur

    def words(self, words: list) -> list:
        out = []
        for w in words:
            s, e = self.at(w["s"]), self.at(w["e"])
            if e - s >= 0.02:
                out.append(dict(w, s=round(s, 3), e=round(e, 3)))
        return out

    @property
    def plain(self) -> bool:
        # one piece at normal speed is only "nothing to do" when that piece is the whole clip: silence trimmed off
        # the start or the end is a cut like any other (it used to be planned but never made)
        return len(self.segments) == 1 and self.speed == 1.0 and not trimmed(self.segments, self.whole)


def plan(src, start: float, end: float, words: list, edit) -> dict:
    """The edit plan for one clip: {"segments", "speed"}. `words` in seconds of the source. Never raises: a clip
    that cannot be measured is simply made the way it always was."""
    edit = edit if isinstance(edit, dict) else {}
    dur = end - start
    segments = [[0.0, round(dur, 3)]]
    if edit.get("tight"):
        try:
            near = [{"s": w["s"] - start, "e": w["e"] - start} for w in words]
            segments = tighten(near, dur, quiet_spans(levels(src, start, end)))
        except Exception as e:  # noqa: BLE001
            print(f"Pauses not removed: {str(e)[:160]}", flush=True)
    f = config.OUT_FPS                           # every cut on a frame, so picture and sound stay exactly in step
    segments = [[round(round(a * f) / f, 4), round(round(b * f) / f, 4)] for a, b in segments]
    segments = [s for s in segments if s[1] > s[0]]
    speed = edit.get("speed") if edit.get("speed") in SPEEDS else 1.0
    return {"segments": segments, "speed": speed, "whole": round(round(dur * f) / f, 4)}


def trimmed(segments: list, whole) -> bool:
    """Is something cut off the start or the end of the clip (`whole`: its uncut length, when known)?"""
    if not segments:
        return False
    return segments[0][0] > 0.001 or (whole is not None and segments[-1][1] < whole - 0.02)


def filters(p: dict, fps: int) -> tuple:
    """The ffmpeg steps that apply a plan: (picture, sound), each empty when there is nothing to do. The picture
    step expects frames at a steady `fps`."""
    v, a = [], []
    if len(p["segments"]) > 1 or trimmed(p["segments"], p.get("whole")):
        sel = "+".join(f"gte(t,{s - 0.001:.4f})*lt(t,{e - 0.001:.4f})" for s, e in p["segments"])
        v += [f"select='{sel}'", f"setpts=N/{fps}/TB"]
        a += [f"aselect='{sel}'", "asetpts=N/SR/TB"]
    if p["speed"] != 1.0:
        v += [f"setpts=PTS/{p['speed']}", f"fps={fps}"]
        a += [f"atempo={p['speed']}"]
    return ",".join(v), ",".join(a)
