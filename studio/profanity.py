"""Bad words (gaaliyan, swearing): finding them in the words we already have, a short soft beep over each one, and
the captions masked. No AI, no network: the speech-to-text word timings are all it needs.

How it is used:
  find(words)        which words are bad, with their times (whole words only, English, Hindi and Urdu in Roman
                     letters, Devanagari and Urdu letters, a few spelling tricks)
  share(spans, a, b) how much of a clip from a to b is swearing (see the comment on share for what is counted)
  too_much(...)      whether a moment has so much swearing that it should not become a clip
  caption_words(...) the caption words with the bad ones masked ("c*****"), taken out, or left as they are
  clean_clip_text()  the same for the title, hook and post text the AI wrote for a clip
  audio_graph(...)   the ffmpeg steps that silence each word and lay the beep over it

The word lists are in studio/bad_words.json, one group per language. The owner can add more without changing the
code by putting a file of the same shape at <data folder>/bad_words.json, and each studio can add its own words in
its settings ("Also beep these words")."""
import array
import functools
import json
import re
import unicodedata
import wave
from pathlib import Path

from . import config, roman

# ---------------------------------------------------------------- settings
# A studio's choices (studio/creators.py keeps them with the studio; a video without a studio uses these).
SOUNDS = ("beep", "silence")             # a beep over the word, or only silence
CAPTIONS = ("mask", "hide", "show")      # c***** / the word left out of the captions / the word as said
DEFAULTS = {"bleep": True, "bleep_sound": "beep", "bleep_caps": "mask", "bleep_skip": 40, "bleep_extra": []}
MAX_EXTRA = 100                          # "Also beep these words": at most this many

# The beep: soft and short, well below speech, so a clip with a few beeps still plays smoothly.
BEEP_HZ = 1000                           # a plain sine tone
BEEP_GAIN = 0.1585                       # -16 dB below full scale; speech after loudness levelling sits near -14 LUFS
BEEP_MIN, BEEP_MAX = 0.12, 0.45          # the beep is as long as the word, but never shorter or longer than this
BEEP_FADE = 0.012                        # the beep fades in and out over 12 ms, so it never clicks
DUCK_FADE = 0.015                        # the voice fades out and back in over 15 ms around the word
MERGE_GAP = 0.08                         # bad words closer together than this get one beep
MIN_WORD = 0.3                           # for the share of a clip, every bad word counts as at least this long
FILTER_MOST = 60                         # more beeps than this: a small sound file carries them (see audio_graph)


def clean_extra(v) -> list:
    """The studio's own words: a list, or one line separated by commas. Lower case, one line each, at most 100
    of them, each at most 40 characters (a few words make a phrase)."""
    if isinstance(v, str):
        v = v.split(",")
    if not isinstance(v, (list, tuple)):
        return []
    out = []
    for x in v:
        w = " ".join(re.sub(r"[\x00-\x1f\x7f{}\\<>\"]+", " ", str(x or "")).lower().split())[:40].strip()
        if w and w not in out and len(w.split()) <= 5:
            out.append(w)
        if len(out) >= MAX_EXTRA:
            break
    return out


def clean_settings(d: dict) -> dict:
    """Only the bad-word settings in `d`, each checked (missing ones are left out). Raises ValueError on nonsense."""
    out = {}
    if not isinstance(d, dict):
        return out
    if d.get("bleep") is not None:
        out["bleep"] = bool(d["bleep"])
    if d.get("bleep_sound") is not None:
        if d["bleep_sound"] not in SOUNDS:
            raise ValueError("Choose a beep or silence for bad words.")
        out["bleep_sound"] = d["bleep_sound"]
    if d.get("bleep_caps") is not None:
        if d["bleep_caps"] not in CAPTIONS:
            raise ValueError("Choose how bad words show in the captions.")
        out["bleep_caps"] = d["bleep_caps"]
    if d.get("bleep_skip") not in (None, ""):
        try:
            out["bleep_skip"] = max(0, min(100, int(float(d["bleep_skip"]))))
        except (TypeError, ValueError):
            raise ValueError("The swearing limit must be a number from 0 to 100.")
    if d.get("bleep_extra") is not None:
        out["bleep_extra"] = clean_extra(d["bleep_extra"])
    return out


def job_settings(creator=None, on=None) -> dict:
    """What a new video uses, kept with the video so its clips always come out the same: the studio's choices, or
    the defaults for a video without a studio. `on`: the video's own "Beep bad words" switch, when it was set."""
    c = {**DEFAULTS, **clean_settings(creator or {})}
    if on is not None:
        c["bleep"] = bool(on)
    return {"on": bool(c["bleep"]), "sound": c["bleep_sound"], "caps": c["bleep_caps"], "skip": int(c["bleep_skip"]),
            "extra": list(c["bleep_extra"])}


# ---------------------------------------------------------------- the word lists
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s", "!": "i", "|": "i"})
_PUNCT = re.compile(r"[\s\"'`.,;:?()\[\]{}<>|/\\~^%&+=#\u0964\u0965\u06d4\u060c\u061f\u066a-\u066c\u200c\u200d-]+")
_CENSORED = re.compile(r"^\[?\s*_{2,}\s*\]?$")      # YouTube's own transcript writes a swear word as [ __ ]
_DEVA_NUKTA = str.maketrans({"\u093c": ""})          # the dot under a letter: written with or without it


def _nfc(t: str) -> str:
    return unicodedata.normalize("NFC", t).translate(_DEVA_NUKTA)


def _collapse(t: str, keep: int) -> str:
    """Letters said longer ("fuuuuck"): every run of 3 or more of the same letter becomes `keep` letters."""
    return re.sub(r"(.)\1{2,}", lambda m: m.group(1) * keep, t)


def _squash(t: str) -> str:
    """Every repeated letter once ("shiit" -> "shit"). Used for English only: there it never turns a normal word into
    a bad one, while in Roman Hindi it would ("chhut", let go, would become "chut")."""
    return re.sub(r"(.)\1+", r"\1", t)


def _edge(c: str, end: bool) -> bool:
    """A mark around a word that is not part of it: punctuation or a symbol (a vowel sign of Hindi or Urdu is part
    of the word). The spelling-trick signs stay, except "!" at the end ("shit!")."""
    if c.isspace():
        return True
    if c in "*@$" or (c == "!" and not end):
        return False
    return unicodedata.category(c)[0] in "PS"


def _norm(text: str) -> str:
    """A word as it is compared: lower case, joined-up letters, no punctuation around it."""
    t = _nfc(str(text or "")).lower().strip()
    a, b = 0, len(t)
    while a < b and _edge(t[a], False):
        a += 1
    while b > a and _edge(t[b - 1], True):
        b -= 1
    return _PUNCT.sub("", t[a:b])


@functools.lru_cache(maxsize=1)
def _base() -> dict:
    here = Path(__file__).with_name("bad_words.json")
    data = json.loads(here.read_text(encoding="utf-8"))
    try:                                          # the owner's own additions, in the data folder
        more = json.loads((config.DATA_DIR / "bad_words.json").read_text(encoding="utf-8"))
        for k, v in more.items():
            if isinstance(v, list) and not k.startswith("_"):
                data[k] = list(data.get(k) or []) + [str(x) for x in v][:5000]
    except (OSError, ValueError, AttributeError):
        pass
    return data


@functools.lru_cache(maxsize=64)
def _lists(extra: tuple = ()) -> dict:
    """The lists ready for matching: single words (exact), English single words with repeats squashed, phrases, and
    the words never beeped."""
    data = _base()
    allow = {_norm(w) for w in data.get("allow", [])}
    exact, loose, phrases = set(), set(), set()

    def add(w, english=False):
        parts = [_norm(p) for p in str(w).split()]
        parts = [p for p in parts if p]
        if not parts:
            return
        if len(parts) > 1:
            phrases.add(tuple(parts))
            return
        exact.add(parts[0])
        if english and len(parts[0]) >= 4:      # short ones (fag, fck) only as written: "faag" is a Holi song
            loose.add(_squash(parts[0]))

    for group, words in data.items():
        if group.startswith("_") or group == "allow" or not isinstance(words, list):
            continue
        for w in words:
            add(w, english=group.startswith("en"))
    for w in extra:
        add(w, english=bool(re.fullmatch(r"[a-z ]+", w)))
    by_first = {}
    for p in phrases:
        by_first.setdefault(len(p), set()).add(p)
    latin = sorted(w for w in exact if re.fullmatch(r"[a-z]+", w))
    return {"exact": exact, "loose": loose, "phrases": by_first, "allow": allow, "latin": latin}


def _keys(text: str) -> set:
    """Every way one word may be written that is worth comparing: as is, letters said longer, spelling tricks, and
    Hindi or Urdu letters written in Roman letters."""
    t = _norm(text)
    if not t:
        return set()
    out = {t, _collapse(t, 1), _collapse(t, 2)}
    if re.search(r"[a-z]", t) and re.search(r"[0-9@$!|]", t) and not t.isdigit():
        lt = t.translate(_LEET)
        out |= {lt, _collapse(lt, 1), _collapse(lt, 2)}
    if roman.needs_roman(t):
        r = _norm(roman.to_roman(t)).replace(" ", "")
        if r:
            out |= {r, _collapse(r, 1), _collapse(r, 2)}
    return {k for k in out if k}


def _bad_word(text: str, L: dict) -> bool:
    raw = str(text or "").strip()
    if _CENSORED.match(raw):
        return True
    t = _norm(raw)
    if not t or t in L["allow"]:
        return False
    if t in L["exact"]:
        return True
    keys = _keys(raw) - L["allow"]            # a spelling trick never turns an allowed word into a bad one
    if keys & L["exact"]:
        return True
    if any(re.fullmatch(r"[a-z]+", k) and _squash(k) in L["loose"] for k in keys):
        return True
    if "*" in t and len(t) >= 3 and re.fullmatch(r"[a-z][a-z*]*", t):
        # written with stars ("f*ck", "s**t"): bad when the stars can stand for the letters of a word on the list
        rx = re.compile("".join("[a-z]+" if c == "*" else re.escape(c) for c in re.sub(r"\*+", "*", t)))
        return any(rx.fullmatch(w) for w in L["latin"])
    return False


def _phrase_keys(text: str) -> set:
    t = _norm(text)
    return {t, _collapse(t, 1), _collapse(t, 2)} | ({_norm(roman.to_roman(t))} if roman.needs_roman(t) else set())


def find(words: list, extra=()) -> list:
    """The bad words among `words` ({"w", "s", "e"}: the word and when it starts and ends, in seconds). Returns
    [{"i", "start", "end", "word"}] in time order: `i` is the word's place in the list. Whole words only, so
    "class", "assume" or "Scunthorpe" never match. `extra`: the studio's own words."""
    L = _lists(tuple(clean_extra(list(extra or []))))
    hit = {}
    for i, w in enumerate(words):
        text = str(w.get("w") or "")
        parts = text.split()
        if _bad_word(text.replace(" ", ""), L) or (len(parts) > 1 and any(_bad_word(p, L) for p in parts)):
            hit[i] = w
    if L["phrases"]:                              # a few words that are bad together ("teri maa ki")
        keys = [_phrase_keys(w.get("w") or "") for w in words]
        for n, group in L["phrases"].items():
            for i in range(len(words) - n + 1):
                for p in group:
                    if all(p[j] in keys[i + j] for j in range(n)):
                        for j in range(n):
                            hit[i + j] = words[i + j]
                        break
    out = []
    for i in sorted(hit):
        w = hit[i]
        try:
            s, e = float(w["s"]), float(w["e"])
        except (KeyError, TypeError, ValueError):
            continue
        out.append({"i": i, "start": round(s, 3), "end": round(max(e, s + 0.05), 3), "word": str(w.get("w") or "")})
    return out


def is_bad(text: str, extra=()) -> bool:
    """One word on its own."""
    return bool(find([{"w": text, "s": 0, "e": 0.3}], extra))


# ---------------------------------------------------------------- how much of a clip is swearing
def share(spans: list, clip_start: float, clip_end: float) -> float:
    """The part of a clip, from 0 to 1, taken up by bad words.

    What is counted: each bad word from where it starts to where it ends, but at least MIN_WORD (0.3 s) long, since
    the word timings are only about a tenth of a second exact and a beep covers about that much anyway. Words that
    overlap or touch are counted once (the union of the stretches), and only the part inside the clip counts. The
    total is divided by the clip's length. Example: a 100 second clip with 150 bad words of 0.3 s each, none
    touching, is 45 s of swearing: 45%, above the default limit of 40%, so it is not made."""
    dur = float(clip_end) - float(clip_start)
    if dur <= 0:
        return 0.0
    parts = sorted((max(clip_start, s["start"]), min(clip_end, max(s["end"], s["start"] + MIN_WORD))) for s in spans)
    total, a, b = 0.0, None, None
    for s, e in parts:
        if e <= s:
            continue
        if a is None:
            a, b = s, e
        elif s <= b:
            b = max(b, e)
        else:
            total += b - a
            a, b = s, e
    if a is not None:
        total += b - a
    return min(1.0, total / dur)


def too_much(spans: list, clip_start: float, clip_end: float, limit_pct) -> float:
    """The share as a whole percent when it is over the limit (the moment is skipped), else 0. A limit of 0 never
    skips anything."""
    try:
        limit = int(limit_pct)
    except (TypeError, ValueError):
        limit = DEFAULTS["bleep_skip"]
    if limit <= 0:
        return 0
    pct = share(spans, clip_start, clip_end) * 100
    return round(pct) if pct > limit else 0


def skipped_note(pct) -> str:
    return f"Skipped 1 moment: too much swearing ({int(pct)}% of the clip)"


# ---------------------------------------------------------------- per word: the person's own choice
def overrides(words: list, spans: list, marks: dict, near: float = 0.06) -> list:
    """The spans after the person's own choices: `marks` {"12.34": true or false} by a word's start in seconds (as
    the caption changes are kept). true beeps that word, false never beeps it. Returns the spans in time order."""
    if not marks:
        return sorted(spans, key=lambda s: s["start"])
    out = list(spans)
    for k, on in marks.items():
        try:
            t = float(k)
        except (TypeError, ValueError):
            continue
        if on:
            w = next((w for w in words if abs(float(w["s"]) - t) <= near), None)
            if w and not any(abs(s["start"] - float(w["s"])) <= near for s in out):
                out.append({"i": -1, "start": round(float(w["s"]), 3), "end": round(max(float(w["e"]), float(w["s"]) + 0.05), 3),
                            "word": str(w.get("w") or "")})
        else:
            out = [s for s in out if not (abs(s["start"] - t) <= near or s["start"] - near <= t < s["end"])]
    return sorted(out, key=lambda s: s["start"])


def clean_marks(v, most: int = 2000) -> dict:
    """The person's beep / no beep choices, checked: {"12.34": true/false}, keys are a word's start in seconds."""
    if v in (None, ""):
        return {}
    if not isinstance(v, dict) or len(v) > most:
        raise ValueError("Those beep choices aren't valid.")
    out = {}
    for k, x in v.items():
        try:
            t = float(k)
        except (TypeError, ValueError):
            raise ValueError("Those beep choices aren't valid.")
        if not (t >= 0 and t < 1e7) or not isinstance(x, bool):
            raise ValueError("Those beep choices aren't valid.")
        out[f"{t:.2f}"] = x
    return out


# ---------------------------------------------------------------- captions
def mask(word: str) -> str:
    """The first letter and a star for each other letter: "chutiya" -> "c******". Punctuation after it is kept."""
    m = re.match(r"^(\W*)(\w)((?:[\w*'@$]|!(?=\w))*)(.*)$", str(word), re.S)
    if not m:
        return str(word)
    return m.group(1) + m.group(2) + "*" * max(1, len(m.group(3))) + m.group(4)


def hits(w: dict, spans: list, near: float = 0.06) -> bool:
    """Whether a (caption) word is one of the bad words: it starts where one starts, or its middle is inside one."""
    try:
        s, e = float(w["s"]), float(w["e"])
    except (KeyError, TypeError, ValueError):
        return False
    mid = (s + e) / 2
    return any(abs(sp["start"] - s) <= near or sp["start"] <= mid < sp["end"] for sp in spans)


def caption_words(words: list, spans: list, mode: str = "mask", near: float = 0.06) -> list:
    """The caption words with each bad one masked, left out ("hide"), or as said ("show"). A caption word is bad
    when it starts at a bad word's start (within `near` s) or its middle falls inside a bad word."""
    if mode == "show" or not spans:
        return words
    out = []
    for w in words:
        if not hits(w, spans, near):
            out.append(w)
        elif mode != "hide":
            out.append(dict(w, w=mask(w["w"]), bleep=True))
    return out


# ---------------------------------------------------------------- text the AI wrote: titles, hooks, post text
def clean_text(text: str, mode: str = "mask", extra=()) -> str:
    """A line of text with each bad word masked like the captions ("f***"), taken out ("hide"), or left ("show")."""
    if mode not in ("mask", "hide") or not isinstance(text, str) or not text.strip():
        return text
    parts = re.split(r"(\s+)", text)
    toks = [i for i, t in enumerate(parts) if t and not t.isspace()]
    bad = {h["i"] for h in find([{"w": parts[i], "s": n, "e": n + 0.5} for n, i in enumerate(toks)], extra)}
    if not bad:
        return text
    for n, i in enumerate(toks):
        if n in bad:
            parts[i] = mask(parts[i]) if mode == "mask" else ""
    out = "".join(parts)
    return re.sub(r"[ \t]{2,}", " ", out).strip() if mode == "hide" else out


def _tag_is_bad(tag: str, extra=()) -> bool:
    """A hashtag is bad when it is a bad word, or one of the words joined up in it is ("FuckThis", "shit_show")."""
    t = str(tag or "").lstrip("#")
    if is_bad(t, extra):
        return True
    words = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[^\W\d_a-zA-Z]+", t)
    return len(words) > 1 and bool(find([{"w": w, "s": n, "e": n + 0.5} for n, w in enumerate(words)], extra))


def clean_clip_text(clip: dict, settings: dict) -> dict:
    """The text the AI wrote for a clip, treated like its captions (the video's bad-word settings, from
    job_settings): the title, the hook drawn on the video and the post description get their bad words masked
    ("mask") or taken out ("hide"); "show", or beeps switched off, leaves them. A hashtag with a bad word is left out
    in both cases: stars can't be part of a hashtag (the tag would stop at the first star). Changes `clip` and
    returns it. Never raises."""
    st = settings or {}
    mode = st.get("caps") or "mask"
    if not st.get("on") or mode not in ("mask", "hide"):
        return clip
    try:
        extra = tuple(clean_extra(list(st.get("extra") or [])))
        for k in ("title", "hook", "description"):
            if isinstance(clip.get(k), str):
                clip[k] = clean_text(clip[k], mode, extra)
        if isinstance(clip.get("hashtags"), list):
            clip["hashtags"] = [t for t in clip["hashtags"] if not _tag_is_bad(t, extra)]
    except Exception:  # noqa: BLE001 - a clip is still made, only with its text as written
        pass
    return clip


# ---------------------------------------------------------------- the sound
def beeps(spans: list, dur: float) -> list:
    """The stretches to silence and beep, as [(start, end, beep length)] in seconds of the finished clip: inside
    the clip, near ones joined, each beep as long as the word but 0.12 to 0.45 s and never into the next one."""
    parts = sorted((max(0.0, float(s[0])), min(float(dur), float(s[1]))) for s in spans)
    merged = []
    for a, b in parts:
        if b - a < 0.02:
            continue
        if merged and a - merged[-1][1] < MERGE_GAP:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    out = []
    for i, (a, b) in enumerate(merged):
        n = min(BEEP_MAX, max(BEEP_MIN, b - a))
        if i + 1 < len(merged):
            n = min(n, merged[i + 1][0] - a - 0.02)
        n = min(n, dur - a)
        out.append((round(a, 3), round(b, 3), round(max(0.03, n), 3)))
    return out


def _duck_expr(parts: list) -> str:
    """The voice's loudness over time: 1, falling to 0 over 15 ms before each word and rising back over 15 ms after."""
    terms = []
    for a, b, _n in parts:
        c, h = (a + b) / 2, (b - a) / 2
        terms.append(f"clip((abs(t-{c:.3f})-{h:.3f})*{1 / DUCK_FADE:.2f},0,1)")
    return "*".join(terms) or "1"


def audio_graph(spans: list, dur: float, sound: str, ain: str, aout: str, work: Path = None, next_input: int = 1,
                channels: int = 2):
    """The ffmpeg steps that take the sound labelled `ain` (48 kHz, already levelled) to `aout` with every bad word
    silenced and, with sound "beep", a soft beep laid over it. `spans`: [(start, end)] in seconds of the finished
    clip. Returns (filter text, extra inputs for the command, e.g. ["-i", "bleep.wav"]).

    Up to FILTER_MOST words everything is done by filters: the voice's loudness follows a formula evaluated every
    millisecond (so the 15 ms fades are smooth), and each beep is its own short sine tone with fades, delayed to its
    word and mixed in. With more words the loudness and the beep's on/off are written into a small sound file (one
    value per millisecond, two channels) by this program, which keeps the command short however many words there
    are. The rest of the sound is left exactly as it was: nothing outside a bad word is changed."""
    parts = beeps(spans, dur)
    if not parts:
        return f"[{ain}]anull[{aout}]", []
    beep = sound != "silence"
    # One voice channel stays one (a mono file is not spread over two, which would make it quieter); anything else
    # is played as stereo, which is what every phone plays anyway. The beep goes equally into each channel.
    mono = channels == 1
    fmt = f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts={'mono' if mono else 'stereo'}"
    spread = "anull" if mono else "pan=stereo|c0=c0|c1=c0"
    # The sine source plays at 1/8 of full scale; BEEP_GAIN is relative to full scale.
    level = f"volume={BEEP_GAIN * 8:.4f}"
    if len(parts) <= FILTER_MOST:
        g = (f"[{ain}]{fmt},asetnsamples=n=48:p=0,volume=volume='{_duck_expr(parts)}':eval=frame,"
             f"asetnsamples=n=1024:p=0")
        if not beep:
            return g + f"[{aout}]", []
        g += "[bd0]"
        for i, (a, _b, n) in enumerate(parts):
            ms = int(round(a * 1000))
            g += (f";sine=frequency={BEEP_HZ}:sample_rate=48000:duration={n:.3f},{level},"
                  f"afade=t=in:st=0:d={BEEP_FADE},afade=t=out:st={max(0.0, n - BEEP_FADE):.3f}:d={BEEP_FADE},"
                  f"{spread},adelay={ms}:all=1[bp{i}]")
        g += ";[bd0]" + "".join(f"[bp{i}]" for i in range(len(parts)))
        g += f"amix=inputs={len(parts) + 1}:duration=first:dropout_transition=0:normalize=0[{aout}]"
        return g, []
    # many words: one value per millisecond in a small sound file
    work = Path(work or ".")
    write_envelope(work / "bleep.wav", parts, dur, beep)
    k = next_input
    g = (f"[{k}:a]aresample=48000,aformat=sample_fmts=fltp,channelsplit=channel_layout=stereo[bg][bb];"
         f"[bg]{spread}[bg2];[{ain}]{fmt}[bm];[bm][bg2]amultiply")
    if not beep:
        return g + f"[{aout}];[bb]anullsink", ["-i", "bleep.wav"]
    g += (f"[bd0];sine=frequency={BEEP_HZ}:sample_rate=48000:duration={dur + 1:.3f},aformat=sample_fmts=fltp[bs];"
          f"[bs][bb]amultiply,{level},{spread}[bt];[bd0][bt]amix=inputs=2:duration=first:dropout_transition=0:"
          f"normalize=0[{aout}]")
    return g, ["-i", "bleep.wav"]


def channel_count(path) -> int:
    """How many channels the first sound track of a file has (2 when it cannot be told)."""
    import subprocess
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=channels",
                              "-of", "csv=p=0", str(path)], capture_output=True, text=True, timeout=60,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
        return int(out.split()[0]) if out else 2
    except (OSError, ValueError, subprocess.SubprocessError):
        return 2


def write_envelope(path: Path, parts: list, dur: float, beep: bool = True, rate: int = 1000):
    """A small sound file, one value per millisecond: channel 1 the voice's loudness (1, or 0 over a bad word, with
    15 ms fades), channel 2 the beep (0, or 1 while it sounds, with 12 ms fades). Plain 16-bit WAV, 4 kB a second."""
    n = int((dur + 1.0) * rate) + 1
    g = array.array("h", [32767]) * n
    b = array.array("h", [0]) * n
    fd, fb = DUCK_FADE * rate, BEEP_FADE * rate
    for a, e, ln in parts:
        i0, i1 = max(0, int((a - DUCK_FADE) * rate)), min(n, int((e + DUCK_FADE) * rate) + 2)
        for i in range(i0, i1):
            t = i / rate
            x = min(1.0, max(0.0, (abs(t - (a + e) / 2) - (e - a) / 2) * rate / fd))
            g[i] = min(g[i], int(round(32767 * x)))
        if beep:
            j0, j1 = int(a * rate), min(n, int((a + ln) * rate) + 1)
            for i in range(j0, j1):
                t = i / rate - a
                x = min(1.0, max(0.0, min(t, ln - t) * rate / fb))
                b[i] = max(b[i], int(round(32767 * x)))
    inter = array.array("h", [0]) * (2 * n)
    inter[0::2], inter[1::2] = g, b
    with wave.open(str(path), "wb") as f:
        f.setnchannels(2)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes(inter.tobytes())


# ---------------------------------------------------------------- one clip, from its words to what render needs
def plan(words: list, start: float, end: float, settings: dict, marks: dict = None, on=None) -> dict:
    """Everything one clip needs. `words`: the words as heard and as captioned around the clip ({"w", "s", "e"}, in
    the same seconds as start and end). `settings`: from job_settings. `marks`: the person's own beep / no beep
    choices. `on`: the clip's own switch, over the video's. Returns {"spans": [...], "sound", "caps"} with spans in
    the clip's seconds (start..end), or None when nothing is beeped."""
    st = settings or {}
    if not (st.get("on") if on is None else on):
        return None
    inside = [w for w in words if w.get("w") and float(w["e"]) > start and float(w["s"]) < end]
    spans = overrides(inside, find(inside, st.get("extra") or ()), marks or {})
    spans = [s for s in spans if s["end"] > start and s["start"] < end]
    if not spans:
        return None
    return {"spans": spans, "sound": st.get("sound") or "beep", "caps": st.get("caps") or "mask"}
