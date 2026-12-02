"""Run the test suite against a throwaway copy of the app.

    python tests/run.py

Starts Syno Clips on a spare port with an empty, temporary data folder, runs the tests against it, then stops it and
deletes the folder. Your real data and your running server are never touched. No AI key is needed: the tests cover accounts, permissions, limits and the queue, not clip quality."""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORT = int(os.environ.get("SYNOFEX_TEST_PORT", "8799"))
BASE = f"http://127.0.0.1:{PORT}"


def main() -> int:
    data = Path(tempfile.mkdtemp(prefix="synofex-test-"))
    env = {**os.environ, "SYNOFEX_DATA": str(data), "SYNOFEX_PORT": str(PORT), "SYNOFEX_PUBLIC_URL": BASE,
           "SYNOFEX_HOST": "127.0.0.1", "SYNOFEX_AUTO_RELOAD": "0", "DATABASE_URL": "",
           # nothing outside this machine is contacted: no AI, no Google sign-in
           "GOOGLE_CLIENT_ID": "", "GOOGLE_CLIENT_SECRET": "", "GOOGLE_CLIENT_FILE": "", "PYTHONUNBUFFERED": "1",
           "SYNOFEX_AI_KEY": "", "SYNOFEX_AI_KEY_FILE": "", "SYNOFEX_AI_MODELS": "",
           "SYNOFEX_UPLOAD_PART_MB": "5", "SYNOFEX_MAX_UPLOAD_MB": "64",
           "SYNOFEX_ADMIN_WEB_DANGER": "1", "SYNOFEX_FACE_FETCH": "0", "SYNOFEX_UPDATE_CHECK": "0"}   # the console tests still cover these routes; test_admin_locks.py covers the default
    log = data / "server.log"
    failed = []
    with log.open("w", encoding="utf-8") as out:
        server = subprocess.Popen([sys.executable, "-m", "studio.server"], cwd=ROOT, env=env, stdout=out, stderr=subprocess.STDOUT)
    try:
        for _ in range(90):
            try:
                urllib.request.urlopen(BASE + "/healthz", timeout=2)
                break
            except Exception:  # noqa: BLE001
                if server.poll() is not None:
                    print(log.read_text(encoding="utf-8", errors="replace")[-2000:])
                    return 1
                time.sleep(1)
        else:
            print("The test server did not start.")
            return 1
        runs = [("permissions", ["tests/test_permissions.py", BASE, str(ROOT), sys.executable]),
                ("abuse and limits", ["tests/test_abuse.py", BASE, str(ROOT)]),
                ("queue under load", ["tests/test_load_queue.py", str(ROOT)]),
                ("deleting and bulk actions", ["tests/test_delete.py"]),
                ("video cancellation and duplicate submissions", ["tests/test_cancel_video.py"]),
                ("big uploads in pieces", ["tests/test_upload_parts.py", BASE]),
                ("AI services", ["tests/test_ai.py"]),
                ("set-up, signing in, and the AI and speech model in Settings", ["tests/test_local.py"]),
                ("Hindi and Urdu captions in Roman letters", ["tests/test_roman.py"]),
                ("cheaper caption fixes: changes only, skipped when finished, never paid twice", ["tests/test_caption_cost.py"]),
                ("connecting YouTube, Instagram and TikTok", ["tests/test_connect.py"]),
                ("bring your own app: each user's own platform apps", ["tests/test_own_apps.py"]),
                ("test connection: checks, explanations, posting retries", ["tests/test_account_test.py"]),
                ("Facebook: every allowed Page, business-owned too", ["tests/test_fb_pages.py"]),
                ("picture and voice together in clips cut from a live recording", ["tests/test_av_sync.py"]),
                ("the stream replay: kept, timeline, clip any part", ["tests/test_replay.py"]),
                ("live recordings: separate picture and sound lined up, pieces joined without drift", ["tests/test_live_av.py"]),
                ("quality check before posting: sound, picture, sync, length; re-made once, then held back", ["tests/test_qa.py"]),
                ("Instagram through Continue with Facebook", ["tests/test_ig_facebook.py"]),
                ("the new-version notice", ["tests/test_updates.py"]),
                ("thumbs up and down on clips", ["tests/test_votes.py"]),
                ("finished clips opened in the video editor and dubbing", ["tests/test_clip_projects.py"]),
                ("clip sound: no clicks at the edges, enhance audio", ["tests/test_audio_polish.py"]),
                ("motion: swipe and highlighter captions, zooms on key words and jump cuts", ["tests/test_motion.py"]),
                ("facecam split: streamer on top, game below", ["tests/test_facecam.py"]),
                ("facecam split: the webcam box drawn by hand, on a streamer or one video; owner only", ["tests/test_webcam_box.py"]),
                ("framing: picking Facecam split asks for the webcam box first, everywhere; link and file pictures, owner only", ["tests/test_framing_popup.py"]),
                ("clean clip edges: start after a pause, end in one after a finished sentence", ["tests/test_edges.py"]),
                ("integrations: cloud speech, webhooks and API keys", ["tests/test_integrations.py"]),
                ("AI assistants: the MCP server, OAuth sign-in with PKCE, every tool, plans, limits, only your own",
                 ["tests/test_mcp.py"]),
                ("no limits by default", ["tests/test_limits.py"]),
                ("live speech language and reaction clips", ["tests/test_live_speech.py"]),
                ("reaching YouTube through proxies", ["tests/test_reach.py"]),
                ("YouTube transcript: \"too many requests\" tries the next route, then asks again", ["tests/test_yt_busy.py"]),
                ("YouTube transcript: the original audio's language on a video with dubbed audio", ["tests/test_yt_dubbed.py"]),
                ("YouTube live detection, video links as channels, live language and the live screen", ["tests/test_live_detect.py"]),
                ("country proxies for channels YouTube blocks here", ["tests/test_geo_proxies.py"]),
                ("Bilibili: links, short links, live rooms, region blocks, Chinese captions and posting", ["tests/test_bilibili.py"]),
                ("the clip editor, caption looks and speaker tracking", ["tests/test_editor.py"]),
                ("highlight reels", ["tests/test_reel.py"]),
                ("hashtags: cleaning, spam, each platform's mix, editing", ["tests/test_hashtags.py"]),
                ("copying a studio's settings to other studios", ["tests/test_creator_copy.py"]),
                ("AI decides or Custom: defaults, cleaning, quiet and spiky streams, spacing, video counts, reasons, copying",
                 ["tests/test_clip_mode.py"]),
                ("bad words: finding them, the beep, masked captions, skipping too much swearing", ["tests/test_profanity.py"]),
                ("bad words in the Library: counts on clips, beeping many clips fairly, each video's settings", ["tests/test_library_bleep.py"]),
                ("the setup page before a video: quote equals charge, choices reach the video, remembered settings", ["tests/test_setup_page.py"]),
                ("load levels and fair turns: clips a few at a time, live first, people in turn; speech pieces grow when busy", ["tests/test_lanes.py"]),
                ("the 18+ check: flagged and unverified clips held before upload", ["tests/test_adult.py"]),
                ("views analytics: by studio, live stream, video, clip, platform and day; only your own", ["tests/test_views.py"]),
                ("clips fit the video length and never repeat each other", ["tests/test_distinct.py"]),
                ("sound effects: placed on the title and cuts, a library made once and reused, a real clip with them", ["tests/test_sfx.py"]),
                ("music: a library by mood made once and reused, ducked under the voice in a real clip", ["tests/test_music.py"]),
                ("transitions on jump cuts and the Vivid colour look: same length, same captions, every layout", ["tests/test_transitions.py"]),
                ("video editor: Facecam split shape, webcam top or bottom, 9:16 when no webcam", ["tests/test_editor_split.py"]),
                ("auto-posting for any video: own or streamer settings, best clips first, gaps and daily limits", ["tests/test_post_order.py"]),
                ("schedule: a finished video posted to each account at its own time, with its own text", ["tests/test_schedule.py"]),
                ("the clip finder and video costs", ["tests/test_finder.py"]),
                ("no keys or passwords in the code", ["tests/test_no_secrets.py"]),
                ("auto edit: pauses cut, speed, captions in step", ["tests/test_edl.py"]),
                ("caption looks: premium looks, classic looks unchanged", ["tests/test_looks.py"]),
                ("xAI Grok speech-to-text", ["tests/test_stt_xai.py"]),
                ("spare speech services and no model on the server", ["tests/test_stt_backups.py"]),
                ("video editor: Roman captions by the AI", ["tests/test_editor_roman.py"]),
                ("video editor and dubbing", ["tests/test_video_editor.py"]),
                ("video editor: fast dub (AI voice)", ["tests/test_fast_dub.py"]),
                ("workers in their own processes: the line, turns, recovery", ["tests/test_worker_queue.py"]),
                ("security fixes: keys, sign-in limits, logo pictures, disk quota", ["tests/test_security_fixes.py"]),
                ("reliability: failures, dubs, time limits, saves, fair turns, memory, polling", ["tests/test_reliability.py"]),
                ("health alerts: limits, services, the bell", ["tests/test_alerts.py"]),
                ("dubs show how far along they are", ["tests/test_dub_progress.py"]),
                ("premium dubs say what was said, captions follow the voice, sound kept", ["tests/test_dub_faithful.py"]),
                ("speech to text: one language and one script per video", ["tests/test_stt_script.py"]),
                ("bug hunt: no double posts, no early give-ups, reconnects, announced streams after a restart", ["tests/test_bughunt.py"]),
                ("bug hunt 2: form size limit, quick votes, one project per clip, fresh clip lists", ["tests/test_bughunt2.py"]),
                ("bug hunt 3: lost answers looked up, never posted twice; thumbs down stops posts; votes steer picks; "
                 "starred titles", ["tests/test_bughunt3.py"]),
                ("a quiet or sleeping stream makes no reaction clips", ["tests/test_sleeping_stream.py"]),
                ("posting switched on again: what fell due is spaced out, not sent at once", ["tests/test_resume_spacing.py"]),
                ("a removed account: its waiting uploads are cancelled, never tried", ["tests/test_removed_accounts.py"]),
                ("rate wall: every request has a limit per person or address", ["tests/test_rate_wall.py"]),
                ("security audit: playlists posing as videos, yt-dlp readers, recording errors", ["tests/test_security_audit.py"])]
        only = [w.lower() for w in sys.argv[1:]]          # python tests/run.py permissions mcp: only those
        if only:
            runs = [(n, a) for n, a in runs if any(w in n.lower() or w in a[0].lower() for w in only)]
        for name, args in runs:
            print(f"\n=== {name} ===", flush=True)
            r = subprocess.run([sys.executable, *args], cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
            lines = (r.stdout + r.stderr).splitlines()
            passed = sum(1 for x in lines if x.startswith("PASS"))
            for x in lines:
                if not x.startswith("PASS") and x.strip():
                    print("  " + x)
            print(f"  {passed} checks passed")
            if r.returncode != 0 or any(x.startswith("FAIL") for x in lines):
                failed.append(name)
    finally:
        server.terminate()
        try:
            server.wait(timeout=15)
        except subprocess.TimeoutExpired:
            server.kill()
        shutil.rmtree(data, ignore_errors=True)
    print("\nFAILED: " + ", ".join(failed) if failed else "\nAll tests passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
