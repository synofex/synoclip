"""Every timing and level the clip editor uses, in one place, named and explained.

Times are in seconds unless the name says otherwise. Other modules read these instead of carrying their own numbers,
so a value is changed once and the picture, the sound and the tests all follow."""

# ---- sound: the edges of a clip
# A cut can land in the middle of a sound wave, which is heard as a click. A very short fade at each end hides it;
# both are far too short to be heard as a fade.
FADE_IN = 0.008
FADE_OUT = 0.012

# ---- sound: loudness (what phones and the platforms expect for short video)
LOUD_TARGET_LUFS = -14.0
LOUD_TRUE_PEAK_DB = -1.5
LOUD_RANGE = 11.0

# ---- sound: "enhance audio" for talk (off for games and music, where it would thin the sound)
VOICE_HIGHPASS_HZ = 80            # rumble, desk bumps and plosives live below a voice
VOICE_DENOISE_FLOOR_DB = -25      # afftdn noise floor: steady hiss and fan noise
VOICE_MUD_HZ, VOICE_MUD_DB = 300, -2.0          # a little less boxiness
VOICE_PRESENCE_HZ, VOICE_PRESENCE_DB = 4000, 2.5  # a little more clarity
VOICE_COMP_THRESHOLD_DB = -20     # compressor: evens out quiet and loud words
VOICE_COMP_RATIO = 3
VOICE_COMP_ATTACK_MS, VOICE_COMP_RELEASE_MS = 10, 100

# ---- captions (the timing law; applied step by step, see the plan)
CAPTION_LEAD = 0.033              # a word shows one frame before it is heard
CAPTION_LINE_HOLD = 0.33          # a line stays this long after its last word ends
CAPTION_POP_MS = 200              # the emphasis pop: 100% -> 130% -> 110%

# ---- zooms
ZOOM_JUMP = 1.12                  # the punch that hides a jump cut, alternating with 1.0
ZOOM_PUSH = 1.15                  # the push on an emphasis word
ZOOM_PUSH_MS = 200
ZOOM_DRIFT = 1.05                 # the slow drift on a long sentence
ZOOM_MIN_GAP = 1.5                # at least this long between two zooms

# ---- sound effects and music
SFX_MIN_GAP = 1.5
SFX_UNDER_VOICE_DB = (6, 10)      # how far below the voice's peaks an effect sits
WHOOSH_LEAD = 0.25                # a whoosh starts this long before its cut, so its peak lands on the cut
MUSIC_UNDER_VOICE_DB = 20
MUSIC_DUCK_ATTACK_MS, MUSIC_DUCK_RELEASE_MS = 50, 300
MUSIC_FADE_IN, MUSIC_FADE_OUT = 0.5, 1.0

# ---- picture: transitions on jump cuts (studio/render.py, "Transitions on cuts")
# A quick flash to white and back where a pause was cut: brightest on the cut itself, which is where the whoosh
# (WHOOSH_LEAD) peaks. Short and soft on purpose, and never two close together, so it never strobes.
TRANSITION_FRAMES = 6             # the whole flash, rise and fall, at 30 frames a second (0.2 s)
TRANSITION_FLASH = 0.35           # how much brighter at its peak (0 = none, 1 = pure white)
TRANSITION_MIN_GAP = 1.5          # at least this long between two flashes
TRANSITION_EDGE = 0.3             # no flash this close to the start or the end of the clip

# ---- picture: the "Vivid" colour look for game streams (studio/render.py)
# Gentle on purpose: a little more contrast and colour and a light sharpen. Saturation stays modest so faces never
# turn orange, and contrast is small enough that skin and bright game HUDs do not clip to white.
VIVID_CONTRAST = 1.07
VIVID_SATURATION = 1.22
VIVID_SHARPEN = 0.45              # unsharp mask strength on brightness only (colour is not sharpened)

# ---- the quality check on every finished clip, before it can be posted by itself (studio/qa.py, plan item R2)
# Each limit is something a viewer would notice. A clip that misses one is made again once when that can help; if it
# still misses, it stays in the Library but is not posted by itself (the person can still publish it by hand).
QA_LENGTH_SLACK = 0.2             # the finished file may be this much longer or shorter than planned
QA_FPS_SLACK = 0.01               # frames per second, against the planned speed (30)
QA_AV_SYNC = 0.040                # picture and voice start, and end, within this of each other (about one frame)
QA_LOUD_SLACK_LU = 2.0            # the loudness may be this far from LOUD_TARGET_LUFS
QA_TRUE_PEAK_MAX_DB = -1.0        # the loudest instant may not go above this (louder clips crackle on phones)
QA_SILENT_LUFS = -50.0            # a whole clip quieter than this has no sound to speak of: silent, not just quiet
QA_BLACK_MIN = 1.5                # a black stretch at least this long is a problem
QA_BLACK_PIXEL = 0.10             # a pixel this dark (0 = black, 1 = white) counts as black...
QA_BLACK_SHARE = 0.90             # ...and a frame this much black counts as black (captions over black still count)
QA_FREEZE_MIN = 5.0               # a picture that does not move at all for this long is a problem
QA_FREEZE_NOISE_DB = -60          # how little two frames may differ to count as the same (strict: real video moves)
QA_MIDWORD_LEFT = 0.08            # the clip ends mid-word when more than this much of its last word is cut off
QA_SCAN_FPS, QA_SCAN_WIDTH = 5, 108   # black and frozen are looked for on a tiny 5-frames-a-second copy (cheap)
QA_TIMEOUT = 180                  # a check that takes longer than this is given up: the clip counts as "not checked"

# ---- clip edges: where a clip starts and stops (studio/edges.py; values from AutoClip's boundaries.py, plan R1)
# A pause is measured in the sound itself, the way ffmpeg's silencedetect does it: quieter than EDGE_SILENCE_DB for
# at least EDGE_SILENCE_MIN. The word times from speech-to-text are often a little off, so they say roughly where to
# look; the measured quiet decides where the cut goes.
EDGE_SILENCE_DB = -32.0           # quieter than this counts as a pause (silencedetect noise=-32dB)
EDGE_SILENCE_MIN = 0.2            # ...for at least this long (silencedetect d=0.2)
EDGE_FRAME = 0.01                 # the sound is checked in steps this long
EDGE_WORD_SLACK = 0.15            # word times may be this far off the real sound, either way
EDGE_BREATH = 0.5                 # a clear breath between statements: an end prefers a pause at least this long
EDGE_PARAGRAPH = 1.2              # a pause this long means the whole passage is over
EDGE_PARAGRAPH_REACH = 4.0        # an end moves on to such a pause when it starts within this many seconds
EDGE_LEAD_IN = 0.12               # a clip starts this long before its first word, inside the pause (never in a word)
EDGE_TAIL = 0.3                   # a clip ends at most this far into the pause after its last word
EDGE_END_FORWARD = 10.0           # how far an end may move on to finish its sentence
EDGE_END_BACK = 6.0               # how far an end may move back (when finishing would make the clip too long)
EDGE_START_REACH = 3.0            # how far a start may move to reach the pause before a sentence
EDGE_ANSWER_MIN = 12.0            # a question near the end needs this much answer after it, or it is cut off
EDGE_KEEP_SHARE = 0.6             # cutting off a question never leaves less than this share of the clip


def edge_fades(length: float) -> str:
    """The ffmpeg sound steps that fade the first and last few milliseconds of a clip `length` seconds long."""
    if length <= FADE_IN + FADE_OUT + 0.05:
        return ""
    return f"afade=t=in:st=0:d={FADE_IN},afade=t=out:st={max(0.0, length - FADE_OUT):.3f}:d={FADE_OUT}"


def flash_moments(cuts: list, dur: float) -> list:
    """The jump cuts (seconds) that get a transition flash: away from the clip's edges, never two closer than
    TRANSITION_MIN_GAP (the earlier one wins)."""
    out = []
    for t in sorted(cuts or []):
        if t < TRANSITION_EDGE or t > dur - TRANSITION_EDGE:
            continue
        if out and t - out[-1] < TRANSITION_MIN_GAP:
            continue
        out.append(round(t, 3))
    return out


def flash_filter(cuts: list, dur: float, fps: int = 30) -> str:
    """The ffmpeg step that flashes the picture at each jump cut (see flash_moments), or "" when there is none. The
    brightness rises over the frames before the cut and falls over the frames after it, peaking on the cut."""
    moments = flash_moments(cuts, dur)
    if not moments:
        return ""
    half = TRANSITION_FRAMES / 2 / fps
    parts = "+".join(f"max(0,1-abs(t-{t:.3f})/{half:.4f})" for t in moments)
    return f"eq=brightness='{TRANSITION_FLASH:g}*min(1,{parts})':eval=frame"


def vivid_filter() -> str:
    """The "Vivid" colour look: a little more contrast and colour, and a light sharpen on brightness only."""
    return (f"eq=contrast={VIVID_CONTRAST:g}:saturation={VIVID_SATURATION:g},"
            f"unsharp=5:5:{VIVID_SHARPEN:g}:5:5:0")


def loudness() -> str:
    return f"loudnorm=I={LOUD_TARGET_LUFS:g}:TP={LOUD_TRUE_PEAK_DB:g}:LRA={LOUD_RANGE:g}"


def voice_chain() -> str:
    """Enhance audio: rumble out, hiss down, clearer, sharp "s" sounds softened, quiet and loud words evened out."""
    return (f"highpass=f={VOICE_HIGHPASS_HZ},afftdn=nf={VOICE_DENOISE_FLOOR_DB},"
            f"equalizer=f={VOICE_MUD_HZ}:t=q:w=1:g={VOICE_MUD_DB:g},equalizer=f={VOICE_PRESENCE_HZ}:t=q:w=1:g={VOICE_PRESENCE_DB:g},"
            f"deesser,acompressor=threshold={VOICE_COMP_THRESHOLD_DB}dB:ratio={VOICE_COMP_RATIO}:"
            f"attack={VOICE_COMP_ATTACK_MS}:release={VOICE_COMP_RELEASE_MS}")
