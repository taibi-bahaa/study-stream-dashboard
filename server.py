"""
server.py — Flask backend (Phase 4: Preview + Overlays).

Added:
  - POST /api/stream/preview  → generates a 5-second preview clip
  - GET /static/preview.mp4   → serves the preview video
  - /api/media/categorized    → groups files for mixer dropdowns
"""

import os
import subprocess
import time
from functools import wraps

from flask import Flask, request, jsonify, session, send_from_directory
from flask_socketio import SocketIO, emit
from werkzeug.utils import secure_filename

from process_manager import ProcessManager
from config_store import ConfigStore

# ---------------------------------------------------------------------------
# Bootstrap
# ---------------------------------------------------------------------------

app = Flask(__name__, static_folder='static')
app.secret_key = os.environ.get('SECRET_KEY', 'studywithme-change-me-in-prod')
app.config['MAX_CONTENT_LENGTH'] = 2 * 1024 * 1024 * 1024  # 2 GB
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'

socketio = SocketIO(app, cors_allowed_origins='*', async_mode='threading')

config_store = ConfigStore()
pm = ProcessManager(socketio=socketio)

DASHBOARD_PASSWORD = os.environ.get('DASHBOARD_PASSWORD', 'admin')
ADMIN_EMAIL = os.environ.get('ADMIN_EMAIL', '')
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MEDIA_DIR = os.path.join(BASE_DIR, 'media')
STATIC_DIR = os.path.join(BASE_DIR, 'static')

ALLOWED_EXTENSIONS = {'.mp4', '.mp3', '.ttf', '.otf', '.wav', '.ogg', '.webm'}
VIDEO_EXTS = {'.mp4', '.webm', '.mkv'}
AUDIO_EXTS = {'.mp3', '.wav', '.ogg'}
FONT_EXTS = {'.ttf', '.otf'}

os.makedirs(MEDIA_DIR, exist_ok=True)

if not ADMIN_EMAIL:
    print("  ⚠️  ADMIN_EMAIL not set — login requires password only.", flush=True)

# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('authenticated'):
            return jsonify({'error': 'Unauthorized'}), 401
        return f(*args, **kwargs)
    return decorated

@app.route('/')
def index():
    return send_from_directory('static', 'index.html')

@app.route('/api/auth/check')
def auth_check():
    return jsonify({
        'authenticated': session.get('authenticated', False),
        'requires_email': bool(ADMIN_EMAIL),
    })

@app.route('/api/auth/login', methods=['POST'])
def login():
    data = request.get_json()
    if not data:
        return jsonify({'success': False, 'error': 'No data'}), 401
    pw_ok = data.get('password') == DASHBOARD_PASSWORD
    if ADMIN_EMAIL:
        em_ok = data.get('email', '').strip().lower() == ADMIN_EMAIL.strip().lower()
        if not (em_ok and pw_ok):
            return jsonify({'success': False, 'error': 'Invalid credentials'}), 401
    else:
        if not pw_ok:
            return jsonify({'success': False, 'error': 'Invalid password'}), 401
    session['authenticated'] = True
    session.permanent = True
    return jsonify({'success': True})

@app.route('/api/auth/logout', methods=['POST'])
def logout():
    session.clear()
    return jsonify({'success': True})

# ---------------------------------------------------------------------------
# Stream Control
# ---------------------------------------------------------------------------

TIMER_STATE_FILE = os.path.join(BASE_DIR, 'config', 'timer_state.json')

@app.route('/api/stream/start', methods=['POST'])
@login_required
def stream_start():
    cfg = config_store.load()
    if not cfg.get('youtube_stream_key'):
        return jsonify({'success': False, 'error': 'Stream key not configured.'}), 400
    # Fresh start — clear any saved timer state
    try:
        os.remove(TIMER_STATE_FILE)
    except FileNotFoundError:
        pass
    ok, msg = pm.start_stream(cfg)
    return jsonify({'success': ok, 'message': msg}), 200 if ok else 409

@app.route('/api/stream/stop', methods=['POST'])
@login_required
def stream_stop():
    # Stop saves the timer state automatically via SIGTERM handler
    ok, msg = pm.stop_stream()
    return jsonify({'success': ok, 'message': msg}), 200 if ok else 409

@app.route('/api/stream/restart', methods=['POST'])
@login_required
def stream_restart():
    # Restart preserves timer state — timer resumes from saved position
    st = pm.get_status()
    if st['state'] in ('running', 'starting'):
        pm.stop_stream()  # SIGTERM → timer saves state before dying
        time.sleep(2)
    cfg = config_store.load()
    if not cfg.get('youtube_stream_key'):
        return jsonify({'success': False, 'error': 'Stream key not configured.'}), 400
    ok, msg = pm.start_stream(cfg)
    return jsonify({'success': ok, 'message': msg}), 200 if ok else 409

@app.route('/api/stream/status')
@login_required
def stream_status():
    return jsonify(pm.get_status())

@app.route('/api/stream/logs')
@login_required
def stream_logs():
    n = request.args.get('n', 200, type=int)
    return jsonify({'lines': pm.get_logs(n)})

# ---------------------------------------------------------------------------
# Stream Preview
# ---------------------------------------------------------------------------

@app.route('/api/stream/preview', methods=['POST'])
@login_required
def stream_preview():
    """Generate a 5-second preview clip using the current settings."""
    cfg = config_store.load()
    video_path = os.path.join(MEDIA_DIR, cfg.get('primary_video', 'loop.mp4'))
    audio_path = os.path.join(MEDIA_DIR, cfg.get('primary_audio', 'rain.mp3'))
    font_path = os.path.join(MEDIA_DIR, 'font.ttf')
    preview_path = os.path.join(STATIC_DIR, 'preview.mp4')

    if not os.path.exists(video_path):
        return jsonify({'success': False, 'error': f"Video not found: {cfg.get('primary_video')}"}), 400

    # Write a sample status.txt for the preview
    sample_status = os.path.join(BASE_DIR, 'preview_status.txt')
    with open(sample_status, 'w') as f:
        f.write(f"STUDY: {cfg.get('study_duration_minutes', 50):02d}:00")

    # Write a sample session.txt for the preview
    total_dur = cfg.get('stream_duration_hours', 11) * 3600 + cfg.get('stream_duration_minutes', 59) * 60
    cycle_dur = (cfg.get('study_duration_minutes', 50) + cfg.get('break_duration_minutes', 10)) * 60
    total_cycles = max(1, int(total_dur // cycle_dur))
    sample_session = os.path.join(BASE_DIR, 'preview_session.txt')
    with open(sample_session, 'w') as f:
        f.write(f"1/{total_cycles}")

    # Build VF chain
    vf = (
        f"drawtext=textfile={sample_status}:fontfile={font_path}"
        f":fontsize={cfg.get('font_size', 72)}"
        f":fontcolor={cfg.get('font_color', 'white')}"
        f":borderw={cfg.get('timer_border_width', 2)}"
        f":bordercolor={cfg.get('timer_border_color', 'black')}"
        f":x=(w-text_w)/2:y={cfg.get('timer_position_y', 100)}"
    )

    # Channel overlay
    ch = cfg.get('overlay_channel_name', '')
    if ch:
        cx, cy = _overlay_xy(cfg.get('overlay_channel_position', 'bottom-left'))
        vf += (
            f",drawtext=text='{ch}':fontfile={font_path}"
            f":fontsize={cfg.get('overlay_channel_fontsize', 24)}"
            f":fontcolor=white:borderw=1:bordercolor=black:x={cx}:y={cy}"
        )

    # Social overlay
    so = cfg.get('overlay_social', '')
    if so:
        sx, sy = _overlay_xy(cfg.get('overlay_social_position', 'bottom-right'))
        vf += (
            f",drawtext=text='{so}':fontfile={font_path}"
            f":fontsize={cfg.get('overlay_social_fontsize', 20)}"
            f":fontcolor=white@0.8:borderw=1:bordercolor=black@0.5:x={sx}:y={sy}"
        )

    # Session counter overlay
    if cfg.get('overlay_session_enabled', True):
        scx, scy = _overlay_xy(cfg.get('overlay_session_position', 'top-right'))
        sc_color = cfg.get('overlay_session_color', 'white')
        vf += (
            f",drawtext=textfile={sample_session}:fontfile={font_path}"
            f":fontsize={cfg.get('overlay_session_fontsize', 36)}"
            f":fontcolor={sc_color}:borderw=2:bordercolor=black:x={scx}:y={scy}"
        )

    cmd = [
        'ffmpeg', '-y', '-v', 'error',
        '-i', video_path,
    ]
    if os.path.exists(audio_path):
        cmd.extend(['-i', audio_path, '-map', '0:v:0', '-map', '1:a:0'])
        cmd.extend(['-af', f"volume={cfg.get('audio_volume', 100) / 100.0}"])
    cmd.extend([
        '-vf', vf,
        '-c:v', 'libx264', '-preset', 'ultrafast',
        '-c:a', 'aac', '-b:a', '128k',
        '-t', '5',
        '-pix_fmt', 'yuv420p',
        preview_path,
    ])

    try:
        result = subprocess.run(cmd, capture_output=True, timeout=60)
        if result.returncode != 0:
            err = result.stderr.decode()[:500]
            return jsonify({'success': False, 'error': f'FFmpeg error: {err}'}), 500
    except subprocess.TimeoutExpired:
        return jsonify({'success': False, 'error': 'Preview generation timed out'}), 500

    # Cleanup temp files
    for tmp in (sample_status, sample_session):
        try:
            os.remove(tmp)
        except Exception:
            pass

    return jsonify({
        'success': True,
        'url': f'/static/preview.mp4?t={int(time.time())}',
    })

# ---------------------------------------------------------------------------
# Media Management
# ---------------------------------------------------------------------------

@app.route('/api/media')
@login_required
def list_media():
    files = []
    if os.path.exists(MEDIA_DIR):
        for fn in sorted(os.listdir(MEDIA_DIR)):
            fp = os.path.join(MEDIA_DIR, fn)
            if os.path.isfile(fp):
                files.append({
                    'name': fn,
                    'size': os.path.getsize(fp),
                    'size_human': _human_size(os.path.getsize(fp)),
                    'modified': int(os.path.getmtime(fp)),
                })
    return jsonify({'files': files})

@app.route('/api/media/categorized')
@login_required
def categorized_media():
    videos, audio, fonts = [], [], []
    if os.path.exists(MEDIA_DIR):
        for fn in sorted(os.listdir(MEDIA_DIR)):
            fp = os.path.join(MEDIA_DIR, fn)
            if not os.path.isfile(fp):
                continue
            ext = os.path.splitext(fn)[1].lower()
            entry = {'name': fn, 'size': os.path.getsize(fp), 'size_human': _human_size(os.path.getsize(fp))}
            if ext in VIDEO_EXTS:
                videos.append(entry)
            elif ext in AUDIO_EXTS:
                audio.append(entry)
            elif ext in FONT_EXTS:
                fonts.append(entry)
    return jsonify({'videos': videos, 'audio': audio, 'fonts': fonts})

@app.route('/api/media/upload', methods=['POST'])
@login_required
def upload_media():
    if 'file' not in request.files:
        return jsonify({'success': False, 'error': 'No file provided'}), 400
    file = request.files['file']
    if not file.filename:
        return jsonify({'success': False, 'error': 'No file selected'}), 400
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        return jsonify({'success': False, 'error': f'Extension "{ext}" not allowed'}), 400
    filename = secure_filename(file.filename)
    filepath = os.path.join(MEDIA_DIR, filename)
    file.save(filepath)
    return jsonify({
        'success': True, 'filename': filename,
        'size': os.path.getsize(filepath),
        'size_human': _human_size(os.path.getsize(filepath)),
    })

@app.route('/api/media/<filename>', methods=['DELETE'])
@login_required
def delete_media(filename):
    filename = secure_filename(filename)
    filepath = os.path.join(MEDIA_DIR, filename)
    if not os.path.exists(filepath):
        return jsonify({'success': False, 'error': 'File not found'}), 404
    os.remove(filepath)
    return jsonify({'success': True})

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

@app.route('/api/config')
@login_required
def get_config():
    return jsonify(config_store.load())

@app.route('/api/config', methods=['PUT'])
@login_required
def update_config():
    data = request.get_json()
    if not data:
        return jsonify({'success': False, 'error': 'No data'}), 400
    updated = config_store.update(data)
    return jsonify({'success': True, 'config': updated})

# ---------------------------------------------------------------------------
# WebSocket
# ---------------------------------------------------------------------------

@socketio.on('connect')
def handle_connect():
    if not session.get('authenticated'):
        return False
    emit('telemetry', pm.get_status())
    emit('logs', {'lines': pm.get_logs()})

def telemetry_loop():
    while True:
        socketio.emit('telemetry', pm.get_status())
        socketio.sleep(1)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _human_size(n):
    for u in ('B', 'KB', 'MB', 'GB'):
        if abs(n) < 1024:
            return f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} TB"

def _overlay_xy(position):
    return {
        'top-left': ('20', '20'),
        'top-right': ('w-text_w-20', '20'),
        'bottom-left': ('20', 'h-text_h-20'),
        'bottom-right': ('w-text_w-20', 'h-text_h-20'),
    }.get(position, ('20', 'h-text_h-20'))

# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

if __name__ == '__main__':
    print("=" * 50)
    print("  StudyWithMe — Control Center (Phase 4)")
    print("=" * 50)
    print(f"  Dashboard : http://0.0.0.0:8080")
    if DASHBOARD_PASSWORD == 'admin':
        print("  ⚠️  DEFAULT PASSWORD 'admin' — change in .env!")
    print(f"  Email     : {ADMIN_EMAIL or '(not set)'}")
    print(f"  Uploads   : Up to 2 GB")
    print("=" * 50, flush=True)

    socketio.start_background_task(telemetry_loop)
    socketio.run(app, host='0.0.0.0', port=8080, allow_unsafe_werkzeug=True)
