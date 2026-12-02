"""How often one person may ask for something, in a window of time.

The counts are kept in this process's memory for now (one website). Everything goes through `allow()`, so moving
them to the database or Redis later (several websites behind one address) means writing one more Backend with the
same two methods and choosing it in `use()`; nothing that calls this changes."""
import collections
import threading
import time


class Backend:
    """Where the counts live. `hit` records one request for `key` and says whether it is still within `limit` in the
    last `window` seconds."""

    def hit(self, key: str, limit: int, window: float) -> bool:
        raise NotImplementedError

    def room(self, key: str, limit: int, window: float) -> bool:
        """Would one more request for `key` still be within `limit`? Nothing is counted."""
        raise NotImplementedError

    def reset(self, key: str = None):
        raise NotImplementedError


class Memory(Backend):
    """A sliding window per key, in memory. Keys not used for a while are forgotten."""

    def __init__(self, most_keys: int = 50000):
        self._hits = {}
        self._win = {}               # key -> its window, so a day-long count is not forgotten after an hour
        self._lock = threading.Lock()
        self._most = most_keys
        self._swept = time.time()

    def hit(self, key, limit, window):
        now = time.time()
        with self._lock:
            q = self._hits.get(key)
            if q is None:
                q = self._hits[key] = collections.deque()
            while q and now - q[0] > window:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            self._win[key] = max(window, self._win.get(key, 0))
            if len(self._hits) > self._most or now - self._swept > 600:
                self._sweep(now)
            return True

    def room(self, key, limit, window):
        now = time.time()
        with self._lock:
            q = self._hits.get(key) or ()
            return sum(1 for x in q if now - x <= window) < limit

    def _sweep(self, now):
        self._swept = now
        for k in [k for k, q in self._hits.items() if not q or now - q[-1] > max(3600, self._win.get(k, 0))]:
            self._hits.pop(k, None)
            self._win.pop(k, None)
        if len(self._hits) > self._most:           # still too many: the quietest go
            for k in sorted(self._hits, key=lambda k: self._hits[k][-1])[: len(self._hits) - self._most]:
                self._hits.pop(k, None)

    def reset(self, key=None):
        with self._lock:
            if key is None:
                self._hits.clear()
                self._win.clear()
            else:
                self._hits.pop(key, None)
                self._win.pop(key, None)


_backend: Backend = Memory()


def use(backend: Backend):
    """Choose where the counts are kept (tests, or a shared store later)."""
    global _backend
    _backend = backend


def allow(key: str, limit: int, window: float) -> bool:
    """True when this request is within the limit (and it is counted); False when there were too many."""
    try:
        return _backend.hit(key, int(limit), float(window))
    except Exception:  # noqa: BLE001 - a counting problem never blocks the site
        return True


def room(key: str, limit: int, window: float) -> bool:
    """True when one more request for `key` would be within the limit. Nothing is counted (ask allow() for that):
    several limits can be checked first, then all counted, so a refusal by one never uses up another."""
    try:
        return _backend.room(key, int(limit), float(window))
    except Exception:  # noqa: BLE001
        return True


def reset(key: str = None):
    _backend.reset(key)
