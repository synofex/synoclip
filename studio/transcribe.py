"""Speech to text with word timestamps.

Speech is turned into words by the cloud speech service chosen in the dashboard (studio/cloud_asr.py: Groq,
OpenAI or xAI, with up to three spare services that take over when it fails). When no cloud service is switched on, the
 speech model on this server is used if the owner chose one
(studio/local_asr.py: Parakeet or Whisper). A YouTube video usually needs none of this: YouTube's own transcript is
read first (studio/media.py).

When nothing can hear the audio, NoSpeech is raised with a plain explanation, so the person knows what to do."""
import numpy as np

from . import cloud_asr, local_asr, processing


class NoSpeech(RuntimeError):
    """Speech could not be turned into words: no cloud speech service is switched on, it is not answering, or the
    account has no credits left for it."""


def _chunks(audio: np.ndarray, lo=12.0, hi=24.0):
    """Split at the quietest point between lo and hi seconds so words are not cut in half."""
    sr, hop = 16000, 800  # 50 ms frames
    n = len(audio)
    frames = n // hop
    if frames == 0:
        return
    x = audio[: frames * hop].reshape(frames, hop).astype(np.float32)
    rms = np.sqrt((x ** 2).mean(axis=1))
    pos = 0
    while pos < n:
        if n - pos <= hi * sr:
            yield pos, n
            return
        a, b = (pos + int(lo * sr)) // hop, (pos + int(hi * sr)) // hop
        cut = (a + int(np.argmin(rms[a:b]))) * hop + hop // 2
        yield pos, cut
        pos = cut


def transcribe(audio: np.ndarray, on_progress=None, cloud=True, language: str = None) -> list:
    """Returns [{'w': word, 's': start_sec, 'e': end_sec}, ...] for the whole audio, written by the cloud speech
    service. `language`: the video's language when it is already known (sent to the service with every piece).
    `cloud` is only kept so older callers still work: the cloud is the only way speech is heard.
    Raises NoSpeech when no service is switched on, or every service failed."""
    if not cloud_asr.wanted(len(audio)):
        if local_asr.settings()["engine"]:              # no cloud service: this server's model
            return _local(audio, on_progress, language)
        if not cloud_asr.enabled():
            raise NoSpeech("Speech-to-text is not set up: switch a cloud speech service on in Settings, Models, "
                           "or choose a speech model on this server there.")
        raise NoSpeech("Speech-to-text is not available: check Settings, Models.")
    try:
        return _settle(cloud_asr.transcribe(audio, on_progress, language) if language
                       else cloud_asr.transcribe(audio, on_progress))
    except processing.Stopped:
        raise
    except Exception as e:  # noqa: BLE001 - said in plain words; the service rests for a minute
        processing.check()
        cloud_asr.failed()
        why = cloud_asr._clean(e, cloud_asr.current()['key'])[:160]
        print(f"Cloud speech-to-text failed ({why}).", flush=True)
        raise NoSpeech("The speech service is not answering right now. Try again in a few minutes.") from e


def _local(audio: np.ndarray, on_progress=None, language: str = None) -> list:
    """The speech model on this server (Parakeet or Whisper): free, and slower than a cloud service."""
    why = local_asr.why_not(language or "")
    if why:
        raise NoSpeech(why)
    try:
        words, _lang = local_asr.transcribe(audio, on_progress, language)
    except processing.Stopped:
        raise
    except Exception as e:  # noqa: BLE001
        processing.check()
        print(f"Local speech-to-text failed ({str(e)[:160]}).", flush=True)
        raise NoSpeech("The speech model on this server could not hear this video. Check Settings, Models.") from e
    return _settle(words)


def _settle(words: list) -> list:
    """A word lasts until the next one starts, capped so pauses stay pauses."""
    for i, w in enumerate(words):
        nxt = words[i + 1]["s"] if i + 1 < len(words) else w["e"] + 0.4
        w["e"] = round(max(w["s"] + 0.08, min(nxt, max(w["e"], w["s"] + 0.6))), 2)
    return words
