"""Background music in clips: a quiet music bed under the voice, picked by mood.

The tracks are a small library kept in the data folder (music/), a few per mood. The owner fills it in
Settings, Sounds, either by uploading tracks they may use (MP3, WAV or M4A, 10 seconds to 4 minutes) or by pressing
"Make the missing tracks", which asks ElevenLabs' music service once per missing mood with the owner's ElevenLabs key
(the same key dubbing and the sound effects use). Every track is levelled once when it is added, so every mood sits the
same distance under the voice. Making a clip never calls ElevenLabs: it only reads this library. On a paid ElevenLabs
plan the music may be used commercially; check ElevenLabs' terms.

In a clip (studio/render.py) the track is looped or trimmed to the clip's length, fades in and out, and goes quieter
by itself whenever someone speaks ("ducking"), so the words always stay clear. The voice itself is never changed.
A mood with no track in the library simply means no music: never an error."""
import hashlib
import json
import subprocess
import threading
import time
from pathlib import Path

from . import atomic, config, media, timing

# mood -> what ElevenLabs is asked for. Instrumental only: words in the music would fight the voice.
MOODS = {
    "chill": "Calm lo-fi hip hop beat, soft keys and mellow drums, relaxed, instrumental, no vocals, loopable background music",
    "upbeat": "Bright upbeat pop background track, light claps and plucky synths, positive energy, instrumental, no vocals",
    "hype": "High energy trap beat for gaming highlights, punchy 808s and hi-hats, intense, instrumental, no vocals",
    "dramatic": "Dramatic cinematic tension music, low strings and slow pulse, suspenseful, instrumental, no vocals",
    "funny": "Playful quirky comedic background music, bouncy pizzicato and light percussion, silly, instrumental, no vocals",
}
NAMES = {"chill": "Chill", "upbeat": "Upbeat", "hype": "Hype", "dramatic": "Dramatic", "funny": "Funny"}

# "Auto" picks the mood from what kind of moment the clip is (the AI's category, studio/brain.py CATEGORIES).
BY_CATEGORY = {"funny": "funny", "fail": "funny", "clutch": "hype", "shock": "hype", "rage": "dramatic",
               "take": "upbeat", "tip": "upbeat", "story": "chill", "insight": "chill", "other": "upbeat"}
AUTO_FALLBACK = ("upbeat", "chill")    # "Auto" with no track for its mood: one of these neutral moods, if there is one

MIN_SECONDS, MAX_SECONDS = 10.0, 240.0  # a track shorter than this loops too often; longer is just a big file
MAX_BYTES = 50 * 1024 * 1024
MAKE_SECONDS = 60                       # how long a track made with ElevenLabs is (it is looped in longer clips)

# How loud the music is kept. Under speech it is pushed down a further DUCK_DB (sidechaincompress), which puts it
# timing.MUSIC_UNDER_VOICE_DB below the voice (the voice is levelled to timing.LOUD_TARGET_LUFS). In a pause the
# ducking lets go and the music comes back up to LEVEL_LUFS, still well under where the voice was.
DUCK_DB = 8.0
LEVEL_LUFS = timing.LOUD_TARGET_LUFS - timing.MUSIC_UNDER_VOICE_DB + DUCK_DB
DUCK_THRESHOLD_DB = -30.0               # the voice louder than this starts pushing the music down...
DUCK_RATIO = 2.0                        # ...by half of how far above it the voice is (about DUCK_DB for normal speech)

_lock = threading.Lock()
_state = {"making": False, "error": None, "at": 0.0}


def folder() -> Path:
    return config.DATA_DIR / "music"


def files(mood: str) -> list:
    return sorted(folder().glob(f"{mood}-*.m4a"), key=lambda f: _num(f))


def _num(f: Path) -> int:
    tail = f.stem.rsplit("-", 1)[-1]
    return int(tail) if tail.isdigit() else 0


def clean(value, allow_auto=True) -> str:
    """A music choice as it is kept: "" (no music), "auto" or one of the moods. Anything else counts as no music."""
    v = str(value or "").strip().lower()
    if v == "auto" and allow_auto:
        return "auto"
    return v if v in MOODS else ""


def mood_for(choice: str, category: str = "") -> str:
    """The mood a clip gets: the chosen one, or for "auto" the one that suits the clip's category. "" for no music."""
    choice = clean(choice)
    if choice != "auto":
        return choice if choice and files(choice) else ""
    want = BY_CATEGORY.get(str(category or "other").lower(), "upbeat")
    for m in (want, *AUTO_FALLBACK):
        if files(m):
            return m
    return ""


def pick(choice: str, category: str = "", seed: str = "") -> Path | None:
    """The track for one clip, or None (no music chosen, or none in the library for that mood). Clips of one video
    take different tracks of the same mood, chosen by the clip's name, so the same clip always gets the same one."""
    mood = mood_for(choice, category)
    fs = files(mood) if mood else []
    if not fs:
        return None
    n = int(hashlib.sha1(str(seed).encode("utf-8")).hexdigest()[:8], 16)
    return fs[n % len(fs)]


def add(mood: str, data: bytes, name: str = "") -> dict:
    """A track the owner uploaded: checked, levelled and kept as the next track of its mood."""
    if mood not in MOODS:
        raise ValueError("Pick one of the moods in the list.")
    if not data or len(data) > MAX_BYTES:
        raise ValueError("A music file must be under 50 MB.")
    folder().mkdir(parents=True, exist_ok=True)
    raw = folder() / f"upload-{time.time_ns()}.bin"
    raw.write_bytes(data)
    try:
        if media.is_playlist(raw):
            raise ValueError("That file isn't a music file.")
        secs = _seconds(raw)
        if secs <= 0:
            raise ValueError("That file couldn't be read as music.")
        if secs < MIN_SECONDS or secs > MAX_SECONDS + 0.5:
            raise ValueError("A music track must be between 10 seconds and 4 minutes long.")
        out = folder() / f"{mood}-{1 + max((_num(f) for f in files(mood)), default=0)}.m4a"
        try:
            _level(raw, out)
        except Exception:  # noqa: BLE001
            out.unlink(missing_ok=True)
            raise ValueError("That file couldn't be read as music.")
        if _seconds(out) < MIN_SECONDS - 0.5:      # mostly silence: nothing left once the quiet ends were trimmed
            out.unlink(missing_ok=True)
            raise ValueError("That track is mostly silence.")
    finally:
        raw.unlink(missing_ok=True)
    return status()


def remove(mood: str, n: int) -> dict:
    f = folder() / f"{mood}-{int(n)}.m4a"
    if mood in MOODS and f.is_file():
        f.unlink()
    return status()


def _seconds(f) -> float:
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(f)],
                           capture_output=True, text=True, creationflags=media.NO_WINDOW, timeout=60)
        return float((r.stdout or "0").strip() or 0)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0.0


def _level(raw: Path, out: Path):
    """Trim the silence at both ends, make it stereo 48 kHz, level it to LEVEL_LUFS and keep it as AAC (small)."""
    media.run(["ffmpeg", "-y", "-v", "error", "-i", str(raw), "-vn", "-sn", "-dn", "-af",
               "silenceremove=start_periods=1:start_threshold=-50dB,areverse,silenceremove=start_periods=1:start_threshold=-50dB,areverse,"
               f"loudnorm=I={LEVEL_LUFS:g}:TP=-6:LRA=11,aresample=48000",
               "-ac", "2", "-ar", "48000", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out)], timeout=600)


def status() -> dict:
    return {"ready": any(files(m) for m in MOODS), "have": {m: len(files(m)) for m in MOODS},
            "moods": [{"id": m, "name": NAMES[m], "about": MOODS[m].split(",")[0]} for m in MOODS],
            "files": {m: [_num(f) for f in files(m)] for m in MOODS},
            "min": int(MIN_SECONDS), "max": int(MAX_SECONDS),
            "making": _state["making"], "error": _state["error"]}


def make(key: str = None) -> dict:
    """Make one track for every mood that has none, with ElevenLabs' music service (the owner's key). Runs on its own
    thread; status() says how it went. Moods that already have a track are left alone."""
    from . import dub
    key = key or dub.settings()["api_key"]
    if not key:
        raise ValueError("Add the ElevenLabs key first (Settings, Dubbing).")
    with _lock:
        if _state["making"]:
            return status()
        _state.update(making=True, error=None, at=time.time())

    def run():
        try:
            folder().mkdir(parents=True, exist_ok=True)
            for mood, prompt in MOODS.items():
                if files(mood):
                    continue
                r = dub._http("POST", "/music", key=key, timeout=300,
                              json={"prompt": prompt, "music_length_ms": MAKE_SECONDS * 1000, "model_id": "music_v1",
                                    "force_instrumental": True})
                raw = folder() / f"{mood}-made.raw.mp3"
                raw.write_bytes(r.content)
                try:
                    _level(raw, folder() / f"{mood}-1.m4a")
                finally:
                    raw.unlink(missing_ok=True)
            atomic.write_json(folder() / "about.json", {"made": time.time(), "by": "ElevenLabs music", "prompts": MOODS})
        except Exception as e:  # noqa: BLE001 - said in Settings, never raised into a request
            _state["error"] = str(e)[:300]
        finally:
            _state["making"] = False

    threading.Thread(target=run, daemon=True, name="music").start()
    return status()


def graph(track, ain: str, aout: str, first_input: int, channels: int = 2, length: float = 0.0) -> tuple:
    """ffmpeg steps that lay the music bed `track` under the sound `ain`: (filter text, extra inputs). The track is
    looped and cut to `length` seconds, fades in and out, and is pushed down while the voice speaks (the voice drives
    a sidechain compressor on the music). The voice is not changed at all: the music takes the voice's channel layout
    (`channels`), never the other way round, and the two are added without any level change (as in studio/sfx.py)."""
    if not track or length <= 0.5:
        return f"[{ain}]anull[{aout}]", []
    lay = "mono" if channels == 1 else "stereo"
    fmt = f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts={lay}"
    fade_in = min(timing.MUSIC_FADE_IN, length / 4)
    fade_out = min(timing.MUSIC_FADE_OUT, length / 4)
    thr = 10 ** (DUCK_THRESHOLD_DB / 20)
    i = first_input
    g = (f"[{i}:a]{fmt},atrim=0:{length:.3f},asetpts=N/SR/TB,"
         f"afade=t=in:st=0:d={fade_in:.3f},afade=t=out:st={max(0.0, length - fade_out):.3f}:d={fade_out:.3f}[mus];"
         f"[{ain}]{fmt},asplit=2[mvo][msc];"
         f"[mus][msc]sidechaincompress=threshold={thr:.5f}:ratio={DUCK_RATIO:g}:attack={timing.MUSIC_DUCK_ATTACK_MS}:"
         f"release={timing.MUSIC_DUCK_RELEASE_MS}:makeup=1[mdk];"
         f"[mvo][mdk]amix=inputs=2:normalize=0:duration=first:dropout_transition=0[{aout}]")
    return g, ["-stream_loop", "-1", "-i", str(track)]


def about() -> dict:
    try:
        return json.loads((folder() / "about.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
