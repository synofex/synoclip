"""Sound effects in clips: a short whoosh on a cut, a soft pop when the title appears or a key word is zoomed in on.

The sounds are made once with ElevenLabs' sound effects service (the owner's ElevenLabs key, the same one dubbing
uses), when "Make the sound effects" is pressed in Settings, Sounds. They are kept in the data folder
(sfx/), levelled once so every effect sits the same distance under the voice, and reused for every clip: making a
clip never calls ElevenLabs. On a paid ElevenLabs plan the sounds may be used commercially; check ElevenLabs' terms.

Where they go is decided from what the clip already has (studio/render.py): the title at the start, the zoom punches
on jump cuts, the pushes on key words. Never two effects closer than timing.SFX_MIN_GAP, and never more than one every
few seconds, so a clip gets a little punch and never a sound-effect soup."""
import json
import subprocess
import threading
import time
from pathlib import Path

from . import atomic, config, media, timing

# kind -> (what ElevenLabs is asked for, seconds). Made once, kept, reused: clips never call ElevenLabs.
# The first three are placed by themselves (plan()); the rest are in the library for the editor and later uses.
LIBRARY = {
    "whoosh": ("A short, clean cinematic whoosh transition, fast air swipe, no music, no voice", 0.8),
    "pop": ("A soft, satisfying UI pop, short bubbly click for a title appearing, no music", 0.5),
    "hit": ("A punchy deep bass hit for emphasis in a short video, tight and short, no music", 0.9),
    "swoosh": ("A soft, light swoosh for a quick text or caption slide, subtle and short, no music", 0.6),
    "riser": ("A short tension riser building up for two seconds, cinematic, ends abruptly, no music", 2.0),
    "boom": ("A big cinematic boom impact with a deep sub bass tail, for a dramatic reveal, no music", 1.6),
    "ding": ("A bright notification ding, clean bell chime, short, no music", 0.7),
    "glitch": ("A short digital glitch stutter sound effect, electronic, for a jump cut, no music", 0.6),
    "scratch": ("A short vinyl record scratch, comedic 'wait what' moment, no music", 0.7),
    "click": ("A crisp mouse click or camera shutter click, very short, no music", 0.3),
    "tick": ("Three fast clock ticks for suspense, short, no music", 1.0),
    "cash": ("A cash register cha-ching sound, short and bright, no music", 1.0),
}
VARIANTS = 3
LEVEL_LUFS = -22.0              # every effect levelled to this once; the voice is at about -14, so 6 to 10 dB below it
MAX_PER_10S = 3                 # never more than this many effects in any ten seconds
_lock = threading.Lock()
_state = {"making": False, "error": None, "at": 0.0}


def folder() -> Path:
    return config.DATA_DIR / "sfx"


def files(kind: str) -> list:
    return sorted(folder().glob(f"{kind}-*.wav"))


AUTO = ("whoosh", "pop")       # the kinds clips use by themselves; without these, clips are made without effects


def ready() -> bool:
    """Is there at least one sound of each kind clips use by themselves?"""
    return all(files(k) for k in AUTO)


def add(kind: str, data: bytes, name: str = "") -> dict:
    """A sound the owner uploaded (one they picked on ElevenLabs' site, or any sound they may use): checked, trimmed,
    levelled like the made ones, and kept as the next variant of its kind."""
    if kind not in LIBRARY:
        raise ValueError("Pick one of the kinds in the list.")
    if not data or len(data) > 8 * 1024 * 1024:
        raise ValueError("A sound effect file must be under 8 MB.")
    folder().mkdir(parents=True, exist_ok=True)
    raw = folder() / f"upload-{time.time_ns()}.bin"
    raw.write_bytes(data)
    try:
        if media.is_playlist(raw):
            raise ValueError("That file isn't a sound file.")
        n = 1 + max((int(f.stem.rsplit("-", 1)[1]) for f in files(kind) if f.stem.rsplit("-", 1)[1].isdigit()), default=0)
        out = folder() / f"{kind}-{n}.wav"
        try:
            _level(raw, out)
        except Exception:  # noqa: BLE001
            out.unlink(missing_ok=True)
            raise ValueError("That file couldn't be read as a sound.")
        if _seconds(out) > 4.0:
            out.unlink(missing_ok=True)
            raise ValueError("Sound effects for clips are short: up to 4 seconds after the silence is trimmed.")
    finally:
        raw.unlink(missing_ok=True)
    return status()


def remove(kind: str, n: int) -> dict:
    f = folder() / f"{kind}-{int(n)}.wav"
    if kind in LIBRARY and f.is_file():
        f.unlink()
    return status()


def _seconds(f) -> float:
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(f)],
                           capture_output=True, text=True, creationflags=media.NO_WINDOW)
        return float((r.stdout or "0").strip() or 0)
    except (OSError, ValueError):
        return 0.0


def _about(prompt: str) -> str:
    """The sound's description for Settings: the whole prompt without the trailing "no music, no voice"."""
    parts = [p.strip() for p in prompt.split(",")]
    while parts and parts[-1].lower().startswith("no "):
        parts.pop()
    return ", ".join(parts)


def status() -> dict:
    return {"ready": ready(), "have": {k: len(files(k)) for k in LIBRARY}, "want": VARIANTS, "auto": list(AUTO),
            "kinds": [{"id": k, "about": _about(v[0])} for k, v in LIBRARY.items()],
            "files": {k: [int(f.stem.rsplit("-", 1)[1]) for f in files(k) if f.stem.rsplit("-", 1)[1].isdigit()] for k in LIBRARY},
            "making": _state["making"], "error": _state["error"]}


def _level(raw: Path, out: Path):
    """Trim the silence around the sound, make it mono 48 kHz and level it to LEVEL_LUFS."""
    media.run(["ffmpeg", "-y", "-v", "error", "-i", str(raw), "-af",
               "silenceremove=start_periods=1:start_threshold=-50dB,areverse,silenceremove=start_periods=1:start_threshold=-50dB,areverse,"
               f"loudnorm=I={LEVEL_LUFS}:TP=-3:LRA=11,afade=t=out:st=0:d=0.01:curve=tri,aresample=48000",
               "-ac", "1", "-ar", "48000", str(out)])


def make(key: str = None) -> dict:
    """Make the missing sounds with ElevenLabs (the owner's key). Runs on its own thread; status() says how it went."""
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
            for kind, (prompt, secs) in LIBRARY.items():
                for i in range(1, VARIANTS + 1):
                    out = folder() / f"{kind}-{i}.wav"
                    if out.is_file():
                        continue
                    r = dub._http("POST", "/sound-generation", key=key, timeout=90,
                                  json={"text": prompt, "duration_seconds": secs, "prompt_influence": 0.6})
                    raw = folder() / f"{kind}-{i}.raw.mp3"
                    raw.write_bytes(r.content)
                    try:
                        _level(raw, out)
                    finally:
                        raw.unlink(missing_ok=True)
            atomic.write_json(folder() / "about.json", {"made": time.time(), "by": "ElevenLabs sound effects",
                                                        "prompts": {k: v[0] for k, v in LIBRARY.items()}})
        except Exception as e:  # noqa: BLE001 - said in Settings, never raised into a request
            _state["error"] = str(e)[:300]
        finally:
            _state["making"] = False

    threading.Thread(target=run, daemon=True, name="sfx").start()
    return status()


def plan(dur: float, hook: bool, zooms: list, jumps: list) -> list:
    """Where effects go in a finished clip: [(seconds, kind)]. `zooms`: the zoom plan (seconds, scale, "push"/"punch"),
    `jumps`: the jump cuts (seconds). Earlier and stronger reasons win a crowded spot."""
    want = []
    if hook:
        want.append((0.05, "pop", 3))                       # the title appearing
    for t, _z, how in zooms or []:
        want.append((t - timing.WHOOSH_LEAD, "whoosh", 2) if how == "punch" else (t, "pop", 1))
    zoomed = {round(t, 1) for t, _z, how in zooms or [] if how == "punch"}
    for t in jumps or []:
        if round(t, 1) not in zoomed:
            want.append((t - timing.WHOOSH_LEAD, "whoosh", 2))
    out = []
    for t, kind, _rank in sorted(want, key=lambda x: (-x[2], x[0])):
        if t < 0 or t > dur - 0.4:
            continue
        if any(abs(t - u) < timing.SFX_MIN_GAP for u, _k in out):
            continue
        if sum(1 for u, _k in out if abs(t - u) < 5) >= MAX_PER_10S - 1:
            continue
        out.append((round(t, 3), kind))
    return sorted(out)


def inputs(spots: list) -> list:
    """The sound file for each spot (alternating between the variants of a kind), or [] when the library is missing."""
    if not spots or not ready():
        return []
    used, out = {}, []
    for t, kind in spots:
        fs = files(kind)
        n = used.get(kind, 0)
        used[kind] = n + 1
        out.append((t, fs[n % len(fs)]))
    return out


def graph(spots: list, ain: str, aout: str, first_input: int, channels: int = 2) -> tuple:
    """ffmpeg steps that lay the effects over the sound `ain`: (filter text, extra inputs). Each effect is delayed to
    its moment and mixed in at its own level (already levelled when it was made). The voice is not changed at all:
    the effects take the voice's channel layout (`channels`), never the other way round, because turning a mono voice
    into stereo for the mix makes ffmpeg lower it by 3 dB."""
    items = inputs(spots)
    if not items:
        return f"[{ain}]anull[{aout}]", []
    mono = channels == 1
    spread = "anull" if mono else "pan=stereo|c0=c0|c1=c0"      # the mono effect equally in both, at full level
    extra, g, labels = [], "", []
    for i, (t, f) in enumerate(items):
        extra += ["-i", str(f)]
        ms = int(round(t * 1000))
        g += f"[{first_input + i}:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=mono,{spread},adelay={ms}|{ms}[fx{i}];"
        labels.append(f"[fx{i}]")
    lay = "mono" if mono else "stereo"
    g += f"[{ain}]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts={lay}[fxv];"
    g += f"[fxv]{''.join(labels)}amix=inputs={len(items) + 1}:normalize=0:duration=first:dropout_transition=0[{aout}]"
    return g, extra


def about() -> dict:
    try:
        return json.loads((folder() / "about.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
