"""Cancellation shared by a video job and the threads it starts."""
import contextlib
import contextvars
import functools
import subprocess
import threading
import time

_current = contextvars.ContextVar("video_processing", default=None)


class Stopped(RuntimeError):
    pass


class Stop:
    def __init__(self, marker, parent=None):
        self.marker = marker
        self.parent = parent
        self.event = threading.Event()

    def set(self):
        self.event.set()

    def is_set(self):
        if not self.event.is_set() and (self.parent.is_set() if self.parent else self.marker.is_file()):
            self.event.set()
        return self.event.is_set()

    def check(self):
        if self.is_set():
            raise Stopped("The video stopped.")


@contextlib.contextmanager
def using(stop):
    token = _current.set(stop)
    try:
        yield
    finally:
        _current.reset(token)


def check():
    stop = current()
    if stop is not None:
        stop.check()


def current():
    return _current.get()


def carry(fn):
    """Give an executor thread the same stop signal as the video."""
    stop = _current.get()

    def run(*args):
        with using(stop):
            check()
            return fn(*args)

    return run


def run(cmd, *, timeout, capture_output=False, **kwargs):
    """Like subprocess.run, with a stop signal for processes started by a video job."""
    stop = _current.get()
    if stop is None:
        return subprocess.run(cmd, timeout=timeout, capture_output=capture_output, **kwargs)
    stop.check()
    if capture_output:
        kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    with subprocess.Popen(cmd, **kwargs) as proc:
        out, err = _wait(proc, proc.communicate, timeout)
        return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def _wait(proc, operation, timeout, **kwargs):
    stop = _current.get()
    if stop is None or proc.poll() is not None:
        return operation(timeout=timeout, **kwargs)
    deadline = time.monotonic() + timeout if timeout is not None else float("inf")
    try:
        while True:
            stop.check()
            left = deadline - time.monotonic()
            if left <= 0:
                raise subprocess.TimeoutExpired(proc.args, timeout)
            try:
                with using(None):  # communicate() can call wait() itself
                    return operation(timeout=min(left, 0.25), **kwargs)
            except subprocess.TimeoutExpired:
                kwargs.pop("input", None)
    except BaseException:
        if proc.poll() is None:
            subprocess.Popen.kill(proc)
            subprocess.Popen.wait(proc)
        raise


@functools.cache
def watch_download_processes():
    """Stop yt-dlp's FFmpeg downloads and merges when their owning video is cancelled."""
    from yt_dlp.downloader import external
    from yt_dlp.postprocessor import ffmpeg
    from yt_dlp.utils import Popen

    class DownloadProcess(Popen):
        def __init__(self, *args, **kwargs):
            check()
            super().__init__(*args, **kwargs)

        def wait(self, timeout=None):
            return _wait(self, super().wait, timeout)

        def communicate(self, input=None, timeout=None):
            return _wait(self, super().communicate, timeout, input=input)

    external.Popen = ffmpeg.Popen = DownloadProcess
