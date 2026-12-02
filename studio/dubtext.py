"""What a premium dub says, and when its captions show.

A premium dub used to send ElevenLabs only the sound, and ElevenLabs heard it, translated it and voiced it on its
own. Its translation was not faithful (it changed "5.5" to "3.5", made up sentences, added "for your brand"). Now we
write the translation ourselves, from the project's best caption text, and ElevenLabs only voices it:

1. lines(): the kept words (the AI-checked Roman captions with the person's own caption fixes) grouped into lines
   of speech on the dub's clock (the edited video's), at sentence ends and pauses, at most 12 seconds each.
2. translate(): one AI request (purpose "Dub translation") under strict rules (brain.DUB_RULES). Numbers and names
   are checked (missing_tokens); a line that lost one is asked for once more, then the original token is put back.
3. spoken(): the text the voice reads: numbers as people say them ("5.5" -> "five point five"), no symbols, emojis or
   brackets. The captions keep the written form ("5.5").
4. csv_text(): ElevenLabs' manual dubbing CSV (speaker, start_time, end_time, transcription, translation).
5. align(): after the dub comes back, its own sound is heard by our speech-to-text and the caption words (our exact
   text) take the times the voice really said them; words the speech-to-text missed are spread between their
   matched neighbours. Too few matches: the line times are kept instead.

No AI call and no network here except through brain.translate_dub_lines (translate) and the speech service the
caller passes in (align)."""
import csv
import difflib
import io
import re

GAP = 0.7                    # a pause this long (seconds) ends a line
LINE_SEC = 12.0              # a line is at most this long
SOFT_SEC = 7.0               # past this, a comma ends a line too
ENDS = ".?!۔।"
KEEP_MARKS = {"allah", "inshaallah", "mashaallah", "alhamdulillah", "subhanallah", "jazakallah", "bismillah",
              "assalam", "alaikum", "salam", "eid", "ramadan", "ramzan", "qurbani"}


# ---------------------------------------------------------------- the source lines
def best_words(p: dict) -> list:
    """The project's best caption text, in seconds of the video: the AI-checked Roman captions (words_roman.json, or
    the Roman spelling rules when there is none) with the person's own caption fixes (retyped, removed and added
    words). Those fixes are kept per script: they apply when the captions are Roman or as spoken (same words, same
    moments), not when they were made on the English translation."""
    from . import editor, roman
    cap = p["edit"]["captions"]
    d = editor.folder(p["user"], p["id"])
    base = editor._read_json(d / "words_roman.json", None)
    if not isinstance(base, list) or not base:
        base = roman.words(editor.raw_words(p["user"], p["id"]))
    fixes = cap if cap.get("script") in ("roman", "original", None) else {}
    return editor.adjusted_words(base, fixes)


def group(words: list) -> list:
    """Words on the dub's clock [{w, s, e}] as lines [{s, e, text}]: a new line at a sentence end, after a pause, at a
    comma once a line is long, and never longer than 12 seconds."""
    lines, cur = [], []

    def flush():
        text = " ".join(str(w["w"]).strip() for w in cur if str(w["w"]).strip())
        if text:
            lines.append({"s": round(float(cur[0]["s"]), 3), "e": round(float(cur[-1]["e"]), 3), "text": text})
        cur.clear()
    for w in sorted((w for w in words if str(w.get("w", "")).strip()), key=lambda w: float(w["s"])):
        if cur:
            last = str(cur[-1]["w"]).strip()
            long_ = float(w["e"]) - float(cur[0]["s"])
            if (float(w["s"]) - float(cur[-1]["e"]) > GAP or long_ > LINE_SEC
                    or (last[-1:] in ENDS and len(cur) >= 2)
                    or (last[-1:] in ",،;" and float(cur[-1]["e"]) - float(cur[0]["s"]) > SOFT_SEC)):
                flush()
        cur.append(w)
    if cur:
        flush()
    return lines


def lines(p: dict) -> list:
    """The project's lines of speech on the edited video's clock (cuts and speed of `p` applied)."""
    from . import editor
    return group(editor.timeline(p).words(best_words(p)))


# ---------------------------------------------------------------- numbers and names kept
_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩०१२३४५६७८९", "012345678901234567890123456789")
_NUM = re.compile(r"\d+(?:[.,:]\d+)*")


def numbers(text: str) -> list:
    """The numbers in a text as written ("5.5", "2026", "1,000" -> "1000"), Urdu and Hindi digits read as 0-9."""
    return [n.replace(",", "") if re.fullmatch(r"\d{1,3}(,\d{3})+", n) else n
            for n in _NUM.findall(str(text or "").translate(_DIGITS))]


def names(text: str) -> list:
    """Names and product words in a line of Roman speech that a translation must keep as they are: words with a
    capital or a digit inside (ChatGPT, iPhone, GPT-4o) and capitalised words in the middle of a sentence (Claude,
    Sonnet), not religious words and greetings, which a translation may render."""
    out = []
    prev_end = True
    for raw in re.finditer(r"\S+", str(text or "")):
        word = raw.group(0)
        core = re.sub(r"^[^\w]+|[^\w]+$", "", word)
        if core and core.isascii() and re.search(r"[A-Za-z]", core) and core.lower() not in KEEP_MARKS:
            inner = re.search(r"[A-Z0-9]", core[1:]) and re.search(r"[a-z]", core)
            if inner or (core[0].isupper() and not prev_end and len(core) >= 3 and not core.isupper()):
                out.append(core)
        prev_end = word[-1:] in ENDS
    return out


def missing_tokens(src: str, out: str) -> list:
    """The numbers and names of `src` that the translation `out` does not have (each counted as often as it is said)."""
    have_n = numbers(out)
    miss = []
    for n in numbers(src):
        if n in have_n:
            have_n.remove(n)
        else:
            miss.append(n)
    low = str(out or "").lower()
    miss += [w for w in names(src) if w.lower() not in low]
    return miss


def put_numbers_back(src: str, out: str) -> str:
    """A translation whose numbers were changed, with the spoken numbers put back in their place (by order) when it
    has the same count of numbers; otherwise it is left as it is."""
    want, have = numbers(src), _NUM.findall(str(out or "").translate(_DIGITS))
    if not want or len(want) != len(have):
        return out
    it = iter(want)
    return _NUM.sub(lambda m: next(it), str(out).translate(_DIGITS))


def translate(texts: list, target: str, source: str = "", title: str = "", ask=None) -> tuple:
    """Every line translated faithfully: (translations, how many lines were asked again). One AI request, plus one
    more only for lines that lost a number or a name; a line still wrong after that gets its numbers put back."""
    from . import brain
    ask = ask or brain.translate_dub_lines
    out = list(ask(texts, target, source, title))
    bad = {i: missing_tokens(t, out[i]) for i, t in enumerate(texts)}
    bad = {i: m for i, m in bad.items() if m and texts[i].strip()}
    if bad:
        idx = sorted(bad)
        try:
            again = list(ask([texts[i] for i in idx], target, source, title, {k: bad[i] for k, i in enumerate(idx)}))
        except Exception:  # noqa: BLE001 - the first answer stays, with its numbers put back
            again = [out[i] for i in idx]
        for k, i in enumerate(idx):
            cand = again[k] if k < len(again) else out[i]
            if len(missing_tokens(texts[i], cand)) < len(missing_tokens(texts[i], out[i])) or not missing_tokens(texts[i], cand):
                out[i] = cand
            if missing_tokens(texts[i], out[i]):
                out[i] = put_numbers_back(texts[i], out[i])
    return out, len(bad)


# ---------------------------------------------------------------- what the voice reads
_ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()


def say_number(n: int) -> str:
    """12 -> "twelve", 2345 -> "two thousand three hundred forty-five"."""
    n = int(n)
    if n < 0:
        return "minus " + say_number(-n)
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + ("-" + _ONES[n % 10] if n % 10 else "")
    if n < 1000:
        return _ONES[n // 100] + " hundred" + (" " + say_number(n % 100) if n % 100 else "")
    for size, word in ((10 ** 12, "trillion"), (10 ** 9, "billion"), (10 ** 6, "million"), (1000, "thousand")):
        if n >= size:
            return say_number(n // size) + " " + word + (" " + say_number(n % size) if n % size else "")
    return str(n)


def _say_int(s: str) -> str:
    n = int(s)
    if len(s) > 1 and s.startswith("0"):
        return " ".join(_ONES[int(c)] for c in s)              # 007: said digit by digit
    if len(s) == 4 and 1900 <= n <= 2099 and n % 100 and not 2001 <= n <= 2009:
        return say_number(n // 100) + " " + (say_number(n % 100) if n % 100 >= 10 else "oh " + say_number(n % 100))   # 2026
    if len(s) > 15:
        return " ".join(_ONES[int(c)] for c in s)
    return say_number(n)


def _say_num(m) -> str:
    s = m.group(0).replace(",", "") if re.fullmatch(r"\d{1,3}(,\d{3})+", m.group(0)) else m.group(0)
    if re.fullmatch(r"\d+", s):
        return _say_int(s)
    if re.fullmatch(r"\d+\.\d+", s):
        a, b = s.split(".")
        return _say_int(a) + " point " + " ".join(_ONES[int(c)] for c in b)
    if re.fullmatch(r"\d{1,2}:\d{2}", s):
        a, b = s.split(":")
        return say_number(int(a)) + ("" if b == "00" else " " + (say_number(int(b)) if int(b) >= 10 else "oh " + say_number(int(b))))
    return " ".join(_say_num(re.match(r"\d+", x)) if x.isdigit() else x for x in re.split(r"(\d+)", s) if x)


_ORD = {"one": "first", "two": "second", "three": "third", "five": "fifth", "eight": "eighth", "nine": "ninth", "twelve": "twelfth"}


def _ordinal(m) -> str:
    words = _say_int(m.group(1)).split(" ")
    last = words[-1].split("-")
    w = last[-1]
    last[-1] = _ORD.get(w) or (w[:-1] + "ieth" if w.endswith("y") else w + "th")
    words[-1] = "-".join(last)
    return " ".join(words)


_EMOJI = re.compile("[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F900-\U0001F9FF️‍⌀-⏿⬀-⯿]")


def spoken(text: str) -> str:
    """A caption line as the voice should read it: numbers in words as people say them, money and percent said
    out, no symbols, emojis or brackets. Names stay as they are spelled."""
    t = _EMOJI.sub(" ", str(text or ""))
    t = t.translate(_DIGITS)
    t = re.sub(r"[\[\](){}<>*#_~|^`\"“”]", " ", t)
    t = re.sub(r"\$\s?(\d[\d,]*(?:\.\d+)?)", r"\1 dollars", t)
    t = re.sub(r"(?:₹|\bRs\.?|\bPKR|\bINR)\s?(\d[\d,]*(?:\.\d+)?)", r"\1 rupees", t)
    t = re.sub(r"€\s?(\d[\d,]*(?:\.\d+)?)", r"\1 euros", t)
    t = re.sub(r"£\s?(\d[\d,]*(?:\.\d+)?)", r"\1 pounds", t)
    t = re.sub(r"(\d)\s?%", r"\1 percent", t)
    t = re.sub(r"\b(\d+)(?:st|nd|rd|th)\b", _ordinal, t)
    t = re.sub(r"(?<=[A-Za-z])-?(?=\d)", " ", t)          # GPT-4 -> GPT 4 -> GPT four
    t = re.sub(r"(?<=\d)(?=[A-Za-z])", " ", t)            # 4o -> 4 o
    t = _NUM.sub(_say_num, t)
    t = t.replace("&", " and ").replace("+", " plus ").replace("@", " at ").replace("=", " equals ")
    t = re.sub(r"[/\\]", " ", t)
    return re.sub(r"\s{2,}", " ", t).strip()


# ---------------------------------------------------------------- ElevenLabs' manual dubbing CSV
def csv_text(rows: list, speaker: str = "Speaker 1") -> str:
    """The manual dubbing CSV: one row per line, times in seconds ("1.50000", one of the formats ElevenLabs reads),
    the source text (what was said) and the translation (what the voice says)."""
    buf = io.StringIO()
    w = csv.writer(buf, quoting=csv.QUOTE_ALL, lineterminator="\n")
    w.writerow(["speaker", "start_time", "end_time", "transcription", "translation"])
    for r in rows:
        w.writerow([speaker, f"{float(r['s']):.5f}", f"{float(r['e']):.5f}", r["src"], r["say"]])
    return buf.getvalue()


def plan(lines_: list, texts: list) -> list:
    """The rows of a dub: [{s, e, src, text (the caption), say (what the voice reads)}], lines with nothing to say left
    out. A line is never shorter than 0.3 s and never runs into the next one."""
    rows = []
    for l, t in zip(lines_, texts):
        t = str(t or "").strip()
        say = spoken(t)
        if not say:
            continue
        rows.append({"s": float(l["s"]), "e": max(float(l["e"]), float(l["s"]) + 0.3), "src": l["text"], "text": t, "say": say})
    for a, b in zip(rows, rows[1:]):
        a["e"] = round(min(a["e"], b["s"]), 3) if b["s"] > a["s"] + 0.05 else a["e"]
    return rows


# ---------------------------------------------------------------- captions that follow the voice
def spread(text: str, s: float, e: float) -> list:
    words = str(text or "").split()
    if not words or e <= s:
        return []
    step = (e - s) / len(words)
    return [{"w": w, "s": round(s + i * step, 3), "e": round(s + (i + 1) * step, 3)} for i, w in enumerate(words)]


def line_words(rows: list) -> list:
    """Caption words from the lines' own times (each line's words spread over it): the fallback."""
    return [w for r in rows for w in spread(r["text"], r["s"], r["e"])]


def _norm(w: str) -> str:
    w = str(w or "").lower().translate(_DIGITS)
    w = re.sub(r"[^\w.]+|(?<!\d)\.|\.(?!\d)", "", w)
    return w


def _key_forms(w: str) -> set:
    """A caption word and the ways a speech service may write it back ("5.5" -> also "five", "point", ...)."""
    n = _norm(w)
    forms = {n}
    if re.fullmatch(r"\d+(\.\d+)?", n or "x"):
        forms |= set(_norm(x) for x in _say_num(re.match(r".+", n)).replace("-", " ").split())
    return forms


def align(words: list, heard: list, min_share: float = 0.5) -> tuple:
    """Our caption words [{w, s, e}] (the exact text) with the times the voice really said them, from `heard` (the
    speech-to-text of the dub's own sound, [{w, s, e}]). Returns (words, share of words matched). A word matched to a
    heard word takes its times; the others are spread between their matched neighbours. When fewer than `min_share`
    of the words match, the words come back as they were (their line times)."""
    if not words or not heard:
        return words, 0.0
    a = [_norm(w["w"]) for w in words]
    hb = []                                   # heard words, numbers said in words split so they can match "5.5"
    for h in heard:
        hb.append((_norm(h["w"]), float(h["s"]), float(h["e"])))
    b = [x[0] for x in hb]
    hit = [None] * len(words)
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                hit[i1 + k] = (hb[j1 + k][1], hb[j1 + k][2])
        elif tag == "replace":
            j = j1
            for i in range(i1, i2):            # fuzzy: a misheard or differently written word, in order
                best, bj = 0.0, None
                for jj in range(j, min(j2, j + 4)):
                    r = difflib.SequenceMatcher(None, a[i], b[jj]).ratio()
                    if b[jj] in _key_forms(words[i]["w"]):
                        r = max(r, 0.9)
                    if r > best:
                        best, bj = r, jj
                if bj is not None and best >= 0.6:
                    hit[i] = (hb[bj][1], hb[bj][2])
                    # a number said in several words ("five point five"): it lasts until the last of them
                    last = bj
                    while last + 1 < j2 and b[last + 1] in _key_forms(words[i]["w"]) and len(_key_forms(words[i]["w"])) > 1:
                        last += 1
                    hit[i] = (hb[bj][1], hb[last][2])
                    j = last + 1
    share = sum(1 for x in hit if x) / len(words)
    if share < min_share:
        return words, share
    out = [dict(w) for w in words]
    i = 0
    n = len(out)
    while i < n:
        if hit[i]:
            out[i]["s"], out[i]["e"] = round(hit[i][0], 3), round(max(hit[i][1], hit[i][0] + 0.05), 3)
            i += 1
            continue
        j = i
        while j < n and not hit[j]:
            j += 1
        lo = hit[i - 1][1] if i > 0 and hit[i - 1] else float(words[i]["s"])
        hi = hit[j][0] if j < n else max(lo + 0.3 * (j - i), float(words[j - 1]["e"]))
        if j < n and i == 0:
            lo = min(float(words[0]["s"]), hi - 0.3 * (j - i))
        hi = max(hi, lo + 0.05 * (j - i))
        step = (hi - lo) / (j - i)
        for k in range(i, j):
            out[k]["s"], out[k]["e"] = round(lo + (k - i) * step, 3), round(lo + (k - i + 1) * step, 3)
        i = j
    for x, y in zip(out, out[1:]):            # in order, never overlapping
        if y["s"] < x["s"]:
            y["s"] = x["s"]
        x["e"] = round(min(x["e"], max(y["s"], x["s"] + 0.05)), 3)
        y["e"] = max(y["e"], round(y["s"] + 0.05, 3))
    return out, share
