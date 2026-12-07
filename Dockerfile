# Website assistant server. Data (database, master key, notes) lives in the /app/data volume.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 HOST=0.0.0.0 PORT=4800 \
    ASSISTANT_NOTES_DIR=/app/data/notes MEANING_MODEL_DIR=/app/models HF_HUB_OFFLINE=1
WORKDIR /app
COPY requirements.txt requirements-meaning.txt ./
RUN pip install -r requirements.txt -r requirements-meaning.txt
# Meaning search's model (bge-small-en-v1.5, about 130 MB) is baked into the image, so the server
# never downloads anything at run time. Embedding a test sentence here fails the build if it can't load.
RUN HF_HUB_OFFLINE=0 python -c "from fastembed import TextEmbedding; \
m = TextEmbedding('BAAI/bge-small-en-v1.5', cache_dir='/app/models'); \
v = list(m.embed(['gallbladder removal by keyhole surgery'])); assert len(v[0]) == 384; print('meaning model ready')"
# The reranker (ms-marco-MiniLM-L-12-v2, about 120 MB), checked the same way: the page that answers must score higher.
RUN HF_HUB_OFFLINE=0 python -c "from fastembed.rerank.cross_encoder import TextCrossEncoder; \
r = TextCrossEncoder('Xenova/ms-marco-MiniLM-L-12-v2', cache_dir='/app/models'); \
s = list(r.rerank('how is the gallbladder removed', ['The gallbladder is removed through small keyhole cuts.', 'Our clinic has free parking.'])); \
assert s[0] > s[1], s; print('reranker ready')"
COPY assistant ./assistant
COPY build.py run_assistant.py ./
RUN useradd --system --uid 10001 --home /app assistant \
    && mkdir -p data viewer && chown -R assistant /app/data /app/viewer /app/models
USER assistant
EXPOSE 4800
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:4800/api/config', timeout=3)"
CMD ["python", "-m", "assistant.app"]
