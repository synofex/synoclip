"""Turns a time range into a vertical clip: 9:16 layout, bouncy word captions, hook title, cover."""
import re
import shutil
import tempfile
from pathlib import Path

from . import config, processing
from .media import NO_WINDOW, heavy, run, main_video as media_main_video

W, H = config.OUT_W, config.OUT_H

# ASS colours are &HBBGGRR. `size` is the ASS font size (line height); _Font turns it into real pixels.
STYLES = {
    "bounce": {"label": "Bounce", "font": "Poppins ExtraBold", "size": 132, "base": "FFFFFF", "active": "00F0FF",
               "strong": "FFFFFF", "outline": 7, "pop": 112, "upper": True, "per": 3},
    "hype": {"label": "Hype", "font": "Anton", "size": 152, "base": "FFFFFF", "active": "3C3CFF",
             "strong": "00D7FF", "outline": 7, "pop": 114, "upper": True, "per": 2},
    "clean": {"label": "Clean", "font": "Poppins ExtraBold", "size": 100, "base": "FFFFFF", "active": "6BD7FF",
              "strong": "FFFFFF", "outline": 5, "pop": 106, "upper": False, "per": 4},
    # Optional extras a look may use: "box" (the spoken word sits on a coloured tile), "glow" (a soft coloured
    # light around the spoken word), "shadow" (a drop shadow in pixels), "ink" (text colour on the tile), and
    # "hook_box" / "hook_ink" (the heading's tile and text colours).
    "spotlight": {"label": "Spotlight", "font": "Poppins ExtraBold", "size": 112, "base": "FFFFFF", "active": "FFFFFF",
                  "strong": "FFFFFF", "outline": 6, "pop": 106, "upper": True, "per": 3, "box": "FF6314", "box_pad": 12,
                  "hook_box": "FF6314", "hook_ink": "FFFFFF"},
    "neon": {"label": "Neon", "font": "Poppins ExtraBold", "size": 118, "base": "FFFFFF", "active": "FFF36B",
             "strong": "FFFFFF", "outline": 4, "pop": 110, "upper": True, "per": 3, "glow": "FF7A1E",
             "hook_box": "1A0B0B", "hook_ink": "FFF36B"},
    "cinema": {"label": "Cinema", "font": "Bebas Neue", "size": 150, "base": "FFFFFF", "active": "4FC3FF",
               "strong": "4FC3FF", "outline": 3, "pop": 104, "upper": True, "per": 4, "shadow": 5,
               "hook_box": "101010", "hook_ink": "FFFFFF"},
    "comic": {"label": "Comic", "font": "Bangers", "size": 150, "base": "3DE8FF", "active": "FFFFFF",
              "strong": "3C3CFF", "outline": 9, "pop": 116, "upper": True, "per": 2, "shadow": 6,
              "hook_box": "3DE8FF", "hook_ink": "14100E"},
    "bubble": {"label": "Bubble", "font": "Luckiest Guy", "size": 128, "base": "FFFFFF", "active": "C77DFF",
               "strong": "8AF0FF", "outline": 8, "pop": 114, "upper": True, "per": 3, "shadow": 4},
    "gold": {"label": "Gold", "font": "Archivo Black", "size": 116, "base": "FFFFFF", "active": "37C8FF",
             "strong": "37C8FF", "outline": 6, "pop": 108, "upper": True, "per": 3, "shadow": 4,
             "hook_box": "37C8FF", "hook_ink": "14100E"},
    "blaze": {"label": "Blaze", "font": "Anton", "size": 150, "base": "FFFFFF", "active": "1E8CFF",
              "strong": "00D7FF", "outline": 7, "pop": 114, "upper": True, "per": 2, "glow": "1E3CFF"},
    "minimal": {"label": "Minimal", "font": "Poppins ExtraBold", "size": 84, "base": "E6E6E6", "active": "FFFFFF",
                "strong": "FFFFFF", "outline": 3, "pop": 102, "upper": False, "per": 5, "shadow": 2,
                "hook_box": "101010", "hook_ink": "FFFFFF"},
    "mint": {"label": "Mint", "font": "Poppins ExtraBold", "size": 112, "base": "FFFFFF", "active": "14100E",
             "strong": "B4FF5A", "outline": 6, "pop": 106, "upper": True, "per": 3, "box": "B4FF5A", "box_pad": 12,
             "hook_box": "B4FF5A", "hook_ink": "14100E"},
}


def _c(rgb: str) -> str:
    """#RRGGBB the way the caption renderer wants it (BBGGRR)."""
    return rgb[5:7] + rgb[3:5] + rgb[1:3]


# More looks. Two more extras: "plate" (a bar behind the whole line, with "plate_alpha" from "00" solid to "FF"
# invisible) and "spacing" (extra pixels between letters).
STYLES.update({
    "punch": {"label": "Punch", "font": "Titan One", "size": 176, "base": _c("#FFFFFF"), "active": _c("#FFE600"),
              "strong": _c("#FFE600"), "outline": 10, "pop": 118, "upper": True, "per": 1, "shadow": 6},
    "pop": {"label": "Pop", "font": "Lilita One", "size": 148, "base": _c("#FFFFFF"), "active": _c("#FF4D6D"),
            "strong": _c("#FFD166"), "outline": 9, "pop": 116, "upper": True, "per": 2, "shadow": 5},
    "podcast": {"label": "Podcast", "font": "Kanit Black", "size": 128, "base": _c("#FFFFFF"), "active": _c("#FFD60A"),
                "strong": _c("#FFD60A"), "outline": 0, "pop": 104, "upper": False, "per": 5, "plate": _c("#0B0B10"),
                "plate_alpha": "38", "hook_box": _c("#0B0B10"), "hook_ink": _c("#FFFFFF")},
    "breaking": {"label": "Breaking", "font": "Barlow Condensed ExtraBold", "size": 132, "base": _c("#FFFFFF"),
                 "active": _c("#FFE600"), "strong": _c("#FFE600"), "outline": 0, "pop": 104, "upper": True, "per": 4,
                 "plate": _c("#E10600"), "plate_alpha": "00", "hook_box": _c("#FFFFFF"), "hook_ink": _c("#E10600")},
    "studio": {"label": "Studio", "font": "Barlow Condensed ExtraBold", "size": 152, "base": _c("#FFFFFF"),
               "active": _c("#FFFFFF"), "strong": _c("#9CC3FF"), "outline": 6, "pop": 106, "upper": True, "per": 3,
               "box": _c("#1463FF"), "box_pad": 12, "hook_box": _c("#1463FF"), "hook_ink": _c("#FFFFFF")},
    "sport": {"label": "Sport", "font": "Kanit Black Italic", "size": 150, "base": _c("#FFFFFF"), "active": _c("#00E5FF"),
              "strong": _c("#FFE600"), "outline": 7, "pop": 112, "upper": True, "per": 2, "shadow": 5,
              "hook_box": _c("#00E5FF"), "hook_ink": _c("#06202A")},
    "gamer": {"label": "Gamer", "font": "Russo One", "size": 136, "base": _c("#FFFFFF"), "active": _c("#39FF14"),
              "strong": _c("#39FF14"), "outline": 5, "pop": 112, "upper": True, "per": 2, "glow": _c("#0B8A00"),
              "hook_box": _c("#0E1014"), "hook_ink": _c("#39FF14")},
    "arcade": {"label": "Arcade", "font": "Press Start 2P", "size": 96, "base": _c("#FFFFFF"), "active": _c("#FF3DCB"),
               "strong": _c("#3DF2FF"), "outline": 6, "pop": 108, "upper": True, "per": 2, "shadow": 6,
               "hook_box": _c("#1B1038"), "hook_ink": _c("#3DF2FF")},
    "street": {"label": "Street", "font": "Bungee", "size": 180, "base": _c("#FFFFFF"), "active": _c("#0E1014"),
               "strong": _c("#FFD400"), "outline": 6, "pop": 108, "upper": True, "per": 2, "box": _c("#FFD400"),
               "box_pad": 12, "hook_box": _c("#FFD400"), "hook_ink": _c("#0E1014")},
    "headline": {"label": "Headline", "font": "Alfa Slab One", "size": 132, "base": _c("#FFF4D6"), "active": _c("#FF5A36"),
                 "strong": _c("#FFD23F"), "outline": 7, "pop": 110, "upper": True, "per": 2, "shadow": 5,
                 "hook_box": _c("#FF5A36"), "hook_ink": _c("#FFFFFF")},
    # "swipe": a bar that draws itself from left to right behind the word being said (in "swipe_ms"), "swipe_h" its
    # height as a share of the line (1.0 a full block, about 0.4 a highlighter stroke low on the word).
    "swipe": {"label": "Swipe", "font": "Archivo Black", "size": 128, "base": _c("#FFFFFF"), "active": _c("#111111"),
              "strong": _c("#FFE600"), "outline": 6, "pop": 106, "upper": True, "per": 3, "shadow": 3,
              "swipe": _c("#FFE600"), "swipe_h": 1.0, "swipe_ms": 200, "hook_box": _c("#FFE600"), "hook_ink": _c("#111111")},
    "highlighter": {"label": "Highlighter", "font": "Poppins ExtraBold", "size": 116, "base": _c("#FFFFFF"),
                    "active": _c("#FFFFFF"), "strong": _c("#FFFFFF"), "outline": 6, "pop": 104, "upper": False, "per": 4,
                    "shadow": 3, "swipe": _c("#FF3D7F"), "swipe_h": 0.62, "swipe_ms": 320, "swipe_alpha": "00"},
    "marker": {"label": "Marker", "font": "Permanent Marker", "size": 150, "base": _c("#FFFFFF"), "active": _c("#FFE14D"),
               "strong": _c("#FF7A59"), "outline": 6, "pop": 110, "upper": False, "per": 3, "shadow": 3},
    "editorial": {"label": "Editorial", "font": "DM Serif Display", "size": 140, "base": _c("#FFFFFF"), "active": _c("#F5C97B"),
                  "strong": _c("#F5C97B"), "outline": 2, "pop": 102, "upper": False, "per": 4, "shadow": 4,
                  "hook_box": _c("#F6F1E7"), "hook_ink": _c("#1A1A1A")},
    "luxe": {"label": "Luxe", "font": "DM Serif Display", "size": 122, "base": _c("#F6E7C1"), "active": _c("#FFFFFF"),
             "strong": _c("#FFFFFF"), "outline": 0, "pop": 103, "upper": True, "per": 3, "spacing": 8,
             "plate": _c("#0A0A0A"), "plate_alpha": "50", "hook_box": _c("#0A0A0A"), "hook_ink": _c("#F6E7C1")},
    "candy": {"label": "Candy", "font": "Paytone One", "size": 150, "base": _c("#FFFFFF"), "active": _c("#FF7EB6"),
              "strong": _c("#7EE8FF"), "outline": 7, "outline_color": _c("#3B1D5E"), "pop": 114, "upper": False, "per": 3,
              "shadow": 4, "hook_box": _c("#FF7EB6"), "hook_ink": _c("#FFFFFF")},
    "retro": {"label": "Retro", "font": "Righteous", "size": 128, "base": _c("#FFF1D0"), "active": _c("#FFB000"),
              "strong": _c("#FFB000"), "outline": 5, "pop": 110, "upper": True, "per": 3, "glow": _c("#FF2D95"),
              "hook_box": _c("#2A1140"), "hook_ink": _c("#FFB000")},
    "mono": {"label": "Mono", "font": "Rubik Mono One", "size": 112, "base": _c("#FFFFFF"), "active": _c("#B4FF5A"),
             "strong": _c("#B4FF5A"), "outline": 5, "pop": 106, "upper": True, "per": 2,
             "hook_box": _c("#B4FF5A"), "hook_ink": _c("#0E1014")},
})
# ---------------------------------------------------------------- the premium looks (shown first in the picker)
# They use a few more keys, all optional, so every look above renders exactly as before:
#   "halo": a soft dark glow behind the letters instead of a hard outline (its blur in pixels), with "halo_bord"
#           (how far it spreads) and "halo_alpha" ("00" solid to "FF" invisible)
#   "motion": how the spoken word moves: "pop" (the classic jump, the default), "soft" (a small eased lift) or "still"
#   "reveal": what words not said yet look like: "all" (shown), "dim" (faint until said) or "build" (appear when said)
#   "tile": a rounded pill behind the spoken word (its colour), with "tile_round" (0 square to 100 fully round)
#   "chars": how many letters fit on screen at once (default 16), "plate_r" / "plate_pad": the bar's corners and width
#   "group", "blurb", "recommended": how the picker presents the look (not drawn)
PREMIUM = {
    "soft": {"label": "Soft", "group": "Clean", "recommended": True, "blurb": "Calm white captions with a soft glow. Works on anything.",
             "font": "Poppins ExtraBold", "size": 118, "base": _c("#FFFFFF"), "active": _c("#FFE14D"), "strong": _c("#FFE14D"),
             "outline": 0, "pop": 104, "upper": False, "per": 3, "halo": 6, "halo_bord": 8, "halo_alpha": "20", "motion": "soft",
             "hook_box": _c("#FFFFFF"), "hook_ink": _c("#111318")},
    "focus": {"label": "Focus", "group": "Clean", "blurb": "Upcoming words wait faintly and light up as they are said.",
              "font": "Poppins ExtraBold", "size": 108, "base": _c("#FFFFFF"), "active": _c("#FFFFFF"), "strong": _c("#8CC8FF"),
              "outline": 0, "pop": 104, "upper": False, "per": 4, "chars": 22, "halo": 6, "halo_bord": 8, "halo_alpha": "20",
              "motion": "soft", "reveal": "dim", "hook_box": _c("#FFFFFF"), "hook_ink": _c("#111318")},
    "subtitle": {"label": "Subtitle", "group": "Clean", "blurb": "Small captions low on a dark bar, like a film. For podcasts.",
                 "font": "Poppins ExtraBold", "size": 84, "base": _c("#FFFFFF"), "active": _c("#FFD54A"), "strong": _c("#FFD54A"),
                 "outline": 0, "pop": 100, "upper": False, "per": 5, "chars": 26, "motion": "still", "cap_pos": 78,
                 "plate": _c("#0B0D12"), "plate_alpha": "50", "plate_r": 18, "plate_pad": 26,
                 "hook_box": _c("#0B0D12"), "hook_ink": _c("#FFFFFF")},
    "impact": {"label": "Impact", "group": "Bold", "blurb": "Big capitals, two words at a time. For hot takes and motivation.",
               "font": "Archivo Black", "size": 136, "base": _c("#FFFFFF"), "active": _c("#FFE14D"), "strong": _c("#FFE14D"),
               "outline": 5, "pop": 110, "upper": True, "per": 2, "halo": 9, "halo_bord": 10, "halo_alpha": "30",
               "hook_box": _c("#FFE14D"), "hook_ink": _c("#111318")},
    "oneword": {"label": "One word", "group": "Bold", "blurb": "One huge word at a time. Fast and punchy.",
                "font": "Anton", "size": 196, "base": _c("#FFFFFF"), "active": _c("#FFFFFF"), "strong": _c("#FFE14D"),
                "outline": 4, "pop": 108, "upper": True, "per": 1, "chars": 14, "halo": 10, "halo_bord": 12, "halo_alpha": "28",
                "hook_box": _c("#FFFFFF"), "hook_ink": _c("#111318")},
    "pill": {"label": "Pill", "group": "Boxed", "recommended": True, "blurb": "The spoken word sits on a blue pill. Clear and modern.",
             "font": "Poppins ExtraBold", "size": 116, "base": _c("#FFFFFF"), "active": _c("#FFFFFF"), "strong": _c("#9CC3FF"),
             "outline": 0, "pop": 104, "upper": False, "per": 3, "halo": 6, "halo_bord": 8, "halo_alpha": "20", "motion": "soft",
             "tile": _c("#1463FF"), "tile_round": 100, "tile_pad": 12, "hook_box": _c("#1463FF"), "hook_ink": _c("#FFFFFF")},
    "glide": {"label": "Glide", "group": "Boxed", "blurb": "Bold capitals; the spoken word flips to dark on a white pill.",
              "font": "Archivo Black", "size": 118, "base": _c("#FFFFFF"), "active": _c("#111318"), "strong": _c("#FFE14D"),
              "outline": 0, "pop": 104, "upper": True, "per": 3, "halo": 8, "halo_bord": 8, "halo_alpha": "28", "motion": "soft",
              "tile": _c("#FFFFFF"), "tile_round": 100, "tile_pad": 12, "hook_box": _c("#FFFFFF"), "hook_ink": _c("#111318")},
    "banner": {"label": "Banner", "group": "Boxed", "blurb": "Dark words on a clean white bar. Easy to read over busy video.",
               "font": "Poppins ExtraBold", "size": 100, "base": _c("#14161C"), "active": _c("#1463FF"), "strong": _c("#1463FF"),
               "outline": 0, "pop": 100, "upper": False, "per": 3, "motion": "still",
               "plate": _c("#FFFFFF"), "plate_alpha": "00", "plate_r": 26, "plate_pad": 30,
               "hook_box": _c("#14161C"), "hook_ink": _c("#FFFFFF")},
    "highlighter": {"label": "Highlighter", "group": "Boxed", "blurb": "A yellow marker swipe behind the spoken word.",
                    "font": "Poppins ExtraBold", "size": 116, "base": _c("#FFFFFF"), "active": _c("#111318"), "strong": _c("#FFE14D"),
                    "outline": 0, "pop": 102, "upper": False, "per": 3, "halo": 6, "halo_bord": 8, "halo_alpha": "20",
                    "motion": "still", "tile": _c("#FFE14D"), "tile_round": 22, "tile_pad": 10,
                    "hook_box": _c("#FFE14D"), "hook_ink": _c("#111318")},
    "serif": {"label": "Serif", "group": "Elegant", "blurb": "A refined serif that builds softly. For stories and interviews.",
              "font": "DM Serif Display", "size": 128, "base": _c("#FFF7EA"), "active": _c("#FFFFFF"), "strong": _c("#F5C97B"),
              "outline": 0, "pop": 100, "upper": False, "per": 4, "chars": 20, "halo": 9, "halo_bord": 8, "halo_alpha": "20",
              "motion": "still", "reveal": "dim", "hook_box": _c("#F6F1E7"), "hook_ink": _c("#1A1A1A")},
    "spaced": {"label": "Spaced", "group": "Elegant", "blurb": "Tall, airy capitals; each word appears as it is said.",
               "font": "Bebas Neue", "size": 150, "base": _c("#FFFFFF"), "active": _c("#FFFFFF"), "strong": _c("#9CC3FF"),
               "outline": 0, "pop": 100, "upper": True, "per": 3, "spacing": 8, "halo": 8, "halo_bord": 7, "halo_alpha": "20",
               "motion": "still", "reveal": "build", "hook_box": _c("#FFFFFF"), "hook_ink": _c("#111318")},
    "sticker": {"label": "Sticker", "group": "Playful", "blurb": "Rounded, friendly capitals. For comedy and reactions.",
                "font": "Lilita One", "size": 146, "base": _c("#FFFFFF"), "active": _c("#FFE14D"), "strong": _c("#7EE8FF"),
                "outline": 7, "outline_color": _c("#1A1530"), "pop": 112, "upper": True, "per": 2, "halo": 9, "halo_bord": 12,
                "halo_alpha": "30", "hook_box": _c("#FFE14D"), "hook_ink": _c("#1A1530")},
}
for _v in STYLES.values():
    _v.setdefault("group", "Classic")
STYLES = {**PREMIUM, **STYLES}          # premium looks first; every older look keeps its id and its exact look
DEFAULT_LOOK = "soft"                    # what new videos and studios start with
HOOK = {"font": "Poppins ExtraBold", "size": 96, "ink": "14100E", "box": "FFFFFF", "pad_x": 36, "pad_y": 22, "radius": 26,
        "max_w": 900}
FONT_FILES = {"Poppins ExtraBold": "Poppins-ExtraBold.ttf", "Anton": "Anton-Regular.ttf", "Archivo Black": "ArchivoBlack-Regular.ttf",
              "Bebas Neue": "BebasNeue-Regular.ttf", "Bangers": "Bangers-Regular.ttf", "Luckiest Guy": "LuckiestGuy-Regular.ttf",
              "Titan One": "TitanOne-Regular.ttf", "Lilita One": "LilitaOne-Regular.ttf", "Kanit Black": "Kanit-Black.ttf",
              "Kanit Black Italic": "Kanit-BlackItalic.ttf", "Barlow Condensed ExtraBold": "BarlowCondensed-ExtraBold.ttf",
              "Russo One": "RussoOne-Regular.ttf", "Press Start 2P": "PressStart2P-Regular.ttf", "Bungee": "Bungee-Regular.ttf",
              "Alfa Slab One": "AlfaSlabOne-Regular.ttf", "Permanent Marker": "PermanentMarker-Regular.ttf",
              "DM Serif Display": "DMSerifDisplay-Regular.ttf", "Paytone One": "PaytoneOne-Regular.ttf",
              "Righteous": "Righteous-Regular.ttf", "Rubik Mono One": "RubikMonoOne-Regular.ttf"}
CAP_MAX_W = 960   # captions never run wider than this, whatever is said

# Chinese captions (Bilibili streams, and any video spoken in Mandarin). None of the looks' fonts has Chinese
# characters, so a caption with any is drawn in a cut-down bold Noto Sans SC instead (studio/fonts, SIL Open Font
# License): the GB 2312 characters plus the common Big5 ones, since speech-to-text sometimes writes traditional
# characters. It is kept out of FONT_FILES so it is never offered as a look's font or sent to the page.
CJK_FONT = "Noto Sans SC Syno"
EXTRA_FONTS = {CJK_FONT: "NotoSansSCSyno-Bold.ttf"}
_HAN = re.compile(r"[㐀-䶿一-鿿豈-﫿]")
CJK_CHARS = 9          # characters on one caption line in Chinese (each is about as wide as two Latin letters)


def has_cjk(text) -> bool:
    """Does this text have Chinese characters in it?"""
    return bool(_HAN.search(str(text or "")))


class _Font:
    """Measures text exactly as the renderer will draw it, so every word can be placed by hand: the highlighted
    word can grow without pushing its neighbours, and the heading box fits its text."""
    _cache: dict = {}

    def __init__(self, name):
        import struct
        path = Path(__file__).resolve().parent / "fonts" / (FONT_FILES.get(name) or EXTRA_FONTS.get(name)
                                                             or FONT_FILES["Poppins ExtraBold"])
        d = path.read_bytes()
        tables = {}
        for i in range(struct.unpack(">H", d[4:6])[0]):
            tag, _, off, _ = struct.unpack(">4sIII", d[12 + 16 * i: 28 + 16 * i])
            tables[tag] = off
        self.upm = struct.unpack(">H", d[tables[b"head"] + 18: tables[b"head"] + 20])[0]
        o = tables[b"OS/2"]
        self.asc, self.desc = struct.unpack(">HH", d[o + 74: o + 78])      # what the renderer sizes the font by
        self.cap = struct.unpack(">h", d[o + 88: o + 90])[0] or int(self.upm * 0.7)
        self.path = str(path)
        self._pil = {}

    @classmethod
    def get(cls, name):
        if name not in cls._cache:
            cls._cache[name] = cls(name)
        return cls._cache[name]

    def em(self, size):
        return size * self.upm / (self.asc + self.desc)

    def width(self, text, size):
        """Pixels wide at this ASS size."""
        try:
            from PIL import ImageFont
            if "f" not in self._pil:
                self._pil["f"] = ImageFont.truetype(self.path, 200)
            return self._pil["f"].getlength(text) * self.em(size) / 200
        except Exception:  # noqa: BLE001 - no measuring library: a fair estimate keeps clips rendering
            return len(text) * self.em(size) * 0.62

    def cap_shift(self, size):
        """How far below the anchor the middle of a capital letter sits when text is centred on a point."""
        return ((self.asc - self.desc) / 2 - self.cap / 2) * size / (self.asc + self.desc)


# Each word appears this many seconds before its measured start. A caption shown a moment early reads as "on time";
# one shown exactly on the stamp (or later) feels late. SYNOFEX_CAPTION_LEAD changes it (0 turns it off).
CAPTION_LEAD = max(0.0, min(0.3, float(config.env("SYNOFEX_CAPTION_LEAD", "0.05") or 0.05)))
def install_fonts():
    """Copy the bundled caption fonts next to the data, so captions look the same on every machine and server."""
    src = Path(__file__).resolve().parent / "fonts"
    for f in src.glob("*.ttf"):
        if not (config.FONTS_DIR / f.name).exists():
            shutil.copyfile(f, config.FONTS_DIR / f.name)


# ---------------------------------------------------------------- short work folders
# Clips, reels and exports are made in a short work folder and moved into place (ffmpeg's caption step cannot open
# long paths on Windows, and a drive letter's colon would break the filter). All work folders sit in one place,
# next to one shared copy of the caption fonts ("f"), so each render points at "../f" instead of copying every
# font, and a folder left behind by a crash is easy to find and clear (housekeeping, work_sweep).
WORK_ROOT = Path(tempfile.gettempdir()) / "syno-work"
FONTS_REL = "../f"
_fonts_ready = {"at": 0.0}


def _shared_fonts():
    """The caption fonts in WORK_ROOT/f, copied once (and again if that folder was cleared)."""
    import os
    import time
    d = WORK_ROOT / "f"
    if time.time() - _fonts_ready["at"] < 60 and d.is_dir():
        return
    d.mkdir(parents=True, exist_ok=True)
    for f in config.FONTS_DIR.glob("*.ttf"):
        t = d / f.name
        try:
            if not t.is_file() or t.stat().st_size != f.stat().st_size:
                tmp = d / f".{f.name}.{os.getpid()}.part"
                shutil.copyfile(f, tmp)
                os.replace(tmp, t)
        except OSError:
            pass
    _fonts_ready["at"] = time.time()


def workdir(prefix: str) -> Path:
    """A new, empty work folder (removed by the caller when done). Captions in it use fontsdir=../f."""
    WORK_ROOT.mkdir(parents=True, exist_ok=True)
    _shared_fonts()
    return Path(tempfile.mkdtemp(prefix=prefix, dir=WORK_ROOT))


def work_sweep(older_than: float = 6 * 3600) -> int:
    """Work folders left behind (a crash, a killed worker): removed once nothing in them changed for `older_than`
    seconds. Also the older loose ones made before WORK_ROOT existed (pk*, pj*, pe*, rl* with our files inside).
    Returns how many were removed."""
    import re as _re
    import time
    now, n = time.time(), 0

    def newest(p: Path) -> float:
        t = p.stat().st_mtime
        for x in p.rglob("*"):
            try:
                t = max(t, x.stat().st_mtime)
            except OSError:
                pass
        return t

    cands = [p for p in WORK_ROOT.iterdir() if p.is_dir() and p.name != "f"] if WORK_ROOT.is_dir() else []
    tmp = Path(tempfile.gettempdir())
    try:
        for p in tmp.iterdir():
            if _re.fullmatch(r"(pk|pj|pe|rl)[a-z0-9_]{8}", p.name) and p.is_dir() and (
                    (p / "f").is_dir() or any(p.glob("*.ass")) or (p / "out.mp4").exists() or (p / "err.txt").exists()):
                cands.append(p)
    except OSError:
        pass
    for p in cands:
        try:
            if now - newest(p) > older_than:
                shutil.rmtree(p, ignore_errors=True)
                n += not p.exists()
        except OSError:
            pass
    return n


LAYOUTS = {"face": "Follow the speaker (auto)", "blur": "Full frame + blurred fill", "zoom": "Zoomed in + blurred fill",
           "crop": "Fill the screen (centre crop)", "split": "Facecam split: streamer on top, game below"}


def _ts(t):
    t = max(0.0, t)
    h, m = int(t // 3600), int(t % 3600 // 60)
    return f"{h}:{m:02d}:{t % 60:05.2f}"


def _clean(text):
    return re.sub(r"[\x00-\x1f\x7f]+", " ", re.sub(r"[{}\\]", "", str(text))).strip()


def _key(word):
    return re.sub(r"[^a-z0-9']", "", word.lower())


def _groups(words, per, chars=16):
    """Words into caption lines. A word marked "br": "new" starts a line; "keep" stays on the line before (up to 12
    words, or the look's own number when that is more). Without marks, the look's own rule."""
    out, cur = [], []
    for w in words:
        brk = w.get("br")
        if cur and (brk == "new" or (len(cur) >= max(12, per) if brk == "keep" else
                    len(cur) >= per or sum(len(x["w"]) for x in cur) + len(w["w"]) > chars
                    or w["s"] - cur[-1]["e"] > 0.45 or cur[-1]["w"][-1:] in ".?!")):
            out.append(cur)
            cur = []
        cur.append(w)
    if cur:
        out.append(cur)
    return out


def geometry(src_w, src_h, layout, share=40, pos="top"):
    """Where the video sits in the 1080x1920 frame, and where hook and captions go. Returns (layout, height of the
    picture's main part, heading place, caption place). For "split", `share` is how much of the frame the webcam
    part takes (35, 40 or 50 percent) and the main part is the webcam; `pos` puts it on top (the default) or at the
    bottom. The heading sits at the top of the webcam part and the captions on the line between the two parts."""
    if src_h >= src_w and layout != "crop":
        layout = "crop"  # already vertical or square: nothing to gain from a blurred fill
    if layout == "split":
        from .facecam import SHARES
        share = min(SHARES, key=lambda s: abs(s - (share or 40)))
        top_h = int(round(H * share / 100 / 2)) * 2
        # heading at the top of the webcam part, clear of the game (the owner's call: the game stays clean)
        head = max(120, min(200, top_h // 4))
        if pos == "bottom":
            return layout, top_h, H - top_h + head, H - top_h
        return layout, top_h, head, top_h
    if layout == "face":
        return layout, H, 300, 1380     # full screen like a centre crop, but the crop follows the speaker
    if layout == "blur":
        fg_h = min(H, int(round(W * src_h / src_w / 2)) * 2)
    elif layout == "zoom":
        fg_h = 1000
    else:
        fg_h = H
    top = (H - fg_h) // 2
    if layout == "crop":
        return layout, fg_h, 300, 1380
    return layout, fg_h, max(230, top - 190), min(1640, top + fg_h + 180)


def _round_rect(x0, y0, x1, y1, r) -> str:
    """A box with rounded corners, as a drawing the caption renderer understands."""
    r = min(r, (y1 - y0) / 2, (x1 - x0) / 2)
    n = lambda v: f"{v:.0f}"                                                         # noqa: E731
    return (f"m {n(x0 + r)} {n(y0)} l {n(x1 - r)} {n(y0)} b {n(x1)} {n(y0)} {n(x1)} {n(y0)} {n(x1)} {n(y0 + r)} "
            f"l {n(x1)} {n(y1 - r)} b {n(x1)} {n(y1)} {n(x1)} {n(y1)} {n(x1 - r)} {n(y1)} "
            f"l {n(x0 + r)} {n(y1)} b {n(x0)} {n(y1)} {n(x0)} {n(y1)} {n(x0)} {n(y1 - r)} "
            f"l {n(x0)} {n(y0 + r)} b {n(x0)} {n(y0)} {n(x0)} {n(y0)} {n(x0 + r)} {n(y0)}")


def _hook_events(hook, dur, y, tile=None, ink=None, fade=True):
    """The heading: dark text in a white rounded box that fits it, on one line or two balanced ones."""
    f, size = _Font.get(CJK_FONT if has_cjk(hook) else HOOK["font"]), HOOK["size"]
    words = hook.split()
    if not words:
        return []
    sep = " "
    if len(words) == 1 and has_cjk(hook):     # Chinese is written without spaces: any character may start the 2nd line
        words, sep = list(hook), ""
    lines = [sep.join(words)]
    if f.width(lines[0], size) > HOOK["max_w"] and len(words) > 1:      # two lines, split where they come out most even
        cut = min(range(1, len(words)), key=lambda i: max(f.width(sep.join(words[:i]), size), f.width(sep.join(words[i:]), size)))
        lines = [sep.join(words[:cut]), sep.join(words[cut:])]
    widest = max(f.width(l, size) for l in lines)
    if widest > HOOK["max_w"]:
        size = max(40, int(size * HOOK["max_w"] / widest))
        widest = max(f.width(l, size) for l in lines)
    line_h = f.em(size) * 1.16
    bw, bh = widest + 2 * HOOK["pad_x"], line_h * len(lines) + 2 * HOOK["pad_y"]
    x0, y0 = (W - bw) / 2, y - bh / 2
    box = _round_rect(x0, y0, x0 + bw, y0 + bh, HOOK["radius"])
    span = f"{_ts(0)},{_ts(dur)}"
    box_col, ink_tag = tile or HOOK["box"], f"\\c&H{ink}&" if ink else ""
    fad = "\\fad(160,0)" if fade else ""          # a later part of a reel: the heading is simply there
    ev = [f"Dialogue: 3,{span},Hook,,0,0,0,,{{\\an7\\pos(0,0){fad}\\c&H{box_col}&\\p1}}{box}{{\\p0}}"]
    for i, line in enumerate(lines):
        cy = y - line_h * (len(lines) - 1) / 2 + i * line_h - f.cap_shift(size)
        ev.append(f"Dialogue: 4,{span},Hook,,0,0,0,,{{\\an5\\pos({W // 2},{cy:.0f}){fad}\\fs{size}{ink_tag}}}{line}")
    return ev


def build_ass(words, start, end, hook, style_name, highlight, hook_y, cap_y, st=None, hook_fade=True, play_h=None,
              cap_x=None) -> str:
    """Captions as an ASS file. Everything is placed on a frame 1080 wide. `play_h`: the frame's height in those
    units when the video is not 1080x1920 (the video editor's other shapes); left out, the frame is 1080x1920."""
    st = st or STYLES.get(style_name, STYLES["bounce"])       # `st`: a person's own look (studio/looks.py)
    words = [dict(w, s=w["s"] - CAPTION_LEAD, e=w["e"] - CAPTION_LEAD) for w in words]
    strong = {_key(h) for h in highlight if _key(h)}
    cjk = any(has_cjk(w.get("w")) for w in words if start - 0.05 <= w["s"] < end)
    if cjk:            # Chinese: drawn in the Chinese font, a few characters a line, no spaces between the words
        st = dict(st, font=CJK_FONT, chars=min(int(st.get("chars", 16)), CJK_CHARS), spacing=0)
    hook_font = CJK_FONT if has_cjk(hook) else HOOK["font"]
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H if play_h is None else int(round(play_h))}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{st['font']},{st['size']},&H00{st['base']},&H00{st['base']},&H00{st.get('outline_color', '000000')},&H78000000,0,0,0,0,100,100,{st.get('spacing', 0)},0,1,{st['outline']},{st.get('shadow', 0)},5,0,0,0,1
Style: CapBox,{st['font']},{st['size']},&H00{st['active']},&H00{st['active']},&H00{st.get('box', '000000')},&H00{st.get('box', '000000')},0,0,0,0,100,100,{st.get('spacing', 0)},0,3,{st.get('box_pad', 10)},0,5,0,0,0,1
Style: Hook,{hook_font},{HOOK['size']},&H00{HOOK['ink']},&H00{HOOK['ink']},&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    dur = end - start
    ev = _hook_events(_clean(hook), dur, hook_y, st.get("hook_box"), st.get("hook_ink"), hook_fade)
    boxed, pad = bool(st.get("box")), st.get("box_pad", 10) if st.get("box") else 0
    tile, motion, reveal = st.get("tile"), st.get("motion", "pop"), st.get("reveal", "all")
    if tile:
        pad = st.get("tile_pad", 16)                           # room for the pill on both sides of each word
    halo = (f"\\1a&HFF&\\bord{st.get('halo_bord', 6)}\\shad0\\3c&H000000&\\3a&H{st.get('halo_alpha', '50')}&"
            f"\\blur{st['halo']}") if st.get("halo") else ""
    wait_a = "\\1a&HA6&\\3a&HA6&" if reveal == "dim" else ""
    glow = f"\\3c&H{st['glow']}&\\bord{st['outline'] + 5}\\blur7" if st.get("glow") else ""
    f, sp = _Font.get(st["font"]), st.get("spacing", 0)
    wide = lambda t, size: f.width(t, size) + sp * len(t)          # noqa: E731 - letter spacing makes words wider
    inside = [dict(w, w=_clean(w["w"])) for w in words if w["s"] >= start - 0.05 and w["s"] < end]
    inside = [w for w in inside if w["w"]]
    groups = _groups(inside, st["per"], st.get("chars", 16))
    for gi, g in enumerate(groups):
        g_start = max(0.0, g[0]["s"] - start)
        g_end = min(g[-1]["e"] + 0.25, groups[gi + 1][0]["s"] if gi + 1 < len(groups) else end) - start
        if g_end - g_start < 0.02:
            continue
        texts = []
        for x in g:
            t = re.sub(r"[.,;:]+$", "", x["w"])
            t = t.upper() if st["upper"] else t
            if x.get("emoji"):                                 # the person's emoji after the word
                t += " " + _clean(x["emoji"])
            texts.append(t)
        size = st["size"]
        gap = (0 if cjk else f.width("n n", size) - 2 * f.width("n", size)) + (2 * st["outline"] + 6 + 2 * pad) * size / st["size"]   # a space, plus room for both outlines (and the tile)
        total = sum(wide(t, size) for t in texts) + gap * (len(texts) - 1)
        if total > CAP_MAX_W:                                  # a long phrase: shrink it to fit, never run off the frame
            size = max(36, int(size * CAP_MAX_W / total))
            gap = (0 if cjk else f.width("n n", size) - 2 * f.width("n", size)) + (2 * st["outline"] + 6 + 2 * pad) * size / st["size"]   # a space, plus room for both outlines (and the tile)
            total = sum(wide(t, size) for t in texts) + gap * (len(texts) - 1)
        cy = cap_y - f.cap_shift(size)
        x = (W - total) / 2
        if cap_x is not None:                                  # the person moved the captions sideways: centred there, kept on the frame
            x = max(24.0, min(W - 24.0 - total, cap_x - total / 2)) if total < W - 48 else x
        if st.get("plate"):                                    # a bar behind the whole line
            half, side = f.em(size) * 0.66 + 14, st.get("plate_pad", 30) + pad
            ev.append(f"Dialogue: 0,{_ts(g_start)},{_ts(g_end)},Cap,,0,0,0,,{{\\an7\\pos(0,0)\\bord0\\shad0\\c&H{st['plate']}&"
                      f"\\1a&H{st.get('plate_alpha', '40')}&\\p1}}{_round_rect(x - side, cap_y - half, x + total + side, cap_y + half, st.get('plate_r', 22))}{{\\p0}}")
        p = st["pop"]
        for i, (w, t) in enumerate(zip(g, texts)):
            wd = wide(t, size)
            p = max(104, min(st["pop"], 100 + int(2200 / max(wd, 1))))   # long words grow less, so they never touch their neighbours
            pos = f"\\an5\\pos({x + wd / 2:.0f},{cy:.0f})\\fs{size}"
            x += wd + gap
            a = max(g_start, w["s"] - start)
            b = (g[i + 1]["s"] - start) if i + 1 < len(g) else g_end
            hl = w.get("hl")                                   # the person marked it, or else the given keywords
            base = st["strong"] if (hl if hl is not None else _key(w["w"]) in strong) else st["base"]
            if halo:                                                                  # the soft glow behind the word
                h0 = a if reveal in ("build", "dim") else g_start
                if reveal == "dim" and a - g_start >= 0.02:                           # a faint glow while it waits
                    ev.append(f"Dialogue: 0,{_ts(g_start)},{_ts(a)},Cap,,0,0,0,,{{{pos}{halo}\3a&HC0&}}{t}")
                if g_end - h0 >= 0.02:
                    ev.append(f"Dialogue: 0,{_ts(h0)},{_ts(g_end)},Cap,,0,0,0,,{{{pos}{halo}}}{t}")
            if tile and b - a >= 0.02:                                                # a rounded pill behind the spoken word
                th = f.em(size) * 0.9 + 2 * st.get("tile_pad_y", 8)
                cx, x0 = x - gap - wd / 2, x - gap - wd - pad
                r = th / 2 * st.get("tile_round", 100) / 100
                ev.append(f"Dialogue: 1,{_ts(a)},{_ts(b)},Cap,,0,0,0,,{{\\an7\\pos(0,0)\\bord0\\shad0\\c&H{tile}&\\p1}}"
                          f"{_round_rect(x0, cap_y - th / 2, x0 + wd + 2 * pad, cap_y + th / 2, r)}{{\\p0}}")
            swipe_reveal = None
            if st.get("swipe") and b - a >= 0.02:                                     # a bar drawn in behind the spoken word
                th = f.em(size) * 0.92 + 16
                bh = th * max(0.2, min(1.0, float(st.get("swipe_h", 1.0))))
                x0, x1 = x - gap - wd - 10, x - gap + 10
                y1 = cap_y + th / 2 if bh >= th else cap_y + th * 0.30     # a stroke sits across the lower half of the letters
                y0 = y1 - bh
                ms = int(max(60, min(600, st.get("swipe_ms", 200))))
                ev.append(f"Dialogue: 1,{_ts(a)},{_ts(b)},Cap,,0,0,0,,{{\\an7\\pos(0,0)\\bord0\\shad0\\c&H{st['swipe']}&"
                          f"\\1a&H{st.get('swipe_alpha', '00')}&\\clip({x0:.0f},{y0 - 2:.0f},{x0 + 1:.0f},{y1 + 2:.0f})"
                          f"\\t(0,{ms},0.5,\\clip({x0:.0f},{y0 - 2:.0f},{x1:.0f},{y1 + 2:.0f}))\\p1}}"
                          f"{_round_rect(x0, y0, x1, y1, min(14, bh / 3))}{{\\p0}}")
                if bh >= th:
                    # While the bar draws in, the part of the word it has not reached yet stays in the normal colour
                    # with its outline (dark text on the dark picture would vanish there); the rest turns dark on the bar.
                    sweep = (f"({x0:.0f},0,{x0 + 1:.0f},{H})", f"({x0:.0f},0,{x1:.0f},{H})")
                    swipe_reveal = (f"\\clip{sweep[0]}\\t(0,{ms},0.5,\\clip{sweep[1]})",
                                    f"\\iclip{sweep[0]}\\t(0,{ms},0.5,\\iclip{sweep[1]})")
            if a - g_start >= 0.02 and reveal != "build":                             # waiting to be said
                ev.append(f"Dialogue: 1,{_ts(g_start)},{_ts(a)},Cap,,0,0,0,,{{{pos}\\c&H{base}&{wait_a}}}{t}")
            if b - a >= 0.02:                                                         # being said: colour and a quick pop, in front
                move = {"soft": f"\\t(0,140,0.6,\\fscx{min(p, 105)}\\fscy{min(p, 105)})", "still": ""}.get(
                    motion, f"\\fscx94\\fscy94\\t(0,90,\\fscx{p}\\fscy{p})\\t(90,200,\\fscx{p - 5}\\fscy{p - 5})")
                bare = "\\bord0\\shad0" if st.get("swipe") else ""   # on its bar the word needs no outline (it would hide the bar)
                reveal_on, reveal_off = swipe_reveal if swipe_reveal else ("", "")
                ev.append(f"Dialogue: 2,{_ts(a)},{_ts(b)},{'CapBox' if boxed else 'Cap'},,0,0,0,,{{{pos}\\c&H{st['active']}&{glow}{bare}"
                          f"{reveal_on}{move}}}{t}")
                if reveal_off:
                    ev.append(f"Dialogue: 2,{_ts(a)},{_ts(b)},Cap,,0,0,0,,{{{pos}\\c&H{base}&{reveal_off}{move}}}{t}")
            if g_end - b >= 0.02:                                                     # said
                back = {"soft": f"\\fscx{min(p, 105)}\\fscy{min(p, 105)}\\t(0,120,\\fscx100\\fscy100)", "still": ""}.get(
                    motion, f"\\fscx{p - 5}\\fscy{p - 5}\\t(0,90,\\fscx100\\fscy100)")
                ev.append(f"Dialogue: 1,{_ts(b)},{_ts(g_end)},Cap,,0,0,0,,{{{pos}\\c&H{base}&{back}}}{t}")
    return head + "\n".join(ev) + "\n"


def zoom_plan(words: list, strong: set, cuts: list, dur: float) -> list:
    """Where the picture zooms in a finished clip, on its own clock: [(start, hold_end, kind)] with kind "push" (eased
    in on a key word) or "punch" (instant, on a jump cut, so the cut looks meant). Rules from studio/timing.py: never in
    the first second, never closer than ZOOM_MIN_GAP, each held briefly and eased back."""
    from . import timing
    marks = [(c, "punch") for c in cuts if 1.0 <= c <= dur - 1.0]
    for w in words:
        if (w.get("hl") if w.get("hl") is not None else _key(w.get("w", "")) in strong) and 1.0 <= w["s"] <= dur - 1.2:
            marks.append((w["s"], "push"))
    out, last = [], -9.0
    for t, kind in sorted(marks):
        if t - last < timing.ZOOM_MIN_GAP:
            continue
        hold = min(t + 1.2, dur - 0.4)
        out.append((round(t, 3), round(hold, 3), kind))
        last = t
    return out[:14]                                          # a long expression costs time on every frame


def zoom_filter(plan: list) -> str:
    """The ffmpeg steps that zoom the finished 1080x1920 picture by `plan` (see zoom_plan), anchored on the middle,
    which is where the speaker is framed. Empty when there is nothing to zoom."""
    from . import timing
    if not plan:
        return ""
    parts = []
    for a, b, kind in plan:
        amt = round((timing.ZOOM_JUMP if kind == "punch" else timing.ZOOM_PUSH) - 1.0, 3)
        rise = 0.001 if kind == "punch" else timing.ZOOM_PUSH_MS / 1000
        x = f"min(1,(t-{a})/{rise})"
        up = f"(1-pow(1-{x},3))"                          # ease out (cubic)
        down = f"(1-min(1,(t-{b})/0.25))"
        parts.append(f"{amt}*if(between(t,{a},{b}),{up},if(between(t,{b},{b + 0.25:.3f}),{down},0))")
    z = "(1+" + "+".join(parts) + ")"                    # inside 'quotes', so its commas need no escaping
    return (f"scale=w='2*trunc({W}*{z}/2)':h='2*trunc({H}*{z}/2)':eval=frame:flags=bicubic,"
            f"crop={W}:{H}:'(iw-{W})/2':'(ih-{H})/2'")


def _filter(layout, fg_h, track=None, vin="0:v", split=None):
    if layout == "split" and split:
        # Facecam split, in one pass: the webcam box is cut out and enlarged into the top part (sharpened a little,
        # because a small webcam is blown up about 3x), the game box is cut out into the bottom part, and the two are
        # stacked. Each part is filled without stretching (scaled up to cover, then trimmed to size).
        (cx, cy, cw, ch), (gx, gy, gw, gh), bot = split["cam"], split["game"], H - fg_h
        low = split.get("pos") == "bottom"                 # the webcam under the game instead of above it
        # Webcam sync: the webcam picture alone is shown a little later (its first frame held) or earlier (its start
        # dropped, its last frame held), so lips and voice meet when the stream sent them apart. The game is untouched.
        sync = max(-0.5, min(0.5, float(split.get("sync") or 0) / 1000.0))
        shift = (f",tpad=start_duration={sync:.3f}:start_mode=clone" if sync >= 0.02 else
                 f",trim=start={-sync:.3f},setpts=PTS-STARTPTS,tpad=stop_duration={-sync:.3f}:stop_mode=clone" if sync <= -0.02 else "")
        seam = bot if low else fg_h
        line = f",drawbox=x=0:y={seam - 3}:w={W}:h=6:color=black@0.85:t=fill" if split.get("line") else ""
        return (f"[{vin}]fps={config.OUT_FPS},split=2[fca][fga];"
                f"[fca]crop={cw}:{ch}:{cx}:{cy},scale={W}:{fg_h}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={W}:{fg_h},unsharp=5:5:0.7:5:5:0.0{shift}[fct];"
                f"[fga]crop={gw}:{gh}:{gx}:{gy},scale={W}:{bot}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={W}:{bot}[fcb];"
                f"{'[fcb][fct]' if low else '[fct][fcb]'}vstack=inputs=2:shortest=1{line},setsar=1[v0];")
    if layout == "face" and track:
        return (f"[{vin}]fps={config.OUT_FPS},crop={track['w']}:{track['h']}:x='{track['x']}':y=0,"
                f"scale={W}:{H}:flags=lanczos,setsar=1[v0];")
    if layout == "crop":
        return f"[{vin}]fps={config.OUT_FPS},scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,crop={W}:{H},setsar=1[v0];"
    return (f"[{vin}]fps={config.OUT_FPS},split=2[a][b];"
            f"[a]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,boxblur=6:2,"
            f"scale={W}:{H},eq=brightness=-0.14:saturation=1.15[bg];"
            f"[b]scale={W}:{fg_h}:force_original_aspect_ratio=increase:flags=lanczos,crop={W}:{fg_h}[fg];"
            f"[bg][fg]overlay=0:(H-h)/2,setsar=1[v0];")


# Which video encoder to use. "auto" tries the graphics card first (NVIDIA NVENC, then Intel QuickSync) and falls
# back to the processor (x264). An encoder that fails once is not tried again until the app restarts.
ENCODER = (config.env("SYNOFEX_ENCODER") or "auto").strip().lower()
_X264 = (config.env("SYNOFEX_X264_PRESET") or "veryfast").strip().lower()
if _X264 not in ("ultrafast", "superfast", "veryfast", "faster", "fast", "medium"):
    _X264 = "veryfast"
_ENCODERS = {
    "nvenc": ["yuv420p", "-c:v", "h264_nvenc", "-preset", "p5", "-tune", "hq", "-rc", "vbr", "-cq", "19", "-b:v", "0",
              "-spatial-aq", "1"],
    "qsv": ["nv12", "-c:v", "h264_qsv", "-global_quality", "20", "-preset", "fast"],
    # With no graphics card the processor makes every clip. SYNOFEX_X264_PRESET=superfast is about a third quicker
    # on a small server, for a slightly softer picture and larger files.
    "x264": ["yuv420p", "-c:v", "libx264", "-crf", "20" if _X264 in ("superfast", "ultrafast") else "18", "-preset", _X264],
}
_enc_ok: dict = {}       # encoder -> True/False once it has been tried


def encoder_order() -> list:
    names = ["nvenc", "qsv", "x264"] if ENCODER == "auto" else [ENCODER, "x264"]
    names = [n for n in dict.fromkeys(names) if n in _ENCODERS]
    return [n for n in names if _enc_ok.get(n) is not False] or ["x264"]


def last_encoder() -> str:
    """The encoder that is being used (the first one that has worked), for the status page."""
    return next((n for n in encoder_order() if _enc_ok.get(n)), "")


def place(value, default: int) -> int:
    """Where the person put the captions or the heading (pixels from the top of the 1080x1920 frame), kept on
    screen; the layout's own place when they did not move it."""
    try:
        return max(110, min(H - 110, int(round(float(value)))))
    except (TypeError, ValueError):
        return default


BRAND_DIR = Path(__file__).resolve().parent.parent / "web" / "brand"
WM_W, WM_EDGE = 300, 40          # the watermark: this wide on the 1080-wide clip, this far from the corner's edges
_vpx = []


def _alpha_video() -> bool:
    """Can this ffmpeg read a see-through WebM (the moving watermark)? Asked once."""
    if not _vpx:
        try:
            _vpx.append("libvpx-vp9" in run(["ffmpeg", "-hide_banner", "-decoders"], timeout=30))
        except Exception:  # noqa: BLE001
            _vpx.append(False)
    return _vpx[0]


def watermark(pos: str, still=False, opacity=92):
    """The logo in one corner of the clip: (ffmpeg input arguments, the filter that lays it on, taking {i} as its input
    number). The moving logo when this ffmpeg can read it, else the still one. `opacity`: how solid the logo is, 10 to
    100 percent. None when there is nothing to add."""
    if pos not in ("tl", "tr", "bl", "br"):
        return None
    moving, png = BRAND_DIR / "wm-loop.webm", BRAND_DIR / "wm.png"
    if not still and moving.is_file() and _alpha_video():
        args = ["-stream_loop", "-1", "-c:v", "libvpx-vp9", "-i", str(moving)]
    elif png.is_file():
        args = ["-loop", "1", "-framerate", str(config.OUT_FPS), "-i", str(png)]
    else:
        return None
    x = str(WM_EDGE) if pos[1] == "l" else f"W-w-{WM_EDGE}"
    y = str(WM_EDGE + 30) if pos[0] == "t" else f"H-h-{WM_EDGE + 30}"
    try:
        aa = min(100, max(10, int(opacity))) / 100
    except (TypeError, ValueError):
        aa = 0.92
    return args, (f"[{{i}}:v]fps={config.OUT_FPS},scale={WM_W}:-1:flags=lanczos,format=rgba,colorchannelmixer=aa={aa:.2f}[wm];"
                  f"[vb][wm]overlay={x}:{y}:shortest=1:format=auto[v]")


def add_outro(out_dir: Path, name: str, outro: str) -> float:
    """Play the account's outro after the finished clip <name>.mp4. Returns the seconds added, 0 if there is no such
    outro. The clip is written again in one pass (picture and sound joined), then put in place of the first one."""
    f = BRAND_DIR / f"outro-{outro}.mp4"
    if not outro or not re.fullmatch(r"[a-z0-9\-]{1,20}", outro) or not f.is_file():
        return 0.0
    work = workdir("po")
    try:
        shutil.copy(out_dir / f"{name}.mp4", work / "a.mp4")
        shutil.copy(f, work / "b.mp4")
        fmt = "aformat=sample_rates=48000:channel_layouts=stereo"
        fc = (f"[0:v]fps={config.OUT_FPS},setsar=1,format=yuv420p[v0];[1:v]fps={config.OUT_FPS},scale={W}:{H},setsar=1,format=yuv420p[v1];"
              f"[0:a]{fmt}[a0];[1:a]{fmt}[a1];[v0][a0][v1][a1]concat=n=2:v=1:a=1[v][a]")
        base = ["ffmpeg", "-y", "-v", "error", "-i", "a.mp4", "-i", "b.mp4", "-filter_complex", fc, "-map", "[v]", "-map", "[a]",
                "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-movflags", "+faststart", "-pix_fmt"]
        err = None
        for label in encoder_order():
            cmd, flags = heavy(base + _ENCODERS[label] + ["out.mp4"])
            p = processing.run(cmd, cwd=work, capture_output=True, text=True, encoding="utf-8", errors="replace",
                               creationflags=flags, timeout=1800)
            if p.returncode == 0:
                break
            err = p.stderr[-600:]
        else:
            raise RuntimeError(f"Adding the outro failed: {err}")
        secs = float(run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", "b.mp4"], cwd=work, timeout=60).strip() or 0)
        shutil.move(str(work / "out.mp4"), str(out_dir / f"{name}.mp4"))
        return round(secs, 2)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def render_clip(src: Path, out_dir: Path, name: str, clip: dict, words: list, src_w: int, src_h: int) -> dict:
    """Writes <name>.mp4, <name>.jpg and <name>.ass into out_dir. Returns file names, and for a clip that follows
    the speaker the camera path ("track"), which the editor's preview plays back."""
    out_dir.mkdir(parents=True, exist_ok=True)
    start, end = clip["start"], clip["end"]
    st = clip.get("_look") or STYLES.get(clip.get("style", "bounce"), STYLES["bounce"])
    size = clip.get("cap_size", 100)
    if size != 100:
        st = {**st, "size": max(20, round(st["size"] * size / 100))}
    saved = clip.get("_facecam") or {}                       # the studio's own webcam and game boxes, and its split
    pos = "bottom" if saved.get("pos") == "bottom" else "top"
    layout, fg_h, hook_y, cap_y = geometry(src_w, src_h, clip.get("layout", "blur"), saved.get("share") or 40, pos)
    track = split = found = None
    if layout == "split":
        from . import facecam
        boxes = facecam.choose(src, start, end, src_w, src_h, saved, clip.get("facecam"))
        if boxes:
            split = dict(facecam.pixels(boxes, src_w, src_h, W, fg_h, H - fg_h), pos=pos, sync=saved.get("sync") or 0)
            found = boxes if boxes["how"] == "found" else None    # kept on the clip, so a new version need not look again
        else:   # no steady webcam (gameplay only, the webcam moved or is off): never an empty box, the blurred fill
            layout, fg_h, hook_y, cap_y = geometry(src_w, src_h, clip.get("_fallback") or "blur")
    if layout == "face":
        from . import facetrack
        track = facetrack.plan(src, start, end, src_w, src_h, words)
        if not track:   # no steady face (a game, a screen, OpenCV missing): the whole frame on a blurred fill
            layout, fg_h, hook_y, cap_y = geometry(src_w, src_h, clip.get("_fallback") or "blur")
    if st.get("cap_pos") and layout != "split":              # the look has its own place for captions (split: the seam)
        cap_y = int(H * st["cap_pos"] / 100)
    hook_y, cap_y = place(clip.get("hook_y"), hook_y), place(clip.get("cap_y"), cap_y)
    from . import edl
    cut = edl.plan(src, start, end, words, clip.get("_edit"))        # pauses taken out, a little faster: studio/edl.py
    tl = edl.Timeline(cut["segments"], cut["speed"], cut.get("whole"))
    zoom, zplan = "", []
    if tl.plain:
        cw, jumps = [dict(w, s=w["s"] - start) for w in words if start - 0.05 <= w["s"] < end], []
    else:
        cw = tl.words([dict(w, s=w["s"] - start, e=w["e"] - start) for w in words if start - 0.05 <= w["s"] < end])
        jumps = [tl.at(seg[0] - start) for seg in cut["segments"][1:]]
    # Zooms are left out of the split: they would scale both parts and slide the seam under the captions.
    if clip.get("_zoom") and layout != "split":
        strong = {_key(h) for h in clip.get("highlight_words", []) if _key(h)}
        zplan = zoom_plan(cw, strong, jumps, tl.dur)
        zoom = zoom_filter(zplan)
    spots = None
    if clip.get("_sfx"):          # sound effects (studio/sfx.py): on the title, the zoom punches and the jump cuts
        from . import sfx
        spots = sfx.plan(tl.dur, bool((clip.get("hook") or "").strip()), zplan, jumps) or None
    from . import timing
    # The picture's own steps, drawn before the captions so the words stay crisp and readable on top: the "Vivid"
    # colour look first, then (after the zooms) a short flash on each jump cut. Both work on the finished, stacked
    # picture, so every layout, the Facecam split included, gets them the same way. Neither changes the length.
    pic = [timing.vivid_filter() if clip.get("_color") == "vivid" else "",
           timing.flash_filter(jumps, tl.dur, config.OUT_FPS) if clip.get("_transitions") else ""]
    tune = None
    if clip.get("_music"):        # background music (studio/music.py): only from the owner's library, never fetched here
        from . import music
        tune = music.pick(clip["_music"], clip.get("category") or "", name)
    if tl.plain:
        cut = None
        ass = build_ass(words, start, end, clip.get("hook", ""), clip.get("style", "bounce"),
                        clip.get("highlight_words", []), hook_y, cap_y, st, clip.get("_hook_fade", True))
    else:                                                    # the captions follow the finished clip's own clock
        moved = tl.words([dict(w, s=w["s"] - start, e=w["e"] - start) for w in words if start - 0.05 <= w["s"] < end])
        ass = build_ass(moved, 0.0, tl.dur, clip.get("hook", ""), clip.get("style", "bounce"),
                        clip.get("highlight_words", []), hook_y, cap_y, st, clip.get("_hook_fade", True))
    # The clip is made in a short work folder and moved into place afterwards. The caption step of ffmpeg cannot
    # open files whose full path is longer than 260 characters on Windows, which a data folder deep inside other
    # folders easily reaches. Inside the work folder every name is short and relative (a drive colon would also
    # break the filter syntax).
    bleep = None
    if (clip.get("_bleep") or {}).get("spans"):              # bad words: silenced with a short beep (studio/profanity.py)
        b = clip["_bleep"]
        spans = [(tl.at(s["start"] - start), tl.at(s["end"] - start)) for s in b["spans"]]
        spans = [(a, e) for a, e in spans if e - a >= 0.02]
        if spans:
            bleep = {"spans": spans, "sound": b.get("sound") or "beep", "dur": tl.dur}
    work = workdir("pk")
    brand = clip.get("_brand") or {}                         # the account's watermark corner and outro (studio/plans.py)
    wm = watermark(brand.get("watermark") or "", opacity=brand.get("opacity") or 92)
    left_out = []

    def attempt(*a, **k):                                    # music that cannot be laid on never costs the clip
        try:
            return _render_in(*a, **k)
        except RuntimeError as e:
            if not k.get("music"):
                raise
            print(f"Music left out of {name}: {str(e)[:300]}", flush=True)
            left_out.append("music")
            return _render_in(*a, **dict(k, music=None))
    more = {"music": tune, "pic": pic}
    try:
        enhance = bool(clip.get("_enhance"))
        try:
            try:
                out = attempt(work, src, out_dir, name, start, end, layout, fg_h, ass, track, cut, bleep, tl.dur, enhance, zoom,
                                 split, spots, wm, **more)
            except RuntimeError as e:
                if not wm:
                    raise
                # the moving logo could not be laid on (an ffmpeg that cannot read it after all): the still one instead
                print(f"Moving watermark left out of {name}, the still one is used: {str(e)[:200]}", flush=True)
                wm = watermark(brand.get("watermark") or "", still=True, opacity=brand.get("opacity") or 92)
                out = attempt(work, src, out_dir, name, start, end, layout, fg_h, ass, track, cut, bleep, tl.dur, enhance, zoom,
                                 split, spots, wm, **more)
        except RuntimeError as e:
            if not bleep and not enhance:
                raise
            # The clip still comes out: first without "enhance audio" (the beeps stay), and only then without the beeps.
            print(f"{'Audio enhance' if enhance else 'Beeps'} left out of {name}: {str(e)[:300]}", flush=True)
            try:
                out = attempt(work, src, out_dir, name, start, end, layout, fg_h, ass, track, cut,
                                 bleep if enhance else None, tl.dur, False, zoom, split, spots, wm, **more)
                bleep = bleep if enhance else None
            except RuntimeError as e2:
                if not (bleep and enhance):
                    raise
                print(f"Beeps left out of {name}: {str(e2)[:300]}", flush=True)
                out = attempt(work, src, out_dir, name, start, end, layout, fg_h, ass, track, cut, None, tl.dur,
                                 split=split, spots=spots, wm=wm, **more)
                bleep = None
        out["bleeps"] = len(bleep["spans"]) if bleep else 0
        out["track"] = {k: track[k] for k in ("keys", "people", "cuts")} if track else None
        if layout == "split":
            out["facecam"] = found
        out["length"] = round(tl.dur, 2)                     # how long the finished clip plays
        out["music"] = tune.stem.rsplit("-", 1)[0] if tune and "music" not in left_out else ""   # the mood heard, if any
        out["watermark"] = (brand.get("watermark") or "") if wm else ""
        if brand.get("outro"):
            try:
                added = add_outro(out_dir, name, brand["outro"])
            except Exception as e:  # noqa: BLE001 - the clip itself is fine: it goes out without the outro
                print(f"Outro left out of {name}: {str(e)[:300]}", flush=True)
                added = 0.0
            if added:
                out["outro"] = added
                out["length"] = round(tl.dur + added, 2)
        out["cut"] = {"segments": cut["segments"], "speed": cut["speed"], "saved": round(end - start - tl.dur, 2)} if cut else None
        return out
    finally:
        shutil.rmtree(work, ignore_errors=True)


def join(files: list, out_dir: Path, name: str) -> dict:
    """Several finished clips played back to back as one file (a highlight reel). Writes <name>.mp4 and <name>.jpg
    into out_dir. Every part was made by render_clip, so they all share one size and speed."""
    out_dir.mkdir(parents=True, exist_ok=True)
    work = workdir("pj")
    try:
        n = len(files)
        fc = "".join(f"[{i}:v][{i}:a]" for i in range(n)) + f"concat=n={n}:v=1:a=1[v][a]"
        base = ["ffmpeg", "-y", "-v", "error"]
        for f in files:
            base += ["-i", str(f)]
        base += ["-filter_complex", fc, "-map", "[v]", "-map", "[a]", "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
                 "-movflags", "+faststart", "-pix_fmt"]
        err = None
        for label in encoder_order():
            cmd, flags = heavy(base + _ENCODERS[label] + [f"{name}.mp4"])
            p = processing.run(cmd, cwd=work, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", creationflags=flags, timeout=1800)
            if p.returncode == 0:
                break
            err = p.stderr[-1200:]
        else:
            raise RuntimeError(f"Joining the reel failed: {err}")
        run(["ffmpeg", "-y", "-v", "error", "-ss", "1.20", "-i", f"{name}.mp4", "-frames:v", "1", "-q:v", "3", f"{name}.jpg"], cwd=work)
        for ext in ("mp4", "jpg"):
            shutil.move(str(work / f"{name}.{ext}"), str(out_dir / f"{name}.{ext}"))
        return {"file": f"{name}.mp4", "cover": f"{name}.jpg"}
    finally:
        shutil.rmtree(work, ignore_errors=True)


_TS_FORMATS = ("mpegts", "mpegtsraw")
_kind_cache: dict = {}


def _is_stream_recording(src: Path) -> bool:
    """True for a stream recording (MPEG-TS), whatever the file is called. Stream downloaders and screen recorders
    often save one under a .mp4 name (seen: a YouTube live recording named .mp4 whose clips had the picture 0.6 s
    behind the voice). One quick look at the container, kept per file."""
    if src.suffix.lower() in (".ts", ".m2ts", ".mts"):
        return True
    try:
        key = (str(src), src.stat().st_size, src.stat().st_mtime)
    except OSError:
        return False
    if key not in _kind_cache:
        try:
            fmt = run(["ffprobe", "-v", "error", "-show_entries", "format=format_name", "-of", "csv=p=0", str(src)], timeout=60)
            _kind_cache[key] = any(f in str(fmt).strip().split(",") for f in _TS_FORMATS)
        except Exception:  # noqa: BLE001 - unknown: used as it is, as before
            _kind_cache[key] = False
    return _kind_cache[key]


SEEK_PAD = 12.0          # seconds copied before a clip: more than the longest gap between keyframes in live streams


def _seekable(work: Path, src: Path, start: float = 0.0, end: float | None = None) -> tuple:
    """A stream recording (MPEG-TS) has no list of keyframes, so jumping to a clip's start lands between two of them:
    the sound starts at once but the picture only at the next keyframe, up to ~5 s later (seen live: picture starting
    0.3-4.8 s after the voice). The stretch around the clip is copied (no re-encode, about a second) into a file that
    lists its keyframes, which makes the jump exact. Returns (file to use, seconds to take off the clip's times).
    Anything else is used as it is: (src, 0)."""
    if not _is_stream_recording(src):
        return src, 0.0
    out = work / "src.mkv"
    lo = max(0.0, float(start) - SEEK_PAD)
    cmd = ["ffmpeg", "-y", "-v", "error"]
    if lo > 0:
        cmd += ["-ss", f"{lo:.3f}"]
    cmd += ["-i", str(src)]
    if end is not None:
        cmd += ["-t", f"{float(end) - lo + 2.0:.3f}"]
    try:
        run(cmd + ["-map", "0", "-c", "copy", "-ignore_unknown", str(out)])
        if out.is_file() and out.stat().st_size > 1000:
            return out, lo
    except Exception:  # noqa: BLE001 - render from the original rather than fail the clip
        pass
    return src, 0.0


def _render_in(work: Path, src: Path, out_dir: Path, name: str, start, end, layout, fg_h, ass: str, track=None, cut=None,
               bleep=None, length=None, enhance=False, zoom="", split=None, spots=None, wm=None, music=None, pic=None) -> dict:
    (work / f"{name}.ass").write_text(ass, encoding="utf-8")
    src, shift = _seekable(work, src, start, end)
    start, end = start - shift, end - shift            # the same moment, on the copied stretch's clock
    vin, vcut, acut = media_main_video(src), "", ""
    if cut:
        from . import edl
        vcut, acut = edl.filters(cut, config.OUT_FPS)
    if vcut and layout == "face" and track:      # the camera path is timed on the uncut clip: frame first, cut after
        fc = _filter(layout, fg_h, track, vin).replace("[v0];", "[vf];") + f"[vf]{vcut}[v0];"
    elif vcut:                                   # every other layout: cut first, so nothing is drawn only to be thrown away
        fc = f"[{vin}]fps={config.OUT_FPS},{vcut}[vc];" + _filter(layout, fg_h, track, "vc", split)
    else:
        fc = _filter(layout, fg_h, track, vin, split)
    color, flash = (list(pic or []) + ["", ""])[:2]
    now = "v0"
    # The picture steps in order: the colour look, the zooms (they move the picture only), the cut flashes. The
    # captions are drawn on top of all of them, steady and readable.
    for i, step in enumerate((color, zoom, flash)):
        if step:
            fc += f"[{now}]{step}[vp{i}];"
            now = f"vp{i}"
    fc += f"[{now}]ass={name}.ass:fontsdir={FONTS_REL}[{'vb' if wm else 'v'}]"
    wm_in = list(wm[0]) if wm else []            # the watermark is the last input, drawn over the captions

    def marked(n_inputs):                        # the picture filters, with the watermark laid on as input number n
        return fc + (";" + wm[1].format(i=n_inputs) if wm else "")
    # The sound, in order: the cuts, "enhance audio" when asked for, loudness, then a few milliseconds of fade at each
    # end so a cut in the middle of a sound wave is not heard as a click (all the numbers: studio/timing.py).
    from . import timing
    fades = timing.edge_fades(length if length else end - start)
    level = ",".join(x for x in (acut, timing.voice_chain() if enhance else "", timing.loudness(), fades) if x)
    # After the loudness, in this order, each step taking the sound the one before it made:
    #  1. the bad words are silenced and beeped (after levelling, so the rest of the sound comes out exactly as it would
    #     without them, and the beep has the same level in every clip),
    #  2. the sound effects go over the beeped sound, so a beep never hides one,
    #  3. the music bed goes under everything, ducked by the voice (studio/music.py).
    # None of them changes the voice's own level or channel layout.
    stages = []
    if bleep or spots or music:
        from . import profanity
        ch = profanity.channel_count(src)
        if bleep:
            stages.append(lambda a, b, i: profanity.audio_graph(bleep["spans"], bleep["dur"], bleep["sound"], a, b, work, i, channels=ch))
        if spots:
            from . import sfx
            stages.append(lambda a, b, i: sfx.graph(spots, a, b, i, ch))
        if music:
            from . import music as bed
            stages.append(lambda a, b, i: bed.graph(music, a, b, i, ch, length if length else end - start))
    if stages:
        graph, extra, now = [], [], "al"
        for k, stage in enumerate(stages):
            nxt = "a" if k == len(stages) - 1 else f"as{k}"
            g, x = stage(now, nxt, 1 + extra.count("-i"))
            graph.append(g)
            extra += x
            now = nxt
        base = ["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.2f}", "-t", f"{end - start:.2f}", "-i", str(src), *extra, *wm_in,
                "-filter_complex", marked(1 + extra.count("-i")) + f";[0:a:0]{level},aresample=48000[al];" + ";".join(graph),
                "-map", "[v]", "-map", "[a]"]
    else:
        base = ["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.2f}", "-t", f"{end - start:.2f}", "-i", str(src), *wm_in,
                "-filter_complex", marked(1), "-map", "[v]", "-map", "0:a:0", "-af", level]
    # -shortest: when the picture ends first (a live clip reaching past what was recorded so far), the clip ends with
    # it, instead of the last frame freezing while the voice goes on (seen live: up to 2.4 s of sound past the picture)
    base += ["-shortest", "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-movflags", "+faststart", "-pix_fmt"]
    err, failed = None, []
    for label in encoder_order():
        cmd, flags = heavy(base + _ENCODERS[label] + [f"{name}.mp4"])
        p = processing.run(cmd, cwd=work, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", creationflags=flags, timeout=1800)
        if p.returncode == 0:
            _enc_ok[label] = True
            for f in failed:             # the same clip worked with another encoder, so the card one is the problem:
                _enc_ok[f] = False       # never try it again (a broken clip would have failed on every encoder)
            break
        err = p.stderr[-1200:]
        failed.append(label)
    else:
        raise RuntimeError(f"Render failed: {err}")
    cover_t = min(1.2, (end - start) / 2)
    run(["ffmpeg", "-y", "-v", "error", "-ss", f"{cover_t:.2f}", "-i", f"{name}.mp4", "-frames:v", "1",
         "-q:v", "3", f"{name}.jpg"], cwd=work)
    for ext in ("mp4", "jpg", "ass"):
        shutil.move(str(work / f"{name}.{ext}"), str(out_dir / f"{name}.{ext}"))
    return {"file": f"{name}.mp4", "cover": f"{name}.jpg", "layout": layout}
