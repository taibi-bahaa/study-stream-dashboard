"""
process_manager.py — OS-level child process orchestration for the stream pipeline.

Manages the lifecycle of stream.sh (which in turn spawns timer.py and ffmpeg)
using a strict state machine. Uses POSIX process groups (os.setsid / os.killpg)
to guarantee zero zombie FFmpeg processes on shutdown.

State Machine:
    IDLE → STARTING → RUNNING → STOPPING → IDLE
"""

import os
import signal
import subprocess
import threading
import time
from collections import deque
from enum import Enum


class StreamState(Enum):
    IDLE = "idle"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"


class ProcessManager:
    """
    Manages the stream pipeline as a child process group.
    
    Key safety features:
    - Process group isolation via os.setsid()
    - os.killpg() for atomic cleanup of bash + python + ffmpeg
    - SIGTERM → 5s grace → SIGKILL escalation
    - Bounded log buffer (deque) prevents memory leaks over 12h runs
    - State machine prevents race conditions from rapid UI clicks
    """

    MAX_LOG_LINES = 500

    def __init__(self, socketio=None):
        self._process = None
        self._state = StreamState.IDLE
        self._lock = threading.Lock()
        self._log_buffer = deque(maxlen=self.MAX_LOG_LINES)
        self._log_thread = None
        self._monitor_thread = None
        self._watchdog_thread = None
        self._socketio = socketio
        self._start_time = None
        self._last_log_time = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def start_stream(self, config=None):
        """Spawn stream.sh as the root of a new process group."""
        with self._lock:
            if self._state != StreamState.IDLE:
                return False, f"Cannot start: state is '{self._state.value}'"
            self._state = StreamState.STARTING

        self._log_buffer.clear()
        self._append_log("── Stream engine starting ──")

        try:
            env = os.environ.copy()
            env['STREAM_CONFIG'] = 'config/settings.json'

            self._process = subprocess.Popen(
                ['bash', 'stream.sh'],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                preexec_fn=os.setsid,   # Create new process group
                env=env,
                cwd=os.path.dirname(os.path.abspath(__file__))
            )

            self._start_time = time.time()

            # Background thread: reads stdout line-by-line
            self._log_thread = threading.Thread(
                target=self._read_logs, daemon=True, name="log-reader"
            )
            self._log_thread.start()

            # Background thread: waits for process exit
            self._monitor_thread = threading.Thread(
                target=self._monitor_process, daemon=True, name="proc-monitor"
            )
            self._monitor_thread.start()

            # Background thread: watchdog for stalled streams
            self._watchdog_thread = threading.Thread(
                target=self._watchdog, daemon=True, name="watchdog"
            )
            self._watchdog_thread.start()

            with self._lock:
                self._state = StreamState.RUNNING

            self._append_log(f"Stream started (PID {self._process.pid})")
            return True, "Stream started successfully"

        except Exception as e:
            with self._lock:
                self._state = StreamState.IDLE
            self._append_log(f"ERROR: Failed to start stream: {e}")
            return False, str(e)

    def stop_stream(self):
        """Kill the entire process group: bash + timer.py + ffmpeg."""
        with self._lock:
            if self._state not in (StreamState.RUNNING, StreamState.STARTING):
                return False, f"Cannot stop: state is '{self._state.value}'"
            self._state = StreamState.STOPPING

        self._append_log("── Stopping stream (SIGTERM → process group) ──")

        try:
            if self._process and self._process.poll() is None:
                pgid = os.getpgid(self._process.pid)

                # Phase 1: Graceful SIGTERM to entire group
                os.killpg(pgid, signal.SIGTERM)

                try:
                    self._process.wait(timeout=5)
                    self._append_log("Process group terminated gracefully.")
                except subprocess.TimeoutExpired:
                    # Phase 2: Force SIGKILL
                    self._append_log("Grace period expired — sending SIGKILL.")
                    os.killpg(pgid, signal.SIGKILL)
                    self._process.wait(timeout=3)

            self._process = None
            self._start_time = None

            with self._lock:
                self._state = StreamState.IDLE

            self._append_log("── Stream stopped ──")
            self._emit_event('stream_stopped', {})
            return True, "Stream stopped"

        except Exception as e:
            # Force state to idle even on error — prevent permanent lock
            with self._lock:
                self._state = StreamState.IDLE
            self._process = None
            self._start_time = None
            self._append_log(f"ERROR during stop: {e}")
            return False, str(e)

    def get_status(self):
        """Return a JSON-safe status snapshot."""
        uptime = None
        if self._start_time:
            uptime = int(time.time() - self._start_time)

        timer_text = ""
        try:
            status_path = os.path.join(
                os.path.dirname(os.path.abspath(__file__)), 'status.txt'
            )
            with open(status_path, 'r') as f:
                timer_text = f.read().strip()
        except (FileNotFoundError, IOError):
            pass

        pid = None
        if self._process and self._process.poll() is None:
            pid = self._process.pid

        return {
            'state': self._state.value,
            'pid': pid,
            'uptime': uptime,
            'timer': timer_text,
        }

    def get_logs(self, n=200):
        """Return the last N log lines."""
        return list(self._log_buffer)[-n:]

    # ------------------------------------------------------------------
    # Internal threads
    # ------------------------------------------------------------------

    def _read_logs(self):
        """Continuously read stdout from the child process and buffer lines."""
        try:
            for raw_line in iter(self._process.stdout.readline, b''):
                line = raw_line.decode('utf-8', errors='replace').rstrip('\n\r')
                if line:
                    self._last_log_time = time.time()
                    self._append_log(line)
        except (ValueError, OSError):
            # Pipe closed — process exited
            pass

    def _monitor_process(self):
        """Wait for the process to exit, then update state."""
        if not self._process:
            return
        self._process.wait()
        exit_code = self._process.returncode

        with self._lock:
            if self._state == StreamState.RUNNING:
                # Process exited on its own (timer finished, or crash)
                self._state = StreamState.IDLE
                self._start_time = None
                self._append_log(
                    f"── Process exited on its own (code {exit_code}) ──"
                )
                self._emit_event('stream_stopped', {'exit_code': exit_code})

    def _watchdog(self):
        """Auto-restart stream if no log output for 60 seconds (pipe deadlock)."""
        TIMEOUT = 60
        while True:
            time.sleep(10)
            with self._lock:
                state = self._state
            if state != StreamState.RUNNING:
                continue
            if self._last_log_time and (time.time() - self._last_log_time) > TIMEOUT:
                self._append_log(
                    f"⚠️ WATCHDOG: No log output for {TIMEOUT}s — "
                    f"restarting stream to recover."
                )
                # Force-stop, then re-start
                self.stop_stream()
                time.sleep(2)
                self.start_stream()
                break  # New start_stream creates a new watchdog thread


    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _append_log(self, line):
        """Add a line to the buffer and push via WebSocket."""
        timestamped = f"[{time.strftime('%H:%M:%S')}] {line}"
        self._log_buffer.append(timestamped)
        self._emit_event('log', {'line': timestamped})

    def _emit_event(self, event, data):
        """Safely emit a SocketIO event (no-op if socketio is None)."""
        if self._socketio:
            try:
                self._socketio.emit(event, data)
            except Exception:
                pass
