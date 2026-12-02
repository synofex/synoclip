"""'AI decides': the clipping mode where the AI picks which moments are clipped, how many, how long and how far apart.

Every place a person sets up clipping (a streamer's Settings, the setup page before a video) has two choices:
"AI decides" (clip_mode "ai", the default for new streamers and new videos) and "Custom" (clip_mode "custom": the
person's own counts, lengths and scores, exactly as before). A streamer saved before this mode existed has no
clip_mode and counts as "custom", so nothing changes for them.

The look and posting choices (framing, caption style, colour, music, sound effects, beeping, transitions,
resolution, highlight reel, posting, trigger words, speech language) are never touched here: in both modes they
are the person's own.

How "AI decides" picks moments
 * Live streams (studio/live.py): every moment the existing judges look at gets one combined score from what was
   said (the words judge), the reaction judge, how far chat sped up compared with this stream's own normal speed,
   and how much louder it got compared with this stream's own normal loudness. The stream keeps a rolling baseline
   (median and spread) of those scores, and a moment is clipped only when it stands clearly above it (an outlier),
   and above a floor, so a dead stream makes nothing. Someone saying "clip that" or a huge chat burst lowers the bar
   to the floor. The sleeping-stream checks in live.py still apply. Clips are spaced further apart as the hour
   fills, and capped per hour by the clip limit.
 * Uploaded videos and links (studio/jobs.py): the AI reviews candidates across the whole source. Strong clips are
   kept up to the account limit, with no minimum count or weaker clips added to fill a quota.

Everything here is plain arithmetic (no AI calls), so it can be tested with made-up numbers."""
import collections
import math

MODES = ("ai", "custom")
NEW_DEFAULT = "ai"          # new streamers and new videos
OLD_DEFAULT = "custom"      # a streamer saved before the mode existed

MIN_LEN, MAX_LEN = 15, 90   # the AI chooses each clip's start and end inside these seconds
AI_MAX_CHOICES = (30, 45, 60, 90)   # "Longest clip" the person may pick for AI mode (ai_max_len); 90 = the AI's own choice


def lengths(ai_max_len=None) -> tuple:
    """(shortest, longest) seconds for a clip in AI mode: 15-90, or up to the longest the person picked."""
    try:
        top = int(ai_max_len)
    except (TypeError, ValueError):
        top = MAX_LEN
    top = max(20, min(MAX_LEN, top))
    return min(MIN_LEN, top - 5), top
FLOOR = 55                  # a moment's combined score must reach at least this: a dead stream makes nothing
LIFT = 10                   # ...and stand this far above the stream's usual (or 2 spreads, whichever is more)
WARM_N = 6                  # until this many moments were scored, the bar is a fixed, high one
WARM_BAR = 75
REACT_FLOOR = 75            # a reaction-only clip (few words): the reaction judge's score must reach this
HUGE_CHAT = 5.0             # chat this many times its normal speed: a priority moment
CHECK_MIN = 3               # minutes between scheduled reviews (jumps and "clip" are looked at as they happen)
HOUR_TOP = 12               # never more than this many live clips an hour, whatever the plan allows


def clean(v) -> str:
    """Anything other than "ai" is "custom"."""
    return "ai" if str(v or "").strip().lower() == "ai" else "custom"


def is_ai(settings) -> bool:
    return clean((settings or {}).get("clip_mode")) == "ai"


# ---------------------------------------------------------------- rolling baseline
class Track:
    """The last few values of one score in this session, with their median and spread (median distance from the
    median, scaled to read like a standard deviation). Robust: one huge spike barely moves it."""

    def __init__(self, keep=120):
        self.v = collections.deque(maxlen=keep)

    def add(self, x):
        if x is not None and math.isfinite(float(x)):
            self.v.append(float(x))

    def __len__(self):
        return len(self.v)

    def median(self) -> float:
        return _median(list(self.v)) if self.v else 0.0

    def spread(self) -> float:
        if len(self.v) < 2:
            return 0.0
        m = self.median()
        return 1.4826 * _median([abs(x - m) for x in self.v])

    def bar(self, floor=FLOOR, warm=WARM_BAR, lift=LIFT) -> float:
        """The score a new moment must reach to stand out from this stream's own usual."""
        if len(self.v) < WARM_N:
            return float(max(floor, warm))
        return float(max(floor, self.median() + max(lift, 2 * self.spread())))


def _median(xs):
    xs = sorted(xs)
    n = len(xs)
    if not n:
        return 0.0
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


class Baseline:
    """One live session's usual levels: the combined moment score, the words judge's and the reaction judge's."""

    def __init__(self):
        self.combined, self.words, self.reaction = Track(), Track(), Track()

    def stands_out(self, score, priority=False) -> bool:
        """Is this moment clearly above this stream's usual? A priority moment ("clip that", a huge chat burst) only
        needs the floor."""
        return score >= (FLOOR if priority else self.combined.bar())

    def reaction_bar(self) -> float:
        return self.reaction.bar(floor=REACT_FLOOR, warm=85, lift=LIFT)


# ---------------------------------------------------------------- measuring a moment against the stream's own level
def lift(db, chat, start, end, upto=None):
    """How a moment (stream seconds start..end) compares with the stream's usual over the last half hour.
    `db`: loudness per second; `chat`: messages per second (a list, or None without chat).
    Returns (chat_ratio or None, loud_rise_db)."""
    n = len(db) if upto is None else min(len(db), int(upto))
    a, b = max(0, int(start)), max(int(start) + 1, int(end) + 1)
    lo = max(0, n - 1800)
    # The moment's loudest second against the loudest second of a usual stretch of the same length: on a stream that
    # is loud and busy all the time, its everyday shouting is its normal level, not a jump.
    span = max(5, b - a)
    peaks = [max(float(x) for x in db[i:i + span]) for i in range(lo, max(lo + 1, n - span + 1), span) if len(db[i:i + span])]
    usual_db = _median(peaks) if peaks else 0.0
    seg = [float(x) for x in db[a:min(b, n)]]
    rise = (max(seg) - usual_db) if seg else 0.0
    ratio = None
    if chat is not None and len(chat):
        hist = list(chat[lo:n])
        usual = (sum(hist) / len(hist)) if hist else 0.0
        b6 = min(len(chat), b + 6)                      # chat answers a moment a few seconds later
        now = sum(chat[a:b6]) / max(1, b6 - a)
        ratio = now / max(usual, 0.05) if (usual > 0 or now > 0) else 1.0
    return ratio, round(rise, 1)


def combine(words, reaction=0, chat_ratio=None, loud_rise=0.0, said=False) -> int:
    """One 0-100 score for a moment: mostly what was said, plus the strongest of the reaction judge, the chat burst
    and the loudness jump (each measured against this stream's own normal level). Someone saying "clip that" counts
    as a strong reaction."""
    sig = 80.0 if said else 0.0
    if chat_ratio is not None:
        sig = max(sig, min(1.0, max(0.0, (chat_ratio - 1) / 4)) * 100)      # 5x normal chat: full marks
    sig = max(sig, min(1.0, max(0.0, loud_rise / 18)) * 100)                # 18 dB louder than usual: full marks
    return int(round(0.7 * float(words or 0) + 0.3 * max(float(reaction or 0), sig)))


def priority(said=False, chat_ratio=None) -> bool:
    return bool(said) or (chat_ratio is not None and chat_ratio >= HUGE_CHAT)


def reason(chat_ratio=None, loud_rise=0.0, words=None, usual_words=None, said=False, reaction=None) -> str:
    """Why the AI clipped this moment, in plain words: "Chat 4x its normal speed and a big jump in loudness"."""
    parts = []
    if said:
        parts.append('someone said "clip that"')
    if chat_ratio is not None and chat_ratio >= 2:
        parts.append(f"chat {round(chat_ratio)}x its normal speed")
    if loud_rise >= 12:
        parts.append("a big jump in loudness")
    elif loud_rise >= 6:
        parts.append("louder than usual")
    if reaction and reaction >= 80 and not parts:
        parts.append("a strong reaction")
    if words is not None and (usual_words is None or words >= usual_words + 10):
        parts.append(f"what was said scored {int(words)}" + (f" (usually {int(usual_words)})" if usual_words is not None else ""))
    if not parts:
        parts.append("stood out from the rest of the stream")
    text = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
    return text[:1].upper() + text[1:]


# ---------------------------------------------------------------- spacing and caps (live)
def hour_cap(plan_max_clips) -> int:
    """Live clips per hour: the clip limit, kept sensible (2 to HOUR_TOP)."""
    try:
        n = int(plan_max_clips)
    except (TypeError, ValueError):
        n = HOUR_TOP
    return max(2, min(HOUR_TOP, n))


def gap(made_last_hour, cap, strong=False) -> float:
    """Seconds needed between two clips' starts. Starts at half an even share of the hour and widens as the hour
    fills, so a few great minutes don't use up the whole hour; a priority moment needs half as much."""
    cap = max(1, int(cap))
    g = 3600 / cap / 2 * (1 + 2 * max(0, int(made_last_hour)) / cap)
    if strong:
        g /= 2
    return round(float(max(45.0, min(900.0, g))), 1)


def check_every(recent_spikes=0) -> int:
    """Minutes between scheduled reviews: sooner on a lively stream."""
    return 2 if recent_spikes >= 2 else CHECK_MIN
