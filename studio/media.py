"""Getting video in: link download, probing, audio extraction, loudness."""
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import numpy as np
import soundfile as sf

from . import bili, config, processing, reach
from .reach import YouTubeBlocked, is_youtube  # noqa: F401  (used as media.YouTubeBlocked, media.is_youtube)

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# ---------------------------------------------------------------- heavy ffmpeg gives way to the website
# Renders, exports and audio work run at a lower processor priority, so pages keep answering quickly while a long
# video is being made (the work still uses every core that is free). SYNOFEX_FFMPEG_NICE=0 switches this off.
# SYNOFEX_FFMPEG_THREADS caps the threads one ffmpeg may use (0: ffmpeg decides). The default leaves room for the
# recordings and pages: half the cores on a machine with up to 8 (2 of 4), no cap on a bigger one.
NICE = max(0, min(19, int(config.env("SYNOFEX_FFMPEG_NICE", "10") or 0)))
_CORES = os.cpu_count() or 4
FFMPEG_THREADS = max(0, int(config.env("SYNOFEX_FFMPEG_THREADS") or (max(2, _CORES // 2) if _CORES <= 8 else 0)))
_BELOW_NORMAL = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
_nice_cmd: list = []


def heavy(cmd: list) -> tuple:
    """(command, creationflags) for a heavy ffmpeg run: lower priority, and the thread cap when one is set.
    Anything that is not ffmpeg is returned unchanged."""
    cmd = [str(x) for x in cmd]
    if not cmd or Path(cmd[0]).stem.lower() != "ffmpeg":
        return cmd, NO_WINDOW
    if FFMPEG_THREADS and len(cmd) > 2 and "-threads" not in cmd:
        cmd = cmd[:-1] + ["-threads", str(FFMPEG_THREADS), cmd[-1]]      # just before the output: the encoder's threads
    if not NICE:
        return cmd, NO_WINDOW
    if os.name == "nt":
        return cmd, NO_WINDOW | _BELOW_NORMAL
    if not _nice_cmd:
        import shutil
        _nice_cmd.append(shutil.which("nice") or "")
    return ([_nice_cmd[0], "-n", str(NICE)] + cmd if _nice_cmd[0] else cmd), NO_WINDOW

# ---------------------------------------------------------------- when YouTube refuses this server
# YouTube sometimes refuses a server's downloads altogether ("sign in to confirm you're not a bot"). It is a
# refusal of the server's address, not of one video. studio/reach.py then sends YouTube requests through the
# proxies the owner saved, one after another, and rests a route that was refused. Only when every route is
# refused are YouTube links turned away at once, with a clear message, instead of each one waiting to fail.
# With WARP proxy containers in the list, a link is not turned away: they are brought back with new
# addresses first (reach.revive), the way the owner would by saving the proxy list again.
YT_BLOCKED = reach.BLOCKED


def youtube_paused() -> bool:
    if reach.blocked():
        reach.revive_in_background()     # back with new addresses for the next check
        return True
    return False


def check_youtube(url: str):
    """Raise YouTubeBlocked straight away if YouTube is refusing every route this server has right now and there
    is no WARP proxy to bring back (with one, the download itself brings it back and tries again)."""
    if is_youtube(url) and reach.blocked() and not reach.can_revive():
        raise YouTubeBlocked(YT_BLOCKED)


NOT_MEDIA = "That file isn't a video or sound file we can read."


def is_playlist(path) -> bool:
    """Is this file a playlist (HLS "#EXTM3U" or ffmpeg's "ffconcat") pretending to be a video? ffmpeg reads such a
    file by opening every address or file named inside it, so an upload like that could make the server fetch
    addresses on its own network, or put files from its own disk into a clip. Files people send are checked with
    this before ffmpeg or ffprobe ever opens them."""
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
    except OSError:
        return False
    head = head.lstrip(b"\xef\xbb\xbf").lstrip(b"\x00").lstrip()
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):            # the same words written as UTF-16
        head = head[2:].replace(b"\x00", b"").lstrip()
    return head[:7].upper() == b"#EXTM3U" or head[:8].lower() == b"ffconcat"


def refuse_playlist(path):
    """Raise ValueError (with words for the person) when `path` is a playlist, not media."""
    if is_playlist(path):
        raise ValueError(NOT_MEDIA)


def site_allowed(url: str) -> bool:
    """Links are fetched by the server, so only known video sites are accepted (never arbitrary addresses)."""
    from urllib.parse import urlparse
    try:
        u = urlparse(url.strip())
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    return u.scheme in ("http", "https") and any(host == s or host.endswith("." + s) for s in config.ALLOWED_SITES)


def expand_link(url: str) -> str:
    """A link in the form it is saved and fetched in. Today that only changes Bilibili links: a b23.tv short link is
    opened to the Bilibili page it leads to (anything that leads elsewhere is refused with ValueError), and the rest
    lose their tracking parts. Every other link comes back unchanged."""
    url = str(url or "").strip()
    return bili.expand(url) if bili.is_bilibili(url) else url


def source_key(source):
    """Match uploads by bytes and links by the identity of the video."""
    if source.get("type") == "file":
        return source.get("digest", "")
    if source.get("type") != "url":
        return ""
    from .profiles import yt_video_id

    url = source["url"]
    video = yt_video_id(url)
    if video:
        return "youtube:" + video
    if bili.is_bilibili(url):
        return bili.canonical(url)
    parsed = urlsplit(url)
    host = (parsed.hostname or "").removeprefix("www.").removeprefix("m.")
    path = parsed.path.rstrip("/")
    if host == "twitch.tv" or host.endswith(".twitch.tv"):
        from yt_dlp.extractor.twitch import TwitchClipsIE, TwitchVodIE

        for extractor in (TwitchClipsIE, TwitchVodIE):
            if extractor.suitable(url):
                return extractor.ie_key() + ":" + extractor._match_id(url)
    if host == "kick.com":
        from yt_dlp.extractor.kick import KickClipIE, KickVODIE

        for extractor in (KickClipIE, KickVODIE):
            if extractor.suitable(url):
                return extractor.ie_key() + ":" + extractor._match_id(url)
    return host + path + ("?" + parsed.query if parsed.query else "")


def file_digest(paths):
    digest = hashlib.sha256()
    for path in paths:
        with path.open("rb") as f:
            while chunk := f.read(4 * 1024 * 1024):
                processing.check()
                digest.update(chunk)
    return "file:" + digest.hexdigest()


def run(cmd, cwd=None, timeout=3600):
    """Run ffmpeg or ffprobe and return what it printed. It is stopped (killed) after `timeout` seconds, and on any
    error in between, so a stuck one can never hold a worker for ever."""
    name = cmd[0]
    cmd, flags = heavy(cmd)
    try:
        p = processing.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", creationflags=flags, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{Path(str(name)).name} took too long and was stopped.")
    if p.returncode != 0:
        raise RuntimeError(f"{Path(str(name)).name} failed: {p.stderr[-1500:]}")
    return p.stdout


def kill(proc):
    """Stop a program we started, for good. Never raises."""
    try:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
    except Exception:  # noqa: BLE001
        pass


class guarded:
    """For a program started with Popen whose output is read as it runs: it is killed after `seconds` (a watchdog
    thread), and when the block ends early on an error. `timed_out` says whether the watchdog stopped it.

        with media.guarded(proc, 600) as g:
            for line in proc.stdout: ...
        if g.timed_out: raise ..."""

    def __init__(self, proc, seconds: float):
        import threading
        self.proc, self.timed_out = proc, False
        self._seconds = max(1.0, float(seconds))
        self._finished = threading.Event()
        self._stop = processing.current()
        self._t = threading.Thread(target=self._watch, daemon=True)

    def _watch(self):
        import time
        deadline = time.monotonic() + self._seconds
        while True:
            left = deadline - time.monotonic()
            if self._finished.wait(min(left, 0.25) if self._stop else left):
                return
            self.timed_out = time.monotonic() >= deadline
            if self.timed_out or (self._stop and self._stop.is_set()):
                kill(self.proc)
                return

    def __enter__(self):
        self._t.start()
        return self

    def __exit__(self, *exc):
        self._finished.set()
        if exc[0] is not None:
            kill(self.proc)
        elif self._stop:
            self._stop.check()
        return False


# ---------------------------------------------------------------- limits on what a link may download
# A download stops once it takes longer than SYNOFEX_DOWNLOAD_MAX_MIN minutes, or once the file is bigger than a video
# of the allowed length could reasonably be (SYNOFEX_DOWNLOAD_MB_PER_MIN for video, a tenth of that for sound only).
DOWNLOAD_MAX_MIN = max(1.0, float(config.env("SYNOFEX_DOWNLOAD_MAX_MIN", "120") or 120))
MB_PER_MIN = max(5.0, float(config.env("SYNOFEX_DOWNLOAD_MB_PER_MIN", "90") or 90))


class TooBig(RuntimeError):
    pass


class TooSlow(RuntimeError):
    pass


def _cap_bytes(max_minutes, audio_only=False) -> int:
    mins = float(max_minutes) if max_minutes else config.MAX_VIDEO_HOURS * 60
    per = MB_PER_MIN / 10 if audio_only else MB_PER_MIN
    return int((max(1.0, mins) * per + 50) * 1024 * 1024)


def _guard(max_minutes, audio_only=False, stop=None, on_progress=None):
    """(yt-dlp options, progress hook) that stop a download that is too big, too slow, or no longer wanted."""
    import time
    cap, t0, limit = _cap_bytes(max_minutes, audio_only), time.time(), DOWNLOAD_MAX_MIN * 60
    checkpoint = processing.carry(lambda: None)

    def hook(d):
        checkpoint()
        if stop is not None and stop.is_set():
            raise RuntimeError("The download was stopped.")
        if time.time() - t0 > limit:
            raise TooSlow(f"The download took longer than {DOWNLOAD_MAX_MIN:g} minutes, so it was stopped. Try again later.")
        if (d.get("downloaded_bytes") or 0) > cap or (d.get("total_bytes") or 0) > cap:
            raise TooBig("That video file is much bigger than its length allows, so it was not downloaded.")
        if on_progress:
            on_progress(d)
    return {"max_filesize": cap, "progress_hooks": [hook]}, hook


class _Quiet:
    def debug(self, m): pass
    def info(self, m): pass
    def warning(self, m): pass
    def error(self, m): pass


# Only yt-dlp's readers made for real video sites. Its "generic" reader takes any web page, follows redirects to any
# address and opens whatever it finds there, so a link on an allowed site that redirects elsewhere (or a page that
# names an address on this server's own network) could make the server fetch it.
NO_GENERIC = {"allowed_extractors": ["default", "-generic"]}


def _ydl(opts, route=""):
    """yt-dlp, set up our way. `route` is a proxy address from studio/reach.py, or "" to go straight out."""
    processing.check()
    import yt_dlp
    processing.watch_download_processes()
    if route:
        opts = {**opts, "proxy": route}
    # a channel or playlist link is answered as "a list" straight away, never walked video by video
    ydl = yt_dlp.YoutubeDL({"noplaylist": True, **NO_GENERIC, "quiet": True, "no_warnings": True, "logger": _Quiet(),
                            "extract_flat": "in_playlist", "playlistend": 1, "socket_timeout": 20,
                            "concurrent_fragment_downloads": 4, **opts})
    return bili.add_cookie(ydl)          # the owner's Bilibili cookie, if any: sent to bilibili.com only


def _video_format(height):
    return f"bv*[height<={height}][vcodec^=avc1]+ba[ext=m4a]/bv*[height<={height}]+ba/b[height<={height}]/b"


def _biggest(job_dir: Path, stem: str) -> Path:
    files = sorted((p for p in job_dir.glob(stem + ".*") if p.suffix not in (".part", ".ytdl")),
                   key=lambda p: p.stat().st_size, reverse=True)
    if not files:
        raise RuntimeError("Download finished but no file was produced.")
    return files[0]


_NEWEST: dict = {}           # channel link -> (time looked, newest video link), so the list is read once an hour


def newest_video(channel: str) -> str:
    """The link of the newest finished wide video on a streamer's channel (a past live stream first, then an upload),
    or "" when none can be found. Only the list is read, nothing is downloaded. Shorts and live streams are skipped."""
    import time
    url = str(channel or "").strip().rstrip("/")
    if not url or not site_allowed(url):
        return ""
    hit = _NEWEST.get(url)
    if hit and time.time() - hit[0] < 3600:
        return hit[1]
    low = url.lower()
    if bili.is_bilibili(url):
        try:
            page = bili.videos_page(bili.expand(url))     # the channel's video list (a live room: its owner's)
        except Exception:  # noqa: BLE001 - Bilibili did not answer: nothing found this time
            page = ""
        pages = [page] if page else []
    elif "youtube.com" in low or "youtu.be" in low:
        pages = [url] if re.search(r"/(videos|streams)$", low) else [url + "/streams", url + "/videos"]
    elif "twitch.tv" in low:
        pages = [url + "/videos?filter=archives", url + "/videos"]
    else:
        pages = [url + "/videos"]
    found = ""
    for page in pages:
        def go(route, page=page):
            with _ydl({"playlistend": 6}, route) as ydl:
                return ydl.extract_info(page, download=False)
        try:
            got = reach.run(page, go) or {}
        except Exception:  # noqa: BLE001 - a page that can't be read: try the next one
            continue
        for e in got.get("entries") or []:
            if not e or e.get("live_status") in ("is_live", "is_upcoming"):
                continue
            link = e.get("webpage_url") or e.get("url") or ""
            if link and "/shorts/" not in link and site_allowed(link) and (not bili.is_bilibili(link) or "/video/" in link):
                found = link
                if e.get("duration") and link not in _PREVIEWS:   # what the look-up would say, already known
                    _PREVIEWS[link] = {"title": e.get("title") or "", "uploader": "", "duration": float(e["duration"]),
                                       "is_live": False, "thumb": ""}
                break
        if found:
            break
    _NEWEST[url] = (time.time(), found)
    return found


def info(url: str) -> dict:
    """Title, channel and length, without downloading anything."""
    url = expand_link(url)

    def go(route):
        with _ydl({}, route) as ydl:
            return ydl.extract_info(url, download=False)

    i = reach.run(url, go)
    return {"title": i.get("title") or "", "uploader": i.get("uploader") or i.get("channel") or "",
            "duration": float(i.get("duration") or 0), "is_live": bool(i.get("is_live")),
            "thumbnail": i.get("thumbnail") or "", "kind": i.get("_type") or "video"}


def _base_lang(code) -> str:
    return str(code or "").lower().replace("_", "-").split("-")[0]


def original_audio_language(i: dict) -> str:
    """The language of the audio track YouTube marks as the original, on a video that also has dubbed audio
    (YouTube's auto-dubbing adds one track per language). "" when the video has no such mark."""
    for f in i.get("formats") or []:
        if f.get("language") and f.get("acodec") not in (None, "none") and (
                (f.get("language_preference") or 0) >= 10 or "original" in str(f.get("format_note") or "").lower()):
            return str(f["language"])
    return ""


def transcript_key(i: dict):
    """Which of YouTube's automatic transcripts holds what was really said, or None.

    A video with dubbed audio has a "-orig" transcript for every dubbed language as well (seen: 21 of them, Arabic
    first, on an English talk). So the language of the original audio track decides; else, when there are several,
    the video's own language; and when that cannot tell them apart either, none is used, so the speech service
    writes the transcript instead of a wrong language being clipped and captioned."""
    auto = i.get("automatic_captions") or {}
    origs = [k for k in auto if k.endswith("-orig")]

    def matching(lang):
        return next((k for k in origs if _base_lang(k[:-len("-orig")]) == _base_lang(lang)), None) if lang else None
    original = original_audio_language(i)
    if original:
        return matching(original) or (original if not origs and original in auto else None)
    if len(origs) == 1:
        return origs[0]
    if origs:
        return matching(i.get("language"))
    return i["language"] if i.get("language") in auto else None


def youtube_words(url: str):
    """YouTube's own transcript of a video, word by word: ([{'w', 's', 'e'}, ...], language), or None if the video
    has none. Only the transcript in the language that was spoken is used, never a translation or a dubbed track's
    (transcript_key)."""
    if not is_youtube(url):
        return None
    import json
    def go(route):
        with _ydl({}, route) as ydl:
            i = ydl.extract_info(url, download=False)
            auto = i.get("automatic_captions") or {}
            key = transcript_key(i)
            track = next((f for f in auto.get(key) or [] if f.get("ext") == "json3" and f.get("url")), None) if key else None
            if not track:
                return None
            return ydl.urlopen(track["url"]).read(40_000_000), key

    got = reach.run(url, go, busy_next=True)     # "too many requests" on one address: the next one is tried
    if not got:
        return None
    raw, key = got
    return _caption_words(json.loads(raw)), key.replace("-orig", "")


def youtube_english_words(url: str):
    """YouTube's English captions of a video spoken in another language: ones a person wrote if there are any,
    otherwise YouTube's own translation of its transcript. Word list like youtube_words, or None."""
    if not is_youtube(url):
        return None
    import json
    def go(route):
        with _ydl({}, route) as ydl:
            i = ydl.extract_info(url, download=False)
            tracks = []
            for group in (i.get("subtitles") or {}, i.get("automatic_captions") or {}):
                for k in ("en", "en-US", "en-GB"):
                    tracks.append(next((f for f in group.get(k) or [] if f.get("ext") == "json3" and f.get("url")), None))
            track = next((t for t in tracks if t), None)
            return ydl.urlopen(track["url"]).read(40_000_000) if track else None

    raw = reach.run(url, go)
    if not raw:
        return None
    words = _caption_words(json.loads(raw))
    return words or None


def _caption_words(data: dict) -> list:
    out, note = [], False                 # note: inside a sound note that runs over several words, like [चीखने की आवाज़]
    for ev in data.get("events") or []:
        segs = [x for x in ev.get("segs") or [] if (x.get("utf8") or "").strip()]
        if not segs:
            continue
        t0, dur = float(ev.get("tStartMs") or 0), float(ev.get("dDurationMs") or 0)
        timed = len(segs) > 1 or "tOffsetMs" in segs[0]
        for x in segs:
            parts = x["utf8"].split()
            for n, w in enumerate(parts):
                if re.fullmatch(r"[\[(].*[\])]", w) or w in ("[", "]", "__"):
                    note = False
                    continue                      # [Music], [Applause], and words YouTube blanked out
                if w.startswith("[") or note:     # a note of several words: all of it goes, up to its closing bracket
                    note = not w.endswith("]")
                    continue
                # a line with no word timings: its words are spread evenly over the time the line was on screen
                at = t0 + float(x.get("tOffsetMs") or 0) if timed else t0 + dur * n / max(1, len(parts))
                out.append({"w": w, "s": round(at / 1000, 2)})
    out.sort(key=lambda w: w["s"])
    for n, w in enumerate(out):
        nxt = out[n + 1]["s"] if n + 1 < len(out) else w["s"] + 0.4
        w["e"] = round(max(w["s"] + 0.08, min(nxt, w["s"] + 0.6)), 2)
    return out


_PREVIEWS: dict = {}


def preview(url: str) -> dict:
    """What the user will get from a link, checked before any work starts. The thumbnail comes back inline
    (the page may only load images from this site). Cached, so retyping a link costs nothing."""
    url = url.strip()
    if url in _PREVIEWS:
        return _PREVIEWS[url]
    asked, url = url, expand_link(url)             # a Bilibili short link: the page it leads to
    if url in _PREVIEWS:
        return _PREVIEWS[url]
    i = info(url)
    if i["kind"] != "video" or not i["title"]:
        raise ValueError("That link is a channel or playlist, not a single video.")
    thumb = ""
    t = i.get("thumbnail") or ""
    if t.startswith("http://") and bili.is_bilibili(url):
        t = "https://" + t[7:]                     # Bilibili names its pictures with http://; they are on https too
    if bili.is_bilibili(url) and re.match(r"^https://i\d\.hdslb\.com/bfs/[\w/.\-]+$", t):
        t += "@480w_270h_1c.jpg"                   # Bilibili's own resizer: full covers are often over the size limit
    if t.startswith("https://"):
        import base64
        import urllib.request
        try:
            req = urllib.request.Request(t, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=6) as r:
                ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip()
                data = r.read(600_000 + 1)
            if ctype in ("image/jpeg", "image/png", "image/webp") and len(data) <= 600_000:
                thumb = f"data:{ctype};base64," + base64.b64encode(data).decode()
        except Exception:
            thumb = ""
    out = {"title": i["title"][:200], "uploader": i["uploader"][:120], "duration": i["duration"],
           "is_live": i["is_live"], "thumb": thumb}
    if len(_PREVIEWS) > 300:
        _PREVIEWS.pop(next(iter(_PREVIEWS)))
    _PREVIEWS[url] = out
    if asked != url:
        _PREVIEWS[asked] = out
    return out


def save_thumb(job_dir: Path, url: str = "", video: Path = None) -> bool:
    """A small picture for the video list: the link's own thumbnail, or a frame from an uploaded file."""
    import base64
    out = Path(job_dir) / "clips" / "thumb.jpg"
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        if url:
            p = _PREVIEWS.get(url.strip()) or preview(url)
            if not p.get("thumb"):
                return False
            out.write_bytes(base64.b64decode(p["thumb"].split(",", 1)[1]))
            return True
        if video:
            d = probe(video).get("duration") or 0
            run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{min(3.0, d / 3):.2f}", "-i", str(video),
                 "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "4", str(out)])
            return out.is_file()
    except Exception:
        return False
    return False


def _too_big_or_missing(folder: Path, stem: str, max_minutes, audio_only=False) -> Path:
    try:
        return _biggest(folder, stem)
    except RuntimeError:     # yt-dlp skips a file over max_filesize without an error: say why there is no file
        raise TooBig("That video file is much bigger than its length allows, so it was not downloaded.")


def download_audio(url: str, job_dir: Path, on_progress=None, max_minutes=None, stop=None) -> Path:
    """Audio only: a few seconds even for long videos, and all the AI needs to pick clips."""
    url = expand_link(url)
    def progress(d):
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        if on_progress and d.get("status") == "downloading" and total:
            on_progress(d.get("downloaded_bytes", 0) / total)

    opts, _hook = _guard(max_minutes, audio_only=True, stop=stop, on_progress=progress)

    def go(route):
        with _ydl({"format": "ba[ext=m4a]/ba/worst", "outtmpl": str(job_dir / "audio_src.%(ext)s"), **opts}, route) as ydl:
            ydl.download([url])

    reach.run(url, go)
    return _too_big_or_missing(job_dir, "audio_src", max_minutes, True)


def download(url: str, job_dir: Path, height=720, max_minutes=None, stop=None) -> Path:
    """The whole video. Used for shorter videos, where this is quicker than fetching pieces. `max_minutes`: the
    longest the video may be (its size is capped to match); `stop`: an Event that stops the download when set."""
    url = expand_link(url)
    opts, _hook = _guard(max_minutes, stop=stop)

    def go(route):
        with _ydl({"format": _video_format(height), "merge_output_format": "mp4",
                   "outtmpl": str(job_dir / "source.%(ext)s"), **opts}, route) as ydl:
            ydl.download([url])

    reach.run(url, go)
    return _too_big_or_missing(job_dir, "source", max_minutes)


def download_section(url: str, out_dir: Path, stem: str, start: float, end: float, height=720, max_minutes=None) -> Path:
    """Just one stretch of the video. The cut lands on a keyframe, so find_offset() pins the true start."""
    url = expand_link(url)
    from yt_dlp.utils import download_range_func
    out_dir.mkdir(parents=True, exist_ok=True)
    opts, _hook = _guard(max_minutes or (end - start) / 60 + 1)
    opts.pop("max_filesize", None)          # the whole video's size is what yt-dlp knows; the piece is far smaller

    def go(route):
        with _ydl({"format": _video_format(height), "merge_output_format": "mp4",
                   "outtmpl": str(out_dir / (stem + ".%(ext)s")),
                   "download_ranges": download_range_func(None, [(max(0.0, start), end)]), **opts}, route) as ydl:
            ydl.download([url])

    reach.run(url, go)
    return _biggest(out_dir, stem)


def find_offset(full: np.ndarray, part: np.ndarray, expected: float, search=20.0) -> float:
    """Where in the full audio (seconds) a downloaded piece really begins, by matching the sound itself."""
    n = min(len(part), 30 * 16000)
    a0 = max(0, int((expected - search) * 16000))
    hay = full[a0: int((expected + search) * 16000) + n].astype(np.float32)
    needle = part[:n].astype(np.float32)
    if n < 16000 or len(hay) < n or float(np.abs(needle).mean()) < 20:
        return expected  # too short or silent to match: trust the requested time
    size = 1 << (len(hay) + n).bit_length()
    corr = np.fft.irfft(np.fft.rfft(hay, size) * np.conj(np.fft.rfft(needle, size)), size)[: len(hay) - n + 1]
    return (a0 + int(np.argmax(corr))) / 16000


_main_video: dict = {}


def _remember(key: str, idx):
    """Keep at most 2000 files' answers (the oldest go first)."""
    _main_video.pop(key, None)
    _main_video[key] = idx
    while len(_main_video) > 2000:
        try:
            _main_video.pop(next(iter(_main_video)))
        except (StopIteration, KeyError, RuntimeError):
            break


def main_video(path) -> str:
    """The ffmpeg input label of a file's real picture stream ("0:0", "0:1"...), skipping any cover image."""
    key = str(path)
    if key not in _main_video:
        try:
            probe(Path(path))
        except Exception:  # noqa: BLE001 - unreadable: let ffmpeg pick, as it always did
            _remember(key, None)
    idx = _main_video.get(key)
    return f"0:{idx}" if idx is not None else "0:v"


def probe(path: Path, need_audio: bool = True) -> dict:
    """Width, height and length of a video. `need_audio`: refuse a file without sound (there is nothing to hear in
    it for clipping; a finished video posted as it is may be silent)."""
    if is_playlist(path):                 # never let ffprobe follow the addresses inside a playlist
        raise RuntimeError(NOT_MEDIA)
    out = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)], timeout=120)
    data = json.loads(out)
    fmt = str((data.get("format") or {}).get("format_name") or "")
    if any(x in fmt.split(",") for x in ("hls", "applehttp", "concat")):
        raise RuntimeError(NOT_MEDIA)
    # The picture itself, not a cover image: phone and editing apps (Photos "Trim", Clipchamp, CapCut) often save a
    # thumbnail as an extra "video" stream, sometimes first in the file and with an odd or missing size.
    videos = [s for s in data["streams"] if s["codec_type"] == "video"
              and not (s.get("disposition") or {}).get("attached_pic") and s.get("codec_name") not in ("mjpeg", "png", "bmp")]
    videos = videos or [s for s in data["streams"] if s["codec_type"] == "video"]
    v = max(videos, key=lambda s: int(s.get("width") or 0) * int(s.get("height") or 0), default=None)
    if not v:
        raise RuntimeError("This file has no video track.")
    audio_tracks = sum(s["codec_type"] == "audio" for s in data["streams"])
    if need_audio and not audio_tracks:
        raise RuntimeError("This file has no audio track, so there is nothing to transcribe.")
    w, h = int(v.get("width") or 0), int(v.get("height") or 0)
    if w < 16 or h < 16:
        raise RuntimeError("Couldn't read this video's picture size. Try saving it again as an MP4 (H.264).")
    if w * h > 7680 * 4320:     # bigger sources are fine: every clip is scaled down to 1080x1920 anyway
        raise RuntimeError(f"This video is {w}x{h}, larger than 8K, which isn't supported. Export it at 4K or smaller.")
    _remember(str(path), int(v.get("index", 0)))
    rot = str((v.get("side_data_list") or [{}])[0].get("rotation", "0"))
    if rot.lstrip("-") in ("90", "270"):
        w, h = h, w
    return {"width": w, "height": h, "duration": float(data["format"]["duration"]), "audio_tracks": audio_tracks}


def extract_audio(src: Path, wav: Path):
    # first_pts=0 pads any gap before the audio starts, so second 0 of the wav is second 0 of the file
    # -t: never more audio than the longest video allowed, whatever the file claims about itself
    run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-t", str(int(config.MAX_VIDEO_HOURS * 3600) + 60),
         "-af", "aresample=async=1:first_pts=0", "-c:a", "pcm_s16le", str(wav)])


def load_audio(wav: Path) -> np.ndarray:
    data, sr = sf.read(str(wav), dtype="int16")
    assert sr == 16000
    return data


def loudness_per_second(audio: np.ndarray) -> np.ndarray:
    """RMS level in dB for each second of audio."""
    n = len(audio) // 16000
    if n == 0:
        return np.zeros(1, dtype=np.float32)
    x = audio[: n * 16000].reshape(n, 16000).astype(np.float32) / 32768.0
    rms = np.sqrt((x ** 2).mean(axis=1) + 1e-10)
    return (20 * np.log10(rms)).astype(np.float32)
