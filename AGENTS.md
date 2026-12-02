# Working on Syno Clips

A short map for contributors and AI coding assistants.

## Run and test

- Run: `python -m studio.server` (settings from `.env`; see `.env.example`). Needs Python 3.10+ and `ffmpeg`.
- Face model, once: `python -m studio.fetch_model`. Speech models on this computer, when wanted:
  `python -m studio.local_asr fetch parakeet` (or `fetch whisper small` after `pip install faster-whisper`).
- Tests: `python tests/run.py`. It starts a throwaway copy on a spare port with an empty data folder. Run it
  before and after any change to `studio/`. No keys needed.
- To try a risky change by hand without touching real data:
  `SYNOFEX_DATA=<temp folder> SYNOFEX_PORT=8766 python -m studio.server`.

## Where things are

| File | What it does |
|---|---|
| `studio/server.py` | Every web route, and the gate that runs before each request (who is asking, limits, headers) |
| `studio/config.py` | Every setting, read from environment variables |
| `studio/ai.py` | The only code that talks to an AI service, and the AI settings saved from the dashboard (`ai.json` in the data folder) |
| `studio/brain.py` | The prompts: finding clips, live judging, hooks and titles, caption fixes |
| `studio/usage.py` | The record of AI calls and tokens shown on the AI usage page |
| `studio/jobs.py` | The video pipeline and the fair queue |
| `studio/workq.py`, `studio/worker.py` | With `SYNOFEX_WORKERS=external`: the line in the database, heartbeats, and the separate worker process (`python -m studio.worker`) |
| `studio/live.py` | Live recording and clipping |
| `studio/automode.py` | "AI decides" or "Custom" (`clip_mode`): the rolling baseline, outlier bar, spacing and per-video count used when the AI picks the moments |
| `studio/transcribe.py`, `studio/cloud_asr.py`, `studio/local_asr.py` | Speech to text: a cloud speech service (Groq, OpenAI, xAI), or else Parakeet or Whisper on this computer |
| `studio/render.py` | Cutting, layouts and captions (ffmpeg and Pillow) |
| `studio/profanity.py` | Bad words: found in the word timings (lists in `studio/bad_words.json`), beeped, masked in captions, too much swearing skipped |
| `studio/media.py` | Downloading (yt-dlp), probing, audio |
| `studio/auth.py`, `studio/account.py`, `studio/admin.py` | The one account (set up, sign in, sessions), deleting things, and the record of settings changes |
| `studio/setup_api.py` | Settings that belong to this computer: proxies, dubbing keys, stream highlights (`/api/setup/...`) |
| `studio/db.py` | Database tables (SQLAlchemy core; SQLite or PostgreSQL) |
| `studio/assistants.py`, `studio/oauth.py` | AI assistants: the MCP server at `/mcp` (each tool runs the website's own route as the person) and the OAuth 2.1 sign-in for it |
| `frontend/` | The app, the Set up and Sign in pages, and Settings (React, built with Vite into `frontend/dist`) |

## Rules worth knowing

- **One account.** The owner chooses an email and password on the Set up page the first time (from this computer,
  or with the setup code printed at start); after that every device signs in with them (`auth.needs_setup`,
  `auth.setup_owner`). There is no sign-up, no admin console and no plans. The code still keeps each account's
  things apart, which the tests check with extra accounts made by `tests/_signup.py`.
- **Who is asking** always comes from the session (`ctx.uid()`), never from the request body. Background threads
  set it themselves with `ctx.as_user(...)`.
- **Anything that changes what a user sees must call `ctx.bump()`**. The page polls `/api/sync`, which answers
  from memory when that user's counter has not moved.
- **Text from videos is untrusted**: it goes into prompts through `brain._safe` and out through `brain._text`.
- **Adding an AI provider**: add a row to `PROVIDERS` in `studio/ai.py`. If it speaks the OpenAI chat format that
  is all; otherwise add one function that returns `(parsed JSON, tokens in, tokens out)`.
- **Clips are rendered in a short temporary folder** and moved into place (`render.render_clip`): ffmpeg's caption
  step cannot open paths longer than 260 characters on Windows.
- **Secrets** are read from the environment or from files named by `*_FILE` settings. Never write a key, a real
  address or a personal path into a tracked file.
- **Pages** are React (`frontend/src`) in the "Light 3D" look (`frontend/src/shared/styles/light3d.css`): raised white cards with layered shadows on a soft
  blue-grey page, blue gradient buttons that press down, one blue accent. Motion uses the shared timing tokens,
  answers what the person did, animates only transform and opacity, plays an entrance once per item (never on a
  redraw), and is switched off under `prefers-reduced-motion`.
- **Every feature has its own button in the main menu** (`frontend/src/layout/navigation.ts`), with a route in `App.tsx`.
- **Heavy or optional models** (Whisper, local voices) are not in `requirements.txt`: they are installed with a command
  that Settings shows, and nothing is downloaded while a video waits.
- **Captions**: the AI follows `brain.CAPTION_RULES` and answers only the words it changes, each as
  `"number|new text"` tied to its word (so timing never drifts; exact words, never translated); the spelling style
  comes from `brain.caption_style` (no AI call). Words that already look finished skip the AI
  (`brain.needs_caption_ai`), and answers are reused per video (`studio/capcache.py`), so re-renders never pay twice.
- **Costs** recorded: every AI request is in `db.usage` with its video id, model, own-key flag and dollars at the
  price list; ElevenLabs dubs, fast-dub voices and cloud speech-to-text are in `db.media_usage` (`usage.media`).
- Comments and messages are written in plain language for people who do not program. Keep that tone.
