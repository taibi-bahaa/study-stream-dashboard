# ---------------------------------------------------------------------------
# StudyWithMe — Alpine + FFmpeg + Python/Flask Headless Streaming Container
# ---------------------------------------------------------------------------
# Optimized for minimal footprint on low-resource VPS instances.
# PID 1 = server.py (Flask dashboard), which spawns stream.sh on demand.
# ---------------------------------------------------------------------------

FROM alpine:3.18

# Install system packages
RUN apk add --no-cache \
    ffmpeg \
    python3 \
    py3-pip \
    bash \
    coreutils \
    tzdata \
    fontconfig

WORKDIR /app

# Install Python dependencies first (layer caching)
COPY requirements.txt .
RUN pip3 install --no-cache-dir --break-system-packages -r requirements.txt

# Copy application code
COPY . /app/

# Set permissions and create required directories
RUN chmod +x /app/stream.sh && \
    mkdir -p /app/media /app/config /app/static

EXPOSE 8080

# The Flask dashboard is the master process (PID 1)
CMD ["python3", "server.py"]
