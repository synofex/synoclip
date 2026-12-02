"""Caption fixes already paid for, used again (brain._fix_caption_words).

A clip's captions are tidied by the AI once. When the same words of the same video are asked for again (the clip is
rendered again, exported again, retried after a failure, or another clip of the video covers the same moment), the
answer kept here is used and the AI is not asked (or paid) a second time.

Kept in the database (table caption_fixes), so the website and separate worker processes share it, and it survives
restarts. Only work for a known video or editor project is kept: the video's id is part of every key, together with
the spelling style and the title (both change the answer), so nothing is ever shared between two videos or accounts.
The table is kept small: rows older than MAX_AGE_DAYS go, and never more than MAX_ROWS rows are kept."""
import hashlib
import json
import threading
import time

import sqlalchemy as sa

from . import db

MAX_ROWS = 20000
MAX_AGE_DAYS = 60
_writes = [0]
_lock = threading.Lock()


def _scope(job, style: str, title: str) -> str:
    return hashlib.sha256(json.dumps(["scope", str(job), style or "", title or ""]).encode()).hexdigest()[:32]


def _key(scope: str, words: list) -> str:
    return hashlib.sha256(json.dumps([scope, [[round(float(w.get("s", 0)), 2), str(w.get("w", ""))] for w in words]],
                                     ensure_ascii=False).encode()).hexdigest()


def _at(w) -> tuple:
    return round(float(w.get("s", 0)), 2), str(w.get("w", ""))


def get(job, words: list, title: str = "", style: str = ""):
    """The caption text for each of `words` (one per word, "" for a dropped word), when this video's words were
    fixed before: the same words exactly, or (another clip, or the same clip trimmed shorter) every one of them
    inside earlier answers for this video. None when the AI has to be asked."""
    if not job or not words:
        return None
    scope = _scope(job, style, title)
    try:
        with db.engine.connect() as c:
            row = c.execute(sa.select(db.caption_fixes.c.data).where(db.caption_fixes.c.key == _key(scope, words))).first()
            if row is None:
                rows = [r[0] for r in c.execute(sa.select(db.caption_fixes.c.data).where(db.caption_fixes.c.scope == scope)
                                                .order_by(db.caption_fixes.c.t.desc()).limit(200))]
            else:
                rows = [row[0]]
    except Exception:  # noqa: BLE001 - no cache: the AI is asked as before
        return None
    known = {}
    for data in reversed(rows):                      # newest last, so its answer wins
        try:
            for s, heard, said in json.loads(data):
                known[(round(float(s), 2), str(heard))] = str(said)
        except (ValueError, TypeError):
            continue
    out = []
    for w in words:
        hit = known.get(_at(w))
        if hit is None:
            return None
        out.append(hit)
    return out


def put(job, words: list, texts: list, title: str = "", style: str = ""):
    """Keep the AI's (checked) answer for these words. Never raises."""
    if not job or not words or len(texts) != len(words):
        return
    scope = _scope(job, style, title)
    data = json.dumps([[*_at(w), str(t)] for w, t in zip(words, texts)], ensure_ascii=False)
    try:
        with db.engine.begin() as c:
            c.execute(db.caption_fixes.delete().where(db.caption_fixes.c.key == _key(scope, words)))
            c.execute(db.caption_fixes.insert().values(key=_key(scope, words), scope=scope, t=time.time(), data=data))
    except Exception:  # noqa: BLE001 - kept another time
        return
    with _lock:
        _writes[0] += 1
        due = _writes[0] % 50 == 1
    if due:
        prune()


def prune():
    """Drop rows older than MAX_AGE_DAYS, and the oldest beyond MAX_ROWS."""
    t = db.caption_fixes.c.t
    try:
        with db.engine.begin() as c:
            c.execute(db.caption_fixes.delete().where(t < time.time() - MAX_AGE_DAYS * 86400))
            cut = c.execute(sa.select(t).order_by(t.desc()).offset(MAX_ROWS).limit(1)).scalar()
            if cut is not None:
                c.execute(db.caption_fixes.delete().where(t <= cut))
    except Exception:  # noqa: BLE001
        pass
