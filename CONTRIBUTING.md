# Contributing to Syno Clips

Thanks for helping. Syno Clips is open source under the MIT licence (see `LICENSE`). Anyone may use it, change it
and share it. Contributions are welcome: bug reports, ideas, fixes, translations and new features.

Everyone taking part is expected to follow the [Code of Conduct](CODE_OF_CONDUCT.md). Report unacceptable behaviour
to support@synofex.com.

## Reporting a bug or asking for a feature

Open an issue and include:

- what you did, what you expected, and what happened instead;
- your operating system, how you run Syno Clips (Docker or `python -m studio.server`), and its version;
- the lines from the server's log around the problem (remove any keys or passwords first).

Never put an API key, a password, a cookie or a private video link in an issue.

## Making a change

1. Fork the repository and make a branch for your change.
2. Set it up as in `README.md`. `AGENTS.md` is a short map of where things are.
3. Make your change. Keep comments and messages in plain words for people who do not program.
4. Run the tests before and after:
   - server: `python tests/run.py`
   - app: `cd frontend && npm ci && npx tsc -p tsconfig.app.json --noEmit && npx vitest run`
5. Open a pull request that says what changed and why, and how you checked it.

## Adding a library, a model or a font

Say what it is, why it is needed and what licence it has. Only add things whose licence allows free use, changing
and sharing (MIT, BSD, Apache 2.0, OFL, CC0, CC BY and similar), and add them to `THIRD_PARTY_NOTICES.md`.
Large or optional models (Whisper, local voices) are not added to `requirements.txt`: they are installed with a
command that the Settings page shows.

## Licence of your contribution

By sending a pull request you agree that your contribution is licensed under the same MIT licence as the rest of
Syno Clips.
