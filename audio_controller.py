"""
audio_controller.py — FIFO-based audio pipeline for mode-aware streaming.

Creates a Linux named pipe (FIFO) at /tmp/audio_pipe that FFmpeg reads
as its audio source. Dynamically outputs:
  - STUDY mode:  Rain/ambient audio (decoded via streaming FFmpeg subprocess)
  - BREAK mode:  Break audio (if configured) or 100% silence
  - ALERT:       Alert sound clip (3 seconds max, pre-decoded into memory)

The pipe's natural backpressure synchronizes output rate with FFmpeg's
consumption rate — no explicit timing needed.

Handles FFmpeg restarts (broken pipe) by reopening the FIFO automatically.
"""

import argparse
import json
import os
import signal
import subprocess
import sys
import time

FIFO_PATH = '/tmp/audio_pipe'
MODE_FILE = 'mode.txt'

SAMPLE_RATE = 44100
CHANNELS = 2
BYTES_PER_SAMPLE = 2
BYTES_PER_SECOND = SAMPLE_RATE * CHANNELS * BYTES_PER_SAMPLE  # 176,400
CHUNK_SIZE = 8820  # 50ms of stereo 16-bit audio
SILENCE = b'\x00' * CHUNK_SIZE
ALERT_MAX_SECONDS = 3


def decode_full(filepath, volume_factor=1.0, max_seconds=None):
    """Decode an entire audio file to raw PCM (for small files like alerts)."""
    cmd = [
        'ffmpeg', '-v', 'error',
        '-i', filepath,
        '-af', f'volume={volume_factor}',
        '-f', 's16le', '-ar', str(SAMPLE_RATE), '-ac', str(CHANNELS),
    ]
    if max_seconds:
        cmd.extend(['-t', str(max_seconds)])
    cmd.append('pipe:1')

    result = subprocess.run(cmd, capture_output=True)
    if result.returncode != 0:
        print(f"[AudioCtrl] Error decoding {filepath}: {result.stderr.decode()[:200]}", flush=True)
        return b''
    return result.stdout


def start_decoder(filepath, volume_factor=1.0):
    """Start a streaming FFmpeg decoder subprocess (infinite loop)."""
    cmd = [
        'ffmpeg', '-v', 'error',
        '-stream_loop', '-1',
        '-i', filepath,
        '-af', f'volume={volume_factor}',
        '-f', 's16le', '-ar', str(SAMPLE_RATE), '-ac', str(CHANNELS),
        'pipe:1',
    ]
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


def read_mode():
    """Read the current mode from mode.txt (written by timer.py)."""
    try:
        with open(MODE_FILE, 'r') as f:
            return f.read().strip()
    except (FileNotFoundError, IOError):
        return 'STUDY'


def main():
    parser = argparse.ArgumentParser(description='FIFO Audio Controller')
    parser.add_argument('--config', default='config/settings.json')
    args = parser.parse_args()

    # Load config
    try:
        with open(args.config) as f:
            cfg = json.load(f)
    except Exception:
        cfg = {}

    primary_audio = cfg.get('primary_audio', 'rain.mp3')
    break_audio = cfg.get('break_audio', '')
    alert_sound = cfg.get('alert_sound', 'message-alert.mp3')
    volume = cfg.get('audio_volume', 100) / 100.0

    audio_path = os.path.join('media', primary_audio)
    break_audio_path = os.path.join('media', break_audio) if break_audio else ''
    alert_path = os.path.join('media', alert_sound)

    # Validate files
    if not os.path.exists(audio_path):
        print(f"[AudioCtrl] FATAL: Audio file not found: {audio_path}", flush=True)
        sys.exit(1)

    # Decode alert sound into memory (small file, ~181KB)
    alert_pcm = b''
    if os.path.exists(alert_path):
        print(f"[AudioCtrl] Decoding alert: {alert_path}", flush=True)
        alert_pcm = decode_full(alert_path, volume_factor=1.0, max_seconds=ALERT_MAX_SECONDS)
        print(f"[AudioCtrl] Alert: {len(alert_pcm)} bytes ({len(alert_pcm)/BYTES_PER_SECOND:.1f}s)", flush=True)
    else:
        print(f"[AudioCtrl] Warning: Alert file not found: {alert_path}", flush=True)

    # Start streaming decoder for the main audio
    print(f"[AudioCtrl] Starting study decoder: {audio_path} (volume: {volume:.2f}x)", flush=True)
    decoder = start_decoder(audio_path, volume)

    # Start streaming decoder for break audio (if configured)
    break_decoder = None
    if break_audio_path and os.path.exists(break_audio_path):
        print(f"[AudioCtrl] Starting break decoder: {break_audio_path} (volume: {volume:.2f}x)", flush=True)
        break_decoder = start_decoder(break_audio_path, volume)
    else:
        if break_audio:
            print(f"[AudioCtrl] Warning: Break audio not found: {break_audio_path}", flush=True)
        print(f"[AudioCtrl] Break mode: {'break audio' if break_decoder else 'silence'}", flush=True)

    # Create FIFO
    if os.path.exists(FIFO_PATH):
        os.remove(FIFO_PATH)
    os.mkfifo(FIFO_PATH)
    print(f"[AudioCtrl] FIFO created: {FIFO_PATH}", flush=True)

    # Signal handler for clean shutdown
    def cleanup(sig=None, frame=None):
        print("[AudioCtrl] Shutting down...", flush=True)
        try:
            decoder.kill()
        except Exception:
            pass
        if break_decoder:
            try:
                break_decoder.kill()
            except Exception:
                pass
        try:
            os.remove(FIFO_PATH)
        except Exception:
            pass
        sys.exit(0)

    signal.signal(signal.SIGTERM, cleanup)
    signal.signal(signal.SIGINT, cleanup)

    # --------------- Main loop: reconnect on broken pipe ---------------
    playing_alert = False
    alert_pos = 0
    last_raw_mode = 'STUDY'
    last_volume_check = time.time()
    config_path = args.config

    while True:
        print("[AudioCtrl] Waiting for FFmpeg to connect to pipe...", flush=True)
        try:
            pipe_fd = os.open(FIFO_PATH, os.O_WRONLY)
        except OSError:
            print("[AudioCtrl] FIFO open failed. Exiting.", flush=True)
            break

        print("[AudioCtrl] FFmpeg connected. Streaming audio.", flush=True)

        try:
            while True:
                raw_mode = read_mode()

                # Hot-reload volume every 5 seconds
                if time.time() - last_volume_check > 5:
                    try:
                        with open(config_path) as cf:
                            new_vol = json.load(cf).get('audio_volume', 100) / 100.0
                        if abs(new_vol - volume) > 0.001:
                            print(f"[AudioCtrl] Volume changed: {volume:.2f}x → {new_vol:.2f}x. Restarting decoders.", flush=True)
                            volume = new_vol
                            try:
                                decoder.kill()
                            except Exception:
                                pass
                            decoder = start_decoder(audio_path, volume)
                            if break_decoder:
                                try:
                                    break_decoder.kill()
                                except Exception:
                                    pass
                                break_decoder = start_decoder(break_audio_path, volume)
                    except Exception:
                        pass
                    last_volume_check = time.time()

                # Detect fresh ALERT transition
                if raw_mode.startswith('ALERT') and not last_raw_mode.startswith('ALERT'):
                    playing_alert = True
                    alert_pos = 0
                    print(f"[AudioCtrl] 🔔 Alert triggered ({raw_mode})", flush=True)
                elif not raw_mode.startswith('ALERT') and playing_alert:
                    playing_alert = False

                last_raw_mode = raw_mode

                # Determine base mode (STUDY or BREAK)
                if 'STUDY' in raw_mode:
                    base_mode = 'STUDY'
                else:
                    base_mode = 'BREAK'

                # Generate the appropriate audio chunk
                if playing_alert and alert_pcm:
                    # Output alert sound
                    end = min(alert_pos + CHUNK_SIZE, len(alert_pcm))
                    chunk = alert_pcm[alert_pos:end]
                    alert_pos = end
                    if alert_pos >= len(alert_pcm):
                        playing_alert = False
                        print("[AudioCtrl] Alert playback complete.", flush=True)
                    # Pad if chunk is too short
                    if len(chunk) < CHUNK_SIZE:
                        chunk += SILENCE[:CHUNK_SIZE - len(chunk)]

                elif base_mode == 'STUDY':
                    # Output rain audio from the streaming decoder
                    chunk = decoder.stdout.read(CHUNK_SIZE)
                    if not chunk or len(chunk) < CHUNK_SIZE:
                        # Decoder died — restart it
                        print("[AudioCtrl] Decoder ended. Restarting...", flush=True)
                        try:
                            decoder.kill()
                        except Exception:
                            pass
                        decoder = start_decoder(audio_path, volume)
                        chunk = decoder.stdout.read(CHUNK_SIZE)
                    if not chunk:
                        chunk = SILENCE

                else:
                    # BREAK = break audio or silence
                    if break_decoder:
                        chunk = break_decoder.stdout.read(CHUNK_SIZE)
                        if not chunk or len(chunk) < CHUNK_SIZE:
                            print("[AudioCtrl] Break decoder ended. Restarting...", flush=True)
                            try:
                                break_decoder.kill()
                            except Exception:
                                pass
                            break_decoder = start_decoder(break_audio_path, volume)
                            chunk = break_decoder.stdout.read(CHUNK_SIZE)
                        if not chunk:
                            chunk = SILENCE
                    else:
                        chunk = SILENCE

                # Write to the FIFO (backpressure from FFmpeg controls the rate)
                os.write(pipe_fd, chunk)

        except (BrokenPipeError, OSError):
            print("[AudioCtrl] Pipe broken (FFmpeg disconnected). Reconnecting...", flush=True)
            try:
                os.close(pipe_fd)
            except Exception:
                pass
            continue

    # Final cleanup
    cleanup()


if __name__ == '__main__':
    main()
