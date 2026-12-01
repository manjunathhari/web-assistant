# Website assistant server. Data (database, master key, notes) lives in the /app/data volume.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 HOST=0.0.0.0 PORT=4800 \
    ASSISTANT_NOTES_DIR=/app/data/notes
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY assistant ./assistant
COPY build.py run_assistant.py ./
RUN useradd --system --uid 10001 --home /app assistant \
    && mkdir -p data viewer && chown -R assistant /app/data /app/viewer
USER assistant
EXPOSE 4800
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:4800/api/config', timeout=3)"
CMD ["python", "-m", "assistant.app"]
