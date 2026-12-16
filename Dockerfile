# Production Docker image for ScoreSnap Studio (Hugging Face Spaces + Local Docker)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=7860 \
    HOME=/home/user \
    MPLCONFIGDIR=/tmp/matplotlib \
    XDG_CACHE_HOME=/tmp/cache

# System deps: ffmpeg (MP3), libsndfile1 (WAV), OpenCV/ONNX runtime libs
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    libsndfile1 \
    libglib2.0-0 \
    libgomp1 \
    libgl1 \
    && rm -rf /var/lib/apt/lists/*

# Hugging Face Spaces runs containers as non-root UID 1000
RUN useradd -m -u 1000 user

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt && \
    homr --init --no-title && \
    chmod -R a+rX /usr/local/lib/python3.12/site-packages/homr

COPY --chown=user:user app ./app
COPY --chown=user:user static ./static

RUN mkdir -p /app/data/jobs /tmp/matplotlib /tmp/cache && \
    chown -R user:user /app /home/user /tmp/matplotlib /tmp/cache

USER user

EXPOSE 7860

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-7860} --proxy-headers --forwarded-allow-ips='*'"]
