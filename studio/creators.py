"""Creator workspaces. Each user has their own: users/<user>/creators/<id>/{videos,live,creator.json,log.jsonl}."""
import copy
import json
import re
import threading
import time
from pathlib import Path

from . import atomic, automode, config, ctx, facecam, hashtags, profanity


def _root() -> Path:
    return config.user_dir(ctx.uid()) / "creators"

_lock = threading.RLock()

DEFAULTS = {"name": "", "channel": "", "clip_mode": automode.OLD_DEFAULT,
            # "ai": the AI decides which moments, how many, how long and how far apart (studio/automode.py);
            # "custom": the numbers below. A streamer saved before this choice existed counts as "custom";
            # a new streamer starts on "ai" (create)
            "style": "soft", "layout": "face", "min_len": 15, "max_len": 60, "ai_max_len": 90,
            "max_clips": 6, "min_score": 80, "auto_watch": False, "buffer_min": 20, "live_per_hour": 4, "ai_every_min": 3, "ai_only_on_spike": True, "auto_jump_pct": 60,
            "plan": "free", "decide_mode": "both", "must_clip_min": 0, "min_gap_min": 2,
            "live_speech": "auto", "reaction_clips": True, "reaction_min": 85,
            "live_lang": "auto",         # the language spoken on stream: "auto" (heard and decided once) or one chosen
            "show_screen": True,         # the platform's own player on the studio's live card (off: a small card, less data)
            "trigger_words": "clip that, clip it",
            "autopost": False, "accounts": [], "post_min_score": 75, "post_gap_min": 45, "daily_cap": 6,
            "post_order": "best",        # "best": the highest-scoring clips are posted first; "made": in the order made
            "privacy": "public", "post_footer": "", "rate_per_1k": 0.0, "channels": {},
            "niche": "other", "always_tags": [], "never_tags": [],
            # bad words (studio/profanity.py): beeped, how, how captions show them, and when a moment is not clipped
            "bleep": True, "bleep_sound": "beep", "bleep_caps": "mask", "bleep_skip": 40, "bleep_extra": [],
            # facecam split (studio/facecam.py): the webcam box and the part of the game to show, saved once as
            # [left, top, width, height] shares of the stream (None: found by itself), and the webcam part's share
            "facecam_cam": None, "facecam_game": None, "facecam_share": 40,
            "facecam_pos": "top",        # the webcam part above the game ("top") or under it ("bottom")
            "facecam_sync": 0,           # milliseconds the webcam picture is shown later (+) or earlier (-) than recorded
            "sfx": False,                # sound effects in this streamer's clips (studio/sfx.py)
            "music": "",                 # background music: "" none, "auto" (by the clip's mood) or a mood (studio/music.py)
            "transitions": False,        # a short flash on each jump cut (studio/render.py)
            "color": "",                 # the colour look: "" natural, or "vivid" (more contrast and colour, for games)
            # the 18+ check (studio/adult.py): "hold" marks clips that look 18+ and keeps them from being posted
            "adult_check": "hold", "adult_level": 80}
PLATFORMS = ("youtube", "twitch", "kick", "bilibili")
# Languages a studio can say its streamer speaks (sent to the speech service with every live piece).
LIVE_LANGS = ("auto", "ur", "hi", "en", "pa", "bn", "mr", "gu", "ta", "te", "ar", "fa", "tr", "es", "fr", "de", "pt",
              "ru", "ja", "ko", "zh")


def platform_key(url: str) -> str:
    from urllib.parse import urlparse
    h = (urlparse(url if "://" in url else "https://" + url).hostname or "").lower()
    return ("youtube" if "youtube" in h or h == "youtu.be" else "twitch" if "twitch" in h else "kick" if "kick" in h
            else "bilibili" if h in ("bilibili.com", "b23.tv") or h.endswith((".bilibili.com", ".b23.tv")) else "")


def _fix(c: dict) -> dict:
    """One channel per platform in `channels`; `channel` is the one to record from and is always one of them."""
    ch = {k: v for k, v in (c.get("channels") or {}).items() if k in PLATFORMS and v}
    if c.get("channel") and platform_key(c["channel"]) and c["channel"] not in ch.values():
        ch.setdefault(platform_key(c["channel"]), c["channel"])
    c["channels"] = ch
    if not c.get("ai_every_min"):
        c["ai_every_min"] = 3       # "Auto" (0) is gone: jumps in loudness and chat are now always checked
    if c.get("channel") not in ch.values():
        c["channel"] = next((ch[k] for k in PLATFORMS if k in ch), "")
    return c
NUMERIC = {"min_len": (5, 120), "max_len": (10, 180), "ai_max_len": (20, 90), "max_clips": (1, 20), "min_score": (0, 100), "buffer_min": (5, 120), "live_per_hour": (1, 60), "ai_every_min": (1, 30), "auto_jump_pct": (20, 300), "must_clip_min": (0, 240), "min_gap_min": (0, 60), "reaction_min": (0, 100),
           "post_min_score": (0, 100), "post_gap_min": (5, 1440), "daily_cap": (1, 50),
           "adult_level": (50, 100)}


def root(cid) -> Path:
    if not re.fullmatch(r"[\w\-]{1,60}", cid or ""):
        raise ValueError("bad creator id")
    return _root() / cid


def _clean(data: dict) -> dict:
    out = {}
    for k in DEFAULTS:
        if k not in data or (data[k] is None and not k.startswith("facecam_")):    # a box set to None is cleared
            continue
        v = data[k]
        if k in NUMERIC:
            lo, hi = NUMERIC[k]
            v = max(lo, min(hi, int(float(v))))
        elif k in ("auto_watch", "autopost", "ai_only_on_spike", "reaction_clips", "show_screen", "sfx", "transitions"):
            v = v.strip().lower() in ("1", "true", "on", "yes") if isinstance(v, str) else bool(v)
        elif k == "music":                         # "", "auto" or a mood; anything else (and "off") is no music
            from . import music
            v = music.clean(v)
        elif k == "color":
            v = "vivid" if str(v).strip().lower() == "vivid" else ""
        elif k == "channels":
            v = {p: str(u).strip()[:300] for p, u in (v.items() if isinstance(v, dict) else []) if p in PLATFORMS and str(u).strip()}
        elif k == "accounts":
            v = [str(x) for x in v][:20] if isinstance(v, list) else []
        elif k == "rate_per_1k":
            v = max(0.0, min(1000.0, float(v or 0)))
        elif k == "plan":
            v = v if v in ("free", "pro", "max") else "free"
        elif k == "clip_mode":                     # anything else is "custom"
            v = automode.clean(v)
        elif k == "decide_mode":
            v = v if v in ("both", "either") else "both"
        elif k == "live_speech":       # no longer used: live speech always goes to the cloud service. Kept so old
            v = v if v in ("auto", "local", "cloud") else "auto"      # saved settings still read and copy as before
        elif k == "live_lang":
            v = str(v).strip().lower()
            if v not in LIVE_LANGS:
                raise ValueError("Pick a speech language from the list.")
        elif k == "niche":            # what the channel is about: picks the hashtags added for the niche
            v = v if v in hashtags.NICHES else "other"
        elif k in ("always_tags", "never_tags"):   # hashtags the person always wants, or never wants, on posts
            v = hashtags.clean_list(v, hashtags.MAX_ALWAYS if k == "always_tags" else hashtags.MAX_NEVER)
        elif k == "post_order":
            v = "made" if v == "made" else "best"
        elif k == "adult_check":
            v = v if v in ("hold", "off") else "hold"
        elif k == "privacy":
            v = v if v in ("public", "unlisted", "private") else "public"
        elif k in ("facecam_cam", "facecam_game"):    # checked in studio/facecam.py (raises on a box off the frame)
            out[k] = facecam.clean_box(v)
            continue
        elif k == "facecam_share":
            v = facecam.clean_share(v)
        elif k == "facecam_pos":
            v = "bottom" if v == "bottom" else "top"
        elif k == "facecam_sync":
            v = facecam.clean_sync(v)
        elif k.startswith("bleep"):                # bad words: checked in studio/profanity.py (raises on nonsense)
            v = profanity.clean_settings({k: v})[k]
        else:
            v = str(v).strip()[:300]
        out[k] = v
    return out


_mem: dict = {}   # user -> {creator id: creator}. The files stay the truth; this saves re-reading them on every page check.


def _mine() -> dict:
    u = ctx.uid()
    got = _mem.get(u)
    if got is None:
        got = {}
        for f in sorted(_root().glob("*/creator.json")):
            try:
                c = _fix({**DEFAULTS, **json.loads(f.read_text(encoding="utf-8"))})
                got[c.get("id") or f.parent.name] = c
            except Exception:  # noqa: BLE001
                pass
        with _lock:
            got = _mem.setdefault(u, got)
    return got


def forget(uid: str):
    """Files were changed from outside this module (old data moved in): read them again next time."""
    _mem.pop(uid, None)
    ctx.bump(uid)


def all_creators() -> list:
    return [copy.deepcopy(c) for c in list(_mine().values())]


def get(cid):
    if not cid or not re.fullmatch(r"[\w\-]{1,60}", str(cid)):
        return None
    c = _mine().get(str(cid))
    return copy.deepcopy(c) if c else None


def _write(c):
    with _lock:
        d = root(c["id"])
        for sub in ("videos", "live"):
            (d / sub).mkdir(parents=True, exist_ok=True)
        atomic.write_json(d / "creator.json", c, indent=1)
        _mine()[c["id"]] = copy.deepcopy(c)
    ctx.bump()


def create(data: dict) -> dict:
    c = _fix({**DEFAULTS, "clip_mode": automode.NEW_DEFAULT, **_clean(data)})
    if not c["name"]:
        raise ValueError("Give the creator a name.")
    slug = re.sub(r"[^a-z0-9]+", "-", c["name"].lower()).strip("-")[:40] or "creator"
    cid, n = slug, 2
    while root(cid).exists():
        cid, n = f"{slug}-{n}", n + 1
    c.update(id=cid, created=time.time())
    _write(c)
    log(cid, f"Workspace created for {c['name']}")
    return c


def update(cid, data: dict) -> dict:
    c = get(cid)
    if not c:
        raise KeyError(cid)
    new = _clean(data)
    if "channels" in new and "channel" not in new and c["channel"] not in new["channels"].values():
        c["channel"] = ""  # the recording channel was removed: fall back to another one
    if "channel" in new and new["channel"] and "channels" not in new:
        new["channels"] = {**c["channels"], platform_key(new["channel"]): new["channel"]}
    c.update(new)
    _fix(c)
    if c["min_len"] >= c["max_len"]:
        raise ValueError("Shortest clip must be shorter than longest clip.")
    _write(c)
    return c


# What "copy settings" leaves alone: who the studio is (its name and channels, and everything found from them) and
# what happened in it. Posting accounts are copied only when the person asks for that too.
COPY_SKIP = ("name", "channel", "channels", "rate_per_1k",   # campaign pay belongs to each streamer
             "facecam_cam", "facecam_game")                 # and each streamer's webcam is in another place
MAX_COPY_TARGETS = 50


def copy_settings(src_cid, to: list, accounts: bool = False) -> list:
    """Give each studio in `to` the settings of `src_cid`. Every studio must be this user's own (KeyError otherwise,
    and nothing is changed). The settings go through the same checks as a normal save. Returns the changed studios."""
    src = get(src_cid)
    if not src:
        raise KeyError(src_cid)
    ids = list(dict.fromkeys(str(t) for t in to if str(t) != src["id"]))
    if len(ids) > MAX_COPY_TARGETS:
        raise ValueError(f"Copy to at most {MAX_COPY_TARGETS} streamers at a time.")
    targets = [get(t) for t in ids]
    if not all(targets):
        raise KeyError(next(t for t, c in zip(ids, targets) if not c))
    shared = _clean({k: src[k] for k in DEFAULTS if k not in COPY_SKIP and (accounts or k != "accounts") and k in src})
    if shared.get("min_len", 0) >= shared.get("max_len", 10 ** 6):
        raise ValueError("Shortest clip must be shorter than longest clip.")
    done = []
    with _lock:
        for c in targets:
            c.update(copy.deepcopy(shared))
            _fix(c)
            _write(c)
            log(c["id"], f"Settings copied from {src['name']}")
            done.append(c)
    return done


def set_profiles(cid, profiles: dict, extra: dict = None):
    """Each channel's public profile and live state, written by profiles.refresh. `profile` is the recording
    channel's one, used for the creator's picture."""
    with _lock:
        c = get(cid)
        if not c:
            return
        before = json.dumps([c.get("profiles"), {k: c.get(k) for k in (extra or {})}], sort_keys=True, default=str)
        c["profiles"] = {k: v for k, v in profiles.items() if k in c["channels"]}
        main = platform_key(c["channel"]) if c["channel"] else ""
        c["profile"] = c["profiles"].get(main) or next(iter(c["profiles"].values()), {})
        c.update(extra or {})
        same = re.sub(r'"live_at": [\d.]+', "", before) == re.sub(
            r'"live_at": [\d.]+', "", json.dumps([c["profiles"], {k: c.get(k) for k in (extra or {})}], sort_keys=True, default=str))
        if same:       # only "checked just now" moved on: remember it, but there is nothing new to save or show
            _mine()[c["id"]] = copy.deepcopy(c)
            return
        _write(c)


def log(cid, msg: str):
    if not cid or ctx.uid_or_none() is None or not root(cid).exists():
        return
    with _lock, (root(cid) / "log.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"t": time.time(), "msg": msg}) + "\n")
    ctx.bump()


def read_log(cid, n=40) -> list:
    f = root(cid) / "log.jsonl"
    if not f.exists():
        return []
    lines = f.read_text(encoding="utf-8").splitlines()[-n:]
    return [json.loads(x) for x in reversed(lines) if x.strip()]
