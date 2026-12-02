"""Talking to the AI service. You bring your own key, and choose the service and model in the dashboard
(Settings, AI) or in .env. What is saved from the dashboard is kept in ai.json in the data folder and wins.

    SYNOFEX_AI_PROVIDER   gemini | openai | xai | groq | openrouter | anthropic | ollama | custom
    SYNOFEX_AI_MODELS     one or more model ids, comma separated, tried in this order
    SYNOFEX_AI_KEY        your key (or SYNOFEX_AI_KEY_FILE, a file holding it)
    SYNOFEX_AI_BASE_URL   only for "custom" (any service that speaks the OpenAI chat format), or to override

Every service is asked for the same thing: JSON that follows a small schema. Gemini takes the schema directly.
The others are told the schema in the prompt and asked for a JSON object, which works with any chat model."""
import base64
import contextlib
import contextvars
import json
import os
import re
import threading
import time

import httpx

from . import atomic, config, processing

# name -> (label shown on the pages, address, how it is spoken to, where to get a key, an example model id)
PROVIDERS = {
    "gemini": ("Gemini", "https://generativelanguage.googleapis.com/v1beta/models", "gemini", "https://aistudio.google.com/apikey", "gemini-2.5-flash"),
    "openai": ("OpenAI", "https://api.openai.com/v1", "openai", "https://platform.openai.com/api-keys", "gpt-4o-mini"),
    "xai": ("Grok", "https://api.x.ai/v1", "openai", "https://console.x.ai", "grok-4"),
    "groq": ("Groq", "https://api.groq.com/openai/v1", "openai", "https://console.groq.com/keys", "llama-3.3-70b-versatile"),
    "openrouter": ("OpenRouter", "https://openrouter.ai/api/v1", "openai", "https://openrouter.ai/keys", "google/gemini-2.5-flash"),
    "anthropic": ("Claude", "https://api.anthropic.com/v1", "anthropic", "https://console.anthropic.com", ""),
    "ollama": ("Ollama (on this machine)", "http://127.0.0.1:11434/v1", "openai", "https://ollama.com", "llama3.1"),
    "custom": ("Custom (OpenAI-compatible)", "", "openai", "", ""),
}
ALIASES = {"google": "gemini", "grok": "xai", "claude": "anthropic", "local": "ollama"}
NO_KEY = {"ollama", "custom"}       # a model running on your own machine needs no key

# ---------------------------------------------------------------- the settings in use
_lock = threading.Lock()
_saved = {"at": None, "data": {}}


# Whose AI settings are in use. Normally the server's. An account that brings its own AI key uses its own settings
# instead (kept in that account's folder, users/<id>/ai.json), and never the server's key: every request made for that
# account, on a web page or in a background job, goes to the service with the account's own key
# (their service bills them). Any account may bring its own key ("Use your own key" in Integrations); an
# account on a plan that brings its own AI key must (until it saves one, its AI waits for it).
# Background work runs as the owner of the video or project (ctx.as_user, set from the job's owner), so the owner's
# settings are the ones read, never whoever happens to be looking.
_scope = contextvars.ContextVar("ai_scope", default=None)     # None: work it out; "server"; or ("user", uid)
_own_seen: dict = {}                                            # uid -> (when looked up, on an own-key plan?)
_saved_seen: dict = {}                                          # uid -> (file time, saved its own settings?)


@contextlib.contextmanager
def server_settings():
    """Inside this block the server's own settings are meant, whoever is asking (the AI settings)."""
    token = _scope.set("server")
    try:
        yield
    finally:
        _scope.reset(token)


@contextlib.contextmanager
def account_settings(uid: str):
    """Inside this block this account's own settings are meant (its "Your AI key" page)."""
    token = _scope.set(("user", uid))
    try:
        yield
    finally:
        _scope.reset(token)


def forget_plan(uid: str = None):
    """An account's plan changed: look again which settings it uses."""
    _own_seen.pop(uid, None) if uid else _own_seen.clear()


def plan_own(uid) -> bool:
    """Is this account on a plan whose users bring their own AI key? (Looked up at most every few seconds.)"""
    if not uid:
        return False
    got = _own_seen.get(uid)
    if not got or time.time() - got[0] > 5:
        from . import plans
        got = _own_seen[uid] = (time.time(), plans.own_key(uid))
        if len(_own_seen) > 5000:
            _own_seen.pop(next(iter(_own_seen)))
    return bool(got[1])


def saved_own(uid) -> bool:
    """Has this account saved its own AI settings ("Use your own key")? Read again only when its file changes."""
    if not uid:
        return False
    f = config.user_dir(uid) / "ai.json"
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
    """Everyone's AI work runs on the server's AI (SynoClips AI): own keys are no longer used, even ones saved
    before. The account-settings scope is kept for the old pages and tests, but no work is sent through it."""
    return False


def own_user():
    """The account whose own AI settings are in use right now, or None for the server's."""
    s = _scope.get()
    if s == "server":
        return None
    if s:
        return s[1]
    from . import ctx
    uid = ctx.uid_or_none()
    return uid if uid and uses_own(uid) else None


def _file():
    uid = own_user()
    return config.user_dir(uid) / "ai.json" if uid else config.DATA_DIR / "ai.json"


def _from_dashboard() -> dict:
    """What was saved from the dashboard, read again only when the file changes."""
    f = _file()
    if own_user():                       # an account's own file: small, read each time it is needed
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


def current() -> dict:
    """Provider, models, address and key: what the dashboard saved, or else what .env says. For an account that
    brings its own key: only what that account saved, never anything of the server's."""
    d = _from_dashboard()
    if own_user():
        p = str(d.get("provider") or "").strip().lower()
        return {"provider": ALIASES.get(p, p), "models": list(d.get("models") or []),
                "base_url": str(d.get("base_url") or "").rstrip("/"), "key": str(d.get("key") or "")}
    p = str(d.get("provider") or config.AI_PROVIDER or "").strip().lower()
    return {"provider": ALIASES.get(p, p),
            "models": list(d["models"]) if d.get("provider") else list(config.AI_MODELS),
            "base_url": (str(d.get("base_url") or "") if d.get("provider") else config.AI_BASE_URL).rstrip("/"),
            "key": str(d["key"]) if d.get("provider") and "key" in d else config.ai_key()}


def provider() -> str:
    return current()["provider"]


def models() -> list:
    return current()["models"]


def key() -> str:
    return current()["key"]


def label() -> str:
    return PROVIDERS.get(provider(), ("",))[0]


def base_url(c=None) -> str:
    c = c or current()
    return c["base_url"] or PROVIDERS.get(c["provider"], ("", ""))[1]


def ready(c=None) -> bool:
    c = c or current()
    return bool(c["provider"] in PROVIDERS and c["models"] and base_url(c) and (c["key"] or c["provider"] in NO_KEY))


def snapshot() -> dict:
    """The settings in use right now, read once, for one piece of work: provider, models, address, key, and whose
    they are ("own": the account, or None for the server's). "pinned": an account's own address (one it typed, not
    a service's built-in one), which is reached only through pinned_request."""
    c = current()
    own = own_user()
    c["own"] = own
    c["address"] = base_url(c)
    c["pinned"] = bool(own and c["provider"] in PROVIDERS and c["base_url"]
                       and not same_place(c["base_url"], PROVIDERS[c["provider"]][1]))
    return c


def remove_own(uid: str):
    """Forget an account's own AI settings. Its work goes back to the server's (or, on an own-key plan, waits for a
    key again)."""
    with _lock:
        try:
            (config.user_dir(uid) / "ai.json").unlink()
        except FileNotFoundError:
            pass
        _saved_seen.pop(uid, None)


def public() -> dict:
    """What the settings page may see. The key itself never leaves the server: only whether there is one, and
    its last four characters so the owner can tell which key it is."""
    c = current()
    return {"provider": c["provider"], "models": c["models"], "base_url": c["base_url"], "has_key": bool(c["key"]),
            "key_hint": c["key"][-4:] if len(c["key"]) >= 12 else "", "ready": ready(), "label": label(),
            "saved_here": bool(_from_dashboard().get("provider")), "own": bool(own_user()),
            "providers": [{"id": k, "label": v[0], "address": v[1], "needs_key": k not in NO_KEY, "key_url": v[3], "example": v[4]}
                          for k, v in PROVIDERS.items()]}


def save(provider_id: str, model_ids, address: str = "", new_key=None) -> dict:
    """Save the choice made in the dashboard. `new_key` None keeps the key that is already there (the page never
    has it to send back); an empty string removes it."""
    p = ALIASES.get(str(provider_id or "").strip().lower(), str(provider_id or "").strip().lower())
    if p not in PROVIDERS:
        raise ValueError("Choose one of the AI services in the list.")
    if isinstance(model_ids, str):
        model_ids = model_ids.split(",")
    ms = [str(m).strip()[:120] for m in (model_ids or []) if str(m).strip()][:5]
    if not ms:
        raise ValueError("Enter the model to use.")
    if any(not re.fullmatch(r"[\w.\-:/@]+", m) for m in ms):
        raise ValueError("A model id has letters, digits and . - : / only.")
    address = str(address or "").strip().rstrip("/")[:300]
    if address and not re.fullmatch(r"https?://[^\s]+", address):
        raise ValueError("The address has to start with http:// or https://")
    if p == "custom" and not address:
        raise ValueError("A custom service needs its address, for example http://127.0.0.1:1234/v1")
    old = current()
    keep = new_key is None and old["provider"] == p and old["key"]
    if keep and not same_place(old["base_url"] or PROVIDERS[p][1], address or PROVIDERS[p][1]):
        # a saved key is only ever sent where it was saved for: a new address needs the key typed again
        raise ValueError("The address changed, so paste the key again. A saved key is never sent to a different address.")
    k = old["key"] if keep else "" if new_key is None else str(new_key or "").strip()[:400]
    if not k and p not in NO_KEY:
        raise ValueError("Paste the key for this service.")
    if own_user() and p in ("ollama",):
        raise ValueError("A model on your own computer cannot be reached from this server. Choose an online service.")
    if own_user() and address:
        _safe_address(address)
    with _lock:
        f = _file()
        f.parent.mkdir(parents=True, exist_ok=True)
        atomic.write_json(f, {"provider": p, "models": ms, "base_url": address, "key": k}, mode=0o600)   # the key: only the server
        _saved["at"] = None
        if own_user():
            _saved_seen.pop(own_user(), None)
    return public()


def switch_off() -> dict:
    """"Auto without AI": no AI service at all. Moments are then picked by loudness, speaking pace, key phrases and
    strong openings (studio/brain.py), which costs nothing. The key saved before is forgotten."""
    with _lock:
        f = _file()
        f.parent.mkdir(parents=True, exist_ok=True)
        atomic.write_json(f, {"provider": "off", "models": [], "base_url": "", "key": ""}, mode=0o600)
        _saved["at"] = None
    return public()


def same_place(a: str, b: str) -> bool:
    """Are two service addresses the same place? A saved key may only go back to where it was saved for."""
    from urllib.parse import urlparse

    def norm(x):
        u = urlparse(str(x or "").strip().rstrip("/"))
        port = u.port or (443 if u.scheme == "https" else 80 if u.scheme == "http" else None)
        return (u.scheme.lower(), (u.hostname or "").lower(), port, u.path.rstrip("/"))
    try:
        return norm(a) == norm(b)
    except ValueError:
        return False


def pinned_ip(address: str) -> str:
    """The checked address to connect to for an account's own service: every address the name leads to must be a
    public one, and the connection is then made to exactly that one, so the name cannot answer differently a moment
    later (pointing this server at a private machine). Raises ValueError otherwise."""
    import ipaddress
    import socket
    from urllib.parse import urlparse
    from . import integrations
    try:
        u = urlparse(address)
        if u.scheme != "https" or not u.hostname or u.username or u.password:
            raise ValueError
        found = [ipaddress.ip_address(info[4][0].split("%")[0])
                 for info in socket.getaddrinfo(u.hostname, u.port or 443, type=socket.SOCK_STREAM)]
        if not found or not all(integrations._public_ip(ip) for ip in found):
            raise ValueError
        return str(sorted(found, key=lambda ip: ip.version)[0])
    except Exception:  # noqa: BLE001
        raise ValueError("Use a public https:// address for your service.")


def pinned_request(method: str, url: str, timeout, **kw):
    """One request to an account's own service, made to the checked address from pinned_ip (the certificate is still
    checked against the name). Redirects are never followed and no proxy from the environment is used."""
    from urllib.parse import urlparse, urlunparse
    u = urlparse(url)
    ip = pinned_ip(url)
    at = (f"[{ip}]" if ":" in ip else ip) + (f":{u.port}" if u.port else "")
    target = urlunparse((u.scheme, at, u.path or "/", "", u.query, ""))
    headers = {**(kw.pop("headers", None) or {}), "Host": u.netloc}
    with httpx.Client(follow_redirects=False, timeout=timeout, trust_env=False) as c:
        return c.request(method, target, headers=headers, extensions={"sni_hostname": u.hostname}, **kw)


def _safe_address(address: str, what: str = "AI service"):
    """An account's own AI address must be a public https one: it may not point this server at private machines."""
    import ipaddress
    import socket
    from urllib.parse import urlparse
    from . import integrations
    try:
        u = urlparse(address)
        if u.scheme != "https" or not u.hostname or u.username or u.password:
            raise ValueError
        for info in socket.getaddrinfo(u.hostname, u.port or 443, type=socket.SOCK_STREAM):
            if not integrations._public_ip(ipaddress.ip_address(info[4][0])):
                raise ValueError
    except Exception:  # noqa: BLE001
        raise ValueError("Use a public https:// address for your " + what + ".")


def list_models(provider_id=None, address=None, with_key=None) -> list:
    """The model ids a service offers, so the settings page can show a list to pick from."""
    c = current()
    if own_user() and str(address or "").strip():
        _safe_address(str(address).strip())
    if own_user() and str(provider_id or c["provider"]).lower() in ("ollama", "local"):
        raise ValueError("A model on your own computer cannot be reached from this server. Choose an online service.")
    p = ALIASES.get(str(provider_id or c["provider"]).lower(), str(provider_id or c["provider"]).lower())
    if p not in PROVIDERS:
        raise ValueError("Choose one of the AI services in the list.")
    base = str(address or "").strip().rstrip("/") or (c["base_url"] if c["provider"] == p else "") or PROVIDERS[p][1]
    if not base:
        raise ValueError("Enter the service's address first.")
    saved_for = (c["base_url"] or PROVIDERS[p][1]) if c["provider"] == p else ""
    # the saved key goes only to the address it was saved for; anywhere else needs the key typed in
    k = str(with_key or "").strip() or (c["key"] if c["provider"] == p and same_place(saved_for, base) else "")
    how = PROVIDERS[p][2]
    pinned = bool(own_user()) and not same_place(base, PROVIDERS[p][1])

    def get(url, **kw):
        if not pinned:
            return httpx.get(url, timeout=20, **kw)
        try:                            # an account's own address: checked again now, and reached only at that address
            return pinned_request("GET", url, 20, **kw)
        except httpx.HTTPError:
            raise AIError("Could not reach your AI service.")
    if how == "gemini":
        r = get(base, params={"pageSize": 200}, headers={"x-goog-api-key": k})
    elif how == "anthropic":
        r = get(f"{base}/models", params={"limit": 200}, headers={"x-api-key": k, "anthropic-version": "2023-06-01"})
    else:
        r = get(f"{base}/models", headers={"Authorization": f"Bearer {k}"} if k else {})
    if r.status_code != 200:
        if own_user():                  # an account's own address: its answer is never shown back (status only)
            raise AIError(f"HTTP {r.status_code}")
        raise AIError(f"HTTP {r.status_code} {r.text[:200].replace(k or chr(0), '<key>')}")
    data = r.json()
    if how == "gemini":
        found = [m.get("name", "").split("/")[-1] for m in data.get("models", [])
                 if "generateContent" in (m.get("supportedGenerationMethods") or [])]
    else:
        found = [m.get("id", "") for m in data.get("data", []) if isinstance(m, dict)]
    return sorted({m for m in found if m})[:400]


def test() -> dict:
    """One tiny request with the settings in use, to prove the key, the address and the model all work."""
    snap = snapshot()
    ms = snap["models"]
    if not ready(snap):
        raise ValueError("Save a service, a model and a key first.")
    out, sent, wrote = call(ms[0], 'Answer with a JSON array that holds the single string "ok".', {"type": "ARRAY", "items": {"type": "STRING"}}, snap)
    return {"ok": True, "model": ms[0], "tokens": sent + wrote, "answer": str(out)[:80]}


class AIError(RuntimeError):
    pass


class Unparsed(AIError):
    """The service answered (and billed the tokens) but the answer was not usable JSON. Carries the tokens, so the
    use is still recorded and charged."""
    def __init__(self, msg, sent: int, wrote: int):
        super().__init__(msg)
        self.sent, self.wrote = int(sent or 0), int(wrote or 0)


def _parsed(fn, text, sent, wrote):
    try:
        return fn(text), sent, wrote
    except Exception as e:  # noqa: BLE001
        raise Unparsed(str(e)[:200] or "The AI did not answer with JSON.", sent, wrote)


def _fail(r, model, snap=None):
    snap = snap or snapshot()
    if snap["own"]:                     # an account's own service: its answer is never shown back (status only)
        raise AIError(f"HTTP {r.status_code}")
    text = r.text[:300].replace(snap["key"] or "\0", "<key>")
    raise AIError(f"HTTP {r.status_code} {text}")


def _post(snap: dict, url: str, **kw):
    """One request to the AI service of this snapshot. An account's own typed address is checked again now and
    reached only at that checked address (pinned_request); nothing it says on failure is shown back."""
    processing.check()
    if not snap.get("pinned"):
        return httpx.post(url, **kw)
    timeout = kw.pop("timeout", 120)
    try:
        return pinned_request("POST", url, timeout, **kw)
    except ValueError:
        raise AIError("Your AI service's address is not a public https:// address.")
    except httpx.HTTPError:
        raise AIError("Could not reach your AI service.")


# ---------------------------------------------------------------- the schema, said in words for chat models
def _json_schema(s):
    """Gemini's schema spelling (ARRAY, OBJECT...) as ordinary JSON Schema."""
    if isinstance(s, dict):
        return {k: (v.lower() if k == "type" and isinstance(v, str) else _json_schema(v)) for k, v in s.items()}
    if isinstance(s, list):
        return [_json_schema(x) for x in s]
    return s


def _wrapped(prompt, schema):
    return (prompt + "\n\nAnswer with JSON only, no other text and no code fences: one object with a single key "
            "\"items\", whose value follows this JSON Schema:\n" + json.dumps(_json_schema(schema)))


def _parse(text):
    """The JSON in an answer, even if the model wrapped it in a code fence or a sentence."""
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        out = json.loads(text)
    except ValueError:
        m = re.search(r"[\[{].*[\]}]", text, re.S)
        if not m:
            raise AIError("The AI did not answer with JSON.")
        out = json.loads(m.group(0))
    if isinstance(out, dict) and "items" in out:
        out = out["items"]
    return out


# ---------------------------------------------------------------- one call
def call(model: str, prompt: str, schema: dict, snap: dict = None, images=None):
    """Ask one model. Returns (the parsed JSON answer, tokens sent, tokens written back). `snap`: the settings to
    use (snapshot()), read once so one request never mixes two accounts' or two moments' settings. `images`: JPEG
    pictures (bytes) to look at with the question (the 18+ check); a model that can't see pictures refuses."""
    snap = snap or snapshot()
    how = PROVIDERS[snap["provider"]][2]
    try:
        out = {"gemini": _gemini, "openai": _openai, "anthropic": _anthropic}[how](model, prompt, schema, snap, images or [])
    except Unparsed:
        raise                           # it answered: the service itself is fine
    except (AIError, httpx.HTTPError) as e:
        _tell_health(e, snap)
        raise
    _tell_health(None, snap)
    return out


def _tell_health(e, snap: dict):
    """For the health checks (studio/health.py): a refused server key, an account out of credit, or many failures in
    a row. An account's own key only counts there; its owner sees the message on their video."""
    try:
        from . import health
        own = bool(snap.get("own"))
        if e is None:
            return health.ok("ai", own)
        m = re.match(r"HTTP (\d{3})\s*(.*)", str(e), re.S)
        status, said = (int(m.group(1)), m.group(2)) if m else (0, str(e))
        kind = health.http_kind(status, said) if status else ""
        name = PROVIDERS.get(snap.get("provider"), ("AI",))[0]
        if kind:
            health.provider_problem("ai", kind, f"{name} answered {status}: {said[:200]}", own=own)
        elif not status or status == 429 or status >= 500:
            health.failed("ai", f"{name}: {str(e)[:160]}", own=own)
    except Exception:  # noqa: BLE001 - telling never breaks a request
        pass


def _b64(jpeg: bytes) -> str:
    return base64.b64encode(jpeg).decode("ascii")


def _gemini(model, prompt, schema, snap, images=()):
    pics = [{"inline_data": {"mime_type": "image/jpeg", "data": _b64(x)}} for x in images]
    body = {"contents": [{"role": "user", "parts": pics + [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.4, "responseMimeType": "application/json", "responseSchema": schema}}
    r = _post(snap, f"{snap['address']}/{model}:generateContent", json=body, headers={"x-goog-api-key": snap["key"]}, timeout=120)
    if r.status_code != 200:
        _fail(r, model, snap)
    data = r.json()
    text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
    u = data.get("usageMetadata", {})
    sent = int(u.get("promptTokenCount") or 0)
    return _parsed(json.loads, text, sent, max(0, int(u.get("totalTokenCount") or 0) - sent))   # the answer, and any thinking billed with it


def _openai(model, prompt, schema, snap, images=()):
    headers = {"Authorization": f"Bearer {snap['key']}"} if snap["key"] else {}
    content = _wrapped(prompt, schema)
    if images:
        content = [{"type": "text", "text": content}] + [
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + _b64(x), "detail": "low"}} for x in images]
    body = {"model": model, "messages": [{"role": "user", "content": content}]}
    # Most services accept these two extras; a few models refuse one of them, so they are dropped on a refusal.
    extras = [{"temperature": 0.4, "response_format": {"type": "json_object"}}, {"response_format": {"type": "json_object"}}, {}]
    r = None
    for extra in extras:
        r = _post(snap, f"{snap['address']}/chat/completions", json={**body, **extra}, headers=headers, timeout=180)
        if r.status_code not in (400, 422):
            break
    if r.status_code != 200:
        _fail(r, model, snap)
    data = r.json()
    u = data.get("usage") or {}
    return _parsed(_parse, data["choices"][0]["message"].get("content"), int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0))


def _anthropic(model, prompt, schema, snap, images=()):
    content = _wrapped(prompt, schema)
    if images:
        content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": _b64(x)}} for x in images] + [
            {"type": "text", "text": content}]
    body = {"model": model, "max_tokens": 8192, "messages": [{"role": "user", "content": content}]}
    r = _post(snap, f"{snap['address']}/messages", json=body, timeout=180,
              headers={"x-api-key": snap["key"], "anthropic-version": "2023-06-01"})
    if r.status_code != 200:
        _fail(r, model, snap)
    data = r.json()
    text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    u = data.get("usage") or {}
    return _parsed(_parse, text, int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0))
