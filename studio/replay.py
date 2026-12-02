"""Stream highlights: the best parts of a live stream (30 minutes at most), kept for 7 days to watch and clip.

While a stream records, the live buffer keeps only the last few minutes. Here every 6-second piece it lets go of is
moved into replay/parts instead, and every few minutes the timeline (below) decides which stretches are worth
keeping: only the ones whose score passes the grade (PASS_SCORE), best first, with a little before and after, up to
45 minutes while recording. The rest is deleted straight away, so a 5-hour stream never fills the disk. When the
stream ends the best of them stay, 30 minutes at most (a dull stream keeps less, or nothing), each
stretch is joined byte for byte (sound and picture stay together) and copied, not re-encoded, into its own mp4
(replay/part_01.mp4 ...): almost no processor.

Highlights are deleted 7 days after the stream ends, used or not (housekeep calls `expire`). Clips made from them
stay. The page shows the date and how long is left.

The timeline (replay/timeline.json) splits the whole stream into 10-second stretches and gives each an excitement
score (0-100, from how loud it was against the rest of the stream, how busy chat was, and excited words) and a kind:
"hype", "emotional" (love, thanks, sad, sorry...), "story" (someone telling what happened) or "calm". It is tiny and
kept with the stream; the page draws it in colours with the kept highlights marked."""
import json
import os
import re
import shutil
import threading
import time
from pathlib import Path

import numpy as np

from . import atomic, media

BUCKET = 10                       # seconds per stretch of the timeline
KEEP_MIN = 30                     # minutes of highlights kept per stream
PAD = 40                          # seconds kept before and after each exciting stretch
PASS_SCORE = 60                   # a stretch is kept only when its excitement score (0-100) passes this
KEEP_DAYS = 7                     # highlights are deleted this long after the stream ends
PRUNE_EVERY = 300                 # seconds between choosing what to keep while recording
HYPE = re.compile(r"\b(let'?s go+|oh my god|omg|no way|what+|insane|crazy|holy|wow+|yes+|no+o+|bro+|clutch|lets go|hahaha+|"
                  r"ha ha|lol|lmao|gg|woo+|yeah+|sheesh|unbelievable|oh no|run+|go go)\b", re.I)
EMOTION = re.compile(r"\b(love|thank you|thanks|sad|sorry|cry|crying|miss|missed|heart|feel|felt|proud|hurt|scared|"
                     r"afraid|happy|grateful|appreciate|emotional|tears|family|mom|dad|died|passed away)\b", re.I)
STORY = re.compile(r"\b(so then|and then|one time|remember when|when i was|back then|story|he said|she said|they said|"
                   r"i told|long story|let me tell you|this one time|years ago|last week|yesterday|so basically)\b", re.I)
KINDS = {"h": "hype", "e": "emotional", "s": "story", "c": "calm"}


# ---------------------------------------------------------------- the owner's numbers (Settings, Stream highlights)
def _settings_file():
    from . import config
    return config.DATA_DIR / "highlights.json"


def settings() -> dict:
    """The pass score, the minutes kept per stream and the days they are kept: the owner's, else the defaults above."""
    d = _read(_settings_file(), {})
    return {"pass_score": int(d.get("pass_score") or PASS_SCORE), "keep_min": float(d.get("keep_min") or KEEP_MIN),
            "keep_days": float(d.get("keep_days") or KEEP_DAYS)}


class Refused(ValueError):
    pass


def save_settings(body: dict) -> dict:
    cur = settings()
    for key, lo, hi, name in (("pass_score", 30, 95, "The pass score"), ("keep_min", 5, 120, "Minutes kept per stream"),
                              ("keep_days", 1, 30, "Days kept")):
        if key in body:
            try:
                v = int(float(body[key]))
            except (TypeError, ValueError):
                raise Refused(f"{name} is a whole number.")
            if not lo <= v <= hi:
                raise Refused(f"{name} must be from {lo} to {hi}.")
            cur[key] = v
    atomic.write_json(_settings_file(), cur)
    return settings()


def folder(job) -> Path:
    return Path(job["dir"]) / "replay"


def _read(f: Path, default):
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


# ---------------------------------------------------------------- which stretches are worth keeping
def windows(tl: dict, budget_sec: float, pad: float = None) -> list:
    """[[start, end], ...] on the stream clock: the stretches whose score passes PASS_SCORE, best first, each with
    `pad` seconds around it, joined where they touch, adding up to `budget_sec` at most. Nothing that does not pass
    is kept: a dull stream keeps little or nothing, a great one its best 30 minutes."""
    e, b = tl.get("e") or [], int(tl.get("bucket") or BUCKET)
    pad = PAD if pad is None else pad
    pass_score = settings()["pass_score"]
    out = []
    for i in sorted(range(len(e)), key=lambda i: -e[i]):
        if e[i] < pass_score:
            break
        new = [max(0.0, i * b - pad), (i + 1) * b + pad]
        merged = []
        for w in out:
            if w[0] <= new[1] and new[0] <= w[1]:
                new = [min(w[0], new[0]), max(w[1], new[1])]
            else:
                merged.append(w)
        merged.append(new)
        if sum(w[1] - w[0] for w in merged) > budget_sec:
            if not out:
                out = [[new[0], new[0] + budget_sec]]
            break
        out = sorted(merged)
    return out


def _inside(a, b, wins) -> bool:
    return any(a < w[1] and b > w[0] for w in wins)


# ---------------------------------------------------------------- while recording
class Keeper:
    """Kept on the live session: holds the pieces the buffer lets go of, and lets go of the dull ones."""

    def __init__(self, job):
        self.job = job
        self.dir = folder(job)
        self.parts = self.dir / "parts"
        self._lock = threading.Lock()
        self.pieces = _read(self.dir / "state.json", {}).get("pieces", [])    # [name, start, end], after a restart too
        self.pruned_at = time.time()

    def _save(self):
        try:
            atomic.write_json(self.dir / "state.json", {"pieces": self.pieces})
        except OSError:
            pass

    def take(self, path, start: float, end: float) -> bool:
        """Move one finished piece into the highlights folder. True when it was taken (the caller must not delete it)."""
        with self._lock:
            try:
                self.parts.mkdir(parents=True, exist_ok=True)
                dest = self.parts / f"{int(time.time() * 1000) % 10**12:012d}_{len(self.pieces):06d}.ts"
                shutil.move(str(path), str(dest))
            except OSError:
                return False
            self.pieces.append([dest.name, float(start), float(end)])
            self._save()
            return True

    def prune(self, tl: dict, fix: float, minutes: float):
        """Delete the pieces outside the best stretches (`fix`: the piece clock to the stream clock)."""
        wins = windows(tl, minutes * 60)
        with self._lock:
            keep = []
            for name, a, b in self.pieces:
                if _inside(a + fix, b + fix, wins):
                    keep.append([name, a, b])
                else:
                    (self.parts / name).unlink(missing_ok=True)
            self.pieces = keep
            self._save()
            self.pruned_at = time.time()


def _timeline_for(session) -> dict:
    save_timeline(session)
    return _read(folder(session.job) / "timeline.json", {"bucket": BUCKET, "e": [], "k": ""})


def tick(session):
    """Every few minutes while recording: the timeline so far, and the dull pieces let go of."""
    k = getattr(session, "replay", None)
    if k is None or time.time() - k.pruned_at < PRUNE_EVERY:
        return
    keep = settings()["keep_min"]
    k.prune(_timeline_for(session), float(getattr(session, "clock_fix", 0.0) or 0.0), max(keep * 1.5, keep + 15))


def finish(session, note: str = "") -> dict:
    """The stream is over: take the rest of the buffer, keep the best 30 minutes, and make one mp4 per stretch.
    Runs after the stream's clips were made (they read the buffer). Never raises."""
    k = getattr(session, "replay", None)
    job = session.job
    try:
        if k is None:
            k = Keeper(job)
        for seg in list(getattr(session, "segments", []) or []):
            if Path(seg[0]).exists():
                k.take(seg[0], seg[1], seg[2])
        fix = float(getattr(session, "clock_fix", 0.0) or 0.0)
        tl = _timeline_for(session)
        k.prune(tl, fix, settings()["keep_min"])
        return _make_parts(job, k, tl, fix, note)
    except Exception as e:  # noqa: BLE001
        print(f"[replay] {job.get('id')}: {str(e)[:200]}", flush=True)
        return {}


def _make_parts(job, k: Keeper, tl: dict, fix: float, note: str) -> dict:
    from .live import join_pieces
    groups = []
    for name, a, b in sorted(k.pieces, key=lambda p: p[1]):
        if groups and abs(a - groups[-1][-1][2]) < 0.6:
            groups[-1].append([name, a, b])
        else:
            groups.append([[name, a, b]])
    e, kk, bsec = tl.get("e") or [], tl.get("k") or "", int(tl.get("bucket") or BUCKET)
    parts = []
    for g in groups:
        n = len(parts) + 1
        ts, mp4 = k.dir / f"part_{n:02d}.ts", k.dir / f"part_{n:02d}.mp4"
        try:
            join_pieces([k.parts / p[0] for p in g], ts)
            media.run(["ffmpeg", "-y", "-v", "error", "-fflags", "+genpts+discardcorrupt", "-i", str(ts), "-map", "0:v:0?",
                       "-map", "0:a:0?", "-c", "copy", "-bsf:a", "aac_adtstoasc", "-movflags", "+faststart", str(mp4)])
        except Exception as ex:  # noqa: BLE001 - one stretch that will not join never stops the others
            print(f"[replay] part {n}: {str(ex)[:160]}", flush=True)
            mp4.unlink(missing_ok=True)
            continue
        finally:
            ts.unlink(missing_ok=True)
        a, b = g[0][1] + fix, g[-1][2] + fix
        idx = range(max(0, int(a // bsec)), min(len(e), int(b // bsec) + 1))
        best = max(idx, key=lambda i: e[i], default=None)
        parts.append({"file": mp4.name, "start": round(a, 2), "end": round(b, 2), "score": e[best] if best is not None else 0,
                      "kind": KINDS.get(kk[best], "calm") if best is not None and best < len(kk) else "calm"})
    shutil.rmtree(k.parts, ignore_errors=True)
    (k.dir / "state.json").unlink(missing_ok=True)
    now = time.time()
    out = {"parts": parts, "made_at": now, "expires_at": now + settings()["keep_days"] * 86400, "note": note,
           "kept_sec": round(sum(p["end"] - p["start"] for p in parts)),
           "bytes": sum((k.dir / p["file"]).stat().st_size for p in parts)}
    atomic.write_json(k.dir / "replay.json", out)
    try:
        from . import jobs
        jobs._set(job, replay_until=out["expires_at"] if parts else None)
    except Exception:  # noqa: BLE001
        pass
    return out


def expire(now: float = None) -> int:
    """Delete highlights older than KEEP_DAYS, used or not (the timeline and clips made from them stay)."""
    from . import ctx, jobs
    now = now or time.time()
    n = 0
    for job in jobs.all_jobs():
        try:
            if job.get("kind") != "live":
                continue
            d = folder(job)
            meta = _read(d / "replay.json", None)
            if not meta or meta.get("deleted_at") or float(meta.get("expires_at") or now + 1) > now:
                continue
            for p in meta.get("parts") or []:
                (d / p["file"]).unlink(missing_ok=True)
            meta.update(deleted_at=now, parts=[], bytes=0)
            atomic.write_json(d / "replay.json", meta)
            jobs._set(job, replay_until=None)
            ctx.bump(job["user"])
            n += 1
        except Exception:  # noqa: BLE001
            continue
    return n


def _norm(x: np.ndarray, lo_pct=20, hi_pct=95) -> np.ndarray:
    if x.size == 0:
        return x
    lo, hi = np.percentile(x, lo_pct), np.percentile(x, hi_pct)
    if hi - lo < 1e-9:
        return np.zeros_like(x)
    return np.clip((x - lo) / (hi - lo), 0, 1)


def build(db: list, chat: dict, words: list, total: float = None) -> dict:
    """The timeline from per-second loudness (dB), chat messages per second and the transcript's words."""
    n_sec = int(total or len(db) or 0)
    if n_sec <= 0:
        return {"bucket": BUCKET, "e": [], "k": ""}
    nb = (n_sec + BUCKET - 1) // BUCKET
    loud = np.zeros(nb)
    db_a = np.array(list(db[:n_sec]) or [-60.0], dtype=np.float64)
    amp = 10 ** (np.clip(db_a, -90, 20) / 20)
    for b in range(nb):
        seg = amp[b * BUCKET:(b + 1) * BUCKET]
        loud[b] = float(seg.mean()) if seg.size else 0.0
    ch = np.zeros(nb)
    for t, c in (chat or {}).items():
        try:
            b = int(t) // BUCKET
        except (TypeError, ValueError):
            continue
        if 0 <= b < nb:
            ch[b] += float(c)
    text = [[] for _ in range(nb)]
    rate = np.zeros(nb)
    for w in words or []:
        b = int(float(w.get("s", 0)) // BUCKET)
        if 0 <= b < nb:
            text[b].append(str(w.get("w", "")))
            rate[b] += 1
    joined = [" ".join(t) for t in text]
    hype_kw = np.array([len(HYPE.findall(t)) + t.count("!") for t in joined], dtype=np.float64)
    emo_kw = np.array([len(EMOTION.findall(t)) for t in joined], dtype=np.float64)
    story_kw = np.array([len(STORY.findall(t)) for t in joined], dtype=np.float64)
    has_chat = ch.sum() > 0
    loud_n = _norm(loud)
    # chat adds to how loud it was; a quiet chat never pulls a very loud moment down (chat can be off or slow)
    score = 0.6 * loud_n + 0.15 * np.clip(hype_kw / 3, 0, 1) + 0.25 * (np.maximum(_norm(ch), loud_n) if has_chat else loud_n)
    if nb >= 3:                                   # a jump spreads into its neighbours, and is never lowered itself
        score = np.maximum(score, np.convolve(np.pad(score, 1, mode="edge"), [0.25, 0.5, 0.25], mode="valid"))
    talk = _norm(rate, 10, 90)
    kinds = []
    for b in range(nb):
        if score[b] >= 0.62:
            kinds.append("h")
        elif emo_kw[b] >= 2 or (emo_kw[b] >= 1 and score[b] < 0.45):
            kinds.append("e")
        elif story_kw[b] >= 1 or (talk[b] >= 0.6 and 0.2 <= score[b] < 0.62):
            kinds.append("s")
        else:
            kinds.append("c")
    return {"bucket": BUCKET, "e": [int(round(float(x) * 100)) for x in score], "k": "".join(kinds)}


def save_timeline(session):
    """Write the timeline so far (called every few minutes while recording, and once at the end)."""
    try:
        with session.lock:
            if not session.db:                # nothing heard (a recording picked up after a restart): keep the last one
                return
            db = list(session.db)
            chat = dict(session.chat)
            words = list(session.words)
        tl = build(db, chat, words, len(db))
        d = folder(session.job)
        d.mkdir(parents=True, exist_ok=True)
        atomic.write_json(d / "timeline.json", tl)
    except Exception as e:  # noqa: BLE001
        print(f"[replay] timeline: {str(e)[:160]}", flush=True)


# ---------------------------------------------------------------- for the page


# ---------------------------------------------------------------- for the page
def info(job) -> dict:
    d = folder(job)
    meta = _read(d / "replay.json", {})
    tl = _read(d / "timeline.json", {"bucket": BUCKET, "e": [], "k": ""})
    parts = [p for p in meta.get("parts") or [] if (d / p["file"]).is_file()]
    clips = [{"id": c["id"], "start": c.get("start"), "end": c.get("end"), "title": c.get("title") or c.get("hook") or "",
              "status": c.get("status")} for c in job.get("clips") or []]
    return {"ready": bool(parts), "recording": job.get("status") == "live", "parts": parts,
            "expires_at": meta.get("expires_at") if parts else None, "deleted_at": meta.get("deleted_at"),
            **{k: (int(v) if float(v).is_integer() else v) for k, v in settings().items()}, "made": bool(meta.get("made_at")), "note": meta.get("note") or "", "bytes": meta.get("bytes"),
            "duration": len(tl.get("e") or []) * int(tl.get("bucket") or BUCKET), "timeline": tl, "kinds": KINDS, "clips": clips}


def make_clip(job, start: float, end: float) -> dict:
    """A clip from a kept highlight, picked by the person (times on the stream clock). Rendered like the stream's own
    clips. Its source is linked into the clip's own folder, so the clip stays editable after the highlights go."""
    from . import brain, jobs, profanity, usage
    meta = info(job)
    if not meta["ready"]:
        raise ValueError("There are no highlights to clip: they are made when the stream ends and kept for "
                         f"{settings()['keep_days']:g} days.")
    start, end = float(start), float(end)
    if not (3 <= end - start <= 180):
        raise ValueError("A clip can be 3 to 180 seconds long.")
    part = next((p for p in meta["parts"] if p["start"] - 0.5 <= start and end <= p["end"] + 0.5), None)
    if part is None:
        raise ValueError("Pick a part inside one of the kept highlights.")
    d = Path(job["dir"])
    words = _read(d / "words.json", [])
    text = " ".join(w["w"] for w in words if start <= w.get("s", 0) <= end)
    usage.set_context(job.get("creator"), job.get("title") or "Live stream", job["id"])
    c = brain.describe(text, job.get("title") or "", job.get("uploader") or "")
    n = 1 + max([int(re.sub(r"\D", "", x["id"]) or 0) for x in job.get("clips") or []] or [0])
    cid = f"clip{n:03d}"
    src = d / "clips" / f"{cid}.src.mp4"
    src.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(folder(job) / part["file"], src)       # no copy: the same bytes, and it outlives the highlight
    except OSError:
        shutil.copyfile(folder(job) / part["file"], src)
    last = (job.get("clips") or [{}])[-1]
    c.update(id=cid, start=round(max(start, part["start"]), 2), end=round(min(end, part["end"]), 2), score=0,
             reason="Picked from the stream highlights.", style=last.get("style", "soft"), layout=last.get("layout", "crop"),
             status="queued", version=0, made_at=time.time(), from_replay=True,
             src=str(src), src_offset=part["start"], src_end=part["end"])
    profanity.clean_clip_text(c, job.get("bleep"))
    job.setdefault("clips", []).append(c)
    jobs.save(job)
    jobs.submit_live(lambda: jobs.render_one(job, c, words))
    return c
