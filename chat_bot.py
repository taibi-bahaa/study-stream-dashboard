"""
chat_bot.py — YouTube Live Chat Bot daemon.

Lightweight background process that:
  1. Monitors mode.txt for STUDY↔BREAK transitions and posts messages
  2. Reads live chat via pytchat (zero API quota)
  3. Detects superchats and writes tip overlay
  4. Pins a welcome message with available commands

Requires OAuth2 tokens in config/youtube_tokens.json for posting.
Reading chat (pytchat) requires NO authentication.
"""

import argparse
import json
import os
import signal
import sys
import time
import threading

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
MODE_FILE = 'mode.txt'
TIP_OVERLAY_FILE = 'tip_overlay.txt'
TIP_OVERLAY_TMP = 'tip_overlay.tmp'
CONFIG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'config')
TOKEN_FILE = os.path.join(CONFIG_DIR, 'youtube_tokens.json')

POLL_INTERVAL = 1        # Mode check every 1s
CHAT_INTERVAL = 2        # Chat read every 2s
TIP_DISPLAY_SECS = 45    # How long to show a tip on screen


def atomic_write(filepath, tmppath, content):
    """Write content atomically via tmp rename."""
    with open(tmppath, 'w', encoding='utf-8') as f:
        f.write(content)
    os.replace(tmppath, filepath)


def read_mode():
    """Read mode.txt and return the raw mode string."""
    try:
        with open(MODE_FILE, 'r') as f:
            return f.read().strip()
    except (FileNotFoundError, IOError):
        return 'STUDY'


def get_base_mode(raw):
    """Extract STUDY or BREAK from raw mode (e.g. ALERT_STUDY → STUDY)."""
    if 'STUDY' in raw:
        return 'STUDY'
    elif 'BREAK' in raw:
        return 'BREAK'
    return raw


# ---------------------------------------------------------------------------
# YouTube API helpers
# ---------------------------------------------------------------------------

def load_youtube_service():
    """Build an authenticated YouTube Data API service, or None."""
    if not os.path.exists(TOKEN_FILE):
        print("[Bot] No YouTube tokens found. Chat posting disabled.", flush=True)
        return None
    try:
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build
        from google.auth.transport.requests import Request

        creds = Credentials.from_authorized_user_file(TOKEN_FILE)
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            # Save refreshed token
            with open(TOKEN_FILE, 'w') as f:
                f.write(creds.to_json())
        return build('youtube', 'v3', credentials=creds, cache_discovery=False)
    except Exception as e:
        print(f"[Bot] Failed to build YouTube service: {e}", flush=True)
        return None


def get_live_chat_id(youtube):
    """Find the liveChatId for the currently active live broadcast."""
    if not youtube:
        return None
    try:
        resp = youtube.liveBroadcasts().list(
            part='snippet',
            broadcastStatus='active',
            broadcastType='all',
        ).execute()
        items = resp.get('items', [])
        if items:
            chat_id = items[0]['snippet']['liveChatId']
            title = items[0]['snippet']['title']
            print(f"[Bot] Found active broadcast: '{title}' → chatId: {chat_id[:20]}...", flush=True)
            return chat_id
        else:
            print("[Bot] No active broadcast found.", flush=True)
            return None
    except Exception as e:
        print(f"[Bot] Error getting live broadcasts: {e}", flush=True)
        return None


def send_chat_message(youtube, live_chat_id, message):
    """Post a text message to the live chat."""
    if not youtube or not live_chat_id:
        print(f"[Bot] (dry) Would send: {message}", flush=True)
        return
    try:
        youtube.liveChatMessages().insert(
            part='snippet',
            body={
                'snippet': {
                    'liveChatId': live_chat_id,
                    'type': 'textMessageEvent',
                    'textMessageDetails': {
                        'messageText': message,
                    },
                },
            },
        ).execute()
        print(f"[Bot] ✅ Sent: {message[:60]}", flush=True)
    except Exception as e:
        print(f"[Bot] ❌ Send failed: {e}", flush=True)


# ---------------------------------------------------------------------------
# Tip overlay
# ---------------------------------------------------------------------------

_tip_timer = None


def show_tip_overlay(donor_name, amount, currency=''):
    """Write a thank-you message to tip_overlay.txt for FFmpeg drawtext."""
    global _tip_timer
    text = f"🎉 Thank you {donor_name}!"
    if amount:
        text += f" ({currency}{amount})"
    atomic_write(TIP_OVERLAY_FILE, TIP_OVERLAY_TMP, text)
    print(f"[Bot] Tip overlay: {text}", flush=True)

    # Auto-clear after TIP_DISPLAY_SECS
    if _tip_timer:
        _tip_timer.cancel()
    _tip_timer = threading.Timer(TIP_DISPLAY_SECS, clear_tip_overlay)
    _tip_timer.daemon = True
    _tip_timer.start()


def clear_tip_overlay():
    """Clear the tip overlay file."""
    atomic_write(TIP_OVERLAY_FILE, TIP_OVERLAY_TMP, '')


# ---------------------------------------------------------------------------
# Chat reader (pytchat) — runs in a background thread
# ---------------------------------------------------------------------------

def chat_reader_thread(video_id, youtube, live_chat_id, cfg):
    """Read live chat using pytchat. Detect superchats."""
    try:
        import pytchat
    except ImportError:
        print("[Bot] pytchat not installed. Chat reading disabled.", flush=True)
        return

    print(f"[Bot] Starting chat reader for video: {video_id}", flush=True)

    while True:
        try:
            chat = pytchat.create(video_id=video_id)
            print("[Bot] pytchat connected.", flush=True)

            while chat.is_alive():
                for c in chat.get().sync_items():
                    # Superchat detection
                    if hasattr(c, 'amountValue') and c.amountValue:
                        amount_str = getattr(c, 'amountString', str(c.amountValue))
                        print(f"[Bot] 💰 Superchat from {c.author.name}: {amount_str}", flush=True)
                        show_tip_overlay(c.author.name, amount_str)
                        # Auto-reply
                        reply = f"🎉 Thank you so much {c.author.name} for the {amount_str} Superchat! 🙏"
                        send_chat_message(youtube, live_chat_id, reply)

                time.sleep(CHAT_INTERVAL)

            print("[Bot] Chat stream ended. Reconnecting in 10s...", flush=True)
        except Exception as e:
            print(f"[Bot] Chat reader error: {e}. Retrying in 10s...", flush=True)

        time.sleep(10)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description='YouTube Chat Bot')
    parser.add_argument('--config', default='config/settings.json')
    args = parser.parse_args()

    # Load config
    try:
        with open(args.config) as f:
            cfg = json.load(f)
    except Exception:
        cfg = {}

    if not cfg.get('bot_enabled', False):
        print("[Bot] Bot is disabled in config. Exiting.", flush=True)
        # Stay alive but idle (so stream.sh doesn't see a crash)
        signal.pause()
        return

    study_min = cfg.get('study_duration_minutes', 50)
    break_min = cfg.get('break_duration_minutes', 10)
    study_msg = cfg.get('bot_study_message', '📖 Focus time!').replace('{study}', str(study_min)).replace('{break}', str(break_min))
    break_msg = cfg.get('bot_break_message', '☕ Break time!').replace('{study}', str(study_min)).replace('{break}', str(break_min))
    pin_msg = cfg.get('bot_pin_message', '')
    kofi_link = cfg.get('kofi_link', '')

    # Initialize tip overlay as empty
    clear_tip_overlay()

    # Build YouTube service
    youtube = load_youtube_service()
    live_chat_id = None

    # Wait for stream to be live before getting chatId
    # (give stream.sh time to connect to YouTube)
    print("[Bot] Waiting 15s for stream to go live...", flush=True)
    time.sleep(15)

    if youtube:
        live_chat_id = get_live_chat_id(youtube)

        # Retry a few times if not found yet
        for attempt in range(3):
            if live_chat_id:
                break
            print(f"[Bot] Retrying chat ID lookup ({attempt+2}/4)...", flush=True)
            time.sleep(10)
            live_chat_id = get_live_chat_id(youtube)

    # Pin the welcome message
    if live_chat_id and pin_msg:
        full_pin = pin_msg
        if kofi_link:
            full_pin += f" | ☕ Support: {kofi_link}"
        send_chat_message(youtube, live_chat_id, full_pin)

    # Start chat reader in background thread (for superchat detection)
    if live_chat_id and youtube:
        # Extract video ID from the broadcast
        try:
            resp = youtube.liveBroadcasts().list(
                part='id',
                broadcastStatus='active',
                broadcastType='all',
            ).execute()
            video_id = resp['items'][0]['id']
            reader = threading.Thread(
                target=chat_reader_thread,
                args=(video_id, youtube, live_chat_id, cfg),
                daemon=True,
                name='chat-reader',
            )
            reader.start()
        except Exception as e:
            print(f"[Bot] Could not start chat reader: {e}", flush=True)

    # Graceful shutdown
    def shutdown(sig, frame):
        clear_tip_overlay()
        print("[Bot] Shutting down.", flush=True)
        sys.exit(0)
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    # -----------------------------------------------------------------------
    # Main loop: watch mode.txt for transitions and post messages
    # -----------------------------------------------------------------------
    last_base_mode = None
    print("[Bot] Mode watcher started.", flush=True)

    while True:
        raw = read_mode()
        base = get_base_mode(raw)

        # Detect transition
        if last_base_mode is not None and base != last_base_mode:
            if base == 'BREAK':
                send_chat_message(youtube, live_chat_id, break_msg)
            elif base == 'STUDY':
                send_chat_message(youtube, live_chat_id, study_msg)

        last_base_mode = base
        time.sleep(POLL_INTERVAL)


if __name__ == '__main__':
    main()
