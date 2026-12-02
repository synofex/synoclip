"""xAI Grok speech-to-text: sent to its own /stt address with its own form, every word kept as said, and its word
timings read correctly. Nothing real is called: the web request is replaced."""
import os
import sys
import tempfile

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-xai-")
os.environ.update(DATABASE_URL="", SYNOFEX_STT_PROVIDER="", SYNOFEX_STT_KEY="")
sys.path.insert(0, ".")
import numpy as np  # noqa: E402

from studio import cloud_asr  # noqa: E402

fails = []


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


check("xAI Grok is offered with its model", (cloud_asr.PROVIDERS["xai"][0], cloud_asr.PROVIDERS["xai"][2]), ("xAI Grok", ["grok-voice-transcribe-2.0"]))
cloud_asr.save("xai", "", "", "xai-test-key-0000", "ur")
seen = {}


class R:
    status_code = 200
    headers = {}

    def json(self):
        return {"text": "yaar kya scene hai", "language": "ur", "duration": 3.0,
                "words": [{"text": "yaar", "start": 0.2, "end": 0.5}, {"text": "kya", "start": 0.6, "end": 0.8},
                          {"text": "scene", "start": 0.9, "end": 1.3}, {"text": "hai", "start": 1.4, "end": 1.6}]}


def fake_post(url, data=None, headers=None, files=None, timeout=None):
    seen.update(url=url, data=data, auth=headers.get("Authorization"), file=list(files))
    return R()


cloud_asr.httpx.post = fake_post
out = cloud_asr._send(cloud_asr.encode(np.zeros(16000, dtype=np.int16)), cloud_asr.current(), tries=1)
check("sent to xAI's /stt address", seen["url"], "https://api.x.ai/v1/stt")
check("with xAI's form: model, Urdu, fillers kept, softer speech heard, numbers written, no OpenAI options",
      seen["data"], {"model": "grok-voice-transcribe-2.0", "filler_words": "true", "vad_threshold": "0.35", "language": "ur", "format": "true"})
from studio import usage  # noqa: E402
usage.set_context(None, "Zakir Khan ka Lahore Show | Coke Studio PAKISTAN 2026 with the best Ali Sethi", "job1")
cloud_asr._send(b"x", cloud_asr.current(), tries=1)
check("names from the video's title help the spelling", seen["data"].get("keyterm"),
      ["Zakir", "Khan", "Lahore", "Show", "Coke", "Studio", "PAKISTAN", "Ali", "Sethi"])
seen.clear()
cloud_asr.transcribe(np.concatenate([np.zeros(16000), (np.sin(np.arange(16000 * 30) / 16000 * 2 * np.pi * 220) * 8000)]).astype(np.int16))
check("...also when the pieces are sent from other threads", seen.get("data", {}).get("keyterm", [])[:2], ["Zakir", "Khan"])
usage.set_context(None, None, None)
cloud_asr._send(b"x", cloud_asr.current(), tries=1)
sent_langs = []
_orig = fake_post


def lang_post(url, data=None, headers=None, files=None, timeout=None):
    sent_langs.append((data or {}).get("language"))
    return _orig(url, data, headers, files, timeout)


cloud_asr.httpx.post = lang_post
cloud_asr.save("xai", "", "", "xai-test-key-0000", "")         # no language set: the service decides
two_pieces = np.concatenate([(np.sin(np.arange(16000 * 600) / 16000 * 2 * np.pi * 220) * 8000), np.zeros(16000 * 2),
                             (np.sin(np.arange(16000 * 400) / 16000 * 2 * np.pi * 220) * 8000)]).astype(np.int16)
cloud_asr.transcribe(two_pieces)
check("the first piece finds the language; the rest are sent in it", (len(sent_langs) >= 2, sent_langs[0], set(sent_langs[1:])), (True, None, {"ur"}))
check("...and the video's language is remembered (no extra cost)", cloud_asr.heard_language(), "ur")
cloud_asr.httpx.post = fake_post
cloud_asr.save("xai", "", "", "xai-test-key-0000", "ur")
usage.set_context(None, None, None)
cloud_asr._send(b"x", cloud_asr.current(), tries=1)
check("no title, no key terms", "keyterm" in seen["data"], False)
R.json = lambda self: {"text": "", "words": []}
check("the test tone has no speech: word timing is 'cannot tell', not a false warning", cloud_asr.test()["word_timing"], None)
R.json = lambda self: {"text": "hello there", "words": [{"text": "hello", "start": 0.1, "end": 0.4}]}
check("...and a real answer with words says it has timings", cloud_asr.test()["word_timing"], True)
R.json = lambda self: {"text": "yaar kya scene hai", "language": "ur", "duration": 3.0,
                       "words": [{"text": "yaar", "start": 0.2, "end": 0.5}, {"text": "kya", "start": 0.6, "end": 0.8},
                                 {"text": "scene", "start": 0.9, "end": 1.3}, {"text": "hai", "start": 1.4, "end": 1.6}]}
check("with the key as a Bearer token", seen["auth"], "Bearer xai-test-key-0000")
check("the audio goes as a file", seen["file"], ["file"])
words = cloud_asr.parse(out, offset=10.0, length=3.0)
out = cloud_asr._send(b"x", cloud_asr.current(), tries=1)
check("every word keeps its own time", [(w["w"], w["s"], w["e"]) for w in words],
      [("yaar", 10.2, 10.5), ("kya", 10.6, 10.8), ("scene", 10.9, 11.3), ("hai", 11.4, 11.6)])
cloud_asr.save("groq", "whisper-large-v3", "", "gsk_test_key_0000", "")
cloud_asr._send(b"x", cloud_asr.current(), tries=1)
check("Groq still uses the OpenAI-style address", seen["url"], "https://api.groq.com/openai/v1/audio/transcriptions")

print("\nALL PASSED" if not fails else f"\n{len(fails)} failed")
sys.exit(1 if fails else 0)
