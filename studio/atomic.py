"""Writing files so they are never half written.

Every saved file (a video's job.json, its words, a project, a dub's captions, a settings file) is first written to a
temporary file with a name nobody else uses (this process, this thread, a random part), then moved over the old one
in one step. Whoever reads it sees the old file or the new one, never a mix, even if the server stops in the middle
of writing. The website and a worker process can both save the same file without stepping on each other's
temporary file.

Readers use read_json(), which gives a default for a file that is missing or unreadable instead of failing."""
import json
import os
import threading
import time
import uuid
from pathlib import Path


def _tmp_for(target: Path) -> Path:
    return target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident() % 100000}.{uuid.uuid4().hex[:6]}.tmp")


def replace(tmp: Path, target: Path):
    """Move a finished temporary file into place. On Windows this fails for a moment while another process is
    reading the old file, so it is tried again for up to two seconds (on Linux it simply works)."""
    for i in range(40):
        try:
            return os.replace(tmp, target)
        except PermissionError:
            if i == 39:
                raise
            time.sleep(0.05)


def write_bytes(target, data: bytes, mode: int = None):
    target = Path(target)
    tmp = _tmp_for(target)
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        if mode is not None:
            try:
                os.chmod(tmp, mode)
            except OSError:
                pass
        replace(tmp, target)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def write_text(target, text: str, mode: int = None):
    write_bytes(target, text.encode("utf-8"), mode)


def write_json(target, data, indent=None, mode: int = None):
    """`data` is turned into text first, so a failure there leaves the old file exactly as it was."""
    write_text(target, json.dumps(data, indent=indent), mode)


def read_json(f, default=None):
    """The file's contents, or `default` when it is missing, half there or not JSON."""
    try:
        return json.loads(Path(f).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def sweep_tmp(folder, older_than: float = 3600) -> int:
    """Temporary files left behind by a write that was cut short (the process stopped mid-write). Returns how many
    were removed."""
    n = 0
    try:
        for f in Path(folder).glob(".*.tmp"):
            try:
                if time.time() - f.stat().st_mtime > older_than:
                    f.unlink()
                    n += 1
            except OSError:
                pass
    except OSError:
        pass
    return n
