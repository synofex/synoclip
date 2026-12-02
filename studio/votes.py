"""Thumbs up / thumbs down on clips, and why a clip was disliked.

Each person can give one vote per clip (a new vote replaces the old one, and it can be taken back). A thumbs down can
carry reasons from a short list and a note. Admins see the totals and the most common reasons, so the team knows what
to fix; later the votes also steer which moments the AI picks for a studio."""
import time

import sqlalchemy as sa

from . import db

REASONS = {
    "boring": "Boring / not a good moment",
    "late": "Starts too late / weak hook",
    "cutoff": "Cuts off too early / no ending",
    "length": "Too long / too short",
    "captions": "Captions wrong or badly timed",
    "sync": "Voice and picture out of sync / picture stuck",
    "crop": "Wrong crop / face not in frame",
    "badwords": "Bad words / not safe to post",
    "dub": "Dub sounds wrong",
    "other": "Other",
}


class Refused(ValueError):
    pass


def cast(uid: str, job_id: str, clip_id: str, vote, reasons=None, note: str = "", creator: str = "", score=None,
         title: str = "") -> dict:
    """vote: 1 (like), -1 (dislike) or 0 (take it back). Reasons and the note are kept only with a dislike."""
    if vote not in (1, -1, 0) or isinstance(vote, bool):
        raise Refused("A vote is a thumbs up or a thumbs down.")
    v = db.clip_votes.c
    mine = sa.and_(v.user_id == uid, v.job_id == job_id, v.clip_id == clip_id)
    why = [r for r in dict.fromkeys(reasons or []) if r in REASONS] if vote == -1 and isinstance(reasons, list) else []
    note = str(note or "").strip()[:1000] if vote == -1 else ""
    for last in (False, False, True):
        # Two votes on one clip can arrive together (the thumbs down counts at once, its reasons follow): each one
        # removes the old vote and adds its own, and the second to add would break the one-vote-per-clip rule.
        # That one simply goes again.
        try:
            with db.engine.begin() as c:
                c.execute(db.clip_votes.delete().where(mine))
                if vote == 0:
                    return {"vote": 0, "reasons": [], "note": ""}
                c.execute(db.clip_votes.insert().values(user_id=uid, job_id=job_id[:80], clip_id=clip_id[:60], vote=vote,
                                                        reasons=",".join(why), note=note, creator=(creator or "")[:80],
                                                        score=int(score) if isinstance(score, (int, float)) else None,
                                                        title=(title or "")[:200], t=time.time()))
            break
        except sa.exc.IntegrityError:
            if last:
                raise
    return {"vote": vote, "reasons": why, "note": note}


def mine(uid: str) -> dict:
    """Every vote of this person: {"<job>:<clip>": {"vote": 1|-1, "reasons": [...], "note": ""}}."""
    v = db.clip_votes.c
    with db.engine.connect() as c:
        rows = c.execute(sa.select(db.clip_votes).where(v.user_id == uid).order_by(v.t.desc()).limit(5000)).all()
    return {f"{r.job_id}:{r.clip_id}": {"vote": r.vote, "reasons": [x for x in (r.reasons or "").split(",") if x],
                                        "note": r.note or ""} for r in rows}


def of(uid: str, job_id: str, clip_id: str) -> int:
    """This person's vote on one clip: 1, -1, or 0 when there is none."""
    v = db.clip_votes.c
    with db.engine.connect() as c:
        got = c.execute(sa.select(v.vote).where(v.user_id == uid, v.job_id == job_id, v.clip_id == clip_id)).scalar()
    return int(got or 0)


def recent(uid: str, most: int = 10) -> list:
    """This person's latest votes, for steering which moments the AI picks (studio/brain.py): up to `most`, half
    likes and half dislikes when there are both. [{"vote", "title", "reasons": [labels], "job_id", "clip_id"}]."""
    v = db.clip_votes.c
    with db.engine.connect() as c:
        rows = c.execute(sa.select(db.clip_votes).where(v.user_id == uid).order_by(v.t.desc()).limit(200)).all()
    ups = [r for r in rows if r.vote == 1 and (r.title or "").strip()]
    downs = [r for r in rows if r.vote == -1 and ((r.title or "").strip() or r.reasons)]
    half = most // 2
    take_up = ups[:max(half, most - len(downs[:half]))]
    take_down = downs[:most - len(take_up)]
    return [{"vote": r.vote, "title": r.title or "", "job_id": r.job_id, "clip_id": r.clip_id,
             "reasons": [REASONS[k] for k in (r.reasons or "").split(",") if k in REASONS and k != "other"]}
            for r in take_up + take_down]


def forget(uid: str, job_id: str, clip_id: str = None):
    """A deleted video or clip takes its votes with it."""
    v = db.clip_votes.c
    q = db.clip_votes.delete().where(v.user_id == uid, v.job_id == job_id)
    with db.engine.begin() as c:
        c.execute(q.where(v.clip_id == clip_id) if clip_id else q)


def stats(days: int = 30) -> dict:
    """For admins: likes and dislikes, the reasons given, per account, and the latest dislikes."""
    days = max(1, min(int(days or 30), 365))
    since = time.time() - days * 86400
    v, u = db.clip_votes.c, db.users.c
    with db.engine.connect() as c:
        rows = c.execute(sa.select(db.clip_votes, u.email).select_from(db.clip_votes.outerjoin(db.users, u.id == v.user_id))
                         .where(v.t >= since).order_by(v.t.desc()).limit(20000)).all()
    up = sum(1 for r in rows if r.vote == 1)
    down = sum(1 for r in rows if r.vote == -1)
    why, per = {k: 0 for k in REASONS}, {}
    for r in rows:
        p = per.setdefault(r.user_id, {"user_id": r.user_id, "email": r.email or "", "up": 0, "down": 0})
        p["up" if r.vote == 1 else "down"] += 1
        if r.vote == -1:
            for k in (r.reasons or "").split(","):
                if k in why:
                    why[k] += 1
    return {"days": days, "up": up, "down": down, "rate": round(100 * up / (up + down)) if up + down else None,
            "reasons": [{"key": k, "label": REASONS[k], "n": n} for k, n in sorted(why.items(), key=lambda x: -x[1]) if n],
            "users": sorted(per.values(), key=lambda p: -(p["up"] + p["down"]))[:50],
            "dislikes": [{"t": r._mapping["t"], "email": r.email or "", "user_id": r.user_id, "job_id": r.job_id,
                          "clip_id": r.clip_id, "title": r.title or "", "score": r.score, "creator": r.creator or "",
                          "reasons": [REASONS[k] for k in (r.reasons or "").split(",") if k in REASONS], "note": r.note or ""}
                         for r in rows if r.vote == -1][:100]}
