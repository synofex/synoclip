"""Each user's own keys ("bring your own key"), for every integration that runs on a paid service:

    AI           the AI service that finds clips, writes captions and translates   users/<id>/ai.json   (studio/ai.py)
    Speech       cloud speech-to-text                                              users/<id>/stt.json  (studio/cloud_asr.py)
    ElevenLabs   premium dubbing, in the speaker's own voice                       users/<id>/voice_keys.json
    Voice        the fast dub's text-to-speech (any OpenAI-compatible service)     users/<id>/voice_keys.json

Any signed-in user, may add their own key. Their work then uses it, and their service bills them.
Without one, the server's settings are used.

Rules kept everywhere:
- Keys are kept in the user's own folder, written whole (atomic) and readable by the app only (mode 600). They are
  never sent back to any page (only the service, the model, a hint of the key's last characters, "key saved"), and
  never written to a log.
- An address the user types must be a public https one (ai._safe_address), and it is reached only through the pinned
  connection (ai.pinned_request), so a name cannot lead this server to a private machine. Whatever such a service
  answers on a failure is never shown back: only the status and a plain message.
- A saved key is only ever sent to the address it was saved with: typing a new address needs the key again.
- Background work (videos, the editor, dubs, workers) picks the key of the job's or project's owner, named outright,
  never of whoever happens to be asking."""
import re
import threading
import time
from pathlib import Path

from . import atomic, config

_lock = threading.RLock()
_seen: dict = {}            # uid -> (file time, saved keys)
_EL_KEY = re.compile(r"[A-Za-z0-9_\-]{16,200}")
_TTS_KEY = re.compile(r"[\x21-\x7e]{8,400}")
_MODEL = re.compile(r"[\w.\-:/@]{1,120}")
TTS_DEFAULT = "https://api.openai.com/v1"


def _file(uid: str) -> Path:
    return config.user_dir(uid) / "voice_keys.json"


def _all(uid) -> dict:
    """This user's saved voice keys: {"elevenlabs": {...}, "tts": {...}}. Secrets stay on the server."""
    if not uid:
        return {}
    f = _file(uid)
    try:
        at = f.stat().st_mtime_ns
    except OSError:
        at = 0
    got = _seen.get(uid)
    if got and got[0] == at:
        return got[1]
    data = atomic.read_json(f, {}) if at else {}
    data = data if isinstance(data, dict) else {}
    if len(_seen) > 5000:
        _seen.clear()
    _seen[uid] = (at, data)
    return data


def _put(uid: str, name: str, entry):
    with _lock:
        data = dict(_all(uid))
        if entry is None:
            had = data.pop(name, None)
            if had is None:
                return False
        else:
            data[name] = entry
        f = _file(uid)
        f.parent.mkdir(parents=True, exist_ok=True)
        atomic.write_json(f, data, mode=0o600)          # readable by the app only, where the system allows it
        _seen.pop(uid, None)
    return True


def _hint(k: str) -> str:
    return k[-4:] if len(k or "") >= 12 else ""


# ---------------------------------------------------------------- ElevenLabs (premium dubbing)
def elevenlabs(uid) -> str:
    """This user's own ElevenLabs key, or ""."""
    e = _all(uid).get("elevenlabs") or {}
    return str(e.get("key") or "") if isinstance(e, dict) else ""


def save_elevenlabs(uid: str, key) -> None:
    k = str(key or "").strip()
    if not k:
        raise ValueError("Paste your ElevenLabs API key.")
    if not _EL_KEY.fullmatch(k):
        raise ValueError("That does not look like an ElevenLabs API key. Copy it again from elevenlabs.io (Developers, API keys).")
    _put(uid, "elevenlabs", {"key": k, "saved": time.time()})


# ---------------------------------------------------------------- the fast dub's voice service
def tts(uid):
    """This user's own voice service, shaped like the server's settings (what fast_dub.speak needs), or None.
    "own": True marks it, so it is reached through the pinned connection and never charged."""
    e = _all(uid).get("tts") or {}
    if not isinstance(e, dict) or not (e.get("key") and e.get("base_url") and e.get("model") and e.get("voices")):
        return None
    return {"tts_base_url": e["base_url"], "tts_model": e["model"], "tts_key": e["key"], "tts_voices": list(e["voices"]),
            "tts_usd_per_1m_chars": 0.0, "extra": 0.0, "own": True}


def voices(uid) -> list:
    """The voices of this user's own voice service, for the pages: [{id, name, gender}]."""
    st = tts(uid)
    out = []
    for v in (st or {}).get("tts_voices") or []:
        if isinstance(v, dict) and v.get("id"):
            g = v.get("gender") or ""
            out.append({"id": v["id"], "gender": g,
                        "name": v["id"].replace("_", " ").replace("-", " ").title() + (f" ({g})" if g else "")})
    return out


def save_tts(uid: str, base_url, model, key, voices_) -> None:
    """Save this user's voice service. An empty key keeps the saved one, but only for the very same address."""
    from . import ai, dub
    old = _all(uid).get("tts") or {}
    old = old if isinstance(old, dict) else {}
    u = str(base_url or "").strip().rstrip("/")[:300] or TTS_DEFAULT
    if not re.fullmatch(r"https://[^\s<>\"']{3,290}", u):
        raise ValueError("The voice service's address has to start with https://, for example https://api.openai.com/v1")
    ai._safe_address(u, "voice service")               # public https only: never a machine inside this network
    m = str(model or "").strip() or "tts-1"
    if not _MODEL.fullmatch(m):
        raise ValueError("Enter the voice model's id, such as tts-1 or gpt-4o-mini-tts.")
    try:
        vs = dub._clean_voices(voices_ if voices_ not in (None, "", []) else "onyx:male, nova:female")
    except dub.Refused as e:
        raise ValueError(str(e))
    k = str(key or "").strip()
    if k:
        if not _TTS_KEY.fullmatch(k):
            raise ValueError("That does not look like an API key. Copy it again from the voice service.")
    else:
        if not old.get("key"):
            raise ValueError("Paste the voice service's API key.")
        if not ai.same_place(old.get("base_url") or "", u):
            # a saved key is only ever sent where it was saved for: a new address needs the key typed again
            raise ValueError("The address changed, so paste the key again. A saved key is never sent to a different address.")
        k = old["key"]
    _put(uid, "tts", {"base_url": u, "model": m, "key": k, "voices": vs, "saved": time.time()})


def remove(uid: str, name: str) -> bool:
    return _put(uid, name, None)


# ---------------------------------------------------------------- what the Integrations page may see
def public(uid: str) -> dict:
    """For the user's own Integrations page: for each integration, whether they saved their own key (and a hint of
    it), whether the server offers it, and which one their work uses. Never a key."""
    from . import ai, cloud_asr, dub
    with ai.account_settings(uid):
        a = ai.current()
        a_ready = ai.ready()
        s = cloud_asr.current()
        s_ready = cloud_asr.configured(s)
        s_model = cloud_asr.model(s) if s["provider"] in cloud_asr.PROVIDERS else ""
    with ai.server_settings():
        server_ai, server_stt = ai.ready(), cloud_asr.enabled()
    own_ai, own_stt = ai.saved_own(uid), cloud_asr.saved_own(uid)
    plan = ai.plan_own(uid)
    el, t = elevenlabs(uid), _all(uid).get("tts") or {}
    t = t if isinstance(t, dict) else {}
    return {
        "plan_own": plan,
        "ai": {"own": own_ai, "provider": a["provider"] if own_ai else "", "label": ai.PROVIDERS.get(a["provider"], ("",))[0] if own_ai else "",
               "models": a["models"] if own_ai else [], "base_url": a["base_url"] if own_ai else "",
               "key_hint": _hint(a["key"]) if own_ai else "", "has_key": bool(own_ai and a["key"]), "ready": bool(own_ai and a_ready),
               "server": server_ai, "using": "own" if own_ai or plan else "server" if server_ai else "",
               "providers": [{"id": k, "label": v[0], "address": v[1], "key_url": v[3], "example": v[4], "needs_key": k not in ai.NO_KEY}
                             for k, v in ai.PROVIDERS.items() if k != "ollama"]},
        "stt": {"own": own_stt, "provider": s["provider"] if own_stt else "", "model": s_model if own_stt else "",
                "base_url": s["base_url"] if own_stt else "", "language": s["language"] if own_stt else "",
                "key_hint": _hint(s["key"]) if own_stt else "", "has_key": bool(own_stt and s["key"]),
                "ready": bool(own_stt and s_ready and s["enabled"]),
                "server": server_stt, "using": "own" if own_stt or plan else "server" if server_stt else "",
                "providers": [{"id": k, "label": v[0], "address": v[1], "models": v[2], "key_url": v[3], "needs_key": k not in cloud_asr.NO_KEY}
                              for k, v in cloud_asr.PROVIDERS.items()]},
        "dub": {"own": bool(el), "key_hint": _hint(el), "server": dub.dubbing_on(),
                "using": "own" if el else "server" if dub.dubbing_on() else ""},
        "tts": {"own": bool(tts(uid)), "base_url": t.get("base_url", "") if t else "", "model": t.get("model", "") if t else "",
                "voices": ", ".join(v["id"] + (":" + v["gender"] if v.get("gender") else "") for v in t.get("voices") or []) if t else "",
                "key_hint": _hint(t.get("key", "")) if t else "", "server": dub.fast_on(),
                "using": "own" if tts(uid) else "server" if dub.fast_on() else ""},
    }
