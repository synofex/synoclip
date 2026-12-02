"""What an account may use. There are no plans to choose, buy or change: every account has everything, with the
server's own limits for videos, clips and storage. Nothing is paid for, so no work is charged in credits.

The functions keep the names they had when there were plans, so every part of the app asks the same questions
(has, need, limits_for, ...) and gets the same answer for everyone."""
from . import atomic, config, ctx

AI_NAME = "SynoClips AI"          # what the AI is called everywhere people see it: there is one AI, ours
PERIOD_DAYS = 30

# The one built-in plan everyone is on. Limits of None mean the server's own limit (SYNOFEX_MAX_USER_GB for storage,
# SYNOFEX_MAX_LIVE_PER_USER / SYNOFEX_MAX_LIVE_HOURS for live streams); keep_days None: videos are kept.
PLAN = {"id": "unlimited", "name": "Unlimited", "unlimited": True, "price_usd": None, "period": "", "credits": None,
        "per_min": 0, "is_default": False, "max_video_min": 600, "max_clips": 20, "max_active": 10,
        "daily_videos": 1000, "monthly_videos": None, "storage_gb": None, "keep_days": None, "max_streams": None,
        "max_stream_hours": None, "watermark": False}
LIMITS = {k: PLAN[k] for k in ("max_video_min", "max_clips", "max_active", "daily_videos", "monthly_videos",
                               "storage_gb", "keep_days", "max_streams", "max_stream_hours")}

# Every feature, by id and plain name. All are on for everyone (Bilibili posting with a cookie still needs the
# cookie switch).
FEATURE_NAMES = {
    "live": "Live recording", "autopost": "Auto-posting", "bilibili_cookie": "Bilibili posting with a cookie",
    "schedule": "Schedule", "analytics": "Analytics", "editor": "Video editor", "dubbing": "Dubbing",
    "reel": "Highlight reel", "looks": "Custom caption looks", "split": "Facecam split",
    "webcam": "Drawing the webcam box", "music": "Music bed", "sfx": "Sound effects",
    "transitions": "Transitions on cuts", "vivid": "Vivid colour", "enhance": "Enhance audio", "zoom": "Auto zoom",
    "api": "Webhooks and API keys", "assistants": "AI assistants",
}
FEATURE_IDS = tuple(FEATURE_NAMES)
NOT_ON_PLAN = "{name} isn't available on this account."

MAX_CLIP_OVERRIDE = 100


class Refused(ValueError):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


def feature_name(fid: str) -> str:
    return FEATURE_NAMES.get(fid) or fid


def feats_for(uid: str = None) -> dict:
    """{feature id: allowed} for an account: everything."""
    return {fid: True for fid in FEATURE_IDS}


def has(uid: str, fid: str) -> bool:
    """May this account use this feature now? Yes: every account has every feature."""
    return True


def need(fid: str, uid: str = None):
    """For a web route: every account has every feature, so nothing is refused."""
    return None


def of(uid: str) -> dict:
    """The plan this account is on: the built-in one. {plan, started_at, renews_at}."""
    return {"plan": dict(PLAN), "started_at": None, "renews_at": None}


def is_free(plan: dict = None) -> bool:
    return False


def unlimited(uid: str) -> bool:
    """Is this account's work free of credit charges? Yes, for everyone."""
    return True


def own_key(uid: str) -> bool:
    """Nobody brings their own AI key: everyone runs on SynoClips AI. Kept so older callers still work."""
    return False


def limits(plan: dict = None) -> dict:
    return dict(LIMITS, auto_publish=True)


def limits_for(uid: str) -> dict:
    return limits()


def priority(uid: str) -> int:
    """Whose video goes first in the line: admins, then everyone else."""
    try:
        from . import auth
        u = auth.get_user(uid)
        return 2 if u and u.is_admin else 1
    except Exception:  # noqa: BLE001
        return 1


def brand_for(uid: str) -> dict:
    """What is added to this person's clips: no watermark and no outro."""
    return {"watermark": "", "opacity": 92, "outro": ""}


def clip_limit_override(uid: str):
    value = atomic.read_json(config.user_dir(uid) / "clip-limit.json", None)
    return value if type(value) is int and 1 <= value <= MAX_CLIP_OVERRIDE else None


def set_clip_limit(uid: str, value):
    if value is not None and (type(value) is not int or not 1 <= value <= MAX_CLIP_OVERRIDE):
        raise Refused(f"Enter a whole number between 1 and {MAX_CLIP_OVERRIDE}, or clear the override.")
    atomic.write_json(config.user_dir(uid) / "clip-limit.json", value)
    ctx.bump(uid)


def clip_limit(uid: str) -> int:
    return max(int(LIMITS["max_clips"]), clip_limit_override(uid) or 0)


def brief(uid: str):
    """The limits the pages show, for the pages' status. Cheap."""
    return {"id": PLAN["id"], "name": PLAN["name"], "own_ai_key": False, "unlimited": True, "free": False,
            "storage_gb": LIMITS["storage_gb"], "keep_days": LIMITS["keep_days"], "feats": feats_for(uid)}
