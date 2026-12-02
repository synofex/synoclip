"""A short piece of a pasted video link, fetched before the video is started, so the setup page can show one real
picture of it to mark the streamer's webcam on (Facecam split), and "Find it for me" can look in it.

Only a few seconds are fetched (from about a third of the way in, at 720p at most), through the same download route
as a real video (studio/media.py, which goes through the YouTube proxy of studio/reach.py when one is set). Each
piece belongs to the person who asked for it, is kept for a short while so opening the pop-up again costs nothing,
and is then deleted."""
import os
import shutil
import threading
import time
from pathlib import Path

from . import config, media

KEEP = 15 * 60               # seconds a piece is kept after it was fetched
SECONDS = 8                  # length of the piece: enough for "Find it for me" to see the game move around the webcam
MAX_PIECES = 30              # pieces kept on this server at once, for everyone; the oldest go first
HEIGHT = 720                 # the piece is fetched at this height at most

_lock = threading.Lock()
_pieces: dict = {}           # (owner, link) -> {"t", "dir", "file", "dur", "w", "h"}
_fetching: dict = {}         # (owner, link) -> a lock, so one link is fetched once even when asked twice at once


class Refused(ValueError):
    """A plain reason the picture can't be taken (a live stream, a vertical video)."""


def _root() -> Path:
    d = config.TMP_DIR / "peek"
    d.mkdir(parents=True, exist_ok=True)
    return d


def sweep():
    """Delete pieces older than KEEP (and leftovers on the disk from before a restart)."""
    now = time.time()
    with _lock:
        old = [k for k, v in _pieces.items() if now - v["t"] > KEEP]
        while len(_pieces) - len(old) > MAX_PIECES:            # too many kept: the oldest go
            rest = sorted((k for k in _pieces if k not in old), key=lambda k: _pieces[k]["t"])
            old.append(rest[0])
        gone = [_pieces.pop(k) for k in old]
        kept = {str(v["dir"]) for v in _pieces.values()}
    for v in gone:
        shutil.rmtree(v["dir"], ignore_errors=True)
    try:
        for d in _root().iterdir():
            if str(d) not in kept and now - d.stat().st_mtime > KEEP:
                shutil.rmtree(d, ignore_errors=True)
    except OSError:
        pass


def cached(uid: str, url: str):
    """The piece this person already has for this link, or None."""
    with _lock:
        hit = _pieces.get((uid, url))
    return hit if hit and Path(hit["file"]).is_file() else None


def window(length: float) -> tuple:
    """(start, end) in seconds of the piece to fetch: from about 30% into the video (past the intro, where the game
    and the webcam are both on screen), or the start of a video whose length is not known."""
    length = float(length or 0)
    if length <= 0:
        return 0.0, float(SECONDS)
    if length <= SECONDS + 2:
        return 0.0, length
    a = min(length * 0.3, 600.0)          # a long stream: ten minutes in is enough, and quicker to reach
    return round(a, 2), round(min(length, a + SECONDS), 2)


def get(uid: str, url: str, length: float = 0.0, live: bool = False) -> dict:
    """The piece of this link for this person: fetched now, or the one fetched a moment ago. Raises Refused (plain
    reason), media.YouTubeBlocked, or any download error (the caller says it plainly)."""
    sweep()
    hit = cached(uid, url)
    if hit:
        return hit
    if live:
        raise Refused("This is a live stream, so there is no recording to take a picture from yet.")
    key = (uid, url)
    with _lock:
        gate = _fetching.setdefault(key, threading.Lock())
    with gate:
        hit = cached(uid, url)
        if hit:
            return hit
        d = _root() / os.urandom(8).hex()
        d.mkdir()
        a, b = window(length)
        try:
            f = media.download_section(url, d, "piece", a, b, height=HEIGHT)
            info = media.probe(f, need_audio=False)
        except BaseException:
            shutil.rmtree(d, ignore_errors=True)
            raise
        finally:
            with _lock:
                _fetching.pop(key, None)
        piece = {"t": time.time(), "dir": d, "file": f, "dur": float(info.get("duration") or (b - a)),
                 "w": int(info["width"]), "h": int(info["height"])}
        with _lock:
            _pieces[key] = piece
        return piece
