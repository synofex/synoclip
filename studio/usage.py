"""A record of what the AI was used for: one row per call, with the tokens it took.

Nothing is limited or charged here. The AI key belongs to whoever runs this server, and their AI
service bills them directly; this is only so they (and each user) can see where the tokens went."""
import threading
import time
from collections import defaultdict

import sqlalchemy as sa

from . import ai, config, ctx, db

_where = threading.local()
_brief: dict = {}    # user -> (when, summary). Dropped the moment they make another AI call.


_meter: dict = {}    # video id -> {"in", "out", "model", "speech_sec"}: what this video has used so far
_meter_lock = threading.Lock()


def _tally(**add):
    job = getattr(_where, "job", None)
    if not job:
        return
    with _meter_lock:
        m = _meter.setdefault(job, {"in": 0, "out": 0, "model": "", "speech_sec": 0.0})
        for k, v in add.items():
            if k == "model":
                m["model"] = v or m["model"]
            else:
                m[k] += v


def speech_used(seconds: float):
    """Cloud speech-to-text sent this much audio for the current video (called by studio/cloud_asr.py)."""
    _tally(speech_sec=float(seconds or 0))


def carry(fn):
    """Run `fn` on another thread as part of the same video, so what it uses is counted for that video."""
    here = (getattr(_where, "creator", None), getattr(_where, "where", None), getattr(_where, "job", None))

    def run(*a, **k):
        set_context(*here)
        return fn(*a, **k)
    return run


def job_cost(job_id: str, keep=False) -> dict:
    """What this video's AI and speech cost the business, in US dollars, at the prices set in credits.json."""
    with _meter_lock:
        m = dict(_meter.get(job_id) or {}) if keep else (_meter.pop(job_id, None) or {})
    if not m:
        return {}
    from . import ai, credits
    st = credits.settings()
    try:
        pin, pout, _src = credits.price_for(ai.provider(), m.get("model") or (ai.models() or [""])[0], st)
        ai_usd = float(credits.cost_usd(m["in"], m["out"], pin, pout))
    except Exception:  # noqa: BLE001
        ai_usd = 0.0
    sp_usd = m["speech_sec"] / 60 * float(st.get("stt_usd_per_min") or 0)
    return {"tokens_in": m["in"], "tokens_out": m["out"], "ai_usd": round(ai_usd, 5),
            "speech_min": round(m["speech_sec"] / 60, 2), "speech_usd": round(sp_usd, 5), "usd": round(ai_usd + sp_usd, 5)}


def set_context(creator=None, where=None, job=None):
    """Which creator and video (its title, and its id when known) the AI calls on this thread are for, until changed."""
    _where.creator, _where.where, _where.job = creator, where, job


def record(tokens_in: int, tokens_out: int, purpose: str, model: str = "", own: bool = False, provider: str = "", *, charge=True):
    """Note one AI call. With credits on, its cost (priced for `model`, the model that answered) is charged too,
    unless it ran on the account's own key (`own`): their service bills them, and it costs this server nothing."""
    uid = ctx.uid_or_none()
    if not uid:
        return
    if not own:                         # what the video cost the business: only the server's key costs it anything
        _tally(**{"in": max(0, int(tokens_in)), "out": max(0, int(tokens_out)), "model": model})
    if not provider:
        try:
            provider = ai.provider()
        except Exception:  # noqa: BLE001
            provider = ""
    try:
        with db.engine.begin() as c:
            c.execute(db.usage.insert().values(user_id=uid, t=time.time(), tokens_in=max(0, int(tokens_in)),
                                               tokens_out=max(0, int(tokens_out)), purpose=purpose[:60],
                                               creator=getattr(_where, "creator", None),
                                               place=(getattr(_where, "where", None) or "")[:200],
                                               job_id=(getattr(_where, "job", None) or None) and str(_where.job)[:80],
                                               model=str(model or "")[:120], provider=str(provider or "")[:30],
                                               own=bool(own), cost_usd=0.0 if own else ai_cost(provider, model, tokens_in, tokens_out)))
    except Exception as e:  # noqa: BLE001 - the record of use is a nicety; the charge below must still happen
        print(f"Could not note an AI call: {str(e)[:160]}", flush=True)
    if charge and model and not own:
        from . import credits
        credits.charge_ai(model, tokens_in, tokens_out, purpose, uid, provider=provider)
    _brief.pop(uid, None)
    ctx.bump(uid)


def ai_cost(provider: str, model: str, tokens_in, tokens_out) -> float:
    """What one AI request costs in US dollars, at the price list in credits.json (the default price for a model
    with no row of its own). 0 when no price is set."""
    try:
        from . import credits
        pin, pout, _src = credits.price_for(provider, model)
        return round(float(credits.cost_usd(tokens_in, tokens_out, pin, pout)), 8)
    except Exception:  # noqa: BLE001
        return 0.0


# ---------------------------------------------------------------- paid services other than the AI
# ElevenLabs dubbing, the fast dub's voice and cloud speech-to-text. One row each time one is used, with the video
# (or editor project) it was for and what it cost. These are estimates: the prices are the ones in the
# settings (and ELEVENLABS_CREDITS_PER_MIN below), not a bill from the service.
ELEVENLABS_CREDITS_PER_MIN = float(config.env("SYNOFEX_ELEVENLABS_CREDITS_PER_MIN") or 2000)


def media(kind: str, units: float, cost_usd: float = 0.0, *, own: bool = False, provider: str = "", model: str = "",
          credits: float = 0.0, note: str = "", job: str = None, place: str = None, uid: str = None):
    """Note one use of a paid service other than the AI (`kind`: dub, tts or stt). Never raises."""
    try:
        uid = uid or ctx.uid_or_none()
        if not uid:
            return
        job = job if job is not None else getattr(_where, "job", None)
        place = place if place is not None else (getattr(_where, "where", None) or "")
        with db.engine.begin() as c:
            c.execute(db.media_usage.insert().values(
                user_id=uid, t=time.time(), job_id=(str(job)[:80] if job else None), kind=str(kind)[:10],
                provider=str(provider or "")[:30], model=str(model or "")[:120], own=bool(own),
                units=max(0.0, float(units or 0)), credits=max(0.0, float(credits or 0)),
                cost_usd=0.0 if own else max(0.0, float(cost_usd or 0)), note=str(note or "")[:200], place=str(place or "")[:200]))
    except Exception as e:  # noqa: BLE001 - the record is for the owner's eyes; it must never break the work
        print(f"Could not note a {kind} use: {str(e)[:160]}", flush=True)


def stt_used(seconds: float, provider: str = "", model: str = "", own: bool = False):
    """Cloud speech-to-text heard this many seconds of audio for the current video."""
    if float(seconds or 0) <= 0:
        return
    try:
        from . import credits
        usd = float(seconds) / 60 * float(credits.settings().get("stt_usd_per_min") or 0)
    except Exception:  # noqa: BLE001
        usd = 0.0
    media("stt", float(seconds), usd, own=own, provider=provider, model=model)


def forget(uid: str):
    _brief.pop(uid, None)


def forget_all():
    """The AI settings changed: every page should say so on its next look."""
    _brief.clear()


def _day(t):
    return time.strftime("%Y-%m-%d", time.localtime(t))


def _tokens():
    return db.usage.c.tokens_in + db.usage.c.tokens_out


def brief() -> dict:
    """The few numbers every page shows. Counted at most every ten seconds per user."""
    uid, now = ctx.uid(), time.time()
    got = _brief.get(uid)
    if got and now - got[0] < 10:
        return dict(got[1])
    midnight = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
    u = db.usage.c
    with db.engine.connect() as c:
        today = c.execute(sa.select(sa.func.count(), sa.func.coalesce(sa.func.sum(_tokens()), 0)).where(
            u.user_id == uid, u.t >= midnight)).first()
    out = {"ready": ai.ready(), "provider": ai.label(), "model": (ai.models() or [""])[0],
           "today_calls": int(today[0]), "today_tokens": int(today[1])}
    if not _sees_engine(uid):           # the site's own AI: people see "SynoClips AI", never the service or model
        out.update(provider="SynoClips AI", model="")
    _brief[uid] = (now, out)
    return dict(out)


def _sees_engine(uid) -> bool:
    """Admins, and people whose plan uses their own AI key, may see which service and model does the work."""
    from . import auth, config
    if not config.ACCOUNTS:
        return True
    u = auth.get_user(uid)
    return bool(u and (u.is_admin or ai.uses_own(uid)))


def summary(creator_names: dict) -> dict:
    """Everything the AI usage page shows, for the signed-in user."""
    uid, now = ctx.uid(), time.time()
    u = db.usage.c
    with db.engine.connect() as c:
        totals = c.execute(sa.select(sa.func.count(), sa.func.coalesce(sa.func.sum(_tokens()), 0),
                                     sa.func.coalesce(sa.func.sum(u.tokens_in), 0), sa.func.coalesce(sa.func.sum(u.tokens_out), 0))
                           .where(u.user_id == uid)).first()
        by_purpose = [[r[0], int(r[1] or 0), r[2]] for r in c.execute(
            sa.select(u.purpose, sa.func.sum(_tokens()), sa.func.count()).where(u.user_id == uid)
            .group_by(u.purpose).order_by(sa.func.sum(_tokens()).desc()))]
        by_creator = defaultdict(lambda: [0, 0])
        for r in c.execute(sa.select(u.creator, sa.func.sum(_tokens()), sa.func.count()).where(u.user_id == uid).group_by(u.creator)):
            key = creator_names.get(r[0], "No creator") if r[0] else "No creator"
            by_creator[key][0] += int(r[1] or 0)
            by_creator[key][1] += r[2]
        days = [_day(now - 86400 * i) for i in range(29, -1, -1)]
        daily = {d: [0, 0] for d in days}
        for r in c.execute(sa.select(u.t, u.tokens_in, u.tokens_out).where(u.user_id == uid, u.t >= now - 31 * 86400)):
            if _day(r[0]) in daily:
                daily[_day(r[0])][0] += int(r[1]) + int(r[2])
                daily[_day(r[0])][1] += 1
        recent = [{"t": r._mapping["t"], "tokens": int(r.tokens_in) + int(r.tokens_out), "purpose": r.purpose, "where": r.place,
                   "creator_name": creator_names.get(r.creator, "") if r.creator else ""}
                  for r in c.execute(sa.select(db.usage).where(u.user_id == uid).order_by(u.t.desc()).limit(60))]
    if not _sees_engine(uid):           # plain names for each task, the same ones their credit history uses
        from . import credits
        merged = {}
        for name, tok, calls in by_purpose:
            m = merged.setdefault(credits.friendly(name), [credits.friendly(name), 0, 0])
            m[1] += tok
            m[2] += calls
        by_purpose = sorted(merged.values(), key=lambda x: -x[1])
        for r in recent:
            r["purpose"] = credits.friendly(r["purpose"])
    return {**brief(), "calls_total": int(totals[0]), "tokens_total": int(totals[1]),
            "tokens_in_total": int(totals[2]), "tokens_out_total": int(totals[3]),
            "daily": [{"day": d, "tokens": daily[d][0], "calls": daily[d][1]} for d in days],
            "by_purpose": by_purpose,
            "by_creator": sorted(([k, v[0], v[1]] for k, v in by_creator.items()), key=lambda x: -x[1]),
            "recent": recent}


# ---------------------------------------------------------------- what the owner sees (studio/admin.py)
def _n(v) -> float:
    return float(v or 0)


def _group(c, col, start, limit=25) -> list:
    """AI requests since `start`, added up per value of `col`: input and output tokens, requests and dollars."""
    g = db.usage.c
    q = sa.select(col, sa.func.coalesce(sa.func.sum(g.tokens_in), 0), sa.func.coalesce(sa.func.sum(g.tokens_out), 0),
                  sa.func.count(), sa.func.coalesce(sa.func.sum(g.cost_usd), 0),
                  sa.func.coalesce(sa.func.sum(sa.case((g.own == sa.true(), 1), else_=0)), 0))
    if start:
        q = q.where(g.t >= start)
    q = q.group_by(col).order_by(sa.func.coalesce(sa.func.sum(g.cost_usd), 0).desc(), sa.func.sum(g.tokens_in + g.tokens_out).desc())
    return [{"key": r[0], "tokens_in": int(r[1]), "tokens_out": int(r[2]), "tokens": int(r[1]) + int(r[2]), "calls": int(r[3]),
             "usd": round(_n(r[4]), 6), "own_calls": int(r[5])} for r in c.execute(q.limit(limit))]


def _media_totals(c, start=None, job=None) -> dict:
    """ElevenLabs dubs, fast dub voices and cloud speech-to-text since `start` (or for one video)."""
    m = db.media_usage.c
    q = sa.select(m.kind, sa.func.count(), sa.func.coalesce(sa.func.sum(m.units), 0), sa.func.coalesce(sa.func.sum(m.credits), 0),
                  sa.func.coalesce(sa.func.sum(m.cost_usd), 0))
    if start:
        q = q.where(m.t >= start)
    if job:
        q = q.where(m.job_id == job)
    got = {r[0]: (int(r[1]), _n(r[2]), _n(r[3]), _n(r[4])) for r in c.execute(q.group_by(m.kind))}
    dub, tts, stt = (got.get(k, (0, 0.0, 0.0, 0.0)) for k in ("dub", "tts", "stt"))
    return {"elevenlabs": {"dubs": dub[0], "minutes": round(dub[1], 2), "credits": round(dub[2]), "usd": round(dub[3], 4)},
            "tts": {"uses": tts[0], "chars": int(tts[1]), "usd": round(tts[3], 4)},
            "stt": {"requests": stt[0], "seconds": round(stt[1], 1), "minutes": round(stt[1] / 60, 2), "usd": round(stt[3], 4)},
            "usd": round(dub[3] + tts[3] + stt[3], 4)}


def admin_report(start: float, chart_days: int, people: dict) -> dict:
    """Everything the owner's AI usage page shows about cost, since `start` (0: since the beginning): input and
    output tokens and dollars per day, per purpose, per model, per person and per video, and the other paid
    services. Dollars come from the price list at the time of each request; rows from before costs were recorded
    count as 0. Requests on someone's own key cost the business nothing and are counted apart."""
    g, m = db.usage.c, db.media_usage.c
    now = time.time()
    names = [_day(now - 86400 * i) for i in range(chart_days - 1, -1, -1)]
    chart_from = now - 86400 * (chart_days + 1)
    daily = {d: {"day": d, "tokens_in": 0, "tokens_out": 0, "tokens": 0, "calls": 0, "usd": 0.0, "media_usd": 0.0} for d in names}
    with db.engine.connect() as c:
        for r in c.execute(sa.select(g.t, g.tokens_in, g.tokens_out, g.cost_usd).where(g.t >= chart_from)):
            d = daily.get(_day(r[0]))
            if d:
                d["tokens_in"] += int(r[1])
                d["tokens_out"] += int(r[2])
                d["tokens"] += int(r[1]) + int(r[2])
                d["calls"] += 1
                d["usd"] += _n(r[3])
        for r in c.execute(sa.select(m.t, m.cost_usd).where(m.t >= chart_from)):
            d = daily.get(_day(r[0]))
            if d:
                d["media_usd"] += _n(r[1])
        sel = sa.select(sa.func.coalesce(sa.func.sum(g.tokens_in), 0), sa.func.coalesce(sa.func.sum(g.tokens_out), 0),
                        sa.func.count(), sa.func.coalesce(sa.func.sum(g.cost_usd), 0),
                        sa.func.coalesce(sa.func.sum(sa.case((g.own == sa.true(), 1), else_=0)), 0))
        tot = c.execute(sel.where(g.t >= start) if start else sel).first()
        by_purpose = _group(c, g.purpose, start)
        by_user = _group(c, g.user_id, start)
        mq = sa.select(g.provider, g.model, sa.func.coalesce(sa.func.sum(g.tokens_in), 0), sa.func.coalesce(sa.func.sum(g.tokens_out), 0),
                       sa.func.count(), sa.func.coalesce(sa.func.sum(g.cost_usd), 0))
        if start:
            mq = mq.where(g.t >= start)
        by_model = [{"provider": r[0] or "", "model": r[1] or "", "tokens_in": int(r[2]), "tokens_out": int(r[3]), "calls": int(r[4]),
                     "usd": round(_n(r[5]), 6)}
                    for r in c.execute(mq.group_by(g.provider, g.model).order_by(sa.func.coalesce(sa.func.sum(g.cost_usd), 0).desc()).limit(25))]
        vq = sa.select(g.job_id, sa.func.max(g.place), sa.func.max(g.user_id), sa.func.coalesce(sa.func.sum(g.tokens_in), 0),
                       sa.func.coalesce(sa.func.sum(g.tokens_out), 0), sa.func.count(), sa.func.coalesce(sa.func.sum(g.cost_usd), 0)).where(g.job_id.isnot(None))
        if start:
            vq = vq.where(g.t >= start)
        by_video = {r[0]: {"id": r[0], "title": r[1] or "", "user": r[2], "tokens_in": int(r[3]), "tokens_out": int(r[4]),
                           "calls": int(r[5]), "ai_usd": _n(r[6]), "media_usd": 0.0}
                    for r in c.execute(vq.group_by(g.job_id))}
        mv = sa.select(m.job_id, sa.func.max(m.place), sa.func.max(m.user_id), sa.func.coalesce(sa.func.sum(m.cost_usd), 0)).where(m.job_id.isnot(None))
        if start:
            mv = mv.where(m.t >= start)
        for r in c.execute(mv.group_by(m.job_id)):
            v = by_video.setdefault(r[0], {"id": r[0], "title": r[1] or "", "user": r[2], "tokens_in": 0, "tokens_out": 0, "calls": 0,
                                           "ai_usd": 0.0, "media_usd": 0.0})
            v["media_usd"] += _n(r[3])
            v["title"] = v["title"] or r[1] or ""
        media_tot = _media_totals(c, start)
    for r in by_user:
        r["email"], r["name"] = people.get(r["key"], ("Deleted account", ""))
        r["id"] = r.pop("key")
    for r in by_purpose:
        r["purpose"] = r.pop("key") or "Other"
    videos = sorted(by_video.values(), key=lambda v: -(v["ai_usd"] + v["media_usd"]))[:15]
    for v in videos:
        v["usd"] = round(v["ai_usd"] + v["media_usd"], 6)
        v["ai_usd"], v["media_usd"] = round(v["ai_usd"], 6), round(v["media_usd"], 6)
        v["email"] = people.get(v.pop("user"), ("Deleted account", ""))[0]
    for d in daily.values():
        d["usd"], d["media_usd"] = round(d["usd"], 6), round(d["media_usd"], 6)
    return {"daily": [daily[d] for d in names],
            "totals": {"tokens_in": int(tot[0]), "tokens_out": int(tot[1]), "calls": int(tot[2]), "ai_usd": round(_n(tot[3]), 6),
                       "own_calls": int(tot[4]), "media_usd": media_tot["usd"], "usd": round(_n(tot[3]) + media_tot["usd"], 6)},
            "by_purpose": by_purpose, "by_user": by_user, "by_model": by_model, "by_video": videos, "media": media_tot}


def job_totals(ids) -> dict:
    """{video id: {"usd", "ai_usd", "media_usd", "calls"}} for these videos (or editor projects), from what was
    recorded for each one."""
    ids = [str(i) for i in ids if i][:500]
    if not ids:
        return {}
    g, m = db.usage.c, db.media_usage.c
    out = {}
    with db.engine.connect() as c:
        for r in c.execute(sa.select(g.job_id, sa.func.coalesce(sa.func.sum(g.cost_usd), 0), sa.func.count(),
                                     sa.func.coalesce(sa.func.sum(g.tokens_in), 0), sa.func.coalesce(sa.func.sum(g.tokens_out), 0))
                           .where(g.job_id.in_(ids)).group_by(g.job_id)):
            out[r[0]] = {"ai_usd": _n(r[1]), "calls": int(r[2]), "tokens_in": int(r[3]), "tokens_out": int(r[4]), "media_usd": 0.0}
        for r in c.execute(sa.select(m.job_id, sa.func.coalesce(sa.func.sum(m.cost_usd), 0)).where(m.job_id.in_(ids)).group_by(m.job_id)):
            out.setdefault(r[0], {"ai_usd": 0.0, "calls": 0, "tokens_in": 0, "tokens_out": 0, "media_usd": 0.0})["media_usd"] = _n(r[1])
    for v in out.values():
        v["usd"] = round(v["ai_usd"] + v["media_usd"], 6)
        v["ai_usd"], v["media_usd"] = round(v["ai_usd"], 6), round(v["media_usd"], 6)
    return out


def job_breakdown(job_id: str, people: dict) -> dict:
    """Every AI request and every other paid service recorded for one video (or editor project), with totals."""
    g, m = db.usage.c, db.media_usage.c
    with db.engine.connect() as c:
        calls = [{"t": r._mapping["t"], "purpose": r.purpose, "model": r.model or "", "provider": r.provider or "", "tokens_in": int(r.tokens_in),
                  "tokens_out": int(r.tokens_out), "usd": round(_n(r.cost_usd), 6), "own": bool(r.own),
                  "who": people.get(r.user_id, ("Deleted account", ""))[0]}
                 for r in c.execute(sa.select(g.t, g.purpose, g.model, g.provider, g.tokens_in, g.tokens_out, g.cost_usd, g.own, g.user_id)
                                    .where(g.job_id == job_id).order_by(g.t).limit(1000))]
        others = [{"t": r._mapping["t"], "kind": r.kind, "provider": r.provider, "model": r.model, "units": round(_n(r.units), 2),
                   "credits": round(_n(r.credits)), "usd": round(_n(r.cost_usd), 6), "own": bool(r.own), "note": r.note}
                  for r in c.execute(sa.select(m.t, m.kind, m.provider, m.model, m.units, m.credits, m.cost_usd, m.own, m.note)
                                     .where(m.job_id == job_id).order_by(m.t).limit(1000))]
        title = c.execute(sa.select(sa.func.max(g.place)).where(g.job_id == job_id)).scalar() or \
            c.execute(sa.select(sa.func.max(m.place)).where(m.job_id == job_id)).scalar() or ""
        media_tot = _media_totals(c, job=job_id)
    ai_usd = sum(x["usd"] for x in calls)
    return {"id": job_id, "title": title, "ai_calls": calls, "media": others,
            "totals": {"calls": len(calls), "tokens_in": sum(x["tokens_in"] for x in calls), "tokens_out": sum(x["tokens_out"] for x in calls),
                       "own_calls": sum(1 for x in calls if x["own"]), "ai_usd": round(ai_usd, 6), **{k: media_tot[k] for k in ("elevenlabs", "tts", "stt")},
                       "media_usd": media_tot["usd"], "usd": round(ai_usd + media_tot["usd"], 6)}}
