"""Fair turns for the two kinds of work that spike the processor: making a clip, and hearing live speech.

Every live stream and every uploaded video asks here before it starts one of these. Without it, each stream did its
own work on its own timer, so three renders and four speech pieces could all land in the same second and starve the
recordings. Now:

- **Renders** take a fixed number of slots: 1, and a second only while the server is calm (green). At red, new
  renders wait (the recording is safe on disk, so the clip is made a little later), but never for more than a few
  minutes. Live clips go before clips of uploaded videos (a live clip is worth most while the stream is on), and
  between people the one served longest ago goes next, so one person with six streams can't hold the line.
- **Speech** sent to the cloud speech service for a live clip's own sound takes turns stream by stream (the one
  heard longest ago goes next), a few at a time, so no stream starves another. studio/live.py also makes the live
  pieces longer when the server is busy.

Nothing here is lost on a wait: the work simply starts later. The health checks show both lines."""
import contextlib
import os
import threading
import time

from . import config, load, processing

RENDER_SLOTS = max(1, int(config.env("SYNOFEX_RENDER_SLOTS", "1") or 1))          # always open
RENDER_MAX = max(RENDER_SLOTS, int(config.env("SYNOFEX_RENDER_MAX") or (2 if (os.cpu_count() or 2) >= 4 else 1)))
RED_MAX_WAIT = float(config.env("SYNOFEX_RED_MAX_WAIT", "300"))       # seconds a render waits at red before going anyway


class Gate:
    """A line with a number of slots. Waiting work is taken in order: live first, then the key (person or stream)
    served longest ago, then whoever came first."""

    def __init__(self, name: str, slots):
        self.name = name
        self.slots = slots                    # fn(waited seconds) -> how many may run right now
        self.cv = threading.Condition()
        self.running = 0
        self.waiting: list = []
        self.served: dict = {}                # key -> when it was last let in
        self.done = 0
        self.waited_total = 0.0

    def _order(self, t):
        return (0 if t["live"] else 1, self.served.get(t["key"], 0.0), t["t"])

    def _ahead(self, t) -> int:
        mine = self._order(t)
        return sum(1 for x in self.waiting if x is not t and self._order(x) < mine)

    @contextlib.contextmanager
    def turn(self, key, live: bool = True, on_wait=None):
        """`with gate.turn(key):` the work runs inside. `on_wait(n)` is told how many are ahead whenever that changes
        (0 once it starts)."""
        t = {"key": key, "live": bool(live), "t": time.time()}
        told = None
        with self.cv:
            self.waiting.append(t)
            try:
                while True:
                    processing.check()
                    ahead = self._ahead(t)
                    if ahead == 0 and self.running < self.slots(time.time() - t["t"]):
                        break
                    if on_wait and ahead + 1 != told:
                        told = ahead + 1              # "1 ahead" also covers the one that is running
                        self.cv.release()
                        try:
                            on_wait(told)
                        except Exception:  # noqa: BLE001
                            pass
                        finally:
                            self.cv.acquire()
                        continue
                    self.cv.wait(1.0)              # also wakes on a timer: the server's level may have changed
            finally:
                self.waiting.remove(t)
            self.running += 1
            self.served[t["key"]] = time.time()
            self.waited_total += time.time() - t["t"]
            if len(self.served) > 500:          # forget keys not seen for an hour
                old = time.time() - 3600
                self.served = {k: v for k, v in self.served.items() if v > old}
        if on_wait and told:
            try:
                on_wait(0)
            except Exception:  # noqa: BLE001
                pass
        try:
            yield
        finally:
            with self.cv:
                self.running -= 1
                self.done += 1
                self.cv.notify_all()

    def stats(self) -> dict:
        with self.cv:
            now = time.time()
            return {"running": self.running, "waiting": len(self.waiting), "slots": self.slots(0),
                    "oldest_wait": round(max((now - x["t"] for x in self.waiting), default=0)),
                    "live_waiting": sum(1 for x in self.waiting if x["live"]), "done": self.done,
                    "avg_wait": round(self.waited_total / self.done, 1) if self.done else 0}


def _render_slots(waited: float) -> int:
    lv = load.level()
    if lv == "red":
        return 1 if waited >= RED_MAX_WAIT else 0
    if lv == "green":
        return RENDER_MAX
    return RENDER_SLOTS


SPEECH_SLOTS = 4      # pieces of sound sent to the cloud speech service at once through this line


def _speech_slots(waited: float) -> int:
    return SPEECH_SLOTS


render = Gate("render", _render_slots)
speech = Gate("speech", _speech_slots)


def stats() -> dict:
    return {"level": load.level(), "render": render.stats(), "speech": speech.stats()}


def speech_piece_seconds() -> float:
    """How much live sound to gather before hearing it: longer pieces cost less per second of sound, so a busy
    server falls a little behind instead of falling over."""
    return {"green": 7.0, "yellow": 10.0}.get(load.level(), 15.0)


def ai_every_factor() -> int:
    """At orange and red, a calm stream's scheduled AI review comes half as often (spikes and "clip" still count)."""
    return 2 if load.at_least("orange") else 1


def _red_alert(old, new):
    if new == "red" or (old == "red" and new in ("green", "yellow")):
        try:
            from . import alerts
            alerts.notify("Server load is at red: only recording, pages and posting run; new clips wait." if new == "red"
                          else "Server load is back to normal.", kind="system")
        except Exception:  # noqa: BLE001
            pass


load.on_level.append(_red_alert)
