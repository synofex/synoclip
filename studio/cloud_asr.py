"""Speech to text through a cloud service: the only way this server turns speech into words.

Groq, OpenAI (their "audio/transcriptions" format) or xAI Grok (its own /stt form). It is chosen in the dashboard
(Preferences, Integrations, Speech-to-text) or in .env; what the dashboard saved is kept in stt.json in the data
folder and wins.

    SYNOFEX_STT_PROVIDER   groq | openai | xai        (empty: no speech-to-text until one is chosen in the dashboard)
    SYNOFEX_STT_MODEL      for example whisper-large-v3-turbo
    SYNOFEX_STT_KEY        your key (or SYNOFEX_STT_KEY_FILE, a file holding it)
    SYNOFEX_STT_BASE_URL   only to override a provider's address

Long audio is cut at quiet moments into pieces of about ten minutes, each sent on its own and put back together
with its place in the whole. If the main service fails, the spare services (up to three) take over."""
import io
import json
import os
import re
import threading
import time

import httpx
import numpy as np

from . import atomic, config, processing

# name -> (label shown on the pages, address, models offered, where to get a key)
PROVIDERS = {
    "groq": ("Groq", "https://api.groq.com/openai/v1", ["whisper-large-v3-turbo", "whisper-large-v3"], "https://console.groq.com/keys"),
    "openai": ("OpenAI", "https://api.openai.com/v1", ["whisper-1"], "https://platform.openai.com/api-keys"),
    # xAI's Grok speech-to-text: its own address (/stt) and form, a time for every word, files up to 500 MB
    "xai": ("xAI Grok", "https://api.x.ai/v1", ["grok-voice-transcribe-2.0"], "https://console.x.ai"),
}
NO_KEY: set = set()                  # every service needs a key
SR = 16000
PIECE_MIN, PIECE_MAX = 8 * 60, 10 * 60      # seconds; ten minutes of FLAC is about 10 MB, well under the 25 MB most services allow
PARALLEL = max(1, int(config.env("SYNOFEX_STT_PARALLEL", "3")))      # pieces of one video sent at once
SLOTS = threading.BoundedSemaphore(max(1, int(config.env("SYNOFEX_STT_INFLIGHT", "4"))))   # ...and of all videos together
BACKOFF = (2, 6, 15)                 # seconds waited before each further try of a piece
_lock = threading.Lock()
_saved = {"at": None, "data": {}}
_down: dict = {}                     # whose service (None: the server's, or an account) -> rest until, after a failure
MAX_BACKUPS = 3                      # spare services the server can switch to when the main one fails
_rest: dict = {}                     # (provider, address) of a server service that just failed -> left alone until
_said_backup = [0.0]                 # when "using the backup" was last printed, so the log is not flooded


class CloudError(RuntimeError):
    pass


# ---------------------------------------------------------------- the settings in use
_saved_seen: dict = {}               # uid -> (file time, saved its own speech settings?)


def saved_own(uid) -> bool:
    """Has this account saved its own speech settings ("Use your own key")? Read again only when its file changes."""
    if not uid:
        return False
    f = config.user_dir(uid) / "stt.json"
    try:
        at = f.stat().st_mtime_ns
    except OSError:
        at = 0
    got = _saved_seen.get(uid)
    if got and got[0] == at:
        return got[1]
    has = False
    if at:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            has = isinstance(d, dict) and bool(d.get("provider"))
        except (OSError, ValueError):
            has = False
    if len(_saved_seen) > 5000:
        _saved_seen.clear()
    _saved_seen[uid] = (at, has)
    return has


def uses_own(uid) -> bool:
    """Does this account's speech run on its own settings: it saved its own key, or its plan brings its own keys.
    Such an account never falls back to the server's key, and its speech is never charged."""
    return False                     # everyone's speech runs on the server's services (SynoClips AI)


def _own():
    """The account whose own speech settings are in use, or None for the server's. Follows the same scope as the AI
    settings (ai.server_settings / ai.account_settings); otherwise the account this runs for (a background job runs
    as the owner of its video)."""
    from . import ai, ctx
    s = ai._scope.get()
    if s == "server":
        return None
    if s:
        return s[1]
    uid = ctx.uid_or_none()
    return uid if uid and uses_own(uid) else None


def remove_own(uid: str):
    """Forget an account's own speech settings: its speech goes back to the server's service."""
    with _lock:
        try:
            (config.user_dir(uid) / "stt.json").unlink()
        except FileNotFoundError:
            pass
        _saved_seen.pop(uid, None)


def _file():
    uid = _own()
    return config.user_dir(uid) / "stt.json" if uid else config.DATA_DIR / "stt.json"


def _from_dashboard() -> dict:
    """What was saved from the dashboard, read again only when the file changes."""
    f = _file()
    if _own():                          # an account's own file: small, read each time, never mixed with the server's
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        return data if isinstance(data, dict) else {}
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


def _env_key() -> str:
    return config._secret("SYNOFEX_STT_KEY", "SYNOFEX_STT_KEY_FILE", r"\S{8,}")


def current() -> dict:
    """Provider, model, address, key and language: what the dashboard saved, or else what .env says. "own": the
    account whose own settings these are, or None for the server's."""
    d = _from_dashboard()
    own = _own()
    here = bool(d.get("provider")) or bool(own)             # an own-key account never falls back to the server's .env key
    p = str(d.get("provider") if here else config.env("SYNOFEX_STT_PROVIDER", "")).strip().lower()
    return {"provider": p,
            "model": str(d.get("model") if here else config.env("SYNOFEX_STT_MODEL", "")).strip(),
            "base_url": str(d.get("base_url") if here else config.env("SYNOFEX_STT_BASE_URL", "")).strip().rstrip("/"),
            "key": str(d.get("key") or "") if here else _env_key(),
            "language": str(d.get("language") if here else config.env("SYNOFEX_STT_LANGUAGE", "")).strip().lower(),
            "enabled": d.get("enabled") is not False, "own": own}


def base_url(c=None) -> str:
    c = c or current()
    return c["base_url"] or PROVIDERS.get(c["provider"], ("", ""))[1]


def model(c=None) -> str:
    c = c or current()
    return c["model"] or (PROVIDERS.get(c["provider"], ("", "", []))[2] or [""])[0]


def configured(c=None) -> bool:
    c = c or current()
    return bool(c["provider"] in PROVIDERS and model(c) and base_url(c) and (c["key"] or c["provider"] in NO_KEY))


def enabled() -> bool:
    c = current()
    return c["enabled"] and configured(c)


def wanted(samples: int = 0) -> bool:
    """May this audio go to the cloud service? Yes when it is switched on. A service that just failed is
    tried again all the same: its spare services take over by themselves."""
    if not enabled():
        return False
    return not _no_credits()


def _no_credits() -> bool:
    from . import credits, ctx
    try:
        if _own():
            return False         # their own key
        return credits.out(ctx.uid_or_none(), ai=False)
    except Exception:  # noqa: BLE001
        return False


def failed():
    """The service in use just failed: leave it alone for a minute. Each account's own service rests on its own, so
    one person's broken key never stops everyone else's cloud speech (or the other way round)."""
    if len(_down) > 5000:
        _down.clear()
    _down[_own()] = time.time() + 60


def public() -> dict:
    """What the settings page may see. The key itself never leaves the server."""
    c = current()
    return {"provider": c["provider"] if c["provider"] in PROVIDERS else "", "model": model(c) if c["provider"] in PROVIDERS else "",
            "base_url": c["base_url"], "language": c["language"], "has_key": bool(c["key"]),
            "key_hint": c["key"][-4:] if len(c["key"]) >= 12 else "", "configured": configured(c),
            "enabled": c["enabled"] and configured(c), "label": PROVIDERS.get(c["provider"], ("",))[0],
            "saved_here": bool(_from_dashboard().get("provider")), "usage": usage(),
            "backups": [] if c["own"] else backups_public(), "max_backups": MAX_BACKUPS,
            "providers": [{"id": k, "label": v[0], "address": v[1], "models": v[2], "needs_key": k not in NO_KEY, "key_url": v[3]}
                          for k, v in PROVIDERS.items()]}


def _write(data: dict):
    with _lock:
        f = _file()
        f.parent.mkdir(parents=True, exist_ok=True)
        atomic.write_json(f, data, mode=0o600)        # the key is only for whoever runs the server (or that account)
        _saved["at"] = None
        _saved_seen.clear()


def save(provider_id, model_id="", address="", new_key=None, language="") -> dict:
    """Save the choice made in the dashboard, and switch the cloud engine on. `new_key` None keeps the key that is
    already there (the page never has it to send back)."""
    p = str(provider_id or "").strip().lower()
    if p not in PROVIDERS:
        raise ValueError("Choose one of the speech services in the list.")
    m = str(model_id or "").strip()[:120] or (PROVIDERS[p][2] or [""])[0]
    if not m:
        raise ValueError("Enter the model to use.")
    if not re.fullmatch(r"[\w.\-:/@]+", m):
        raise ValueError("A model id has letters, digits and . - : / only.")
    address = str(address or "").strip().rstrip("/")[:300]
    if address and not re.fullmatch(r"https?://[^\s]+", address):
        raise ValueError("The address has to start with http:// or https://")
    language = str(language or "").strip().lower()[:8]
    if language and not re.fullmatch(r"[a-z]{2,3}(-[a-z]{2})?", language):
        raise ValueError("The language is a short code such as en, es or hi. Leave it empty to detect it.")
    from . import ai
    if _own() and address:          # an account's own address may not point this server at private machines
        ai._safe_address(address, "speech service")
    old = current()
    keep = new_key is None and old["provider"] == p and old["key"]
    if keep and not ai.same_place(base_url(old), address or PROVIDERS[p][1]):
        # a saved key is only ever sent where it was saved for: a new address needs the key typed again
        raise ValueError("The address changed, so paste the key again. A saved key is never sent to a different address.")
    k = old["key"] if keep else "" if new_key is None else str(new_key or "").strip()[:400]
    if not k and p not in NO_KEY:
        raise ValueError("Paste the key for this service.")
    data = {"provider": p, "model": m, "base_url": address, "key": k, "language": language, "enabled": True}
    if not _own() and _from_dashboard().get("backups"):
        data["backups"] = _from_dashboard()["backups"]      # the spare services stay as they are
    _write(data)
    _down.pop(_own(), None)
    _rest.clear()
    return public()


# ---------------------------------------------------------------- spare services (the server's settings only)
def _backup_rows() -> list:
    """The spare services as saved, in the order they are tried. Only the server has them: an account that brings
    its own key uses that key alone."""
    if _own():
        return []
    rows = _from_dashboard().get("backups")
    if not isinstance(rows, list):
        return []
    return [r for r in rows if isinstance(r, dict) and r.get("provider") in PROVIDERS][:MAX_BACKUPS]


def backups(c=None) -> list:
    """Each spare service as full settings, ready to send to: the language comes from the main settings `c`. Read
    on the thread that knows the account; the pieces are sent from helper threads."""
    c = c or current()
    if c.get("own"):
        return []
    out = []
    for r in _backup_rows():
        b = {"provider": r["provider"], "model": str(r.get("model") or ""), "base_url": str(r.get("base_url") or "").rstrip("/"),
             "key": str(r.get("key") or ""), "language": c.get("language", ""), "enabled": True, "own": None}
        if configured(b):
            out.append(b)
    return out


def backups_public() -> list:
    """What Settings may see of the spare services. Keys never leave the server."""
    now = time.time()
    out = []
    for i, r in enumerate(_backup_rows()):
        key, addr = str(r.get("key") or ""), str(r.get("base_url") or "").rstrip("/")
        out.append({"slot": i, "provider": r["provider"], "label": PROVIDERS[r["provider"]][0],
                    "model": str(r.get("model") or "") or (PROVIDERS[r["provider"]][2] or [""])[0], "base_url": addr,
                    "has_key": bool(key), "key_hint": key[-4:] if len(key) >= 12 else "",
                    "resting": _rest.get((r["provider"], addr or PROVIDERS[r["provider"]][1]), 0) > now})
    return out


def save_backup(slot, provider_id, model_id="", address="", new_key=None) -> dict:
    """Save one spare service (the server's settings). `slot` is its place in the order tried; one past the end adds
    a new one. `new_key` None keeps the key already saved for the same service in that slot."""
    if _own():
        raise ValueError("Spare speech services belong to the server's settings.")
    p = str(provider_id or "").strip().lower()
    if p not in PROVIDERS:
        raise ValueError("Choose one of the speech services in the list.")
    m = str(model_id or "").strip()[:120] or (PROVIDERS[p][2] or [""])[0]
    if not m or not re.fullmatch(r"[\w.\-:/@]+", m):
        raise ValueError("Enter the model to use. A model id has letters, digits and . - : / only.")
    address = str(address or "").strip().rstrip("/")[:300]
    if address and not re.fullmatch(r"https?://[^\s]+", address):
        raise ValueError("The address has to start with http:// or https://")
    rows = list(_backup_rows())
    try:
        slot = int(slot)
    except (TypeError, ValueError):
        raise ValueError("Which spare service is this?")
    if not 0 <= slot <= len(rows) or slot >= MAX_BACKUPS:
        raise ValueError(f"Up to {MAX_BACKUPS} spare services can be saved.")
    old = rows[slot] if slot < len(rows) else {}
    from . import ai
    keep = new_key is None and old.get("provider") == p and old.get("key")
    if keep and not ai.same_place(str(old.get("base_url") or "") or PROVIDERS[p][1], address or PROVIDERS[p][1]):
        raise ValueError("The address changed, so paste the key again. A saved key is never sent to a different address.")
    k = old["key"] if keep else "" if new_key is None else str(new_key or "").strip()[:400]
    if not k and p not in NO_KEY:
        raise ValueError("Paste the key for this service.")
    main = current()
    if main["provider"] == p and model(main) == m and ai.same_place(base_url(main) or "x", address or PROVIDERS[p][1] or "y"):
        raise ValueError("That is the main service already. A spare has to be a different service or model.")
    rows[slot:slot + 1] = [{"provider": p, "model": m, "base_url": address, "key": k}]
    _write({**_from_dashboard(), "backups": rows})
    _rest.clear()
    return public()


def remove_backup(slot) -> dict:
    if _own():
        raise ValueError("Spare speech services belong to the server's settings.")
    rows = list(_backup_rows())
    try:
        rows.pop(int(slot))
    except (TypeError, ValueError, IndexError):
        raise ValueError("That spare service is not there any more.")
    _write({**_from_dashboard(), "backups": rows})
    return public()


def disable() -> dict:
    """Switch speech-to-text off (nothing is heard until it is switched on again). The saved service and key are
    kept, so it can be switched on again."""
    _write({**_from_dashboard(), "enabled": False})
    return public()


# ---------------------------------------------------------------- how much was sent (shown beside the settings)
def _usage_file():
    return config.DATA_DIR / "stt_usage.json"


def _usage() -> dict:
    try:
        d = json.loads(_usage_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    return {"minutes": float(d.get("minutes") or 0), "requests": int(d.get("requests") or 0), "last": d.get("last")}


def usage() -> dict:
    """Audio minutes and requests sent to the cloud service so far, on this server."""
    d = _usage()
    return {**d, "minutes": round(d["minutes"], 1)}


def _count(seconds: float, own=None):
    if own:                      # an account's own service: not this server's usage, and it costs the business nothing
        return
    from . import usage
    usage.speech_used(seconds)
    with _lock:
        d = _usage()
        d.update(minutes=d["minutes"] + seconds / 60, requests=d["requests"] + 1, last=time.time())
        try:
            atomic.write_json(_usage_file(), d)
        except OSError:
            pass


# ---------------------------------------------------------------- one piece of audio, there and back
def encode(samples: np.ndarray) -> bytes:
    """16 kHz mono sound as a FLAC file in memory: about half the size of plain sound, with nothing lost."""
    import soundfile as sf
    buf = io.BytesIO()
    sf.write(buf, np.clip(samples, -32768, 32767).astype("<i2"), SR, format="FLAC", subtype="PCM_16")
    return buf.getvalue()


def _clean(text, key) -> str:
    return str(text)[:300].replace(key or "\0", "<key>")


def _said(r) -> str:
    """What a refusal says, in the service's own words: the message inside its JSON, or else the text as it came."""
    try:
        err = r.json().get("error")
        return str(err.get("message") if isinstance(err, dict) else err or r.text)
    except Exception:  # noqa: BLE001 - not JSON
        return r.text


def _send(body: bytes, c: dict, tries=None) -> dict:
    """Post one file and return the service's answer. Tried again on "too many requests" and on server errors."""
    headers = {"Authorization": f"Bearer {c['key']}"} if c["key"] else {}
    xai = c.get("provider") == "xai"
    form = {"model": model(c), "response_format": "verbose_json", "timestamp_granularities[]": ["word", "segment"]}
    if xai:                          # xAI's form: every word kept exactly as said, fillers included
        form = {"model": model(c), "filler_words": "true", "vad_threshold": "0.35"}   # 0.35: softer speech is heard too
    if c["language"]:
        form["language"] = c["language"].split("-")[0]
        if xai:
            form["format"] = "true"  # numbers, money and units written the way people write them
    terms = c["terms"] if "terms" in c else _key_terms()
    if xai and terms:
        form["keyterm"] = terms   # names from the video's title, so they are spelled the way the title spells them
    url = f"{base_url(c)}/stt" if xai else f"{base_url(c)}/audio/transcriptions"
    plain = False                    # a few services refuse the word-timing option: asked again without it
    why = "no answer"
    wait = 0
    # An account's own address: checked again now and the connection pinned to that checked machine (so the name
    # cannot lead somewhere private a moment later), and whatever it answers is never shown back, only the status.
    # Whose settings these are travels with them (`c["own"]`): pieces are sent from helper threads, which do not
    # know the account they work for.
    own = bool(c["own"]) if "own" in c else bool(_own())
    for attempt in range(tries or len(BACKOFF) + 1):
        if attempt:
            time.sleep(wait)
        wait = BACKOFF[min(attempt, len(BACKOFF) - 1)]
        processing.check()
        try:
            with SLOTS:
                processing.check()
                data = {k: v for k, v in form.items() if not (plain and k.startswith("timestamp"))}
                files = {"file": ("audio.flac", body, "audio/flac")}
                if own:
                    from . import ai
                    try:
                        r = ai.pinned_request("POST", url, httpx.Timeout(300, connect=10), data=data, headers=headers, files=files)
                    except ValueError:
                        raise CloudError("The speech service's address is not a public https:// address.")
                else:
                    r = httpx.post(url, data=data, headers=headers, files=files, timeout=httpx.Timeout(300, connect=10))
        except httpx.HTTPError as e:
            why = "Could not reach the speech service." if own else _clean(type(e).__name__ + ": " + str(e), c["key"])
            _health("failed", own, f"Could not reach the speech service ({type(e).__name__})")
            continue
        _health_answer(r, c, own)
        if r.status_code == 200:
            try:
                out = r.json()
            except ValueError:
                raise CloudError("The speech service did not answer with JSON.")
            return out if isinstance(out, dict) else {"text": str(out)}
        why = f"HTTP {r.status_code}" if own else f"HTTP {r.status_code}: {_clean(_said(r), c['key'])}"
        if r.status_code in (400, 422) and not plain:
            plain = True
            wait = 0
            continue
        if r.status_code == 429 or r.status_code >= 500:
            try:
                wait = max(wait, min(30.0, float(r.headers.get("retry-after") or 0)))
            except ValueError:
                pass
            continue
        break                        # a refused key, an unknown model: trying again changes nothing
    raise CloudError(why)


def _place(c: dict) -> tuple:
    return (c.get("provider"), base_url(c))


def _send_any(body: bytes, c: dict, tries=None) -> tuple:
    """Post one file to the main service and, if it fails, to each spare one in turn: (answer, the settings that
    answered). A service that just failed is left alone for a minute, so the next pieces go straight to the one that
    works. Raises CloudError only when every service failed."""
    extra = {"terms": c["terms"]} if "terms" in c else {}
    spare = [dict(b, language=c.get("language", ""), **extra) for b in c.get("backups") or []]
    if not spare:
        return _send(body, c, tries), c
    now = time.time()
    line = [x for x in [c] + spare if _rest.get(_place(x), 0) <= now] or [c] + spare    # all resting: try them all anyway
    why = None
    for i, x in enumerate(line):
        try:
            # with a spare waiting, one quick second try is enough: the long waits are for a service with no stand-in
            data = _send(body, x, min(tries or 2, 2) if i < len(line) - 1 else tries)
        except CloudError as e:
            why = e
            _rest[_place(x)] = time.time() + 60
            continue
        if x is not c and time.time() - _said_backup[0] > 60:
            _said_backup[0] = time.time()
            print(f"Cloud speech: {PROVIDERS.get(c.get('provider'), ('the main service',))[0]} is not answering, "
                  f"using the spare service {PROVIDERS.get(x.get('provider'), ('',))[0]} ({model(x)}).", flush=True)
        return data, x
    raise why or CloudError("no answer")


def _health(what: str, own: bool, reason: str = ""):
    """For the health checks (studio/health.py): the server's speech key refused, out of credit, or failing again
    and again. A person's own speech service is only counted there."""
    try:
        from . import health
        if what == "ok":
            health.ok("stt", own)
        elif what == "failed":
            health.failed("stt", reason, own=own)
        else:
            health.provider_problem("stt", what, reason, own=own)
    except Exception:  # noqa: BLE001 - telling never breaks a video
        pass


def _health_answer(r, c: dict, own: bool):
    if r.status_code == 200:
        return _health("ok", own)
    try:
        from . import health
        kind = health.http_kind(r.status_code, r.text[:400])
    except Exception:  # noqa: BLE001
        kind = ""
    if kind:
        _health(kind, own, f"The speech service answered {r.status_code}: {_clean(_said(r), c['key'])[:200]}")
    elif r.status_code == 429 or r.status_code >= 500:
        _health("failed", own, f"The speech service answered {r.status_code}")


def _key_terms() -> list:
    """Words worth spelling exactly, from the title of the video being worked on: names, brands, places. Up to 20."""
    try:
        from . import usage
        title = str(getattr(usage._where, "where", None) or "")
    except Exception:  # noqa: BLE001
        return []
    out = []
    for w in re.findall(r"[^\W\d_][\w'&.-]{2,48}", title):
        w = w.strip(".-'")
        if len(w) >= 3 and (w[0].isupper() or not w.isascii()) and w.lower() not in _COMMON and w not in out:
            out.append(w)
    return out[:20]


_COMMON = {"the", "and", "for", "with", "this", "that", "from", "how", "why", "what", "when", "who", "your", "you",
           "are", "was", "new", "best", "top", "full", "part", "video", "live", "official", "episode", "vlog"}


def _spread(text: str, s: float, e: float) -> list:
    """A line's words, spread evenly over the time the line was spoken (for answers without word timing)."""
    parts = str(text or "").split()
    if not parts or e <= s:
        return []
    step = (e - s) / len(parts)
    return [{"w": w, "s": round(s + i * step, 2), "e": round(s + (i + 1) * step, 2)} for i, w in enumerate(parts)]


def parse(data: dict, offset: float = 0.0, length: float = 0.0) -> list:
    """The service's answer as this app's words: [{"w", "s", "e"}], with `offset` seconds added to every time.
    Word timing is used when the answer has it (at the top, or inside each segment). Without it, each segment's
    words are spread evenly over that segment; with no segments either, the text is spread over the whole piece."""
    def num(x):
        try:
            return float(x)
        except (TypeError, ValueError):
            return None

    segs = [s for s in (data.get("segments") or []) if isinstance(s, dict)]
    raw = data.get("words") or [w for s in segs for w in (s.get("words") or [])]
    out = []
    for w in raw:
        if not isinstance(w, dict):
            continue
        text, s, e = str(w.get("word") or w.get("text") or "").strip(), num(w.get("start")), num(w.get("end"))
        if text and s is not None:
            out.append({"w": text, "s": s, "e": e if e is not None and e > s else s + 0.2})
    if not out:
        for seg in segs:
            s, e = num(seg.get("start")), num(seg.get("end"))
            if s is not None and e is not None:
                out += _spread(seg.get("text"), s, e)
    if not out and str(data.get("text") or "").strip():
        out = _spread(data["text"], 0.0, num(data.get("duration")) or length)
    end = offset + length if length else None
    done = []
    for w in out:
        s, e = round(offset + max(0.0, w["s"]), 2), round(offset + max(0.0, w["e"]), 2)
        if end is not None and s >= end + 0.5:
            continue                 # a word placed after the end of the piece: made up, as speech models sometimes do
        done.append({"w": w["w"], "s": s, "e": e if end is None else min(e, round(end, 2))})
    return done


def pieces(audio: np.ndarray) -> list:
    """(start sample, end sample) for each piece to send, cut at quiet moments. Silent pieces are left out."""
    from .transcribe import _chunks
    out = []
    for a, b in _chunks(audio, PIECE_MIN, PIECE_MAX):
        seg = audio[a:b]
        if len(seg) < 4800 or float(np.sqrt((seg.astype(np.float32) ** 2).mean())) < 0.003 * 32768:
            continue                 # silence: nothing to hear, and speech models make words up from it
        out.append((a, b))
    return out


def transcribe(audio: np.ndarray, on_progress=None, language: str = None) -> list:
    """[{'w', 's', 'e'}, ...] for the whole audio, heard by the cloud service. Raises if any piece fails.
    `language`: the language already decided for this video (by an earlier part of it), sent with every piece.

    One language and one script per video: the first piece decides the language from the letters it came back in
    (Whisper often names Urdu "Hindi"; Urdu letters mean Urdu), and every other piece is sent with that language. A
    piece that still comes back in another script (Devanagari or Gurmukhi inside an Urdu video) is asked for once more
    with the language set. Nothing extra is sent when every piece already matches."""
    c = current()
    if not configured(c):
        raise CloudError("No cloud speech service is set up.")
    c["terms"] = _key_terms()    # read here: the pieces are sent from other threads, which do not know the video
    c["backups"] = backups(c)    # ...nor whose settings these are
    todo = pieces(audio)
    done = [0]
    sent = []                    # seconds of audio the service heard, charged once at the end (credits, when on)

    heard = []                   # the language the service says each piece was in

    def one(span, lang=None, count=True):
        processing.check()
        a, b = span
        data, by = _send_any(encode(audio[a:b]), dict(c, language=lang) if lang else c)
        heard.append(lang_code(data.get("language")))
        words = parse(data, a / SR, (b - a) / SR)
        _count((b - a) / SR, c.get("own"))
        sent.append(((b - a) / SR, by["provider"], model(by)))
        if count:
            done[0] += 1
            if on_progress:
                on_progress(done[0] / max(1, len(todo)))
        return words

    fixed = lang_code(c["language"]) if c["language"] else ""
    pin = fixed or lang_code(language) or None
    try:
        if len(todo) > 1 and not pin:
            # The first piece alone: its letters (and the language the service names) decide the language, and every
            # other piece is sent with it, so the video is not guessed again (and differently) piece by piece.
            first = [one(todo[0])]
            pin = lang_from_script(first[0], heard[0]) or None
            rest = todo[1:]
        else:
            first, rest = [], todo
        if len(rest) > 1 and PARALLEL > 1:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(min(PARALLEL, len(rest)), thread_name_prefix="stt") as ex:
                results = first + list(ex.map(processing.carry(lambda t: one(t, pin)), rest))
        else:
            results = first + [one(t, pin) for t in rest]
        if not pin:
            pin = lang_from_script([w for part in results for w in part], _most(heard)) or None
        want = SCRIPT_OF.get(pin or "")
        if want and not fixed:
            for i, part in enumerate(results):
                got = script_of(part)
                if got and got != want and got in SCRIPT_OF.values():
                    # this piece came back in another script than the video's: asked once more, with the language set
                    try:
                        results[i] = one(todo[i], pin, count=False)
                    except Exception:  # noqa: BLE001 - the first answer stays (its letters are tidied below)
                        pass
        results = [to_script(part, pin) for part in results]
    finally:
        if sent:                 # on this thread, which knows whose audio it is (the pieces ran on helper threads)
            from . import credits
            from . import usage as used
            by_service: dict = {}                # a spare service may have heard some of the pieces
            for secs, prov, mod in sent:
                by_service[(prov, mod)] = by_service.get((prov, mod), 0.0) + secs
            for (prov, mod), secs in by_service.items():
                credits.charge_stt(secs, mod, own=bool(c.get("own")), provider=prov)
                used.stt_used(secs, prov, mod, own=bool(c.get("own")))     # for the cost records
    words = [w for part in results for w in part]
    words.sort(key=lambda w: w["s"])
    _heard.lang = pin or lang_from_script(words, _most(heard)) or _most(heard)
    return words


def _most(xs: list) -> str:
    xs = [x for x in xs if x]
    return max(set(xs), key=xs.count) if xs else ""


# ---------------------------------------------------------------- one language, one script
# The letters each language is written in, as the speech service writes it.
SCRIPT_OF = {"ur": "arabic", "hi": "devanagari", "pa": "gurmukhi", "ar": "arabic", "fa": "arabic", "sd": "arabic",
             "ps": "arabic", "mr": "devanagari", "ne": "devanagari"}
_GURMUKHI = re.compile(r"[਀-੿]")
_SCRIPTS = (("arabic", re.compile(r"[؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿]")),
            ("devanagari", re.compile(r"[ऀ-ॿ]")),
            ("gurmukhi", _GURMUKHI),
            ("latin", re.compile(r"[A-Za-z]")))


def script_counts(words) -> dict:
    """How many letters of each script the words have: {"arabic", "devanagari", "gurmukhi", "latin"}."""
    text = words if isinstance(words, str) else " ".join(str(w.get("w", "")) for w in words or [])
    return {name: len(rx.findall(text)) for name, rx in _SCRIPTS}


def script_of(words) -> str:
    """The script most of the words are written in ("arabic", "devanagari", "gurmukhi", "latin"), or "" for none.
    English words mixed into Urdu or Hindi do not count against it: the Indian and Arabic scripts win over Latin
    letters whenever they are a fair share of the text."""
    n = script_counts(words)
    other = {k: v for k, v in n.items() if k != "latin" and v}
    if other:
        best = max(other, key=other.get)
        if other[best] * 3 >= n["latin"]:
            return best
    return "latin" if n["latin"] else ""


def lang_from_script(words, said: str = "", title: str = "") -> str:
    """The language a video is in, decided from the letters its words came back in and the language the service
    named: Urdu (Arabic) letters mean Urdu even when the service said "Hindi", Devanagari means Hindi, Gurmukhi
    Punjabi. Roman Hindi or Urdu (Latin letters, the service said hi or ur) is decided by the words themselves
    (brain.caption_style: Pakistani words mean Urdu). "" when there is nothing to tell by."""
    said = lang_code(said)
    sc = script_of(words)
    if sc == "arabic":
        return said if said in ("ar", "fa", "sd", "ps") else "ur"
    if sc == "devanagari":
        return said if said in ("mr", "ne") else "hi"
    if sc == "gurmukhi":
        return "pa"
    if said in ("hi", "ur") and sc == "latin" and not isinstance(words, str):
        try:
            from . import brain
            style = brain.caption_style(list(words), said, title)
            return {"pk": "ur", "in": "hi", "pa": "pa"}.get(style, said)
        except Exception:  # noqa: BLE001
            return said
    return said


def gurmukhi_to_devanagari(text: str) -> str:
    """Punjabi's Gurmukhi letters written in Devanagari, letter for letter (the two blocks follow the same order in
    Unicode). Not a translation: the same sounds, in letters the Roman caption rules (roman.py) can spell out."""
    out = []
    for ch in str(text):
        o = ord(ch)
        if o == 0x0A70:                      # tippi: the nasal sound
            out.append("ं")
        elif o == 0x0A71:                    # addak: the next letter doubled (left out: it reads the same)
            continue
        elif 0x0A01 <= o <= 0x0A6F:
            out.append(chr(o - 0x100))
        elif 0x0A72 <= o <= 0x0A7F:          # Gurmukhi-only signs with no Devanagari twin
            continue
        else:
            out.append(ch)
    return "".join(out)


def to_script(words: list, lang) -> list:
    """Words still in Gurmukhi in a Hindi or Urdu video, put into Devanagari (a rule exists for that; none exists
    for Devanagari to Urdu letters, so those are left for the Roman caption rules, which read both)."""
    if lang not in ("hi", "ur") or not any(_GURMUKHI.search(str(w.get("w", ""))) for w in words):
        return words
    return [dict(w, w=gurmukhi_to_devanagari(w["w"])) if _GURMUKHI.search(str(w.get("w", ""))) else w for w in words]


_heard = threading.local()


def heard_language() -> str:
    """The language the speech service said the last video (on this thread) was in, as a short code; "" if unknown."""
    return getattr(_heard, "lang", "") or ""


# ---------------------------------------------------------------- one live piece, with the language it was in
# Whisper names the language it heard in its answer: a full English name ("hindi", "Hindi") or a short code ("hi").
LANG_CODES = {
    "english": "en", "hindi": "hi", "urdu": "ur", "punjabi": "pa", "panjabi": "pa", "bengali": "bn", "bangla": "bn",
    "marathi": "mr", "gujarati": "gu", "tamil": "ta", "telugu": "te", "kannada": "kn", "malayalam": "ml",
    "nepali": "ne", "sindhi": "sd", "pashto": "ps", "pushto": "ps", "persian": "fa", "farsi": "fa", "arabic": "ar",
    "spanish": "es", "castilian": "es", "french": "fr", "german": "de", "italian": "it", "portuguese": "pt",
    "russian": "ru", "ukrainian": "uk", "polish": "pl", "dutch": "nl", "flemish": "nl", "turkish": "tr",
    "japanese": "ja", "korean": "ko", "chinese": "zh", "mandarin": "zh", "cantonese": "yue", "vietnamese": "vi",
    "thai": "th", "indonesian": "id", "malay": "ms", "tagalog": "tl", "filipino": "tl", "swedish": "sv",
    "norwegian": "no", "danish": "da", "finnish": "fi", "greek": "el", "hebrew": "he", "czech": "cs",
    "romanian": "ro", "hungarian": "hu", "swahili": "sw",
}


def lang_code(name) -> str:
    """'Hindi', 'hindi', 'hi', 'hi-IN' -> 'hi'. Empty when the answer named no language we can read."""
    s = str(name or "").strip().lower().replace("_", "-")
    if not s:
        return ""
    if s in LANG_CODES:
        return LANG_CODES[s]
    if re.fullmatch(r"[a-z]{2,3}(-[a-z0-9]{2,4})?", s):
        return s.split("-")[0]
    return ""


def guess_lang(words: list) -> str:
    """For a service that does not say which language it heard: Hindi from Devanagari letters, Urdu from Arabic
    letters, English from plain Roman letters. Empty when there are no words to look at."""
    text = " ".join(str(w.get("w", "")) for w in words or [])
    if re.search(r"[ऀ-ॿ]", text):
        return "hi"
    if re.search(r"[؀-ۿݐ-ݿ]", text):
        return "ur"
    if re.search(r"[぀-ヿ]", text):           # Japanese kana (Japanese also uses Chinese characters)
        return "ja"
    if re.search(r"[가-힯]", text):
        return "ko"
    if re.search(r"[㐀-䶿一-鿿]", text):   # Chinese characters: Mandarin (Bilibili streams)
        return "zh"
    return "en" if re.search(r"[A-Za-z]", text) else ""


def up() -> bool:
    """Switched on, set up, and not resting after a failure."""
    return time.time() >= _down.get(_own(), 0) and enabled()


def transcribe_piece(audio: np.ndarray, language: str = "") -> tuple:
    """One short piece (a live stream's next half minute) heard by the cloud service: (words, language code).
    No language is sent unless the studio chose one (`language`) or one was saved in the settings, so the service
    says which language it heard. Counted like transcribe(). Raises CloudError if the
    service fails."""
    c = current()
    if not configured(c):
        raise CloudError("No cloud speech service is set up.")
    if language:
        c = {**c, "language": str(language).split("-")[0].lower()}
    secs = len(audio) / SR
    c = {**c, "backups": backups(c)}
    data, by = _send_any(encode(audio), c, tries=2)  # live: a short retry only, the stream does not wait
    _count(secs, c.get("own"))
    from . import credits
    credits.charge_stt(secs, model(by), own=bool(c.get("own")), provider=by["provider"])
    from . import usage as used
    used.stt_used(secs, by["provider"], model(by), own=bool(c.get("own")))
    words = parse(data, 0.0, secs)
    lang = lang_code(data.get("language")) or lang_code(c["language"]) or guess_lang(words)
    return words, lang


def test(backup=None) -> dict:
    """Send three seconds of made-up sound with the settings in use, to prove the key, address and model work.
    `backup`: the place of a spare service to test instead of the main one."""
    c = current()
    if backup is not None:
        try:
            c = backups(c)[int(backup)]
        except (TypeError, ValueError, IndexError):
            raise ValueError("Save that spare service first.")
    if not configured(c):
        raise ValueError("Save a service, a model and a key first.")
    t = np.arange(3 * SR) / SR
    tone = (np.sin(2 * np.pi * 220 * t) * (np.sin(2 * np.pi * 2 * t) > 0) * 6000).astype(np.int16)
    began = time.time()
    data = _send(encode(tone), c, tries=2)      # no long waits: the person is watching the button
    return {"ok": True, "model": model(c), "ms": round((time.time() - began) * 1000),
            # the test sound has no speech, so a service that times words may still answer without any:
            # None means "could not tell", never a false warning
            "word_timing": True if (data.get("words") or any(isinstance(s, dict) and s.get("words") for s in data.get("segments") or []))
            else (False if str(data.get("text") or "").strip() else None),
            "heard": str(data.get("text") or "").strip()[:80]}
