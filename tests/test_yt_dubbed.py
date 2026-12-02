"""Which of YouTube's automatic transcripts is read (studio/media.py transcript_key): on a video with dubbed audio
there is a "-orig" transcript for every dubbed language, and only the original audio's language is the real one.
Runs on made-up video details: nothing is fetched."""
import os
import sys
import tempfile

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-dub-")
sys.path.insert(0, ".")
from studio import media  # noqa: E402

fails = []


def check(name, got, want):
    ok = got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def auto(*keys):
    return {k: [{"ext": "json3", "url": k}] for k in keys}


def audio(lang, pref=-1, note=""):
    return {"language": lang, "language_preference": pref, "format_note": note, "acodec": "opus"}


DUBBED = ["ar-orig", "bn-orig", "nl-orig", "en-orig", "fr-orig", "hi-orig", "ar", "en", "hi"]
seen = {"language": "en-US", "automatic_captions": auto(*DUBBED),
        "formats": [audio("ar", -1, "Arabic, low"), audio("en-US", 10, "English (US) original (default), medium"),
                    audio("pl", -1, "Polish, medium"), {"acodec": "none", "language": None}]}
check("the case seen on prod: an English talk dubbed into 20 languages reads en-orig, not ar-orig",
      media.transcript_key(seen), "en-orig")
check("...the original audio track is found", media.original_audio_language(seen), "en-US")

hindi = {"language": "en", "automatic_captions": auto("en-orig", "hi-orig", "ta-orig"),
         "formats": [audio("hi", 10, "Hindi original (default)"), audio("en", -1, "English")]}
check("the original audio decides over a wrong video language", media.transcript_key(hindi), "hi-orig")

marked = {"automatic_captions": auto("ar-orig", "ur-orig"), "formats": [audio("ur", None, "Urdu original")]}
check("'original' in the track name is enough", media.transcript_key(marked), "ur-orig")

nomatch = {"automatic_captions": auto("ar-orig", "fr-orig"), "formats": [audio("en", 10, "English original")]}
check("original audio known but its transcript missing: none (the speech service writes it)",
      media.transcript_key(nomatch), None)

check("an ordinary video, one -orig: that one, as before",
      media.transcript_key({"automatic_captions": auto("hi-orig", "en"), "language": "en"}), "hi-orig")
check("several -orig and no original track: the video's language picks",
      media.transcript_key({"automatic_captions": auto("ar-orig", "en-orig"), "language": "en-GB"}), "en-orig")
check("several -orig and nothing tells them apart: none",
      media.transcript_key({"automatic_captions": auto("ar-orig", "en-orig")}), None)
check("no -orig: the video's own language, as before",
      media.transcript_key({"automatic_captions": auto("pa", "en"), "language": "pa"}), "pa")
check("nothing at all", media.transcript_key({}), None)

print("ALL PASSED" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
