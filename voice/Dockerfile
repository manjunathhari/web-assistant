# Aria's voice: Kokoro v1.0 through Pipecat, as in the JARVIS voice helper. Reachable only by
# Aria's app on the internal network (see deploy/docker-compose.yml).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 HOST=0.0.0.0 PORT=8000 \
    KOKORO_MODEL=/models/kokoro-v1.0.onnx KOKORO_VOICES=/models/voices-v1.0.bin \
    HF_HUB_OFFLINE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY aria_voice ./aria_voice
# The voice files are part of the image (about 350 MB), checked against their pinned SHA-256.
RUN python -m aria_voice.fetch_models /models
RUN useradd --system --uid 10002 --home /app voice
USER voice
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"
CMD ["python", "-m", "aria_voice.server"]
