# Contributing to Study Stream Dashboard

Contributions, bug reports, and feature ideas are welcome!

## Local Verification

1. Install Python dependencies:
   ```bash
   pip install -r requirements.txt
   ```
2. Run syntax checks and unit tests:
   ```bash
   python -m py_compile server.py timer.py config_store.py audio_controller.py process_manager.py chat_bot.py
   bash -n stream.sh
   python -m unittest discover -s tests -v
   ```
3. To test the full FFmpeg + FIFO audio pipeline locally, use Docker:
   ```bash
   cp .env.example .env
   docker compose up --build
   ```

## Guidelines

- Never commit `.env`, `config/`, OAuth tokens, or large media files.
- Keep `timer.py`, `config_store.py`, and `server.py` compatible with headless Alpine Linux containers.
- Add unit tests under `tests/` for new endpoints, timer behaviors, or config fields.
