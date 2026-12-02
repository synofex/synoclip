"""Spare speech services, and a server with no speech model of its own.

When the main cloud speech service stops answering, the next piece goes to a spare one by itself, the failed one is
left alone for a minute, and the cost is written against the service that really did the work. The server has no
speech model: everything goes to the cloud, and if every service fails the caller is told plainly. Nothing real is
called: the web request is replaced."""
import os
import sys
import tempfile

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-sttbk-")
os.environ.update(DATABASE_URL="", SYNOFEX_STT_PROVIDER="", SYNOFEX_STT_KEY="")
sys.path.insert(0, ".")
import numpy as np  # noqa: E402

from studio import cloud_asr, transcribe, usage  # noqa: E402

fails = []


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


cloud_asr.BACKOFF = (0, 0, 0)            # no waiting between tries in a test
calls, broken = [], set()


class R:
    headers = {}

    def __init__(self, code, body):
        self.status_code, self._body, self.text = code, body, str(body)

    def json(self):
        return self._body


def fake_post(url, data=None, headers=None, files=None, timeout=None):
    who = "xai" if "x.ai" in url else "openai" if "openai.com" in url else "groq"
    calls.append((who, headers.get("Authorization")))
    if who in broken:
        return R(503, {"error": {"message": "overloaded"}})
    if who == "xai":
        return R(200, {"text": "hello there", "language": "en", "duration": 2.0,
                       "words": [{"text": "hello", "start": 0.1, "end": 0.4}, {"text": "there", "start": 0.5, "end": 0.9}]})
    return R(200, {"text": "hello there", "language": "english", "duration": 2.0,
                   "words": [{"word": "hello", "start": 0.1, "end": 0.4}, {"word": "there", "start": 0.5, "end": 0.9}]})


cloud_asr.httpx.post = fake_post
billed = []
usage.stt_used = lambda secs, provider="", model="", own=False: billed.append((provider, model))
sound = (np.sin(np.arange(16000 * 25) / 16000 * 2 * np.pi * 220) * 8000).astype(np.int16)

# ---- saving
cloud_asr.save("xai", "", "", "xai-main-key-0000", "")
check("no spare services to begin with", cloud_asr.public()["backups"], [])
pub = cloud_asr.save_backup(0, "openai", "", "", "sk-spare-openai-0000")
check("a spare service is saved, and shown without its key",
      [(b["provider"], b["model"], b["has_key"], b["key_hint"], "key" in b) for b in pub["backups"]], [("openai", "whisper-1", True, "0000", False)])
cloud_asr.save_backup(1, "groq", "whisper-large-v3-turbo", "", "gsk-spare-groq-00000")
check("a second one after it, in the order they are tried", [b["provider"] for b in cloud_asr.public()["backups"]], ["openai", "groq"])


def refused(fn):
    try:
        fn()
    except ValueError as e:
        return str(e)
    return ""


check("the main service cannot be its own spare", bool(refused(lambda: cloud_asr.save_backup(2, "xai", "", "", "xai-main-key-0000"))))
check("a spare needs a key", bool(refused(lambda: cloud_asr.save_backup(2, "openai", "", "", None))))
check("no gaps in the order", bool(refused(lambda: cloud_asr.save_backup(3, "openai", "", "", "sk-another-key-0000"))))
cloud_asr.save("xai", "", "", None, "ur")
check("changing the main service's settings keeps the spare ones", [b["provider"] for b in cloud_asr.public()["backups"]], ["openai", "groq"])
cloud_asr.save("xai", "", "", None, "")

# ---- the main service works: the spare ones are never called
calls.clear(), billed.clear()
words, lang = cloud_asr.transcribe_piece(sound)
check("all well: only the main service is asked", ([c[0] for c in calls], [w["w"] for w in words], billed[0][0]), (["xai"], ["hello", "there"], "xai"))

# ---- the main service fails: the first spare one answers, with its own key
broken.add("xai")
calls.clear(), billed.clear()
words, lang = cloud_asr.transcribe_piece(sound)
check("the main service fails: the spare one hears the piece", [w["w"] for w in words], ["hello", "there"])
check("...asked after the main one, with its own key (never the main key)",
      (calls[-1], all(k == "Bearer xai-main-key-0000" for w, k in calls if w == "xai")), (("openai", "Bearer sk-spare-openai-0000"), True))
check("...and the cost is written against the service that did the work", billed, [("openai", "whisper-1")])
calls.clear()
cloud_asr.transcribe_piece(sound)
check("the failed service is left alone for a minute: the next piece goes straight to the spare", [c[0] for c in calls], ["openai"])
check("the admin page shows nothing is resting among the spares", [b["resting"] for b in cloud_asr.public()["backups"]], [False, False])

# ---- a long video: every piece still comes back
calls.clear(), billed.clear()
cloud_asr._rest.clear()
long_words = cloud_asr.transcribe(np.concatenate([sound, sound]).astype(np.int16))
check("a whole video is heard by the spare service too", (len(long_words) >= 2, billed), (True, [("openai", "whisper-1")]))

# ---- two fail: the third answers. All fail: said plainly
broken.add("openai")
cloud_asr._rest.clear()
calls.clear(), billed.clear()
cloud_asr.transcribe_piece(sound)
check("two services down: the third one answers", (calls[-1][0], billed), ("groq", [("groq", "whisper-large-v3-turbo")]))
broken.add("groq")
cloud_asr._rest.clear()
try:
    cloud_asr.transcribe_piece(sound)
    got = "answered"
except cloud_asr.CloudError as e:
    got = "CloudError"
check("every service down: the caller is told", got, "CloudError")
cloud_asr._rest.clear()
calls.clear()
try:
    cloud_asr.transcribe_piece(sound)
except cloud_asr.CloudError:
    pass
check("...and each one was really tried", sorted(set(c[0] for c in calls)), ["groq", "openai", "xai"])
broken.clear()
cloud_asr._rest.clear()

# ---- the test button for one spare
check("a spare service can be tested on its own", cloud_asr.test(backup=1)["model"], "whisper-large-v3-turbo")
check("...one that is not saved cannot", bool(refused(lambda: cloud_asr.test(backup=2))))

# ---- removing
cloud_asr.remove_backup(0)
check("removing one moves the next up", [b["provider"] for b in cloud_asr.public()["backups"]], ["groq"])

# ---- a server with no speech model of its own
check("the server has no speech model: nothing about one is shown", "local_model" in cloud_asr.public(), False)
check("...short live pieces go to the cloud as well", cloud_asr.wanted(16000 * 5), True)
calls.clear()
w = transcribe.transcribe(sound, cloud=False)
check("...an old 'keep it here' call is heard by the cloud", ([x["w"] for x in w], calls[0][0]), (["hello", "there"], "xai"))
cloud_asr.failed()
check("...a service that just failed is still asked (nothing else can hear)", cloud_asr.wanted(16000 * 30), True)
broken.update({"xai", "groq"})
cloud_asr._rest.clear()
try:
    transcribe.transcribe(sound)
    got = "answered"
except transcribe.NoSpeech as e:
    got = str(e)
check("...every service down: a plain message", "not answering" in got)
broken.clear()
cloud_asr._rest.clear()
cloud_asr.disable()
try:
    transcribe.transcribe(sound)
    got = "answered"
except transcribe.NoSpeech as e:
    got = str(e)
check("...no cloud service switched on: it says where to set one up", "Settings, Models" in got)

print("ALL PASSED" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
