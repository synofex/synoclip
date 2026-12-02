"""Dubbing: a video editor project's edited sound spoken again in another language, by ElevenLabs.

How it goes:
1. The person asks for a quote. The price is the length of the *edited* sound (after cuts, removed silences and speed),
   in minutes, times the provider's price per minute: an estimate of what ElevenLabs bills its account holder. Syno
   Clips itself charges nothing (studio/credits.py).
2. They press Dub.
3. The edited sound is sent to ElevenLabs. We ask every 10 seconds whether it is done (up to 2 hours), then fetch the
   dubbed sound and its captions, and remove the dub from ElevenLabs.

A dub belongs to one version of the edit. When the person cuts more or changes the speed afterwards, the dub no
longer fits the picture: it is shown as out of date, and exporting with it is refused until it is dubbed again.

There are two kinds of dub. This file is the "premium" one (the speaker's own voice, by ElevenLabs). The cheaper
"fast" one (the captions translated by the AI and read out by a text-to-speech voice) is in studio/fast_dub.py; its
settings are kept here with the rest, and both use the same extra.

The owner's settings (data/editor.json) hold the ElevenLabs key and the voice service's key. That file can only be read
by the server, and the keys are never sent back to any page: only whether one is saved and its last four characters."""
import hashlib
import json
import os
import re
import threading
import time
from decimal import ROUND_CEILING, Decimal

import httpx

from . import config, credits, ctx, safe, workq

API = "https://api.elevenlabs.io/v1"
POLL_EVERY = 10              # seconds between "is it done?" questions
POLL_FOR = 2 * 3600          # give up after this long
PURPOSE = "Dubbing"

LANG_NAMES = {"en": "English", "hi": "Hindi", "ur": "Urdu", "ar": "Arabic", "es": "Spanish", "fr": "French",
              "de": "German", "pt": "Portuguese", "it": "Italian", "id": "Indonesian", "tr": "Turkish", "ru": "Russian",
              "ja": "Japanese", "ko": "Korean", "zh": "Chinese", "bn": "Bengali", "ta": "Tamil", "te": "Telugu",
              "fil": "Filipino", "ms": "Malay", "nl": "Dutch", "pl": "Polish", "sv": "Swedish", "uk": "Ukrainian",
              "vi": "Vietnamese", "th": "Thai", "el": "Greek", "cs": "Czech", "ro": "Romanian", "hu": "Hungarian",
              "da": "Danish", "fi": "Finnish", "no": "Norwegian", "he": "Hebrew", "fa": "Persian", "sk": "Slovak",
              "bg": "Bulgarian", "hr": "Croatian"}
DEFAULT_LANGS = ["en", "hi", "ur", "ar", "es", "fr", "de", "pt", "it", "id", "tr", "ru", "ja", "ko", "zh", "bn", "ta",
                 "te", "fil", "ms"]
# The voices of the fast dub: an id the voice service knows, and whether it sounds male or female.
DEFAULT_VOICES = [{"id": "onyx", "gender": "male"}, {"id": "echo", "gender": "male"}, {"id": "nova", "gender": "female"},
                  {"id": "shimmer", "gender": "female"}]
GENDERS = ("male", "female", "neutral")
DEFAULTS = {"enabled": True, "dubbing": False, "provider": "elevenlabs", "api_key": "", "usd_per_min": 0.50,
            "extra": 0.10, "languages": DEFAULT_LANGS,
            # premium dubs voice our own faithful translation (ElevenLabs manual mode); off: ElevenLabs translates
            "faithful": True,
            "max_minutes_free": 30, "max_minutes_paid": 180,
            # the fast dub (studio/fast_dub.py): any service that speaks OpenAI's /audio/speech
            "fast_dub": False, "tts_base_url": "https://api.openai.com/v1", "tts_model": "tts-1", "tts_key": "",
            "tts_voices": DEFAULT_VOICES, "tts_usd_per_1m_chars": 15.0}
NUMBERS = {"usd_per_min": (0.0, 100.0, "The price per minute"), "extra": (0.0, 10.0, "The extra for our backend"),
           "max_minutes_free": (1, 1440, "The longest video on a free plan"),
           "max_minutes_paid": (1, 1440, "The longest video on a paid plan"),
           "tts_usd_per_1m_chars": (0.0, 10000.0, "The voice price per million characters")}
SWITCHES = ("enabled", "dubbing", "fast_dub", "faithful")
KEYS = {"api_key": "SYNOFEX_ELEVENLABS_KEY", "tts_key": "SYNOFEX_TTS_KEY"}     # each key, and the .env setting it may come from
PROVIDERS = ("elevenlabs",)
_LANG = re.compile(r"[a-z]{2,3}(-[a-z]{2,4})?")
_KEY = re.compile(r"[A-Za-z0-9_\-]{16,200}")
_TTS_KEY = re.compile(r"[\x21-\x7e]{8,400}")
_MODEL = re.compile(r"[\w.\-:/@]{1,120}")
_VOICE = re.compile(r"[\w.\-]{1,60}")
_lock = threading.Lock()
_charge_lock = threading.Lock()


class Refused(ValueError):
    """Something the person (or the owner) asked for that cannot be done. `status` is the web answer's code."""
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


# ---------------------------------------------------------------- the owner's settings
def _file():
    return config.DATA_DIR / "editor.json"


def _read() -> dict:
    try:
        d = json.loads(_file().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(d: dict):
    """Saved so that only the server can read it (it holds the ElevenLabs key)."""
    from . import atomic
    with _lock:
        f = _file()
        f.parent.mkdir(parents=True, exist_ok=True)
        atomic.write_json(f, d, indent=1, mode=0o600)


def settings() -> dict:
    """Every setting, the saved value or the default. Includes the key: never send this to a page."""
    d = _read()
    out = {k: (list(v) if isinstance(v, list) else v) for k, v in DEFAULTS.items()}
    for k in DEFAULTS:
        if k in d:
            out[k] = d[k]
    for k, env in KEYS.items():
        if not out[k]:
            out[k] = config.env(env, "").strip()
    return out


def key_set() -> bool:
    return bool(settings()["api_key"])


def dubbing_on() -> bool:
    """Premium dubbing (ElevenLabs) is switched on and has its key."""
    st = settings()
    return bool(st["enabled"] and st["dubbing"] and st["api_key"])


def local_voice(st: dict = None) -> bool:
    """Is the voice service on this computer or its network (an open-source voice such as Kokoro or Chatterbox
    running here)? Such a service needs no key."""
    import ipaddress
    from urllib.parse import urlparse
    st = st or settings()
    try:
        host = (urlparse(str(st.get("tts_base_url") or "")).hostname or "").lower()
    except ValueError:
        return False
    if host in ("localhost", "host.docker.internal") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private


def fast_on() -> bool:
    """The fast dub is switched on and the voice service has an address, a model and a key (no key for a voice
    service on this computer)."""
    st = settings()
    return bool(st["enabled"] and st["fast_dub"] and (st["tts_key"] or local_voice(st)) and st["tts_base_url"]
                and st["tts_model"])


def voices() -> list:
    """The fast dub's voices for the pages: [{id, name, gender}]."""
    out = []
    for v in settings()["tts_voices"] or []:
        if isinstance(v, dict) and _VOICE.fullmatch(str(v.get("id") or "")):
            g = v.get("gender") if v.get("gender") in GENDERS else ""
            out.append({"id": v["id"], "gender": g,
                        "name": v["id"].replace("_", " ").replace("-", " ").title() + (f" ({g})" if g else "")})
    return out


def _clean_voices(v) -> list:
    """The voices as the owner typed them: "onyx:male, nova:female", or a list of those, or of {id, gender}."""
    if isinstance(v, str):
        v = [x for x in re.split(r"[\s,]+", v) if x]
    if not isinstance(v, list) or not v or len(v) > 30:
        raise Refused("List at least one voice, such as onyx:male, nova:female.")
    out = []
    for x in v:
        if isinstance(x, dict):
            vid, g = str(x.get("id") or "").strip(), str(x.get("gender") or "").strip().lower()
        else:
            vid, _, g = str(x).strip().partition(":")
            g = g.strip().lower()
        if not _VOICE.fullmatch(vid):
            raise Refused(f"\"{vid[:20]}\" is not a voice name. Use the voice's id, such as onyx or nova.")
        if g and g not in GENDERS:
            raise Refused(f"Write male or female after a voice, such as {vid}:female.")
        if all(o["id"] != vid for o in out):
            out.append({"id": vid, "gender": g})
    return out


def lang_name(code: str) -> str:
    return LANG_NAMES.get(code, code.upper())


def save_settings(body: dict) -> list:
    """Change the settings. Anything not sent stays as it was; an empty key leaves the saved key alone. Returns the
    names of what changed (never the key itself)."""
    if not isinstance(body, dict):
        raise Refused("Bad request.")
    cur = settings()
    new = dict(cur)
    for k in SWITCHES:
        if k in body:
            if not isinstance(body[k], bool):
                raise Refused("Bad request.")
            new[k] = body[k]
    if "provider" in body:
        if body["provider"] not in PROVIDERS:
            raise Refused("ElevenLabs is the only dubbing service for now.")
        new["provider"] = body["provider"]
    for k, (lo, hi, name) in NUMBERS.items():
        if k in body:
            try:
                x = float(body[k])
            except (TypeError, ValueError):
                raise Refused(f"{name} has to be a number.")
            if x != x or x < lo or x > hi:
                raise Refused(f"{name} has to be between {lo:g} and {hi:g}.")
            new[k] = int(x) if k.startswith("max_") else round(x, 4)
    if "languages" in body:
        v = body["languages"]
        if isinstance(v, str):
            v = [x for x in re.split(r"[\s,]+", v) if x]
        if not isinstance(v, list) or not v or len(v) > 80:
            raise Refused("List at least one language, as short codes such as es, fr or hi.")
        langs = []
        for x in v:
            x = str(x).strip().lower()
            if not _LANG.fullmatch(x):
                raise Refused(f"\"{x[:12]}\" is not a language code. Use short codes such as es, fr or hi.")
            if x not in langs:
                langs.append(x)
        new["languages"] = langs
    for field in ("api_key",):
        key = str(body.get(field) or "").strip()
        if key:
            if not _KEY.fullmatch(key):
                raise Refused("That does not look like an ElevenLabs API key. Copy it again from your ElevenLabs profile.")
            new[field] = key
    if "tts_base_url" in body:
        u = str(body["tts_base_url"] or "").strip().rstrip("/")
        if not re.fullmatch(r"https?://[^\s<>\"']{3,290}", u):
            raise Refused("The voice service's address has to start with http:// or https://, for example https://api.openai.com/v1")
        new["tts_base_url"] = u
    if "tts_model" in body:
        m = str(body["tts_model"] or "").strip()
        if not _MODEL.fullmatch(m):
            raise Refused("Enter the voice model's id, such as tts-1 or gpt-4o-mini-tts.")
        new["tts_model"] = m
    if "tts_voices" in body:
        new["tts_voices"] = _clean_voices(body["tts_voices"])
    if str(body.get("tts_key") or "").strip():
        k = str(body["tts_key"]).strip()
        if not _TTS_KEY.fullmatch(k):
            raise Refused("That does not look like an API key. Copy it again from the voice service.")
        new["tts_key"] = k
    from . import ai
    typed = bool(str(body.get("tts_key") or "").strip())
    if new["tts_key"] and not typed and not ai.same_place(new["tts_base_url"], cur["tts_base_url"]):
        # the saved voice key is only ever sent where it was saved for: a new address needs the key typed again
        raise Refused("The voice service's address changed, so paste its key again. A saved key is never sent to a different address.")
    changed = [k for k in DEFAULTS if new[k] != cur[k]]
    saved = {k: new[k] for k in DEFAULTS}
    for k, env in KEYS.items():
        if saved[k] == config.env(env, "").strip() and not _read().get(k):
            saved[k] = ""                     # a key from .env stays in .env, never copied into the file
    _write(saved)
    names = {"api_key": "the dubbing ElevenLabs key", "tts_key": "the voice service key"}
    return [names.get(k, k) for k in changed]


def forget_key(which: str = "api_key"):
    """Remove a saved key: the ElevenLabs one or the fast dub's voice service one ("tts_key")."""
    if which not in KEYS:
        raise Refused("Bad request.")
    d = _read()
    d[which] = ""
    _write(d)


def public_settings() -> dict:
    """The settings for Settings, Dubbing: everything except the key itself."""
    st = settings()
    k, t = st["api_key"], st["tts_key"]
    out = {x: st[x] for x in DEFAULTS if x not in KEYS}
    out.update(key_set=bool(k), key_hint=k[-4:] if len(k) >= 12 else "",
               tts_key_set=bool(t), tts_key_hint=t[-4:] if len(t) >= 12 else "", fast_ready=fast_on(),
               voices_named=voices(), languages_named=[{"code": c, "name": lang_name(c)} for c in st["languages"]])
    return out


# ---------------------------------------------------------------- who may do what
def _account(uid: str):
    """(is admin, is on a free plan) for this account. Admins are never held back by plan limits."""
    from . import auth, plans
    u = auth.get_user(uid)
    if u is not None and u.is_admin:
        return True, False
    try:
        return False, plans.is_free(plans.of(uid)["plan"])
    except Exception:  # noqa: BLE001
        return False, True


def own_key(uid) -> str:
    """Own ElevenLabs keys are no longer used: dubbing runs on the server's account."""
    return ""


def own_tts(uid):
    """Own voice services are no longer used: the fast dub runs on the server's."""
    return None


def voices_for(uid) -> list:
    """The fast dub's voices for this account: its own voice service's when it saved one, else the server's."""
    from . import mykeys
    return mykeys.voices(uid) if own_tts(uid) else voices()


def limits(uid: str) -> dict:
    """What this account may do: {"can_edit", "can_dub", "max_minutes"} with the reasons in words when not. With its
    own key, a kind of dub is open to anyone who may use the editor: their service bills them, not this server."""
    st = settings()
    admin, free = _account(uid)
    from . import plans
    # the features (studio/plans.py FEATURES) say who gets the video editor and dubbing; the Dubbing page makes
    # its projects the same way, so either tick may start a project ("can_project"), only the editor's may edit one
    ed = admin or plans.has(uid, "editor")
    dubs = admin or plans.has(uid, "dubbing")
    can_edit = bool(st["enabled"]) and ed
    can_project = bool(st["enabled"]) and (ed or dubs)
    plan_ok = bool(st["enabled"]) and dubs
    can_premium = plan_ok and (bool(own_key(uid)) or dubbing_on())
    can_fast = plan_ok and (bool(own_tts(uid)) or fast_on())
    can_dub = can_premium or can_fast
    if admin:
        mins = max(int(st["max_minutes_paid"]), int(min(config.MAX_VIDEO_HOURS, 100) * 60))
    else:
        mins = int(st["max_minutes_free"] if free else st["max_minutes_paid"])
    why_edit = ("" if can_edit else "The video editor is switched off for now." if not st["enabled"] else
                plans.NOT_ON_PLAN.format(name="The video editor"))
    why_dub = ("" if can_dub else "The video editor is switched off for now." if not st["enabled"] else
               plans.NOT_ON_PLAN.format(name="Dubbing") if not plan_ok else
               "Dubbing is not available yet. You can add your own ElevenLabs or voice service key in Integrations.")
    return {"can_edit": can_edit, "can_project": can_project, "can_dub": can_dub, "can_premium": can_premium, "can_fast": can_fast, "max_minutes": mins,
            "free_plan": free and not admin, "why_edit": why_edit, "why_dub": why_dub}


def user_settings(uid: str) -> dict:
    """The settings a person's page needs. The prices are not among them."""
    st = settings()
    lim = limits(uid)
    mine_el, mine_tts = bool(own_key(uid)), bool(own_tts(uid))
    return {"enabled": bool(st["enabled"]), "dubbing": dubbing_on() or fast_on() or mine_el or mine_tts,
            "premium": dubbing_on() or mine_el, "fast": fast_on() or mine_tts,
            "own_premium": mine_el, "own_fast": mine_tts,
            "languages": [{"code": c, "name": lang_name(c)} for c in st["languages"]],
            "voices": voices_for(uid) if (fast_on() or mine_tts) else [],
            "max_minutes": lim["max_minutes"], "can_edit": lim["can_edit"], "can_project": lim["can_project"], "can_dub": lim["can_dub"],
            "can_premium": lim["can_premium"], "can_fast": lim["can_fast"], "why_edit": lim["why_edit"], "why_dub": lim["why_dub"]}


# ---------------------------------------------------------------- the price
def segments_sig(segments: list, speed: float) -> str:
    """A short fingerprint of the edit a dub was made from: the kept parts and the speed."""
    norm = [[round(float(a), 2), round(float(b), 2)] for a, b in segments]
    return hashlib.sha1(json.dumps({"s": norm, "v": round(float(speed), 2)}).encode()).hexdigest()[:16]


def is_stale(dub: dict, segments: list, speed: float) -> bool:
    return bool(dub) and dub.get("status") in ("queued", "dubbing", "ready") and dub.get("segments_sig") != segments_sig(segments, speed)


def quote(uid: str, seconds: float) -> dict:
    """What dubbing `seconds` of edited sound costs this account: minutes x ElevenLabs' price, as an
    estimate. Syno Clips itself charges nothing, so `free` is always true."""
    st = settings()
    own = bool(own_key(uid))
    secs = int(Decimal(str(max(0.0, float(seconds)))).to_integral_value(rounding=ROUND_CEILING))
    minutes = Decimal(secs) / 60
    cost = minutes * Decimal(str(st["usd_per_min"]))
    cs = credits.settings()
    per = Decimal(str(cs["usd_per_credit"]))
    milli = int((cost * (1 + Decimal(str(st["extra"]))) * credits.MILLI / per).to_integral_value(rounding=ROUND_CEILING)) if per > 0 else 0
    free = not cs["enabled"] or credits.free(uid, cs)
    have = credits.balance(uid) if cs["enabled"] else 0
    if own:                              # their own ElevenLabs key: ElevenLabs bills them, nothing is taken here
        return {"seconds": secs, "minutes": round(float(minutes), 3), "milli": 0, "credits": 0.0, "cost_usd": 0.0,
                "balance": credits.show(have), "free": free, "enough": True, "own": True}
    return {"seconds": secs, "minutes": round(float(minutes), 3), "milli": 0 if free else milli,
            "credits": 0.0 if free else credits.show(milli), "cost_usd": round(float(cost), 4),
            "balance": credits.show(have), "free": free, "enough": free or have >= milli, "own": False}


def new_hold(pid: str, lang: str) -> str:
    """The key the money taken for one dub is kept under: every refund for it goes through this key, so together
    they can never give back more than was taken (credits.give_back)."""
    import secrets
    return f"dub:{pid}:{lang}:{secrets.token_hex(6)}"[:80]


def _charge(uid: str, q: dict, lang: str, pid: str, title: str, hold: str):
    credits.hold(uid, hold, q["milli"], purpose=PURPOSE, job_id=pid, title=title, provider="elevenlabs",
                 cost_usd=q["cost_usd"], note=f"{q['minutes']:g} min to {lang}")


def _refund(uid: str, milli: int, lang: str, pid: str, title: str, hold: str = ""):
    """Give back what a failed dub took. With a hold (every dub charged since holds exist): whatever of it has not been
    given back yet, once. An older dub without one: its recorded amount (its status makes sure it happens once)."""
    try:
        note = f"Dub to {lang} failed"
        if hold:
            return credits.give_back(uid, hold, None, purpose=PURPOSE, job_id=pid, title=title, provider="elevenlabs", note=note)
        credits._apply(uid, int(milli), "refund", purpose=PURPOSE, job_id=pid, title=title, provider="elevenlabs", note=note)
        return int(milli)
    except Exception as e:  # noqa: BLE001
        print(f"Could not give back dubbing credits: {str(e)[:160]}", flush=True)
        try:
            from . import health
            health.raise_alert("credits:refund", "A dub's credits could not be given back",
                               f"A failed dub to {lang} could not refund its credits: {str(e)[:200]}", "critical",
                               "", kind="credits")
        except Exception:  # noqa: BLE001
            pass
        return 0


# ---------------------------------------------------------------- the edit a dub was paid for
# What a dub is made from is fixed the moment it is paid for: the kept parts and the speed (and, for the fast dub,
# the lines of speech). It is kept in its own file beside the project, never read again from the live edit, so
# cutting more or widening the edit while the dub waits changes nothing about what is sent (or what it costs): that
# later edit only shows the dub as out of date, as before.
def _frozen_file(uid: str, pid: str, lang: str):
    from . import editor
    return editor.folder(uid, pid) / f"dub-{lang}.paid.json"


def freeze(uid: str, pid: str, lang: str, p: dict, extra: dict = None) -> str:
    """Write down the edit this dub is paid for. Returns its fingerprint (kept in the dub's record)."""
    segs = [[float(a), float(b)] for a, b in (p["edit"]["segments"] or [[0.0, float(p.get("duration") or 0)]])]
    data = {"segments": segs, "speed": float(p["edit"]["speed"]), **(extra or {})}
    f = _frozen_file(uid, pid, lang)
    tmp = f.with_name(f.name + ".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(f)
    return hashlib.sha1(f.read_bytes()).hexdigest()[:16]


def frozen(uid: str, pid: str, lang: str, d: dict):
    """The edit this dub was paid for, or None when it is missing or not the one written down at payment."""
    try:
        raw = _frozen_file(uid, pid, lang).read_bytes()
        if not d.get("paid_sig") or hashlib.sha1(raw).hexdigest()[:16] != d["paid_sig"]:
            return None
        data = json.loads(raw)
        return data if isinstance(data, dict) and data.get("segments") else None
    except (OSError, ValueError):
        return None


def paid_project(p: dict, fz: dict) -> dict:
    """A copy of the project with the paid-for edit in place of the live one (for making the dub's sound)."""
    q = json.loads(json.dumps(p))
    q["edit"]["segments"] = [list(s) for s in fz["segments"]]
    q["edit"]["speed"] = fz["speed"]
    return q


# ---------------------------------------------------------------- ElevenLabs
def _scrub(text, key: str) -> str:
    """Text safe to show or log: never the key, never a server path."""
    t = str(text or "")
    if key:
        t = t.replace(key, "<key>")
    return safe.friendly(t, 300)


def _said(r) -> str:
    try:
        d = r.json()
        det = d.get("detail") if isinstance(d, dict) else None
        if isinstance(det, dict):
            return str(det.get("message") or det.get("status") or det)
        return str(det or d)
    except Exception:  # noqa: BLE001
        return r.text[:300]


def _http(method: str, path: str, key: str = None, timeout=30, own: bool = None, *, api_version=1, service="elevenlabs", **kw):
    """One call to ElevenLabs. Raises Refused with a plain message (and never the key) when it goes wrong. `own`: the
    key is the person's own (the message then points to their Integrations page)."""
    server_key = settings()["api_key"]
    key = key if key is not None else server_key
    if own is None:
        own = bool(key) and key != server_key
    if not key:
        raise Refused("Dubbing is not set up yet: add an ElevenLabs key in Settings, Dubbing.", 503)
    from . import health
    try:
        r = httpx.request(method, API.removesuffix("/v1") + f"/v{api_version}" + path,
                          headers={"xi-api-key": key}, timeout=timeout, **kw)
    except httpx.HTTPError as e:
        health.failed(service, f"Couldn't reach ElevenLabs ({type(e).__name__})", own=own)
        raise Refused(f"Couldn't reach ElevenLabs ({_scrub(type(e).__name__, key)}). Try again in a moment.", 502)
    _health(r, path, key, own, service)
    if r.status_code == 401:
        # ElevenLabs answers 401 both for a wrong key and for a good key that lacks a permission (its keys can be
        # limited to some features). Say which, in ElevenLabs' own words, so a working key is never called wrong.
        said = _scrub(_said(r), key)
        if "permission" in said.lower():
            permission = ("Voices: Write to add shared voices" if path.startswith("/voices/add/") else
                          "Voices: Read to list voices" if path.startswith(("/voices", "/shared-voices")) else
                          "Text to Speech" if path.startswith("/text-to-speech/") else "Dubbing (and User read for the test)")
            raise Refused("ElevenLabs accepted the key but it is missing a permission: " + said + " Edit the key at "
                          f"elevenlabs.io (Developers, API keys) and allow {permission}.", 502)
        help_text = "Check your key in Integrations, ElevenLabs." if own else "Check it in Settings, Dubbing."
        raise Refused("ElevenLabs refused the key (" + said[:160] + "). " + help_text, 502)
    if r.status_code in (402, 429) and "quota" in r.text.lower():
        raise Refused("Your ElevenLabs account has run out of credit." if own else "The ElevenLabs account has run out of credit.", 502)
    if r.status_code == 429:
        err = Refused("ElevenLabs is busy right now. Try again in a few minutes.", 502)
        err.http = 429
        raise err
    if r.status_code >= 400:
        e = Refused(f"ElevenLabs said no ({r.status_code}): {_scrub(_said(r), key)}", 502)
        e.http = r.status_code                # what ElevenLabs answered (a request it will not take: 400, 403, 422)
        raise e
    return r


def _health(r, path: str, key: str, own: bool, service: str):
    """Tell the health checks (studio/health.py) about the server key's problems; a person's own key is only
    counted there. Reading the account (/user/...) may be refused to a key limited to dubbing: that is no problem."""
    try:
        from . import health
        if r.status_code < 400:
            return health.ok(service, own)
        said = _scrub(_said(r), key)
        kind = health.http_kind(r.status_code, said + " " + r.text[:300])
        if kind == "permission" and path.startswith("/user"):
            return
        if kind:
            health.provider_problem(service, kind, f"ElevenLabs answered {r.status_code}: {said[:240]}", own=own)
        elif r.status_code == 429 or r.status_code >= 500:
            health.failed(service, f"ElevenLabs answered {r.status_code}", own=own)
    except Exception:  # noqa: BLE001 - telling never breaks a dub
        pass


def test_key(key: str = None) -> dict:
    """Is the saved key accepted? Asks ElevenLabs for the account's subscription. `key`: a person's own key."""
    own = key is not None
    key = key if own else settings()["api_key"]
    if not key:
        raise Refused("Add the ElevenLabs key first.")
    try:
        r = _http("GET", "/user/subscription", key, timeout=20, own=own)
    except Refused as e:
        if "missing a permission" not in str(e):
            raise
        # A key limited to dubbing may not read the account: check it on the dubbing list instead (no cost)
        _http("GET", "/dubbing?page_size=1", key, timeout=20, own=own)
        return {"ok": True, "plan": "", "characters_left": None,
                "note": "The key can dub. It is not allowed to read the account, so the plan is not shown."}
    try:
        d = r.json()
    except ValueError:
        d = {}
    used, limit = d.get("character_count"), d.get("character_limit")
    return {"ok": True, "plan": str(d.get("tier") or ""),
            "characters_left": (int(limit) - int(used)) if isinstance(used, int) and isinstance(limit, int) else None}


def _say_file(folder, lang: str):
    """dub-<lang>.say.json beside the dub: what it says (our lines and their translation), the language it was said
    in, the kept parts it was made from, and how ElevenLabs was asked (manual or automatic)."""
    from pathlib import Path
    return Path(folder) / f"dub-{lang}.say.json"


def said(folder, lang: str) -> dict:
    from . import atomic
    got = atomic.read_json(_say_file(folder, lang), {})
    return got if isinstance(got, dict) else {}


# ElevenLabs answers these when it will not take a request as it is (manual mode not on the plan, a CSV it cannot
# read, a language it does not know): then the dub is asked for the other way, never given up on.
_NOT_TAKEN = (400, 403, 404, 405, 409, 415, 422)
# Asked for every dub, both ways: the background (music, crowd, ambience) kept as it was, the speaker's own voice
# cloned (never a stock voice from the library), at the best quality ElevenLabs offers.
KEEP_SOUND = {"drop_background_audio": "false", "disable_voice_cloning": "false", "highest_resolution": "true"}


def _post_dub(audio_path, key: str, data: dict, csv_text: str = None):
    with open(audio_path, "rb") as f:
        files = {"file": ("audio.mp3", f, "audio/mpeg")}
        if csv_text is not None:
            files["csv_file"] = ("lines.csv", csv_text.encode("utf-8"), "text/csv")
        return _http("POST", "/dubbing", key, timeout=httpx.Timeout(900, connect=20), files=files, data=data)


def _start(audio_path, lang: str, key: str) -> str:
    """Send the edited sound to ElevenLabs. When our faithful translation is ready (dub-<lang>.say.json beside the
    sound, with its lines), ElevenLabs is asked in manual mode: it only voices our lines, in the speaker's cloned
    voice, at our times; it never translates. If ElevenLabs will not take that (manual mode is experimental and may
    not be on every plan), the dub is asked for the automatic way, with the source language said outright (never
    "auto" when we know it). Which way was used is kept for the dub's record (_modes)."""
    from pathlib import Path

    from . import dubtext
    say = said(Path(audio_path).parent, lang)
    src = str(say.get("source") or "").lower()
    src = src if _LANG.fullmatch(src or "") and src != lang else ""
    rows = say.get("rows") or []
    r, mode = None, "automatic"
    if rows and src and settings().get("faithful", True):
        try:
            r = _post_dub(audio_path, key, {"target_lang": lang, "source_lang": src, "mode": "manual",
                                            "dubbing_studio": "true", "num_speakers": "1", "watermark": "false", **KEEP_SOUND},
                          dubtext.csv_text(rows))
            mode = "manual"
        except Refused as e:
            if getattr(e, "http", 0) not in _NOT_TAKEN:
                raise
            print(f"ElevenLabs did not take the manual dub ({str(e)[:160]}); dubbing the automatic way.", flush=True)
    if r is None:
        data = {"target_lang": lang, "source_lang": src or "auto", "num_speakers": "0", "watermark": "false", **KEEP_SOUND}
        try:
            r = _post_dub(audio_path, key, data)
        except Refused as e:
            if not src or getattr(e, "http", 0) not in _NOT_TAKEN:
                raise
            r = _post_dub(audio_path, key, dict(data, source_lang="auto"))     # a language ElevenLabs does not list
    got = r.json() or {}
    did = str(got.get("dubbing_id") or "")
    if not re.fullmatch(r"[\w\-]{4,100}", did):
        raise Refused("ElevenLabs did not start the dub. Try again.", 502)
    try:                                      # how long ElevenLabs expects it to take: for the progress bar
        _expected[did] = max(0.0, min(4 * 3600.0, float(got.get("expected_duration_sec") or 0)))
    except (TypeError, ValueError):
        pass
    _modes[did] = mode
    return did


_expected: dict = {}          # ElevenLabs dub id -> seconds it expects to take (kept in the dub's record when sent)
_modes: dict = {}             # ElevenLabs dub id -> "manual" (it voiced our lines) or "automatic" (it translated)


class Failed(Refused):
    """ElevenLabs itself said the dub failed (or it ran past the 2-hour limit): the only reasons to give up."""


def _wait(did: str, key: str, since: float = None):
    """Ask every 10 seconds whether the dub is done, until 2 hours after it was sent (`since`). A question that does
    not get an answer (the network, a busy moment at ElevenLabs, a strange reply) is simply asked again a little
    later, waiting longer each time (up to 5 minutes): the dub is already paid for, so it is never given up on a
    blip. Only ElevenLabs saying "failed", or the 2 hours running out, ends it."""
    t0 = since or time.time()
    misses = 0
    while True:
        try:
            r = _http("GET", f"/dubbing/{did}", key, timeout=30)
            d = r.json() or {}
            if not isinstance(d, dict):
                raise ValueError("not an object")
        except (Refused, ValueError) as e:
            misses += 1
            if time.time() - t0 > POLL_FOR:
                raise Failed(f"The dub took longer than 2 hours, so it was stopped ({_scrub(e, key)[:120]}).", 504)
            _sleep(min(300, POLL_EVERY * (2 ** min(misses, 5))))
            continue
        misses = 0
        st = str(d.get("status") or "")
        if st == "dubbed":
            return
        if st == "failed":
            raise Failed("ElevenLabs could not dub this video" + (f": {_scrub(d.get('error'), key)}" if d.get("error") else "."), 502)
        if time.time() - t0 > POLL_FOR:
            raise Failed("The dub took longer than 2 hours, so it was stopped.", 504)
        _sleep(POLL_EVERY)


def _again(fn, *a, tries: int = 6):
    """Fetching a finished dub (its sound, its captions): asked again a few times, waiting longer each time."""
    for i in range(tries):
        try:
            return fn(*a)
        except Refused:
            if i == tries - 1:
                raise
            _sleep(min(120, 5 * (2 ** i)))


def _sleep(s):
    time.sleep(s)


def _download(did: str, lang: str, key: str, out_path):
    r = _http("GET", f"/dubbing/{did}/audio/{lang}", key, timeout=httpx.Timeout(600, connect=20))
    if len(r.content) < 200:
        raise Refused("ElevenLabs sent back no sound for the dub.", 502)
    from . import atomic
    atomic.write_bytes(out_path, r.content)


def _captions(did: str, lang: str, key: str) -> list:
    r = _http("GET", f"/dubbing/{did}/transcript/{lang}", key, timeout=60, params={"format_type": "srt"})
    return srt_words(r.text)


def _forget_remote(did: str, key: str):
    try:
        _http("DELETE", f"/dubbing/{did}", key, timeout=20)
    except Exception:  # noqa: BLE001 - only tidying up on their side
        pass


# ---------------------------------------------------------------- captions from an SRT
_TIME = re.compile(r"(\d+):(\d{2}):(\d{2})[,.](\d{1,3})")


def _secs(m) -> float:
    return int(m[0]) * 3600 + int(m[1]) * 60 + int(m[2]) + int(m[3].ljust(3, "0")) / 1000


def srt_words(text: str) -> list:
    """An SRT file as caption words [{w, s, e}]: each cue's words spread evenly over the time it is on screen."""
    out = []
    for block in re.split(r"\r?\n\s*\r?\n", str(text or "").strip()):
        lines = [l.strip() for l in block.splitlines() if l.strip()]
        at = next((i for i, l in enumerate(lines) if "-->" in l), None)
        if at is None:
            continue
        times = _TIME.findall(lines[at])
        if len(times) < 2:
            continue
        s, e = _secs(times[0]), _secs(times[1])
        words = re.sub(r"<[^>]{0,40}>|\{[^}]{0,40}\}", " ", " ".join(lines[at + 1:])).split()
        words = [re.sub(r"[\x00-\x1f\x7f]+", "", w)[:60] for w in words]
        words = [w for w in words if w]
        if not words or e <= s:
            continue
        step = (e - s) / len(words)
        for i, w in enumerate(words):
            out.append({"w": w, "s": round(s + i * step, 3), "e": round(s + (i + 1) * step, 3)})
    out.sort(key=lambda w: w["s"])
    return out


# ---------------------------------------------------------------- one dub, from start to finish
def _thread(fn):
    """The waiting runs on its own thread: it is mostly sleeping, and must never hold up anyone's video."""
    threading.Thread(target=fn, daemon=True, name="dub").start()


def start(uid: str, pid: str, lang: str) -> dict:
    """Check, charge and queue a dub. Returns the project. Raises Refused (with the web answer's code)."""
    from . import editor
    lang = str(lang or "").strip().lower()
    st = settings()
    if lang not in st["languages"]:
        raise Refused("Choose one of the listed languages.")
    lim = limits(uid)
    if not lim["can_premium"]:
        raise Refused(lim["why_dub"] or "Premium dubbing (the speaker's own voice) is not available. Choose Fast.", 403)
    with _charge_lock:                                   # "is it already dubbing?", "enough credits?" and "take them" together
        p = editor.load(uid, pid)
        if not p:
            raise Refused("No such project", 404)
        if p["status"] != "ready":
            raise Refused("This project is not ready yet. Wait until the video has been fetched and transcribed.", 409)
        old = (p.get("dubs") or {}).get(lang) or {}
        if old.get("status") in ("queued", "dubbing"):
            raise Refused("This language is already being dubbed.", 409)
        tl = editor.timeline(p)
        if tl.dur < 1:
            raise Refused("There is nothing left to dub. Restore some of the video first.")
        q = quote(uid, tl.dur)
        if not q["enough"]:
            raise Refused("This can't be dubbed now. Cut more of the video first.", 402)
        try:                                              # the lines of speech it will say, written down with the edit
            from . import dubtext
            said_lines = dubtext.lines(p)
        except Exception as e:  # noqa: BLE001 - without them ElevenLabs translates by itself, as before
            print(f"The dub's lines could not be read: {safe.friendly(e, 160)}", flush=True)
            said_lines = None
        sig = freeze(uid, pid, lang, p, {"lines": said_lines} if said_lines is not None else None)   # exactly what is paid for is what will be dubbed
        hold = new_hold(pid, lang)
        if q["milli"] > 0:
            _charge(uid, q, lang, pid, p.get("title") or "", hold)
        dub = {"status": "queued", "error": None, "credits": q["credits"], "milli": q["milli"], "cost_usd": q["cost_usd"],
               "minutes": q["minutes"], "seconds": q["seconds"],
               "segments_sig": segments_sig(p["edit"]["segments"], p["edit"]["speed"]),
               "paid_sig": sig, "hold": hold if q["milli"] > 0 else "", "provider_id": "", "t": time.time(), "kind": "premium",
               "step": "queued", "step_at": time.time(),
               "own": bool(q.get("own"))}             # whose ElevenLabs key: fixed now, never switched to the other later
        p = editor.update(uid, pid, lambda x: x.setdefault("dubs", {}).__setitem__(lang, dub))
    editor._queue("dub.make_audio", uid, pid, ctx.bind(lambda: _make_audio(uid, pid, lang)), f"dub:{lang}", lang=lang)
    return p


def _set(uid, pid, lang, **kw):
    from . import editor

    def fn(p):
        d = (p.get("dubs") or {}).get(lang)
        if d is not None:
            d.update(kw)
    return editor.update(uid, pid, fn)


def _step(uid, pid, lang, step, **kw):
    """The dub moved on to its next step (shown to its owner as it happens)."""
    now = time.time()
    kw.setdefault("step_at", now)

    def fn(p):
        d = (p.get("dubs") or {}).get(lang)
        if d is not None:
            d.update(step=step, **kw)
            d.setdefault("started_at", now)
    from . import editor
    try:
        return editor.update(uid, pid, fn)
    except Exception:  # noqa: BLE001 - the progress shown is a nicety: the dub itself goes on
        return None


# ---------------------------------------------------------------- what the owner sees while a dub runs
STEPS = {"premium": [("queued", "Waiting its turn"), ("preparing", "Preparing the audio"), ("translating", "Translating your words"),
                     ("sending", "Sending to ElevenLabs"), ("dubbing", "Voicing in your voice"), ("downloading", "Downloading"),
                     ("finishing", "Matching the captions to the voice")],
         "fast": [("queued", "Waiting its turn"), ("translating", "Translating the words"), ("voicing", "Voicing the lines"),
                  ("mixing", "Putting it together")]}
CAP = 0.95                    # never shown as more than this until it is really done


def _now_step(d: dict) -> str:
    st, kind = d.get("status"), d.get("kind") or "premium"
    keys = [k for k, _ in STEPS[kind]]
    if d.get("step") in keys:
        return d["step"]
    if st == "queued":
        return "queued"
    if kind == "fast":
        return "translating"
    return "dubbing" if d.get("provider_id") or d.get("sent_at") else "sending" if d.get("sending") else "preparing"


def progress(d: dict, now: float = None) -> dict:
    """Where a dub is: {step, steps, index, p (0 to 1), rate (p per second, to move the bar smoothly between
    looks), elapsed, left (seconds, or None when it can't be known)}. While ElevenLabs works, p is guessed from the
    time it said it needs (expected_duration_sec), never past 95% until the dub is really done."""
    import math
    now = now or time.time()
    kind = d.get("kind") or "premium"
    steps = [{"key": k, "label": lab} for k, lab in STEPS[kind]]
    st = d.get("status")
    started = float(d.get("started_at") or d.get("t") or now)
    out = {"steps": steps, "elapsed": max(0, int((float(d.get("done") or now)) - started)), "left": None, "rate": 0.0}
    if st == "ready":
        return dict(out, step="done", index=len(steps), p=1.0)
    step = _now_step(d)
    idx = next(i for i, s in enumerate(steps) if s["key"] == step)
    since = max(0.0, now - float(d.get("step_at") or d.get("sent_at") or started))
    p, rate, left = 0.0, 0.0, None
    if kind == "premium":
        if step == "preparing":
            p = 0.03
        elif step == "translating":
            p = 0.04 + 0.03 * (1 - math.exp(-since / 40))
        elif step == "sending":
            p = 0.08 + 0.06 * (1 - math.exp(-since / 60))
        elif step == "dubbing":
            phase = max(0.0, now - float(d.get("sent_at") or d.get("step_at") or started))
            exp = float(d.get("expected_sec") or 0)
            if exp > 0:
                frac = phase / exp
                p = 0.15 + 0.75 * min(1.0, frac)
                if frac < 1:
                    rate, left = 0.75 / exp, int(exp - phase) + 15
                else:                                   # longer than ElevenLabs said: creeping on, no time promised
                    p, rate = 0.90 + 0.04 * (1 - math.exp(-(phase - exp) / 300)), 0.0
            else:                                       # no estimate: a curve that slows down as it goes
                g = max(90.0, float(d.get("seconds") or 0) * 1.5)
                p = 0.15 + 0.75 * (1 - math.exp(-phase / g))
                rate = 0.75 * math.exp(-phase / g) / g
        elif step == "downloading":
            p = 0.92
        elif step == "finishing":
            p = 0.95
    else:
        if step == "translating":
            p = 0.04 + 0.16 * (1 - math.exp(-since / 60))
        elif step == "voicing":
            total, done = max(1, int(d.get("lines_total") or 1)), max(0, int(d.get("voiced") or 0))
            p = 0.2 + 0.7 * min(1.0, done / total)
            if done:
                per = since / done
                left = int(per * (total - done)) + 10
                rate = 0.7 / total / per if per > 0 else 0.0
        elif step == "mixing":
            p = 0.93
    if st == "error":
        rate, left = 0.0, None
    return dict(out, step=step, index=idx, p=round(min(CAP, p), 4), rate=round(rate, 6), left=left)


def fix_for(d: dict) -> str:
    """A short next step for a dub that didn't work, in plain words (shown under the reason)."""
    if d.get("status") != "error":
        return ""
    e = str(d.get("error") or "").lower()
    own = bool(d.get("own") or d.get("own_tts"))
    if "permission" in e or "refused the key" in e or "removed" in e:
        return ("Fix the key in Integrations, then press Try again." if own else
                "Fix the key in Settings, Dubbing, then press Try again.")
    if "run out of credit" in e or "quota" in e:
        return ("Add credit to your account with that service, then press Try again." if own else
                "Add credit to the dubbing service's account, then press Try again.")
    if "cut or sped up" in e:
        return "Press Try again to dub the edit as it is now."
    if "longer than 2 hours" in e:
        return "Try a shorter part of the video, or press Try again."
    return "Press Try again. If it keeps failing, try again later."


def _fail(uid, pid, lang, msg):
    """The dub failed: say why in plain words."""
    from . import editor
    p = editor.load(uid, pid)
    d = ((p or {}).get("dubs") or {}).get(lang) or {}
    if p and d.get("status") not in ("error", "ready"):
        gave = 0
        if d.get("hold"):
            gave = _refund(uid, 0, lang, pid, p.get("title") or "", d["hold"])
        elif d.get("milli"):
            gave = _refund(uid, d["milli"], lang, pid, p.get("title") or "")
        _set(uid, pid, lang, status="error", error=msg, refunded=bool(gave or d.get("refunded")))
    for name in (f"dub-{lang}.src.mp3", f"dub-{lang}.paid.json", f"dub-{lang}.say.json"):
        try:
            (editor.folder(uid, pid) / name).unlink(missing_ok=True)
        except OSError:
            pass


def _make_audio(uid, pid, lang):
    """On the shared worker: the edited sound as a small mp3, then the rest on the dub's own thread."""
    from . import editor
    with ctx.as_user(uid):
        try:
            p = editor.load(uid, pid)
            if not p:
                return
            d = (p.get("dubs") or {}).get(lang) or {}
            fz = frozen(uid, pid, lang, d)
            if fz is None:
                # The edit it was paid for is not known (a dub queued before this rule): dubbed only when the edit
                # is still the one it was priced for, otherwise given back rather than sending more than was paid.
                if d.get("segments_sig") != segments_sig(p["edit"]["segments"], p["edit"]["speed"]):
                    _fail(uid, pid, lang, "The video was cut or sped up while the dub waited, so it was "
                                          "stopped. Dub it again.")
                    return
                fz = {"segments": p["edit"]["segments"] or [[0.0, float(p.get("duration") or 0)]], "speed": p["edit"]["speed"]}
            out = editor.folder(uid, pid) / f"dub-{lang}.src.mp3"
            _step(uid, pid, lang, "preparing", started_at=time.time())
            editor.edited_audio(paid_project(p, fz), out)
        except Exception as e:  # noqa: BLE001
            _fail(uid, pid, lang, "Couldn't prepare the sound for dubbing: " + safe.friendly(e, 200))
            return
    from . import jobs, workq
    if jobs.REMOTE:     # a worker made the sound: the waiting on ElevenLabs is done by the website (mostly sleeping)
        workq.signal("dub", uid, pid, str(editor.folder(uid, pid)), {"lang": lang})
        return
    _talk_once(uid, pid, lang)


_talking: set = set()          # (project, language) being sent or waited on right now, in this process
_talking_lock = threading.Lock()


def _talk_once(uid, pid, lang, did=""):
    """Start the sending and waiting for one dub, unless it is already going in this process."""
    with _talking_lock:
        if (pid, lang) in _talking:
            return
        _talking.add((pid, lang))

    def run():
        try:
            _talk(uid, pid, lang, did)
        finally:
            with _talking_lock:
                _talking.discard((pid, lang))
    _thread(ctx.bind(run))


def on_signal(r: dict):
    """The website's side: a worker made the sound for a dub, so it is sent to ElevenLabs and waited on here."""
    from . import editor
    uid, pid, lang = r.get("user_id"), r.get("ref"), (r.get("data") or {}).get("lang")
    if not uid or not editor.valid_id(pid) or not lang:
        return
    p = editor.load(uid, pid)
    d = ((p or {}).get("dubs") or {}).get(lang) or {}
    if d.get("status") == "queued":            # not sent yet (a sent one is picked up by resume after a restart)
        with ctx.as_user(uid):
            _talk_once(uid, pid, lang)


def _id_file(uid, pid, lang):
    from . import editor
    return editor.folder(uid, pid) / f"dub-{lang}.id"


def _remember_id(uid, pid, lang, did):
    """The ElevenLabs dub id, kept the moment ElevenLabs gives it: first in its own small file (one quick write, no
    lock to wait for), then in the project. A restart then waits on the same dub instead of paying for a second."""
    from . import atomic
    try:
        atomic.write_text(_id_file(uid, pid, lang), did)
    except OSError:
        pass
    expected, mode = _expected.pop(did, 0) or 0, _modes.pop(did, "automatic")
    for i in range(5):
        try:
            _set(uid, pid, lang, status="dubbing", provider_id=did, sent_at=time.time(), step="dubbing", step_at=time.time(),
                 expected_sec=expected, mode=mode)
            return
        except Exception:  # noqa: BLE001 - tried again: the id file is there meanwhile
            if i == 4:
                raise
            time.sleep(0.5 * (i + 1))


def _known_id(uid, pid, lang, d: dict) -> str:
    did = str(d.get("provider_id") or "")
    if not did:
        try:
            did = _id_file(uid, pid, lang).read_text(encoding="utf-8").strip()
        except OSError:
            did = ""
    return did if re.fullmatch(r"[\w\-]{4,100}", did or "") else ""


def _talk(uid, pid, lang, did=""):
    """Send, wait, fetch. `did`: a dub ElevenLabs already has (picked up again after a restart)."""
    from . import atomic, editor
    with ctx.as_user(uid):
        p0 = editor.load(uid, pid)
        own = bool((((p0 or {}).get("dubs") or {}).get(lang) or {}).get("own"))
        # the key this dub was started with: the project owner's own (named outright), or the server's. Never the other.
        key = own_key(uid) if own else settings()["api_key"]
        if own and not key:
            _fail(uid, pid, lang, "Your ElevenLabs key was removed, so the dub was stopped. Add it again in "
                                  "Integrations and dub again.")
            return
        folder = editor.folder(uid, pid)
        src = folder / f"dub-{lang}.src.mp3"
        since = None
        try:
            if not did:
                _prepare(uid, pid, lang, p0)                 # our own faithful translation, for ElevenLabs to voice
                _set(uid, pid, lang, sending=time.time(), step="sending", step_at=time.time())   # from here on, never sent twice
                did = _start(src, lang, key)
                _remember_id(uid, pid, lang, did)
            else:
                p = editor.load(uid, pid)
                since = (((p or {}).get("dubs") or {}).get(lang) or {}).get("sent_at")
            src.unlink(missing_ok=True)
            _wait(did, key, since)
            _step(uid, pid, lang, "downloading")
            _again(_download, did, lang, key, folder / f"dub-{lang}.mp3")
            mode = str(((((editor.load(uid, pid) or {}).get("dubs") or {}).get(lang) or {}).get("mode")) or "automatic")
            say = said(folder, lang)
            if mode == "manual" and say.get("rows"):
                from . import dubtext
                words = dubtext.line_words(say["rows"])      # our exact lines: what was voiced
            else:
                words = _again(_captions, did, lang, key)   # ElevenLabs translated it: its own transcript
            _step(uid, pid, lang, "finishing")
            words, synced = _follow_voice(folder / f"dub-{lang}.mp3", lang, words, p0)
            atomic.write_json(folder / f"dub-{lang}.json", words)
            _forget_remote(did, key)
            if editor.load(uid, pid) is None:
                return
            if say:
                try:
                    atomic.write_json(_say_file(folder, lang), dict(say, mode=mode))
                except OSError:
                    pass
            (folder / f"dub-{lang}.paid.json").unlink(missing_ok=True)
            _set(uid, pid, lang, status="ready", error=None, provider_id="", done=time.time(), step="done", step_at=time.time(),
                 mode=mode, synced=synced, lines=len(say.get("rows") or []) or None)
            _id_file(uid, pid, lang).unlink(missing_ok=True)
            _note_use(uid, pid, lang, p0, own)
        except Refused as e:
            if did:
                _forget_remote(did, key)
            _fail(uid, pid, lang, str(e))
        except Exception as e:  # noqa: BLE001
            if did:
                _forget_remote(did, key)
            _fail(uid, pid, lang, "The dub stopped: " + _scrub(e, key))
        finally:
            if not did or editor.load(uid, pid) is None:
                try:
                    _id_file(uid, pid, lang).unlink(missing_ok=True)
                except OSError:
                    pass


def _prepare(uid, pid, lang, p):
    """Before a premium dub is sent: our own faithful translation of its lines (one AI request, purpose "Dub
    translation", recorded with the project), written to dub-<lang>.say.json with the language it was said in and
    the kept parts it was made from. _start then asks ElevenLabs to voice exactly these lines. Without lines, without
    the AI, or if the translation fails, the file still says the source language (so ElevenLabs is never told
    "auto" when we know it) and the dub goes the automatic way. Never stops the dub. A translation already written
    for these exact lines (a dub picked up again) is not asked for twice."""
    import hashlib

    from . import ai, atomic, dubtext, editor, usage
    if not p:
        return
    folder = editor.folder(uid, pid)
    d = ((p.get("dubs") or {}).get(lang)) or {}
    fz = frozen(uid, pid, lang, d) or {"segments": p["edit"]["segments"], "speed": p["edit"]["speed"]}
    src_lines = fz.get("lines")
    src = str(p.get("lang") or "").lower()
    out = {"source": src, "segments": fz["segments"], "speed": fz["speed"], "rows": [], "mode": None}
    try:
        if src_lines is None and d.get("segments_sig") == segments_sig(p["edit"]["segments"], p["edit"]["speed"]):
            src_lines = dubtext.lines(p)           # a dub paid for before the lines were written down
        texts = [str(x["text"]) for x in src_lines or []]
        sig = hashlib.sha1(json.dumps([lang, src, texts]).encode()).hexdigest()[:20]
        old = said(folder, lang)
        if old.get("sig") == sig and old.get("rows"):
            return
        if texts and src and src != lang and ai.ready():
            _step(uid, pid, lang, "translating")
            usage.set_context(None, p.get("title") or "", pid)
            got, again = dubtext.translate(texts, lang_name(lang), lang_name(src), p.get("title") or "")
            out.update(rows=dubtext.plan(src_lines, got), sig=sig, asked_again=again)
    except Exception as e:  # noqa: BLE001 - ElevenLabs translates it instead, as before
        print(f"The dub's own translation failed, so ElevenLabs translates it: {safe.friendly(e, 200)}", flush=True)
        out["rows"] = []
    try:
        atomic.write_json(_say_file(folder, lang), out)
    except OSError:
        pass


def _hear_dub(audio, lang: str) -> list:
    """The dub's own sound heard by our speech-to-text (the cloud service with the server's or the account's key, as
    for captions), in the dub's language, with word times. [] when no speech service can be used."""
    from . import cloud_asr, local_asr, transcribe
    if not cloud_asr.wanted(len(audio)) and not local_asr.can_hear(lang):
        return []
    return transcribe.transcribe(audio, language=lang)


def _follow_voice(mp3, lang: str, words: list, p) -> tuple:
    """Caption words timed to the voice that was really spoken: the dub's sound is heard by our speech-to-text and
    our exact words take its times (dubtext.align). (words, share of words matched, or None when it could not be
    heard); on any trouble the words stay as they came (their line times)."""
    import tempfile
    from pathlib import Path

    from . import dubtext, media, usage
    if not words:
        return words, None
    try:
        usage.set_context(None, (p or {}).get("title") or "", (p or {}).get("id"))
        with tempfile.TemporaryDirectory(prefix="dubhear-") as t:
            wav = Path(t) / "a.wav"
            media.extract_audio(Path(mp3), wav)
            audio = media.load_audio(wav)
        heard = _hear_dub(audio, lang)
        if not heard:
            return words, None
        out, share = dubtext.align(words, heard)
        return out, round(share, 3)
    except Exception as e:  # noqa: BLE001 - the line times stay
        print(f"The dub's captions could not be matched to its voice: {safe.friendly(e, 160)}", flush=True)
        return words, None


def _note_use(uid, pid, lang, p, own: bool):
    """A finished dub, for the cost records: its minutes, the ElevenLabs credits they take (worked out at
    usage.ELEVENLABS_CREDITS_PER_MIN) and the dollars at the price per minute in the settings. An estimate:
    ElevenLabs does not say per dub. Nothing is counted as a cost on the account's own ElevenLabs key."""
    try:
        from . import usage
        d = (((p or {}).get("dubs") or {}).get(lang) or {})
        minutes = float(d.get("minutes") or (float(d.get("seconds") or 0) / 60))
        usage.media("dub", minutes, minutes * float(settings()["usd_per_min"]), own=own, provider="elevenlabs",
                    model="dubbing", credits=minutes * usage.ELEVENLABS_CREDITS_PER_MIN, note=f"to {lang_name(lang)}",
                    job=pid, place=(p or {}).get("title") or "", uid=uid)
    except Exception:  # noqa: BLE001 - only a record
        pass


def resume(uid, pid, p, open_keys=()):
    """After a restart: dubs that were waiting carry on.
    `open_keys`: work a worker process already has waiting or in hand (it is left to it). A dub that was being sent
    when the server stopped, with no id from ElevenLabs saved, is never sent again (it may already be paid for): it
    is stopped."""
    for lang, d in list((p.get("dubs") or {}).items()):
        did = _known_id(uid, pid, lang, d) if d.get("kind") != "fast" else ""
        if d.get("kind") == "fast":
            if d.get("status") in ("queued", "dubbing") and f"edit:{pid}:dub:{lang}" not in open_keys:
                from . import fast_dub
                fast_dub.resume(uid, pid, lang)
        elif d.get("status") in ("queued", "dubbing") and did:
            _talk_once(uid, pid, lang, did)
        elif d.get("status") in ("queued", "dubbing") and d.get("sending"):
            _fail(uid, pid, lang, "The server restarted while this dub was being sent, so it was stopped. "
                                  "Dub it again.")
        elif d.get("status") in ("queued", "dubbing") and f"edit:{pid}:dub:{lang}" not in open_keys:
            from . import editor
            with _talking_lock:
                if (pid, lang) in _talking:      # its sound was made by a worker while the website was down: already sent
                    continue
            editor._queue("dub.make_audio", uid, pid, lambda lang=lang: _make_audio(uid, pid, lang), f"dub:{lang}", lang=lang)


# ---------------------------------------------------------------- Settings
def admin_view() -> dict:
    """The settings (never the key), totals for the last 30 days and the last 50 dubs."""
    from . import admin as admins
    from . import editor
    since = time.time() - 30 * 86400
    projects, rows = 0, []
    for uid, p in editor.every_project():
        projects += 1
        for lang, d in (p.get("dubs") or {}).items():
            rows.append({"uid": uid, "project": p.get("title") or p.get("id"), "pid": p.get("id"), "lang": lang,
                         "kind": d.get("kind") or "premium", "chars": d.get("chars", 0), "minutes": d.get("minutes", 0), "credits": d.get("credits", 0), "cost_usd": d.get("cost_usd", 0),
                         "status": d.get("status"), "t": d.get("t", 0), "error": d.get("error")})
    rows.sort(key=lambda r: -(r["t"] or 0))
    people = admins._people()
    recent = [r for r in rows if (r["t"] or 0) >= since and r["status"] == "ready"]
    for r in rows[:50]:
        r["who"] = people.get(r.pop("uid"), ("Deleted account",))[0]
    return {"settings": public_settings(),
            "totals": {"projects": projects, "dubs": len(recent), "minutes": round(sum(r["minutes"] or 0 for r in recent), 2),
                       "credits": round(sum(r["credits"] or 0 for r in recent), 3),
                       "cost_usd": round(sum(r["cost_usd"] or 0 for r in recent), 4), "days": 30},
            "dubs": rows[:50], "known_languages": [{"code": c, "name": n} for c, n in LANG_NAMES.items()]}


# ---------------------------------------------------------------- with workers in their own processes (studio/workq.py)
workq.task("dub.make_audio")(lambda uid, pid, lang: _make_audio(uid, pid, lang))
workq.handlers["dub"] = on_signal
