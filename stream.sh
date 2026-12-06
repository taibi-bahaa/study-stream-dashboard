#!/bin/bash
# ============================================================
# stream.sh — FFmpeg Stream Orchestrator (Phase 4)
#
# Audio:  Reads from /tmp/audio_pipe (FIFO fed by audio_controller.py)
# Video:  Segment mode if break_video differs from primary_video
# Overlays: Dynamically built -vf chain from config
# ============================================================

echo "=== Headless Stream Orchestrator (Phase 4) ==="

# Cleanup old state
rm -f status.txt status.tmp mode.txt mode.tmp stream_done.flag /tmp/audio_pipe tip_overlay.txt tip_overlay.tmp session.txt session.tmp

CONFIG_FILE="${STREAM_CONFIG:-config/settings.json}"

# ----------------------------------------------------------
# Load config (single Python call)
# ----------------------------------------------------------
if [ -f "$CONFIG_FILE" ]; then
    echo "Loading config from $CONFIG_FILE..."
    eval "$(python3 -c "
import json, shlex, sys
try:
    c = json.load(open('$CONFIG_FILE'))
    kv = {
        'STREAM_KEY': c.get('youtube_stream_key',''),
        'FONT_SIZE': c.get('font_size',72),
        'FONT_COLOR': c.get('font_color','white'),
        'TIMER_Y': c.get('timer_position_y',100),
        'BORDER_W': c.get('timer_border_width',2),
        'BORDER_C': c.get('timer_border_color','black'),
        'PRIMARY_VIDEO': c.get('primary_video','loop.mp4'),
        'PRIMARY_AUDIO': c.get('primary_audio','rain.mp3'),
        'AUDIO_VOLUME': c.get('audio_volume',100),
        'BREAK_VIDEO': c.get('break_video',''),
        'ALERT_SOUND': c.get('alert_sound','message-alert.mp3'),
        'OVERLAY_CHANNEL': c.get('overlay_channel_name',''),
        'OVERLAY_CHANNEL_POS': c.get('overlay_channel_position','bottom-left'),
        'OVERLAY_CHANNEL_FS': c.get('overlay_channel_fontsize',24),
        'OVERLAY_SOCIAL': c.get('overlay_social',''),
        'OVERLAY_SOCIAL_POS': c.get('overlay_social_position','bottom-right'),
        'OVERLAY_SOCIAL_FS': c.get('overlay_social_fontsize',20),
        'SESSION_ENABLED': c.get('overlay_session_enabled',True),
        'SESSION_POS': c.get('overlay_session_position','top-right'),
        'SESSION_FS': c.get('overlay_session_fontsize',36),
        'SESSION_COLOR': c.get('overlay_session_color','white'),
        'BOT_ENABLED': c.get('bot_enabled',False),
        'TIP_OVERLAY_ENABLED': c.get('tip_overlay_enabled',True),
        'TIP_OVERLAY_POS': c.get('tip_overlay_position','bottom-left'),
        'TIP_OVERLAY_FS': c.get('tip_overlay_fontsize',28),
        'TIP_OVERLAY_COLOR': c.get('tip_overlay_color','#06b6d4'),
    }
    for k,v in kv.items():
        print(f'{k}={shlex.quote(str(v))}')
except Exception as e:
    print(f'echo {shlex.quote(f\"Config error: {e}\")}', file=sys.stderr)
" 2>/dev/null)"
fi

# Fallbacks
STREAM_KEY=${STREAM_KEY:-${YOUTUBE_STREAM_KEY}}
[ -z "$STREAM_KEY" ] && echo "FATAL: No stream key!" && exit 1
PRIMARY_VIDEO=${PRIMARY_VIDEO:-loop.mp4}
PRIMARY_AUDIO=${PRIMARY_AUDIO:-rain.mp3}
AUDIO_VOLUME=${AUDIO_VOLUME:-100}
FONT_SIZE=${FONT_SIZE:-72}
FONT_COLOR=${FONT_COLOR:-white}
TIMER_Y=${TIMER_Y:-100}
BORDER_W=${BORDER_W:-2}
BORDER_C=${BORDER_C:-black}
ALERT_SOUND=${ALERT_SOUND:-message-alert.mp3}

# Determine segment mode (different video for breaks)
SEGMENT_MODE=false
if [ -n "$BREAK_VIDEO" ] && [ "$BREAK_VIDEO" != "$PRIMARY_VIDEO" ] && [ -f "media/$BREAK_VIDEO" ]; then
    SEGMENT_MODE=true
fi

echo "─────────────────────────────────────"
echo "  Stream Configuration (Phase 4)"
echo "─────────────────────────────────────"
echo "  Study Video : media/$PRIMARY_VIDEO"
echo "  Break Video : ${BREAK_VIDEO:-(same as study)}"
echo "  Segment Mode: $SEGMENT_MODE"
echo "  Audio       : media/$PRIMARY_AUDIO @ ${AUDIO_VOLUME}%"
echo "  Alert Sound : media/$ALERT_SOUND"
echo "  Overlays    : channel='${OVERLAY_CHANNEL}' social='${OVERLAY_SOCIAL}'"
echo "  Stream Key  : ****${STREAM_KEY: -4}"
echo "  Chat Bot    : ${BOT_ENABLED:-disabled}"
echo "─────────────────────────────────────"

# ----------------------------------------------------------
# Build VF filter chain
# ----------------------------------------------------------
build_vf() {
    # Timer overlay (always present)
    local VF="drawtext=textfile=status.txt:reload=1:fontfile=media/font.ttf"
    VF="${VF}:fontsize=${FONT_SIZE}:fontcolor=${FONT_COLOR}"
    VF="${VF}:borderw=${BORDER_W}:bordercolor=${BORDER_C}"
    VF="${VF}:x=(w-text_w)/2:y=${TIMER_Y}"

    # Channel name overlay
    if [ -n "$OVERLAY_CHANNEL" ]; then
        local OX OY
        case "$OVERLAY_CHANNEL_POS" in
            top-left)     OX="20"; OY="20" ;;
            top-right)    OX="w-text_w-20"; OY="20" ;;
            bottom-right) OX="w-text_w-20"; OY="h-text_h-20" ;;
            *)            OX="20"; OY="h-text_h-20" ;;
        esac
        VF="${VF},drawtext=text='${OVERLAY_CHANNEL}':fontfile=media/font.ttf"
        VF="${VF}:fontsize=${OVERLAY_CHANNEL_FS:-24}:fontcolor=white"
        VF="${VF}:borderw=1:bordercolor=black:x=${OX}:y=${OY}"
    fi

    # Social handle overlay
    if [ -n "$OVERLAY_SOCIAL" ]; then
        local SX SY
        case "$OVERLAY_SOCIAL_POS" in
            top-left)     SX="20"; SY="20" ;;
            top-right)    SX="w-text_w-20"; SY="20" ;;
            bottom-left)  SX="20"; SY="h-text_h-20" ;;
            *)            SX="w-text_w-20"; SY="h-text_h-20" ;;
        esac
        VF="${VF},drawtext=text='${OVERLAY_SOCIAL}':fontfile=media/font.ttf"
        VF="${VF}:fontsize=${OVERLAY_SOCIAL_FS:-20}:fontcolor=white@0.8"
        VF="${VF}:borderw=1:bordercolor=black@0.5:x=${SX}:y=${SY}"
    fi

    # Session counter overlay (reads from session.txt with reload)
    if [ "$SESSION_ENABLED" = "True" ] || [ "$SESSION_ENABLED" = "true" ]; then
        local CX CY
        case "$SESSION_POS" in
            top-left)     CX="20"; CY="20" ;;
            bottom-left)  CX="20"; CY="h-text_h-20" ;;
            bottom-right) CX="w-text_w-20"; CY="h-text_h-20" ;;
            *)            CX="w-text_w-20"; CY="20" ;;
        esac
        VF="${VF},drawtext=textfile=session.txt:reload=1:fontfile=media/font.ttf"
        VF="${VF}:fontsize=${SESSION_FS:-36}:fontcolor=${SESSION_COLOR:-white}"
        VF="${VF}:borderw=2:bordercolor=black:x=${CX}:y=${CY}"
    fi

    # Tip overlay (reads from tip_overlay.txt, shown during break only)
    if [ "$TIP_OVERLAY_ENABLED" = "True" ] || [ "$TIP_OVERLAY_ENABLED" = "true" ]; then
        local TX TY
        case "$TIP_OVERLAY_POS" in
            top-left)     TX="20"; TY="20" ;;
            top-right)    TX="w-text_w-20"; TY="20" ;;
            bottom-right) TX="w-text_w-20"; TY="h-text_h-60" ;;
            *)            TX="20"; TY="h-text_h-60" ;;
        esac
        VF="${VF},drawtext=textfile=tip_overlay.txt:reload=1:fontfile=media/font.ttf"
        VF="${VF}:fontsize=${TIP_OVERLAY_FS:-28}:fontcolor=${TIP_OVERLAY_COLOR:-white}"
        VF="${VF}:borderw=2:bordercolor=black:x=${TX}:y=${TY}"
    fi

    echo "$VF"
}

VF_CHAIN=$(build_vf)

# Validate media
[ ! -f "media/$PRIMARY_VIDEO" ] && echo "FATAL: media/$PRIMARY_VIDEO not found!" && exit 1
[ ! -f "media/$PRIMARY_AUDIO" ] && echo "FATAL: media/$PRIMARY_AUDIO not found!" && exit 1

# ----------------------------------------------------------
# Start background daemons
# ----------------------------------------------------------

# Timer daemon (writes status.txt + mode.txt)
python3 timer.py --config "$CONFIG_FILE" &
TIMER_PID=$!

# Audio controller (writes PCM to /tmp/audio_pipe)
python3 audio_controller.py --config "$CONFIG_FILE" &
AUDIO_PID=$!

# Chat bot (posts messages to YouTube chat, reads superchats)
BOT_PID=""
if [ "$BOT_ENABLED" = "True" ] || [ "$BOT_ENABLED" = "true" ]; then
    echo "Starting chat bot daemon..."
    python3 chat_bot.py --config "$CONFIG_FILE" &
    BOT_PID=$!
fi

# Initialize empty tip overlay file
touch tip_overlay.txt

# Cleanup handler
FFMPEG_PID=""

cleanup() {
    echo "Cleanup: killing all child processes..."
    # Kill the video switcher if running
    [ -n "$SWITCHER_PID" ] && kill "$SWITCHER_PID" 2>/dev/null
    # Kill FFmpeg
    [ -n "$FFMPEG_PID" ] && kill "$FFMPEG_PID" 2>/dev/null
    # Kill bot
    [ -n "$BOT_PID" ] && kill "$BOT_PID" 2>/dev/null
    # Kill daemons
    kill "$TIMER_PID" "$AUDIO_PID" 2>/dev/null
    wait "$TIMER_PID" "$AUDIO_PID" 2>/dev/null
    [ -n "$BOT_PID" ] && wait "$BOT_PID" 2>/dev/null
    rm -f /tmp/audio_pipe /tmp/ffmpeg.pid tip_overlay.txt tip_overlay.tmp
    echo "Cleanup complete."
    exit 0
}
trap cleanup EXIT SIGINT SIGTERM

# Wait for timer and audio controller to initialize
echo "Waiting for initialization..."
WAIT=0
while [ ! -f "status.txt" ] || [ ! -p "/tmp/audio_pipe" ]; do
    sleep 0.5
    WAIT=$((WAIT + 1))
    if [ "$WAIT" -gt 30 ]; then
        echo "FATAL: Initialization timeout (15s)!"
        exit 1
    fi
done
echo "Timer + Audio controller ready."

# ----------------------------------------------------------
# Helper: get current video mode from mode.txt
# ----------------------------------------------------------
get_video_mode() {
    local RAW=$(cat mode.txt 2>/dev/null || echo "STUDY")
    case "$RAW" in
        BREAK|ALERT_BREAK) echo "BREAK" ;;
        *)                 echo "STUDY" ;;
    esac
}

get_video_for_mode() {
    local MODE="$1"
    if [ "$SEGMENT_MODE" = true ] && [ "$MODE" = "BREAK" ]; then
        echo "media/$BREAK_VIDEO"
    else
        echo "media/$PRIMARY_VIDEO"
    fi
}

# ----------------------------------------------------------
# Video switcher (monitors mode.txt, kills FFmpeg via PID file)
# ----------------------------------------------------------
SWITCHER_PID=""
if [ "$SEGMENT_MODE" = true ]; then
    echo "Starting video switcher (segment mode)..."
    (
        LAST_VID_MODE=""
        while true; do
            VID_MODE=$(get_video_mode)
            if [ -n "$LAST_VID_MODE" ] && [ "$VID_MODE" != "$LAST_VID_MODE" ]; then
                echo "[Switcher] Video switch: $LAST_VID_MODE → $VID_MODE"
                # Kill FFmpeg via PID file (works across subshells)
                if [ -f /tmp/ffmpeg.pid ]; then
                    PID_TO_KILL=$(cat /tmp/ffmpeg.pid 2>/dev/null)
                    if [ -n "$PID_TO_KILL" ] && kill -0 "$PID_TO_KILL" 2>/dev/null; then
                        kill "$PID_TO_KILL" 2>/dev/null
                    fi
                fi
            fi
            LAST_VID_MODE="$VID_MODE"
            sleep 1
        done
    ) &
    SWITCHER_PID=$!
fi

# ----------------------------------------------------------
# Main FFmpeg loop
# ----------------------------------------------------------
while true; do
    [ -f "stream_done.flag" ] && echo "Done flag. Exiting." && break

    # Pick the correct video source based on current mode
    CUR_VID_MODE=$(get_video_mode)
    CURRENT_VIDEO=$(get_video_for_mode "$CUR_VID_MODE")

    echo "▶️  FFmpeg: video=$CURRENT_VIDEO (mode=$CUR_VID_MODE)"

    # -map 0:v:0  → ONLY video from the .mp4 (strips embedded audio)
    # -map 1:a:0  → ONLY audio from the FIFO pipe
    ffmpeg -nostdin -v warning -stats -re \
        -stream_loop -1 -i "$CURRENT_VIDEO" \
        -f s16le -ar 44100 -ac 2 -i /tmp/audio_pipe \
        -map 0:v:0 -map 1:a:0 \
        -vf "$VF_CHAIN" \
        -c:v libx264 -preset veryfast -tune stillimage \
        -b:v 3000k -maxrate 3000k -bufsize 6000k \
        -pix_fmt yuv420p -g 60 -keyint_min 60 \
        -c:a aac -b:a 128k -ar 44100 \
        -f flv "rtmp://a.rtmp.youtube.com/live2/${STREAM_KEY}" &

    FFMPEG_PID=$!
    # Write PID to file so the switcher can kill it across subshell boundary
    echo "$FFMPEG_PID" > /tmp/ffmpeg.pid

    wait "$FFMPEG_PID"
    EXIT_CODE=$?
    FFMPEG_PID=""
    rm -f /tmp/ffmpeg.pid

    [ -f "stream_done.flag" ] && echo "Stream timeline complete." && break

    # FFmpeg exited — determine why and how to proceed
    if [ "$SEGMENT_MODE" = true ]; then
        # Video switch — restart immediately with new video
        echo "[Main] FFmpeg exited (code $EXIT_CODE). Switching video segment..."
        sleep 0.3
    else
        # Unexpected exit — reconnect after short delay
        echo "[Main] FFmpeg exited (code $EXIT_CODE). Reconnecting in 3s..."
        sleep 3
    fi
done

wait "$TIMER_PID" "$AUDIO_PID" 2>/dev/null
echo "=== Stream finished. VOD processing begins on YouTube. ==="

