"""How busy the server really is, measured every second: processor, memory and disk.

Nothing here counts people. New heavy work (another video, another recording) starts only while the machine has
room, waits in line for a moment when it is nearly full, and is let through the second it frees up again. That is
what keeps a rush from slowing everyone down or crashing the server."""
import os
import shutil
import threading
import time

from . import config

BUSY_CPU = float(config.env("SYNOFEX_BUSY_CPU", "82"))          # percent: above this, no extra videos are started
MIN_FREE_RAM_GB = float(config.env("SYNOFEX_MIN_FREE_RAM_GB", "1.5"))
MIN_FREE_DISK_GB = float(config.env("SYNOFEX_MIN_FREE_DISK_GB", "3"))

# Four levels from the last 30 seconds (so a 5-second burst changes nothing). Each level makes the less urgent work
# give way first: dubbing and uploads, then how fast clips are made, then how live the transcript is. Recording
# never gives way (studio/lanes.py and studio/live.py read the level).
YELLOW = float(config.env("SYNOFEX_LOAD_YELLOW", "65"))
ORANGE = float(config.env("SYNOFEX_LOAD_ORANGE", "80"))
RED = float(config.env("SYNOFEX_LOAD_RED", "90"))
LEVELS = ("green", "yellow", "orange", "red")

_state = {"cpu": 0.0, "ram_free": 99.0, "disk_free": 99.0, "at": 0.0, "avg": 0.0, "hot_since": 0.0, "level": "green",
          "level_since": 0.0}
_window: list = []       # the last 30 one-second readings
_force = None            # tests only: pretend the server is busy (True) or free (False)
_force_level = None      # tests only: pretend the server is at this level
_started = False
_lock = threading.Lock()


def _cpu_times():
    """(busy, total) processor time so far, in any unit."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        idle, kernel, user = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
        ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user))
        n = lambda f: (f.dwHighDateTime << 32) | f.dwLowDateTime          # noqa: E731
        total = n(kernel) + n(user)                                        # kernel time includes idle time
        return total - n(idle), total
    with open("/proc/stat", encoding="ascii") as f:
        v = [int(x) for x in f.readline().split()[1:9]]
    return sum(v) - v[3] - v[4], sum(v)                                    # everything except idle and waiting on disk


def _ram_free_gb() -> float:
    if os.name == "nt":
        import ctypes

        class M(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong)] + [
                (n, ctypes.c_ulonglong) for n in ("total", "avail", "tpf", "apf", "tv", "av", "aev")]
        m = M()
        m.dwLength = ctypes.sizeof(M)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return m.avail / 1e9
    with open("/proc/meminfo", encoding="ascii") as f:
        for line in f:
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 1e6
    return 99.0


def _watch():
    try:
        last = _cpu_times()
    except Exception:  # noqa: BLE001 - a system we cannot measure: behave as if there is always room
        return
    while True:
        time.sleep(1)
        try:
            now = _cpu_times()
            used, total = now[0] - last[0], now[1] - last[1]
            last = now
            if total > 0:
                pct = 100.0 * used / total
                # smoothed over a few seconds, so one short spike neither holds people up nor lets too much in
                _state["cpu"] = 0.55 * _state["cpu"] + 0.45 * pct
                _window.append(pct)
                del _window[:-30]
                _state["avg"] = sum(_window) / len(_window)
            _state["ram_free"] = _ram_free_gb()
            _step_level(time.time())
            if time.time() - _state["at"] > 15:
                _state["disk_free"] = shutil.disk_usage(config.DATA_DIR).free / 1e9
                _state["at"] = time.time()
        except Exception:  # noqa: BLE001
            pass


def start():
    global _started
    with _lock:
        if not _started:
            _started = True
            threading.Thread(target=_watch, daemon=True, name="load").start()


def busy() -> bool:
    """True while the machine is close to full: nothing extra should start right now."""
    if _force is not None:
        return _force
    start()
    return _state["cpu"] >= BUSY_CPU or _state["ram_free"] < MIN_FREE_RAM_GB


def level_for(avg: float, ram_free: float, hot_for: float) -> str:
    """The level for a 30-second average, the free memory, and how long the average has been at orange or above.
    Orange needs 30 s above its line and red 60 s above its line (or memory nearly gone), so a burst never trips it."""
    if ram_free < MIN_FREE_RAM_GB or (avg >= RED and hot_for >= 60):
        return "red"
    if avg >= ORANGE and hot_for >= 30:
        return "orange"
    if avg >= YELLOW:
        return "yellow"
    return "green"


def _step_level(now: float):
    if _state["avg"] >= ORANGE:
        _state["hot_since"] = _state["hot_since"] or now
    else:
        _state["hot_since"] = 0.0
    hot_for = now - _state["hot_since"] if _state["hot_since"] else 0.0
    new = level_for(_state["avg"], _state["ram_free"], hot_for)
    if new != _state["level"]:
        old, _state["level"], _state["level_since"] = _state["level"], new, now
        for fn in list(on_level):
            try:
                fn(old, new)
            except Exception:  # noqa: BLE001
                pass


on_level: list = []      # fn(old, new) whenever the level changes (the red alert to the owner)


def level() -> str:
    """green, yellow, orange or red (see the top of this file)."""
    if _force_level is not None:
        return _force_level
    if _force is not None:
        return "red" if _force else "green"
    start()
    return _state["level"]


def at_least(name: str) -> bool:
    return LEVELS.index(level()) >= LEVELS.index(name)


def disk_full() -> bool:
    start()
    return _state["disk_free"] < MIN_FREE_DISK_GB


def state() -> dict:
    start()
    return {"cpu": round(_state["cpu"]), "ram_free_gb": round(_state["ram_free"], 1), "disk_free_gb": round(_state["disk_free"], 1),
            "busy": busy(), "busy_cpu": BUSY_CPU, "avg30": round(_state["avg"]), "level": level(),
            "level_since": round(_state["level_since"]), "lines": {"yellow": YELLOW, "orange": ORANGE, "red": RED}}
