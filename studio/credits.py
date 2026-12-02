"""Prices, and what is left of the old credits.

Syno Clips on your own computer never charges anything: there are no balances and nothing is held back. What stays
here is the price list the AI activity page uses to show what each AI request cost in dollars, at the prices kept in
credits.json in the data folder (none are built in: AI services change them). The functions the rest of the code
calls to charge or check credits are kept as no-ops, so nothing anywhere is ever charged."""
import json
import threading
from decimal import ROUND_CEILING, Decimal, InvalidOperation

from . import config

MILLI = 1000
OUT_MSG = "This is not available right now."
STT_PURPOSE = "Speech to text (cloud)"

DEFAULTS = {"enabled": False, "usd_per_credit": 0.01, "markup": 1.0, "stt_usd_per_min": 0.0, "default_in": 0.0,
            "default_out": 0.0, "prices": []}
BOUNDS = {"usd_per_credit": (0.000001, 1000.0), "markup": (0.0, 100.0), "stt_usd_per_min": (0.0, 100.0),
          "default_in": (0.0, 100_000.0), "default_out": (0.0, 100_000.0)}
LABELS = {"usd_per_credit": "What one credit is worth", "markup": "The markup", "stt_usd_per_min": "The speech-to-text price",
          "default_in": "The default input price", "default_out": "The default output price"}

_lock = threading.Lock()
_saved = {"at": None, "data": {}}


class Insufficient(ValueError):
    pass


# ---------------------------------------------------------------- the prices
def _file():
    return config.DATA_DIR / "credits.json"


def _from_file() -> dict:
    f = _file()
    try:
        at = f.stat().st_mtime_ns
    except OSError:
        at = 0
    if _saved["at"] != at:
        try:
            data = json.loads(f.read_text(encoding="utf-8")) if at else {}
        except (OSError, ValueError):
            data = {}
        _saved.update(at=at, data=data if isinstance(data, dict) else {})
    return _saved["data"]


def settings() -> dict:
    d = _from_file()
    out = dict(DEFAULTS)
    for k in DEFAULTS:
        if k in d:
            out[k] = d[k]
    out["enabled"] = False                  # never charged
    out["prices"] = [dict(p) for p in (out.get("prices") or []) if isinstance(p, dict)]
    return out


def save_settings(body: dict) -> dict:
    """Change the default prices. Anything not sent stays as it was. Returns what changed."""
    if not isinstance(body, dict):
        raise ValueError("Bad request.")
    cur = settings()
    new = dict(cur)
    for k, (lo, hi) in BOUNDS.items():
        if k in body:
            try:
                x = float(body[k])
            except (TypeError, ValueError):
                raise ValueError(f"{LABELS[k]} has to be a number.")
            if x != x or x < lo or x > hi:
                raise ValueError(f"{LABELS[k]} has to be between {lo:g} and {hi:g}.")
            new[k] = x
    changed = [k for k in BOUNDS if new[k] != cur[k]]
    with _lock:
        f = _file()
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps({k: new[k] for k in DEFAULTS}, indent=1), encoding="utf-8")
        tmp.replace(f)
        _saved["at"] = None
    return {"changed": changed}


def price_for(provider: str, model: str, st: dict = None):
    """(input price, output price, where it came from) in dollars per million tokens: a row for this exact service and
    model first, then a row for this model on any service, then the default price."""
    st = st or settings()
    provider, model = str(provider or "").lower(), str(model or "")
    rows = [p for p in st["prices"] if p.get("enabled", True) and str(p.get("model", "")).lower() == model.lower()]
    for want in (provider, ""):
        hit = next((p for p in rows if p.get("provider", "") == want), None)
        if hit:
            return float(hit["in"]), float(hit["out"]), "model"
    return float(st["default_in"]), float(st["default_out"]), "default"


def _d(x) -> Decimal:
    try:
        return Decimal(str(x))
    except InvalidOperation:
        return Decimal(0)


def cost_usd(tokens_in, tokens_out, price_in, price_out) -> Decimal:
    return (_d(max(0, int(tokens_in))) * _d(price_in) + _d(max(0, int(tokens_out))) * _d(price_out)) / Decimal(1_000_000)


def to_milli(usd, st: dict = None) -> int:
    st = st or settings()
    per = _d(st["usd_per_credit"])
    if per <= 0:
        return 0
    return int((_d(usd) * _d(st["markup"]) * MILLI / per).to_integral_value(rounding=ROUND_CEILING))


def show(milli) -> float:
    return round(int(milli or 0) / MILLI, 3)


def span(duration, options=None) -> float:
    """How many seconds of a video are worked on: all of it, or the part chosen (never more than the video has)."""
    o = options or {}
    total = max(0.0, float(duration or 0))
    end = float(o.get("range_end") or 0) or total
    if total:
        end = min(end, total)
    return max(0.0, end - float(o.get("range_start") or 0))


# What the AI activity page calls each kind of work.
FRIENDLY = {"Video: finding clips": "Finding the best moments", "Video: editor review": "Finding the best moments",
            "Live check": "Live clipping", "Live: reaction judge": "Live clipping", "Live: words judge": "Live clipping",
            "Caption wording fix": "Captions and titles", "Caption translation": "Captions and titles",
            "Hand clip: title and hook": "Captions and titles", "Highlight reel name": "Highlight reel",
            STT_PURPOSE: "Processing the video", "AI call": "AI", "Dubbing": "Dubbing a video",
            "Dub translation": "Dubbing a video"}


def friendly(purpose: str) -> str:
    return FRIENDLY.get(purpose or "", purpose or "")


# ---------------------------------------------------------------- the checks: a video may be too long, nothing else
def check_video(uid: str, seconds: float):
    """None when this video may be clipped, else the message to show: only the longest video allowed is checked."""
    from . import plans
    mins = float(seconds or 0) / 60
    cap = plans.limits(plans.of(uid)["plan"])["max_video_min"]
    if cap and mins > cap + 0.5:
        return (f"A video can be up to {cap} minutes. This one is {mins:.0f} minutes: choose a part of it under "
                f"Fine-tune.")
    return None


def on() -> bool:
    return False


def free(uid: str = None, st: dict = None, row=None) -> bool:
    return True


def balance(uid: str) -> int:
    return 0


def per_min(uid: str) -> float:
    return 0


def own_key(uid: str) -> bool:
    return False


def own_ai(uid: str) -> bool:
    return False


def short(uid: str = None, st: dict = None):
    return None


def out(uid: str, ai: bool = True) -> bool:
    return False


def mine():
    return None


def quote(uid: str, spans):
    return None


def edit_render_rate(uid: str) -> float:
    return 0


def reserve_edit_render(uid, ref, title, seconds, completed):
    return None


def refund_edit_render(uid, token, ref, title):
    return None


def charge_minutes(*a, **k):
    return None


def charge_copyright(*a, **k):
    return None


def charge_ai(*a, **k):
    return None


def charge_stt(*a, **k):
    return None


def welcome(uid: str):
    return None


def hold(*a, **k):
    return 0


def give_back(*a, **k) -> int:
    return 0


def held(hold_id: str) -> tuple:
    return (0, 0)


def _apply(*a, **k):
    return 0


def replay_outbox() -> dict:
    return {"charged": 0, "kept": 0}
