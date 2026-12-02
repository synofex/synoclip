"""Hashtags for every clip: the right mix for each platform, with no extra AI call.

The AI already writes a few tags when it picks a clip (names, games, shows and topics actually in it). This file
cleans them, adds one or two tags for the kind of moment and the creator's niche, the creator's own "always add"
tags, and one broad tag the platform uses to sort short videos (#Shorts on YouTube, #Reels on Instagram and
Facebook). Tags that look like spam are always taken out, wherever they came from. Nothing here talks to the
internet.

Why a few good tags and not thirty: the platforms read hashtags to work out who a video is for. A handful that
really describe the clip helps the right people find it; a long list of loose or spammy tags does the opposite."""
import hashlib
import re
import unicodedata

from . import roman

MAX_LEN = 30          # longer tags are cut to this
MAX_TAGS = 15         # most tags a clip keeps (and the most YouTube's hidden search field gets from us)
MAX_ALWAYS, MAX_NEVER = 5, 20
_LINK = re.compile(r"(?i)https?:|www\.|@|\.(?:com|net|org|io|gg|tv|ly|me|co|xyz|app|link|shop)\b")

NICHES = ("gaming", "podcast", "comedy", "education", "business", "tech", "sports", "music", "lifestyle", "news", "other")

# The kind of moment (brain.CATEGORIES). Real, commonly used tags, most fitting first.
CATEGORY_TAGS = {
    "funny": ["Funny", "Comedy", "FunnyMoments", "Lol", "Memes"],
    "fail": ["Fail", "EpicFail", "FailMoments", "Oops"],
    "clutch": ["Clutch", "ClutchPlay", "Highlights", "Insane"],
    "rage": ["Rage", "RageQuit", "Reaction", "Angry"],
    "shock": ["Shocking", "Unbelievable", "Reaction", "Crazy"],
    "take": ["HotTake", "Opinion", "Debate", "UnpopularOpinion"],
    "story": ["Storytime", "Story", "TrueStory", "LifeStory"],
    "insight": ["DidYouKnow", "Facts", "Mindset", "Learn"],
    "tip": ["Tips", "LifeHacks", "HowTo", "ProTip"],
    "other": ["Highlights", "Moments", "Clips"],
}

# The creator's niche (creators: "niche").
NICHE_TAGS = {
    "gaming": ["Gaming", "Gamer", "GamingClips", "Twitch", "Streamer"],
    "podcast": ["Podcast", "PodcastClips", "Interview", "Conversation"],
    "comedy": ["Comedy", "StandUp", "Funny", "ComedyClips"],
    "education": ["Education", "Learning", "Study", "Knowledge"],
    "business": ["Business", "Entrepreneur", "Startup", "Money", "Marketing"],
    "tech": ["Tech", "Technology", "AI", "Gadgets"],
    "sports": ["Sports", "Football", "Cricket", "Highlights"],
    "music": ["Music", "Singer", "LiveMusic", "Cover"],
    "lifestyle": ["Lifestyle", "DayInMyLife", "Vlog", "Life"],
    "news": ["News", "CurrentAffairs", "Politics", "Update"],
    "other": [],
}

# Spam and follow-for-follow tags. Platforms treat these as a sign of a spam account and can quietly show the post
# to fewer people, so they are taken out of the AI's tags and the person's own alike.
BLOCKED = {t.casefold() for t in (
    "followforfollow", "follow4follow", "followback", "followme", "follow4followback", "f4f", "l4l", "like4like",
    "likeforlike", "likeforlikes", "likeforfollow", "like4follow", "likes4likes", "likesforlikes", "followforlike",
    "followforlikes", "tagsforlikes", "tags4likes", "comment4comment", "commentforcomment", "c4c", "s4s",
    "shoutout4shoutout", "spam4spam", "sub4sub", "subforsub", "teamfollowback", "instagood", "instalike",
    "instafollow", "photooftheday", "picoftheday", "instadaily", "likes", "follow", "like", "followers",
    "followtrain", "gainpost", "gaintrain", "nofilter", "bhfyp", "freefollowers", "getfollowers")}

# Broad words that describe nothing in the clip. The AI is told not to write them; any it writes anyway are dropped
# from its list (a person may still add them by hand).
GENERIC = {t.casefold() for t in (
    "viral", "viralvideo", "viralvideos", "viralshorts", "fyp", "foryou", "foryoupage", "fy", "fypage", "trending",
    "trend", "explore", "explorepage", "explorar", "video", "videos", "new", "best", "subscribe")}

# Each platform's own sorting tags. We add the right one ourselves, so these never travel from one platform to
# another (#Shorts on Instagram would only look out of place).
PLATFORM_WORDS = {t.casefold() for t in (
    "shorts", "short", "youtubeshorts", "ytshorts", "shortsvideo", "shortsfeed", "reels", "reel", "reelsinstagram",
    "instagramreels", "instareels", "reelitfeelit", "facebookreels", "fbreels", "tiktok", "tiktokviral", "youtube",
    "instagram", "facebook")}

# The one broad tag each platform gets, and how many tags in all.
#   YouTube: #Shorts helps YouTube file a vertical video as a Short. Only the first 3 description tags show above
#            the title, more than 15 makes YouTube ignore them all, so 5 is plenty.
#   Instagram and Facebook: #Reels is the tag people browse short videos by on both.
#   TikTok: none. TikTok has said #fyp and #foryou do not change who sees a video; a slot spent on a tag that
#           describes the clip does more, so TikTok gets five real tags instead.
DISCOVERY = {"youtube": "Shorts", "instagram": "Reels", "tiktok": "", "facebook": "Reels"}
LIMITS = {"youtube": 5, "instagram": 5, "tiktok": 5, "facebook": 3, "": 5}
PLATFORMS = ("youtube", "instagram", "tiktok", "facebook")


def clean(tag) -> str:
    """One tag as it should be written: no #, no spaces ("funny moments" -> "FunnyMoments"), only letters, digits
    and _, at most 30 characters. Hindi and Urdu are written in Roman letters. "" for anything that is not a tag
    (empty, only digits, one letter)."""
    if not isinstance(tag, (str, int)) or isinstance(tag, bool):
        return ""
    s = str(tag).strip()
    if _LINK.search(s):                     # a web address or @handle is not a tag
        return ""
    if roman.needs_roman(s):
        s = roman.to_roman(s)
    s = s.replace("#", " ")
    words = [w for w in re.split(r"[\s\-\.,/&+]+", s) if w]
    if len(words) > 1:                      # several words: each starts with a capital, the rest is kept as typed
        words = [w[:1].upper() + w[1:] for w in words]
    s = "".join(words)
    s = "".join(ch for ch in s if ch.isalnum() or ch == "_" or unicodedata.category(ch) in ("Mn", "Mc"))
    s = s[:MAX_LEN].strip("_")
    if len(s) < 2 or s.replace("_", "").isdigit():
        return ""
    return s


def _key(t: str) -> str:
    return t.casefold()


def blocked(tag: str) -> bool:
    return _key(tag) in BLOCKED


def clean_list(tags, limit=MAX_TAGS, drop=()) -> list:
    """A list of tags cleaned, spam taken out, each tag once (ignoring capitals), at most `limit`. `drop`: more
    tags to leave out (already lower-cased)."""
    out, seen = [], set(drop)
    if isinstance(tags, str):               # typed in one box: "a, b c" or "#a #b" or "a b"
        tags = tags.split(",") if "," in tags else tags.split("#") if "#" in tags else tags.split()
    for t in tags if isinstance(tags, (list, tuple)) else []:
        c = clean(t)
        if c and _key(c) not in seen and not blocked(c):
            seen.add(_key(c))
            out.append(c)
        if len(out) >= limit:
            break
    return out


def from_ai(tags, limit=8) -> list:
    """The AI's tags for a clip: cleaned, and without spam, empty words like "viral" or "fyp", or a platform's
    own tag (we add those per platform)."""
    return clean_list(tags, limit, drop=GENERIC | PLATFORM_WORDS)


def fallback(category: str, niche: str = "") -> list:
    """Tags for a clip picked without the AI, so no clip is ever without any."""
    cat = CATEGORY_TAGS.get(category) or CATEGORY_TAGS["other"]
    return clean_list(cat[:3] + (NICHE_TAGS.get(niche) or [])[:2], 5)


def _turn(seed: str, tags: list) -> list:
    """The same list started at a different place for each clip, so a channel's posts do not all end with the very
    same tags (that looks like a bot). The same clip always gets the same order."""
    top = tags[:3]                           # only the three that fit best take turns at the front
    if not top:
        return []
    n = int(hashlib.md5(seed.encode("utf-8")).hexdigest()[:6], 16) % len(top)
    return top[n:] + top[:n] + tags[3:]


def _parts(clip: dict, creator: dict) -> tuple:
    """(the clip's own tags, kind-and-niche tags, always tags, never set) with spam and never-tags removed."""
    creator = creator or {}
    never = {_key(t) for t in clean_list(creator.get("never_tags") or [], MAX_NEVER)}
    always = clean_list(creator.get("always_tags") or [], MAX_ALWAYS, drop=never | PLATFORM_WORDS)
    mine = {_key(t) for t in always}
    own = clean_list(clip.get("hashtags") or [], MAX_TAGS, drop=never | PLATFORM_WORDS | mine)
    seed = str(clip.get("id") or "") + str(clip.get("title") or "")
    cat = _turn(seed, CATEGORY_TAGS.get(str(clip.get("category") or "other")) or CATEGORY_TAGS["other"])
    niche = _turn(seed[::-1], NICHE_TAGS.get(str(creator.get("niche") or "")) or [])
    mixed = []                               # one for the kind of moment, then one for the niche, and so on
    for i in range(max(len(cat), len(niche))):
        mixed += cat[i:i + 1] + niche[i:i + 1]
    have = {_key(t) for t in own} | mine
    kind = [t for t in clean_list(mixed, 10, drop=never | PLATFORM_WORDS) if _key(t) not in have]
    return own, kind, always, never


def for_platform(clip: dict, creator: dict, platform: str) -> list:
    """The tags for one post, in order: what is in the clip first (people, games, topics), then one or two for the
    kind of moment and the niche, then the creator's own "always add" tags, then the platform's broad tag.
    platform "" gives a mix for copying by hand: no platform's tag, up to 5."""
    platform = platform if platform in DISCOVERY else ""
    own, kind, always, never = _parts(clip, creator)
    disc = DISCOVERY.get(platform, "")
    if disc and _key(disc) in never:
        disc = ""
    slots = LIMITS[platform] - (1 if disc else 0)
    take_always = always[:max(0, slots - 1)] if (own or kind) else always[:slots]
    rest = max(0, slots - len(take_always))
    n_kind = 0 if rest == 0 or (rest == 1 and own) else 1 if rest <= 4 else 2
    n_kind = min(n_kind, len(kind))
    picked = own[:max(0, rest - n_kind)]
    picked += kind[:max(0, rest - len(picked))]   # few tags of its own: more of the kind-and-niche ones
    return clean_list(picked + take_always + ([disc] if disc else []), LIMITS[platform])


def search_tags(clip: dict, creator: dict) -> list:
    """Everything that fits, for YouTube's hidden tags field (helps search, never shown): up to 15, and under the
    500 characters YouTube allows."""
    own, kind, always, _never = _parts(clip, creator)
    out, size = [], 0
    for t in clean_list(own + kind[:2] + always, MAX_TAGS):
        if size + len(t) + 1 > 450:
            break
        out.append(t)
        size += len(t) + 1
    return out


def line(tags: list) -> str:
    return " ".join("#" + t for t in tags)


def mixes(clip: dict, creator: dict) -> dict:
    """What each platform gets, for the clip screen: {"youtube": [...], ..., "any": [...]}."""
    out = {p: for_platform(clip, creator, p) for p in PLATFORMS}
    out["any"] = for_platform(clip, creator, "")
    return out
