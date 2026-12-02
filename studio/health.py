"""Watching the server and the services it pays for, and telling the owner when something is wrong.

What is watched (every minute, by the monitor started with the tidying up in studio/housekeep.py):
- Memory in use: a warning at 75%, critical at 90%.
- The processor: a warning when it stays at 85% or more for 5 minutes.
- The disk the data folder is on: a warning when 80% full, critical at 90%.
- The line: videos waiting longer than 30 minutes to start.
- Workers (with SYNOFEX_WORKERS=external): none alive, or one that stopped sending its heartbeat.
- ElevenLabs' character balance, every 6 hours, when the server's key may read it: a warning at 80% used.

And where problems happen (each part of the code reports its own, see `provider_problem` and `failed`):
- An AI service, ElevenLabs, the fast dub's voice service or the speech-to-text service refusing the server's key, a
  missing permission, an account out of credit, or 5 failures (busy, down, timed out) within 10 minutes.

Only the server's own keys bother the owner. A person's own key ("bring your own key") is that person's business:
they see the problem where it happened, and Settings only counts how often it happens (never the key).

How the owner is told: the app's bell (and their own Discord or Telegram, studio/alerts.py). The same problem is told
at most once every 30 minutes, and a problem with the machine gets a "back to normal" message when it clears. Nothing
secret ever goes into a message:
keys, tokens and passwords are removed first (`scrub`).

Everything is kept in alerts.json in the data folder: the settings, the last 200 alerts, each service's state."""
import collections
import contextlib
import os
import re
import shutil
import threading
import time

from . import config

FILE = "alerts.json"
KEEP = 200
DEFAULTS = {"email": True, "to": "", "mem_warn": 75, "mem_crit": 90, "cpu_warn": 85, "cpu_minutes": 5,
            "disk_warn": 80, "disk_crit": 90, "queue_minutes": 30, "repeat_minutes": 30, "max_emails_hour": 20,
            "fail_count": 5, "fail_minutes": 10, "balance_warn": 80}
LIMITS = {"mem_warn": (10, 99), "mem_crit": (10, 100), "cpu_warn": (10, 100), "cpu_minutes": (1, 120),
          "disk_warn": (10, 99), "disk_crit": (10, 100), "queue_minutes": (1, 1440), "repeat_minutes": (1, 1440),
          "max_emails_hour": (1, 500), "fail_count": (1, 1000), "fail_minutes": (1, 1440), "balance_warn": (1, 100)}
NAMES = {"ai": "The AI service", "elevenlabs": "ElevenLabs",
         "tts": "The fast dub's voice service",
         "stt": "The speech-to-text service", "credits": "Credits", "stripe": "Stripe payments"}
EVERY = 60                      # seconds between checks
BALANCE_EVERY = 6 * 3600        # ElevenLabs' balance

_lock = threading.RLock()
_cache = {"mtime": None, "data": None}
_fails: dict = {}               # provider -> times of recent failures (this process)
_down_told: dict = {}           # provider -> when "keeps failing" was last raised (this process)
_cpu = collections.deque()      # (time, percent) samples
_last = {"sample": None, "balance": 0.0}
_started = {"on": False}


# ---------------------------------------------------------------- the file
def _file():
    return config.DATA_DIR / FILE


def _empty() -> dict:
    return {"settings": {}, "alerts": [], "providers": {}, "own": {}}


def _read() -> dict:
    import json
    f = _file()
    try:
        m = f.stat().st_mtime_ns
    except OSError:
        return _empty()
    if _cache["mtime"] == m and _cache["data"] is not None:
        return _cache["data"]
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        if not isinstance(d, dict):
            d = {}
    except (OSError, ValueError):
        d = {}
    out = _empty()
    out.update({k: v for k, v in d.items() if k in out and isinstance(v, type(out[k]))})
    _cache.update(mtime=m, data=out)
    return out


@contextlib.contextmanager
def _cross():
    """With workers in their own processes, they and the website take turns at the file."""
    try:
        from . import workq
        ext = workq.external()
    except Exception:  # noqa: BLE001
        ext = False
    if ext:
        from . import workq
        with workq.file_lock("alerts"):
            yield
    else:
        yield


def _change(fn):
    """Read, change and save alerts.json safely. Returns what `fn` returned."""
    import copy

    from . import atomic
    with _lock, _cross():
        d = copy.deepcopy(_read())
        out = fn(d)
        d["alerts"] = d["alerts"][-KEEP:]
        try:
            atomic.write_json(_file(), d, indent=1)
        except OSError:
            pass
        _cache.update(mtime=None, data=None)
        return out


def settings() -> dict:
    s = dict(DEFAULTS)
    s.update({k: v for k, v in _read()["settings"].items() if k in DEFAULTS})
    return s


def save_settings(body: dict) -> list:
    """The owner's changes. Returns the names of what changed. Raises ValueError with plain words."""
    if not isinstance(body, dict):
        raise ValueError("Bad request.")
    cur = settings()
    new = dict(cur)
    if "email" in body:
        if not isinstance(body["email"], bool):
            raise ValueError("Bad request.")
        new["email"] = body["email"]
    if "to" in body:
        to = [x.strip() for x in re.split(r"[\s,;]+", str(body["to"] or "")) if x.strip()]
        if len(to) > 10 or any(not re.fullmatch(r"[^@\s<>\"',;]{1,64}@[A-Za-z0-9.-]{1,180}\.[A-Za-z]{2,24}", x) for x in to):
            raise ValueError("Write up to 10 email addresses, separated by commas. Leave it empty to email every admin.")
        new["to"] = ", ".join(to)
    for k, (lo, hi) in LIMITS.items():
        if k in body:
            try:
                v = int(float(body[k]))
            except (TypeError, ValueError):
                raise ValueError("Every limit has to be a number.")
            if v < lo or v > hi:
                raise ValueError(f"That number has to be between {lo} and {hi}.")
            new[k] = v
    if new["mem_crit"] < new["mem_warn"] or new["disk_crit"] < new["disk_warn"]:
        raise ValueError("The critical level has to be at or above the warning level.")
    changed = [k for k in DEFAULTS if new[k] != cur[k]]

    def fn(d):
        d["settings"] = {k: new[k] for k in DEFAULTS}
    _change(fn)
    return changed


# ---------------------------------------------------------------- nothing secret in a message
_SECRET = [re.compile(p) for p in (
    r"(?i)bearer\s+[^\s,;]+", r"(?i)\b(api[_-]?key|xi-api-key|token|secret|password|passwd|authorization)\b\s*[=:]\s*[^\s,;]+",
    r"\b(sk|rk|pk)_(live|test)_[A-Za-z0-9]+", r"\bwhsec_[A-Za-z0-9]+", r"\bsk-[A-Za-z0-9_\-]{6,}", r"\bxai-[A-Za-z0-9_\-]{6,}",
    r"\bgsk_[A-Za-z0-9_\-]{6,}", r"\bAIza[0-9A-Za-z_\-]{10,}", r"\bsk_[A-Za-z0-9]{16,}")]
_LONG = re.compile(r"[A-Za-z0-9_\-+/=]{24,}")


def _known_secrets() -> list:
    out = []
    for get in (lambda: __import__("studio.ai", fromlist=["x"]).key(),
                lambda: __import__("studio.dub", fromlist=["x"]).settings()["api_key"],
                lambda: __import__("studio.dub", fromlist=["x"]).settings()["tts_key"],
                lambda: __import__("studio.cloud_asr", fromlist=["x"]).current()["key"]):
        try:
            k = str(get() or "")
            if len(k) >= 6:
                out.append(k)
        except Exception:  # noqa: BLE001
            pass
    return out


def scrub(text, limit: int = 400) -> str:
    """Text safe to put in an email or in Settings: no key, token, password or server path."""
    from . import safe
    t = str(text or "")
    for k in _known_secrets():
        t = t.replace(k, "<hidden>")
    for p in _SECRET:
        t = p.sub("<hidden>", t)
    # anything long that mixes letters and digits looks like a key: hidden too
    t = _LONG.sub(lambda m: "<hidden>" if re.search(r"\d", m.group(0)) and re.search(r"[A-Za-z]", m.group(0)) else m.group(0), t)
    return safe.friendly(t, limit)


# ---------------------------------------------------------------- raising and clearing
def raise_alert(key: str, title: str, detail: str = "", level: str = "warn", fix: str = "", kind: str = "",
                clears: bool = False, now: float = None) -> dict:
    """A problem is happening. Recorded (once, however often it is seen) and the owner is told, at most once every
    30 minutes for the same `key` (sooner when it gets worse). `clears`: it ends by itself (memory, disk...), so a
    "back to normal" email follows when it does."""
    now = now or time.time()
    level = "critical" if level == "critical" else "warn"
    title, detail, fix = scrub(title, 160), scrub(detail, 600), scrub(fix, 400)
    st = settings()

    def fn(d):
        a = next((x for x in reversed(d["alerts"]) if x["key"] == key and x.get("open")), None)
        worse = False
        if a is None:
            a = {"key": key, "first": now, "count": 0, "open": True, "emailed": 0.0, "kind": kind or key.split(":")[0]}
            d["alerts"].append(a)
        else:
            worse = level == "critical" and a.get("level") != "critical"
        a.update(title=title, detail=detail, fix=fix, level=level, last=now, count=int(a.get("count") or 0) + 1, clears=clears)
        tell = worse or now - float(a.get("emailed") or 0) >= st["repeat_minutes"] * 60
        if tell:
            a["emailed"] = now
        return dict(a), tell
    a, tell = _change(fn)
    if tell:
        _tell(a, resolved=False, now=now)
    return a


def resolve(key: str, note: str = "", now: float = None) -> bool:
    """The problem behind `key` is over. True when an open alert was closed."""
    now = now or time.time()
    d = _read()
    if not any(x["key"] == key and x.get("open") for x in d["alerts"]):
        return False

    def fn(d):
        a = next((x for x in reversed(d["alerts"]) if x["key"] == key and x.get("open")), None)
        if a is None:
            return None
        a.update(open=False, resolved=now, note=scrub(note, 200))
        return dict(a)
    a = _change(fn)
    if a and a.get("clears") and a.get("emailed"):
        _tell(a, resolved=True, now=now)
    return bool(a)


def is_open(key: str) -> bool:
    return any(x["key"] == key and x.get("open") for x in _read()["alerts"])


# ---------------------------------------------------------------- services: the server's keys, and people's own
KINDS = {"auth": "refused the key", "permission": "is missing a permission", "quota": "has run out of credit",
         "down": "keeps failing"}
FIXES = {"elevenlabs": "Check the key at elevenlabs.io (Developers, API keys), then save it again in Settings, Dubbing.",
         "ai": "Check the key and the account's billing with the AI service, then save it again in Settings, Models.",
         "tts": "Check the voice service's key and billing, then save it again in Settings, Dubbing.",
         "stt": "Check the speech service's key and billing, then save it again in Settings, Models."}


def provider_problem(provider: str, kind: str, reason: str = "", own: bool = False, uid: str = None, now: float = None):
    """A service refused a request in a way that will not fix itself: `kind` is auth, permission, quota or down.
    With a person's own key (`own`) only the count goes up (the person sees the message where it happened)."""
    now = now or time.time()
    kind = kind if kind in KINDS else "down"
    if own:
        def fn(d):
            o = d["own"].setdefault(provider, {})
            c = o.setdefault(kind, {"count": 0, "last": 0})
            c.update(count=int(c.get("count") or 0) + 1, last=now)
        try:
            _change(fn)
        except Exception:  # noqa: BLE001 - counting never breaks the work
            pass
        return None
    name = NAMES.get(provider, provider)
    title = f"{name} {KINDS[kind]}"
    fix = FIXES.get(provider, "")
    if kind == "permission" and provider == "elevenlabs":
        if "voices_write" in str(reason):
            fix = "Enable Voices: Write on the ElevenLabs key to add shared voices, or add the voice in the ElevenLabs workspace."
        elif "voices_read" in str(reason):
            fix = "Enable Voices: Read on the ElevenLabs key to list workspace voices."
        elif "dubbing_" in str(reason):
            fix = "Edit the ElevenLabs key in Developers, API keys and allow Dubbing for the requested operation."
        else:
            fix = "Enable the permission named in the response on the ElevenLabs key in Developers, API keys."
    elif kind == "quota":
        fix = f"Add credit or raise the plan at {name.replace('The ', 'the ')}'s website. Until then this part of the site does not work."
    elif kind == "down":
        fix = "Usually it passes by itself. If it goes on, check the service's status page and the server's network."

    def fn(d):
        d["providers"][provider] = {"ok": False, "kind": kind, "reason": scrub(reason or title, 300), "at": now}
    try:
        _change(fn)
        return raise_alert(f"provider:{provider}:{kind}", title, reason or title, "critical" if kind != "down" else "warn",
                           fix, kind="provider", now=now)
    except Exception:  # noqa: BLE001 - telling never breaks the work
        return None


def failed(provider: str, reason: str = "", own: bool = False, now: float = None):
    """One failure that might pass (busy, down, timed out). Many in a short time become a "keeps failing" alert."""
    if own:
        return
    now = now or time.time()
    st = settings()
    q = _fails.setdefault(provider, collections.deque())
    q.append(now)
    while q and now - q[0] > st["fail_minutes"] * 60:
        q.popleft()
    if len(q) >= st["fail_count"]:
        if now - _down_told.get(provider, 0) < 60:
            return                              # already raised a moment ago: no file write on every failure
        _down_told[provider] = now
        provider_problem(provider, "down", f"{len(q)} failures in the last {st['fail_minutes']} minutes. Last: {reason}"
                         if reason else f"{len(q)} failures in the last {st['fail_minutes']} minutes.", now=now)


def ok(provider: str, own: bool = False):
    """A request to the service worked: its problems are over. Cheap: only writes when it was not fine before."""
    if own:
        return
    _fails.pop(provider, None)
    _down_told.pop(provider, None)
    p = _read()["providers"].get(provider)
    if p is not None and p.get("ok"):
        return

    def fn(d):
        d["providers"][provider] = {"ok": True, "kind": "", "reason": "", "at": time.time()}
    try:
        _change(fn)
        for k in KINDS:
            resolve(f"provider:{provider}:{k}", "It works again.")
    except Exception:  # noqa: BLE001
        pass


def http_kind(status: int, text: str = "") -> str:
    """What a refusal means: auth, permission, quota, or "" (a failure that might pass, or the request's own fault)."""
    t = (text or "").lower()
    if "permission" in t and status in (401, 403):
        return "permission"
    if status == 402 or any(w in t for w in ("quota", "insufficient", "credit balance", "billing", "out of credit",
                                              "exceeded your current", "not enough credits", "payment required")):
        return "quota"
    if status in (401, 403):
        return "auth"
    return ""


# ---------------------------------------------------------------- telling the owner
def _admins() -> list:
    """(id, email) of every admin who can be emailed."""
    import sqlalchemy as sa

    from . import db
    with db.engine.connect() as c:
        u = db.users.c
        return [(r[0], r[1]) for r in c.execute(sa.select(u.id, u.email).where(u.is_admin == sa.true(), u.disabled == sa.false()))]


def message(a: dict, resolved: bool = False) -> dict:
    """The message for one alert: subject, title, the words and the footer. Nothing secret (scrubbed again here)."""
    when = time.strftime("%d %b %Y, %H:%M", time.localtime(a.get("first") or time.time()))
    if resolved:
        title = "Back to normal: " + a["title"]
        intro = (f"This problem has cleared. {a.get('detail') or ''} First seen {when}, seen {a.get('count', 1)} "
                 f"time{'s' if a.get('count', 1) != 1 else ''}.").replace("  ", " ")
        subject = "[Syno Clips] Resolved: " + a["title"]
    else:
        title = ("Critical: " if a.get("level") == "critical" else "Warning: ") + a["title"]
        intro = " ".join(x for x in (a.get("detail") or "", ("What to do: " + a["fix"]) if a.get("fix") else "",
                                     f"First seen {when}." + (f" Seen {a['count']} times." if a.get("count", 1) > 1 else "")) if x)
        subject = ("[Syno Clips] Critical: " if a.get("level") == "critical" else "[Syno Clips] Problem: ") + a["title"]
    outro = f"The same problem is told at most every {settings()['repeat_minutes']} minutes."
    return {"subject": scrub(subject, 200), "title": scrub(title, 200), "intro": scrub(intro, 900), "outro": outro}


def _tell(a: dict, resolved: bool, now: float):
    m = message(a, resolved)
    print(("[resolved] " if resolved else "[alert] ") + m["title"], flush=True)
    _bell(a, m, resolved)


def _bell(a: dict, m: dict, resolved: bool):
    """The app's bell for each admin, and their own Discord or Telegram when they set one up (studio/alerts.py)."""
    def run():
        try:
            from . import alerts, ctx, notices
            for uid, _e in _admins():
                notices.add(uid, "system", m["title"], m["intro"][:400], "/app/settings",
                            ref=f"alert:{a['key']}:{int(a.get('first') or 0)}:{int(a.get('emailed') or 0)}:{int(resolved)}")
                with ctx.as_user(uid):
                    if alerts.configured():
                        alerts.send("Syno Clips: " + m["title"])
        except Exception:  # noqa: BLE001
            pass
    threading.Thread(target=run, daemon=True, name="alert-bell").start()


# ---------------------------------------------------------------- measuring the machine
def _cgroup_mem():
    """(used, limit) bytes when this runs in a container with a memory limit, else None."""
    try:
        lim = open("/sys/fs/cgroup/memory.max", encoding="ascii").read().strip()
        if lim == "max":
            return None
        cur = int(open("/sys/fs/cgroup/memory.current", encoding="ascii").read().strip())
        inactive = 0
        for line in open("/sys/fs/cgroup/memory.stat", encoding="ascii"):
            if line.startswith("inactive_file "):
                inactive = int(line.split()[1])
        return max(0, cur - inactive), int(lim)
    except (OSError, ValueError):
        return None


def mem_pct() -> float:
    cg = _cgroup_mem()
    if cg and cg[1] > 0:
        return 100.0 * cg[0] / cg[1]
    from . import admin, load
    total = admin._ram_total_gb()
    free = load._ram_free_gb()
    return max(0.0, 100.0 * (total - free) / total) if total > 0 else 0.0


def disk_pct() -> float:
    u = shutil.disk_usage(config.DATA_DIR)
    return 100.0 * (u.total - u.free) / u.total if u.total else 0.0


def queue_wait_min(now: float = None) -> float:
    """How long the oldest video waiting in line has waited, in minutes."""
    now = now or time.time()
    from . import jobs
    times = [float(j.get("created") or now) for j in list(jobs._jobs.values()) if j.get("kind") == "video" and j.get("status") == "queued"]
    return max(0.0, (now - min(times)) / 60) if times else 0.0


def workers_state():
    """{"alive", "silent"} with workers in their own processes, else None."""
    from . import workq
    if not workq.external():
        return None
    ws = workq.workers()
    return {"alive": sum(1 for w in ws if w["alive"]), "silent": sum(1 for w in ws if not w["alive"])}


def sample() -> dict:
    out = {}
    for k, fn in (("mem_pct", mem_pct), ("disk_pct", disk_pct), ("queue_wait_min", queue_wait_min), ("workers", workers_state)):
        try:
            out[k] = fn()
        except Exception:  # noqa: BLE001 - a system we cannot measure: that part is skipped
            out[k] = None
    try:
        from . import load
        out["cpu_pct"] = float(load.state()["cpu"])
    except Exception:  # noqa: BLE001
        out["cpu_pct"] = None
    return out


def check(s: dict, now: float = None):
    """Compare one measurement with the limits: raise what is over, clear what is back to normal."""
    now = now or time.time()
    st = settings()
    _last["sample"] = dict(s, at=now)
    for key, name, warn, crit in (("mem", "Memory", st["mem_warn"], st["mem_crit"]), ("disk", "Disk", st["disk_warn"], st["disk_crit"])):
        v = s.get(key + "_pct")
        if v is None:
            continue
        what = "Memory in use" if key == "mem" else "The disk with the data folder"
        fix = ("Fewer videos at once (SYNOFEX_JOB_WORKERS) or a bigger server. Restarting frees memory held by finished work."
               if key == "mem" else "Delete old videos or downloaded sources (SYNOFEX_SOURCE_KEEP_DAYS), or give the server a bigger disk.")
        if v >= crit:
            raise_alert("res:" + key, f"{name} is {round(v)}% full", f"{what} is at {round(v)}% (critical at {crit}%).",
                        "critical", fix, kind="server", clears=True, now=now)
        elif v >= warn:
            raise_alert("res:" + key, f"{name} is {round(v)}% full", f"{what} is at {round(v)}% (warning at {warn}%).",
                        "warn", fix, kind="server", clears=True, now=now)
        elif v < warn - 3:
            resolve("res:" + key, f"Now {round(v)}%.", now=now)
    v = s.get("cpu_pct")
    if v is not None:
        _cpu.append((now, float(v)))
        span = st["cpu_minutes"] * 60
        while _cpu and now - _cpu[0][0] > span + EVERY:
            _cpu.popleft()
        recent = [p for t, p in _cpu if now - t <= span]
        covered = _cpu and now - _cpu[0][0] >= span * 0.8
        if covered and recent and min(recent) >= st["cpu_warn"]:
            raise_alert("res:cpu", f"The processor has been over {st['cpu_warn']}% for {st['cpu_minutes']} minutes",
                        f"Now {round(v)}%. New videos wait in line while it is this busy.", "warn",
                        "If it stays like this, fewer videos at once (SYNOFEX_JOB_WORKERS) or a bigger server.",
                        kind="server", clears=True, now=now)
        elif v < st["cpu_warn"]:
            resolve("res:cpu", f"Now {round(v)}%.", now=now)
    v = s.get("queue_wait_min")
    if v is not None:
        if v >= st["queue_minutes"]:
            raise_alert("res:queue", f"Videos have waited {round(v)} minutes to start",
                        f"The oldest video in the line has waited {round(v)} minutes (alert after {st['queue_minutes']}).",
                        "warn", "Check System health: the workers, and whether the server is near full.", kind="queue",
                        clears=True, now=now)
        else:
            resolve("res:queue", now=now)
    w = s.get("workers")
    if w is not None:
        if not w.get("alive"):
            raise_alert("res:workers", "No worker is running", "Videos, clips and exports wait in line until one runs.",
                        "critical", "Start the worker: python -m studio.worker.",
                        kind="workers", clears=True, now=now)
        else:
            resolve("res:workers", now=now)
        if w.get("silent"):
            raise_alert("res:silent", f"{w['silent']} worker{'s' if w['silent'] != 1 else ''} stopped answering",
                        "A worker stopped sending its heartbeat. Its work is put back in the line for another worker.",
                        "warn", "Look at that worker's log (docker compose logs worker) and restart it.",
                        kind="workers", clears=True, now=now)
        else:
            resolve("res:silent", now=now)


def check_balance(now: float = None):
    """ElevenLabs' characters used against the ElevenLabs plan's limit, with the server's key (only when that key may read the
    account: a key limited to dubbing is skipped without a word)."""
    now = now or time.time()
    try:
        import httpx

        from . import dub
        st = dub.settings()
        if not (st["api_key"] and st["enabled"] and st["dubbing"]):
            return None
        r = httpx.get(dub.API + "/user/subscription", headers={"xi-api-key": st["api_key"]}, timeout=20)
        if r.status_code != 200:
            return None
        d = r.json()
        used, limit = d.get("character_count"), d.get("character_limit")
        if not isinstance(used, int) or not isinstance(limit, int) or limit <= 0:
            return None
        pct = 100.0 * used / limit
        _change(lambda x: x["providers"].setdefault("elevenlabs", {"ok": True, "kind": "", "reason": "", "at": now})
                .update(balance={"used": used, "limit": limit, "pct": round(pct, 1), "at": now}))
        if pct >= settings()["balance_warn"]:
            raise_alert("balance:elevenlabs", f"ElevenLabs has used {round(pct)}% of its characters",
                        f"{used:,} of {limit:,} characters used this period.", "warn",
                        "Raise the plan or buy more characters at elevenlabs.io before dubs start failing.",
                        kind="provider", clears=True, now=now)
        else:
            resolve("balance:elevenlabs", now=now)
        return pct
    except Exception:  # noqa: BLE001
        return None


def start():
    """The monitor: every minute in the background, for as long as the server runs."""
    with _lock:
        if _started["on"]:
            return
        _started["on"] = True

    def loop():
        time.sleep(20)                     # let the server finish starting first
        while True:
            try:
                check(sample())
                if time.time() - _last["balance"] > BALANCE_EVERY:
                    _last["balance"] = time.time()
                    check_balance()
            except Exception as e:  # noqa: BLE001 - watching never stops
                print(f"The health monitor hit a problem: {scrub(e, 160)}", flush=True)
            time.sleep(EVERY)
    threading.Thread(target=loop, daemon=True, name="health").start()


# ---------------------------------------------------------------- Settings
def view() -> dict:
    """What the System health page shows: each service's state, the alerts, people's own-key problems (counts
    only), the settings and where the emails go. Nothing secret."""
    d = _read()
    st = settings()
    providers = []
    for p in NAMES:
        x = d["providers"].get(p) or {}
        if p in ("credits", "stripe"):        # these have no key: their state is their open alerts
            mine = [a for a in d["alerts"] if a.get("open") and a.get("kind") == ("credits" if p == "credits" else "billing")]
            x = {"ok": not mine, "reason": mine[-1]["title"] if mine else "", "at": mine[-1]["last"] if mine else 0} if mine else {}
        providers.append({"id": p, "name": NAMES[p], "ok": x.get("ok", True), "seen": bool(x), "reason": x.get("reason", ""),
                          "kind": x.get("kind", ""), "at": x.get("at", 0), "balance": x.get("balance")})
    alerts = [{k: a.get(k) for k in ("key", "title", "detail", "fix", "level", "first", "last", "count", "open", "resolved", "kind")}
              for a in reversed(d["alerts"][-60:])]
    own = [{"provider": NAMES.get(p, p), "kind": KINDS.get(k, k), "count": int(c.get("count") or 0), "last": c.get("last", 0)}
           for p, ks in d["own"].items() for k, c in ks.items()]
    return {"providers": providers, "alerts": alerts, "open": sum(1 for a in d["alerts"] if a.get("open")),
            "critical": sum(1 for a in d["alerts"] if a.get("open") and a.get("level") == "critical"),
            "own": sorted(own, key=lambda x: -x["last"]), "settings": st,
            "sample": _last["sample"]}


def clear_resolved() -> int:
    def fn(d):
        n = len(d["alerts"])
        d["alerts"] = [a for a in d["alerts"] if a.get("open")]
        return n - len(d["alerts"])
    return _change(fn)


def own_seen(provider: str, kind: str) -> int:
    """How often people's own keys for `provider` had this problem (for the tests and the console)."""
    return int(((_read()["own"].get(provider) or {}).get(kind) or {}).get("count") or 0)
