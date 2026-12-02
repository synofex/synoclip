"""YouTube answering "too many requests" (HTTP 429) when the transcript is asked for: the next route is tried, and if
every route says so, the transcript is asked for again after a short wait before the speech service writes it.
Runs on made-up answers: nothing is fetched."""
import os
import sys
import tempfile

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-busy-")
os.environ["SYNOFEX_YT_PROXY"] = "http://proxy-a:1080"
sys.path.insert(0, ".")
from studio import jobs, media, processing, reach  # noqa: E402

fails = []


def check(name, got, want):
    ok = got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


URL = "https://www.youtube.com/watch?v=abcdefghijk"
BUSY = RuntimeError("HTTP Error 429: Too Many Requests")

# ---- reach.run with busy_next: the next route is tried
seen = []


def direct_busy(route):
    seen.append(route)
    if route == "":
        raise BUSY
    return "words"


check("429 on this server's address: the proxy is tried and answers", reach.run(URL, direct_busy, busy_next=True), "words")
check("...both routes were tried", seen, ["", "http://proxy-a:1080"])
check("...the server's address is not put to rest for a 429", reach._resting.get("", 0), 0)

seen.clear()
try:
    reach.run(URL, direct_busy)
    got = "no error"
except Exception as e:  # noqa: BLE001
    got = str(e)
check("without busy_next (downloads): a 429 is raised at once, as before", (got, seen), (str(BUSY), [""]))


def all_busy(route):
    raise BUSY


try:
    reach.run(URL, all_busy, busy_next=True)
    got = "no error"
except Exception as e:  # noqa: BLE001
    got = str(e)
check("every route says 429: the 429 comes back (not 'YouTube blocked')", got, str(BUSY))
check("is_busy knows it", reach.is_busy(got), True)
check("is_busy: a bot check is not a 429", reach.is_busy("Sign in to confirm you're not a bot"), False)

# ---- jobs.youtube_transcript: asked again after a wait
jobs.TRANSCRIPT_RETRY = (0, 0)
stop = processing.Stop(os.path.join(os.environ["SYNOFEX_DATA"], "no-such-marker"))
answers = [BUSY, BUSY, (["w"], "hi")]


def fake_words(url):
    a = answers.pop(0)
    if isinstance(a, Exception):
        raise a
    return a


media.youtube_words = fake_words
notes = []
check("429 twice, then YouTube answers: the transcript is used", jobs.youtube_transcript(URL, stop, notes), (["w"], "hi"))
check("...each wait is noted on the video", len(notes), 2)

answers[:] = [BUSY, BUSY, BUSY]
check("429 every time: no transcript (the speech service writes it, as before)", jobs.youtube_transcript(URL, stop, []), None)
check("...asked three times in all", answers, [])

answers[:] = [RuntimeError("Video unavailable"), (["w"], "hi")]
check("any other error: no transcript at once, no waiting", jobs.youtube_transcript(URL, stop, []), None)
check("...asked only once", len(answers), 1)

answers[:] = [None]
check("no transcript on YouTube: None, no waiting", jobs.youtube_transcript(URL, stop, []), None)

print("ALL PASSED" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
