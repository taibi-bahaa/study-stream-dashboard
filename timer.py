"""
timer.py — Pomodoro State Daemon (Phase 4: Mode-Aware).

Writes TWO files atomically every second:
  - status.txt → "STUDY: 45:12" (read by FFmpeg drawtext overlay)
  - mode.txt   → "STUDY", "BREAK", "ALERT_BREAK", or "ALERT_STUDY"
                  (read by audio_controller.py to switch audio output)

At each Study↔Break transition, writes an ALERT mode for 3 seconds
before switching to the new mode. This triggers the alert sound.

Usage:
    python3 timer.py --config config/settings.json
"""

import argparse
import json
import os
import signal
import sys
import time

# Defaults (used if config file is missing)
DEFAULT_STUDY_MINUTES = 50
DEFAULT_BREAK_MINUTES = 10
DEFAULT_STREAM_HOURS = 11
DEFAULT_STREAM_MINUTES = 59
ALERT_DURATION = 3  # seconds

STATUS_FILE = 'status.txt'
STATUS_TMP = 'status.tmp'
MODE_FILE = 'mode.txt'
MODE_TMP = 'mode.tmp'
DONE_FLAG = 'stream_done.flag'
TIMER_STATE = 'config/timer_state.json'
SESSION_FILE = 'session.txt'
SESSION_TMP = 'session.tmp'


def format_time(seconds):
    """Format seconds into HH:MM:SS or MM:SS."""
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def load_config(config_path):
    """Load timing config from a JSON file, with graceful fallback."""
    try:
        with open(config_path, 'r') as f:
            cfg = json.load(f)
        return {
            'study': cfg.get('study_duration_minutes', DEFAULT_STUDY_MINUTES) * 60,
            'break': cfg.get('break_duration_minutes', DEFAULT_BREAK_MINUTES) * 60,
            'total': (
                cfg.get('stream_duration_hours', DEFAULT_STREAM_HOURS) * 3600
                + cfg.get('stream_duration_minutes', DEFAULT_STREAM_MINUTES) * 60
            ),
            'infinite': cfg.get('infinite_mode', False),
        }
    except Exception as e:
        print(f"[Timer] Warning: Could not load config '{config_path}': {e}", flush=True)
        return {
            'study': DEFAULT_STUDY_MINUTES * 60,
            'break': DEFAULT_BREAK_MINUTES * 60,
            'total': DEFAULT_STREAM_HOURS * 3600 + DEFAULT_STREAM_MINUTES * 60,
            'infinite': False,
        }


def atomic_write(filepath, tmp_path, content):
    """Write content to a temp file, then atomically rename."""
    with open(tmp_path, 'w') as f:
        f.write(content)
    os.replace(tmp_path, filepath)


def save_timer_state(elapsed):
    """Persist elapsed seconds so the timer can resume after restart."""
    try:
        os.makedirs('config', exist_ok=True)
        with open(TIMER_STATE, 'w') as f:
            json.dump({'elapsed': round(elapsed, 1)}, f)
    except Exception:
        pass


def load_timer_state():
    """Load saved elapsed seconds. Returns 0 if no state file."""
    try:
        with open(TIMER_STATE, 'r') as f:
            return json.load(f).get('elapsed', 0)
    except (FileNotFoundError, json.JSONDecodeError, IOError):
        return 0


def clear_timer_state():
    """Delete the state file (fresh start)."""
    try:
        os.remove(TIMER_STATE)
    except FileNotFoundError:
        pass


def main():
    parser = argparse.ArgumentParser(description='Pomodoro Timer Daemon')
    parser.add_argument('--config', default='config/settings.json')
    args = parser.parse_args()

    cfg = load_config(args.config)
    study_dur = cfg['study']
    break_dur = cfg['break']
    total_dur = cfg['total']
    infinite = cfg['infinite']
    cycle_dur = study_dur + break_dur
    total_cycles = '∞' if infinite else max(1, int(total_dur // cycle_dur))

    print("─" * 50)
    print("  Pomodoro Timer Daemon (Phase 4)")
    print("─" * 50)
    print(f"  Study    : {study_dur // 60} min")
    print(f"  Break    : {break_dur // 60} min")
    print(f"  Cycle    : {cycle_dur // 60} min")
    if infinite:
        print(f"  Duration : ♾️  24/7 (infinite mode)")
        print(f"  Cycles   : ∞")
    else:
        print(f"  Duration : {total_dur // 3600}h {(total_dur % 3600) // 60}m")
        print(f"  Cycles   : {total_cycles}")
    print(f"  Alert    : {ALERT_DURATION}s at each transition")
    print("─" * 50, flush=True)

    # Clean state
    for f in (DONE_FLAG, MODE_FILE, MODE_TMP):
        if os.path.exists(f):
            os.remove(f)

    # Graceful shutdown — save state before exiting
    def shutdown(sig, frame):
        elapsed = time.time() - start_time
        save_timer_state(elapsed)
        print(f"\n[Timer] Shutdown. State saved at {format_time(elapsed)}.", flush=True)
        sys.exit(0)
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    # Check for resume state
    saved_elapsed = load_timer_state()
    if saved_elapsed > 0 and (infinite or saved_elapsed < total_dur):
        start_time = time.time() - saved_elapsed
        print(f"  ▶ Resuming from {format_time(saved_elapsed)}", flush=True)
    else:
        start_time = time.time()
        print(f"  ▶ Fresh start", flush=True)

    prev_base_mode = None
    alert_start_time = None
    save_counter = 0

    while True:
        now = time.time()
        elapsed = now - start_time

        # Stream complete (skip in infinite mode)
        if not infinite:
            remaining = total_dur - elapsed
            if remaining <= 0:
                atomic_write(STATUS_FILE, STATUS_TMP, "COMPLETE")
                atomic_write(MODE_FILE, MODE_TMP, "COMPLETE")
                open(DONE_FLAG, 'w').close()
                clear_timer_state()  # Clean slate for next run
                print("\n*** Stream duration reached! Shutting down. ***", flush=True)
                break

        # Current position within the Pomodoro cycle
        cycle_elapsed = elapsed % cycle_dur
        current_cycle = int(elapsed // cycle_dur)

        if cycle_elapsed < study_dur:
            base_mode = "STUDY"
            mode_remaining = study_dur - cycle_elapsed
        else:
            base_mode = "BREAK"
            mode_remaining = cycle_dur - cycle_elapsed

        # Detect mode transition → trigger ALERT
        if prev_base_mode is not None and base_mode != prev_base_mode:
            alert_start_time = now
            print(f"[Timer] 🔔 Transition: {prev_base_mode} → {base_mode}", flush=True)

        prev_base_mode = base_mode

        # Determine effective mode (ALERT or normal)
        if alert_start_time and (now - alert_start_time) < ALERT_DURATION:
            effective_mode = f"ALERT_{base_mode}"
        else:
            effective_mode = base_mode
            if alert_start_time:
                alert_start_time = None  # Alert period ended

        # Write status.txt (for FFmpeg drawtext overlay)
        status_text = f"{base_mode}: {format_time(mode_remaining)}"
        atomic_write(STATUS_FILE, STATUS_TMP, status_text)

        # Write mode.txt (for audio_controller.py)
        atomic_write(MODE_FILE, MODE_TMP, effective_mode)

        # Write session.txt (for FFmpeg session counter overlay)
        # In infinite mode, hide the counter entirely
        if infinite:
            session_text = ''
        else:
            session_text = f"{current_cycle}/{total_cycles}"
        atomic_write(SESSION_FILE, SESSION_TMP, session_text)

        # Stdout logging
        mode_indicator = " 🔔" if effective_mode.startswith("ALERT") else ""
        if infinite:
            time_info = f"⏱ {format_time(elapsed)} up"
        else:
            time_info = f"{format_time(remaining)} left"
        print(
            f"[{time_info} | "
            f"Cycle {current_cycle}/{total_cycles}] "
            f"→ {status_text}{mode_indicator}  [mode: {effective_mode}]",
            flush=True,
        )

        # Save state every 10 seconds (for resume on restart)
        save_counter += 1
        if save_counter >= 10:
            save_timer_state(elapsed)
            save_counter = 0

        # Sleep until next second boundary (prevents cumulative drift)
        sleep_time = 1.0 - ((time.time() - start_time) % 1.0)
        time.sleep(sleep_time)


if __name__ == "__main__":
    main()
