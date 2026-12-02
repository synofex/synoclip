"""Live sessions: record a stream into a rolling buffer, transcribe as it goes, let the AI pick clips."""
import collections
import json
import re
import socket
import ssl
import subprocess
import threading
import time
import traceback
from pathlib import Path

import numpy as np

from . import alerts, atomic, auth, automode, bili, brain, cloud_asr, config, creators, credits, ctx, edges, jobs, lanes, load, local_asr, media, profanity, reach, roman, safe, transcribe, usage

LANG_NAMES = {"en": "English", "hi": "Hindi", "ur": "Urdu", "pa": "Punjabi", "bn": "Bengali", "mr": "Marathi", "gu": "Gujarati",
              "ta": "Tamil", "te": "Telugu", "ar": "Arabic", "fa": "Persian", "tr": "Turkish", "es": "Spanish", "fr": "French",
              "de": "German", "pt": "Portuguese", "ru": "Russian", "ja": "Japanese", "ko": "Korean", "zh": "Chinese"}

SESSIONS: dict = {}
SEG_SEC = 6           # length of each buffer piece
PAD = 8               # seconds kept either side of a clip so it can be re-trimmed later
CHECK_EVERY = 180     # look at the stream every 3 minutes...
QUIET_MAX = 600       # ...but only ask the AI when something happened, or at most every 10 minutes when calm
WINDOW = 240          # seconds of transcript shown to the AI per check
SR = 16000
UPCOMING_WAIT = 3 * 3600   # how long a recording waits for an announced stream to start


def upcoming(err) -> bool:
    """True when a "not live" answer means the stream is announced but has not started yet."""
    return bool(re.search(r"will begin|begins in|premieres? in|scheduled for|is upcoming|starting soon", str(err), re.I))


class NotLive(Exception):
    pass


def media_safe(e) -> str:
    from . import safe
    return safe.friendly(e, 300)


def normalize(url: str) -> str:
    url = url.strip()
    if not re.match(r"^https?://", url):
        url = "https://" + url
    if bili.is_bilibili(url):                  # space.bilibili.com/<uid> or live.bilibili.com/<room>, plainly
        return bili.canonical(url)
    m = re.match(r"^(https?://(?:www\.)?youtube\.com/(?:@[^/?#]+|channel/[^/?#]+|c/[^/?#]+))/?(?:[?#].*)?$", url)
    return m.group(1) + "/live" if m else url


class _Quiet:
    def debug(self, m): pass
    def info(self, m): pass
    def warning(self, m): pass
    def error(self, m): pass


def resolve(url: str) -> dict:
    """Ask yt-dlp for the stream's playable address. Raises NotLive if the channel is offline."""
    import yt_dlp
    from .media import NO_GENERIC
    opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "logger": _Quiet(), **NO_GENERIC,
            "format": "bv*[height<=1080]+ba/b[height<=1080]/b"}
    is_bili = bili.is_bilibili(url)
    if is_bili:
        # A Bilibili channel is recorded from its live room. Bilibili's own live API says first whether the room is
        # live (about a second), so yt-dlp, which asks for every quality one by one, is only asked when it is.
        try:
            room = bili.room_url(bili.expand(url))
            st = bili.live_state(room) if room else None
        except Exception as e:  # noqa: BLE001
            raise NotLive(f"Couldn't reach Bilibili just now: {safe.friendly(bili.plain_error(e, live=True), 160)}") from e
        if not room:
            raise NotLive("This Bilibili channel has no live room.")
        if not st["live"]:
            raise NotLive("This channel is not live right now.")
        url = room
        # Bilibili lists its live formats without a picture size; H.264 in FLV records most reliably
        opts["format"] = "b[vcodec=avc][ext=flv]/b[vcodec=avc]/b"

    def go(route):
        with yt_dlp.YoutubeDL({**opts, "proxy": route} if route else opts) as ydl:
            if is_bili:
                bili.add_cookie(ydl)
            return ydl.extract_info(url, download=False), route

    try:
        # a YouTube stream's address only works from the address that asked for it, so the recording itself must
        # go the same way; ffmpeg can only do that through an http proxy
        info, route = reach.run(url, go, http_only=True)
    except media.YouTubeBlocked as e:
        raise NotLive(media.YT_BLOCKED) from e
    except reach.GeoBlocked as e:              # blocked in this server's country, and no country proxy got it
        raise NotLive(bili.GEO_LIVE if is_bili else str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise NotLive(str(e)[-200:]) from e
    if not info or not info.get("is_live"):
        raise NotLive("This channel is not live right now.")
    fmts = info.get("requested_formats") or [info]
    title = info.get("title") or ""
    if "(live)" in title and info.get("description"):  # Twitch puts the real stream title here
        title = str(info["description"]).splitlines()[0][:120]
    # yt-dlp adds the date and time to live titles; people never see that on the platform
    title = re.sub(r"\s+\d{4}-\d{2}-\d{2} \d{2}:\d{2}$", "", title).strip() or title
    out = {"urls": [f["url"] for f in fmts], "title": title, "proxy": route, "id": info.get("id") or "",
           "uploader": info.get("uploader") or info.get("channel") or ""}
    if is_bili:              # Bilibili's video servers want to be told which page the stream is watched on
        h = fmts[0].get("http_headers") or info.get("http_headers") or {}
        out["headers"] = {"Referer": h.get("Referer") or url, "User-Agent": h.get("User-Agent") or bili.UA}
    return out


def _starts(urls: list, proxy=None) -> list:
    """When each separate stream (picture, sound) starts, on the stream's own clock, or None where that can't be read."""
    out = []
    for u in urls:
        cmd = ["ffprobe", "-v", "error", *(["-http_proxy", proxy] if proxy else []), "-show_entries",
               "format=start_time", "-of", "csv=p=0", u]
        try:
            out.append(float(str(media.run(cmd, timeout=25)).strip().splitlines()[0]))
        except Exception:  # noqa: BLE001
            out.append(None)
    return out


def av_offset(starts: list) -> float:
    """How much later the sound starts than the picture (negative: earlier), for a stream that comes as a separate
    picture and sound. ffmpeg starts every input at zero on its own, so without this the two are joined as if they
    began together, and every clip carries the gap (seen on a YouTube live: the sound 2.0 s ahead of the picture).
    0 when it can't be told or looks wrong."""
    if len(starts) < 2 or None in starts[:2]:
        return 0.0
    off = float(starts[1]) - float(starts[0])
    return round(off, 3) if 0.02 <= abs(off) <= 15 else 0.0


def _header_args(headers) -> list:
    """ffmpeg's -headers for a stream that wants them (Bilibili's video servers want a Referer and a User-Agent).
    Only those two are ever passed on, and nothing with a line break of its own."""
    keep = {k: str(v) for k, v in (headers or {}).items() if k.lower() in ("referer", "user-agent")
            and not re.search(r"[\r\n]", str(v))}
    return ["-headers", "".join(f"{k}: {v}\r\n" for k, v in keep.items())] if keep else []


def record_cmd(urls: list, proxy, off: float, p: str, reconnect: bool = True, headers=None) -> list:
    """The ffmpeg command that records a live stream into SEG_SEC-second pieces named p_00000.ts... and sends its
    sound to the speech-to-text as 16 kHz mono. With a separate picture and sound, the later one is held back by
    `off` (av_offset), and the sound for the speech-to-text is padded to start with the picture, because its clock
    is the clips' clock. `headers`: request headers the stream's server wants (see _header_args)."""
    cmd = ["ffmpeg", "-v", "error"] + (["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "10"]
                                       if reconnect else [])
    for i, u in enumerate(urls):
        late = off if i == 1 and off > 0 else -off if i == 0 and off < 0 else 0.0
        cmd += ((["-http_proxy", proxy] if proxy else []) + _header_args(headers)
                + (["-itsoffset", f"{late:.3f}"] if late else []) + ["-i", u])
    a_in = "1:a:0" if len(urls) > 1 else "0:a:0"
    # The pieces keep one running clock (no timestamp reset), so join_pieces can put them back together exactly.
    return cmd + ["-map", "0:v:0", "-map", a_in, "-c", "copy", "-f", "segment", "-segment_time", str(SEG_SEC),
                  "-segment_format", "mpegts", "-segment_list", f"{p}.csv",
                  "-segment_list_type", "csv", f"{p}_%05d.ts",
                  "-map", a_in, "-vn", *(["-af", "aresample=async=1:first_pts=0"] if off > 0 else []),
                  "-ac", "1", "-ar", str(SR), "-f", "s16le", "pipe:1"]


def _continuous(pieces: list) -> bool:
    """True when the pieces are one recording on one running clock (all from the same ffmpeg run, recorded without
    a timestamp reset): then they can be joined byte for byte."""
    if len(pieces) < 2 or len({Path(x).name.split("_")[0] for x in pieces}) != 1:
        return False
    try:
        t = [float(str(media.run(["ffprobe", "-v", "error", "-show_entries", "format=start_time", "-of", "csv=p=0",
                                   str(x)], timeout=30)).strip()) for x in pieces[:2]]
        return t[1] - t[0] > 0.5
    except Exception:  # noqa: BLE001
        return False


def join_pieces(pieces: list, out: Path):
    """Recorded pieces back into one file for a clip. Pieces on one running clock are joined byte for byte, which
    keeps the picture and the sound exactly together. The older way (ffmpeg's list join, still used for pieces
    recorded before this change or from two recorder runs) slips the sound about 0.065 s behind at every 6-second
    joint: half a second over a one-minute clip, the voice delay people saw in live clips."""
    pieces = [Path(x) for x in pieces]
    if len(pieces) == 1 or _continuous(pieces):
        media.run(["ffmpeg", "-y", "-v", "error", "-i", "concat:" + "|".join(x.name for x in pieces), "-c", "copy",
                   str(Path(out).resolve())], cwd=pieces[0].parent)
        return
    lst = Path(out).with_suffix(".txt")
    lst.write_text("".join(f"file '{x.as_posix()}'\n" for x in pieces), encoding="utf-8")
    try:
        media.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(out)])
    finally:
        lst.unlink(missing_ok=True)


def transcript_lines(words: list, upto: float, style: str = "") -> list:
    """The last few lines said, for the live card: Hindi and Urdu in Roman letters, spelled the way captions are
    ("pk" Roman Urdu, "in" Roman Hindi), never in Devanagari or Urdu script."""
    lines = brain.make_lines([w for w in words if w["s"] >= upto - 45])[-5:]
    return [dict(l, text=roman.to_roman(l["text"], style)) for l in lines]


def _embed_of(url: str, info: dict) -> str:
    """What the platform's own player needs to show the stream being recorded: the YouTube video id, the Twitch
    login or the Kick channel name."""
    m = re.match(r"^https?://(?:www\.)?(twitch\.tv|kick\.com)/([\w-]+)", url or "")
    if m:
        return m.group(2).lower() if m.group(1) == "twitch.tv" else m.group(2)
    vid = str(info.get("id") or "")
    if bili.is_bilibili(url):                  # the live room's number
        return vid if re.fullmatch(r"\d{1,15}", vid) else ""
    return vid if media.is_youtube(url) and re.fullmatch(r"[\w-]{11}", vid) else ""


def active():
    return [s for s in SESSIONS.values() if not s.finished and not s.user_stopped]


def plan_streams(uid: str):
    """(streams this account may record at once, the plan's name (studio/plans.py), its longest stream in hours or None). Never more
    than the server allows; admins get the server's limits."""
    try:
        from . import auth, plans
        u = auth.get_user(uid)
        if u is not None and not u.is_admin:
            p = plans.of(uid)["plan"]
            lim = plans.limits(p)
            n = min(int(lim["max_streams"] or config.MAX_LIVE_PER_USER), config.MAX_LIVE_PER_USER)
            hours = min(float(lim["max_stream_hours"]), config.MAX_LIVE_HOURS) if lim.get("max_stream_hours") else None
            return n, p.get("name") or "current", hours
    except Exception:  # noqa: BLE001 - the plan cannot be read: the server's limits
        pass
    return config.MAX_LIVE_PER_USER, "", None


def too_many_msg(uid: str) -> str:
    n, plan, _h = plan_streams(uid)
    if plan:
        return (f"This account records {n} stream{'' if n == 1 else 's'} at a time, and that many are recording now. "
                "Stop one first.")
    return f"You're already recording {n} streams, the most this server allows at once. Stop one first."


def active_mine():
    u = ctx.uid()
    return [s for s in active() if s.job["user"] == u]


def active_for(cid):
    return next((s for s in active_mine() if s.job["creator"] == cid), None)


def mine(jid):
    """The signed-in user's recording with this id, or None."""
    s = SESSIONS.get(jid)
    return s if s and s.job["user"] == ctx.uid() else None


class Session:
    def __init__(self, job, settings, stream=None):
        self.job, self.settings = job, settings
        self._first_stream = stream
        self.dir = Path(job["dir"])
        self.buf = self.dir / "buffer"
        self.buf.mkdir(exist_ok=True)
        (self.dir / "clips").mkdir(exist_ok=True)
        self.lock = threading.RLock()
        self.stop_flag = threading.Event()
        self.ended = False            # recording has stopped (stream over, stopped, or failed)
        self.finished = False         # everything is wrapped up
        self.end_note = "Stream ended"
        self.user_stopped = False     # Stop pressed: wrap up at once, no last AI check
        self.proc = None
        self.pending = bytearray()    # audio received but not yet transcribed
        self.clock_fix = 0.0          # how far the video-piece clock is behind the audio clock, last measured
        self.pending_base = 0         # sample index where `pending` starts
        self.samples = 0              # total audio samples received
        self.db = []                  # loudness per second
        self.quiet = edges.QuietTrack()   # where the sound is quiet, step by step: live clips start and stop in a pause
        self.words = []
        self.t_done = 0.0             # transcript is complete up to this second
        self.segments = []            # (path, start, end) on the session clock
        from . import replay as _replay
        self.replay = _replay.Keeper(job)   # the stream's best 30 minutes, kept 7 days (studio/replay.py)
        self.seg_clock = 0.0
        self.csv_seen = {}
        self.part = 0
        self.chat = collections.Counter()   # second -> messages
        self.chat_total = 0
        self.chat_on = False
        self.last_check = 0.0
        self.reviewing = False        # an AI review is running right now (shown live on the page)
        self.words_at_check = 0
        self.checks = 0
        self.rejected = 0
        self.verdicts = []
        self.last_trigger = -999.0
        self.started_at = time.time()
        self.skipped = 0
        self.last_ai = 0.0
        self.tokens = 0
        self.manual = []
        self.n = 0
        self.spike = None             # a jump in loudness or chat waiting for its transcript
        self.said = None              # someone said "clip": that moment, waiting for its transcript
        self.last_said = -999.0
        self.last_spike = -999.0      # when the last jump was sent to the AI (stream seconds)
        self.base = {}                # running averages the jumps are measured against, shown on the card
        self.spikes = 0
        self.spike_at = collections.deque(maxlen=20)   # stream seconds of recent jumps (how lively the stream is)
        self.auto = automode.Baseline()   # "AI decides": this stream's usual scores, to tell what stands out
        self._hour_cap = None             # "AI decides": most clips an hour, from the plan (looked up once)
        self.credits_note = False     # always False: nothing is charged
        self.plan_hours = None        # the longest stream on the owner's plan (looked up once), 0 for no plan limit
        self.billed_min = 0           # whole minutes of recording charged so far
        self.speech = "cloud"         # whether the words are being written down right now: "cloud" or "off"
        self.lang = job.get("lang") or ""   # the language heard in the stream (a short code: en, hi, ur...)
        self._cloud = None            # a piece of audio out at the cloud speech service, waiting for its words
        self._cloud_pick = (0.0, False)     # (when, answer): whether to use the cloud, asked again every few seconds
        self._local = False           # the speech model on this server hears the pieces instead (no cloud service)
        # The language: chosen in the studio, or heard. Speech services often say "Hindi" for Urdu, so with
        # "Automatic" the words of the first minute or so decide (brain.caption_style), once; it is then pinned and
        # sent with every later piece. Only the person choosing another language changes it after that.
        self.lang_pick = "auto"
        self.lang_pinned = bool(job.get("lang_pinned"))
        self._ev, self._ev_from = [], None   # words heard while deciding, and the stream second they start
        self._lang_setting()

    # ---------------------------------------------------------------- recording
    def start(self):
        SESSIONS[self.job["id"]] = self
        threading.Thread(target=ctx.bind(self._ingest), daemon=True).start()
        threading.Thread(target=ctx.bind(self._analyze), daemon=True).start()
        m = re.match(r"^https?://(?:www\.)?twitch\.tv/([A-Za-z0-9_]+)", self.job["source"]["url"])
        if m:
            threading.Thread(target=ctx.bind(self._chat), args=(m.group(1).lower(),), daemon=True).start()

    def stop(self, note="Stopped by you"):
        """Instant for the user: the card and the creator show as stopped straight away. Clips already being made
        still finish in the background, but nothing new is transcribed or sent to the AI."""
        self.end_note = note
        self.user_stopped = True
        self.stop_flag.set()
        with self.lock:
            self.job.update(status="done", stage=note)
        jobs.save(self.job)
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()

    def _ingest(self):
        fails = 0
        url = self.job["source"]["url"]
        while not self.stop_flag.is_set():
            try:
                info, self._first_stream = self._first_stream, None
                if info is None:
                    info = resolve(url)
            except NotLive as e:
                fails += 1
                soon = upcoming(e)
                if self.samples == 0 and soon and time.time() - self.started_at < UPCOMING_WAIT:
                    # announced but not started yet (seen live: "This live event will begin in a few moments" logged
                    # as a failed recording): wait for it instead, checking every minute
                    msg = f"Waiting for the stream to start ({str(e).split(':')[-1].strip()[:80]})"
                    if self.job.get("stage") != msg:
                        with self.lock:
                            self.job["stage"] = msg
                        jobs.save(self.job)
                    fails = 0
                    self.stop_flag.wait(60)
                    continue
                if self.samples == 0 or fails >= 3:
                    if self.samples == 0 and re.search(r"not currently live|not live right now|is not live|has ended|"
                                                       r"no longer live|was live|offline", str(e), re.I):
                        # seen live: a recording started just as the stream ended ("@GamerFleet: The channel is not
                        # currently live") and showed as a red "Recording failed". Nothing went wrong: say so quietly.
                        self.job["not_live"] = True
                    elif self.samples == 0:
                        self.job["error"] = f"Could not start recording: {safe.friendly(e, 400)}"
                    break
                self.stop_flag.wait(10)
                continue
            if not self.job.get("uploader"):
                self.job.update(title=info["title"], uploader=info["uploader"])
            emb = _embed_of(url, info)
            if emb and self.job.get("embed") != emb:     # the studio's live screen can show this stream
                self.job["embed"] = emb
                jobs.save(self.job)
            self.part += 1
            with self.lock:
                self.seg_clock = max(self.seg_clock, self.samples / SR)
            p = f"p{self.part:02d}"
            # picture and sound as two streams: they rarely start at the same moment (see av_offset)
            off = av_offset(_starts(info["urls"][:2], info.get("proxy"))) if len(info["urls"]) > 1 else 0.0
            if off:
                self.job["av_offset"] = off
            cmd = record_cmd(info["urls"], info.get("proxy"), off, p, headers=info.get("headers"))
            with open(self.dir / "ffmpeg.log", "ab") as errlog:
                self.proc = subprocess.Popen(cmd, cwd=self.buf, stdout=subprocess.PIPE, stderr=errlog,
                                             creationflags=media.NO_WINDOW)
                got = 0
                while True:
                    data = self.proc.stdout.read(SR * 2)  # one second of 16-bit mono
                    if not data:
                        break
                    data = data[: len(data) // 2 * 2]
                    got += len(data)
                    x = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
                    level = float(20 * np.log10(np.sqrt((x ** 2).mean() + 1e-10))) if len(x) else -100.0
                    self.quiet.add(np.frombuffer(data, dtype=np.int16))
                    with self.lock:
                        self.pending += data
                        self.samples += len(data) // 2
                        self.db.append(level)
                self.proc.wait()
            fails = 0 if got > SR * 2 * 20 else fails + 1
            if fails >= 3:
                break
            self.stop_flag.wait(3)
        self.ended = True

    def _scan_segments(self):
        """Pick up buffer pieces ffmpeg has finished writing."""
        with self.lock:
            for i in range(1, self.part + 1):
                f = self.buf / f"p{i:02d}.csv"
                if not f.exists():
                    continue
                rows = [r.split(",") for r in f.read_text(encoding="utf-8", errors="ignore").splitlines() if r.count(",") >= 2]
                for name, a, b in (r[:3] for r in rows[self.csv_seen.get(i, 0):]):
                    try:
                        dur = max(0.0, float(b) - float(a))
                    except ValueError:
                        continue
                    self.segments.append((self.buf / name, self.seg_clock, self.seg_clock + dur))
                    self.seg_clock += dur
                self.csv_seen[i] = len(rows)
            keep_from = self.seg_clock - self.settings["buffer_min"] * 60
            while self.segments and self.segments[0][2] < keep_from:
                old = self.segments.pop(0)
                if not self.replay.take(*old):       # held for the highlights, or else let go of as before
                    old[0].unlink(missing_ok=True)

    # ---------------------------------------------------------------- chat (Twitch only)
    def _chat(self, channel):
        while not self.stop_flag.is_set() and not self.ended:
            try:
                raw = socket.create_connection(("irc.chat.twitch.tv", 6697), timeout=20)
                s = ssl.create_default_context().wrap_socket(raw, server_hostname="irc.chat.twitch.tv")
                s.sendall(f"NICK justinfan{int(time.time()) % 90000 + 10000}\r\nJOIN #{channel}\r\n".encode())
                s.settimeout(30)
                rest = b""
                self.chat_on = True
                while not self.stop_flag.is_set() and not self.ended:
                    try:
                        data = s.recv(8192)
                    except socket.timeout:
                        continue
                    if not data:
                        break
                    *lines, rest = (rest + data).split(b"\r\n")
                    for line in lines:
                        if line.startswith(b"PING"):
                            s.sendall(b"PONG :tmi.twitch.tv\r\n")
                        elif b" PRIVMSG #" in line:
                            with self.lock:
                                self.chat[int(self.samples / SR)] += 1
                                self.chat_total += 1
                s.close()
            except Exception:  # noqa: BLE001
                pass
            self.chat_on = False
            self.stop_flag.wait(5)

    def _chat_spike(self, s, e):
        """True if chat was at least 3x busier than usual during (and just after) these seconds."""
        elapsed = self.samples / SR
        if not self.chat_total or elapsed < 60:
            return False
        avg = self.chat_total / elapsed
        a, b = int(s), int(e) + 6
        rate = sum(self.chat.get(t, 0) for t in range(a, b + 1)) / (b - a + 1)
        return rate > max(3 * avg, 1.0)

    # ---------------------------------------------------------------- analysis
    CLOUD_LO, CLOUD_HI = 20.0, 28.0   # cloud pieces: cut at the quietest moment between 20 and 28 s (about 25 s)
    PICK_EVERY = 5                    # seconds between looks at whether cloud speech is on
    DEAF_MAX = 600                    # seconds of unheard audio kept while every cloud service is failing
    _cloud_retry = 0.0                # not before this moment: the cloud is asked again after it failed
    _deaf_said = False                # "no speech-to-text right now" was written on the studio's log

    def _use_cloud(self) -> bool:
        """Can the next piece of audio be heard? By the cloud speech service when one is switched on;
        otherwise by the speech model on this server, when one is
        chosen and knows the stream's language. A service that just failed is tried again all the same (its spare
        services take over by themselves)."""
        when, ans = self._cloud_pick
        if time.time() - when >= self.PICK_EVERY:
            try:
                u = self.job["user"]
                cloud = bool(cloud_asr.enabled() and (cloud_asr.uses_own(u) or not credits.out(u, ai=False)))
                self._local = not cloud and local_asr.can_hear(self.lang if self.lang_pinned else "")
                ans = cloud or self._local
            except Exception:  # noqa: BLE001
                ans = False
            self._cloud_pick = (time.time(), ans)
        return ans

    def _transcribe_step(self):
        if self._cloud is not None:           # a piece is out at the cloud service: take its words when they are back
            if not self._cloud["done"].wait(0.5):
                return False
            return self._cloud_back(self._cloud)
        with self.lock:
            n = len(self.pending) // 2
            hurry = self.ended or bool(self.manual)
            piece = lanes.speech_piece_seconds()      # 7 s when calm; 10 or 15 s when the server is busy
            if n < (SR if hurry else SR * piece):   # so "what was just said" really is live
                return False
            base = self.pending_base
        if time.time() < self._cloud_retry:
            return False                        # the cloud just failed and nothing here can hear: wait a moment
        if not self._use_cloud():
            # nothing can hear this audio (no speech service switched on, no speech model here): it is let
            # go, so the recording carries on and memory does not fill up. Said once on the studio's log.
            self.speech = "off"
            if not self._deaf_said:
                self._deaf_said = True
                creators.log(self.job["creator"], "No speech-to-text right now (no cloud speech service or speech model on this server): "
                                                  "the stream is still recorded, but clips need the words")
            return self._take_words([], base, n)
        self._deaf_said = False
        if not hurry and n < SR * self.CLOUD_HI:
            return False                        # cloud pieces are about 25 s: wait for enough audio
        with self.lock:
            audio = np.frombuffer(bytes(self.pending[: n * 2]), dtype=np.int16)
        cut = n
        if not hurry or n > SR * self.CLOUD_HI:
            _, cut = next(transcribe._chunks(audio, self.CLOUD_LO, self.CLOUD_HI))
        piece = audio[:cut]
        job = {"done": threading.Event(), "audio": piece, "base": base, "cut": cut, "words": None, "lang": "", "error": None}
        self._cloud = job
        self.speech = "cloud"
        if len(piece) < 4800 or float(np.sqrt((piece.astype(np.float32) ** 2).mean())) < 0.003 * 32768:
            job["words"] = []                   # silence: nothing to hear, and nothing is sent
            job["done"].set()
        else:                                   # sent on its own thread, so the card keeps updating every second
            threading.Thread(target=ctx.bind(self._cloud_send), args=(job,), daemon=True).start()
        return True

    def behind(self) -> float:
        """Seconds of recorded sound not heard yet."""
        return len(self.pending) / 2 / SR

    # ---------------------------------------------------------------- which language is spoken
    LANG_EVIDENCE = 75                # seconds of Hindi/Urdu speech heard before "Automatic" decides which it is
    LANG_EVIDENCE_WORDS = 400         # ...or this many words, whichever comes first
    STYLE_OF = {"ur": "pk", "hi": "in", "pa": "pa"}     # the Roman spelling each language's captions use
    LANG_OF = {"pk": "ur", "in": "hi", "pa": "pa"}

    def _lang_setting(self):
        """Follow the studio's "Speech language" choice, also when it is changed while recording."""
        pick = str(self.settings.get("live_lang") or "auto")
        if pick == self.lang_pick:
            return
        self.lang_pick = pick
        if pick != "auto":
            self._pin(pick)
        elif not self.job.get("lang_auto_pinned"):
            self.lang_pinned = False             # back to Automatic: hear it and decide again
            self.job["lang_pinned"] = False
            self._ev, self._ev_from = [], None

    def _pin(self, lang: str, auto=False):
        self.lang, self.lang_pinned = lang, True
        self.job.update(lang=lang, lang_pinned=True, cap_style=self.STYLE_OF.get(lang, ""))
        if auto:
            self.job["lang_auto_pinned"] = True
        self._cloud_pick = (0.0, False)          # decide again whether the cloud is needed for this language

    def _heard_lang(self, words, heard, base, cut):
        """A piece came back from the cloud with `heard` as its language. Until the language is pinned, collect what
        was said and, once there is enough, decide once between Urdu, Hindi and Punjabi from the words themselves."""
        if self.lang_pinned:
            return
        if heard and not (self.lang in ("hi", "ur", "pa") and heard in ("hi", "ur", "pa")):
            self.lang = heard                    # the first answer is shown; Hindi and Urdu never swap back and forth
            self.job["lang"] = heard
        text = " ".join(str(w.get("w", "")) for w in words)
        if heard not in ("hi", "ur", "pa") and not roman.needs_roman(text):
            return
        if self._ev_from is None:
            self._ev_from = base / SR
        self._ev += words
        if (base + cut) / SR - self._ev_from < self.LANG_EVIDENCE and len(self._ev) < self.LANG_EVIDENCE_WORDS:
            return
        style = brain.caption_style(self._ev, heard or self.lang, self.job.get("title") or "")
        lang = self.LANG_OF.get(style)
        if lang:
            self._pin(lang, auto=True)
            creators.log(self.job["creator"], f"Speech language: {LANG_NAMES.get(lang, lang)} (heard in the first minute)")
        self._ev = []

    def transcript_style(self) -> str:
        """The Roman spelling the live transcript and the clips' captions use."""
        return self.job.get("cap_style") or self.STYLE_OF.get(self.lang, "")

    def _cloud_send(self, job):
        try:
            usage.set_context(self.job["creator"], self.job["title"] or "Live stream", self.job["id"])
            self._lang_setting()
            lang = self.lang if self.lang_pinned else ""
            if self._local:                   # the speech model on this server (no cloud service switched on)
                words, heard = local_asr.transcribe(job["audio"].astype(np.float32) / 32768.0, language=lang)
                job["words"], job["lang"] = words, heard or lang or cloud_asr.guess_lang(words)
            else:
                job["words"], job["lang"] = cloud_asr.transcribe_piece(job["audio"], lang)
        except Exception as e:  # noqa: BLE001 - handled when the piece is taken back
            job["error"] = e
        finally:
            job["done"].set()

    def _cloud_back(self, job):
        """The cloud's words for a piece, and the language it heard. If every service failed, the same piece is sent
        again in a moment (no audio is lost)."""
        self._cloud = None
        words = job["words"]
        if job["error"] is not None or words is None:
            cloud_asr.failed()
            self._cloud_pick = (0.0, False)
            # every cloud service failed. The piece stays where it is and is sent again in a moment; only after ten
            # minutes of this is it let go, so memory cannot fill up.
            with self.lock:
                waiting = len(self.pending) // 2 / SR
            if waiting < self.DEAF_MAX:
                self._cloud_retry = time.time() + 15
                return False
            words = []
        elif words and (job["lang"] or not self.lang_pinned):
            before = self.lang
            # captions follow it: English as said, Hindi and Urdu in Roman letters
            self._heard_lang(words, job["lang"], job["base"], job["cut"])
            if self.lang != before:
                self._cloud_pick = (0.0, False)     # decide again with the new language
        return self._take_words(words, job["base"], job["cut"])

    def _take_words(self, words, base, cut):
        off = base / SR
        for w in words:
            w["s"], w["e"] = round(w["s"] + off, 2), round(w["e"] + off, 2)
        with self.lock:
            del self.pending[: cut * 2]
            self.pending_base += cut
            self.words += words
            self.t_done = self.pending_base / SR
        self._triggers(words)
        atomic.write_json(self.dir / "words.json", self.words)
        return True

    def _knobs(self) -> dict:
        """The clipping numbers in use. "Custom": the streamer's own. "AI decides" (studio/automode.py): the stored
        counts, scores and gaps are ignored; the AI picks moments against this stream's own usual level instead, each
        clip 15 to 90 seconds, at most the account's clip limit an hour. Look and posting settings are never changed."""
        st = self.settings
        if not automode.is_ai(st):
            return st
        if self._hour_cap is None:
            try:
                from . import plans
                u = auth.get_user(self.job["user"])
                top = None if (u and u.is_admin) else plans.limits_for(self.job["user"])["max_clips"]
            except Exception:  # noqa: BLE001
                top = None
            self._hour_cap = automode.hour_cap(top)
        lively = sum(1 for t in self.spike_at if self.samples / SR - t <= 600)
        return {**st, "ai_every_min": automode.check_every(lively), "live_per_hour": self._hour_cap,
                "min_len": automode.lengths(st.get("ai_max_len"))[0], "max_len": automode.lengths(st.get("ai_max_len"))[1],
                "must_clip_min": 0,
                "min_score": automode.FLOOR, "reaction_min": automode.REACT_FLOOR, "reaction_clips": True,
                "decide_mode": "auto", "min_gap_min": 0}

    def _made_last_hour(self) -> int:
        return sum(1 for c in self.job["clips"] if c.get("score", 0) > 0 and time.time() - c.get("made_at", 0) < 3600)

    def _too_close(self, start, st, strong=False) -> bool:
        """Is a clip starting here too near one already made? "Custom": the streamer's gap; "AI decides": a gap that
        widens as the hour fills (shorter for a "clip that" or a huge chat burst)."""
        if automode.is_ai(st):
            need = automode.gap(self._made_last_hour(), st["live_per_hour"], strong)
        else:
            need = st["min_gap_min"] * 60
        return any(abs(start - k["start"]) < need for k in self.job["clips"])

    def _chat_all(self):
        """Chat messages per second for the whole stream so far, or None without chat."""
        if not (self.chat_on or self.chat_total):
            return None
        return [self.chat.get(t, 0) for t in range(len(self.db))]

    AUTO_BEFORE, AUTO_AFTER, AUTO_GAP = 30, 20, 60   # seconds of stream sent around a jump; least time between jumps
    JUMP = 0.6                                        # 60% louder or busier than the last three minutes

    def _watch_spikes(self):
        """Always on. Keep a running average of loudness and chat over the last three minutes (leaving out the
        last few seconds), and mark a moment when the last five seconds jump a set percentage above it. Nothing is
        sent yet: the AI gets that moment once its transcript is ready, with the half minute before it."""
        with self.lock:
            n = len(self.db)
            if n < 60:
                self.base = {"warming": True}
                return
            db = np.array(self.db[max(0, n - 190):], dtype=np.float32)
            chat = [self.chat.get(t, 0) for t in range(max(0, n - 190), n)] if (self.chat_on or self.chat_total) else None
        amp = 10 ** (db / 20)                       # loudness as plain level, so a percentage means something
        base, cur = float(amp[:-10].mean()), float(amp[-5:].mean())
        loud_jump = cur / max(base, 1e-6) - 1
        pct = self.JUMP
        why = []
        if loud_jump >= pct:
            why.append(f"loudness +{round(loud_jump * 100)}%")
        chat_base = chat_now = None
        if chat is not None:
            chat_base = sum(chat[:-10]) / max(1, len(chat) - 10)
            chat_now = sum(chat[-8:]) / 8          # chat is bursty, so look at a slightly longer stretch
            if chat_now >= max(1.5, chat_base * (1 + pct)):
                why.append(f"chat +{round((chat_now / max(chat_base, 0.01) - 1) * 100)}%")
        self.base = {"loud_db": round(20 * np.log10(max(base, 1e-6)), 1), "loud_now": round(loud_jump * 100),
                     "chat": round(chat_base, 2) if chat_base is not None else None,
                     "chat_now": round(chat_now, 2) if chat_now is not None else None, "pct": round(pct * 100)}
        if why and not self.spike and n - self.last_spike >= self.AUTO_GAP:
            self.spike = {"t": float(n - 3), "why": ", ".join(why)}
            self.last_spike = n
            self.spikes += 1
            self.spike_at.append(n)

    def _ai_check(self, window=None, why=None):
        """Marks the review as running while it runs, so the page can say so live."""
        self.reviewing = True
        self._publish()
        try:
            return self._ai_check_inner(window, why)
        finally:
            self.reviewing = False

    def _ai_check_inner(self, window=None, why=None):
        """Judge 1 reads only the words. If it finds a moment, judge 2 reads only the loudness and chat activity
        for the same stretch, without seeing the words. A clip is made when both say yes (or as set in Setup)."""
        st = self._knobs()
        auto = automode.is_ai(st)
        said = bool(why and "said" in str(why).lower())     # someone said "clip": first in line in "AI decides"
        every = int(st.get("ai_every_min", 3)) or 3
        if window:                    # just the stretch around a jump, or around someone saying "clip"
            ws, now = max(0.0, window[0]), window[1]
        else:
            now = self.t_done
            ws = max(0.0, now - max(every, 3) * 60 - 90)  # each check overlaps the last by 90 s, so nothing falls between
        self.last_check = self.t_done
        win = [w for w in self.words if ws <= w["s"] <= now]
        recent = [c for c in self.job["clips"] if c.get("score", 0) > 0 and time.time() - c.get("made_at", 0) < 3600]
        last_clip = max((c.get("made_at", 0) for c in self.job["clips"]), default=self.started_at)
        must = st["must_clip_min"] > 0 and time.time() - last_clip >= st["must_clip_min"] * 60
        verdict = {"t": round(now), "transcript": None, "reaction": None, "trigger": why}
        if len(recent) >= st["live_per_hour"] and not must and not (auto and said):
            self.skipped += 1
            return self._verdict(verdict, f"Skipped: {st['live_per_hour']} clips this hour already")
        if self._out_of_credits():
            self.skipped += 1
            return self._verdict(verdict, "Paused")
        usage.set_context(self.job["creator"], self.job["title"] or "Live stream", self.job["id"])
        title, up = self.job["title"], self.job["uploader"]
        if len(win) < 8:
            got = self._reaction_clip(ws, now, verdict, None, said)  # gameplay: a big reaction with few clear words
            if got:
                return self._verdict(verdict, got)
            self.skipped += 1
            return self._verdict(verdict, "Skipped: nobody talking")
        try:
            cands, tok = brain.judge_transcript(win, ws, now, title, up, st["min_len"], st["max_len"], self.job["clips"],
                                                n=1 if every <= 2 else 2, must=must,  # Auto (0) asks for one
                                                pauses=self._pauses(ws - 5, now + 1))
        except Exception as e:  # noqa: BLE001
            self.job["ai"]["last_error"] = str(e)[-200:]
            return self._verdict(verdict, "AI error: " + str(e)[-80:])
        self.checks += 1
        self.tokens += tok
        if auto:
            return self._auto_decide(cands, ws, now, verdict, said, n=1 if every <= 2 else 2)
        need = 40 if must else st["min_score"]
        ai = lambda c: c.get("ai_score", c["score"])            # noqa: E731 - the scale the minimum was set on
        keep = [c for c in cands if ai(c) >= need and (must or not c.get("weak"))]
        keep = [c for c in keep if not self._too_much_swearing(c["start"], c["end"], verdict)]   # the next one may still do
        best = max(cands, key=ai, default=None)
        verdict["transcript"] = ai(best) if best else 0
        if not keep:
            got = self._reaction_clip(ws, now, verdict, ai(best) if best else None)
            if got:
                return self._verdict(verdict, got)
            if not best:
                return self._verdict(verdict, "Words judge: no moment found in this stretch")
            why = best.get("weak") or (best.get("reason") or "")[:70]
            return self._verdict(verdict, f"Words judge: best {ai(best)} (needs {need})" + (f": {why}" if why else ""))
        z = brain.loud_zscore(np.array(self.db, dtype=np.float32))
        lo, hi = int(ws), int(now) + 1
        chat = [self.chat.get(t, 0) for t in range(lo, hi)] if (self.chat_on or self.chat_total) else None
        try:
            sig, tok2 = brain.judge_signals(z[lo:hi], chat, lo, now)
            self.checks += 1
            self.tokens += tok2
        except Exception as e:  # noqa: BLE001
            sig = []
            self.job["ai"]["last_error"] = str(e)[-200:]
        added = 0
        for c in keep:
            match = [m for m in sig if m["end"] >= c["start"] - 10 and m["start"] <= c["end"] + 10 and m["score"] >= 50]
            rs = max((m["score"] for m in match), default=0)
            verdict["reaction"] = rs
            both = bool(match)
            ok = both or (st["decide_mode"] == "either" and ai(c) >= 90) or (must and added == 0)
            if not ok:
                self.rejected += 1
                self._verdict(verdict, "Reaction judge said no, not clipped")
                continue
            if self._too_close(c["start"], st):
                self._verdict(verdict, "Too close to the last clip")
                continue
            why = "Both judges agreed" if both else ("Words judge was very sure" if ai(c) >= 90 and
                                                     st["decide_mode"] == "either" else "Forced: no clip for a while")
            c["judges"] = {"words": c["score"], "reaction": rs or None, "why": why}
            c["reason"] = f"{c['reason']} ({why.lower()}.)"
            self._add_clip(c)
            self._verdict(verdict, "Clipped: " + why.lower())
            added += 1
            must = False
            if added >= (1 if every <= 2 else 2):
                break

    def _auto_decide(self, cands, ws, now, verdict, said=False, n=2):
        """"AI decides": the same two judges as Custom, but no fixed scores. Each moment gets one combined score
        (what was said, the reaction judge, chat and loudness against this stream's own usual level), and is clipped
        only when it clearly stands out from this stream's recent moments. Junk is never clipped: weak moments, too
        much swearing, and the sleeping-stream checks of the reaction path still apply."""
        st = self._knobs()
        ai = lambda c: c.get("ai_score", c["score"])            # noqa: E731
        best = max(cands, key=ai, default=None)
        verdict["transcript"] = ai(best) if best else 0
        usual_words = self.auto.words.median() if len(self.auto.words) >= automode.WARM_N else None
        keep = [c for c in cands if not c.get("weak") and ai(c) >= 40]
        keep = [c for c in keep if not self._too_much_swearing(c["start"], c["end"], verdict)]
        chat = self._chat_all()
        upto = self.samples / SR
        sig = []
        if keep:
            z = brain.loud_zscore(np.array(self.db, dtype=np.float32))
            lo, hi = int(ws), int(now) + 1
            try:
                sig, tok2 = brain.judge_signals(z[lo:hi], chat[lo:hi] if chat is not None else None, lo, now)
                self.checks += 1
                self.tokens += tok2
            except Exception as e:  # noqa: BLE001
                self.job["ai"]["last_error"] = str(e)[-200:]
        scored = []
        for c in sorted(cands, key=ai, reverse=True):
            match = [m for m in sig if m["end"] >= c["start"] - 10 and m["start"] <= c["end"] + 10 and m["score"] >= 50]
            rs = max((m["score"] for m in match), default=0)
            ratio, rise = automode.lift(self.db, chat, c["start"], c["end"], upto)
            scored.append((c, rs, ratio, rise, automode.combine(ai(c), rs, ratio, rise, said)))
        bar = self.auto.combined.bar()                # measured before these moments join the baseline
        for c, rs, ratio, rise, comb in scored:
            self.auto.combined.add(comb)
            self.auto.words.add(ai(c))
        if not keep:
            got = self._reaction_clip(ws, now, verdict, ai(best) if best else None, said)
            if got:
                return self._verdict(verdict, got)
            return self._verdict(verdict, "No moment stood out in this stretch" if not best else
                                 f"Nothing stood out: best {ai(best)}" + (f": {best['weak']}" if best.get("weak") else ""))
        added = 0
        for c, rs, ratio, rise, comb in scored:
            if c not in keep:
                continue
            verdict["reaction"] = rs
            strong = automode.priority(said, ratio)
            need = automode.FLOOR if strong else bar
            if comb < need:
                self.rejected += 1
                self._verdict(verdict, f"Not clipped: scored {comb}, this stream needs {round(need)}")
                continue
            if self._too_close(c["start"], st, strong):
                self._verdict(verdict, "Too close to the last clip")
                continue
            plain = automode.reason(ratio, rise, ai(c), usual_words, said, rs)
            c["judges"] = {"words": c["score"], "reaction": rs or None, "why": "AI decides", "score": comb, "bar": round(need)}
            c["reason"] = f"{plain}. {c.get('reason') or ''}".strip()
            self._add_clip(c)
            self._verdict(verdict, "Clipped: " + plain[:1].lower() + plain[1:])
            added += 1
            said = False
            if added >= n:
                break

    REACT_Z = 2.5                     # how far above usual the loudness must jump before the reaction judge is asked
    REACT_BEFORE, REACT_AFTER = 20, 6 # a reaction clip: the build-up before the peak, and a few seconds after it
    REACT_RISE_DB = 9                 # ...and it must really be louder: this many dB over the last two minutes' usual
    REACT_FLOOR_DB = -38              # ...and loud in itself, not a quiet room where a small sound looks like a jump
    REACT_WORDS = 5                   # fewer words than this in the clip: the picture must show something happening
    STILL_DIFF = 1.6                  # average change between frames (0-255) under which the picture counts as still

    def _loud_enough(self, peak) -> bool:
        """The loudness jump in plain dB: on a quiet stream (someone asleep, an empty room) the usual level is so low
        that an alert sound or a cough reads as a huge jump in the z-score. Here it must also be a real rise over the
        last two minutes and loud in itself."""
        db = np.array(self.db, dtype=np.float32)
        if not len(db):
            return False
        p = int(peak)
        top = float(db[max(0, p - 1):p + 2].max()) if p < len(db) else float(db[-1])
        usual = float(np.median(db[max(0, p - 120):max(1, p - 3)]))
        return top >= self.REACT_FLOOR_DB and top - usual >= self.REACT_RISE_DB

    def _still_picture(self, start, end):
        """True when nothing moves on screen in this stretch of the stream (the streamer asleep, a still room or a
        paused game), False when it moves, None when it could not be measured. Cheap: two small grey frames a second."""
        with self.lock:
            segs = [s[0] for s in self.segments if s[2] > start and s[1] < end and s[0].exists()]
        if not segs:
            return None
        try:
            r = subprocess.run(["ffmpeg", "-v", "info", "-nostats", "-i", "concat:" + "|".join(str(s) for s in segs[:12]),
                                "-an", "-vf", "fps=2,scale=96:-2,format=gray,tblend=all_mode=difference,signalstats,"
                                "metadata=print:key=lavfi.signalstats.YAVG", "-f", "null", "-"],
                               capture_output=True, text=True, timeout=60, creationflags=media.NO_WINDOW)
            vals = [float(x) for x in re.findall(r"lavfi\.signalstats\.YAVG=([\d.]+)", r.stderr)][1:]
        except Exception:  # noqa: BLE001
            return None
        if len(vals) < 4:
            return None
        return float(np.mean(vals)) < self.STILL_DIFF

    def _strong_spike(self, z, lo, hi) -> bool:
        """A cheap look, no AI: did the loudness jump well above usual, or chat burst, somewhere in these seconds?"""
        seg = z[lo:hi]
        if len(seg) and float(seg.max()) >= self.REACT_Z:
            return True
        return any(self._chat_spike(t, t + 4) for t in range(lo, max(lo + 1, hi - 4), 5))

    def _reaction_clip(self, ws, now, verdict, words_score, said=False):
        """Gameplay's best moments are often reactions with few or unclear words. When the words judge found nothing
        to keep, and Setup's "Clip big reactions" is on, and the stretch really has a strong jump in loudness or chat,
        the reaction judge alone may pick the moment. Returns the verdict to show, or None when it did not look."""
        st = self._knobs()
        auto = automode.is_ai(st)
        if not st.get("reaction_clips", True):
            return None
        need = int(st.get("reaction_min", 85))
        z = brain.loud_zscore(np.array(self.db, dtype=np.float32))
        lo, hi = max(0, int(ws)), min(int(now) + 1, len(z))
        if hi - lo < 10 or not self._strong_spike(z, lo, hi):
            return None                       # nothing stood out: the AI is not asked
        chat = [self.chat.get(t, 0) for t in range(lo, hi)] if (self.chat_on or self.chat_total) else None
        try:
            sig, tok = brain.judge_signals(z[lo:hi], chat, lo, now)
        except Exception as e:  # noqa: BLE001
            self.job["ai"]["last_error"] = str(e)[-200:]
            return None
        self.checks += 1
        self.tokens += tok
        best = max(sig, key=lambda m: m["score"], default=None)
        verdict["reaction"] = best["score"] if best else 0
        ratio = rise = None
        if auto and best:           # "AI decides": the reaction must stand out from this stream's usual reactions
            ratio, rise = automode.lift(self.db, self._chat_all(), best["start"], best["end"], self.samples / SR)
            need = automode.REACT_FLOOR if automode.priority(said, ratio) else round(self.auto.reaction_bar())
            self.auto.reaction.add(best["score"])
        if not best or best["score"] < need:
            words = f"words {words_score}, " if words_score is not None else ""
            return f"Not clipped: {words}reaction {verdict['reaction']} (needs {need})"
        # the peak: the loudest second inside the moment the judge picked
        a, b = max(lo, int(best["start"])), min(hi, int(best["end"]) + 1)
        peak = a + int(np.argmax(z[a:b])) if b > a else int((best["start"] + best["end"]) / 2)
        recorded = self.samples / SR
        end = min(peak + self.REACT_AFTER, recorded)
        start = max(0.0, end - min(max(self.REACT_BEFORE + self.REACT_AFTER, st["min_len"]), st["max_len"]))
        if self.words:                        # start on a word, end just after one, when there are words nearby
            near = [w["s"] for w in self.words if abs(w["s"] - start) <= 3 and w["s"] < peak]
            if near:
                start = min(near, key=lambda s: abs(s - start))
            near = [w["e"] for w in self.words if abs(w["e"] - end) <= 3 and w["e"] > peak]
            if near:
                end = min(min(near, key=lambda e: abs(e - end)) + 0.3, recorded)
        if end - start > st["max_len"]:
            start = end - st["max_len"]
        if end - start < st["min_len"]:
            start = max(0.0, end - st["min_len"])
        if self.words:                        # clean edges: start after a pause, stop in one, clear of other clips
            near = [w for w in self.words if start - 60 <= w["s"] <= end + 60]
            got = brain.clean_live_edges([{"start": start, "end": end, "score": best["score"]}], near,
                                         self._pauses(start - 60, end + 60), st["min_len"], st["max_len"], recorded,
                                         self.job["clips"])
            if got and got[0]["end"] >= peak + 1:     # never at the cost of the reaction itself
                start, end = got[0]["start"], got[0]["end"]
        if self._too_close(start, st, auto and automode.priority(said, ratio)):
            return "Too close to the last clip"
        if not self._chat_spike(max(lo, peak - 6), peak + 4) and not self._loud_enough(peak):
            return "Not clipped: only a small sound in a quiet stream"
        text = " ".join(w["w"] for w in self.words if start <= w["s"] <= end)
        if len(text.split()) < self.REACT_WORDS and self._still_picture(start, end):
            return "Not clipped: loud, but nobody spoke and nothing moved on screen"
        if self._too_much_swearing(start, end):
            return "Not clipped: too much swearing"
        title = self.job.get("title") or ""
        c = brain.describe(text, title, self.job.get("uploader") or "")
        if not c.get("hook"):
            c.update(hook="WAIT FOR IT", category="shock")
        if not c.get("title"):                # no words heard: a plain title that differs per clip, until the AI
            at = int(peak)                    # names it from the finished clip's frames (jobs.render_one)
            when = f"{at // 3600}:{at % 3600 // 60:02d}:{at % 60:02d}" if at >= 3600 else f"{at // 60}:{at % 60:02d}"
            c["title"] = f"Huge reaction at {when}" + (f" | {title[:60]}" if title else "")
            c["needs_name"] = True
        if not c.get("description"):
            c["description"] = c["title"]
        c.update(start=round(start, 2), end=round(end, 2), score=best["score"],
                 judges={"words": words_score, "reaction": best["score"], "why": "Strong reaction"},
                 reason=f"Picked by reaction: {best.get('reason') or 'a sudden jump in loudness or chat'}")
        if auto:
            c["judges"]["why"] = "AI decides"
            c["reason"] = f"{automode.reason(ratio, rise or 0.0, None, None, said, best['score'])}. {c['reason']}"
        self._add_clip(c)
        return f"Clipped: strong reaction {best['score']}"

    def _pauses(self, lo, hi):
        """The quiet measured in the stream's sound between two stream seconds, or None when that stretch has not been
        measured (the gaps between the words are used then)."""
        if self.quiet.seconds() < min(hi, self.samples / SR) - 1:
            return None
        return self.quiet.pauses(max(0.0, lo), hi)

    def _too_much_swearing(self, start, end, verdict=None) -> bool:
        """Bad words over the studio's limit (40% of the clip by default) in this stretch: it is not clipped, and the
        activity says so in plain words. Clips asked for by name ("clip that") are always made."""
        try:
            check = jobs.swear_check(self.job, [w for w in self.words if start - 1 <= w["s"] <= end + 1], self._swear_note)
            if check and check({"start": start, "end": end}):
                if verdict is not None:
                    self._verdict(verdict, self._last_swear)
                return True
        except Exception:  # noqa: BLE001 - never stops the recording
            pass
        return False

    _last_swear = ""

    def _swear_note(self, msg):
        self._last_swear = msg
        creators.log(self.job["creator"], msg)

    def _bill_minutes(self):
        """Counts the whole minutes recorded. Nothing is charged for them (studio/credits.py)."""
        try:
            if self.ended or self.user_stopped or not self.samples:
                return
            done = int((time.time() - self.started_at) // 60)
            if done > self.billed_min:
                n = done - self.billed_min
                credits.charge_minutes(self.job["user"], n * 60, "Live recording minutes", self.job["id"],
                                       self.job.get("title") or "", once=f"live:{self.job['id']}:{done}")
                self.billed_min = done
                if credits.per_min(self.job["user"]):
                    self._out_of_credits()
        except Exception:  # noqa: BLE001 - billing never stops a recording by accident
            pass

    def _out_of_credits(self) -> bool:
        """Nothing is charged here (studio/credits.py), so this never stops a recording."""
        try:
            empty = credits.out(self.job["user"])
        except Exception:  # noqa: BLE001 - a database hiccup must not stop the recording
            return False
        if empty and not self.credits_note:
            alerts.notify(f"Recording stopped for {self.job['source']['name']}.")
            if not self.user_stopped and not self.ended:
                self.stop("Stopped.")
        self.credits_note = empty
        return empty

    def _verdict(self, v, result):
        self.verdicts.append(dict(v, result=result))
        del self.verdicts[:-6]

    CLIP_WORDS = re.compile(r"\bclip(\s+(it|that|this))?\b", re.I)
    SAID_BEFORE, SAID_AFTER, SAID_GAP = 60, 15, 45

    def _triggers(self, new_words):
        """Built in: when someone says "clip" ("clip it", "clip that"), the AI looks at that moment as soon as its
        transcript is ready; people say it right after something worth clipping. Then the creator's own trigger
        phrases from Setup, which clip straight away with no AI check."""
        for w in new_words or []:
            if self.CLIP_WORDS.search(re.sub(r"[^a-z' ]", "", w["w"].lower())) and w["s"] - self.last_said > self.SAID_GAP \
                    and not self.said:
                self.said = {"t": w["s"], "why": 'Someone said "clip"'}
                self.last_said = w["s"]
        phrases = [p.strip().lower() for p in self.settings.get("trigger_words", "").split(",") if p.strip()]
        if not phrases or not new_words:
            return
        key = [re.sub(r"[^a-z0-9']", "", w["w"].lower()) for w in new_words]
        for p in phrases:
            parts = [re.sub(r"[^a-z0-9']", "", x) for x in p.split()]
            for i in range(len(key) - len(parts) + 1):
                if key[i:i + len(parts)] == parts:
                    t = new_words[i]["s"]
                    if t - self.last_trigger > 45:
                        self.last_trigger = t
                        self.manual.append({"start": max(0.0, t - 30), "end": t + 2, "why": f'Someone said "{p}"'})

    def _manual_step(self):
        for req in [m for m in self.manual if m["end"] <= self.t_done or self.ended]:
            self.manual.remove(req)
            text = " ".join(w["w"] for w in self.words if req["start"] <= w["s"] <= req["end"])
            usage.set_context(self.job["creator"], self.job["title"] or "Live stream", self.job["id"])
            # without the AI the clip is still made, only without an AI title and hook
            c = brain.describe("" if self._out_of_credits() else text, self.job["title"], self.job["uploader"])
            c.update(start=round(req["start"], 2), end=round(min(req["end"], self.samples / SR), 2), score=0)
            if req.get("why"):
                c["reason"] = req["why"]
            self._add_clip(c)

    def _add_clip(self, c):
        self.n += 1
        c.update(id=f"clip{self.n:03d}", style=self.settings["style"], layout=self.settings["layout"],
                 status="queued", version=0, made_at=time.time())
        profanity.clean_clip_text(c, self.job.get("bleep"))   # bad words in the AI's title, hook and post text, like the captions
        with self.lock:
            self.job["clips"].append(c)
        jobs.save(self.job)
        jobs.submit_live(lambda: self._render(c))

    def _render(self, clip):
        """Runs on the render worker: copy the needed buffer pieces, then make the clip."""
        deadline = time.time() + 45
        while time.time() < deadline:
            self._scan_segments()
            if self.ended or (self.segments and self.segments[-1][2] >= clip["end"] + 1):
                break
            time.sleep(1)
        with self.lock:
            segs = [s for s in self.segments if s[2] > clip["start"] - PAD and s[1] < clip["end"] + PAD and s[0].exists()]
        if not segs or segs[0][1] > clip["start"] + 2:
            clip.update(status="error", error="That part of the stream is no longer in the buffer.")
            jobs.save(self.job)
            return
        src = self.dir / "clips" / f"{clip['id']}.src.ts"
        try:
            join_pieces([x[0] for x in segs], src)
            if clip["layout"] in ("face", "split") or "width" not in self.job:
                meta = media.probe(src, need_audio=False)
                clip["src_size"] = [meta["width"], meta["height"]]
                if "width" not in self.job:
                    self.job.update(width=meta["width"], height=meta["height"])
        except Exception as e:  # noqa: BLE001
            clip.update(status="error", error=media_safe(e))
            jobs.save(self.job)
            return
        dur = segs[-1][2] - segs[0][1]
        offset = self._align(src, segs[0][1] + self.clock_fix, dur)
        self.clock_fix = offset - segs[0][1]  # the two clocks drift ~4 s an hour; start the next clip from here
        clip.update(src=str(src), src_offset=round(offset, 2), src_end=round(offset + dur, 2))
        clip["start"] = max(clip["start"], clip["src_offset"])
        clip["end"] = min(clip["end"], clip["src_end"])
        jobs.render_one(self.job, clip, list(self.words))

    def _align(self, src, guess, dur):
        """Where `src` really starts on the transcript clock. The video pieces and the audio feed keep separate
        clocks that drift apart, so transcribe the clip's own audio and line its words up with the live words.
        Heard by the cloud speech service; on any failure the piece clock is used."""
        key = lambda w: re.sub(r"[^a-z0-9]", "", w.lower())
        try:
            wav = src.with_suffix(".wav")
            media.extract_audio(src, wav)
            with lanes.speech.turn(self.job["id"], live=False):     # after the live speech of every stream
                heard = transcribe.transcribe(media.load_audio(wav))
            wav.unlink(missing_ok=True)
            with self.lock:
                near = [w for w in self.words if guess - 15 <= w["s"] <= guess + dur + 15]
            diffs = []
            for h in heard:
                k = key(h["w"])
                if len(k) < 3:
                    continue
                m = [w["s"] for w in near if key(w["w"]) == k and abs(w["s"] - (guess + h["s"])) < 8]
                if m:
                    diffs.append(min(m, key=lambda s: abs(s - (guess + h["s"]))) - h["s"])
            if len(diffs) >= 4:
                return float(np.median(diffs))
        except Exception:  # noqa: BLE001 - fall back to the piece clock
            pass
        return guess

    def clip_last(self, seconds):
        end = self.samples / SR
        if end < 5:
            raise ValueError("Nothing has been recorded yet.")
        self.manual.append({"start": max(0.0, end - seconds), "end": end})

    def _publish(self):
        elapsed = self.samples / SR
        self._lang_setting()
        lines = transcript_lines(self.words[-400:], self.t_done, self.transcript_style())
        every = int(self._knobs().get("ai_every_min", 3)) or 3
        with self.lock:
            sec = int(elapsed)
            self.job.update(
                duration=elapsed,
                live={"elapsed": round(elapsed, 1), "buffer_sec": round(self.segments[-1][2] - self.segments[0][1]) if self.segments else 0,
                      # for keeping the page in step with the stream: when this was measured (server clock), how far
                      # the words lag behind what has been recorded, and the real time until the next AI review
                      "at": round(time.time(), 2), "heard": round(self.t_done, 1),
                      "lag": round(max(0.0, elapsed - self.t_done), 1), "reviewing": self.reviewing,
                      "next_review": None if self.user_stopped else round(max(0.0, every * 60 - (self.t_done - self.last_check)), 1),
                      "said": [{"s": round(l["s"], 1), "text": l["text"]} for l in lines],
                      "lines": [l["text"] for l in lines], "level": [round(x) for x in self.db[-60:]],
                      "chat": [self.chat.get(t, 0) for t in range(max(0, sec - 60), sec)] if self.chat_on or self.chat_total else None,
                      "checks": self.checks, "skipped": self.skipped, "tokens": self.tokens, "words": len(self.words),
                      "rejected": self.rejected, "verdicts": list(reversed(self.verdicts)),
                      "every_min": every, "clip_mode": "ai" if automode.is_ai(self.settings) else "custom",
                      "auto": None, "speech": self.speech, "lang": self.lang or None,
                      # the language: chosen ("ur") or "auto"; pinned once decided; the Roman spelling in use
                      "lang_pick": self.lang_pick, "lang_pinned": self.lang_pinned, "style": self.transcript_style(),
                      "pending_clips": len(self.manual)})
        jobs.save(self.job)

    def _analyze(self):
        cid = self.job["creator"]
        started = False
        while True:
            busy = False
            try:
                if not self.user_stopped and not self.ended:      # a recording cannot run for ever
                    if self.plan_hours is None:
                        self.plan_hours = plan_streams(self.job["user"])[2] or 0
                    if self.plan_hours and time.time() - self.started_at > self.plan_hours * 3600:
                        self.stop(f"Stopped after {self.plan_hours:g} hours, the longest one recording can run")
                    elif time.time() - self.started_at > config.MAX_LIVE_HOURS * 3600:
                        self.stop(f"Stopped after {config.MAX_LIVE_HOURS:g} hours, the longest one recording can run")
                self._bill_minutes()
                self._scan_segments()
                from . import replay
                replay.tick(self)            # every few minutes: the timeline so far, and the dull parts let go of
                busy = self._transcribe_step()
                if not started and self.samples:
                    started = True
                    self.job.update(status="live", stage="Recording")
                    creators.log(cid, f"Recording started: {self.job['title']}")
                self._manual_step()
                # Three ways the AI is asked: on the creator's schedule (every N minutes), and always, when the
                # stream suddenly gets louder or chat busier, or when someone says "clip".
                every = int(self._knobs().get("ai_every_min", 3)) or 3
                self._watch_spikes()
                sp, said = self.spike, self.said
                if self.user_stopped:
                    pass
                elif said and (self.t_done >= said["t"] + self.SAID_AFTER or (self.ended and not busy)):
                    self.said = None
                    self._ai_check((said["t"] - self.SAID_BEFORE, said["t"] + self.SAID_AFTER), said["why"])
                elif sp and (self.t_done >= sp["t"] + self.AUTO_AFTER or (self.ended and not busy)):
                    self.spike = None
                    self._ai_check((sp["t"] - self.AUTO_BEFORE, sp["t"] + self.AUTO_AFTER), "Jump: " + sp["why"])
                elif self.t_done - self.last_check >= every * 60 * lanes.ai_every_factor() or (self.ended and not busy and self.t_done > self.last_check):
                    self._ai_check()
                self._publish()
            except Exception as e:  # noqa: BLE001
                self.job["ai"]["last_error"] = str(e)[-200:]
            if (self.user_stopped and not self.manual) or (self.ended and not busy and len(self.pending) < SR * 2
                                                           and not self.manual and self._cloud is None):
                break
            if not busy:
                time.sleep(1)       # the page shows this live: a fresh snapshot every second
        failed = bool(self.job.get("error")) and not started
        quiet = bool(self.job.get("not_live")) and not started and not self.job["clips"]
        self.job.update(status="error" if failed else "done",
                        stage="Could not record" if failed else "Not recorded: the stream had already ended" if quiet else self.end_note)
        jobs.save(self.job)
        if quiet:
            creators.log(cid, "Not recorded: the stream had already ended")
        else:
            creators.log(cid, f"Recording finished ({self.end_note.lower()}): {len(self.job['clips'])} clips, "
                              f"{round(self.samples / SR / 60)} min" if not failed else f"Recording failed: {self.job['error']}")

        jobs.fire("live.ended", job=self.job)
        if quiet:
            pass                                    # no alert: nothing to fix
        elif failed:
            alerts.notify(f"recording failed for {self.job['source']['name']}: {self.job['error']}")
        else:
            alerts.notify(f"recording finished for {self.job['source']['name']}: {len(self.job['clips'])} clips, "
                          f"{round(self.samples / SR / 60)} min.")

        def cleanup():  # runs after this stream's queued renders, then frees the buffer
            if not quiet and not failed:
                from . import replay
                replay.finish(self)                 # the rest of the buffer goes into the replay first
            for f in self.buf.glob("*"):
                f.unlink(missing_ok=True)
            self.finished = True
            SESSIONS.pop(self.job["id"], None)

        after_renders(self.job, cleanup)


def recover(job):
    """After a restart: finish the clips of an interrupted recording from the stream pieces still on disk."""
    c = creators.get(job["creator"]) or dict(creators.DEFAULTS)
    s = Session(job, c)
    s.ended, s.end_note = True, "Recording stopped when Syno Clips restarted"
    s.part = len(list(s.buf.glob("p*.csv")))
    s.seg_clock = 0.0
    s.csv_seen = {}
    with s.lock:
        for i in range(1, s.part + 1):
            f = s.buf / f"p{i:02d}.csv"
            rows = [r.split(",") for r in f.read_text(encoding="utf-8", errors="ignore").splitlines() if r.count(",") >= 2]
            for name, a, b in (r[:3] for r in rows):
                try:
                    dur = max(0.0, float(b) - float(a))
                except ValueError:
                    continue
                s.segments.append((s.buf / name, s.seg_clock, s.seg_clock + dur))
                s.seg_clock += dur
            s.csv_seen[i] = len(rows)
    try:
        s.words = json.loads((s.dir / "words.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        s.words = []
    s.n = len(job["clips"])
    todo = [k for k in job["clips"] if k.get("status") == "queued"]
    for k in todo:
        jobs.submit_live(lambda k=k: s._render(k))

    def cleanup():
        from . import replay
        replay.finish(s, note="The recording was interrupted by a restart, so the replay ends there.")
        for f in s.buf.glob("*"):
            f.unlink(missing_ok=True)
        job.pop("recover", None)
        jobs.save(job)
        creators.log(job["creator"], f"Finished {len(todo)} clip(s) from a recording interrupted by a restart")

    after_renders(job, cleanup)


def after_renders(job, fn, most=3 * 3600):
    """Run `fn` once none of this recording's clips is waiting or being made (several live clips are made at once,
    so the order they were asked for no longer says when they finish). Its own thread, so it never holds a render
    worker while it waits."""
    def wait():
        end = time.time() + most
        while time.time() < end and any(k.get("status") in ("queued", "rendering") for k in list(job.get("clips") or [])):
            time.sleep(2)
        try:
            fn()
        except Exception:  # noqa: BLE001
            traceback.print_exc()
    threading.Thread(target=ctx.bind(wait), daemon=True).start()


_resuming = threading.local()       # set while recordings that ran before a restart are picked up again


def start_session(creator: dict, url=None, *, stream=None) -> dict:
    """Start recording. A recording that was already running when the server restarted, picked up again
    (_resume_recordings), goes on even if the account's Live recording tick was taken away meanwhile: work under way is
    never cut. Anything else needs the tick."""
    from . import plans
    if not getattr(_resuming, "on", False) and not plans.has(ctx.uid(), "live"):
        raise ValueError(plans.NOT_ON_PLAN.format(name="Live recording"))
    url = normalize(url or creator.get("channel") or "")
    if not re.match(r"^https?://[^/]+\.[^/]+/", url + "/"):
        raise ValueError("Add this creator's channel link first.")
    if active_for(creator["id"]):
        raise ValueError("This creator is already being recorded.")
    if not media.site_allowed(url):
        raise ValueError("Channel links must be from YouTube, Twitch, Kick or Bilibili.")
    if media.is_youtube(url) and media.youtube_paused():
        raise ValueError(media.YT_BLOCKED.replace("download videos", "record YouTube streams")
                         .replace("Upload the video file instead, or use a Twitch, Kick or Bilibili link. YouTube links",
                                  "Twitch, Kick and Bilibili streams still work. YouTube"))
    if len(active_mine()) >= plan_streams(ctx.uid())[0]:
        raise ValueError(too_many_msg(ctx.uid()))
    if len(active()) >= config.MAX_LIVE_TOTAL or (active() and load.busy()):
        raise ValueError("Syno Clips is recording as many streams as it can right now. Try again in a little while.")
    job = jobs.create({"type": "live", "url": url, "name": f"{creator['name']} live"}, {}, enqueue=False,
                      creator=creator["id"], kind="live")
    job.update(status="live", stage="Connecting to the stream")
    jobs.save(job)
    Session(job, creator, stream).start()
    jobs.fire("live.started", job=job)
    return job


def _watch_user(uid):
    """Start recording any of this user's auto-record creators who have gone live."""
    from . import profiles
    with ctx.as_user(uid):
        try:
            todo = [c for c in creators.all_creators() if c["auto_watch"] and c["channel"]]
            if not todo:
                return
        except Exception:  # noqa: BLE001
            return
        for c in todo:
            _watch_one(c)


def check_now(cid):
    """Auto-record was just turned on: look now, on a thread, instead of waiting for the next round."""
    uid = ctx.uid()

    def run():
        from . import profiles
        with ctx.as_user(uid):
            c = creators.get(cid)
            if not c or not c["auto_watch"] or not c["channel"]:
                return
            for url in c.get("channels", {}).values():
                profiles._live.pop(url.rstrip("/").lower(), None)     # a fresh answer, not one from two minutes ago
            _watch_one(c)
            profiles.refresh(cid, force=True)
    threading.Thread(target=run, daemon=True).start()


def _watch_one(c):
    """Start recording this auto-record creator if they are live on any of their channels."""
    from . import plans, profiles
    try:
        if credits.short():          # never: nothing is charged (studio/credits.py)
            return
        if not plans.has(ctx.uid(), "live"):     # the account's Live recording tick is off: no new recording
            return
        if active_for(c["id"]) or len(active_mine()) >= plan_streams(ctx.uid())[0] or len(active()) >= config.MAX_LIVE_TOTAL or (active() and load.busy()):
            return
        # the chosen channel first, then their other platforms
        urls = [c["channel"]] + [u for u in c.get("channels", {}).values() if u != c["channel"]]
        for url in urls:
            # one shared "are they live?" answer per channel, however many people follow it
            platform = profiles.platform_of(url)
            if not profiles.live_shared(platform, url).get("live"):
                continue
            stream = None
            if platform in ("YouTube", "Kick"):
                # A live status can remain cached after the stream's playlist is gone.
                if platform == "YouTube" and media.youtube_paused():
                    continue
                try:
                    stream = resolve(normalize(url))
                except NotLive:
                    continue
            start_session(c, url, stream=stream)
            where = creators.platform_key(url).title()
            creators.log(c["id"], f"Went live on {where}: recording started automatically")
            alerts.notify(f"{c['name']} went live on {where}, recording started.")
            break
    except NotLive:
        pass
    except Exception as e:  # noqa: BLE001
        creators.log(c["id"], f"Auto-record check failed: {reach.scrub(str(e))[-150:]}")


def watch_loop():
    """Every two minutes, start recording any creator set to auto-record who has gone live. Covers every user,
    several at a time, so the round stays short however many accounts there are."""
    from concurrent.futures import ThreadPoolExecutor
    time.sleep(20)
    pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="watch")
    while True:
        t0 = time.time()
        try:
            list(pool.map(_watch_user, auth.user_ids()))
        except Exception:  # noqa: BLE001
            pass
        time.sleep(max(15, 120 - (time.time() - t0)))


def _resume_recordings(paused):
    """Recordings that were running when the server stopped: start recording the same channel again, if the
    stream is still on. Tried for a few minutes, since the server may come back a little before the network."""
    time.sleep(10)
    for _ in range(6):
        left = []
        for uid, cid, url in paused:
            with ctx.as_user(uid):
                try:
                    c = creators.get(cid)
                    if not c or active_for(cid):
                        continue
                    try:
                        resolve(normalize(url))  # raises NotLive if the stream has ended: no empty recording is made
                    except NotLive as e:
                        if not upcoming(e):
                            raise
                        # announced and not started yet: the recording was waiting for it before the restart,
                        # and waits again (the session checks every minute)
                    _resuming.on = True
                    try:
                        start_session(c, url)
                    finally:
                        _resuming.on = False
                    creators.log(cid, "Recording picked up again after a server update")
                except NotLive:
                    continue                  # the stream ended while the server was away
                except Exception:  # noqa: BLE001 - try again shortly
                    left.append((uid, cid, url))
        if not left:
            return
        paused = left
        time.sleep(30)


def start():
    paused = []
    for j in jobs.all_jobs():
        if j.get("recover"):
            with ctx.as_user(j["user"]):
                recover(j)
        if j.get("was_live") and j.get("creator"):
            paused.append((j["user"], j["creator"], j["source"]["url"]))
            j.pop("was_live", None)
            jobs.save(j)
    if paused:
        threading.Thread(target=_resume_recordings, args=(paused,), daemon=True).start()
    threading.Thread(target=watch_loop, daemon=True).start()
