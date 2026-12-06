# Study Stream Dashboard

[![CI](https://github.com/taibi-bahaa/study-stream-dashboard/actions/workflows/ci.yml/badge.svg)](https://github.com/taibi-bahaa/study-stream-dashboard/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Docker](https://img.shields.io/badge/Docker-Alpine%20%2B%20FFmpeg-2496ED?logo=docker&logoColor=white)](Dockerfile)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](requirements.txt)

**Self-hosted headless 24/7 "Study With Me" YouTube livestream studio in Docker.**

Run a continuous or timed Pomodoro livestream directly from a lightweight Linux VPS — complete with a live web control center, FIFO-piped mode-aware audio (ambient study sound, break audio or silence, transition alert chimes, hot-reloadable volume), dual Study/Break video switching, live FFmpeg `drawtext` overlays, a YouTube Live chat bot with Superchat alerts, and Ko-fi donation overlays.

> **Demo video coming soon** — once recorded, a walkthrough of the web control center, Study/Break preview generator, and live RTMP pipeline will be linked here.

---

## Features

- **Web Control Center (`server.py` + `static/index.html`):** Real-time WebSocket telemetry & log viewer (`Flask-SocketIO`), password/email session auth, live stream start/stop/restart, and a 5-second Study & Break FFmpeg preview generator.
- **Mode-Aware FIFO Audio Pipeline (`audio_controller.py`):** Streams raw PCM into a Linux named pipe (`/tmp/audio_pipe`) consumed by FFmpeg — seamlessly switches between Study ambient audio, Break audio (or silence), and 3-second transition alert chimes, with 5-second live volume hot-reloading.
- **Drift-Free Pomodoro Daemon (`timer.py`):** Supports custom Study/Break durations, fixed stream lengths or **24/7 infinite mode**, session counter (`1/12`), and automatic state persistence (`config/timer_state.json`) so restarts resume where you left off.
- **Dual Video Segment Switcher (`stream.sh`):** Optionally plays a separate loop video during Break rounds while keeping overlays synced via atomic text files (`status.txt`, `mode.txt`, `session.txt`, `tip_overlay.txt`).
- **Large Media Manager:** Upload videos (`.mp4`, `.webm`), audio (`.mp3`, `.wav`, `.ogg`), and fonts (`.ttf`, `.otf`) up to **2 GB** with upload speed/ETA tracking.
- **Crash-Safe Process Management (`process_manager.py`):** Runs the stream pipeline in an isolated POSIX process group (`os.setsid` / `os.killpg`) for zero zombie FFmpeg processes, plus a 60-second stalled-output watchdog.
- **YouTube Chat Bot & Tipping (`chat_bot.py`):** Posts Study/Break transition announcements via YouTube Data API (OAuth2), reads live chat via `pytchat` with zero API quota for Superchat detection, and accepts **Ko-fi webhooks** (`/api/webhook/kofi`) to display live on-screen thank-you overlays.

---

## Architecture

```text
┌────────────────────────────────────────────────────────────────────┐
│  Flask + SocketIO Control Center (server.py — Port 8080)           │
│  • Auth, Media Uploads (2 GB), Settings Store, Preview Generator   │
│  • ProcessManager (os.setsid / os.killpg + 60s Stall Watchdog)     │
└───────────────────────────────┬────────────────────────────────────┘
                                │ spawns process group
                                ▼
┌────────────────────────────────────────────────────────────────────┐
│  Stream Orchestrator (stream.sh)                                   │
│                                                                    │
│  ┌──────────────────┐   status.txt / session.txt    ┌───────────┐  │
│  │ timer.py         │ ────────────────────────────► │           │  │
│  │ Pomodoro Daemon  │   mode.txt (STUDY/BREAK/ALERT)│  FFmpeg   │  │
│  └────────┬─────────┘ ───────────┐                  │  RTMP     │──┼──► YouTube Live
│           │                      ▼                  │  Encoder  │  │
│           │         ┌──────────────────────┐  PCM   │           │  │
│           │         │ audio_controller.py  │ ──────►│           │  │
│           │         │ (/tmp/audio_pipe)    │  FIFO  └───────────┘  │
│           │         └──────────────────────┘             ▲         │
│           ▼                                              │         │
│  ┌──────────────────┐   tip_overlay.txt                  │         │
│  │ chat_bot.py      │ ───────────────────────────────────┘         │
│  │ pytchat + OAuth2 │   (+ /api/webhook/kofi)                      │
│  └──────────────────┘                                              │
└────────────────────────────────────────────────────────────────────┘
```

---

## Quick Start (Docker — Recommended)

Because the audio pipeline uses Linux named pipes (`os.mkfifo`) and POSIX process groups (`os.setsid` / `os.killpg`), Docker is the recommended deployment target on any VPS or local machine.

### 1. Clone and configure environment

```bash
git clone https://github.com/taibi-bahaa/study-stream-dashboard.git
cd study-stream-dashboard
cp .env.example .env
```

Edit `.env` with your credentials:

```env
YOUTUBE_STREAM_KEY=xxxx-xxxx-xxxx-xxxx-xxxx
ADMIN_EMAIL=admin@example.com
DASHBOARD_PASSWORD=choose-a-strong-password
SECRET_KEY=generate-a-long-random-secret-key
```

### 2. Launch with Docker Compose

```bash
docker compose up -d --build
```

Open the web dashboard at **`http://localhost:8083`** (mapped from container port `8080`).

### 3. Upload media assets

In the dashboard's **Media** tab, upload:
1. A study background loop video (default filename: `loop.mp4`, or select any uploaded `.mp4` in the Stream Mixer).
2. An ambient audio track (e.g., `rain.mp3`).
3. A TrueType/OpenType font named `font.ttf` (used by FFmpeg `drawtext` for timer and text overlays).
4. *(Optional)* A transition alert chime (e.g., `message-alert.mp3`) and a separate break video/audio track.

Click **Preview** to generate 5-second Study and Break clips and verify your overlay positions, then click **Start Stream**.

---

## Optional Integrations

### YouTube Live Chat Bot
1. Create an OAuth 2.0 Web Client in Google Cloud Console with the **YouTube Data API v3** enabled.
2. Add `<your-dashboard-url>/api/auth/youtube/callback` as an Authorized Redirect URI.
3. Set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in `.env` and restart the container.
4. Click **Authorize YouTube Bot** in the dashboard settings and toggle **Chat Bot** on.

### Ko-fi Tip Overlay Webhook
1. Set `KOFI_VERIFICATION_TOKEN` in `.env` to match the verification token in your Ko-fi webhook settings.
2. Point your Ko-fi webhook URL to `https://<your-domain>/api/webhook/kofi`.
3. Incoming donations automatically display a 45-second thank-you overlay on stream.

---

## Configuration Reference

| Environment Variable | Required | Description |
| :--- | :--- | :--- |
| `YOUTUBE_STREAM_KEY` | Yes* | YouTube Live RTMP stream key (*can also be set in the UI*) |
| `DASHBOARD_PASSWORD` | Yes | Login password for the web dashboard |
| `SECRET_KEY` | Yes | Flask session signing secret |
| `ADMIN_EMAIL` | No | If set, login requires both email and password |
| `GOOGLE_CLIENT_ID` | No | Google OAuth2 client ID for YouTube Live Chat Bot |
| `GOOGLE_CLIENT_SECRET` | No | Google OAuth2 client secret for YouTube Live Chat Bot |
| `KOFI_VERIFICATION_TOKEN` | No | Shared verification token for `/api/webhook/kofi` |

---

## Running Tests

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v
```

---

## License

[MIT](LICENSE) © 2026 Bahaa Taibi
