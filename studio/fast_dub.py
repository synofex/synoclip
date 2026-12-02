"""Fast dub: a cheaper dub, read out by an AI voice instead of the speaker's own voice (that is the premium dub, in
studio/dub.py).

How it goes:
1. The caption words on the edited video's clock (after cuts, removed silences and speed) are grouped into lines.
2. The person asks for a quote. The voice part is priced by characters: the translation is guessed to be about 10%
   longer than the original, times the voice service's price per million characters: an estimate of what that
   service bills. Syno Clips itself charges nothing. The translation is done by the AI chosen in Settings, Models.
3. They press Dub. Each line is translated by the AI, then read out by the
   voice service (a few lines at a time) and placed where the original line started. A line that is longer than the
   time until the next line is sped up (up to 1.35 times) and, if it still does not fit, ended early, so lines never
   talk over each other. Everything is mixed into one sound track exactly as long as the edited video.

The result is stored exactly like a premium dub (dub-<lang>.mp3 and dub-<lang>.json, captions on the edited clock),
so choosing it as the sound, exporting it and noticing that it is out of date all work the same way.

The voice service is any service that speaks OpenAI's /audio/speech (OpenAI's tts-1 or gpt-4o-mini-tts, or another
with the same format). Its key is kept with the other editor settings in data/editor.json and never leaves the server."""
import json
import math
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import ROUND_CEILING, Decimal

import httpx
import numpy as np

from . import credits, ctx, dub, safe
from .dub import Refused
from .media import NO_WINDOW

PURPOSE = "Dubbing"               # the voice part, in the credit record (shown as "Dubbing a video")
AI_PURPOSE = "Dub translation"    # the translation, charged like any AI request (also shown as "Dubbing a video")
GROW = Decimal("1.1")             # a translation is guessed to be this much longer than its line, in characters
RATE = 24000                      # samples a second of the mixed track (what OpenAI's voices are made at)
FASTEST = 1.35                    # a line is never sped up more than this
SLOWEST = 0.8                     # ...nor slowed down more than this
AT_ONCE = 4                       # voice requests at the same time
TRIES = 3                         # tries for one line when the service is busy or briefly down
TIMEOUT = httpx.Timeout(90, connect=15)
BATCH = 80                        # lines in one translation request
GAP = 0.6                         # a pause this long (seconds) starts a new line
LINE_SEC = 8.0                    # a line is at most this long
LINE_WORDS = 28                   # ...and has at most this many words
PROMPT_TOKENS = 450               # the translation prompt's own words, in tokens, for each request (for the guess)
CHARS_PER_TOKEN = 3               # roughly, for the guess


# ---------------------------------------------------------------- lines
def lines_of(words: list) -> list:
    """Caption words [{w, s, e}] (on the edited clock) grouped into lines of speech [{s, e, text}]: a new line after
    a pause, at the end of a sentence, or when a line gets long."""
    lines, cur = [], []

    def flush():
        if cur:
            text = " ".join(str(w["w"]).strip() for w in cur if str(w["w"]).strip())
            if text:
                lines.append({"s": round(float(cur[0]["s"]), 3), "e": round(float(cur[-1]["e"]), 3), "text": text})
            cur.clear()
    for w in sorted(words, key=lambda w: float(w["s"])):
        if cur and (float(w["s"]) - float(cur[-1]["e"]) > GAP or float(w["e"]) - float(cur[0]["s"]) > LINE_SEC
                    or len(cur) >= LINE_WORDS or (str(cur[-1]["w"])[-1:] in ".?!۔।" and len(cur) >= 3)):
            flush()
        cur.append(w)
    flush()
    out = []
    for l in lines:                                   # two lines never start at the same moment
        if out and l["s"] <= out[-1]["s"] + 0.05:
            out[-1].update(e=max(out[-1]["e"], l["e"]), text=out[-1]["text"] + " " + l["text"])
        else:
            out.append(l)
    return out


def source_lines(p: dict) -> list:
    """The project's lines of speech on the edited video's clock (the person's caption changes included)."""
    from . import editor
    return lines_of(editor.timeline(p).words(editor.caption_words(p)))


def fit(at: float, length: float, until: float) -> tuple:
    """(speed, seconds it takes) for a line `length` seconds long that starts `at` and must be over by `until`.
    Sped up (at most 1.35 times) only when it does not fit; then ended early if it still does not."""
    room = max(0.0, until - at)
    if room <= 0.05:
        return 1.0, 0.0
    tempo = 1.0 if length <= room else min(FASTEST, max(SLOWEST, length / room))
    return tempo, min(length / tempo, room)


# ---------------------------------------------------------------- the price
def _ceil(x: Decimal) -> int:
    return int(x.to_integral_value(rounding=ROUND_CEILING))


def _tts_milli(chars: int, st: dict, cs: dict) -> tuple:
    """(dollars the voice service charges for `chars` characters, credits in thousandths with our extra)."""
    usd = Decimal(max(0, int(chars))) * Decimal(str(st["tts_usd_per_1m_chars"])) / 1_000_000
    per = Decimal(str(cs["usd_per_credit"]))
    milli = _ceil(usd * (1 + Decimal(str(st["extra"]))) * credits.MILLI / per) if per > 0 else 0
    return usd, milli


def quote(uid: str, p: dict) -> dict:
    """What a fast dub of this project costs this account. The voice part: the guessed characters x the price per
    million characters x (1 + extra), no general markup. The translation: a guess of its AI tokens at the model's
    price with the usual markup (it is charged as it is used, like any AI request)."""
    from . import ai, editor
    st, cs = dub.settings(), credits.settings()
    own_voice, own_ai = bool(dub.own_tts(uid)), credits.own_ai(uid) or credits.own_key(uid)
    lines = source_lines(p)
    src = sum(len(l["text"]) for l in lines)
    chars = _ceil(Decimal(src) * GROW)
    tts_usd, tts_milli = (Decimal(0), 0) if own_voice else _tts_milli(chars, st, cs)   # their own voice service bills them
    ai_usd, ai_milli = Decimal(0), 0
    if lines and not own_ai:                          # their own AI key pays the translation itself
        batches = math.ceil(len(lines) / BATCH)
        t_in = math.ceil(src / CHARS_PER_TOKEN) + PROMPT_TOKENS * batches
        t_out = math.ceil(chars / CHARS_PER_TOKEN) + 4 * len(lines)
        with ai.server_settings():                    # priced at the server's service, the one that would be charged
            pin, pout, _src = credits.price_for(ai.provider(), (ai.models() or [""])[0], cs)
        ai_usd = credits.cost_usd(t_in, t_out, pin, pout)
        ai_milli = credits.to_milli(ai_usd, cs)
    free = not cs["enabled"] or credits.free(uid, cs)
    have = credits.balance(uid) if cs["enabled"] else 0
    secs = _ceil(Decimal(str(max(0.0, float(editor.timeline(p).dur)))))
    tts_milli, ai_milli = (0, 0) if free else (tts_milli, ai_milli)
    return {"kind": "fast", "seconds": secs, "minutes": round(secs / 60, 3), "lines": len(lines), "chars": chars,
            "milli": tts_milli, "ai_milli": ai_milli, "credits": credits.show(tts_milli + ai_milli),
            "voice_credits": credits.show(tts_milli), "ai_credits": credits.show(ai_milli),
            "cost_usd": round(float(tts_usd + ai_usd), 4), "voice_cost_usd": round(float(tts_usd), 6),
            "balance": credits.show(have), "free": free, "enough": free or have >= tts_milli + ai_milli,
            "own_voice": own_voice, "own_ai": bool(own_ai), "own": bool(own_voice and own_ai)}


def public_quote(q: dict) -> dict:
    return {k: v for k, v in q.items() if k not in ("milli", "ai_milli")}


# ---------------------------------------------------------------- the voice service
def _sleep(s):
    time.sleep(s)


def _said(r) -> str:
    try:
        d = r.json()
        if isinstance(d, dict):
            e = d.get("error")
            if isinstance(e, dict):
                return str(e.get("message") or e)
            return str(e or d.get("detail") or d.get("message") or d)
        return str(d)
    except Exception:  # noqa: BLE001
        return r.text[:300]


def speak(text: str, voice: str, st: dict = None) -> bytes:
    """One line read out: the sound (mp3) from the voice service. Tries again when it is busy or briefly down.
    Raises Refused with plain words, never the key."""
    st = st or dub.settings()
    key, own = st["tts_key"], bool(st.get("own"))
    if not key and (own or not dub.local_voice(st)):
        raise Refused("Your voice service key was removed. Add it again in Integrations." if own else
                      "Fast dubbing is not set up yet: add a voice service in Settings, Dubbing.", 503)
    url = str(st["tts_base_url"]).rstrip("/") + "/audio/speech"
    body = {"model": st["tts_model"], "input": text[:4000], "voice": voice, "response_format": "mp3"}
    last = "The voice service didn't answer."
    for attempt in range(TRIES):
        if attempt:
            _sleep(3 * attempt)
        try:
            if own:
                # a person's own address: checked again now and reached only at that checked public machine
                from . import ai
                try:
                    r = ai.pinned_request("POST", url, TIMEOUT, json=body, headers={"Authorization": f"Bearer {key}"})
                except ValueError:
                    raise Refused("Your voice service's address is not a public https:// address. Change it in Integrations.", 502)
            else:
                r = httpx.post(url, json=body, headers={"Authorization": f"Bearer {key}"} if key else {}, timeout=TIMEOUT)
        except httpx.HTTPError as e:
            _health("failed", own, f"Couldn't reach the voice service ({type(e).__name__})")
            last = ("Couldn't reach your voice service. Try again in a moment." if own else
                    f"Couldn't reach the voice service ({dub._scrub(type(e).__name__, key)}). Try again in a moment.")
            continue
        if r.status_code == 200 and len(r.content) >= 100:
            _health("ok", own)
            return r.content
        if r.status_code >= 400:
            kind = _health_kind(r)
            if kind:
                _health(kind, own, f"The voice service answered {r.status_code}: {dub._scrub(_said(r), key)[:200]}")
            elif r.status_code == 429 or r.status_code >= 500:
                _health("failed", own, f"The voice service answered {r.status_code}")
        if r.status_code == 200:
            last = "The voice service sent back no sound."
            continue
        if r.status_code in (401, 403):
            raise Refused("Your voice service refused the key. Check it in Integrations, Voice for fast dub." if own else
                          "The voice service refused the key. Check it in Settings, Dubbing.", 502)
        if r.status_code == 429 or r.status_code >= 500:
            last = (f"The voice service is busy right now ({r.status_code}). Try again in a few minutes."
                    if r.status_code == 429 else f"The voice service had a problem ({r.status_code}). Try again in a moment.")
            if r.status_code == 429 and not own and "quota" in r.text.lower():
                raise Refused("The voice service's account has run out of credit.", 502)
            continue
        if own:                                       # a person's own service: only the status, never what it said
            raise Refused(f"Your voice service said no ({r.status_code}). Check the address, model and voice in Integrations.", 502)
        raise Refused(f"The voice service said no ({r.status_code}): {dub._scrub(_said(r), key)}", 502)
    raise Refused(last, 502)


def _health_kind(r) -> str:
    from . import health
    try:
        return health.http_kind(r.status_code, r.text[:400])
    except Exception:  # noqa: BLE001
        return ""


def _health(what: str, own: bool, reason: str = ""):
    """For the health checks (studio/health.py): the server's voice key refused, out of credit, or failing again
    and again. A person's own voice service is only counted there. Told from a thread of its own, so the lines being
    read at the same time never wait on it."""
    import threading
    if what == "ok":
        return _health_now(what, own)             # cheap: only writes when the service was not fine before
    threading.Thread(target=_health_now, args=(what, own, reason), daemon=True, name="tts-health").start()


def _health_now(what: str, own: bool, reason: str = ""):
    try:
        from . import health
        if what == "ok":
            health.ok("tts", own)
        elif what == "failed":
            health.failed("tts", reason, own=own)
        else:
            health.provider_problem("tts", what, reason, own=own)
    except Exception:  # noqa: BLE001 - telling never breaks a dub
        pass


def test_key(st: dict = None) -> dict:
    """Is the voice service set up right? Reads one short word with the first voice. `st`: a person's own service."""
    st = st or dub.settings()
    if not st["tts_key"] and (st.get("own") or not dub.local_voice(st)):
        raise Refused("Add the voice service's key first (a voice service on this computer needs none).")
    vs = [v for v in st.get("tts_voices") or [] if isinstance(v, dict)] if st.get("own") else dub.voices()
    if not vs:
        raise Refused("Add at least one voice first.")
    data = speak("Hello.", vs[0]["id"], st)
    return {"ok": True, "model": st["tts_model"], "voice": vs[0]["id"], "bytes": len(data)}


# ---------------------------------------------------------------- sound
def _pcm(data: bytes, tempo: float = 1.0) -> np.ndarray:
    """A line's sound as plain samples (mono, 24 kHz), sped up when asked."""
    af = ["-af", f"atempo={tempo:.4f}"] if abs(tempo - 1.0) > 0.001 else []
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", "pipe:0", *af, "-ac", "1", "-ar", str(RATE), "-f", "s16le", "pipe:1"],
                       input=data, capture_output=True, timeout=300, creationflags=NO_WINDOW)
    if r.returncode != 0:
        raise RuntimeError("A line's sound couldn't be read: " + r.stderr.decode("utf-8", "replace")[-300:])
    return np.frombuffer(r.stdout, dtype=np.int16)


def _spread(text: str, s: float, e: float) -> list:
    """A translated line's words, spread evenly over the time it is spoken (the same caption words as a premium dub)."""
    import re
    parts = [re.sub(r"[\x00-\x1f\x7f]+", "", w)[:60] for w in str(text or "").split()]
    parts = [w for w in parts if w]
    if not parts:
        return []
    e = max(e, s + 0.3)
    step = (e - s) / len(parts)
    return [{"w": w, "s": round(s + i * step, 3), "e": round(s + (i + 1) * step, 3)} for i, w in enumerate(parts)]


def _voice_line(i: int, lines: list, texts: list, voice: str, st: dict, track, dur: float) -> dict:
    """Read one line out and put it into the track where its original line started. Returns where it went."""
    text = texts[i]
    if not text:
        return {"i": i, "chars": 0, "at": lines[i]["s"], "len": 0.0, "tempo": 1.0}
    at = float(lines[i]["s"])
    until = min(dur, float(lines[i + 1]["s"])) if i + 1 < len(lines) else dur
    data = speak(text, voice, st)
    pcm = _pcm(data)
    tempo, length = fit(at, len(pcm) / RATE, until)
    if tempo != 1.0:
        pcm = _pcm(data, tempo)
    a = int(round(at * RATE))
    b = min(int(round(until * RATE)), len(track), a + len(pcm), a + int(round(length * RATE)))
    if b > a:
        piece = pcm[: b - a].astype(np.int32)
        if b - a < len(pcm):                              # ended early: a short fade, so it doesn't click
            k = min(len(piece), int(0.03 * RATE))
            piece[-k:] = (piece[-k:] * np.linspace(1.0, 0.0, k)).astype(np.int32)
        track[a:b] = np.clip(piece, -32768, 32767).astype(np.int16)
    return {"i": i, "chars": len(text), "at": at, "len": max(0.0, (b - a) / RATE), "tempo": tempo}


def _translate(p: dict, lines: list, lang: str) -> list:
    """Every line in the target language, a batch of lines per AI request, a few requests at the same time."""
    from . import brain, usage
    texts = [l["text"] for l in lines]
    src = (p.get("lang") or "").lower()
    if src and src == lang:
        return texts                                  # already in that language: nothing to translate
    batches = [texts[i:i + BATCH] for i in range(0, len(texts), BATCH)]
    go = ctx.bind(usage.carry(lambda b: brain.translate_lines(b, dub.lang_name(lang), dub.lang_name(src) if src else "",
                                                             p.get("title") or "")))
    try:
        with ThreadPoolExecutor(min(4, len(batches))) as ex:
            parts = list(ex.map(go, batches))
    except Exception as e:  # noqa: BLE001
        raise Refused("The translation didn't work: " + safe.friendly(e, 200), 502)
    return [t for part in parts for t in part]


# ---------------------------------------------------------------- one dub, from start to finish
def start(uid: str, pid: str, lang: str, voice: str = "") -> dict:
    """Check, charge (the voice part) and start a fast dub. Returns the project. Raises Refused."""
    from . import config, editor
    lang = str(lang or "").strip().lower()
    st = dub.settings()
    if lang not in st["languages"]:
        raise Refused("Choose one of the listed languages.")
    lim = dub.limits(uid)
    if not lim["can_fast"]:
        raise Refused(lim["why_dub"] or "Fast dubbing is not available. Choose Premium.", 403)
    own_voice = bool(dub.own_tts(uid))                # whose voice service: fixed now, never switched to the other later
    vs = [v["id"] for v in dub.voices_for(uid)]
    voice = str(voice or "").strip() or (vs[0] if vs else "")
    if voice not in vs:
        raise Refused("Choose one of the listed voices.")
    if not config.ai_ready():
        raise Refused("Fast dubbing translates with the AI, and the AI isn't set up yet.", 503)
    with dub._charge_lock:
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
        q = quote(uid, p)
        if not q["lines"]:
            raise Refused("There are no words to dub in what is left of this video.")
        if not q["enough"]:
            raise Refused("This can't be dubbed now. Cut more of the video first.", 402)
        # Exactly what is priced is what will be read out: the lines of speech and the length, written down now.
        # Changing the captions or the cuts while the dub waits changes nothing about it (the dub only shows as
        # out of date afterwards).
        sig = dub.freeze(uid, pid, lang, p, {"lines": source_lines(p), "dur": float(tl.dur)})
        hold = dub.new_hold(pid, lang)
        if q["milli"] > 0:
            credits.hold(uid, hold, q["milli"], purpose=PURPOSE, job_id=pid, title=p.get("title") or "",
                         provider="tts", model=st["tts_model"], cost_usd=q["voice_cost_usd"],
                         note=f"Fast dub to {lang}: about {q['chars']} characters")
        d = {"status": "queued", "error": None, "kind": "fast", "voice": voice, "credits": q["credits"],
             "milli": q["milli"], "cost_usd": q["cost_usd"], "minutes": q["minutes"], "chars": q["chars"],
             "segments_sig": dub.segments_sig(p["edit"]["segments"], p["edit"]["speed"]), "provider_id": "",
             "paid_sig": sig, "hold": hold if q["milli"] > 0 else "", "t": time.time(), "own_tts": own_voice,
             "step": "queued", "step_at": time.time()}
        p = editor.update(uid, pid, lambda x: x.setdefault("dubs", {}).__setitem__(lang, d))
    # heavy work (many voice lines read and mixed): the person's heavy line, here or on a worker
    editor._queue("fast_dub.run", uid, pid, ctx.bind(lambda: _run(uid, pid, lang)), f"dub:{lang}", lang=lang)
    return p


def resume(uid: str, pid: str, lang: str):
    """After a restart: a fast dub that was cut short starts again (its voice charge stays taken until it ends). The
    translation already paid for is kept (dub-<lang>.lines.json) and not asked for again."""
    from . import editor
    editor._queue("fast_dub.run", uid, pid, lambda: _run(uid, pid, lang), f"dub:{lang}", lang=lang)


def _translated(p: dict, lines: list, lang: str) -> list:
    """The lines in the target language: from dub-<lang>.lines.json when this exact text was translated before (a
    dub picked up after a restart, or tried again), otherwise by the AI, and kept."""
    import hashlib

    from . import atomic, editor
    f = editor.folder(p["user"], p["id"]) / f"dub-{lang}.lines.json"
    sig = hashlib.sha1(json.dumps([lang, [l["text"] for l in lines]]).encode()).hexdigest()
    got = atomic.read_json(f, {})
    if isinstance(got, dict) and got.get("sig") == sig and isinstance(got.get("texts"), list) and len(got["texts"]) == len(lines):
        return got["texts"]
    texts = _translate(p, lines, lang)
    try:
        atomic.write_json(f, {"sig": sig, "texts": texts})
    except OSError:
        pass
    return texts


class _Ticker:
    """Counts the lines read out and writes the count into the dub's record at most every 2 seconds (its owner
    watches it go up)."""
    def __init__(self, uid, pid, lang):
        import threading
        self.uid, self.pid, self.lang, self.n, self.at, self.lock = uid, pid, lang, 0, 0.0, threading.Lock()

    def __call__(self, placed):
        with self.lock:
            self.n += 1
            n, due = self.n, time.time() - self.at >= 2
            if due:
                self.at = time.time()
        if due:
            try:
                dub._set(self.uid, self.pid, self.lang, voiced=n)
            except Exception:  # noqa: BLE001 - only the progress shown
                pass
        return placed


def _ai_spent(uid: str, pid: str, since: float) -> tuple:
    """(thousandths of a credit, dollars) the translation for this dub was charged."""
    try:
        import sqlalchemy as sa

        from . import db
        l = db.credit_ledger.c
        with db.engine.connect() as c:
            r = c.execute(sa.select(sa.func.coalesce(sa.func.sum(l.milli), 0), sa.func.coalesce(sa.func.sum(l.cost_usd), 0))
                          .where(l.user_id == uid, l.job_id == pid, l.purpose == AI_PURPOSE, l.t >= since)).first()
        return -int(r[0] or 0), float(r[1] or 0)
    except Exception:  # noqa: BLE001
        return 0, 0.0


def _run(uid: str, pid: str, lang: str):
    """Translate, read out, place and mix. On any failure the voice charge is given back."""
    from . import editor, usage
    with ctx.as_user(uid):
        p = editor.load(uid, pid)
        d = ((p or {}).get("dubs") or {}).get(lang) or {}
        if not p or d.get("kind") != "fast" or d.get("status") not in ("queued", "dubbing"):
            return
        # the voice service this dub was started with: the project owner's own (named outright), or the server's
        st = (dub.own_tts(uid) or {"tts_key": "", "tts_base_url": "", "tts_model": "", "tts_voices": [], "own": True,
                                   "tts_usd_per_1m_chars": 0.0, "extra": 0.0}) if d.get("own_tts") else dub.settings()
        folder = editor.folder(uid, pid)
        raw = folder / f"dub-{lang}.raw"
        t0 = time.time()
        try:
            usage.set_context(None, p.get("title") or "", pid)
            fz = dub.frozen(uid, pid, lang, d)
            if fz is None or "lines" not in fz:
                # paid for before the lines were written down: only while the edit is still the one priced
                if d.get("segments_sig") != dub.segments_sig(p["edit"]["segments"], p["edit"]["speed"]):
                    raise Refused("The video was cut or sped up while the dub waited, so it was stopped. "
                                  "Dub it again.")
                fz = {"lines": source_lines(p), "dur": float(editor.timeline(p).dur)}
            dub._set(uid, pid, lang, status="dubbing")
            dub._step(uid, pid, lang, "translating", started_at=time.time(), voiced=0)
            lines = [{"s": float(x["s"]), "e": float(x["e"]), "text": str(x["text"])} for x in fz["lines"]]
            dur = float(fz["dur"])
            if not lines or dur < 1:
                raise Refused("There are no words to dub in what is left of this video.")
            texts = _translated(p, lines, lang)
            if len(texts) != len(lines):
                raise Refused("The translation didn't match the lines. Try again.", 502)
            dub._step(uid, pid, lang, "voicing", voiced=0, lines_total=len(lines))
            tick = _Ticker(uid, pid, lang)
            track = np.memmap(raw, dtype=np.int16, mode="w+", shape=(max(1, int(round(dur * RATE))),))
            try:
                ex = ThreadPoolExecutor(AT_ONCE)
                try:
                    placed = list(ex.map(lambda i: tick(_voice_line(i, lines, texts, d.get("voice") or "", st, track, dur)),
                                         range(len(lines))))
                finally:                                  # on a failure, the lines not started yet are not sent at all
                    ex.shutdown(wait=True, cancel_futures=True)
                track.flush()
            finally:
                mm = getattr(track, "_mmap", None)
                del track
                try:
                    mm and mm.close()             # let go of the file, so it can be read and deleted (Windows)
                except Exception:  # noqa: BLE001
                    pass
            if not any(x["len"] > 0 for x in placed):
                raise Refused("The voice service sent back no speech.", 502)
            dub._step(uid, pid, lang, "mixing", voiced=len(lines))
            tmp = folder / f"dub-{lang}.part.mp3"
            r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "s16le", "-ar", str(RATE), "-ac", "1", "-i", str(raw),
                                "-ar", "44100", "-c:a", "libmp3lame", "-b:a", "96k", str(tmp)],
                               capture_output=True, timeout=3600, creationflags=NO_WINDOW)
            if r.returncode != 0:
                raise RuntimeError("The dubbed sound couldn't be saved: " + r.stderr.decode("utf-8", "replace")[-300:])
            words = [w for x in placed if x["len"] > 0 for w in _spread(texts[x["i"]], x["at"], x["at"] + x["len"])]
            if editor.load(uid, pid) is None:
                tmp.unlink(missing_ok=True)
                return
            tmp.replace(folder / f"dub-{lang}.mp3")
            from . import atomic
            atomic.write_json(folder / f"dub-{lang}.json", words)
            (folder / f"dub-{lang}.lines.json").unlink(missing_ok=True)
            # what it really cost: the unused part of the voice charge goes back
            chars = sum(x["chars"] for x in placed)
            cs = credits.settings()
            usd, used = _tts_milli(chars, st, cs)
            taken = int(d.get("milli") or 0)
            keep = min(taken, used)
            if taken > keep:
                note = f"Fast dub to {lang}: the unused part given back"
                if d.get("hold"):
                    # through the dub's hold: what is given back is counted in the same step as the refund, so a
                    # failure after this can only give back the rest, never this part a second time
                    credits.give_back(uid, d["hold"], taken - keep, purpose=PURPOSE, job_id=pid,
                                      title=p.get("title") or "", provider="tts", note=note)
                    charged, back = credits.held(d["hold"])
                    keep = max(0, charged - back)
                else:
                    credits._apply(uid, taken - keep, "refund", purpose=PURPOSE, job_id=pid, title=p.get("title") or "",
                                   provider="tts", note=note)
                dub._set(uid, pid, lang, milli=keep)          # what is still taken, written down straight away
            usage.media("tts", chars, float(usd), own=bool(d.get("own_tts")), provider="tts", model=str(st.get("tts_model") or ""),
                        note=f"to {dub.lang_name(lang)}", job=pid, place=p.get("title") or "", uid=uid)   # the cost records
            ai_milli, ai_usd = _ai_spent(uid, pid, t0)
            (folder / f"dub-{lang}.paid.json").unlink(missing_ok=True)
            dub._set(uid, pid, lang, status="ready", error=None, milli=keep, chars=chars, lines=len(lines),
                     segments_sig=d.get("segments_sig") or dub.segments_sig(p["edit"]["segments"], p["edit"]["speed"]),
                     credits=credits.show(keep + ai_milli), cost_usd=round(float(usd) + ai_usd, 4),
                     stretched=sum(1 for x in placed if x["tempo"] > 1.0), done=time.time(), step="done", step_at=time.time())
        except Refused as e:
            dub._fail(uid, pid, lang, str(e))
        except Exception as e:  # noqa: BLE001
            dub._fail(uid, pid, lang, "The dub stopped: " + dub._scrub(e, st.get("tts_key") or ""))
        finally:
            try:
                raw.unlink(missing_ok=True)
            except OSError:
                pass
            for f in (folder / f"dub-{lang}.part.mp3",):
                try:
                    f.unlink(missing_ok=True)
                except OSError:
                    pass


# ---------------------------------------------------------------- with workers in their own processes (studio/workq.py)
from . import workq  # noqa: E402

workq.task("fast_dub.run")(lambda uid, pid, lang: _run(uid, pid, lang))
