"""Speech to text on this server, with no cloud service and no key: used only when no cloud speech service is switched
on (Settings, Models).

Two engines, chosen in Settings, Models (or SYNOFEX_LOCAL_STT in .env):

    parakeet   NVIDIA Parakeet TDT 0.6B v3, through onnx-asr (in requirements.txt). 25 European languages, English
               among them. It does NOT understand Hindi, Urdu or other South Asian languages: a video known to be in
               one of those is refused with a plain message instead of getting wrong captions. About 670 MB.
    whisper    OpenAI Whisper through faster-whisper. Understands Hindi, Urdu and about 100 other languages, and is
               slower on a processor. NOT in requirements.txt: whoever wants it installs it (see below).

Neither model is downloaded while a video waits. They are fetched once with a command, into the data folder
(<data>/models/stt/), which the app and the worker share:

    python -m studio.local_asr fetch parakeet
    pip install faster-whisper && python -m studio.local_asr fetch whisper [tiny|base|small|medium|large-v3-turbo]

With Docker:  docker compose -f docker-compose.local.yml exec app python -m studio.local_asr fetch parakeet
Whisper with Docker: WITH_WHISPER=1 in .env, then docker compose -f docker-compose.local.yml up -d --build, then
              docker compose -f docker-compose.local.yml exec app python -m studio.local_asr fetch whisper small

Words come back as [{'w': word, 's': start_sec, 'e': end_sec}, ...], the same as from the cloud service."""
import json
import re
import sys
import threading
import time

import numpy as np

from . import atomic, config, processing

SR = 16000
ENGINES = {"parakeet": "Parakeet (NVIDIA, on this server)", "whisper": "Whisper (on this server)"}
PARAKEET_MODEL = "nemo-parakeet-tdt-0.6b-v3"
# the languages Parakeet v3 was trained on (its model card); anything else goes to Whisper or a cloud service
PARAKEET_LANGS = {"bg", "hr", "cs", "da", "nl", "en", "et", "fi", "fr", "de", "el", "hu", "it", "lv", "lt", "mt", "pl",
                  "pt", "ro", "sk", "sl", "es", "sv", "ru", "uk"}
WHISPER_SIZES = ("tiny", "base", "small", "medium", "large-v3-turbo")
WHISPER_DEFAULT = "small"
PIECE_LO, PIECE_HI = 12.0, 24.0        # Parakeet hears up to about half a minute at a time: cut at quiet moments
_lock = threading.Lock()
_models: dict = {}                      # engine (and size) -> the loaded model, kept for the next video
_turns = threading.BoundedSemaphore(max(1, int(config.env("SYNOFEX_LOCAL_STT_INFLIGHT", "1"))))   # at once, on this machine


class LocalError(RuntimeError):
    """The local engine cannot hear this audio: not chosen, not installed, not downloaded, or not its language."""


# ---------------------------------------------------------------- settings
def _file():
    return config.DATA_DIR / "local_stt.json"


def models_dir():
    return config.DATA_DIR / "models" / "stt"


def _saved() -> dict:
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    return data if isinstance(data, dict) else {}


def settings() -> dict:
    """{"engine": "" | "parakeet" | "whisper", "whisper_model": size}: what the owner saved, or else .env."""
    d = _saved()
    engine = str(d["engine"] if "engine" in d else config.env("SYNOFEX_LOCAL_STT", "")).strip().lower()
    size = str(d.get("whisper_model") or config.env("SYNOFEX_WHISPER_MODEL", WHISPER_DEFAULT)).strip()
    return {"engine": engine if engine in ENGINES else "", "whisper_model": size if size in WHISPER_SIZES else WHISPER_DEFAULT}


def save(engine: str, whisper_model: str = None) -> dict:
    engine = str(engine or "").strip().lower()
    if engine and engine not in ENGINES:
        raise ValueError("Choose Parakeet, Whisper or Off.")
    cur = settings()
    size = str(whisper_model or cur["whisper_model"]).strip()
    if size not in WHISPER_SIZES:
        raise ValueError("Choose one of the Whisper sizes in the list.")
    atomic.write_json(_file(), {"engine": engine, "whisper_model": size}, indent=1)
    return public()


# ---------------------------------------------------------------- is it there?
def _parakeet_dir():
    return models_dir() / "parakeet-tdt-0.6b-v3-int8"


def _whisper_dir():
    return models_dir() / "whisper"


def installed(engine: str) -> bool:
    """Is the engine's Python package on this server?"""
    try:
        if engine == "parakeet":
            import onnx_asr  # noqa: F401
        elif engine == "whisper":
            import faster_whisper  # noqa: F401
        else:
            return False
        return True
    except ImportError:
        return False


def _parakeet_files() -> bool:
    d = _parakeet_dir()
    return d.is_dir() and any(d.glob("encoder*.onnx")) and any(d.glob("decoder*.onnx")) and (d / "vocab.txt").is_file()


def _whisper_files(size: str) -> bool:
    d = _whisper_dir()
    return d.is_dir() and any(d.glob(f"*{re.sub(r'[^a-z0-9]+', '?', size)}*/**/model.bin"))


def downloaded(engine: str, size: str = None) -> bool:
    if engine == "parakeet":
        return _parakeet_files()
    if engine == "whisper":
        return _whisper_files(size or settings()["whisper_model"])
    return False


def command(engine: str, size: str = None) -> str:
    """The command that gets this engine ready, as Settings shows it."""
    if engine == "parakeet":
        return "python -m studio.local_asr fetch parakeet"
    size = size or settings()["whisper_model"]
    return (("" if installed("whisper") else "pip install faster-whisper && ")
            + f"python -m studio.local_asr fetch whisper {size}")


def ready() -> bool:
    """Chosen, installed and downloaded: it can hear audio now."""
    s = settings()
    return bool(s["engine"]) and installed(s["engine"]) and downloaded(s["engine"], s["whisper_model"])


def label() -> str:
    s = settings()
    if not s["engine"]:
        return ""
    return "Parakeet TDT 0.6B v3" if s["engine"] == "parakeet" else f"Whisper {s['whisper_model']}"


def public() -> dict:
    s = settings()
    return {**s, "ready": ready(), "label": label(),
            "engines": [{"id": k, "label": v, "installed": installed(k),
                         "downloaded": downloaded(k, s["whisper_model"]), "command": command(k, s["whisper_model"])}
                        for k, v in ENGINES.items()],
            "whisper_sizes": list(WHISPER_SIZES), "parakeet_languages": sorted(PARAKEET_LANGS)}


def why_not(language: str = "") -> str:
    """A plain sentence on why the local engine cannot hear this audio, or "" when it can."""
    s = settings()
    if not s["engine"]:
        return ""
    if not installed(s["engine"]):
        return f"The local {s['engine'].title()} engine is not installed. On the server run: {command(s['engine'])}"
    if not downloaded(s["engine"], s["whisper_model"]):
        return f"The local {s['engine'].title()} model is not downloaded yet. On the server run: {command(s['engine'])}"
    lang = str(language or "").split("-")[0].lower()
    if s["engine"] == "parakeet" and lang and lang not in PARAKEET_LANGS:
        return ("Parakeet does not understand this video's language. Choose Whisper in Settings, Models, "
                "or switch on a cloud speech service.")
    return ""


def can_hear(language: str = "") -> bool:
    return ready() and not why_not(language)


# ---------------------------------------------------------------- loading
def _load():
    s = settings()
    key = (s["engine"], s["whisper_model"] if s["engine"] == "whisper" else "")
    with _lock:
        if key in _models:
            return s["engine"], _models[key]
        if s["engine"] == "parakeet":
            import onnx_asr
            m = onnx_asr.load_model(PARAKEET_MODEL, str(_parakeet_dir()), quantization="int8").with_timestamps()
        elif s["engine"] == "whisper":
            from faster_whisper import WhisperModel
            m = WhisperModel(s["whisper_model"], device="cpu", compute_type="int8", download_root=str(_whisper_dir()),
                             local_files_only=True)
        else:
            raise LocalError("No local speech engine is chosen.")
        _models.clear()                   # one model in memory at a time
        _models[key] = m
        return s["engine"], m


# ---------------------------------------------------------------- hearing
def _chunks(audio: np.ndarray, lo=PIECE_LO, hi=PIECE_HI):
    """Split at the quietest point between lo and hi seconds so words are not cut in half."""
    hop = 800                            # 50 ms frames
    n = len(audio)
    frames = n // hop
    if frames == 0:
        return
    x = audio[: frames * hop].reshape(frames, hop).astype(np.float32)
    rms = np.sqrt((x ** 2).mean(axis=1))
    pos = 0
    while pos < n:
        if n - pos <= hi * SR:
            yield pos, n
            return
        a, b = (pos + int(lo * SR)) // hop, min(frames - 1, (pos + int(hi * SR)) // hop)
        cut = (a + int(np.argmin(rms[a:b + 1]))) * hop + hop // 2
        yield pos, cut
        pos = cut


def _parakeet_words(res, offset: float, length: float) -> list:
    """Parakeet's pieces of words (each with the second it starts) joined into whole words. A piece that begins with
    a space starts a new word; a word ends where the next one starts (the last one at the end of the piece)."""
    words = []
    for tok, t in zip(list(res.tokens or []), list(res.timestamps or [])):
        tok = str(tok)
        if not tok:
            continue
        if tok[0].isspace() or not words:
            text = tok.strip()
            if text:
                words.append({"w": text, "s": round(offset + float(t), 2), "e": round(offset + float(t), 2)})
        else:
            words[-1]["w"] += tok
    for i, w in enumerate(words):
        nxt = words[i + 1]["s"] if i + 1 < len(words) else offset + length
        w["e"] = round(max(w["s"] + 0.08, min(nxt, w["s"] + 1.5)), 2)
    return [w for w in words if re.search(r"\w", w["w"])]


def transcribe(audio: np.ndarray, on_progress=None, language: str = None) -> tuple:
    """Hear the whole audio (16 kHz mono float32) with the chosen engine: (words, language code or "")."""
    reason = why_not(language or "")
    if reason or not ready():
        raise LocalError(reason or "No local speech engine is ready.")
    audio = np.asarray(audio, dtype=np.float32)
    lang = str(language or "").split("-")[0].lower()
    with _turns:
        engine, m = _load()
        if engine == "whisper":
            return _whisper(m, audio, on_progress, lang)
        words, pieces = [], list(_chunks(audio))
        for i, (a, b) in enumerate(pieces):
            processing.check()
            res = m.recognize(audio[a:b], sample_rate=SR)
            words += _parakeet_words(res, a / SR, (b - a) / SR)
            if on_progress:
                on_progress((i + 1) / max(1, len(pieces)))
        return words, lang


def _whisper(m, audio, on_progress, lang) -> tuple:
    segments, info = m.transcribe(audio, language=lang or None, word_timestamps=True, vad_filter=True,
                                  condition_on_previous_text=False)
    total = max(0.01, len(audio) / SR)
    words = []
    for seg in segments:
        processing.check()
        for w in seg.words or []:
            text = str(w.word or "").strip()
            if text and re.search(r"\w", text):
                words.append({"w": text, "s": round(float(w.start), 2), "e": round(float(w.end), 2)})
        if on_progress:
            on_progress(min(1.0, float(seg.end) / total))
    return words, lang or str(getattr(info, "language", "") or "")


# ---------------------------------------------------------------- downloading (a command, never during a video)
def fetch(engine: str, size: str = None) -> str:
    if engine == "parakeet":
        if not installed("parakeet"):
            raise LocalError("onnx-asr is not installed: pip install -r requirements.txt")
        import onnx_asr
        _parakeet_dir().mkdir(parents=True, exist_ok=True)
        onnx_asr.load_model(PARAKEET_MODEL, str(_parakeet_dir()), quantization="int8")
        return str(_parakeet_dir())
    if engine == "whisper":
        size = size or settings()["whisper_model"]
        if size not in WHISPER_SIZES:
            raise LocalError("Whisper sizes: " + ", ".join(WHISPER_SIZES))
        if not installed("whisper"):
            raise LocalError("faster-whisper is not installed: pip install faster-whisper")
        from faster_whisper import WhisperModel
        _whisper_dir().mkdir(parents=True, exist_ok=True)
        WhisperModel(size, device="cpu", compute_type="int8", download_root=str(_whisper_dir()))
        return str(_whisper_dir())
    raise LocalError("Engines: parakeet, whisper")


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) < 2 or argv[0] != "fetch" or argv[1] not in ENGINES:
        print("Use:  python -m studio.local_asr fetch parakeet\n"
              "      python -m studio.local_asr fetch whisper [" + "|".join(WHISPER_SIZES) + "]")
        return 2
    t = time.time()
    try:
        where = fetch(argv[1], argv[2] if len(argv) > 2 else None)
    except Exception as e:  # noqa: BLE001
        print(f"Not downloaded: {e}")
        return 1
    print(f"{argv[1].title()} is ready in {where} ({time.time() - t:.0f} s). Choose it in Settings, Models.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
