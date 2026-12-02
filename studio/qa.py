"""The quality check on every finished clip, before it may be posted by itself.

It looks the finished file over with ffprobe and one cheap ffmpeg pass, and answers in plain words what is wrong:
  - the file: H.264 picture and AAC sound, the planned size and frame rate, the planned length, and it plays to the end;
  - picture and voice start and end together;
  - loudness about -14 LUFS, and no instant louder than -1 dBTP;
  - no long black or frozen stretch;
  - the clip does not end in the middle of a word (when the word timings are known).

The ffmpeg pass decodes the picture once (that is also the "does it play to the end" check) but shrinks it to a
tiny 5-frames-a-second copy before looking at it, and measures the sound on the sound alone. Nothing is encoded.

`gate` adds what happens next: a clip that is too quiet or too loud has its sound levelled (the picture is copied
untouched); a clip whose file is wrong is made again once; a clip that still fails is "held back" from auto-posting
with the reason. Anything that goes wrong inside the check itself only means "not checked": it is logged and the
clip goes on as before. The limits are named in studio/timing.py."""
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from . import config, timing

ON = (config.env("SYNOFEX_QA", "1") or "1").strip().lower() not in ("0", "off", "no", "false")

# What can help a clip that failed: making it again (the file came out wrong) or levelling its sound.
# Everything else (silent, black, frozen, ends mid-word) comes from the video itself or where the clip was cut,
# so making it again the same way would not change it.
REMAKE = {"missing", "damaged", "codec", "codec_audio", "no_video", "no_audio", "size", "fps", "length", "sync"}
LEVEL = {"quiet", "loud", "peak"}

# The picture is decoded without its smoothing step (deblocking): a tiny 108-pixel copy looks the same either way,
# and it is a large part of what decoding costs. Every frame is still decoded, so a damaged one is still found.
FAST_DECODE = ["-skip_loop_filter", "all"]


def _flags():
    from .media import NO_WINDOW
    return NO_WINDOW


def _probe(path: Path) -> dict:
    p = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, creationflags=_flags())
    if p.returncode != 0:
        return {}
    try:
        return json.loads(p.stdout or "{}")
    except ValueError:
        return {}


def _num(x, default=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _rate(r) -> float:
    """'30/1' or '30000/1001' as a number."""
    try:
        a, _, b = str(r).partition("/")
        return float(a) / float(b or 1)
    except (ValueError, ZeroDivisionError):
        return 0.0


def _scan(path: Path, has_video: bool, has_audio: bool) -> dict:
    """One ffmpeg pass: black and frozen stretches on a tiny copy of the picture, loudness and true peak on the sound,
    and whether the file decodes to the end (-xerror stops at the first damaged frame)."""
    parts, maps = [], []
    if has_video:
        parts.append(f"[0:v:0]fps={timing.QA_SCAN_FPS},scale={timing.QA_SCAN_WIDTH}:-2,"
                     f"blackdetect=d={timing.QA_BLACK_MIN}:pix_th={timing.QA_BLACK_PIXEL}:pic_th={timing.QA_BLACK_SHARE},"
                     f"freezedetect=n={timing.QA_FREEZE_NOISE_DB}dB:d={timing.QA_FREEZE_MIN}[v]")
        maps += ["-map", "[v]"]
    if has_audio:
        parts.append("[0:a:0]ebur128=peak=true:framelog=verbose[a]")
        maps += ["-map", "[a]"]
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-benchmark", "-v", "info", "-xerror", *FAST_DECODE, "-i", str(path),
           "-filter_complex", ";".join(parts), *maps, "-f", "null", "-"]
    from .media import heavy
    cmd, flags = heavy(cmd)
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timing.QA_TIMEOUT, creationflags=flags)
    log = p.stderr or ""
    out = {"ok": p.returncode == 0, "error": log[-300:] if p.returncode else "", "black": [], "freeze": [], "cpu": 0.0}
    for m in re.finditer(r"black_start:\s*([\d.]+)\s+black_end:\s*([\d.]+)\s+black_duration:\s*([\d.]+)", log):
        out["black"].append((float(m.group(1)), float(m.group(3))))
    starts = [float(x) for x in re.findall(r"freeze_start:\s*([\d.]+)", log)]
    durs = [float(x) for x in re.findall(r"freeze_duration:\s*([\d.]+)", log)]
    for i, s in enumerate(starts):
        out["freeze"].append((s, durs[i] if i < len(durs) else None))      # None: frozen to the very end
    summary = log[log.rfind("Summary:"):] if "Summary:" in log else ""
    if summary:
        # a silent clip reads "-inf": kept as a very low number instead, because -inf can't be sent to the page
        # (it broke the whole video list as JSON)
        g = lambda pat: (lambda m: max(float(m.group(1)), -120.0) if m else None)(re.search(pat, summary))  # noqa: E731
        out["lufs"] = g(r"I:\s*(-?[\d.]+|-inf)\s*LUFS")
        out["thresh"] = g(r"I:\s*-?[\d.]+\s*LUFS\s*Threshold:\s*(-?[\d.]+)")      # the integrated one comes first
        out["lra"] = g(r"LRA:\s*(-?[\d.]+)\s*LU")
        out["peak"] = g(r"Peak:\s*(-?[\d.]+|-inf)\s*dBFS")
    for m in re.finditer(r"bench:\s*utime=([\d.]+)s\s+stime=([\d.]+)s", log):
        out["cpu"] = float(m.group(1)) + float(m.group(2))
    return out


def _problem(code: str, text: str) -> dict:
    return {"code": code, "text": text}


def _clock(t: float) -> str:
    return f"{t:.1f} s"


def _mid_word(words, end) -> dict | None:
    """The word the clip's end cuts into, if more than QA_MIDWORD_LEFT of it is left unsaid."""
    for w in words or ():
        try:
            s, e = float(w["s"]), float(w["e"])
        except (KeyError, TypeError, ValueError):
            continue
        if s < end - 0.02 and e - end > timing.QA_MIDWORD_LEFT:
            return w
    return None


def plan_for(out: dict, words=None, start: float = 0.0, end: float | None = None) -> dict:
    """What a clip from render.render_clip should be: the frame size and speed every clip is made at, the length
    the renderer worked out, and (when given) the words and where the clip ends on the video's clock, in seconds."""
    seg = ((out.get("cut") or {}).get("segments") or [])
    if end is not None and seg:
        end = start + float(seg[-1][1])               # pauses taken out: the clip ends where its last piece ends
    return {"w": config.OUT_W, "h": config.OUT_H, "fps": config.OUT_FPS, "length": out.get("length"),
            "words": words, "end": end}


def check(path, plan: dict) -> dict:
    """Looks one finished clip over. Returns {"checked", "ok", "problems": [plain sentences], "found": [{code, text}],
    "measured": {...}, "secs", "cpu"}. Raises only if something unexpected breaks (gate catches that)."""
    t0 = time.time()
    path = Path(path)
    found, measured = [], {}
    res = {"checked": True, "found": found, "measured": measured}

    def done():
        res["ok"] = not found
        res["problems"] = [p["text"] for p in found]
        res["secs"] = round(time.time() - t0, 3)
        return res

    if not path.is_file() or path.stat().st_size < 100:
        found.append(_problem("missing", "the clip file is missing"))
        return done()
    info = _probe(path)
    streams = info.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not info or not streams:
        found.append(_problem("damaged", "the clip file is damaged and cannot be read"))
        return done()
    if not v:
        found.append(_problem("no_video", "the clip has no picture"))
    if not a:
        found.append(_problem("no_audio", "the clip has no sound track"))
    length = _num((info.get("format") or {}).get("duration"))
    measured["length"] = round(length, 3)
    want = plan.get("length")
    if want:
        if length < want - timing.QA_LENGTH_SLACK:
            found.append(_problem("length", f"the clip is shorter than planned ({_clock(length)} instead of {_clock(want)})"))
        elif length > want + timing.QA_LENGTH_SLACK:
            found.append(_problem("length", f"the clip is longer than planned ({_clock(length)} instead of {_clock(want)})"))
    if v:
        if v.get("codec_name") != "h264":
            found.append(_problem("codec", f"the picture is not in the H.264 format (it is {v.get('codec_name')})"))
        w, h = int(v.get("width") or 0), int(v.get("height") or 0)
        measured["size"] = f"{w}x{h}"
        if plan.get("w") and plan.get("h") and (w, h) != (plan["w"], plan["h"]):
            found.append(_problem("size", f"the picture is {w}x{h}, not {plan['w']}x{plan['h']}"))
        fps = _rate(v.get("r_frame_rate")) or _rate(v.get("avg_frame_rate"))
        measured["fps"] = round(fps, 3)
        if plan.get("fps") and abs(fps - plan["fps"]) > timing.QA_FPS_SLACK:
            found.append(_problem("fps", f"the picture plays at {fps:g} frames a second, not {plan['fps']}"))
    if a and a.get("codec_name") != "aac":
        found.append(_problem("codec_audio", f"the sound is not in the AAC format (it is {a.get('codec_name')})"))
    if v and a:
        vs, as_ = _num(v.get("start_time")), _num(a.get("start_time"))
        ve, ae = vs + _num(v.get("duration"), length), as_ + _num(a.get("duration"), length)
        measured["sync_start"], measured["sync_end"] = round(as_ - vs, 3), round(ae - ve, 3)
        if abs(as_ - vs) <= timing.QA_AV_SYNC and abs(ae - ve) <= timing.QA_AV_SYNC and ve > as_:
            measured["sound_length"] = ve - as_
        gap = max(abs(as_ - vs), abs(ae - ve))
        if gap > timing.QA_AV_SYNC:
            which = "start" if abs(as_ - vs) >= abs(ae - ve) else "end"
            found.append(_problem("sync", f"picture and voice do not {which} together ({round(gap * 1000)} ms apart)"))

    scan = _scan(path, bool(v), bool(a))
    res["cpu"] = round(scan["cpu"], 3)
    if not scan["ok"]:
        found.append(_problem("damaged", "the clip file is damaged: it does not play to the end"))
        return done()
    for s, d in scan["black"]:
        if d >= timing.QA_BLACK_MIN:
            found.append(_problem("black", f"the picture goes black for {_clock(d)} (from {_clock(s)})"))
            break
    for s, d in scan["freeze"]:
        d = d if d is not None else max(0.0, length - s)
        if d >= timing.QA_FREEZE_MIN:
            found.append(_problem("frozen", f"the picture is frozen for {_clock(d)} (from {_clock(s)})"))
            break
    if a:
        lufs, peak = scan.get("lufs"), scan.get("peak")
        measured.update(lufs=lufs, peak=peak, thresh=scan.get("thresh"), lra=scan.get("lra"))
        target = timing.LOUD_TARGET_LUFS
        if lufs is None or lufs <= timing.QA_SILENT_LUFS:
            found.append(_problem("silent", "there is no sound"))
        else:
            if lufs < target - timing.QA_LOUD_SLACK_LU:
                found.append(_problem("quiet", f"the sound is too quiet ({lufs:g} LUFS; about {target:g} is right)"))
            elif lufs > target + timing.QA_LOUD_SLACK_LU:
                found.append(_problem("loud", f"the sound is too loud ({lufs:g} LUFS; about {target:g} is right)"))
            if peak is not None and peak > timing.QA_TRUE_PEAK_MAX_DB:
                found.append(_problem("peak", f"the loudest moments may crackle (peak {peak:g} dB, the most is "
                                              f"{timing.QA_TRUE_PEAK_MAX_DB:g})"))
    if plan.get("words") and plan.get("end") is not None:
        w = _mid_word(plan["words"], float(plan["end"]))
        if w:
            found.append(_problem("midword", f"the clip ends in the middle of a word (\"{str(w.get('w', '')).strip()[:30]}\")"))
    return done()


def fixable(found: list) -> str | None:
    """'remake' when making the clip again can help, 'level' when levelling its sound can, None when neither can."""
    codes = {p["code"] for p in found}
    if codes & REMAKE:
        return "remake"
    if codes & LEVEL:
        return "level"
    return None


def fix_loudness(path, measured: dict) -> bool:
    """Brings the sound to the target loudness and under the peak limit, with the picture copied untouched.
    Uses the measurement already taken (the second pass of a two-pass loudnorm), so it costs one sound encode."""
    path = Path(path)
    lufs, peak = measured.get("lufs"), measured.get("peak")
    if lufs is None or peak is None:
        return False
    norm = (f"loudnorm=I={timing.LOUD_TARGET_LUFS:g}:TP={timing.LOUD_TRUE_PEAK_DB - 0.5:g}:LRA={timing.LOUD_RANGE:g}:"
            f"measured_I={lufs:g}:measured_TP={peak:g}:measured_LRA={measured.get('lra') or 0:g}:"
            f"measured_thresh={measured.get('thresh') if measured.get('thresh') is not None else lufs - 10:g}:linear=true")
    audio_filter = norm + ",aresample=48000"
    if length := measured.get("sound_length"):
        # Loudness filtering can shave off the last audio frames. Keep the already-aligned audio at the picture's end.
        audio_filter += f",apad=whole_dur={length:.6f},atrim=duration={length:.6f}"
    tmp = path.with_name(path.stem + ".lvl.mp4")
    from .media import heavy
    cmd, flags = heavy(["ffmpeg", "-y", "-v", "error", "-i", str(path), "-map", "0:v:0", "-map", "0:a:0", "-c:v", "copy",
                        "-af", audio_filter, "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
                        "-movflags", "+faststart", str(tmp)])
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timing.QA_TIMEOUT, creationflags=flags)
    if p.returncode != 0 or not tmp.is_file() or tmp.stat().st_size < 1000:
        tmp.unlink(missing_ok=True)
        print(f"QA: levelling the sound of {path.name} did not work: {(p.stderr or '')[-200:]}", flush=True)
        return False
    os.replace(tmp, path)
    return True


def not_checked(why: str) -> dict:
    return {"checked": False, "ok": None, "problems": [], "found": [], "measured": {}, "held": None, "fixed": [],
            "error": why[:300], "t": time.time()}


def gate(path, plan: dict, remake=None) -> dict:
    """Checks a finished clip and tries to put right what it can: levels the sound, or makes the clip again once
    through `remake()` (which writes the new file at the same path). Never raises. The answer is what is saved on
    the clip as clip["qa"]: {"checked", "ok", "problems", "held" (the reason it is not posted by itself, or None),
    "fixed" (what was done), "measured", "t", "secs", "cpu"}."""
    t0, cpu = time.time(), 0.0
    if not ON:
        return not_checked("The quality check is switched off (SYNOFEX_QA=0).")
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        return not_checked("ffmpeg is not installed here.")
    fixed = []
    try:
        r = check(path, plan)
        cpu += r.get("cpu", 0.0)
        how = fixable(r["found"]) if not r["ok"] else None
        if how == "remake" and remake is not None:
            fixed.append("remake")
            try:
                remake()
            except Exception as e:  # noqa: BLE001 - the clip made the first time is still there
                print(f"QA: making {Path(path).name} again did not work: {str(e)[:200]}", flush=True)
            r = check(path, plan)
            cpu += r.get("cpu", 0.0)
            how = fixable(r["found"]) if not r["ok"] else None
        if how == "level" and not ({p["code"] for p in r["found"]} & REMAKE):
            if fix_loudness(path, r["measured"]):
                fixed.append("level")
                r = check(path, plan)
                cpu += r.get("cpu", 0.0)
    except Exception as e:  # noqa: BLE001 - a broken check never stops a clip: it is simply "not checked"
        print(f"QA: {Path(str(path)).name} not checked: {type(e).__name__}: {str(e)[:200]}", flush=True)
        return not_checked(f"{type(e).__name__}: {e}")
    r.update(fixed=fixed, t=time.time(), secs=round(time.time() - t0, 3), cpu=round(cpu, 3),
             held=("Held back: " + r["problems"][0] + (f" (and {len(r['problems']) - 1} more)" if len(r["problems"]) > 1 else ""))
             if not r["ok"] else None)
    return r


def summary(r: dict) -> dict:
    """What is kept on the clip: the result without the bulky parts."""
    keep = ("checked", "ok", "problems", "held", "fixed", "t", "secs", "cpu", "error")
    out = {k: r.get(k) for k in keep if k in r}
    out["codes"] = [p["code"] for p in r.get("found") or ()]
    m = r.get("measured") or {}
    out["measured"] = {k: m[k] for k in ("length", "lufs", "peak", "sync_start", "sync_end") if m.get(k) is not None}
    return out


def held_reason(clip: dict) -> str | None:
    """Why this clip is not posted by itself, in plain words; None when it may be (passed, or not checked)."""
    q = (clip or {}).get("qa") or {}
    if q.get("checked") and q.get("ok") is False:
        return q.get("held") or ("Held back: " + "; ".join(q.get("problems") or ["it did not pass the quality check"]))
    return None
