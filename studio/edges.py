"""Clean clip edges: every clip starts and ends cleanly, never in the middle of a word.

- **Start**: at the end of the pause before the first word, with a little lead-in, never cutting into a word. A start
  in the middle of a sentence moves (a few seconds at most) to the pause before that sentence.
- **End**: inside a real pause after a finished sentence, preferring a breath of half a second or more. When the whole
  passage ends in a long pause a few seconds later, the clip runs on to it.
- **A question at the end** with too little answer after it is cut off: it opens the next topic, not this one.
- **Neighbouring clips** of the same video never overlap afterwards, and the studio's shortest and longest lengths
  are kept (when the best edges would break them, the closest edges that keep them are used).

Pauses are measured in the sound itself, the way ffmpeg's `silencedetect` does (studio/timing.py has the values),
and read together with the word times from speech-to-text: the words say what was said and where a sentence ends,
the measured quiet says exactly where nobody is speaking. Without the sound (or where music never goes quiet), the
gaps between words are used instead.

Used for clips picked by the AI, picked without it, and live clips. Clips a person cut by hand are never touched.
"""
from bisect import bisect_left, bisect_right
import re

import numpy as np

from . import timing as T

SR = 16000
_END = re.compile(r"[.!?…。？！۔।]+[\"'”’)\]]*$")   # . ! ? ... and Urdu/Hindi full stops
_QUESTION = re.compile(r"[?？؟][\"'”’)\]]*$")                      # ? and the Arabic-script one


# ---------------------------------------------------------------- measuring pauses in the sound

def quiet_frames(samples, sr: int = SR) -> np.ndarray:
    """One True/False per short step of sound (timing.EDGE_FRAME): True when even its loudest moment is quieter than
    the pause level. Like silencedetect, it looks at the loudest point, so a word that is quiet on average still counts
    as speech."""
    x = np.asarray(samples)
    scale = 32768.0 if x.dtype == np.int16 else 1.0
    step = max(1, int(round(sr * T.EDGE_FRAME)))
    n = len(x) // step
    limit = 10 ** (T.EDGE_SILENCE_DB / 20) * scale
    out = np.zeros(n, dtype=bool)
    chunk = step * 6000                                  # a minute at a time, so a long video never needs much memory
    for a in range(0, n * step, chunk):
        part = x[a:min(a + chunk, n * step)]
        out[a // step:a // step + len(part) // step] = np.abs(part.astype(np.float32)).reshape(-1, step).max(axis=1) < limit
    return out


def pauses_from_quiet(quiet, offset: float = 0.0) -> list:
    """The quiet stretches at least timing.EDGE_SILENCE_MIN long, as (from, to) in seconds (plus `offset`)."""
    q = np.asarray(quiet, dtype=bool)
    if not len(q):
        return []
    d = np.diff(np.concatenate(([0], q.astype(np.int8), [0])))
    need = int(round(T.EDGE_SILENCE_MIN / T.EDGE_FRAME))
    return [(round(float(offset + a * T.EDGE_FRAME), 3), round(float(offset + b * T.EDGE_FRAME), 3))
            for a, b in zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)) if b - a >= need]


def find_pauses(samples, sr: int = SR, offset: float = 0.0) -> list:
    """The pauses in a piece of sound (16-bit or -1..1 numbers), as (from, to) seconds plus `offset`."""
    return pauses_from_quiet(quiet_frames(samples, sr), offset)


class QuietTrack:
    """The pauses of a live recording, kept as it arrives: one byte per short step (about 1 MB for 3 hours), so the
    sound itself does not have to be kept to place the edges of a live clip later."""

    def __init__(self, sr: int = SR):
        self.sr = sr
        self.flags = bytearray()
        self._rest = np.zeros(0, dtype=np.int16)          # the last few samples that did not fill a whole step yet

    def add(self, samples):
        x = np.concatenate((self._rest, np.asarray(samples, dtype=np.int16)))
        step = max(1, int(round(self.sr * T.EDGE_FRAME)))
        n = len(x) // step * step
        self.flags += quiet_frames(x[:n], self.sr).astype(np.uint8).tobytes()
        self._rest = x[n:].copy()

    def seconds(self) -> float:
        """How much of the recording has been measured so far."""
        return len(self.flags) * T.EDGE_FRAME

    def pauses(self, lo: float, hi: float) -> list:
        a, b = max(0, int(lo / T.EDGE_FRAME)), max(0, int(hi / T.EDGE_FRAME) + 1)
        return pauses_from_quiet(np.frombuffer(bytes(self.flags[a:b]), dtype=np.uint8).astype(bool), a * T.EDGE_FRAME)


# ---------------------------------------------------------------- placing the edges

class _Speech:
    """The words of a stretch of video and its measured pauses, with the questions the edges are placed by."""

    def __init__(self, words, pauses, duration):
        self.w = sorted((w for w in words if isinstance(w, dict) and float(w.get("e", 0)) >= float(w.get("s", 0))),
                        key=lambda w: w["s"])
        self.starts = [w["s"] for w in self.w]
        self.ends = [w["e"] for w in self.w]
        self.measured = pauses is not None
        self.p = sorted((float(a), float(b)) for a, b in (pauses or []) if b > a)
        self.p_from = [a for a, _ in self.p]
        self.duration = float(duration) if duration else (self.ends[-1] + 1.0 if self.ends else 0.0)
        n_end = sum(1 for w in self.w if _END.search(str(w.get("w", "")).strip()))
        self.punctuated = n_end > 0 and n_end * 40 >= len(self.w)     # at least one sentence end per 40 words
        self._gaps = {}

    def gap(self, i: int) -> tuple:
        """The pause after word i (i = -1: before the first word): (from, to, measured length, word gap). From and to
        are the measured quiet where there is some, otherwise the gap between the words."""
        if i in self._gaps:
            return self._gaps[i]
        a = self.w[i]["e"] if i >= 0 else max(0.0, self.w[0]["s"] - 2.0)
        b = self.w[i + 1]["s"] if i + 1 < len(self.w) else self.duration
        g = max(0.0, b - a)
        if not self.measured:
            out = (a, max(a, b), g, g)
        else:
            lo, hi = a - T.EDGE_WORD_SLACK, b + T.EDGE_WORD_SLACK        # word times may be a little off the sound
            best = None
            for k in range(max(0, bisect_right(self.p_from, lo) - 1), bisect_right(self.p_from, hi)):
                pa, pb = max(self.p[k][0], lo), min(self.p[k][1], hi)
                if pb - pa > 0 and (best is None or pb - pa > best[1] - best[0]):
                    best = (pa, pb)
            out = (best[0], best[1], best[1] - best[0], g) if best else (a, max(a, b), 0.0, g)
        self._gaps[i] = out
        return out

    def finished(self, i: int) -> bool:
        """Does a sentence end with word i? Punctuation says so; speech-to-text without punctuation (some languages)
        is read by its pauses instead: a clear breath ends a sentence."""
        if i < 0:
            return True
        if _END.search(str(self.w[i].get("w", "")).strip()):
            return True
        return not self.punctuated and max(self.gap(i)[2], 0 if self.measured else self.gap(i)[3]) >= T.EDGE_BREATH

    def question(self, i: int) -> bool:
        return bool(_QUESTION.search(str(self.w[i].get("w", "")).strip()))

    def end_rank(self, i: int) -> int:
        """How good a place the pause after word i is to end a clip: 0 is best, 6 is "between two words at least"."""
        _, _, m, g = self.gap(i)
        fin = self.finished(i)
        if fin and m >= T.EDGE_BREATH:
            return 0                         # a finished sentence, then a real breath
        if fin and m >= T.EDGE_SILENCE_MIN:
            return 1                         # a finished sentence, then a short pause
        if fin and g >= T.EDGE_BREATH:
            return 2                         # finished, and the words stop, but music or noise goes on underneath
        if fin and g >= T.EDGE_SILENCE_MIN:
            return 3
        if m >= T.EDGE_BREATH:
            return 4                         # a clear pause in the middle of a sentence
        if m >= T.EDGE_SILENCE_MIN or g >= T.EDGE_SILENCE_MIN:
            return 5
        return 6

    def start_rank(self, j: int) -> int:
        """How good a place the pause before word j is to start a clip (0 is best)."""
        _, _, m, g = self.gap(j - 1)
        fin = self.finished(j - 1)
        if fin and m >= T.EDGE_SILENCE_MIN:
            return 0                         # a new sentence, after a real pause
        if m >= T.EDGE_SILENCE_MIN:
            return 1
        if fin and g >= T.EDGE_SILENCE_MIN:
            return 2
        return 3

    def end_at(self, i: int) -> float:
        """The cut after word i: a little way into its pause (never past half of it), so the last word rings out."""
        a, b, _, _ = self.gap(i)
        return min(self.duration, a + min(T.EDGE_TAIL, max(0.0, b - a) / 2))

    def start_at(self, j: int) -> float:
        """The cut before word j: the end of the pause before it, less a short lead-in (never into the word before)."""
        a, b, _, _ = self.gap(j - 1)
        return max(0.0, a, b - T.EDGE_LEAD_IN)


def _place_start(sp: _Speech, start: float, lo: float, latest: float):
    """(first word, start time): the best pause before a sentence near `start`, between `lo` (the clip before) and
    `latest` (any later and the clip could not reach its shortest length)."""
    mids = [(w["s"] + w["e"]) / 2 for w in sp.w]
    f = bisect_left(mids, start)                          # the first word mostly inside the clip
    if f >= len(sp.w):
        return None
    ref = sp.w[f]["s"]
    best = None
    for j in range(bisect_left(sp.starts, ref - T.EDGE_START_REACH), bisect_right(sp.starts, ref + T.EDGE_START_REACH)):
        t = sp.start_at(j)
        if not lo <= t <= latest:
            continue
        d = ref - sp.w[j]["s"] if j <= f else (sp.w[j]["s"] - ref) * 1.5    # rather a little earlier than words lost
        key = (sp.start_rank(j), d)
        if best is None or key < best[0]:
            best = (key, j, t)
    if best:
        return best[1], best[2]
    # Nothing allowed near: the closest word edge that still fits, else the start as picked (kept inside the limits)
    fits = [j for j in range(len(sp.w)) if lo <= sp.start_at(j) <= latest]
    if fits:
        j = min(fits, key=lambda j: abs(sp.start_at(j) - start))
        if abs(sp.start_at(j) - start) <= T.EDGE_START_REACH:
            return j, sp.start_at(j)
    t = max(lo, min(start, latest))
    return min(bisect_left(mids, t), len(sp.w) - 1), t


def _best_end(sp: _Speech, first: int, s: float, lo_len: float, limit: float, ref: float, window=None, before=None):
    """The best word to end on, after word `first`: ranked by end_rank, then by how close it is to `ref` (moving on to
    finish is preferred over cutting back). Only ends that keep the clip between lo_len and `limit`."""
    a, b = (first, len(sp.w)) if window is None else window
    best = None
    for i in range(max(first, a), min(b, len(sp.w))):
        if before is not None and i > before:
            break
        t = sp.end_at(i)
        if t - s < lo_len - 1e-6 or t > limit + 1e-6:
            continue
        we = sp.w[i]["e"]
        d = we - ref if we >= ref else (ref - we) * 1.5
        key = (sp.end_rank(i), d)
        if best is None or key < best[0]:
            best = (key, i)
    return None if best is None else best[1]


def clean(start: float, end: float, words, pauses, min_len: float, max_len: float, duration: float,
          lo: float = 0.0, hi: float = None):
    """Clean edges for one clip: (start, end), or None when it cannot be placed between `lo` and `hi` (its neighbours)
    at a usable length. `words` [{"w", "s", "e"}] and `pauses` [(from, to)] are on the same clock as start and end;
    `pauses` None means the sound was not measured (the gaps between words are used)."""
    sp = words if isinstance(words, _Speech) else _Speech(words, pauses, duration)
    return _clean(sp, float(start), float(end), float(min_len), float(max_len), float(lo), hi)


def _clean(sp: _Speech, start, end, min_len, max_len, lo, hi):
    if not sp.w:
        return None
    limit = min(sp.duration, hi if hi is not None else sp.duration)
    got = _place_start(sp, start, lo, max(lo, limit - min_len))
    if got is None:
        return None
    f, s = got
    room = limit - s
    lo_len = min(min_len, room)
    if room < min(min_len, sp.duration) - 1:              # squeezed between its neighbours: no room for a real clip
        return None
    longest = min(s + max_len, limit)
    mids = [(w["s"] + w["e"]) / 2 for w in sp.w]
    k = max(f, bisect_right(mids, end) - 1)               # the last word mostly inside what was picked
    ref = sp.w[k]["e"]
    window = (bisect_left(sp.ends, ref - T.EDGE_END_BACK), bisect_right(sp.ends, ref + T.EDGE_END_FORWARD))
    i = _best_end(sp, f, s, lo_len, longest, ref, window)
    if i is None:                                         # nothing near: the closest edges that keep the lengths
        i = _best_end(sp, f, s, lo_len, longest, ref)
    if i is None:
        e = min(max(end, s + lo_len), longest)
        return (round(float(s), 2), round(float(e), 2)) if e - s >= min(min_len, sp.duration) - 1 else None

    # The whole passage ends in a long pause a few seconds later: keep it whole (never past a question)
    pa, long_enough = sp.gap(i)[0], (lambda x: sp.gap(x)[2 if sp.measured else 3] >= T.EDGE_PARAGRAPH)
    for j in range(i + 1, len(sp.w)) if not long_enough(i) else ():
        if sp.gap(j)[0] > pa + T.EDGE_PARAGRAPH_REACH or sp.question(j) or sp.end_at(j) > longest:
            break
        if sp.finished(j) and long_enough(j):
            i = j
            break

    # A question near the end with too little answer after it opens the next topic: end before it
    for _ in range(3):
        e = sp.end_at(i)
        q = next((x for x in range(f, i + 1) if sp.question(x) and e - sp.w[x]["e"] < T.EDGE_ANSWER_MIN), None)
        if q is None:
            break
        p = q - 1
        while p >= f and not sp.finished(p):              # where the question's sentence begins
            p -= 1
        if p < f:
            break
        keep = max(lo_len, T.EDGE_KEEP_SHARE * (e - s))   # never gut the clip to drop a question
        j = _best_end(sp, f, s, keep, longest, sp.w[p]["e"], before=p)
        if j is None:
            break
        i = j
    return round(float(s), 2), round(float(sp.end_at(i)), 2)


def tidy(clips: list, words, pauses=None, min_len: float = 15, max_len: float = 60, duration: float = None,
         taken=()) -> list:
    """Clean edges for a set of clips of one video (dicts with "start", "end" and "score"; changed in place).

    The best-scored clip is placed first; each later one must stay clear of the clips already placed and of `taken`
    (spans of clips made before, as (start, end)), so neighbours never overlap. A clip with no room left is left out.
    Returns the clips kept, in the order given."""
    sp = _Speech(words, pauses, duration)
    if not sp.w or not clips:
        return list(clips)
    placed = [(float(a), float(b)) for a, b in taken]
    keep = set()
    for n in sorted(range(len(clips)), key=lambda n: -float(clips[n].get("score") or 0)):
        c = clips[n]
        s0 = float(c["start"])
        lo = max([b for a, b in placed if a <= s0], default=0.0)
        hi = min([a for a, b in placed if a > s0], default=None)
        got = _clean(sp, s0, float(c["end"]), float(min_len), float(max_len), lo, hi)
        if got is None:
            continue
        c["start"], c["end"] = got
        placed.append(got)
        keep.add(n)
    return [c for n, c in enumerate(clips) if n in keep]
