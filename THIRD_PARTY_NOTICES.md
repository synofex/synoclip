# Third-party notices

Syno Clips is made by Synofex and released under the MIT licence (see `LICENSE`). It uses work made by other people.
That work stays under its own licence, listed below. Last checked 2 December 2026 against `requirements.txt`,
`frontend/package-lock.json`, `Dockerfile` and the files in this folder.

How this list was made: Python packages were resolved with `pip install --dry-run` and their licences read from
PyPI; frontend packages come from `package-lock.json` (production packages only, nothing used only for building or
testing). Operating-system tools and the face model are listed from their projects' published licences and were not
scanned. Run the check again whenever `requirements.txt`, `package-lock.json` or the `Dockerfile` changes.

## Fonts (`studio/fonts/`)

Each font's licence text is in the same folder. The SIL Open Font License (OFL 1.1) lets the fonts be used,
bundled and embedded in videos; the fonts may not be sold on their own, and a changed font may not use a Reserved
Font Name.

| Font | Licence | Copyright holder (from its licence file) | Licence file |
|---|---|---|---|
| Alfa Slab One | OFL 1.1 | The Alfa Slab One Project Authors | `OFL-alfaslabone.txt` |
| Anton | OFL 1.1 | The Anton Project Authors | `OFL-anton.txt` |
| Archivo Black | OFL 1.1 | The Archivo Black Project Authors | `OFL-archivoblack.txt` |
| Bangers | OFL 1.1 | The Bangers Project Authors | `OFL-bangers.txt` |
| Barlow Condensed | OFL 1.1 | The Barlow Project Authors | `OFL-barlowcondensed.txt` |
| Bebas Neue | OFL 1.1 | Dharma Type | `OFL-bebasneue.txt` |
| Bungee | OFL 1.1 | The Bungee Project Authors | `OFL-bungee.txt` |
| DM Serif Display | OFL 1.1 | Adobe (as written in its file) | `OFL-dmserifdisplay.txt` |
| Kanit | OFL 1.1 | The Kanit Project Authors | `OFL-kanit.txt` |
| Lilita One | OFL 1.1 | Juan Montoreano | `OFL-lilitaone.txt` |
| Luckiest Guy | Apache 2.0 | see licence file | `LICENSE-luckiestguy.txt` |
| Noto Sans SC | OFL 1.1 | Adobe | `OFL-notosanssc.txt` |
| Paytone One | OFL 1.1 | The Paytone Project Authors | `OFL-paytoneone.txt` |
| Permanent Marker | Apache 2.0 | see licence file | `LICENSE-permanentmarker.txt` |
| Poppins | OFL 1.1 | The Poppins Project Authors | `OFL-poppins.txt` |
| Press Start 2P | OFL 1.1 | The Press Start 2P Project Authors | `OFL-pressstart2p.txt` |
| Righteous | OFL 1.1 | Brian J. Bonislawsky DBA Astigmatic | `OFL-righteous.txt` |
| Rubik Mono One | OFL 1.1 | The Rubik Project Authors | `OFL-rubikmonoone.txt` |
| Russo One | OFL 1.1 | Jovanny Lemonad | `OFL-russoone.txt` |
| Titan One | OFL 1.1 | Rodrigo Fuenzalida | `OFL-titanone.txt` |

`NotoSansSCSyno-Bold.ttf` is a changed copy of Noto Sans SC (Bold only, fewer characters) renamed "Noto Sans SC
Syno". The name does not use the Reserved Font Name "Source". The changes are described at the top of
`OFL-notosanssc.txt`.

## Machine-learning models

- Parakeet TDT 0.6B v3 (`nvidia/parakeet-tdt-0.6b-v3`) by NVIDIA, licensed under CC BY 4.0
  (https://creativecommons.org/licenses/by/4.0/). Used as the speech-to-text model on this computer (Settings,
  Models). Syno Clips uses the int8 ONNX export published at `istupakov/parakeet-tdt-0.6b-v3-onnx`, unchanged. It is
  downloaded with `python -m studio.local_asr fetch parakeet` and is not stored in this repository.
- YuNet face detector (`face_detection_yunet_2023mar.onnx`), from OpenCV Zoo
  (github.com/opencv/opencv_zoo, `models/face_detection_yunet`), published under the MIT licence. It is downloaded
  when the server first needs it and is not stored in this repository.

## Python packages (`requirements.txt` and what they install)

Packages marked * are listed directly in `requirements.txt`.

| Package | Version | Licence |
|---|---|---|
| annotated-doc | 0.0.7 | MIT |
| annotated-types | 0.8.0 | MIT |
| anyio | 4.16.0 | MIT |
| certifi | 2026.11.20 | MPL-2.0 |
| cffi | 2.1.1 | MIT-0 |
| click | 8.5.1 | BSD-3-Clause |
| colorama | 0.4.6 | BSD-3-Clause |
| fastapi * | 0.162.5 | MIT |
| filelock | 4.3.2 | MIT |
| flatbuffers | 25.12.19 | Apache-2.0 |
| fsspec | 2026.9.0 | BSD-3-Clause |
| greenlet | 3.5.6 | MIT AND PSF-2.0 |
| h11 | 0.16.0 | MIT |
| hf-xet | 1.8.0 | Apache-2.0 |
| httpcore | 1.0.9 | BSD-3-Clause |
| httpcore2 | 2.17.0 | BSD-3-Clause |
| httpx * | 0.28.1 | BSD-3-Clause |
| httpx2 | 2.17.0 | BSD-3-Clause |
| huggingface_hub | 2.5.0 | Apache-2.0 |
| idna | 3.20 | BSD-3-Clause |
| numpy * | 2.2.6 | BSD-3-Clause |
| onnx-asr * | 0.12.0 | MIT |
| onnxruntime | 1.32.0 | MIT |
| opencv-python-headless * | 5.0.0.93 | Apache-2.0 |
| opentelemetry-api | 1.45.3 | Apache-2.0 |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause |
| pillow * | 13.0.0 | MIT-CMU |
| protobuf | 7.36.2 | BSD-3-Clause |
| psycopg * | 3.3.9 | LGPL-3.0 |
| psycopg-binary * | 3.3.9 | LGPL-3.0 |
| pycparser | 3.12 | BSD-3-Clause |
| pydantic | 2.14.4 | MIT |
| pydantic_core | 2.50.5 | MIT |
| python-multipart * | 0.0.32 | Apache-2.0 |
| pyyaml | 6.0.4 | MIT |
| segno * | 1.6.1 | BSD-3-Clause |
| soundfile * | 0.14.0 | BSD-3-Clause |
| SQLAlchemy * | 2.0.57 | MIT |
| starlette | 1.10.0 | BSD-3-Clause |
| tqdm | 4.70.1 | MPL-2.0 AND MIT |
| truststore | 0.10.5 | MIT |
| typing-inspection | 0.4.5 | MIT |
| typing_extensions | 4.16.0 | PSF-2.0 |
| tzdata | 2026.6 | Apache-2.0 |
| uvicorn * | 0.54.0 | BSD-3-Clause |
| yt-dlp * | 2026.10.21 | Unlicense |
| yt-dlp-ejs * | 0.8.0 | Unlicense AND MIT AND ISC |

- The LGPL packages (`psycopg`, `psycopg-binary`) are used as unchanged libraries installed with `pip`.
- `tqdm` is under MPL-2.0 and MIT; it is used unchanged.
- Wheels such as `opencv-python-headless`, `numpy`, `pillow` and `soundfile` carry their own copies of native
  libraries (for example FFmpeg parts and libsndfile) under their own licences; those licence files are installed
  with the wheel in `site-packages`.

## Frontend packages (shipped in the website bundle)

Production packages from `frontend/package-lock.json`. All are MIT.

`react` 19.3.1, `react-dom` 19.3.1, `scheduler` 0.28.0, `react-router` 7.18.7, `react-router-dom` 7.18.7,
`@tanstack/react-query` 5.108.4, `@tanstack/query-core` 5.108.4, `cookie` 1.1.1, `set-cookie-parser` 2.7.3.

Packages used only to build and test the frontend (Vite, TypeScript, Vitest and others) are not shipped.

## Optional, installed only by whoever wants them

Not in `requirements.txt` and not in the Docker image unless asked for (`--build-arg WITH_WHISPER=1`). Settings,
Models shows the commands.

| Package or model | Used for | Licence |
|---|---|---|
| faster-whisper 1.2.1 | Whisper speech-to-text on this computer | MIT |
| CTranslate2 4.9.1 | runs the Whisper model | MIT |
| PyAV (`av`) 18.1.1 | reads audio for faster-whisper; carries its own FFmpeg libraries | BSD-3-Clause (FFmpeg parts LGPL) |
| tokenizers 0.23.3 | Whisper's text pieces | Apache-2.0 |
| Whisper models (OpenAI), as converted by Systran for faster-whisper | the speech model itself | MIT |

## Programs you may run beside Syno Clips (not part of it)

Syno Clips can talk to these over their own web address on your computer. They are separate programs, installed and
run by you; none of their code is included here, and their licences do not change Syno Clips' licence.

| Program | Used for | Licence |
|---|---|---|
| Ollama (ollama.com) and the model you pull with it | Events finding on this computer | Ollama: MIT; each model has its own licence (for example Llama 3.1: the Llama 3.1 Community License) |
| Kokoro-FastAPI (github.com/remsky/Kokoro-FastAPI) with the Kokoro-82M voice model | fast dub voices on this computer | Apache-2.0 (program and model) |
| Chatterbox TTS API (github.com/travisvn/chatterbox-tts-api) with Resemble AI's Chatterbox model | fast dub voices on this computer, with voice cloning | program: AGPL-3.0; model: MIT |

## Programs in the Docker image (not Python or npm)

Installed with `apt` or copied in by the `Dockerfile`. Licences are those of the projects and of the Debian
packages; they were not scanned.

| Program | Used for | Licence |
|---|---|---|
| FFmpeg (Debian build) | cutting, reframing, audio | LGPL 2.1+ with GPL parts enabled in the Debian build |
| poppler-utils | reading PDF files | GPL-2.0 or GPL-3.0 |
| antiword | reading old Word files | GPL-2.0 |
| Deno | JavaScript runtime that yt-dlp needs for YouTube | MIT |
| glib (`libglib2.0-0`) | library used by OpenCV | LGPL-2.1+ |
| Debian base image (`python:3.11-slim`) | operating system | many licences, see `/usr/share/doc` in the image |

These run as separate programs. They are not part of this repository: you install them yourself, or the `Dockerfile`
downloads them when you build the image. If you give a built image or any of these programs to someone else, the GPL
and LGPL terms apply: the licence text and the source code (or a written offer for it) must come with it.

## Services, not code

Speech, translation, voices and music use outside services (OpenAI, Google, ElevenLabs and others). Their terms
apply to what they produce. Music made with ElevenLabs may be used commercially only as their plan allows; check
their terms before relying on it. No music files are stored in this repository.

## Videos people bring

Videos that people upload or download by link belong to their owners. Using them is the user's responsibility;
this notice does not give anyone any right to them.
