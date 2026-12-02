"""The video editor: one long video, fetched and transcribed, then cut, cropped, captioned, sped up, dubbed and
exported in the browser.

A project lives in the person's own folder, users/<id>/edits/<project id>/:
    project.json     what the person did
    source.<ext>     the video
    words.json       what was said, word by word, in seconds of the video
    words_roman.json the same words in Roman letters, written by the AI (Hinglish / Roman Urdu)
    words_en.json    the same in English, once the person asked for English captions
    levels.npy       how loud the sound is every 20 ms, kept so removing silences is instant
    thumb.jpg        a small picture for the list
    logo.png         the person's logo or watermark, when they added one
    music.mp3        the person's background music, when they added some
    dub-<lang>.*     a dub (studio/dub.py)
    export-<n>.mp4   the latest exported video, export.srt the latest caption file

Nothing here is ever cut out of the source: the edit is a list of kept parts ("segments", in seconds of the video)
played back to back, at a speed. The page shows it live; the export makes it real in one ffmpeg pass.

Heavy work (fetching, transcribing, exporting) runs on the shared worker (jobs.submit), as the person it is for."""
import contextlib
import hashlib
import json
import math
import os
import re
import shutil
import unicodedata
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

import numpy as np

from . import atomic, config, credits, ctx, dub, edl, jobs, looks, media, profanity, render, roman, safe, transcribe, workq
from .dub import Refused
from .media import NO_WINDOW

ASPECTS = {"original": None, "9:16": (1080, 1920), "1:1": (1080, 1080), "4:5": (1080, 1350), "16:9": (1920, 1080),
           "split": (1080, 1920)}      # Facecam split: the streamer's webcam and the game stacked (studio/facecam.py)
SPLIT_SHARE = 40                 # the webcam part's share of the height, as in the clips the app makes
SPEEDS = tuple(sorted(set(edl.SPEEDS) | {1.25, 1.5}))
SCRIPTS = ("roman", "original", "english")
PLAYABLE = (".mp4", ".m4v", ".webm")
MAX_EDITS = 4000             # retyped or removed caption words in one project
MAX_SEGMENTS = 3000          # kept parts in one project
CHUNK = 600                  # long videos are measured this many seconds at a time, so memory stays small
MAX_TEXTS = 40               # titles and text on one video
MAX_FADE = 5.0               # seconds of a fade at the start or the end
ROTATIONS = (0, 90, 180, 270)
CORNERS = ("tl", "tr", "bl", "br")
TEXT_STYLES = ("outline", "box", "plain")
LOGO_MAX_MB = 5
LOGO_MAX_PIXELS = 40_000_000  # a logo picture bigger than this (width x height) is refused before it is unpacked
MUSIC_MAX_MB = 40
MUSIC_MAX_MIN = 30
# The newer parts of an edit, with what they mean when nothing was chosen. A project made before they existed gets
# these when it is opened, so it looks and exports exactly as it did.
PICTURE = {"brightness": 0, "contrast": 0, "saturation": 0, "flip": False, "rotate": 0}
FADE = {"in": 0.0, "out": 0.0}
SOUND = {"volume": 100, "clean": False, "fade_in": 0.0, "fade_out": 0.0}
LOGO = {"on": False, "corner": "tr", "size": 15, "opacity": 85}
MUSIC = {"on": False, "volume": 20, "duck": True, "name": ""}
# The person's finer caption changes, on top of `edits` (retyped and removed words, by the word's start in seconds of
# the video, 2 decimals). Each is keyed the same way:
#   added      words they typed in: [{"id", "s", "e", "w"}] in seconds of the video (also "hl", "emoji", "br")
#   timing     a word moved: {"12.34": [seconds earlier or later for its start, for its end]}
#   breaks     where a caption line breaks: "new" starts a line at that word, "keep" keeps it on the line before
#   highlight  a word in the look's keyword colour (true), or never in it (false)
#   emoji      an emoji shown after a word
#   offset     every caption earlier (below 0) or later, in seconds of the finished video
CAPTION_EXTRA = {"added": [], "timing": {}, "breaks": {}, "highlight": {}, "emoji": {}, "offset": 0.0}
MAX_ADDED = 1000             # words typed in, in one project
MAX_NUDGE = 5.0              # seconds a word may be moved
MAX_OFFSET = 1.0             # seconds all the captions may be moved
MAX_EMOJI = 2000
BREAKS = ("new", "keep")
_PID = re.compile(r"e[0-9a-f]{10}")
_TID = re.compile(r"[a-z0-9]{1,12}")
_HEX = re.compile(r"#[0-9a-fA-F]{6}")
_DUB = re.compile(r"dub-([a-z]{2,3}(?:-[a-z]{2,4})?)")
_lock = threading.RLock()     # only guards the table of per-project locks below
_plocks: dict = {}            # project id -> its own lock: changing one project never waits on another's
_active: set = set()          # projects being fetched, transcribed or exported right now
_doing: set = set()           # (project, what) for quick one-at-a-time steps: removing silences, translating
_EN = set("the a an and or but to of in on at for with is are was were be been it this that you i we they he she my "
          "your our not no so if what do does did have has had just like can will would there here".split())


def _plock(pid: str):
    with _lock:
        lk = _plocks.get(pid)
        if lk is None:
            if len(_plocks) > 20000:          # projects not touched in a long while: their locks are let go of
                for k in [k for k, v in _plocks.items() if not v._is_owned()][:10000]:
                    _plocks.pop(k, None)
            lk = _plocks[pid] = threading.RLock()
        return lk


@contextlib.contextmanager
def _once(pid: str, what: str, msg: str):
    """Only one of this step for this project at a time: a second click while it runs is refused (409)."""
    key = (pid, what)
    with _plock(pid):
        if key in _doing:
            raise Refused(msg, 409)
        _doing.add(key)
    try:
        yield
    finally:
        _doing.discard(key)


def _submit(fn):
    """Heavy work goes to the person's heavy line (jobs.submit_heavy). (The tests run it straight away instead.)"""
    jobs.submit_heavy(fn, getattr(fn, "owner", None))


def _queue(name: str, uid: str, pid: str, fn, what: str, **extra):
    """Heavy work for a project. With workers in their own processes (SYNOFEX_WORKERS=external) it goes to them by
    name; otherwise `fn` runs here. Either way it waits in the person's heavy line: one of theirs at a time, taking
    turns with everyone else's, and only while the machine has room."""
    if workq.external():
        workq.put("heavy", "task", name, f"edit:{pid}:{what}", user=uid, dir=str(folder(uid, pid)),
                  args={"uid": uid, "pid": pid, **extra})
    else:
        if what in ("process", "export"):
            _active.add(pid)

        def run():
            fn()
        run.owner = uid
        _submit(run)


def working(pid: str) -> bool:
    """Is this project being fetched, transcribed or exported right now (here, or by a worker)?"""
    if pid in _active:
        return True
    if workq.external():
        try:
            return workq.is_open(f"edit:{pid}:process") or workq.is_open(f"edit:{pid}:export")
        except Exception:  # noqa: BLE001 - when unsure, say yes: nothing is deleted from under a worker
            return True
    return False


# ---------------------------------------------------------------- where things are kept
def root(uid: str) -> Path:
    return config.user_dir(uid) / "edits"


def folder(uid: str, pid: str) -> Path:
    return root(uid) / pid


def valid_id(pid) -> bool:
    return bool(_PID.fullmatch(str(pid or "")))


def load(uid: str, pid: str):
    """The project, only if it is this person's. None otherwise."""
    if not uid or not valid_id(pid):
        return None
    try:
        p = json.loads((folder(uid, pid) / "project.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(p, dict) or p.get("user") != uid:
        return None
    _fill(p)
    return p


def _fill(p: dict):
    """The parts of the edit added later, filled in with "nothing changed" for projects made before them."""
    e = p.get("edit")
    if not isinstance(e, dict):
        return
    for k, d in (("picture", PICTURE), ("fade", FADE), ("sound", SOUND), ("logo", LOGO), ("music", MUSIC)):
        e[k] = {**d, **(e[k] if isinstance(e.get(k), dict) else {})}
    if not isinstance(e.get("texts"), list):
        e["texts"] = []
    c = e.get("captions")
    if isinstance(c, dict):
        for k, d in CAPTION_EXTRA.items():
            if k not in c:
                c[k] = json.loads(json.dumps(d))          # a fresh empty copy
        if not isinstance(c.get("bleep"), bool):          # bad words: off for a project made before beeps, so it
            c["bleep"] = False                            # exports exactly as it did; on for every new one
        if not isinstance(c.get("bleep_words"), dict):
            c["bleep_words"] = {}


def _save(p: dict):
    d = folder(p["user"], p["id"])
    if not d.is_dir():
        return                                            # deleted meanwhile: nothing to write into
    atomic.write_json(d / "project.json", p, indent=1)   # a whole new file each time, each writer its own temporary one
    ctx.bump(p["user"])


def update(uid: str, pid: str, fn):
    """Change a project safely: read it, let `fn` change it, save it. Returns the project (None if it is gone).
    If `fn` raises, nothing is saved. Each project has its own lock, so one person's export never waits on another
    person's typing. With workers in their own processes, the website and a worker take turns at the file
    (workq.file_lock)."""
    with _plock(pid), (workq.file_lock("edit-" + pid) if workq.external() and valid_id(pid) else _nothing()):
        p = load(uid, pid)
        if p is None:
            return None
        fn(p)
        _save(p)
        return p


@contextlib.contextmanager
def _nothing():
    yield


def _set(uid, pid, **kw):
    return update(uid, pid, lambda p: p.update(kw))


def every_project():
    """(owner, project) for every project on the server. Only for start-up and the health checks."""
    for f in config.USERS_DIR.glob("*/edits/*/project.json"):
        try:
            p = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(p, dict) and p.get("id") == f.parent.name:
            yield f.parent.parent.parent.name, p


def mine(uid: str) -> list:
    out = []
    for f in root(uid).glob("*/project.json"):
        p = load(uid, f.parent.name)
        if p:
            out.append(p)
    return sorted(out, key=lambda p: -(p.get("created") or 0))


def busy(uid: str) -> int:
    return sum(1 for p in mine(uid) if p.get("status") in ("fetching", "transcribing"))


# ---------------------------------------------------------------- a new project
def _blank_edit() -> dict:
    return {"segments": [], "crop": {"aspect": "original", "x": 0.5, "y": 0.5}, "speed": 1.0,
            "captions": {"on": True, "script": "roman", "look": render.DEFAULT_LOOK, "pos": 78, "x": 50, "size": 100, "edits": {},
                         **json.loads(json.dumps(CAPTION_EXTRA)), "bleep": True, "bleep_words": {}},
            "audio": "original", "picture": dict(PICTURE), "fade": dict(FADE), "sound": dict(SOUND), "texts": [],
            "logo": dict(LOGO), "music": dict(MUSIC)}


# What "Remember these settings" keeps for the person's next projects: how it looks and sounds, never what is in
# one video (its cuts, words, texts, logo and music files, the crop position, the language of the captions).
# {part of the edit: the settings of it that are kept, or None for all of it}
REMEMBERED = {"crop": ("aspect", "follow", "pos"), "speed": None,
              "captions": ("on", "look", "pos", "x", "size", "bleep", "offset"),
              "picture": None, "fade": None, "sound": None}


def _defaults_path(uid: str) -> Path:
    return config.user_dir(uid) / "editor-defaults.json"


def defaults(uid: str) -> dict:
    """The remembered settings ({} when none, or when the file is damaged)."""
    d = atomic.read_json(_defaults_path(uid), {})
    return {k: v for k, v in d.items() if k in REMEMBERED} if isinstance(d, dict) else {}


def remember(uid: str, edit) -> dict:
    """Keep the settings in `edit` (checked like any change to a project) for the person's next projects. Only the
    parts sent are changed; a Facecam split is never remembered (it needs a webcam found in each video)."""
    if not isinstance(edit, dict):
        raise Refused("Bad request.")
    sent = {k: v for k, v in edit.items() if k in REMEMBERED}
    probe = {"id": "e0000000000", "status": "ready", "duration": 3600.0, "title": "x", "edit": _blank_edit()}
    _apply(probe, {"edit": sent}, uid)
    out = defaults(uid)
    for k, keep in REMEMBERED.items():
        if k not in sent:
            continue
        v = probe["edit"][k]
        out[k] = {x: v[x] for x in keep if x in v} if keep else v
    if (out.get("crop") or {}).get("aspect") == "split":
        out["crop"].pop("aspect")
    _defaults_path(uid).parent.mkdir(parents=True, exist_ok=True)
    atomic.write_json(_defaults_path(uid), out)
    return out


def forget(uid: str) -> None:
    with contextlib.suppress(OSError):
        _defaults_path(uid).unlink()


def _new_edit(uid: str = "") -> dict:
    """A project's first edit: the blank one, with this person's remembered settings on top."""
    e = _blank_edit()
    for k, v in (defaults(uid) if uid else {}).items():
        if isinstance(e.get(k), dict) and isinstance(v, dict):
            e[k].update(v)
        else:
            e[k] = v
    return e


def _title(text) -> str:
    return " ".join(re.sub(r"[\x00-\x1f\x7f<>]+", " ", str(text or "")).split())[:120]


def source_limit_minutes(uid: str) -> int | None:
    return dub.limits(uid)["max_minutes"]


def create(uid: str, source: dict, title: str = "", file: str = "") -> dict:
    """A new, empty project. `source`: {"type": "url", "url"} or {"type": "file", "name"}. Nothing starts until
    begin() is called (an upload first moves its file into the project's folder)."""
    pid = "e" + uuid.uuid4().hex[:10]
    d = folder(uid, pid)
    d.mkdir(parents=True)
    src = {"type": source.get("type", "url"), "url": source.get("url", "") if source.get("type") == "url" else "",
           "name": _title(source.get("name") or source.get("url") or "")}
    p = {"id": pid, "user": uid, "title": _title(title) or src["name"] or "Untitled video", "created": time.time(),
         "source": src, "file": file, "status": "fetching", "error": None, "progress": 0.0, "duration": 0,
         "width": 0, "height": 0, "lang": "", "edit": _new_edit(uid), "dubs": {},
         "export": {"status": "idle", "progress": 0.0, "file": None, "error": None, "t": 0, "n": 0}}
    with _plock(pid):
        _save(p)
    return p


# ---------------------------------------------------------------- links a project may start from
# The video sites every part of Syno Clips takes (SYNOFEX_ALLOWED_SITES), plus TikTok and Instagram (fetched by
# yt-dlp like the others), plus a direct link to an .mp4 file anywhere public. A direct file is fetched by the server
# itself: https only, every address its name leads to must be a public one, the connection goes to exactly that
# checked address, redirects are never followed, and it stops at the upload size limit.
LINK_SITES = ("tiktok.com", "instagram.com")
DIRECT = (".mp4", ".m4v", ".mov", ".webm")


def link_kind(url: str) -> str:
    """"site" (a video site yt-dlp fetches), "direct" (a video file's own address) or "" (not taken)."""
    from urllib.parse import urlparse
    url = str(url or "").strip()
    if media.site_allowed(url):
        return "site"
    try:
        u = urlparse(url)
    except ValueError:
        return ""
    host = (u.hostname or "").lower()
    if u.scheme in ("http", "https") and any(host == x or host.endswith("." + x) for x in LINK_SITES):
        return "site"
    if u.scheme == "https" and host and not u.username and not u.password and u.path.lower().endswith(DIRECT):
        return "direct"
    return ""


def fetch_direct(url: str, d: Path) -> Path:
    """Download a video file from its own public https address into the project folder (see link_kind)."""
    from urllib.parse import urlparse, urlunparse

    import httpx

    from . import ai
    u = urlparse(url)
    try:
        ip = ai.pinned_ip(url)
    except ValueError:
        raise RuntimeError("That link doesn't lead to a public https:// address, so it can't be fetched.")
    at = (f"[{ip}]" if ":" in ip else ip) + (f":{u.port}" if u.port else "")
    target = urlunparse((u.scheme, at, u.path or "/", "", u.query, ""))
    most = max(1, int(config.MAX_UPLOAD_MB or 0) or 4096) * 1048576
    out = d / ("source" + Path(u.path).suffix.lower())
    part = out.with_suffix(out.suffix + ".part")
    got = 0
    with httpx.Client(follow_redirects=False, timeout=httpx.Timeout(60, connect=15), trust_env=False) as c, \
            c.stream("GET", target, headers={"Host": u.netloc}, extensions={"sni_hostname": u.hostname}) as r:
        if 300 <= r.status_code < 400:
            raise RuntimeError("That link sends to another address. Paste the video file's own link.")
        if r.status_code != 200:
            raise RuntimeError(f"The video file couldn't be fetched (the site answered {r.status_code}).")
        if "html" in (r.headers.get("content-type") or "").lower():
            raise RuntimeError("That link is a web page, not a video file. Paste the link that ends in .mp4.")
        with open(part, "wb") as f:
            for chunk in r.iter_bytes(1 << 20):
                got += len(chunk)
                if got > most:
                    raise RuntimeError(f"That video file is bigger than {most // 1048576} MB.")
                f.write(chunk)
    if got < 1000:
        part.unlink(missing_ok=True)
        raise RuntimeError("The link gave back no video.")
    part.replace(out)
    return out


def begin(uid: str, pid: str):
    """Fetch and transcribe the video, on the shared worker."""
    _queue("editor.process", uid, pid, ctx.bind(lambda: _process(uid, pid)), "process")


def _process(uid: str, pid: str):
    with ctx.as_user(uid):
        try:
            p = load(uid, pid)
            if not p:
                return
            from . import usage
            usage.set_context(None, p.get("title") or "", pid)
            if not (p.get("file") and (folder(uid, pid) / p["file"]).is_file() and p.get("duration")):
                _fetch(uid, pid)
            _hear(uid, pid)
        except Exception as e:  # noqa: BLE001
            _set(uid, pid, status="error", error=safe.friendly(e, 400), progress=0.0)
        finally:
            _active.discard(pid)


def _fetch(uid: str, pid: str):
    p = load(uid, pid)
    d = folder(uid, pid)
    limit = source_limit_minutes(uid)
    most = limit * 60 if limit is not None else None
    too_long = lambda s: (f"This video is {s / 60:.0f} minutes long. The video editor takes videos up to "   # noqa: E731
                          f"{most // 60} minutes. Cut it shorter first.")
    if p["source"]["type"] == "url" and link_kind(p["source"]["url"]) == "direct":
        _set(uid, pid, progress=0.05)
        try:
            f = fetch_direct(p["source"]["url"], d)
        finally:
            for x in d.glob("source.*.part"):
                x.unlink(missing_ok=True)
    elif p["source"]["type"] == "url":
        url = p["source"]["url"]
        media.check_youtube(url)
        meta = media.info(url)
        if meta["kind"] != "video":
            raise RuntimeError("That link is a channel or playlist, not a single video. Paste the link of one video.")
        if meta["is_live"]:
            raise RuntimeError("This link is a live stream, so it would never finish downloading.")
        if most is not None and meta["duration"] and meta["duration"] > most + 30:
            raise RuntimeError(too_long(meta["duration"]))
        if meta["title"] and (not p.get("title") or p["title"] == p["source"]["name"]):
            _set(uid, pid, title=_title(meta["title"]))
        _set(uid, pid, progress=0.05)
        f = media.download(url, d, height=1080, max_minutes=limit + 1 if limit is not None else None)
    else:
        f = d / (p.get("file") or "")
        if not p.get("file") or not f.is_file():
            raise RuntimeError("The uploaded file is missing. Upload it again.")
    if media.is_playlist(f):                   # a playlist posing as a video: ffmpeg would open what it names
        f.unlink(missing_ok=True)
        raise RuntimeError(media.NOT_MEDIA)
    f = _playable(f)
    info = media.probe(f)
    if most is not None and info["duration"] > most + 30:
        f.unlink(missing_ok=True)
        raise RuntimeError(too_long(info["duration"]))
    try:
        media.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{min(3.0, info['duration'] / 3):.2f}", "-i", str(f),
                   "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "4", str(d / "thumb.jpg")], timeout=120)
    except Exception:  # noqa: BLE001 - a missing picture never stops the project
        pass
    dur = round(info["duration"], 3)

    def done(p):
        p.update(file=f.name, width=info["width"], height=info["height"], duration=dur, status="transcribing", progress=0.3)
        p["edit"]["segments"] = [[0.0, dur]]
    update(uid, pid, done)


def _playable(f: Path) -> Path:
    """A browser plays mp4 and webm. Anything else is repacked once into mp4 (copied as is when it can be, made
    again when it cannot)."""
    if f.suffix.lower() in PLAYABLE:
        return f
    out = f.with_name("source.mp4")
    tmp = f.with_name("source.part.mp4")
    try:
        media.run(["ffmpeg", "-y", "-v", "error", "-i", str(f), "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
                   "-movflags", "+faststart", str(tmp)], timeout=3600)
    except Exception:  # noqa: BLE001 - a picture or sound mp4 cannot hold as it is: made again
        media.run(["ffmpeg", "-y", "-v", "error", "-i", str(f), "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "libx264",
                   "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                   "-movflags", "+faststart", str(tmp)], timeout=6 * 3600)
    tmp.replace(out)
    f.unlink(missing_ok=True)
    return out


def _save_levels(d: Path, db: np.ndarray):
    """levels.npy written whole or not at all."""
    import io
    buf = io.BytesIO()
    np.save(buf, np.asarray(db).astype(np.float16))
    atomic.write_bytes(d / "levels.npy", buf.getvalue())


def _db_levels(audio: np.ndarray) -> np.ndarray:
    """How loud the sound is every 20 ms, in dB, measured the same way as edl.levels, a few minutes at a time."""
    step = int(16000 * edl.FRAME)
    n = len(audio) // step
    out = np.zeros(n, dtype=np.float32)
    per = CHUNK * 16000 // step
    for i in range(0, n, per):
        j = min(n, i + per)
        x = audio[i * step: j * step].astype(np.float32).reshape(j - i, step) / 32768.0
        out[i:j] = 20 * np.log10(np.sqrt((x ** 2).mean(axis=1) + 1e-10))
    return out


def _hear(uid: str, pid: str):
    """The transcript: what was said, word by word."""
    p = load(uid, pid)
    d = folder(uid, pid)
    words = atomic.read_json(d / "words.json", None) if p.get("heard_ok") else None
    if not isinstance(words, list):          # (a project picked up after a restart keeps a transcript already paid for)
        _set(uid, pid, status="transcribing", progress=max(0.3, p.get("progress") or 0))
        wav = d / "audio.wav"
        try:
            media.extract_audio(d / p["file"], wav)
            audio = media.load_audio(wav)
        finally:
            wav.unlink(missing_ok=True)
        _save_levels(d, _db_levels(audio))
        n = len(audio)
        # A long video is transcribed a block at a time, each block kept as it is done (jobs.heard_once): a restart
        # carries on from the last finished block instead of paying for the whole transcript again.
        step = jobs.BLOCK * 16000 if n > jobs.PROGRESSIVE_FROM * 16000 else max(1, n)
        last, words = [0.0], []
        from . import cloud_asr
        pin = None          # the language the first block was heard in: every later block is heard in it too
        for a in range(0, max(1, n), step):
            b = min(n, a + step)

            def moved(x, a=a, b=b):
                x = (a + x * (b - a)) / max(1, n)
                if x - last[0] >= 0.03:
                    last[0] = x
                    _set(uid, pid, progress=round(0.35 + 0.6 * x, 3))
            got = jobs.heard_once(d, a, b, audio, moved, lang=pin) if pin else jobs.heard_once(d, a, b, audio, moved)
            if pin is None and got:
                pin = cloud_asr.lang_from_script(got, cloud_asr.heard_language(), p.get("title") or "") or None
            words += [dict(w, s=float(w["s"]) + a / 16000, e=float(w["e"]) + a / 16000) for w in got]
        del audio
        words = [{"w": str(w["w"]), "s": round(float(w["s"]), 2), "e": round(float(w["e"]), 2)} for w in words if str(w.get("w", "")).strip()]
        atomic.write_json(d / "words.json", words)
        _set(uid, pid, heard_ok=True)
        shutil.rmtree(d / "heard", ignore_errors=True)
    from . import brain, cloud_asr
    heard = p.get("heard") if p.get("heard_ok") and p.get("heard") is not None else cloud_asr.heard_language()
    # the language decided by the letters the words are in (Urdu letters are Urdu even when the service said "hi")
    heard = cloud_asr.lang_from_script(words, heard, p.get("title") or "") or heard
    style = brain.caption_style(words, heard, p.get("title") or "")
    _set(uid, pid, progress=0.97, style=style, heard=heard)
    p = dict(p, style=style)
    if not (d / "words_roman.json").is_file():
        _romanize(p, words)              # Urdu or Hindi script: the same words in natural Roman letters, by the AI
    _set(uid, pid, status="ready", progress=1.0, error=None, lang=(heard if heard in cloud_asr.SCRIPT_OF else "") or guess_lang(words) or heard)
    try:
        from . import notices
        notices.add(uid, "editor", "Your video is ready to edit", p.get("title") or "Video editor", f"/app/editor/{pid}")
    except Exception:  # noqa: BLE001
        pass


def guess_lang(words: list) -> str:
    """The language spoken, roughly, from the words: Hindi and Urdu by their letters, English by its common words."""
    text = " ".join(w["w"] for w in words[:3000])
    if not text.strip():
        return ""
    from . import cloud_asr
    sc = cloud_asr.script_of(text)        # the script most of the words are in, not the first one found
    if sc in ("arabic", "devanagari", "gurmukhi"):
        return {"arabic": "ur", "devanagari": "hi", "gurmukhi": "pa"}[sc]
    plain = [re.sub(r"[^a-z']", "", w["w"].lower()) for w in words[:3000]]
    common = sum(1 for w in plain if w in _EN)
    return "en" if common >= 0.12 * max(1, len(plain)) else ""


# ---------------------------------------------------------------- the words
def _read_json(f: Path, default):
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def raw_words(uid: str, pid: str) -> list:
    return _read_json(folder(uid, pid) / "words.json", [])


_ROMANIZING: set = set()


def _romanize(p: dict, words: list = None):
    """Roman captions (Hinglish / Roman Urdu) written by the AI, the way people type them in chats: the same words
    at the same moments, never translated. Urdu script leaves most vowels out, so the letter-by-letter rules in
    roman.py can only guess them ("dkhre"); the AI knows the word. Saved as words_roman.json. Any
    failure simply leaves the rule-based spelling in place."""
    from concurrent.futures import ThreadPoolExecutor

    from . import ai, brain, usage
    d = folder(p["user"], p["id"])
    words = raw_words(p["user"], p["id"]) if words is None else words
    if not words or not any(roman.needs_roman(w["w"]) for w in words) or not ai.ready():
        return
    if credits.out(p["user"]):          # no credits left: the rule-based spelling stays, and nothing is charged
        return
    blocks, cur = [], []
    for w in words:
        if len(cur) >= 250 and (w["s"] - cur[-1]["e"] > 0.4 or cur[-1]["w"][-1:] in ".?!۔।" or len(cur) >= 320):
            blocks.append(cur)
            cur = []
        cur.append(w)
    if cur:
        blocks.append(cur)
    usage.set_context(None, p.get("title") or "", p["id"])
    style = p.get("style")
    if style is None:                    # a project made before styles: worked out now, the same way (no AI call)
        style = brain.caption_style(words, p.get("lang") or "", p.get("title") or "")
    go = ctx.bind(usage.carry(lambda b: brain.fix_caption_words(b, p.get("title") or "", style)))
    try:
        with ThreadPoolExecutor(min(4, len(blocks))) as ex:
            parts = list(ex.map(go, blocks))
    except Exception as e:  # noqa: BLE001 - the rule-based spelling stays
        print(f"Roman captions by the AI failed: {safe.friendly(e, 160)}", flush=True)
        return
    out = [{"w": str(w["w"]), "s": round(float(w["s"]), 2), "e": round(float(w["e"]), 2)}
           for part in parts for w in part if str(w.get("w", "")).strip()]
    if out and d.is_dir():
        atomic.write_json(d / "words_roman.json", out)
        ctx.bump(p["user"])


def script_words(p: dict) -> list:
    """The words in the chosen script, in seconds of the video, before the person's own changes."""
    d = folder(p["user"], p["id"])
    script = p["edit"]["captions"]["script"]
    if script == "original":
        return raw_words(p["user"], p["id"])
    if script == "english":
        en = _read_json(d / "words_en.json", None)
        if en is not None:
            return en
    ai_roman = _read_json(d / "words_roman.json", None)
    if ai_roman is not None:
        return ai_roman
    raw = raw_words(p["user"], p["id"])
    key = (p["user"], p["id"])
    from . import ai
    if key not in _ROMANIZING and any(roman.needs_roman(w["w"]) for w in raw[:400]) and ai.ready() and not credits.out(p["user"]):
        _ROMANIZING.add(key)             # a project made before the AI wrote Roman captions: done once, in the background
        jobs.submit_task("editor.romanize", f"edit:{p['id']}:roman", p["user"], lambda: _romanize(p),
                         folder=str(folder(p["user"], p["id"])), uid=p["user"], pid=p["id"])
    return roman.words(raw)


def _wkey(t) -> str:
    """A word's key in the caption changes: where it starts, in seconds of the video, to 2 decimals."""
    return f"{float(t):.2f}"


def adjusted_words(words: list, cap: dict) -> list:
    """The words with every change the person made: retyped and removed (edits), moved (timing), typed in (added),
    and marked: "br" (a line break), "hl" (keyword colour on or off) and "emoji". In seconds of the video, in time
    order. With none of the finer changes, exactly what it was before they existed."""
    cap = cap or {}
    out = jobs.edited(words, cap.get("edits"))
    timing, brk, hl, em = (cap.get(k) or {} for k in ("timing", "breaks", "highlight", "emoji"))
    added = cap.get("added") or []
    if not (timing or brk or hl or em or added):
        return out
    res = []
    for w in out:
        k, x = _wkey(w["s"]), dict(w)
        if k in timing:
            ds, de = timing[k]
            s = max(0.0, float(w["s"]) + ds)
            x.update(s=round(s, 3), e=round(max(s + 0.05, float(w["e"]) + de), 3))
        if brk.get(k) in BREAKS:
            x["br"] = brk[k]
        if k in hl:
            x["hl"] = bool(hl[k])
        if em.get(k):
            x["emoji"] = em[k]
        res.append(x)
    for a in added:
        x = {"w": a["w"], "s": a["s"], "e": a["e"]}
        for f in ("br", "hl", "emoji"):
            if a.get(f) not in (None, ""):
                x[f] = a[f]
        res.append(x)
    res.sort(key=lambda w: (w["s"], w["e"]))
    return res


def caption_words(p: dict) -> list:
    """The caption words in seconds of the video: the chosen script with the person's changes (adjusted_words)."""
    return adjusted_words(script_words(p), p["edit"]["captions"])


_BAD: dict = {}               # (project, script, when its word files changed) -> the bad words in it, found once


def bad_spans(p: dict) -> list:
    """The bad words of the whole video (studio/profanity.py), as heard and as captioned, before the person's own
    choices, in seconds of the video. Worked out once for each version of the words."""
    d = folder(p["user"], p["id"])
    stamp = []
    for n in ("words.json", "words_roman.json", "words_en.json"):
        try:
            stamp.append((d / n).stat().st_mtime_ns)
        except OSError:
            stamp.append(0)
    key = (p["id"], p["edit"]["captions"].get("script"), tuple(stamp))
    if key not in _BAD:
        if len(_BAD) > 64:
            _BAD.clear()
        _BAD[key] = profanity.find(raw_words(p["user"], p["id"]) + script_words(p))
    return _BAD[key]


def bleep_spans(p: dict) -> list:
    """The words the export silences and beeps, with the person's own choices (a word beeped or never beeped), in
    seconds of the video. [] when "Beep bad words" is off, or a dub is the sound (the original voice is not heard)."""
    cap = p["edit"]["captions"]
    if not cap.get("bleep") or _dub_lang(p):
        return []
    return profanity.overrides(script_words(p), bad_spans(p), cap.get("bleep_words") or {})


def timeline(p: dict) -> edl.Timeline:
    segs = p["edit"]["segments"] or [[0.0, float(p.get("duration") or 0)]]
    return edl.Timeline(segs, p["edit"]["speed"])


def _dub_lang(p: dict):
    a = p["edit"].get("audio") or "original"
    return a[4:] if a.startswith("dub:") else None


def final_words(p: dict) -> list:
    """The caption words on the finished video's own clock: the dub's captions when the dub is the sound, otherwise
    the edited words moved by the cuts and the speed."""
    lang = _dub_lang(p)
    if lang:
        return _read_json(folder(p["user"], p["id"]) / f"dub-{lang}.json", [])
    ws = caption_words(p)
    bad = bleep_spans(p)
    if bad:                                            # a beeped word shows as c***** (studio/profanity.py)
        ws = profanity.caption_words(ws, bad, "mask")
    ws = timeline(p).words(ws)
    off = float(p["edit"]["captions"].get("offset") or 0)
    if off:                                            # every caption earlier or later on the finished video
        ws = [dict(w, s=round(max(0.0, w["s"] + off), 3), e=round(w["e"] + off, 3)) for w in ws if w["e"] + off > 0.02]
    return ws


# ---------------------------------------------------------------- what the page sees
def _urls(pid: str) -> dict:
    return {"video": f"/media/edit/{pid}/source", "thumb": f"/media/edit/{pid}/thumb"}


def _music_file(p):
    d = folder(p["user"], p["id"])
    return d / "music.mp3"


def _assets(p: dict) -> dict:
    """The person's own logo and music, as links the page can show and play (None when there is none)."""
    d = folder(p["user"], p["id"])
    return {k: f"/media/edit/{p['id']}/{k}?v={int(f.stat().st_mtime)}" if f.is_file() else None
            for k, f in (("logo", d / "logo.png"), ("music", _music_file(p)))}


def _dubs_out(p: dict) -> dict:
    segs, speed = p["edit"]["segments"], p["edit"]["speed"]
    out = {}
    for lang, d in (p.get("dubs") or {}).items():
        x = {k: v for k, v in d.items() if k not in ("provider_id", "milli", "hold", "paid_sig")}
        x.update(name=dub.lang_name(lang), stale=dub.is_stale(d, segs, speed), kind=d.get("kind") or "premium",
                 audio=f"/media/edit/{p['id']}/dub-{lang}" if d.get("status") == "ready" else None,
                 live=dub.progress(d), fix=dub.fix_for(d))
        out[lang] = x
    return out


def dub_play(p: dict, lang: str) -> dict:
    """A finished dub, for playing it over its video (the pop-up) and showing what it says. The kept parts and speed
    are the ones the dub was made for (dub-<lang>.say.json), or the edit as it is for a dub made before that file."""
    lang = str(lang or "").strip().lower()
    d = (p.get("dubs") or {}).get(lang)
    if not re.fullmatch(r"[a-z]{2,3}(-[a-z]{2,4})?", lang) or not d:
        raise Refused("No such dub", 404)
    if d.get("status") != "ready":
        raise Refused("This dub is not ready yet.", 409)
    say = dub.said(folder(p["user"], p["id"]), lang)
    segs = say.get("segments") or p["edit"]["segments"] or [[0.0, float(p.get("duration") or 0)]]
    speed = float(say.get("speed") or p["edit"]["speed"] or 1.0)
    rows = [{"s": round(float(r["s"]), 2), "e": round(float(r["e"]), 2), "src": str(r.get("src") or ""), "text": str(r.get("text") or "")}
            for r in say.get("rows") or [] if isinstance(r, dict)]
    w, h = turned_size(p) if p.get("width") else (0, 0)
    return {"lang": lang, "name": dub.lang_name(lang), "kind": d.get("kind") or "premium", "mode": d.get("mode") or "",
            "title": p.get("title") or "", "video": _urls(p["id"])["video"], "audio": f"/media/edit/{p['id']}/dub-{lang}",
            "segments": [[float(a), float(b)] for a, b in segs], "speed": speed, "duration": float(p.get("duration") or 0),
            "width": int(p.get("width") or 0), "height": int(p.get("height") or 0), "turned": [w, h],
            "stale": dub.is_stale(d, p["edit"]["segments"], p["edit"]["speed"]), "lines": rows,
            "words": [{"w": x["w"], "s": x["s"], "e": x["e"]} for x in _read_json(folder(p["user"], p["id"]) / f"dub-{lang}.json", [])
                      if isinstance(x, dict)][:20000]}


def _render_signature(p: dict) -> str:
    """Identify the edit and media inputs the MP4 was made from."""
    folder_path = folder(p["user"], p["id"])
    lang = _dub_lang(p)
    paths = [folder_path / p["file"], *(folder_path / name for name in
             ("words.json", "words_roman.json", "words_en.json", "logo.png")), _music_file(p)]
    if lang:
        paths.extend(folder_path.glob(f"dub-{lang}.*"))
    parts = []
    for path in sorted(paths):
        try:
            st = path.stat()
            parts.append((path.name, st.st_mtime_ns, st.st_size))
        except OSError:
            continue
    state = [p.get(k) for k in ("edit", "webcam", "width", "height")]
    return hashlib.sha256(json.dumps([state, parts], sort_keys=True).encode()).hexdigest()


def _export_out(p: dict) -> dict:
    e = dict(p.get("export") or {})
    e.pop("edit_hold", None)
    e["repeat_rate"] = credits.edit_render_rate(p["user"]) if e.pop("n", 0) else 0
    e["url"] = f"/media/edit/{p['id']}/export" if e.get("status") == "ready" and e.get("file") else None
    signature = e.pop("signature", None)
    e["stale"] = bool(e["url"] and signature and signature != _render_signature(p))
    e["publish_ready"] = bool(e["url"] and signature and not e["stale"])
    return e


def turned_size(p: dict) -> tuple:
    """(width, height) of the picture after it is turned: a quarter turn swaps them."""
    w, h = int(p.get("width") or 0), int(p.get("height") or 0)
    return (h, w) if p["edit"].get("picture", PICTURE).get("rotate") in (90, 270) else (w, h)


def out_size(p: dict) -> tuple:
    """(width, height) of the exported video for the chosen shape, and the crop taken from the (turned) source as
    (x, y, width, height) in its pixels."""
    w, h = turned_size(p)
    even = lambda v: max(2, int(v) // 2 * 2)          # noqa: E731 - video sizes must be even
    aspect = p["edit"]["crop"]["aspect"]
    if aspect == "split" and split_boxes(p):
        return (1080, 1920), (0, 0, w, h)             # the two parts are cut out in render_mp4
    want = ASPECTS.get("9:16" if aspect == "split" else aspect)      # no webcam found: an ordinary 9:16 crop
    if not w or not h:
        return (0, 0), (0, 0, w, h)
    if not want:
        return (even(w), even(h)), (0, 0, w, h)
    tw, th = want
    if w / h > tw / th:                               # the source is wider: the full height, a slice of the width
        ch = even(h)
        cw = even(ch * tw / th)
    else:
        cw = even(w)
        ch = even(cw * th / tw)
    x = int(round((w - cw) * float(p["edit"]["crop"]["x"])))
    y = int(round((h - ch) * float(p["edit"]["crop"]["y"])))
    ow = even(min(tw, 2 * cw))                        # never more than twice the source's own pixels
    oh = even(ow * th / tw)
    return (ow, oh), (x, y, cw, ch)


SPEAKER_WINDOW = 45


def follows_speaker(p: dict) -> bool:
    crop = p["edit"]["crop"]
    return bool(crop.get("follow") and crop["aspect"] == "9:16" and p["width"] > p["height"]
                and not p["edit"].get("picture", PICTURE).get("rotate"))


def speaker_track(p: dict, at: float) -> dict:
    """A bounded source-clock window shared by the crop preview and export."""
    from . import facetrack
    if p["status"] != "ready" or not follows_speaker(p) or not 0 <= at < p["duration"]:
        return {"keys": []}
    part = int(at // SPEAKER_WINDOW)
    a = part * SPEAKER_WINDOW
    b = min(p["duration"], a + SPEAKER_WINDOW)
    d = folder(p["user"], p["id"])
    cache = d / f"speaker-v1-{part}.json"
    with workq.file_lock(f"speaker-{p['id']}-{part}"):
        saved = atomic.read_json(cache, None)
        if isinstance(saved, dict):
            return saved
        if not facetrack.ensure_model():
            return {"keys": []}
        words = [w for w in raw_words(p["user"], p["id"]) if a - 1 <= w["s"] <= b + 1]
        track = facetrack.plan(d / p["file"], a, b, p["width"], p["height"], words)
        out = {"keys": [[round(t + a, 3), x] for t, x in (track or {}).get("keys", [])]}
        if d.is_dir():
            atomic.write_json(cache, out)
        return out


def _speaker_crop(p: dict, segments: list, t0: float, room: int) -> str:
    """Crop on FFmpeg's source clock before timeline trims and speed changes."""
    windows = sorted({i for a, b in segments for i in range(int(a // SPEAKER_WINDOW), math.ceil(b / SPEAKER_WINDOW))})
    keys = {}
    for i in windows:
        start = i * SPEAKER_WINDOW
        track = speaker_track(p, start)["keys"]
        first = track[0][1] if track else p["edit"]["crop"]["x"]
        last = track[-1][1] if track else first
        keys[start] = first
        keys.update(track)
        keys[round(min(p["duration"], start + SPEAKER_WINDOW) - .001, 3)] = last
    pts = [(round(t - t0, 3), round(x * room)) for t, x in sorted(keys.items())]
    if not pts:
        return str(round(p["edit"]["crop"]["x"] * room))

    def interpolate(lo, hi):
        if hi - lo == 1:
            a, x = pts[lo]
            b, y = pts[hi]
            if x == y:
                return str(x)
            return f"{x}+({y-x})*clip((t-({a}))/{max(b-a, .001):.3f},0,1)"
        mid = (lo + hi) // 2
        return f"if(lt(t,{pts[mid][0]}),{interpolate(lo, mid)},{interpolate(mid, hi)})"

    return interpolate(0, len(pts) - 1) if len(pts) > 1 else str(pts[0][1])


def split_boxes(p: dict):
    """The Facecam split's two parts in pixels of the (turned) source, and where the webcam goes:
    {"cam", "game", "top_h", "pos"}; None when the shape is not the split or no webcam was found."""
    if p["edit"]["crop"].get("aspect") != "split":
        return None
    cam = (p.get("webcam") or {}).get("cam")
    game = (p.get("webcam") or {}).get("game")           # only a box marked by hand has the part of the game to show
    w, h = turned_size(p)
    if not cam or not w or not h or w <= h:
        return None
    from . import facecam
    top_h = int(round(1920 * SPLIT_SHARE / 100 / 2)) * 2
    px = facecam.pixels({"cam": cam, "game": game}, w, h, 1080, top_h, 1920 - top_h)
    return {"cam": px["cam"], "game": px["game"], "top_h": top_h, "pos": p["edit"]["crop"].get("pos") or "top"}


def find_webcam(p: dict) -> dict:
    """Look for the streamer's webcam across the video (several stretches, the box most of them agree on), the same
    way the app does for its own clips. {"cam": box} or {} when there is none. Slow (a few seconds): never called
    while the project is locked."""
    from . import facecam, jobs
    d = folder(p["user"], p["id"])
    src = d / p["file"]
    w, h = int(p.get("width") or 0), int(p.get("height") or 0)
    dur = float(p.get("duration") or 0)
    if not (w and h and w > h and dur > 3 and src.is_file()):
        return {}
    f = p.get("from") or {}
    if f.get("clean") and f.get("job"):
        # made from one of the app's clips, cut from the same picture: the webcam already found for that video
        try:
            job = jobs.get(f["job"])
            clip = next((c for c in (job or {}).get("clips", []) if c.get("id") == f.get("clip")), None)
            cam = ((clip or {}).get("facecam") or {}).get("cam") or ((job or {}).get("webcam") or {}).get("cam")
            if cam and (job or {}).get("width") == w and (job or {}).get("height") == h:
                return {"cam": facecam.clean_box(cam)}
        except Exception:  # noqa: BLE001 - looked for in the video itself instead
            pass
    if dur <= 60:            # a short video: one look at many frames (the face is often turned away for a while)
        box = facecam.find(src, 0.0, dur, w, h, samples=48)
        return {"cam": box} if box else {}
    n, boxes = min(4, max(1, int(dur // 45))), []
    for k in range(n):
        a = max(0.0, dur * (k + 0.5) / n - 12)
        box = facecam.find(src, a, min(dur, a + 25), w, h)
        if box:
            boxes.append(box)
        if len(boxes) >= 3:
            break
    box = facecam.together(boxes)
    return {"cam": box} if box else {}


def summary(p: dict) -> dict:
    tl = timeline(p)
    return {"id": p["id"], "title": p["title"], "status": p["status"], "progress": p.get("progress", 0),
            "error": p.get("error"), "created": p.get("created"), "duration": p.get("duration", 0),
            "kept": round(tl.kept, 2), "length": round(tl.dur, 2), "source": {"type": p["source"]["type"]}, "lang": p.get("lang") or "",
            "thumb": _urls(p["id"])["thumb"] if (folder(p["user"], p["id"]) / "thumb.jpg").is_file() else None,
            "dubs": {lang: {k: d.get(k) for k in ("status", "stale", "name", "kind", "live", "error", "fix", "refunded", "audio")}
                     for lang, d in _dubs_out(p).items()},
            "export": {"status": (p.get("export") or {}).get("status", "idle"), "progress": (p.get("export") or {}).get("progress", 0)}}


def status(p: dict) -> dict:
    """The few things the page watches while a project is being prepared, exported or dubbed: small and cheap (no
    words, nothing read but project.json). The page asks for the whole project once something here changes."""
    return {"id": p["id"], "status": p["status"], "progress": p.get("progress", 0), "error": p.get("error"),
            "title": p.get("title"), "duration": p.get("duration", 0), "dubs": _dubs_out(p), "export": _export_out(p),
            "rev": revision(p)}


def revision(p: dict) -> str:
    """A short fingerprint of everything the whole-project answer is made from (the project and its word files), so
    an unchanged project is answered "not modified" without building it again."""
    import hashlib
    d = folder(p["user"], p["id"])
    parts = []
    for name in ("project.json", "words.json", "words_roman.json", "words_en.json", "thumb.jpg", "logo.png", "music.mp3"):
        try:
            st = (d / name).stat()
            parts.append(f"{name}:{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            parts.append(name + ":-")
    for lang in sorted((p.get("dubs") or {})):
        try:
            parts.append(f"dub-{lang}:{(d / f'dub-{lang}.json').stat().st_mtime_ns}")
        except OSError:
            pass
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:20]


def public(p: dict, full: bool = False, words: bool = True) -> dict:
    """What the browser may see: no owner id, no file names on the server. `words=False` leaves the caption words
    out (the page already has them: it fetches them once, then only the rest)."""
    out = {k: v for k, v in p.items() if k not in ("user", "file", "manual_edit_fields")
           and not k.startswith("commercial")}       # (fields left by the old commercial editor are never sent)
    out["source"] = {k: v for k, v in p["source"].items() if v}
    out["dubs"] = _dubs_out(p)
    out["export"] = _export_out(p)
    tl = timeline(p)
    size, _crop = out_size(p)
    sb = split_boxes(p)
    out["split"] = sb                                   # the split's two parts, for the live preview (None: not split)
    out.update(kept=round(tl.kept, 2), length=round(tl.dur, 2), out={"w": size[0], "h": size[1]},
               thumb=_urls(p["id"])["thumb"] if (folder(p["user"], p["id"]) / "thumb.jpg").is_file() else None,
               english_ready=(folder(p["user"], p["id"]) / "words_en.json").is_file(), assets=_assets(p))
    if full:
        ready = p["status"] == "ready"
        if words:
            out["words"] = [{"w": w["w"], "s": w["s"], "e": w["e"]} for w in caption_words(p)] if ready else []
            # the words before the person's caption changes: the page puts the changes on top itself, live
            out["base_words"] = [{"w": w["w"], "s": w["s"], "e": w["e"]} for w in script_words(p)] if ready else []
            # the caption words found to be bad words, by their key (start, 2 decimals): the page marks them, and
            # the person can beep or un-beep any word on top
            try:
                bad = bad_spans(p) if ready else []
                out["bleep_auto"] = [_wkey(w["s"]) for w in script_words(p) if profanity.hits(w, bad)] if bad else []
            except Exception:  # noqa: BLE001 - the editor still opens
                out["bleep_auto"] = []
        out["video"] = _urls(p["id"])["video"] if ready else None
        out["looks_default"] = render.DEFAULT_LOOK
        lang = _dub_lang(p)
        out["dub_words"] = final_words(p) if lang and (p.get("dubs") or {}).get(lang, {}).get("status") == "ready" else None
    return out


# ---------------------------------------------------------------- changing the edit
def _num(v, what) -> float:
    if isinstance(v, bool):
        raise Refused(f"{what} isn't valid.")
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise Refused(f"{what} isn't valid.")
    if not math.isfinite(x):
        raise Refused(f"{what} isn't valid.")
    return x


def clean_segments(v, duration: float) -> list:
    """The kept parts, checked: inside the video, in order, none overlapping (overlaps are joined, a split stays)."""
    if not isinstance(v, list) or len(v) > MAX_SEGMENTS:
        raise Refused("Those cuts aren't valid.")
    parts = []
    for s in v:
        if not isinstance(s, (list, tuple)) or len(s) != 2:
            raise Refused("Those cuts aren't valid.")
        a, b = _num(s[0], "A cut"), _num(s[1], "A cut")
        a, b = max(0.0, a), min(float(duration), b)
        if b - a >= 0.04:
            parts.append([round(a, 3), round(b, 3)])
    parts.sort()
    out = []
    for a, b in parts:
        if out and a < out[-1][1] - 0.001:     # overlapping parts are joined; parts that only touch stay apart (a split)
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    if sum(b - a for a, b in out) < 0.5:
        raise Refused("Keep at least half a second of the video.")
    return out


def _word_text(w) -> str:
    """A caption word as typed: one line, no caption codes, at most 40 characters."""
    return " ".join(re.sub(r"[\x00-\x1f\x7f{}\\<>]+", " ", str(w or "")).split())[:40]


def _keyed(v, what, most=MAX_EDITS) -> list:
    """(key, value) pairs of a caption change keyed by a word's start; refused when it isn't one."""
    if v in (None, ""):
        return []
    if not isinstance(v, dict) or len(v) > most:
        raise Refused(f"Those {what} aren't valid.")
    out = []
    for k, x in v.items():
        t = _num(k, f"Those {what}")
        if t < 0:
            raise Refused(f"Those {what} aren't valid.")
        out.append((f"{t:.2f}", x))
    return out


def _clean_edits(v) -> dict:
    return {k: _word_text(w) for k, w in _keyed(v, "caption changes")}


def _nudge(v) -> float:
    return round(min(MAX_NUDGE, max(-MAX_NUDGE, _num(v, "A word's timing"))), 3)


def _clean_timing(v) -> dict:
    """Words moved earlier or later: [start, end] in seconds (one number moves both). Up to 5 seconds."""
    out = {}
    for k, x in _keyed(v, "timing changes"):
        if isinstance(x, (list, tuple)) and len(x) == 2:
            ds, de = _nudge(x[0]), _nudge(x[1])
        elif isinstance(x, (list, tuple, dict)):
            raise Refused("Those timing changes aren't valid.")
        else:
            ds = de = _nudge(x)
        if ds or de:
            out[k] = [ds, de]
    return out


def _clean_breaks(v) -> dict:
    out = {}
    for k, x in _keyed(v, "line breaks"):
        if x in ("", None):
            continue
        if x not in BREAKS:
            raise Refused("A line break is either \"new\" or \"keep\".")
        out[k] = x
    return out


def _clean_highlight(v) -> dict:
    out = {}
    for k, x in _keyed(v, "highlights"):
        out[k] = _flag(x, "A highlight")
    return out


def _emoji(v) -> str:
    """An emoji to show after a word: up to 8 characters, all of them emoji (or their joiners), never letters."""
    e = str(v or "").strip()
    if not e:
        return ""
    if len(e) > 8 or any(ch.isascii() or not (unicodedata.category(ch) in ("So", "Sk", "Mn", "Me", "Cf")
                                               or 0x1F1E6 <= ord(ch) <= 0x1F1FF) for ch in e):
        raise Refused("Choose an emoji (only emoji, no letters).")
    return e


def _clean_emoji(v) -> dict:
    out = {}
    for k, x in _keyed(v, "emoji", MAX_EMOJI):
        e = _emoji(x)
        if e:
            out[k] = e
    return out


def _clean_added(v, duration: float) -> list:
    """Words the person typed in, each at its own time in seconds of the video."""
    if v in (None, ""):
        return []
    if not isinstance(v, list) or len(v) > MAX_ADDED:
        raise Refused(f"Keep it to {MAX_ADDED} added words or fewer.")
    out, seen = [], set()
    for x in v:
        if not isinstance(x, dict):
            raise Refused("That added word isn't valid.")
        w = _word_text(x.get("w"))
        if not w:
            continue                                      # an added word left empty is simply gone
        aid = str(x.get("id") or "")
        if not _TID.fullmatch(aid) or aid in seen:
            aid = uuid.uuid4().hex[:8]
        seen.add(aid)
        s = _between(x.get("s", 0), "When the word is said", 0, duration, 3)
        e = _between(x.get("e", s + 0.3), "When the word ends", 0, duration, 3)
        e = round(min(float(duration), max(e, s + 0.05)), 3)
        a = {"id": aid, "s": s, "e": e, "w": w}
        if x.get("hl") is not None:
            a["hl"] = _flag(x["hl"], "A highlight")
        if x.get("emoji"):
            a["emoji"] = _emoji(x["emoji"])
        if x.get("br") not in (None, ""):
            if x["br"] not in BREAKS:
                raise Refused("A line break is either \"new\" or \"keep\".")
            a["br"] = x["br"]
        out.append(a)
    return sorted(out, key=lambda a: a["s"])


def _between(v, what, lo, hi, digits=0):
    """A number kept between lo and hi (a slider pushed past its end simply stops there)."""
    x = min(float(hi), max(float(lo), _num(v, what)))
    return int(round(x)) if digits == 0 else round(x, digits)


def _part(v, what) -> dict:
    if not isinstance(v, dict):
        raise Refused(f"{what} aren't valid.")
    return v


def _flag(v, what) -> bool:
    if not isinstance(v, bool):
        raise Refused(f"{what} isn't valid.")
    return v


def clean_picture(v, old: dict) -> dict:
    """Brightness, contrast and colour (-100 to 100, 0 = as filmed), a mirror image, and a turn."""
    c, out = _part(v, "Those picture settings"), {**PICTURE, **(old or {})}
    for k in ("brightness", "contrast", "saturation"):
        if k in c:
            out[k] = _between(c[k], "That picture setting", -100, 100)
    if "flip" in c:
        out["flip"] = _flag(c["flip"], "Flipping")
    if "rotate" in c:
        r = _num(c["rotate"], "That turn")
        if r not in ROTATIONS:
            raise Refused("Turn the video by 90, 180 or 270 degrees.")
        out["rotate"] = int(r)
    return out


def clean_fade(v, old: dict) -> dict:
    """Seconds the picture fades in from black at the start and out to black at the end."""
    c, out = _part(v, "Those fades"), {**FADE, **(old or {})}
    for k in ("in", "out"):
        if k in c:
            out[k] = _between(c[k], "That fade", 0, MAX_FADE, 2)
    return out


def clean_sound(v, old: dict) -> dict:
    """How loud (0 to 200%), cleaned up or not, and fades at the start and the end."""
    c, out = _part(v, "Those sound settings"), {**SOUND, **(old or {})}
    if "volume" in c:
        out["volume"] = _between(c["volume"], "The volume", 0, 200)
    if "clean" in c:
        out["clean"] = _flag(c["clean"], "Cleaning up the sound")
    for k in ("fade_in", "fade_out"):
        if k in c:
            out[k] = _between(c[k], "That fade", 0, MAX_FADE, 2)
    return out


def clean_logo(v, old: dict, have: bool) -> dict:
    c, out = _part(v, "Those logo settings"), {**LOGO, **(old or {})}
    if "on" in c:
        out["on"] = _flag(c["on"], "That logo setting")
    if "corner" in c:
        if c["corner"] not in CORNERS:
            raise Refused("Put the logo in one of the four corners.")
        out["corner"] = c["corner"]
    if "size" in c:
        out["size"] = _between(c["size"], "The logo size", 5, 40)
    if "opacity" in c:
        out["opacity"] = _between(c["opacity"], "How see-through the logo is", 10, 100)
    if out["on"] and not have:
        raise Refused("Add a logo picture first.", 409)
    return out


def clean_music(v, old: dict, have: bool) -> dict:
    c, out = _part(v, "Those music settings"), {**MUSIC, **(old or {})}
    if "on" in c:
        out["on"] = _flag(c["on"], "That music setting")
    if "volume" in c:
        out["volume"] = _between(c["volume"], "The music volume", 0, 100)
    if "duck" in c:
        out["duck"] = _flag(c["duck"], "That music setting")
    if out["on"] and not have:
        raise Refused("Add a music file first.", 409)
    return out                                  # the file's name is only ever set by the upload itself


def _text_line(v) -> str:
    """Text for the video: no control characters (a line break is kept), no caption codes, at most 4 lines."""
    lines = [" ".join(re.sub(r"[\x00-\x1f\x7f{}\\<>]+", " ", x).split()) for x in str(v or "").replace("\r", "").split("\n")]
    return "\n".join(x for x in lines[:4])[:160].strip("\n")


def clean_texts(v, duration: float) -> list:
    """Titles and text shown on the video: each with its words, when it shows (seconds of the video), where its
    middle sits (percent across and down), how big it is (on a frame 1080 wide), its colour, font and style."""
    if not isinstance(v, list) or len(v) > MAX_TEXTS:
        raise Refused(f"Keep it to {MAX_TEXTS} texts or fewer.")
    out, seen = [], set()
    for x in v:
        if not isinstance(x, dict):
            raise Refused("That text isn't valid.")
        text = _text_line(x.get("text"))
        if not text.strip():
            raise Refused("A text needs some words. Delete it if you don't want it.")
        tid = str(x.get("id") or "")
        if not _TID.fullmatch(tid) or tid in seen:
            tid = uuid.uuid4().hex[:8]
        seen.add(tid)
        s = _between(x.get("s", 0), "When the text shows", 0, duration, 2)
        e = _between(x.get("e", s + 3), "When the text ends", 0, duration, 2)
        if e - s < 0.2:
            raise Refused("A text has to show for at least a fifth of a second.")
        color = str(x.get("color") or "#FFFFFF")
        if not _HEX.fullmatch(color):
            raise Refused("That text colour isn't valid.")
        font = x.get("font") or "Poppins ExtraBold"
        if font not in render.FONT_FILES:
            raise Refused("Choose one of the listed fonts.")
        style = x.get("style") or "outline"
        if style not in TEXT_STYLES:
            raise Refused("Choose Outline, Box or Plain for the text.")
        out.append({"id": tid, "text": text, "s": s, "e": e, "x": _between(x.get("x", 50), "The text position", 0, 100, 1),
                    "y": _between(x.get("y", 20), "The text position", 0, 100, 1),
                    "size": _between(x.get("size", 90), "The text size", 24, 300), "color": color.upper(), "font": font,
                    "style": style})
    return out


def _apply(p: dict, body: dict, uid: str):
    edit = body.get("edit") if isinstance(body.get("edit"), dict) else {}
    for k in ("segments", "crop", "speed", "captions", "audio", "picture", "fade", "sound", "texts", "logo", "music"):   # also at the top level
        if k in body and k not in edit:
            edit[k] = body[k]
    if "title" in body:
        t = _title(body["title"])
        if not t:
            raise Refused("Give the project a name.")
        p["title"] = t
    if not edit:
        return
    if p["status"] != "ready":
        raise Refused("This project is not ready yet. Wait until the video has been fetched and transcribed.", 409)
    e = p["edit"]
    if "segments" in edit:
        e["segments"] = clean_segments(edit["segments"], p["duration"])
    if "crop" in edit:
        c = edit["crop"]
        if not isinstance(c, dict):
            raise Refused("That crop isn't valid.")
        crop = dict(e["crop"])
        if "follow" in c:
            crop["follow"] = c["follow"] is True
        if "aspect" in c:
            if c["aspect"] not in ASPECTS:
                raise Refused("Choose Original, 9:16, 1:1, 4:5, 16:9 or Facecam split.")
            crop["aspect"] = c["aspect"]
        if "pos" in c:
            crop["pos"] = "bottom" if c["pos"] == "bottom" else "top"
        for k in ("x", "y"):
            if k in c:
                crop[k] = round(min(1.0, max(0.0, _num(c[k], "The crop position"))), 4)
        e["crop"] = crop
    if "speed" in edit:
        v = round(_num(edit["speed"], "That speed"), 2)
        if v not in SPEEDS:
            raise Refused("Pick one of the listed speeds.")
        e["speed"] = v
    if "captions" in edit:
        c = edit["captions"]
        if not isinstance(c, dict):
            raise Refused("Those caption settings aren't valid.")
        cap = dict(e["captions"])
        if "on" in c:
            if not isinstance(c["on"], bool):
                raise Refused("Those caption settings aren't valid.")
            cap["on"] = c["on"]
        if "script" in c and c["script"] != cap["script"]:
            if c["script"] not in SCRIPTS:
                raise Refused("Choose Roman, As spoken or English.")
            if c["script"] == "english" and not (folder(uid, p["id"]) / "words_en.json").is_file():
                raise Refused("English captions are translated first: choose English in the script menu.", 409)
            if "english" in (c["script"], cap["script"]):
                for k in ("edits", *CAPTION_EXTRA):            # different words at different moments: old changes no longer fit
                    if k != "offset" and k not in c:
                        cap[k] = json.loads(json.dumps(CAPTION_EXTRA.get(k, {})))
            cap["script"] = c["script"]
        if "look" in c:
            if not looks.known(c["look"], uid):
                raise Refused("Choose one of the caption looks.")
            cap["look"] = c["look"]
        if "pos" in c:
            cap["pos"] = round(min(95.0, max(5.0, _num(c["pos"], "The caption position"))), 1)
        if "x" in c:                                   # across the frame, percent from the left (50 is the middle)
            cap["x"] = round(min(95.0, max(5.0, _num(c["x"], "The caption position"))), 1)
        if "size" in c:                                # percent of the look's own size
            cap["size"] = int(round(min(200.0, max(50.0, _num(c["size"], "The caption size")))))
        if "edits" in c:
            cap["edits"] = _clean_edits(c["edits"])
        if "added" in c:
            cap["added"] = _clean_added(c["added"], float(p["duration"]))
        if "timing" in c:
            cap["timing"] = _clean_timing(c["timing"])
        if "breaks" in c:
            cap["breaks"] = _clean_breaks(c["breaks"])
        if "highlight" in c:
            cap["highlight"] = _clean_highlight(c["highlight"])
        if "emoji" in c:
            cap["emoji"] = _clean_emoji(c["emoji"])
        if "offset" in c:
            cap["offset"] = _between(c["offset"], "The caption timing", -MAX_OFFSET, MAX_OFFSET, 2)
        if "bleep" in c:                               # beep bad words in the export
            cap["bleep"] = _flag(c["bleep"], "The beep setting")
        if "bleep_words" in c:                         # single words beeped (true) or never beeped (false)
            try:
                cap["bleep_words"] = profanity.clean_marks(c["bleep_words"], MAX_EDITS)
            except ValueError as ex:
                raise Refused(str(ex))
        e["captions"] = cap
    if "audio" in edit:
        a = str(edit["audio"] or "original")
        if a != "original":
            m = re.fullmatch(r"dub:(.+)", a)
            if not m or ((p.get("dubs") or {}).get(m.group(1)) or {}).get("status") != "ready":
                raise Refused("That dub isn't ready.")
        e["audio"] = a
    d = folder(uid, p["id"])
    if "picture" in edit:
        e["picture"] = clean_picture(edit["picture"], e.get("picture"))
    if "fade" in edit:
        e["fade"] = clean_fade(edit["fade"], e.get("fade"))
    if "sound" in edit:
        e["sound"] = clean_sound(edit["sound"], e.get("sound"))
    if "texts" in edit:
        e["texts"] = clean_texts(edit["texts"], float(p["duration"]))
    if "logo" in edit:
        e["logo"] = clean_logo(edit["logo"], e.get("logo"), (d / "logo.png").is_file())
    if "music" in edit:
        e["music"] = clean_music(edit["music"], e.get("music"), _music_file(p).is_file())


def change(uid: str, pid: str, body: dict) -> dict:
    if not isinstance(body, dict):
        raise Refused("Bad request.")
    crop = ((body.get("edit") or {}).get("crop") if isinstance(body.get("edit"), dict) else None) or body.get("crop")
    if isinstance(crop, dict) and crop.get("aspect") == "split":
        from . import plans
        cur = load(uid, pid)
        was = ((cur or {}).get("edit") or {}).get("crop") or {}
        if was.get("aspect") != "split" and not plans.has(uid, "split"):   # new use only: a project already split stays
            raise Refused(plans.NOT_ON_PLAN.format(name="The Facecam split"), 403)
        if cur and "webcam" not in cur and cur.get("status") == "ready":
            found = find_webcam(cur)                       # looked for once per project, before the lock is taken
            update(uid, pid, lambda x: x.setdefault("webcam", found))
    p = update(uid, pid, lambda project: _apply(project, body, uid))
    if p is None:
        raise Refused("No such project", 404)
    return p


# ---------------------------------------------------------------- the person's logo and music
def _ready(uid: str, pid: str) -> dict:
    p = load(uid, pid)
    if not p:
        raise Refused("No such project", 404)
    if p["status"] != "ready":
        raise Refused("This project is not ready yet.", 409)
    return p


def set_logo(uid: str, pid: str, data: bytes) -> dict:
    """A logo or watermark picture (PNG, JPG or WebP), kept as a PNG no bigger than 1024 pixels, and switched on."""
    from io import BytesIO

    from PIL import Image
    _ready(uid, pid)
    if not data or len(data) > LOGO_MAX_MB * 1024 * 1024:
        raise Refused(f"Choose a picture under {LOGO_MAX_MB} MB.")
    Image.MAX_IMAGE_PIXELS = LOGO_MAX_PIXELS          # Pillow itself refuses anything bigger, whatever opens it
    try:
        im = Image.open(BytesIO(data))
        if im.format not in ("PNG", "JPEG", "WEBP"):
            raise ValueError
        # The size is read from the file's header, before a single pixel is unpacked: a small file that claims to
        # be an enormous picture (a "decompression bomb") is refused here, without filling the memory.
        w, h = im.size
        if w < 8 or h < 8 or w * h > LOGO_MAX_PIXELS:
            raise OverflowError
        im.load()
    except (OverflowError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise Refused("That picture is too small or too big.")
    except Exception:  # noqa: BLE001 - anything that isn't a picture
        raise Refused("That file isn't a picture. Choose a PNG, JPG or WebP file.")
    im = im.convert("RGBA")
    im.thumbnail((1024, 1024))
    d = folder(uid, pid)
    tmp = d / "logo.part.png"
    im.save(tmp, "PNG")
    tmp.replace(d / "logo.png")
    return update(uid, pid, lambda p: p["edit"].update(logo={**p["edit"]["logo"], "on": True}))


def set_music(uid: str, pid: str, src: Path, name: str) -> dict:
    """Background music from a sound file (or a video's sound), kept as an mp3 and switched on."""
    _ready(uid, pid)
    if media.is_playlist(src):                 # a playlist posing as music: ffmpeg would open what it names
        raise Refused("That file has no sound we can read. Choose an MP3, M4A, WAV or OGG file.")
    try:
        info = json.loads(media.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                                     "stream=codec_type:format=duration", "-of", "json", str(src)], timeout=60))
        dur = float(info["format"]["duration"])
        if not info.get("streams"):
            raise ValueError
    except Exception:  # noqa: BLE001
        raise Refused("That file has no sound we can read. Choose an MP3, M4A, WAV or OGG file.")
    if dur < 1 or dur > MUSIC_MAX_MIN * 60:
        raise Refused(f"Choose music between 1 second and {MUSIC_MAX_MIN} minutes long.")
    d = folder(uid, pid)
    tmp = d / "music.part.mp3"
    try:
        media.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vn", "-map", "0:a:0", "-ac", "2", "-ar", "44100",
                   "-c:a", "libmp3lame", "-b:a", "160k", str(tmp)], timeout=600)
    except Exception:  # noqa: BLE001
        tmp.unlink(missing_ok=True)
        raise Refused("That music file couldn't be read. Try an MP3 file.")
    tmp.replace(d / "music.mp3")
    title = _title(Path(name or "music").stem)[:80] or "Music"
    return update(uid, pid, lambda p: p["edit"].update(music={**p["edit"]["music"], "on": True, "name": title}))


def drop_asset(uid: str, pid: str, kind: str) -> dict:
    """The logo or the music taken off the video and deleted."""
    if kind not in ("logo", "music"):
        raise Refused("Bad request.")
    _ready(uid, pid)
    d = folder(uid, pid)
    for name in (("music.mp3",) if kind == "music" else ("logo.png",)):
        (d / name).unlink(missing_ok=True)
    def remove(p):
        p["edit"][kind]["on"] = False
        if kind == "music":
            p["edit"][kind]["name"] = ""
            p["manual_edit_fields"] = sorted(set(p.get("manual_edit_fields", [])) | {"music.on"})
    return update(uid, pid, remove)


# ---------------------------------------------------------------- removing silences
_MEASURING: dict = {}        # (owner, project) -> how far the sound has been measured (0 to 1), or {"error": "..."}


def _background(fn):
    """Measuring a long video's sound runs on its own thread, so the page gets an answer straight away."""
    threading.Thread(target=fn, daemon=True, name="levels").start()


def measure_levels(uid: str, pid: str, p: dict, on_progress=None) -> np.ndarray:
    """How loud the sound is every 20 ms (the same numbers as levels.npy, which projects made before it existed do not
    have), in one pass over the sound, read a few seconds at a time so memory stays small. Saved as levels.npy."""
    d = folder(uid, pid)
    dur = float(p.get("duration") or 0)
    step = int(16000 * edl.FRAME)
    want = int(round(dur / edl.FRAME))
    cmd, flags = media.heavy(["ffmpeg", "-v", "error", "-i", str(d / p["file"]), "-vn", "-map", "0:a:0?", "-ac", "1", "-ar",
                              "16000", "-f", "s16le", "pipe:1"])
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=flags)
    parts, done, rest = [], 0, b""
    with media.guarded(proc, 600 + dur) as g:       # reading the sound is far quicker than playing it
        while True:
            buf = proc.stdout.read(16000 * 2 * 20)            # 20 seconds of sound
            if not buf:
                break
            buf = rest + buf
            n = len(buf) // (2 * step)
            rest = buf[n * 2 * step:]
            if n:
                x = np.frombuffer(buf[: n * 2 * step], dtype=np.int16).astype(np.float32).reshape(n, step) / 32768.0
                parts.append((20 * np.log10(np.sqrt((x ** 2).mean(axis=1) + 1e-10))).astype(np.float32))
                done += n
                if on_progress and want:
                    on_progress(min(0.99, done / want))
        proc.wait(timeout=60)
    if g.timed_out:
        raise RuntimeError("Measuring the sound took too long and was stopped.")
    db = np.concatenate(parts) if parts else np.zeros(0, np.float32)
    db = np.pad(db, (0, max(0, want - len(db))), constant_values=-120.0)[:want] if want else db
    _save_levels(d, db)
    return db


def _levels(uid: str, pid: str, p: dict) -> np.ndarray:
    f = folder(uid, pid) / "levels.npy"
    try:
        return np.load(f).astype(np.float32)
    except (OSError, ValueError):
        pass
    return measure_levels(uid, pid, p)                  # older projects: measured now


def measuring(uid: str, pid: str) -> dict:
    """Is this project's sound being measured for Remove silences? {"measuring", "progress", "error"}."""
    m = _MEASURING.get((uid, pid))
    if isinstance(m, dict):
        return {"measuring": False, "progress": 0.0, "error": m.get("error")}
    if m is None:
        return {"measuring": False, "progress": 1.0 if (folder(uid, pid) / "levels.npy").is_file() else 0.0, "error": None}
    return {"measuring": True, "progress": round(float(m), 3), "error": None}


def _measure_job(uid: str, pid: str):
    key = (uid, pid)
    try:
        p = load(uid, pid)
        if not p:
            _MEASURING.pop(key, None)
            return
        measure_levels(uid, pid, p, lambda x: _MEASURING.__setitem__(key, x))
        _MEASURING.pop(key, None)
    except Exception as e:  # noqa: BLE001
        _MEASURING[key] = {"error": "Measuring the sound didn't work: " + safe.friendly(e, 200)}
    ctx.bump(uid)


def silences(uid: str, pid: str) -> dict:
    """Remove silences, for the web page. The sound's loudness is needed first: a project made before it was kept
    has it measured once in the background, and the answer says so ({"measuring": True, "progress"}) until it is
    ready. Otherwise {"project", "removed"} straight away."""
    p = load(uid, pid)
    if not p:
        raise Refused("No such project", 404)
    if p["status"] != "ready":
        raise Refused("This project is not ready yet.", 409)
    key = (uid, pid)
    if not (folder(uid, pid) / "levels.npy").is_file():
        m = _MEASURING.get(key)
        if isinstance(m, (int, float)):
            return {"measuring": True, "progress": round(float(m), 3)}
        _MEASURING[key] = 0.0                               # a failed try is simply started again
        _background(ctx.bind(lambda: _measure_job(uid, pid)))
        if not (folder(uid, pid) / "levels.npy").is_file():
            m = _MEASURING.get(key)
            if isinstance(m, dict):
                _MEASURING.pop(key, None)
                raise Refused(m["error"], 502)
            return {"measuring": True, "progress": round(float(m or 0), 3)}
    with _once(pid, "silences", "Silences are already being removed. Give it a moment."):
        p, removed = remove_silences(uid, pid)
    return {"project": p, "removed": removed}


def _intersect(a: list, b: list) -> list:
    out, i, j = [], 0, 0
    while i < len(a) and j < len(b):
        lo, hi = max(a[i][0], b[j][0]), min(a[i][1], b[j][1])
        if hi - lo >= 0.04:
            out.append([round(lo, 3), round(hi, 3)])
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return out


def remove_silences(uid: str, pid: str) -> tuple:
    """Long pauses taken out of the whole video (edl.tighten), on top of the person's own cuts. Returns
    (project, seconds removed)."""
    p = load(uid, pid)
    if not p:
        raise Refused("No such project", 404)
    if p["status"] != "ready":
        raise Refused("This project is not ready yet.", 409)
    dur = float(p["duration"])
    keep = edl.tighten(raw_words(uid, pid), dur, edl.quiet_spans(_levels(uid, pid, p)))
    removed = [0.0]

    def fn(p):
        old = p["edit"]["segments"] or [[0.0, dur]]
        new = _intersect(old, keep) or old
        removed[0] = round(sum(b - a for a, b in old) - sum(b - a for a, b in new), 2)
        p["edit"]["segments"] = new
    p = update(uid, pid, fn)
    return p, removed[0]


# ---------------------------------------------------------------- the caption script
def set_script(uid: str, pid: str, script: str) -> dict:
    """Roman and As spoken are free and instant. English is translated by the AI once and kept."""
    if script not in SCRIPTS:
        raise Refused("Choose Roman, As spoken or English.")
    p = load(uid, pid)
    if not p:
        raise Refused("No such project", 404)
    if p["status"] != "ready":
        raise Refused("This project is not ready yet.", 409)
    with _once(pid, "script", "The captions are already being changed. Give it a moment."):
        if script == "english" and not (folder(uid, pid) / "words_en.json").is_file():   # looked at again once it is ours
            _translate(p)
        return change(uid, pid, {"edit": {"captions": {"script": script}}})


def _translate(p: dict):
    """English captions for the whole video, translated a few hundred words at a time (at the same time)."""
    from concurrent.futures import ThreadPoolExecutor

    from . import brain, usage
    words = raw_words(p["user"], p["id"])
    lang = p.get("lang") or ""
    if lang.startswith("en") or not words:
        en = words
    elif credits.out(p["user"]):
        raise Refused(credits.OUT_MSG, 402)
    else:
        blocks, cur = [], []
        for w in words:
            if len(cur) >= 350 and (w["s"] - cur[-1]["e"] > 0.4 or cur[-1]["w"][-1:] in ".?!" or len(cur) >= 450):
                blocks.append(cur)
                cur = []
            cur.append(w)
        if cur:
            blocks.append(cur)
        usage.set_context(None, p.get("title") or "", p["id"])
        go = ctx.bind(usage.carry(lambda b: brain.translate_caption_words(b, lang, p.get("title") or "")))
        try:
            with ThreadPoolExecutor(min(4, len(blocks))) as ex:
                parts = list(ex.map(go, blocks))
        except Exception as e:  # noqa: BLE001
            raise Refused("The English translation didn't work: " + safe.friendly(e, 200), 502)
        en = roman.words([w for part in parts for w in part])
    en = [{"w": str(w["w"]), "s": round(float(w["s"]), 2), "e": round(float(w["e"]), 2)} for w in en]
    atomic.write_json(folder(p["user"], p["id"]) / "words_en.json", en)


# ---------------------------------------------------------------- SRT
def _srt_time(t: float) -> str:
    ms = int(round(max(0.0, t) * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def srt_text(words: list) -> str:
    """Caption cues of up to 7 words or 3.5 seconds each."""
    cues, cur = [], []
    for w in words:
        t = " ".join(re.sub(r"[\x00-\x1f\x7f]+", " ", str(w["w"]) + (" " + str(w["emoji"]) if w.get("emoji") else "")).split())
        if not t:
            continue
        if cur and (w.get("br") == "new" or len(cur) >= 7 or w["e"] - cur[0]["s"] > 3.5 or w["s"] - cur[-1]["e"] > 1.0
                    or cur[-1]["w"][-1:] in ".?!"):
            cues.append(cur)
            cur = []
        cur.append(dict(w, w=t))
    if cur:
        cues.append(cur)
    out = []
    for i, c in enumerate(cues):
        s, e = c[0]["s"], c[-1]["e"]
        if i + 1 < len(cues):
            e = min(e, cues[i + 1][0]["s"])
        e = max(e, s + 0.2)
        out.append(f"{i + 1}\n{_srt_time(s)} --> {_srt_time(e)}\n{' '.join(w['w'] for w in c)}\n")
    return "\n".join(out)


def srt(uid: str, pid: str) -> str:
    p = load(uid, pid)
    if not p:
        raise Refused("No such project", 404)
    if p["status"] != "ready":
        raise Refused("This project is not ready yet.", 409)
    _dub_ok(p)
    text = srt_text(final_words(p))
    atomic.write_text(folder(uid, pid) / "export.srt", text)
    return text


def _dub_ok(p: dict):
    lang = _dub_lang(p)
    if not lang:
        return
    d = (p.get("dubs") or {}).get(lang) or {}
    if d.get("status") != "ready":
        raise Refused("The chosen dub isn't ready. Choose the original sound, or wait for the dub.", 409)
    if dub.is_stale(d, p["edit"]["segments"], p["edit"]["speed"]):
        raise Refused(f"The {dub.lang_name(lang)} dub is out of date: the video was cut or sped up after it was made. "
                      "Dub it again, or choose the original sound.", 409)


# ---------------------------------------------------------------- the export
def _fps(src: Path, maximum: int = 60) -> int:
    try:
        out = media.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=avg_frame_rate,r_frame_rate",
                         "-of", "json", str(src)], timeout=60)
        st = json.loads(out)["streams"][0]
        for k in ("avg_frame_rate", "r_frame_rate"):
            a, _, b = str(st.get(k) or "0/0").partition("/")
            if float(b or 1) > 0 and float(a) > 0:
                return int(min(maximum, max(15, round(float(a) / float(b or 1)))))
    except Exception:  # noqa: BLE001
        pass
    return config.OUT_FPS


def _plan(p: dict, fps: int):
    """The kept parts on whole frames, the first moment used, and the parts counted from it."""
    f = float(fps)
    segs = [[round(round(a * f) / f, 4), round(round(b * f) / f, 4)] for a, b in (p["edit"]["segments"] or [[0, p["duration"]]])]
    segs = [s for s in segs if s[1] > s[0]]
    t0, t1 = segs[0][0], segs[-1][1]
    return segs, t0, t1, [[round(a - t0, 4), round(b - t0, 4)] for a, b in segs]


def edited_audio(p: dict, out: Path):
    """The edited sound (cuts and speed applied) as an mp3: what is sent to be dubbed. The best we have, so the
    speaker's voice is cloned well and the background (music, crowd, ambience) is split off cleanly: the source's
    own channels (stereo stays stereo), its own sample rate (44.1 or 48 kHz), 256 kbit/s stereo or 192 mono, and no
    filtering at all (no loudness change, no noise reduction, never the 16 kHz copy made for speech-to-text)."""
    src = folder(p["user"], p["id"]) / p["file"]
    segs, t0, t1, rel = _plan(p, 100)
    _v, acut = edl.filters({"segments": rel, "speed": p["edit"]["speed"]}, 100)
    ch, rate = _audio_format(src)
    tmp = out.with_name(out.stem + ".part.mp3")
    media.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t0:.3f}", "-t", f"{t1 - t0:.3f}", "-i", str(src), "-vn",
               "-map", "0:a:0", *(["-af", acut] if acut else []), "-ac", str(ch), "-ar", str(rate), "-c:a", "libmp3lame",
               "-b:a", "256k" if ch == 2 else "192k", str(tmp)], timeout=6 * 3600)
    tmp.replace(out)


def _audio_format(src: Path) -> tuple:
    """(channels, sample rate) to keep for the source's sound: 1 or 2 channels (more are mixed down to stereo, which
    is all mp3 holds), 44100 or 48000 Hz (the rate it has; anything else becomes 48000)."""
    try:
        out = media.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=channels,sample_rate",
                         "-of", "json", str(src)], timeout=60)
        st = (json.loads(out).get("streams") or [{}])[0]
        ch, rate = int(st.get("channels") or 2), int(st.get("sample_rate") or 48000)
    except Exception:  # noqa: BLE001
        ch, rate = 2, 48000
    return (1 if ch == 1 else 2), (rate if rate in (44100, 48000) else 48000)


_X264 = ["yuv420p", "-c:v", "libx264", "-crf", "18", "-preset", "veryfast"]


def _encoder(label: str) -> list:
    return _X264 if label == "x264" else render._ENCODERS[label]


def export(uid: str, pid: str) -> dict:
    """Start making the MP4. Returns the project with the export "rendering"."""
    def go(p):                       # checked and marked in one step, holding the project's lock: two clicks, one export
        if p["status"] != "ready":
            raise Refused("This project is not ready yet.", 409)
        if (p.get("export") or {}).get("status") == "rendering":
            raise Refused("This video is already being exported.", 409)
        _dub_ok(p)
        if timeline(p).dur < 0.5:
            raise Refused("There is nothing left to export. Restore some of the video first.")
        try:
            p["export"]["edit_hold"] = credits.reserve_edit_render(uid, pid, p["title"], timeline(p).dur, p["export"].get("n", 0))
        except credits.Insufficient as exc:
            raise Refused(str(exc), 402) from exc
        p["export"].update(status="rendering", progress=0.0, error=None, t=time.time())
    p = update(uid, pid, go)
    if not p:
        raise Refused("No such project", 404)
    try:
        _queue("editor.export", uid, pid, ctx.bind(lambda: _export(uid, pid)), "export")
    except Exception:
        _set_export(uid, pid, status="error", error="The export could not be queued.")
        raise
    return p


def _export(uid: str, pid: str):
    with ctx.as_user(uid):
        try:
            p = load(uid, pid)
            if not p:
                return
            n = int(p["export"].get("n") or 0) + 1
            name = f"export-{n}.mp4"
            signature = _render_signature(p)
            render_mp4(p, folder(uid, pid) / name, lambda x: _set_export(uid, pid, progress=x))
            old = p["export"].get("file")

            def done(x):
                x["export"].pop("stale", None)
                x["export"].pop("edit_hold", None)
                x["export"].update(status="ready", progress=1.0, file=name, error=None, n=n, t=time.time(), signature=signature)
            if update(uid, pid, done) is None:
                return
            if old and old != name:
                (folder(uid, pid) / old).unlink(missing_ok=True)
        except Exception as e:  # noqa: BLE001
            _set_export(uid, pid, status="error", progress=0.0, error="The export failed: " + safe.friendly(e, 300))
        finally:
            _active.discard(pid)


def _export_clip(uid: str, pid: str, export_at, for_library: bool) -> dict:
    """Find or capture the exact finished edit while the project is locked."""
    from . import adult, schedule
    p = load(uid, pid)
    if not p:
        raise Refused("No such project.", 404)
    e = p.get("export") or {}
    if e.get("t") != export_at or not _export_out(p)["publish_ready"]:
        raise Refused("Render the latest edit first.", 409)
    source = p.get("from") or {}
    original = jobs.get(source.get("job")) if source.get("job") else {}
    clip = next((c for c in (original or {}).get("clips", []) if c["id"] == source.get("clip")), {})
    blocked = adult.flagged(clip)
    if blocked and not for_library:
        raise Refused(adult.REFUSED, 409)
    version = {"project": pid, "file": e["file"], "at": export_at}
    jid = next((j["id"] for j in jobs.list_jobs() if j.get("editor_export") == version and j.get("clips")), None)
    job = jobs.get(jid) if jid else None
    if not job:
        try:
            job = schedule.create_from_export(folder(uid, pid) / e["file"], p["title"], version,
                                              clip.get("description") or "", clip.get("hashtags") or [])
        except schedule.Refused as exc:
            raise Refused(str(exc), 409) from exc
    if for_library and (not job.get("editor_library") or (blocked and not adult.flagged(job["clips"][0]))):
        with jobs._lock:
            job.update(editor_library=True, stage="Edited clip")
            if blocked:
                job["clips"][0]["adult"] = dict(clip["adult"])
        jobs.save(job)
    return job


def save_export(uid: str, pid: str, export_at) -> dict:
    """Save this version as a separate clip and reuse it if the action is retried."""
    with _plock(pid), (workq.file_lock("edit-" + pid) if workq.external() else _nothing()):
        job = _export_clip(uid, pid, export_at, for_library=True)
    return {"job": job["id"], "clip": job["clips"][0]["id"]}


def publish_export(uid: str, pid: str, export_at, account_ids: list) -> dict:
    """Give the posting queue a stable copy of this exact MP4, even if the editor later replaces it."""
    from . import accounts, adult, posting
    if not isinstance(account_ids, list) or not 1 <= len(account_ids) <= 20 or any(not isinstance(a, str) for a in account_ids):
        raise Refused("Choose between one and twenty accounts.")
    targets = list(dict.fromkeys(account_ids))
    if any(not accounts.get(a) for a in targets):
        raise Refused("One of the selected accounts is no longer connected.")
    with _plock(pid), (workq.file_lock("edit-" + pid) if workq.external() else _nothing()):
        job = _export_clip(uid, pid, export_at, for_library=False)
        published = job["clips"][0]
        if adult.flagged(published):
            raise Refused(adult.REFUSED, 409)
        made = posting.enqueue(job, published, targets, now=True)
    if not made:
        raise Refused("This edit is already queued or published to the selected accounts.", 409)
    return {"queued": len(made)}


def _set_export(uid, pid, **kw):
    def apply(p):
        if kw.get("status") == "error":
            credits.refund_edit_render(uid, p["export"].pop("edit_hold", None), pid, p["title"])
        p["export"].update(kw)
    update(uid, pid, apply)


def _ass_color(hex6: str) -> str:
    """#RRGGBB as the captions file writes colours (blue, green, red)."""
    h = hex6.lstrip("#").upper()
    return h[4:6] + h[2:4] + h[0:2]


def text_events(p: dict, play_h: float) -> list:
    """The person's titles and text, as caption-file lines on the finished video's clock (they are kept in seconds
    of the video, so they move with the cuts like the captions do). Placed on a frame 1080 wide, like everything."""
    texts = p["edit"].get("texts") or []
    if not texts:
        return []
    tl = timeline(p)
    out = []
    for x in texts:
        a, b = tl.at(float(x["s"])), tl.at(float(x["e"]))
        if b - a < 0.05:
            continue                                   # all of it was cut out
        size = int(x["size"])
        style, col = x.get("style", "outline"), _ass_color(x["color"])
        look = (f"\\bord{max(2, round(size * 0.07))}\\3c&H000000&\\shad0" if style == "outline"
                else f"\\bord{max(6, round(size * 0.22))}\\3c&H000000&\\3a&H40&\\shad0" if style == "box"
                else f"\\bord0\\shad{max(2, round(size * 0.04))}\\4c&H000000&\\4a&H60&")
        text = "\\N".join(render._clean(line) for line in x["text"].split("\n"))
        pos = f"\\an5\\pos({x['x'] / 100 * render.W:.0f},{x['y'] / 100 * play_h:.0f})"
        out.append(f"Dialogue: 5,{render._ts(a)},{render._ts(b)},{'TxtBox' if style == 'box' else 'Txt'},,0,0,0,,"
                   f"{{{pos}\\fn{x['font']}\\fs{size}\\c&H{col}&{look}}}{text}")
    return out


def captions_ass(p: dict, dur: float = None) -> str:
    """The burned-in captions and the person's own text on the finished video's clock, in the chosen look and place
    ("" when there are neither). Placed on a frame 1080 wide and as tall as the export's shape; no heading."""
    cap = p["edit"]["captions"]
    words = final_words(p) if cap.get("on") else []
    (ow, oh), _crop = out_size(p)
    play_h = 1080 * oh / ow if ow else 1920
    texts = text_events(p, play_h)
    if not words and not texts:
        return ""
    dur = timeline(p).dur if dur is None else dur
    st = dict(looks.style(cap.get("look"), p["user"]))          # a copy: the ready-made look itself never changes
    size = int(cap.get("size", 100) or 100)
    if size != 100:
        st["size"] = max(20, round(st["size"] * size / 100))
    x = float(cap.get("x", 50) or 50)
    ass = render.build_ass(words, 0.0, dur, "", cap.get("look"), [], 0, float(cap.get("pos", 78)) / 100 * play_h,
                           st, play_h=play_h, cap_x=None if x == 50 else x / 100 * 1080)
    if not texts:
        return ass                                     # exactly as before the text tool existed
    styles = ("Style: Txt,Poppins ExtraBold,90,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,4,0,5,0,0,0,1\n"
              "Style: TxtBox,Poppins ExtraBold,90,&H00FFFFFF,&H00FFFFFF,&H40000000,&H40000000,0,0,0,0,100,100,0,0,3,20,0,5,0,0,0,1\n")
    ass = ass.replace("\n\n[Events]", "\n" + styles + "\n[Events]", 1)
    return ass.rstrip("\n") + "\n" + "\n".join(texts) + "\n"


def picture_steps(p: dict) -> tuple:
    """The ffmpeg steps for the picture's turn and mirror (before the crop) and its brightness, contrast and colour
    (after the resize, on fewer pixels). Each "" when nothing was changed."""
    pic = p["edit"].get("picture") or PICTURE
    turn = {90: ["transpose=1"], 180: ["hflip", "vflip"], 270: ["transpose=2"]}.get(pic.get("rotate"), [])
    if pic.get("flip"):
        turn.append("hflip")
    b, c, s = (int(pic.get(k) or 0) for k in ("brightness", "contrast", "saturation"))
    eq = (f"eq=brightness={b / 100 * 0.25:.3f}:contrast={1 + c / 100 * 0.5:.3f}:saturation={1 + s / 100:.3f}"
          if b or c or s else "")
    return ",".join(turn), eq


def sound_steps(p: dict, dur: float) -> tuple:
    """(before the music is mixed in, after it): cleaning up, the volume, and the fades at the start and the end."""
    snd = p["edit"].get("sound") or SOUND
    pre, post = [], []
    if snd.get("clean"):           # gentle noise reduction, then speech brought to the loudness the big apps use
        pre += ["highpass=f=70", "afftdn=nr=10:nf=-40", "loudnorm=I=-14:TP=-1.5:LRA=11", "aresample=48000"]
    vol = int(snd.get("volume", 100))
    if vol != 100:
        pre.append(f"volume={vol / 100:.2f}")
        if vol > 100:
            pre.append("alimiter=limit=0.97:level=0")      # louder, but never clipped
    fi, fo = float(snd.get("fade_in") or 0), float(snd.get("fade_out") or 0)
    if fi > 0:
        post.append(f"afade=t=in:st=0:d={min(fi, dur):.2f}")
    if fo > 0:
        post.append(f"afade=t=out:st={max(0.0, dur - fo):.3f}:d={min(fo, dur):.2f}")
    return pre, post


def render_mp4(p: dict, out: Path, on_progress=None):
    """The whole edit in one ffmpeg pass: the kept parts, turned, cropped, coloured, captioned, with the person's
    text and logo, at the chosen speed, with the sound cleaned up, mixed with music and faded as chosen."""
    d = folder(p["user"], p["id"])
    src = d / p["file"]
    e = p["edit"]
    fps = _fps(src)
    segs, t0, t1, rel = _plan(p, fps)
    speed = e["speed"]
    vcut, acut = edl.filters({"segments": rel, "speed": speed}, fps)
    tl = edl.Timeline(segs, speed)
    dur = tl.dur
    (ow, oh), (cx, cy, cw, ch) = out_size(p)
    turn, eq = picture_steps(p)
    sw, sh = turned_size(p)
    tracking = follows_speaker(p)
    early_crop = f",crop={cw}:{ch}:x='{_speaker_crop(p, segs, t0, sw - cw)}':y={cy}" if tracking else ""
    shape = f"crop={cw}:{ch}:{cx}:{cy}," if not tracking and (cw, ch) != (sw, sh) else ""
    sb = split_boxes(p)
    if sb:      # Facecam split: the webcam cut out and enlarged into one part, the game into the other, stacked
        (kx, ky, kw, kh), (gx, gy, gw, gh), top_h = sb["cam"], sb["game"], sb["top_h"]
        bot = 1920 - top_h
        stack = "[pgb][pct]" if sb["pos"] == "bottom" else "[pct][pgb]"
        picture = (f",split=2[pca][pga];[pca]crop={kw}:{kh}:{kx}:{ky},scale=1080:{top_h}:force_original_aspect_ratio=increase:flags=lanczos,"
                   f"crop=1080:{top_h},unsharp=5:5:0.7:5:5:0.0[pct];[pga]crop={gw}:{gh}:{gx}:{gy},"
                   f"scale=1080:{bot}:force_original_aspect_ratio=increase:flags=lanczos,crop=1080:{bot}[pgb];"
                   f"{stack}vstack=inputs=2,setsar=1")
    else:
        picture = f",{shape}scale={ow}:{oh}:flags=lanczos,setsar=1"
    fc = (f"[{media.main_video(src)}]fps={fps}" + early_crop + (f",{vcut}" if vcut else "") + (f",{turn}" if turn else "")
          + picture + (f",{eq}" if eq else ""))
    fade = e.get("fade") or FADE
    vfade = []
    if float(fade.get("in") or 0) > 0:
        vfade.append(f"fade=t=in:st=0:d={min(float(fade['in']), dur):.2f}")
    if float(fade.get("out") or 0) > 0:
        vfade.append(f"fade=t=out:st={max(0.0, dur - float(fade['out'])):.3f}:d={min(float(fade['out']), dur):.2f}")
    lang = _dub_lang(p)
    ass = captions_ass(p, dur)
    logo = e.get("logo") or LOGO
    use_logo = bool(logo.get("on")) and (d / "logo.png").is_file()
    music = e.get("music") or MUSIC
    use_music = bool(music.get("on")) and _music_file(p).is_file() and int(music.get("volume") or 0) > 0
    pre, post = sound_steps(p, dur)
    bleeps = [(tl.at(s["start"]), tl.at(s["end"])) for s in bleep_spans(p)] if not lang else []
    bleeps = [(a, b) for a, b in bleeps if b - a >= 0.02]       # bad words in parts that were cut out are not heard
    render.install_fonts()
    # Made in a short work folder and moved into place: ffmpeg's caption step cannot open long paths on Windows,
    # and a drive letter's colon would break the filter (the same trick as render.render_clip).
    work = render.workdir("pe")
    try:
        inputs = ["-ss", f"{t0:.3f}", "-t", f"{t1 - t0:.3f}", "-i", str(src)]
        n = 1
        voice_in = logo_in = music_in = 0
        if lang:
            inputs += ["-i", str(d / f"dub-{lang}.mp3")]
            voice_in, n = n, n + 1
        if use_logo:
            shutil.copyfile(d / "logo.png", work / "logo.png")
            inputs += ["-i", "logo.png"]
            logo_in, n = n, n + 1
        if use_music:
            inputs += ["-stream_loop", "-1", "-i", str(_music_file(p))]
            music_in, n = n, n + 1
        if use_logo:                                   # the logo in its corner, see-through as chosen, under the captions
            lw = max(2, int(ow * int(logo["size"]) / 100) // 2 * 2)
            m = max(8, round(ow * 0.035))
            x = str(m) if logo["corner"] in ("tl", "bl") else f"main_w-overlay_w-{m}"
            y = str(m) if logo["corner"] in ("tl", "tr") else f"main_h-overlay_h-{m}"
            fc += (f"[base];[{logo_in}:v]scale={lw}:-1:flags=lanczos,format=rgba,"
                   f"colorchannelmixer=aa={int(logo['opacity']) / 100:.2f}[lg];[base][lg]overlay=x={x}:y={y}:format=auto")
        if ass:
            (work / "export.ass").write_text(ass, encoding="utf-8")
            fc += f",ass=export.ass:fontsdir={render.FONTS_REL}"      # the one shared copy of the fonts
        if vfade:
            fc += "," + ",".join(vfade)
        fc += "[v]"
        if bleeps:                                     # bad words: silenced with a soft beep (studio/profanity.py)
            bgraph, extra = profanity.audio_graph(bleeps, dur, "beep", "vb", "vo", work, n, channels=2)
            inputs += extra
        cmd = ["ffmpeg", "-y", "-v", "error", "-nostats", "-progress", "pipe:1", *inputs]
        plain_sound = not (pre or post or use_music or bleeps)
        if plain_sound and lang:                       # exactly as before these sound tools existed
            cmd += ["-filter_complex", fc, "-map", "[v]", "-map", f"{voice_in}:a:0", "-af", "apad", "-t", f"{dur:.3f}"]
        elif plain_sound:
            cmd += ["-filter_complex", fc, "-map", "[v]", "-map", "0:a:0", *(["-af", acut] if acut else [])]
        else:
            voice = f"[{voice_in}:a:0]apad,atrim=0:{dur:.3f}" if lang else "[0:a:0]" + (acut or "anull")
            fc += ";" + ",".join([voice, *pre, "aresample=48000", "aformat=sample_rates=48000:channel_layouts=stereo"])
            if bleeps:                                 # the voice only: the music under it keeps playing
                fc += "[vb];" + bgraph
            if use_music:
                mv = int(music["volume"]) / 100
                fc += (("" if bleeps else "[vo]") + f";[{music_in}:a:0]atrim=0:{dur:.3f},asetpts=PTS-STARTPTS,aresample=48000,"
                       f"aformat=sample_rates=48000:channel_layouts=stereo,volume={mv:.2f}[mu];")
                if music.get("duck"):                  # the music dips under speech by itself
                    fc += ("[vo]asplit=2[vm][vs];[mu][vs]sidechaincompress=threshold=0.025:ratio=8:attack=20:release=400[md];"
                           "[vm][md]amix=inputs=2:duration=first:dropout_transition=0:normalize=0")
                else:
                    fc += "[vo][mu]amix=inputs=2:duration=first:dropout_transition=0:normalize=0"
            elif bleeps:
                fc += ";[vo]anull"
            fc += ("," + ",".join(post) if post else "") + "[a]"
            cmd += ["-filter_complex", fc, "-map", "[v]", "-map", "[a]", "-t", f"{dur:.3f}"]
        if tracking:
            (work / "speaker-filter.txt").write_text(fc, encoding="utf-8")
            i = cmd.index("-filter_complex")
            cmd[i:i + 2] = ["-/filter_complex", "speaker-filter.txt"]
        cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", "-pix_fmt"]
        err, failed = "", []
        for label in render.encoder_order():
            ok, err = _run(cmd + _encoder(label) + ["out.mp4"], work, dur, on_progress)
            if ok:
                render._enc_ok[label] = True
                for f in failed:
                    render._enc_ok[f] = False
                break
            failed.append(label)
        else:
            raise RuntimeError(err or "ffmpeg stopped.")
        shutil.move(str(work / "out.mp4"), str(out))
    finally:
        shutil.rmtree(work, ignore_errors=True)


EXPORT_PER_SEC = max(1.0, float(config.env("SYNOFEX_EXPORT_SECONDS_PER_SECOND", "4") or 4))
EXPORT_BASE = 1800.0          # seconds every export may take on top of that


def _run(cmd: list, work: Path, dur: float, on_progress) -> tuple:
    """Run ffmpeg, reading how far it has got (-progress) to move the progress bar. (worked, error text). It is
    stopped after half an hour plus SYNOFEX_EXPORT_SECONDS_PER_SECOND (4) times the video's length, and on any error
    (a progress update that fails, the thread being stopped), so a stuck export never holds a worker for ever."""
    errf = work / "err.txt"
    last = [0.0, time.time()]
    with errf.open("w", encoding="utf-8", errors="replace") as ef:
        cmd, flags = media.heavy(cmd)
        proc = subprocess.Popen(cmd, cwd=work, stdout=subprocess.PIPE, stderr=ef, text=True, encoding="utf-8",
                                errors="replace", creationflags=flags)
        with media.guarded(proc, EXPORT_BASE + EXPORT_PER_SEC * max(0.0, float(dur or 0))) as g:
            for line in proc.stdout:
                k, _, v = line.strip().partition("=")
                if k in ("out_time_us", "out_time_ms") and on_progress and dur > 0:
                    try:
                        x = min(0.99, max(0.0, int(v) / 1e6 / dur))
                    except ValueError:
                        continue
                    if x - last[0] >= 0.02 and time.time() - last[1] >= 1.0:
                        last[:] = [x, time.time()]
                        on_progress(round(x, 3))
            proc.wait(timeout=120)
    if g.timed_out:
        raise RuntimeError("The export took too long and was stopped.")
    return proc.returncode == 0, errf.read_text(encoding="utf-8", errors="replace")[-1200:]


# ---------------------------------------------------------------- deleting, and picking up after a restart
def delete(uid: str, pid: str):
    p = load(uid, pid)
    if not p:
        raise Refused("No such project", 404)
    with _plock(pid):
        p = load(uid, pid) or p
        if (working(pid) or any(d.get("status") in ("queued", "dubbing") for d in (p.get("dubs") or {}).values())
                or p.get("status") in ("fetching", "transcribing") and _active_somewhere(pid)
                or (p.get("export") or {}).get("status") == "rendering"
                or isinstance(_MEASURING.get((uid, pid)), (int, float)) or any(k[0] == pid for k in list(_doing))):
            raise Refused("This project is still being worked on. Wait for it to finish first.", 409)
        shutil.rmtree(folder(uid, pid), ignore_errors=True)
    ctx.bump(uid)


def _active_somewhere(pid: str) -> bool:
    """Is this project's fetching or transcribing waiting or running (here or with a worker)? A project left
    "fetching" by an old failure with nothing behind it may be deleted."""
    if pid in _active:
        return True
    if workq.external():
        try:
            return workq.is_open(f"edit:{pid}:process")
        except Exception:  # noqa: BLE001
            return True
    return False


def media_file(uid: str, pid: str, name: str):
    """(path, kind) of a project's file the page may open: source, thumb, export or dub-<lang>. None otherwise."""
    p = load(uid, pid)
    if not p:
        return None
    d = folder(uid, pid)
    if name == "source" and p.get("file"):
        f = d / p["file"]
    elif name == "thumb":
        f = d / "thumb.jpg"
    elif name == "logo":
        f = d / "logo.png"
    elif name == "music":
        f = _music_file(p)
    elif name == "export" and (p.get("export") or {}).get("status") == "ready" and p["export"].get("file"):
        f = d / p["export"]["file"]
    else:
        m = _DUB.fullmatch(name or "")
        if not m or ((p.get("dubs") or {}).get(m.group(1)) or {}).get("status") != "ready":
            return None
        f = d / f"dub-{m.group(1)}.mp3"
    if f.parent != d or not f.is_file():
        return None
    return f, p


def start():
    """After a restart: videos that were being fetched or transcribed carry on, an export that was cut short says
    so, and dubs keep waiting for ElevenLabs. With workers in their own processes, what a worker already has
    waiting or in hand is left to it (a restart of the website does not stop it)."""
    open_keys = workq.open_keys() if workq.external() else set()
    for uid, p in list(every_project()):
        try:
            if p.get("status") in ("fetching", "transcribing") and f"edit:{p['id']}:process" not in open_keys:
                begin(uid, p["id"])
            if (p.get("export") or {}).get("status") == "rendering" and f"edit:{p['id']}:export" not in open_keys:
                _set_export(uid, p["id"], status="error", progress=0.0, error="Interrupted by a restart. Export again.")
            dub.resume(uid, p["id"], p, open_keys)
        except Exception as e:  # noqa: BLE001
            print(f"Video editor project not picked up again: {str(e)[:160]}", flush=True)


def lost_task(r: dict):
    """The website's side: a worker stopped several times on a project's work, so it is given up with a message."""
    a = r["data"].get("args") or {}
    uid, pid = a.get("uid"), a.get("pid")
    if not uid or not valid_id(pid):
        return
    msg = "This stopped several times on the server while being made. Try it again."
    key = r["data"].get("key") or ""
    with ctx.as_user(uid):
        if key.endswith(":process"):
            _set(uid, pid, status="error", error=msg, progress=0.0)
        elif key.endswith(":export"):
            _set_export(uid, pid, status="error", progress=0.0, error="The export failed: " + msg)
        elif ":dub:" in key and a.get("lang"):
            dub._fail(uid, pid, a["lang"], msg)


# ---------------------------------------------------------------- what a worker process may run by name
workq.task("editor.process")(lambda uid, pid: _process(uid, pid))
workq.task("editor.export")(lambda uid, pid: _export(uid, pid))
workq.task("editor.romanize")(lambda uid, pid: (lambda p: p and _romanize(p))(load(uid, pid)))
