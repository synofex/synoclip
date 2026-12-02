"""Caption looks: the ready-made ones (studio/render.py) and the ones each person designs for themselves.

A look says how captions are drawn: the font and its size, how many words show at once, the colours, the
outline, and what happens to the word being said (it changes colour, sits on a coloured tile, or glows). A
person's own looks live in their own folder (looks.json) and work everywhere a ready-made look does: when
starting a video, in a studio's settings and in the clip editor.

The page speaks in ordinary web colours (#RRGGBB); the caption renderer wants them the other way round
(BBGGRR). This module is the only place that converts between the two."""
import json
import os
import re
import threading

from . import atomic, config, ctx, render

LIMIT = 30                     # own looks per person
EFFECTS = ("color", "box", "glow")
RANGES = {"size": (60, 180), "per": (1, 6), "outline": (0, 12), "shadow": (0, 10), "pop": (100, 120), "cap_pos": (25, 90),
          "spacing": (0, 14), "plate_opacity": (20, 100)}
_lock = threading.Lock()


def _web(c: str) -> str:
    c = (c or "000000").upper()
    return "#" + c[4:6] + c[2:4] + c[0:2]


def _ass(c, name: str) -> str:
    c = str(c or "").strip().lstrip("#").upper()
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    if not re.fullmatch(r"[0-9A-F]{6}", c):
        raise ValueError(f"The {name} is not a colour.")
    return c[4:6] + c[2:4] + c[0:2]


def describe(st: dict) -> dict:
    """A renderer style in the page's words."""
    effect = "box" if st.get("box") else "glow" if st.get("glow") else "color"
    return {"font": st["font"], "size": st["size"], "upper": bool(st["upper"]), "per": st["per"],
            "text": _web(st["base"]), "spoken": _web(st["active"]), "keyword": _web(st["strong"]),
            "outline": st["outline"], "outline_color": _web(st.get("outline_color", "000000")),
            "shadow": st.get("shadow", 0), "pop": st["pop"], "effect": effect,
            "effect_color": _web(st.get("box") or st.get("glow") or "FF6314"), "box_pad": st.get("box_pad", 12),
            "hook_box": _web(st.get("hook_box") or render.HOOK["box"]), "hook_text": _web(st.get("hook_ink") or render.HOOK["ink"]),
            "cap_pos": st.get("cap_pos"), "spacing": st.get("spacing", 0), "plate": _web(st["plate"]) if st.get("plate") else None,
            "plate_opacity": round((255 - int(st.get("plate_alpha", "40"), 16)) / 255 * 100),
            # the premium looks' extras (studio/render.py PREMIUM), so the picker can draw them truthfully
            "halo": st.get("halo", 0), "halo_bord": st.get("halo_bord", 6),
            "halo_opacity": round((255 - int(st.get("halo_alpha", "50"), 16)) / 255 * 100),
            "motion": st.get("motion", "pop"), "reveal": st.get("reveal", "all"),
            "tile": _web(st["tile"]) if st.get("tile") else None, "tile_round": st.get("tile_round", 100),
            "chars": st.get("chars", 16), "plate_r": st.get("plate_r", 22),
            "group": st.get("group", "Mine"), "blurb": st.get("blurb", ""), "recommended": bool(st.get("recommended"))}


def _num(d: dict, k: str, default):
    lo, hi = RANGES[k]
    try:
        return max(lo, min(hi, int(round(float(d.get(k, default))))))
    except (TypeError, ValueError):
        return default


def to_style(d: dict) -> dict:
    """What the page sent, checked, as a renderer style. Raises ValueError in plain words."""
    if not isinstance(d, dict):
        raise ValueError("That look isn't valid.")
    font = str(d.get("font") or "")
    if font not in render.FONT_FILES:
        raise ValueError("Choose one of the fonts in the list.")
    effect = d.get("effect") if d.get("effect") in EFFECTS else "color"
    st = {"font": font, "size": _num(d, "size", 120), "upper": bool(d.get("upper", True)), "per": _num(d, "per", 3),
          "base": _ass(d.get("text", "#FFFFFF"), "text colour"), "active": _ass(d.get("spoken", "#FFF000"), "spoken word colour"),
          "strong": _ass(d.get("keyword", d.get("text", "#FFFFFF")), "keyword colour"),
          "outline": _num(d, "outline", 6), "outline_color": _ass(d.get("outline_color", "#000000"), "outline colour"),
          "pop": _num(d, "pop", 110), "hook_box": _ass(d.get("hook_box", "#FFFFFF"), "heading box colour"),
          "hook_ink": _ass(d.get("hook_text", "#0E1014"), "heading text colour")}
    if _num(d, "shadow", 0):
        st["shadow"] = _num(d, "shadow", 0)
    if effect == "box":
        st.update(box=_ass(d.get("effect_color", "#FF6314"), "tile colour"), box_pad=12)
    elif effect == "glow":
        st["glow"] = _ass(d.get("effect_color", "#FF6314"), "glow colour")
    if d.get("cap_pos") not in (None, ""):
        st["cap_pos"] = _num(d, "cap_pos", 72)
    if _num(d, "spacing", 0):
        st["spacing"] = _num(d, "spacing", 0)
    if d.get("plate"):                                   # a bar behind the whole caption line
        st["plate"] = _ass(d["plate"], "bar colour")
        st["plate_alpha"] = f"{round(255 * (1 - _num(d, 'plate_opacity', 75) / 100)):02X}"
    return st


# ---------------------------------------------------------------- a person's own looks
def _file(uid: str):
    return config.user_dir(uid) / "looks.json"


def _read(uid: str) -> list:
    try:
        data = json.loads(_file(uid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [x for x in data if isinstance(x, dict) and x.get("id") and isinstance(x.get("style"), dict)] if isinstance(data, list) else []


def _write(uid: str, rows: list):
    f = _file(uid)
    f.parent.mkdir(parents=True, exist_ok=True)
    atomic.write_json(f, rows)


def _name(d: dict) -> str:
    name = re.sub(r"[\x00-\x1f\x7f<>]+", " ", str(d.get("name") or "")).strip()[:40]
    if not name:
        raise ValueError("Give the look a name.")
    return name


def _out(row: dict) -> dict:
    return {"id": row["id"], "name": row["name"], "mine": True, **describe(row["style"])}


def mine(uid: str = None) -> list:
    uid = uid or ctx.uid_or_none()
    return [_out(r) for r in _read(uid)] if uid else []


def save(data: dict, look_id: str = None, uid: str = None) -> dict:
    """Make a new look, or change one of your own."""
    uid = uid or ctx.uid()
    name, st = _name(data), to_style(data)
    with _lock:
        rows = _read(uid)
        if look_id:
            row = next((r for r in rows if r["id"] == look_id), None)
            if not row:
                raise KeyError(look_id)
            row.update(name=name, style=st)
        else:
            if len(rows) >= LIMIT:
                raise ValueError(f"You can keep up to {LIMIT} looks of your own. Delete one first.")
            row = {"id": "my_" + os.urandom(5).hex(), "name": name, "style": st}
            rows.append(row)
        _write(uid, rows)
    ctx.bump(uid)
    return _out(row)


def delete(look_id: str, uid: str = None) -> bool:
    uid = uid or ctx.uid()
    with _lock:
        rows = _read(uid)
        keep = [r for r in rows if r["id"] != look_id]
        if len(keep) == len(rows):
            return False
        _write(uid, keep)
    ctx.bump(uid)
    return True


# ---------------------------------------------------------------- used by the rest of the app
def style(look_id: str, uid: str = None) -> dict:
    """The renderer style for a look: a ready-made one, one of this person's own, or Bounce when it is gone."""
    if look_id in render.STYLES:
        return render.STYLES[look_id]
    uid = uid or ctx.uid_or_none()
    if uid and str(look_id or "").startswith("my_"):
        from . import plans
        if not plans.has(uid, "looks"):        # the plan lost "Custom caption looks": a ready-made look instead
            return render.STYLES["bounce"]
        row = next((r for r in _read(uid) if r["id"] == look_id), None)
        if row:
            return row["style"]
    return render.STYLES["bounce"]


def known(look_id, uid: str = None) -> bool:
    if look_id in render.STYLES:
        return True
    uid = uid or ctx.uid_or_none()
    return bool(uid and str(look_id or "").startswith("my_") and any(r["id"] == look_id for r in _read(uid)))


def labels(uid: str = None) -> dict:
    """Every look this person can choose, id -> name: the ready-made ones first, then their own."""
    uid = uid or ctx.uid_or_none()
    out = {k: v["label"] for k, v in render.STYLES.items()}
    if uid:
        out.update({r["id"]: r["name"] for r in _read(uid)})
    return out


def catalog(uid: str = None) -> dict:
    """Everything the editor needs to draw captions itself: every look in the page's words, and how big each font
    really draws (the renderer's sizes are line heights, not letter heights)."""
    fonts = []
    for name in render.FONT_FILES:
        f = render._Font.get(name)
        fonts.append({"name": name, "file": render.FONT_FILES[name], "em": round(f.upm / (f.asc + f.desc), 4),
                      "cap_shift": round(((f.asc - f.desc) / 2 - f.cap / 2) / (f.asc + f.desc), 4)})
    return {"ready": [{"id": k, "name": v["label"], "mine": False, **describe(v)} for k, v in render.STYLES.items()],
            "default": render.DEFAULT_LOOK, "groups": ["Clean", "Bold", "Boxed", "Elegant", "Playful", "Classic"],
            "mine": mine(uid), "fonts": fonts, "limit": LIMIT, "ranges": RANGES,
            "hook": {"font": render.HOOK["font"], "size": render.HOOK["size"], "max_w": render.HOOK["max_w"],
                     "pad_x": render.HOOK["pad_x"], "pad_y": render.HOOK["pad_y"], "radius": render.HOOK["radius"]},
            "frame": {"w": render.W, "h": render.H, "cap_max_w": render.CAP_MAX_W}}
