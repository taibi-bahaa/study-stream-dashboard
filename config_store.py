"""
config_store.py — Thread-safe JSON configuration persistence (Phase 4).

Added: break_video, alert_sound, alert_volume, overlay_channel_name,
overlay_channel_position, overlay_channel_fontsize, overlay_social,
overlay_social_position, overlay_social_fontsize.
"""

import json
import os
import threading

CONFIG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'config')
CONFIG_FILE = os.path.join(CONFIG_DIR, 'settings.json')

DEFAULTS = {
    'youtube_stream_key': '',
    'study_duration_minutes': 50,
    'break_duration_minutes': 10,
    'stream_duration_hours': 11,
    'stream_duration_minutes': 59,
    'infinite_mode': False,
    'font_size': 72,
    'font_color': 'white',
    'timer_position_y': 100,
    'timer_border_width': 2,
    'timer_border_color': 'black',
    # Stream Mixer
    'primary_video': 'loop.mp4',
    'primary_audio': 'rain.mp3',
    'audio_volume': 100,
    # Break Mode
    'break_video': '',            # Empty = same as primary_video
    'break_audio': '',            # Empty = 100% silence
    # Alert
    'alert_sound': 'message-alert.mp3',
    # Text Overlays
    'overlay_channel_name': '',
    'overlay_channel_position': 'bottom-left',
    'overlay_channel_fontsize': 24,
    'overlay_social': '',
    'overlay_social_position': 'bottom-right',
    'overlay_social_fontsize': 20,
    # Session counter overlay
    'overlay_session_enabled': True,
    'overlay_session_position': 'top-right',
    'overlay_session_fontsize': 36,
    'overlay_session_color': 'white',
    # Chat Bot
    'bot_enabled': False,
    'bot_study_message': '📖 Time for {study} minute Focus Round, let\'s keep it up!',
    'bot_break_message': '☕ Time for a {break} minute break! Stretch your legs!',
    'bot_pin_message': '📚 StudyWithMe Commands: !study to check-in | !stop to save | !time to see your hours',
    # Ko-fi Tipping
    'kofi_enabled': False,
    'kofi_link': '',
    # Tip overlay (shown during break)
    'tip_overlay_enabled': True,
    'tip_overlay_position': 'bottom-left',
    'tip_overlay_fontsize': 28,
    'tip_overlay_color': '#06b6d4',
}


class ConfigStore:
    """Thread-safe JSON configuration manager."""

    def __init__(self):
        self._lock = threading.Lock()
        os.makedirs(CONFIG_DIR, exist_ok=True)
        if not os.path.exists(CONFIG_FILE):
            self._seed_defaults()

    def _seed_defaults(self):
        config = DEFAULTS.copy()
        env_key = os.environ.get('YOUTUBE_STREAM_KEY', '')
        if env_key:
            config['youtube_stream_key'] = env_key
        self._write(config)
        print(f"[ConfigStore] Default config created: {CONFIG_FILE}", flush=True)

    def _write(self, config):
        with open(CONFIG_FILE, 'w') as f:
            json.dump(config, f, indent=2)

    def load(self):
        with self._lock:
            try:
                with open(CONFIG_FILE, 'r') as f:
                    data = json.load(f)
                merged = DEFAULTS.copy()
                merged.update(data)
                return merged
            except (json.JSONDecodeError, FileNotFoundError, IOError) as e:
                print(f"[ConfigStore] Warning: {e}", flush=True)
                return DEFAULTS.copy()

    def save(self, config):
        with self._lock:
            self._write(config)

    def update(self, updates):
        with self._lock:
            try:
                with open(CONFIG_FILE, 'r') as f:
                    config = json.load(f)
            except (json.JSONDecodeError, FileNotFoundError, IOError):
                config = DEFAULTS.copy()
            config.update(updates)
            self._write(config)
            return config
