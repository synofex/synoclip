# Syno Clips

Turn long videos and live streams into captioned vertical clips, ready to post. Free and open source (MIT): run it
on your own computer, with free models on your own machine or your own keys for cloud services.

Paste a YouTube, Twitch, Kick or Bilibili link (or upload a file) and Syno Clips finds the moments worth clipping,
cuts them to 9:16, adds word-by-word captions and a hook, and can post them to your connected accounts. It can also
record a creator's live stream and clip the highlights while the stream is still running.

## What it does

- **Clips from any video.** Hears the speech, finds the moments that would hold a stranger's attention, and renders
  each one with captions.
- **Live clipping.** Records a stream and clips as it happens, using loudness, chat activity and the transcript.
- **Workspaces per creator.** Channels, clip settings, posting rules and an activity log for each creator you clip.
- **Posting.** Connect YouTube, Instagram, TikTok, Facebook and Bilibili, then queue or auto-post finished clips,
  with spacing and daily caps (see [docs/CONNECT-PLATFORMS.md](docs/CONNECT-PLATFORMS.md)).
- **Video editor and dubbing.** Edit a long video or a finished clip, and dub it into other languages.
- **Free by default.** Speech to text and moment finding can run on your own computer, with no key and no cost.

## Quick start

You need Python 3.11 or newer, Node.js 22 or newer, and `ffmpeg` and [Deno](https://deno.com) on your PATH (Deno is for
YouTube links).

```bash
git clone https://github.com/synofex/synoclip.git
cd synoclip
pip install -r requirements.txt
npm --prefix frontend ci
npm --prefix frontend run build
python -m studio.fetch_model
python -m studio.server
```

Open http://127.0.0.1:8765 on the same computer. The first time, the **Set up** page asks for an email and a
password: that is the one account of this Syno Clips. Then open **Settings, Models** and choose how speech is heard
and how moments are found (next section).

### With Docker

No Python, Node.js or ffmpeg needed on your computer, only Docker:

```bash
git clone https://github.com/synofex/synoclip.git
cd synoclip
docker compose -f docker-compose.local.yml up -d --build
docker compose -f docker-compose.local.yml logs app | grep "setup code"
```

Open http://localhost:8765/setup and enter the setup code it printed. Everything is kept in the Docker volume `syno-clips-data`. The commands
for the speech models start with `docker compose -f docker-compose.local.yml exec app ...` (see
[`docker-compose.local.yml`](docker-compose.local.yml)).

### Opening it from your phone or another computer

Start it so the network can reach it (`SYNOFEX_HOST=0.0.0.0`, or `SYNOFEX_BIND_ADDR=0.0.0.0` with Docker) and open
`http://<this computer's address>:8765` on the other device. It asks for the email and password chosen at set-up.
There is no sign-up and no second account. If the Set up page was not done yet, it can be done from another device
only with the setup code the server prints when it starts. Syno Clips is made for your own computer and
network: do not put it on the open internet.

## Settings, Models

### Speech to text model

| Choice | What it is | How to get it ready |
|---|---|---|
| **Parakeet** (free, on this computer) | NVIDIA Parakeet TDT 0.6B v3: English and 24 European languages, not Hindi or Urdu. About 670 MB | `python -m studio.local_asr fetch parakeet` |
| **Whisper** (free, on this computer) | OpenAI Whisper through faster-whisper: about 100 languages, Hindi and Urdu too. Slower on a processor | `pip install faster-whisper` then `python -m studio.local_asr fetch whisper small` (sizes: tiny, base, small, medium, large-v3-turbo) |
| **Your own provider key** | Groq, OpenAI or xAI in the cloud: fast, paid to that service | Paste the key, choose the model, press Test |

With Docker the commands run inside the app:
`docker compose -f docker-compose.local.yml exec app python -m studio.local_asr fetch parakeet`. Whisper is not in the
image unless you build it in: set `WITH_WHISPER=1` in `.env`, run
`docker compose -f docker-compose.local.yml up -d --build`, then
`docker compose -f docker-compose.local.yml exec app python -m studio.local_asr fetch whisper small`.

Models are downloaded once into the data folder (`data/models/stt/`), never while a video waits. YouTube videos
usually need none of this: YouTube's own transcript is read first.

### Events finding

How the moments worth clipping are found, and who writes their hooks and titles:

| Choice | What it is |
|---|---|
| **Auto without AI** (free) | Moments are picked by loudness, speaking pace, key phrases and strong openings |
| **Ollama** (free, on this computer) | Install from https://ollama.com, run `ollama pull llama3.1`, enter the model id and press Save, then Test. With Docker use the address `http://host.docker.internal:11434/v1` |
| **Your own provider key** | Gemini, OpenAI, Grok, Groq, OpenRouter, Claude or any OpenAI-compatible service |

The same can go in `.env` instead (what is saved in Settings wins):

```ini
SYNOFEX_AI_PROVIDER=gemini
SYNOFEX_AI_MODELS=gemini-2.5-flash
SYNOFEX_AI_KEY=your-key-here
SYNOFEX_LOCAL_STT=parakeet
```

## The other Settings

- **Integrations**: the accounts clips are posted to, Discord and Telegram alerts, API keys, webhooks and AI
  assistants.
- **Proxies**: a proxy for YouTube when YouTube refuses this computer, and proxies in other countries for channels
  YouTube blocks in yours.
- **Dubbing**: an ElevenLabs key (the speaker's own voice), a paid voice service for the fast dub, or a free voice on
  this computer. Kokoro: `docker run -d -p 8880:8880 ghcr.io/remsky/kokoro-fastapi-cpu:latest`, then address
  `http://127.0.0.1:8880/v1`, model `kokoro`, no key. Chatterbox (copies a voice) is described on the page.
- **Sounds**: the sound effects and music clips may use.
- **Stream highlights**: how a stream's replay is scored, trimmed and kept.
- **Usage**: storage, live streams and videos.
- **Account**: the email, a new password, and signing out.

## Settings in `.env`

[`.env.example`](.env.example) lists every setting with a short explanation. The ones that matter first:

| Setting | What it is for |
|---|---|
| `SYNOFEX_AI_PROVIDER`, `SYNOFEX_AI_MODELS`, `SYNOFEX_AI_KEY` | Events finding (or set it in Settings, Models) |
| `SYNOFEX_LOCAL_STT`, `SYNOFEX_WHISPER_MODEL` | The speech model on this computer: `parakeet` or `whisper` |
| `SYNOFEX_STT_PROVIDER`, `SYNOFEX_STT_MODEL`, `SYNOFEX_STT_KEY` | Speech to text in the cloud (Groq, OpenAI or xAI) |
| `SYNOFEX_HOST`, `SYNOFEX_PORT` | Where the server listens (default `127.0.0.1:8765`) |
| `SYNOFEX_DATA` | Where videos, clips, models and the database are kept (default `./data`) |

`.env`, the `secrets/` folder and all data are ignored by git. Keep keys there, never in the code.

## How it is built

| Part | What it is |
|---|---|
| `studio/` | The server: FastAPI, the clip pipeline, live recording, posting |
| `studio/ai.py` | The only file that talks to an AI service. Add a provider here |
| `studio/local_asr.py` | Parakeet and Whisper on this computer |
| `frontend/` | The app (React, built with Vite) |
| `tests/` | Tests that run against a throwaway copy of the app |
| `Dockerfile`, `docker-compose.local.yml` | Running it with Docker |

[AGENTS.md](AGENTS.md) is a short map of the code for contributors and AI coding assistants.

## Updating

Run these in the Syno Clips folder, then restart it:

```bash
git pull
pip install -r requirements.txt
npm --prefix frontend ci
npm --prefix frontend run build
```

With Docker: `git pull`, then `docker compose -f docker-compose.local.yml up -d --build`.

Your `.env`, keys, models and clips are not touched. Without Docker, the dashboard shows a notice when a newer version
is out (it asks GitHub every few hours); set `SYNOFEX_UPDATE_CHECK=0` to turn the check off.

## Tests

```bash
python tests/run.py
cd frontend && npm ci && npx tsc -p tsconfig.app.json --noEmit && npx vitest run
```

The first starts a copy of the app on a spare port with an empty temporary data folder and runs the tests against
it. It needs no keys and never touches real data.

## Security

- There is one account. Passwords are stored only as salted scrypt hashes; sessions are random tokens stored
  hashed, in HTTP-only cookies.
- The first set-up is allowed only from this computer, or with the setup code the server prints when it starts.
- Syno Clips only answers to its own address and refuses changes sent by other websites.
- Only known video sites are fetched, and text from videos is treated as data when it is shown to the AI.
- API keys are stored only as hashes. Webhooks go only to public `https` addresses.
- Found a problem? Please report it privately through the repository's security advisories instead of opening a
  public issue.

## Using it responsibly

Clip videos you made, or have permission to use. You are responsible for the rights to what you download, clip and
post, and for following the terms of the sites you fetch from and post to.

## Contributing

Bug reports, ideas and pull requests are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md) and the
[Code of Conduct](CODE_OF_CONDUCT.md).

## Licence

MIT, Copyright (c) 2026 Synofex. See [LICENSE](LICENSE). The fonts, libraries and models it uses are under their own
licences; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
