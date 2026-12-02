"""The setup page shown before a video is made: the choices it starts with, and what the video will cost.

"Recipe" is the set of choices for a new video: how many clips and how long, the caption look, the framing, the
picture quality, the colour look, the highlight reel, bad words, "Enhance audio", music, transitions and Auto edit. Each person's remembered recipe is
kept in their own folder (recipe.json); Auto edit stays where it always was (edit.json, studio/edl.py). A video
added inside a studio starts from the studio's saved settings instead, as it always has.

Nothing here decides a price: the estimate comes from studio/credits.py, the same sum the check before a video
starts uses, so the page never promises one number while the account is held to another."""
import json

from . import atomic, config, creators, credits, ctx, edl, jobs, media, render

# What is remembered between videos. A chosen part of one video (its start and end) is never remembered.
KEYS = ("clip_mode", "ai_max_len", "max_clips", "min_len", "max_len", "style", "layout", "quality", "reel", "bleep", "enhance", "zoom", "facecam_pos", "facecam_sync", "sfx",
        "music", "transitions", "color", "post")
MAX_ITEMS = 20


def _path(uid=None):
    return config.user_dir(uid or ctx.uid()) / "recipe.json"


def _only(options) -> dict:
    """The rememberable choices out of `options`, each checked (raises ValueError on nonsense)."""
    return jobs.clean_options({k: v for k, v in (options if isinstance(options, dict) else {}).items() if k in KEYS})


def _base() -> dict:
    """What a first video starts with: the same choices the page has always offered first."""
    return {**{k: jobs.DEFAULTS[k] for k in KEYS}, "clip_mode": "ai", "style": render.DEFAULT_LOOK, "layout": "blur", "bleep": True, "facecam_pos": "top", "facecam_sync": 0, "sfx": False,
            "music": "off", "transitions": False, "color": "natural",
            "post": {"autopost": False, "accounts": [], "post_min_score": 75, "post_gap_min": 45, "daily_cap": 6, "post_order": "best"}}


def saved(uid=None) -> dict:
    """What this person asked to be remembered ({} when nothing, or when the file is damaged)."""
    try:
        return _only(json.loads(_path(uid).read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return {}


def save(options, edit=None, uid=None) -> dict:
    """Remember these choices for the next video. Auto edit, when sent, is saved as the person's Auto edit."""
    new = {**_base(), **saved(uid), **_only(options)}
    if new["min_len"] >= new["max_len"]:
        raise ValueError("The shortest clip must be shorter than the longest.")
    if edit is not None:
        edl.save(edit, uid)               # checked there (raises ValueError)
    p = _path(uid)
    p.parent.mkdir(parents=True, exist_ok=True)
    atomic.write_json(p, new)
    return new


def _clip_cap(uid) -> int:
    """The most clips one video may have on this account's plan (admins: the app's own limit)."""
    from . import plans
    return plans.clip_limit(uid)


def view(creator=None) -> dict:
    """What the setup page opens with. In a studio: the studio's saved settings (shown, and changeable for this one
    video). Otherwise: the person's remembered choices over the app's defaults."""
    uid = ctx.uid()
    c = creators.get(creator) if creator else None
    opts = _base()
    if c:
        opts.update({k: c[k] for k in ("max_clips", "min_len", "max_len", "style", "layout", "facecam_pos", "facecam_sync", "sfx") if k in c})
        opts["clip_mode"] = c.get("clip_mode") or "custom"     # "AI decides" or the streamer's own numbers
        opts["music"] = c.get("music") or "off"                 # the streamer's "" (no music) is "off" on the page
        opts["transitions"] = bool(c.get("transitions"))
        opts["color"] = "vivid" if c.get("color") == "vivid" else "natural"
        opts["bleep"] = c.get("bleep") is not False
        from . import posting
        opts["post"] = {k: c.get(k) for k in posting.POST_KEYS}      # the streamer's posting settings, changeable here
    else:
        opts.update(saved(uid))
    cap = _clip_cap(uid)
    opts["max_clips"] = min(int(opts["max_clips"]), cap)
    from . import music
    return {"options": opts, "edit": edl.prefs(uid), "speeds": list(edl.SPEEDS), "remembered": bool(not c and saved(uid)),
            # the music moods, and which have a track in the owner's library (a mood without one plays no music)
            "music": [{"id": m, "name": music.NAMES[m], "ready": bool(music.files(m))} for m in music.MOODS],
            "studio": {"id": c["id"], "name": c.get("name") or ""} if c else None,
            "limits": {**{k: list(v) for k, v in jobs.LIMITS.items() if k != "quality"}, "max_clips": [1, cap]}}


def _seconds(item) -> float:
    """One video's length in seconds, or 0 when it is not known yet. A link's length is what the server itself read
    when the link was pasted; a file's is what the browser read from it (only ever used for this estimate)."""
    if not isinstance(item, dict):
        return 0.0
    url = str(item.get("url") or "").strip()[:500]
    if url:
        seen = media._PREVIEWS.get(url) or {}
        return 0.0 if seen.get("is_live") else max(0.0, float(seen.get("duration") or 0))
    try:
        d = float(item.get("duration") or 0)
    except (TypeError, ValueError):
        return 0.0
    return d if 0 < d <= config.MAX_VIDEO_HOURS * 3600 else 0.0


def quote(items, options=None, creator=None) -> dict:
    """What the summary panel shows: the choices as they will really be used (inside their limits) and
    how much video that is. Raises ValueError on choices
    that could not start a video."""
    uid = ctx.uid()
    c = creators.get(creator) if creator else None
    if creator and not c:
        raise LookupError("No such streamer")
    base = view(creator)["options"]
    chosen = jobs.clean_options(options)
    edit = chosen.pop("edit", None) or edl.prefs(uid)
    opts = {**base, "range_start": None, "range_end": None, **chosen}
    if opts["min_len"] >= opts["max_len"]:                     # the same rule a new video follows (jobs.create)
        opts["min_len"] = max(5, opts["max_len"] - 5)
    opts["max_clips"] = min(int(opts["max_clips"]), _clip_cap(uid))
    items = list(items if isinstance(items, list) else [])[:MAX_ITEMS]
    spans = [credits.span(s, opts) if s else None for s in map(_seconds, items)]
    known = [s for s in spans if s]
    out = {"videos": len(items), "known": len(known), "seconds": round(sum(known), 1), "options": opts, "edit": edit,
           "warning": None}
    for s in known:                       # the reason a video of this length would be refused, said before it is sent
        why = credits.check_video(uid, s)
        if why:
            out["warning"] = why
            break
    return out
