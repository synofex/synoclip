"""Publication choices for uploaded videos and livestream clips."""
import hashlib
import math
import os
import subprocess
import tempfile
import time
from pathlib import Path

from . import media

MAX_RANGES = 12
OPTIONS = ("licensed", "mute", "ranges", "cut")
AUDIO_RATE = 48000
EDGE_PAD = 0.06  # Allow for the AAC encoder window at each cut.


class Refused(ValueError):
    pass


def required(job):
    return (job.get("kind") == "live" or (job.get("source") or {}).get("type") == "live"
            or (job.get("kind") == "post" and not job.get("post_type")))


def reviewed(clip):
    review = clip.get("live_rights") or {}
    return (clip.get("status") == "done" and review.get("version") == clip.get("version", 0)
            and review.get("audio") in OPTIONS and bool(review.get("sha256")))


REVIEW_REQUIRED = "Review the footage and audio rights before publishing this video."


def digest(path):
    result = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def _read_ranges(ranges, duration):
    """Read clip-relative cutIn and cutOut boundaries, following Eyeline's source interval format."""
    if not isinstance(ranges, list) or not 1 <= len(ranges) <= MAX_RANGES:
        raise Refused(f"Mark one to {MAX_RANGES} sections to remove.")
    for entry in ranges:
        if not isinstance(entry, dict):
            raise Refused("Each audio section needs a valid start and end.")
        start, end = entry.get("cutIn"), entry.get("cutOut")
        if not (type(start) in (int, float) and type(end) in (int, float)
                and 0 <= start < end <= math.ceil(duration * 100) / 100):
            raise Refused("Each audio section must start before it ends and fit within the saved clip.")
    merged = []
    for entry in sorted(ranges, key=lambda row: row["cutIn"]):
        start, end = entry["cutIn"], entry["cutOut"]
        if merged and start <= merged[-1]["cutOut"]:
            merged[-1]["cutOut"] = max(end, merged[-1]["cutOut"])
        else:
            merged.append({"cutIn": start, "cutOut": end})
    return merged


def _keep_ranges(ranges, duration):
    kept = []
    resume = 0
    for section in ranges:
        boundary = max(0, section["cutIn"] - EDGE_PAD)
        if boundary - resume >= 0.1:
            kept.append((resume, boundary))
        resume = min(duration, section["cutOut"] + EDGE_PAD)
    if duration - resume >= 0.1:
        kept.append((resume, duration))
    if sum(end - start for start, end in kept) < 1:
        raise Refused("Keep at least one second of video outside the marked sections.")
    return kept


def _cut_args(picture, audio_tracks, kept):
    """Cut each track at the same boundaries, then join the retained passages."""
    filters = []
    segments = []
    for i, (start, end) in enumerate(kept):
        span = f"start={start:.4f}:end={end:.4f}"
        video = f"v{i}"
        filters.append(f"[{picture}]trim={span},setpts=PTS-STARTPTS[{video}]")
        segments.append(f"[{video}]")
        for track in range(audio_tracks):
            audio = f"a{i}_{track}"
            filters.append(f"[0:a:{track}]aresample={AUDIO_RATE}:async=1:first_pts=0,apad,"
                           f"atrim={span},asetpts=PTS-STARTPTS[{audio}]")
            segments.append(f"[{audio}]")
    outputs = ["[picture]", *(f"[sound{j}]" for j in range(audio_tracks))]
    filters.append("".join(segments) + f"concat=n={len(kept)}:v=1:a={audio_tracks}" + "".join(outputs))
    maps = [arg for label in outputs for arg in ("-map", label)]
    return ["-filter_complex", ";".join(filters), *maps, "-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]


def confirm(job, clip, body):
    audio = body.get("audio")
    if body.get("footage") is not True or audio not in OPTIONS:
        raise Refused("Confirm permission for the footage and choose how to handle sections you cannot publish.")
    if clip.get("status") != "done" or body.get("version") != clip.get("version", 0):
        raise Refused("Review the finished version before confirming publication.")
    path = Path(job["dir"]) / "clips" / clip["file"]
    try:
        signature = digest(path)
        if audio in ("ranges", "cut"):
            duration = media.probe(path, need_audio=False)["duration"]
    except (OSError, RuntimeError, ValueError) as exc:
        raise Refused("The finished video could not be read.") from exc
    review = {"version": body["version"], "sha256": signature, "audio": audio, "at": time.time()}
    if audio in ("ranges", "cut"):
        review["ranges"] = _read_ranges(body.get("ranges"), duration)
        if audio == "cut":
            _keep_ranges(review["ranges"], duration)
    clip["live_rights"] = review
    return review


def prepare(clip, path, signature):
    """Match the reviewed clip and remove the marked content from its upload copy."""
    review = clip.get("live_rights") or {}
    if not reviewed(clip) or review.get("sha256") != signature:
        raise Refused(REVIEW_REQUIRED)
    if review["audio"] == "licensed":
        return False
    info = media.probe(path, need_audio=False)
    picture = media.main_video(path)
    mode = review["audio"]
    if mode == "cut":
        kept = _keep_ranges(review["ranges"], info["duration"])
        ff_args = _cut_args(picture, info["audio_tracks"], kept)
    elif mode == "ranges":
        cuts = []
        for section in review["ranges"]:
            first = max(0, math.floor((section["cutIn"] - EDGE_PAD) * AUDIO_RATE))
            stop = math.ceil((section["cutOut"] + EDGE_PAD) * AUDIO_RATE)
            cuts.append(f"gte(n,{first})*lt(n,{stop})")
        window = "+".join(cuts)
        filter_audio = (f"aresample={AUDIO_RATE}:async=1:first_pts=0,"
                        f"aeval=exprs='if({window},0,val(ch))':c=same,apad")
        ff_args = ["-map", picture, "-map", "0:a?", "-af", filter_audio, "-c:v", "copy"]
    else:
        ff_args = ["-f", "lavfi", "-i", f"anullsrc=r={AUDIO_RATE}:cl=stereo", "-map", picture, "-map", "1:a:0", "-c:v", "copy"]
    fd, name = tempfile.mkstemp(prefix="reviewed-", suffix=".mp4", dir=path.parent)
    os.close(fd)
    output = Path(name)
    try:
        r = subprocess.run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(path), *ff_args,
                            "-map_metadata", "-1", "-map_chapters", "-1", "-c:a", "aac", "-shortest",
                            "-movflags", "+faststart", str(output)], capture_output=True, timeout=3600 if mode == "cut" else 900,
                           creationflags=media.NO_WINDOW)
        if r.returncode or not output.stat().st_size:
            raise Refused("Publishing held. The marked sections could not be removed.")
        output.replace(path)
    finally:
        output.unlink(missing_ok=True)
    return True
