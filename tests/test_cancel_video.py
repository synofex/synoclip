"""Cancel queued and running videos, and reject concurrent duplicate submissions."""
import concurrent.futures
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
data = tempfile.TemporaryDirectory()
os.environ.update(SYNOFEX_DATA=data.name, DATABASE_URL="")

from fastapi import HTTPException
from fastapi.testclient import TestClient
from studio import config, ctx, db, jobs, media, processing, server, worker, workq

LINK = {"type": "url", "url": "https://www.youtube.com/watch?v=abcdefghijk&t=90s"}
ALIAS = {"type": "url", "url": "https://youtu.be/abcdefghijk?si=tracking"}


class VideoCancellation(unittest.TestCase):
    def test_library_api(self):
        client = TestClient(server.app, base_url=config.PUBLIC_URL, headers={"Origin": config.PUBLIC_URL})
        __import__("_signup").owner(client)
        with patch.object(workq, "external", return_value=False), patch.object(media, "check_youtube"):
            first = client.post("/api/jobs", json={"url": LINK["url"]})
            self.assertEqual(first.status_code, 200, first.text)
            duplicate = client.post("/api/jobs", json={"url": ALIAS["url"]})
            self.assertEqual(duplicate.status_code, 409, duplicate.text)
            path = f"/api/jobs/{first.json()['id']}"
            cancelled = client.post(f"{path}/cancel")
            self.assertEqual(cancelled.status_code, 200, cancelled.text)
            self.assertEqual(client.get(path).json()["status"], "cancelled")

    def test_queued(self):
        for external in (False, True):
            with self.subTest(external=external), patch.object(workq, "external", return_value=external):
                with ctx.as_user(f"queue_{external}"):
                    job = jobs.create(LINK, {})
                with ctx.as_user("other_owner"), self.assertRaises(HTTPException) as denied:
                    server.cancel_job(job["id"])
                self.assertEqual(denied.exception.status_code, 404)
                with ctx.as_user(job["user"]):
                    self.assertEqual(server.cancel_job(job["id"])["status"], "cancelled")
                    self.assertEqual(server.cancel_job(job["id"])["status"], "cancelled")
                    self.assertFalse(jobs.busy(job))
                    if external:
                        self.assertNotIn("job:" + job["id"], workq.open_keys())
                    else:
                        self.assertNotIn(job["id"], jobs._q.ahead())
                    retry = jobs.create(ALIAS, {})
                    self.assertNotEqual(retry["id"], job["id"])
                    server.cancel_job(retry["id"])

    def test_concurrent_submissions(self):
        def submit(source):
            with ctx.as_user("link_owner"):
                try:
                    return jobs.create(source, {}, enqueue=False)["id"]
                except jobs.DuplicateVideo:
                    return None

        with concurrent.futures.ThreadPoolExecutor(2) as executor:
            ids = list(executor.map(submit, [LINK, ALIAS]))
        self.assertEqual(sum(jid is not None for jid in ids), 1)

        with ctx.as_user("upload_owner"):
            original = Path(data.name) / "first.mp4"
            renamed = Path(data.name) / "second.mov"
            original.write_bytes(b"same video bytes")
            renamed.write_bytes(original.read_bytes())
            jobs.create({"type": "file", "path": str(original)}, {}, enqueue=False)
            with self.assertRaises(jobs.DuplicateVideo):
                jobs.create({"type": "file", "path": str(renamed)}, {}, enqueue=False)
            self.assertEqual(media.file_digest([original]), media.file_digest([renamed]))

    def test_other_link_aliases(self):
        def key(url):
            return media.source_key({"type": "url", "url": url})

        self.assertEqual(key("https://clips.twitch.tv/embed?clip=Example"),
                         key("https://www.twitch.tv/user/clip/Example"))
        self.assertEqual(key("https://player.twitch.tv/?video=v123456"),
                         key("https://www.twitch.tv/videos/123456"))
        self.assertEqual(key("https://kick.com/user?clip=clip_example"),
                         key("https://kick.com/user/clips/clip_example"))
        self.assertNotEqual(key("https://www.bilibili.com/video/BV1xx411c7mD/?p=2"),
                            key("https://www.bilibili.com/video/BV1xx411c7mD/?p=3"))

    def test_running_stops_child_and_serializes_same_source(self):
        def make(job, fetch, renders, ahead, futures, heard, stop):
            jobs._set(job, status="running")
            f = Path(job["dir"]) / "child-started"
            cmd = [sys.executable, "-c",
                   "from pathlib import Path; import sys,time; Path(sys.argv[1]).touch(); time.sleep(30)", str(f)]
            # yt-dlp uses this process wrapper for its FFmpeg downloads and merges.
            processing.watch_download_processes()
            from yt_dlp.downloader.external import Popen
            with Popen(cmd, stdout=subprocess.PIPE) as child:
                child.communicate()

        with patch.object(workq, "external", return_value=False), patch.object(jobs, "_make_video", make):
            with ctx.as_user("running_owner"):
                first = jobs.create(LINK, {}, enqueue=False)
            with ctx.as_user("second_owner"):
                second = jobs.create(ALIAS, {}, enqueue=False)
            with concurrent.futures.ThreadPoolExecutor(2) as executor:
                running = executor.submit(jobs.run_item, "job", first)
                try:
                    f = Path(first["dir"]) / "child-started"
                    deadline = time.monotonic() + 5
                    while not f.exists() and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertTrue(f.exists())
                    duplicate = executor.submit(jobs.run_item, "job", second)
                    with self.assertRaises(concurrent.futures.TimeoutError):
                        duplicate.result(timeout=0.4)
                    self.assertEqual(second["status"], "queued")
                    with ctx.as_user(second["user"]):
                        self.assertEqual(server.cancel_job(second["id"])["status"], "cancelled")
                    duplicate.result(timeout=3)
                finally:
                    with ctx.as_user(first["user"]):
                        server.cancel_job(first["id"])
                running.result(timeout=5)
                self.assertEqual(first["status"], "cancelled")
                self.assertFalse((Path(second["dir"]) / "child-started").exists())

    def test_worker_sees_persisted_cancellation(self):
        started = threading.Event()

        def make(job, fetch, renders, ahead, futures, heard, stop):
            jobs._set(job, status="running")
            started.set()
            while not stop.is_set():
                time.sleep(0.02)
            stop.check()

        with patch.object(workq, "external", return_value=True), patch.object(jobs, "_make_video", make):
            with ctx.as_user("worker_owner"):
                website_copy = jobs.create(LINK, {})
            runner = worker.Worker()
            row = workq.claim(runner.id, "video")
            self.assertEqual(row["ref"], website_copy["id"])
            with concurrent.futures.ThreadPoolExecutor(1) as executor:
                running = executor.submit(runner.run, row)
                try:
                    self.assertTrue(started.wait(3))
                finally:
                    with ctx.as_user(website_copy["user"]):
                        jobs.cancel(website_copy)
                self.assertTrue(running.result(timeout=3))
            workq.finish(row["id"], runner.id, cancelled=True)
            self.assertNotIn("job:" + website_copy["id"], workq.open_keys())
            saved = jobs._read_file(Path(website_copy["dir"]) / "job.json", website_copy["user"])
            self.assertEqual(saved["status"], "cancelled")


if __name__ == "__main__":
    db.init()
    result = unittest.main(exit=False).result
    db.engine.dispose()
    data.cleanup()
    sys.exit(not result.wasSuccessful())
