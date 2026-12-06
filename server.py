"""
server.py — Flask backend (Phase 4: Preview + Overlays).

Added:
  - POST /api/stream/preview  → generates a 5-second preview clip
  - GET /static/preview.mp4   → serves the preview video
  - /api/media/categorized    → groups files for mixer dropdowns
"""

import hmac
import json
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
    pw_ok = hmac.compare_digest(str(data.get('password', '')), DASHBOARD_PASSWORD)
    if ADMIN_EMAIL:
        em_ok = hmac.compare_digest(
            str(data.get('email', '')).strip().lower(),
            ADMIN_EMAIL.strip().lower(),
        )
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
    """Generate two 5-second preview clips: Study mode + Break mode."""
    cfg = config_store.load()
    font_path = os.path.join(MEDIA_DIR, 'font.ttf')

    # Compute total cycles for session counter
    total_dur = cfg.get('stream_duration_hours', 11) * 3600 + cfg.get('stream_duration_minutes', 59) * 60
    cycle_dur_s = (cfg.get('study_duration_minutes', 50) + cfg.get('break_duration_minutes', 10)) * 60
    total_cycles = max(1, int(total_dur // cycle_dur_s))

    # ---------- STUDY PREVIEW ----------
    study_video = os.path.join(MEDIA_DIR, cfg.get('primary_video', 'loop.mp4'))
    study_audio = os.path.join(MEDIA_DIR, cfg.get('primary_audio', 'rain.mp3'))
    if not os.path.exists(study_video):
        return jsonify({'success': False, 'error': f"Study video not found: {cfg.get('primary_video')}"}), 400

    study_status = os.path.join(BASE_DIR, 'preview_study_status.txt')
    study_session = os.path.join(BASE_DIR, 'preview_study_session.txt')
    with open(study_status, 'w') as f:
        f.write(f"STUDY: {cfg.get('study_duration_minutes', 50):02d}:00")
    with open(study_session, 'w') as f:
        f.write(f"1/{total_cycles}")

    study_vf = _build_preview_vf(cfg, font_path, study_status, study_session)
    study_path = os.path.join(STATIC_DIR, 'preview_study.mp4')

    study_cmd = ['ffmpeg', '-y', '-v', 'error', '-i', study_video]
    if os.path.exists(study_audio):
        study_cmd.extend(['-i', study_audio, '-map', '0:v:0', '-map', '1:a:0'])
        study_cmd.extend(['-af', f"volume={cfg.get('audio_volume', 100) / 100.0}"])
    study_cmd.extend([
        '-vf', study_vf,
        '-c:v', 'libx264', '-preset', 'ultrafast',
        '-c:a', 'aac', '-b:a', '128k',
        '-t', '5', '-pix_fmt', 'yuv420p',
        study_path,
    ])

    # ---------- BREAK PREVIEW ----------
    break_vid = cfg.get('break_video', '') or cfg.get('primary_video', 'loop.mp4')
    break_video = os.path.join(MEDIA_DIR, break_vid)
    break_aud = cfg.get('break_audio', '')
    break_audio = os.path.join(MEDIA_DIR, break_aud) if break_aud else ''

    if not os.path.exists(break_video):
        break_video = study_video  # Fallback

    break_status = os.path.join(BASE_DIR, 'preview_break_status.txt')
    break_session = os.path.join(BASE_DIR, 'preview_break_session.txt')
    with open(break_status, 'w') as f:
        f.write(f"BREAK: {cfg.get('break_duration_minutes', 10):02d}:00")
    with open(break_session, 'w') as f:
        f.write(f"1/{total_cycles}")

    break_vf = _build_preview_vf(cfg, font_path, break_status, break_session)
    break_path = os.path.join(STATIC_DIR, 'preview_break.mp4')

    break_cmd = ['ffmpeg', '-y', '-v', 'error', '-i', break_video]
    if break_audio and os.path.exists(break_audio):
        break_cmd.extend(['-i', break_audio, '-map', '0:v:0', '-map', '1:a:0'])
        break_cmd.extend(['-af', f"volume={cfg.get('audio_volume', 100) / 100.0}"])
    else:
        # Silent break — generate silent audio
        break_cmd.extend([
            '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo',
            '-map', '0:v:0', '-map', '1:a:0', '-shortest',
        ])
    break_cmd.extend([
        '-vf', break_vf,
        '-c:v', 'libx264', '-preset', 'ultrafast',
        '-c:a', 'aac', '-b:a', '128k',
        '-t', '5', '-pix_fmt', 'yuv420p',
        break_path,
    ])

    # ---------- RUN BOTH ----------
    errors = []
    for label, cmd in [('Study', study_cmd), ('Break', break_cmd)]:
        try:
            result = subprocess.run(cmd, capture_output=True, timeout=60)
            if result.returncode != 0:
                errors.append(f"{label}: {result.stderr.decode()[:300]}")
        except subprocess.TimeoutExpired:
            errors.append(f"{label}: timed out")

    # Cleanup temp files
    for tmp in (study_status, study_session, break_status, break_session):
        try:
            os.remove(tmp)
        except Exception:
            pass

    if errors:
        return jsonify({'success': False, 'error': ' | '.join(errors)}), 500

    ts = int(time.time())
    return jsonify({
        'success': True,
        'study_url': f'/static/preview_study.mp4?t={ts}',
        'break_url': f'/static/preview_break.mp4?t={ts}',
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
# YouTube OAuth (for Chat Bot)
# ---------------------------------------------------------------------------

GOOGLE_CLIENT_ID = os.environ.get('GOOGLE_CLIENT_ID', '')
GOOGLE_CLIENT_SECRET = os.environ.get('GOOGLE_CLIENT_SECRET', '')
YOUTUBE_SCOPES = ['https://www.googleapis.com/auth/youtube']
TOKEN_FILE = os.path.join(BASE_DIR, 'config', 'youtube_tokens.json')


@app.route('/api/auth/youtube', methods=['GET'])
@login_required
def youtube_auth():
    """Start the YouTube OAuth2 flow."""
    if not GOOGLE_CLIENT_ID or not GOOGLE_CLIENT_SECRET:
        return jsonify({
            'success': False,
            'error': 'GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET must be set in .env',
        }), 400

    try:
        from google_auth_oauthlib.flow import Flow

        flow = Flow.from_client_config(
            {
                'web': {
                    'client_id': GOOGLE_CLIENT_ID,
                    'client_secret': GOOGLE_CLIENT_SECRET,
                    'auth_uri': 'https://accounts.google.com/o/oauth2/auth',
                    'token_uri': 'https://oauth2.googleapis.com/token',
                }
            },
            scopes=YOUTUBE_SCOPES,
        )
        # Build redirect URI from the current request
        flow.redirect_uri = request.host_url.rstrip('/') + '/api/auth/youtube/callback'

        auth_url, state = flow.authorization_url(
            access_type='offline',
            include_granted_scopes='true',
            prompt='consent',
        )
        session['oauth_state'] = state
        return jsonify({'success': True, 'auth_url': auth_url})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/auth/youtube/callback')
def youtube_auth_callback():
    """Handle the OAuth2 callback and store tokens."""
    try:
        from google_auth_oauthlib.flow import Flow

        flow = Flow.from_client_config(
            {
                'web': {
                    'client_id': GOOGLE_CLIENT_ID,
                    'client_secret': GOOGLE_CLIENT_SECRET,
                    'auth_uri': 'https://accounts.google.com/o/oauth2/auth',
                    'token_uri': 'https://oauth2.googleapis.com/token',
                }
            },
            scopes=YOUTUBE_SCOPES,
            state=session.get('oauth_state'),
        )
        flow.redirect_uri = request.host_url.rstrip('/') + '/api/auth/youtube/callback'
        flow.fetch_token(authorization_response=request.url)

        creds = flow.credentials
        with open(TOKEN_FILE, 'w') as f:
            f.write(creds.to_json())

        print("[Server] YouTube OAuth tokens saved.", flush=True)
        return '<html><body><h2>✅ YouTube Bot Authorized!</h2><p>You can close this tab and return to the dashboard.</p><script>setTimeout(()=>window.close(),3000)</script></body></html>'
    except Exception as e:
        return f'<html><body><h2>❌ Authorization Failed</h2><p>{e}</p></body></html>', 500


@app.route('/api/auth/youtube/status', methods=['GET'])
@login_required
def youtube_auth_status():
    """Check if YouTube OAuth tokens exist."""
    exists = os.path.exists(TOKEN_FILE)
    return jsonify({'authorized': exists})


# ---------------------------------------------------------------------------
# Ko-fi Webhook
# ---------------------------------------------------------------------------

KOFI_VERIFICATION_TOKEN = os.environ.get('KOFI_VERIFICATION_TOKEN', '')


@app.route('/api/webhook/kofi', methods=['POST'])
def kofi_webhook():
    """Receive Ko-fi donation webhook → show tip overlay on stream."""
    try:
        raw_data = request.form.get('data', '{}')
        data = json.loads(raw_data)
    except Exception:
        return 'Invalid payload', 400

    # Verify token if configured
    if KOFI_VERIFICATION_TOKEN:
        if not hmac.compare_digest(str(data.get('verification_token', '')), KOFI_VERIFICATION_TOKEN):
            return 'Unauthorized', 403

    donor = data.get('from_name', 'Anonymous')
    amount = data.get('amount', '')
    currency = data.get('currency', '$')
    msg_type = data.get('type', 'Donation')

    print(f"[Ko-fi] 🎉 {msg_type} from {donor}: {currency}{amount}", flush=True)

    # Write tip overlay
    tip_text = f"🎉 Thank you {donor}! ({currency}{amount})"
    tip_file = os.path.join(BASE_DIR, 'tip_overlay.txt')
    tip_tmp = os.path.join(BASE_DIR, 'tip_overlay.tmp')
    with open(tip_tmp, 'w', encoding='utf-8') as f:
        f.write(tip_text)
    os.replace(tip_tmp, tip_file)

    # Auto-clear after 45 seconds
    def clear_tip():
        time.sleep(45)
        try:
            with open(tip_tmp, 'w', encoding='utf-8') as f:
                f.write('')
            os.replace(tip_tmp, tip_file)
        except Exception:
            pass

    import threading
    threading.Thread(target=clear_tip, daemon=True).start()

    return 'OK', 200


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _build_preview_vf(cfg, font_path, status_path, session_path):
    """Build the VF filter chain for a preview clip."""
    vf = (
        f"drawtext=textfile={status_path}:fontfile={font_path}"
        f":fontsize={cfg.get('font_size', 72)}"
        f":fontcolor={cfg.get('font_color', 'white')}"
        f":borderw={cfg.get('timer_border_width', 2)}"
        f":bordercolor={cfg.get('timer_border_color', 'black')}"
        f":x=(w-text_w)/2:y={cfg.get('timer_position_y', 100)}"
    )
    ch = cfg.get('overlay_channel_name', '')
    if ch:
        cx, cy = _overlay_xy(cfg.get('overlay_channel_position', 'bottom-left'))
        vf += (
            f",drawtext=text='{ch}':fontfile={font_path}"
            f":fontsize={cfg.get('overlay_channel_fontsize', 24)}"
            f":fontcolor=white:borderw=1:bordercolor=black:x={cx}:y={cy}"
        )
    so = cfg.get('overlay_social', '')
    if so:
        sx, sy = _overlay_xy(cfg.get('overlay_social_position', 'bottom-right'))
        vf += (
            f",drawtext=text='{so}':fontfile={font_path}"
            f":fontsize={cfg.get('overlay_social_fontsize', 20)}"
            f":fontcolor=white@0.8:borderw=1:bordercolor=black@0.5:x={sx}:y={sy}"
        )
    if cfg.get('overlay_session_enabled', True):
        scx, scy = _overlay_xy(cfg.get('overlay_session_position', 'top-right'))
        sc_color = cfg.get('overlay_session_color', 'white')
        vf += (
            f",drawtext=textfile={session_path}:fontfile={font_path}"
            f":fontsize={cfg.get('overlay_session_fontsize', 36)}"
            f":fontcolor={sc_color}:borderw=2:bordercolor=black:x={scx}:y={scy}"
        )
    return vf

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
