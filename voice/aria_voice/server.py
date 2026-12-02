"""Aria's voice service: text in, WAV out. Only Aria's own app can reach it (internal network).

    python -m aria_voice.server           (port 8000; set PORT)

    POST /speak   {"text": "...", "voice": "bf_emma", "speed": 0.95}  ->  audio/wav
                  (204 when the text has nothing to say)
    GET  /health  {"ok": true, "voices": [...]}

Settings (environment):
    KOKORO_MODEL, KOKORO_VOICES   the Kokoro v1.0 files (baked into the image, checked by SHA-256)
    VOICE_DEFAULT                 voice used when a request names none (bf_emma)
    VOICE_TOKEN                   optional: requests must send it as X-Voice-Token
"""

import contextlib
import hmac
import io
import os
import wave

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from aria_voice.pipeline import DEFAULT_VOICE, SpeakFailed, WebSpeaker, kokoro_tts

MAX_TEXT = 600  # characters in one piece; the orb sends a sentence or two at a time

MODEL = os.environ.get("KOKORO_MODEL", "/models/kokoro-v1.0.onnx")
VOICES = os.environ.get("KOKORO_VOICES", "/models/voices-v1.0.bin")
VOICE = os.environ.get("VOICE_DEFAULT", DEFAULT_VOICE)
TOKEN = os.environ.get("VOICE_TOKEN", "")


def make_speaker() -> WebSpeaker:
    return WebSpeaker(lambda: kokoro_tts(MODEL, VOICES, VOICE, 1.0))


def to_wav(pcm: bytes, rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def create_app(speaker_factory=make_speaker) -> FastAPI:
    state: dict = {"speaker": None}

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        speaker = speaker_factory()
        await speaker.start()
        state["speaker"] = speaker
        print(f"voice ready: {len(speaker.voices())} voices, default {VOICE}", flush=True)
        yield
        await speaker.close()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    def check_token(request: Request):
        if TOKEN and not hmac.compare_digest(request.headers.get("x-voice-token", ""), TOKEN):
            raise HTTPException(403, "wrong voice token")

    @app.get("/health")
    def health():
        speaker = state["speaker"]
        ok = speaker is not None and speaker.running
        return JSONResponse(
            {"ok": ok, "voices": speaker.voices() if ok else [], "default": VOICE},
            status_code=200 if ok else 503,
        )

    @app.post("/speak")
    async def speak(request: Request):
        check_token(request)
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(400, 'Send JSON like {"text": "..."}') from None
        text = str((body or {}).get("text", ""))[:MAX_TEXT]
        speaker = state["speaker"]
        if speaker is None:
            raise HTTPException(503, "voice not ready")
        voice = str(body.get("voice") or VOICE)
        if voice not in speaker.voices():
            raise HTTPException(400, "unknown voice")
        try:
            speed = float(body.get("speed", 1.0))
        except (TypeError, ValueError):
            raise HTTPException(400, "speed must be a number") from None
        try:
            pcm, rate = await speaker.speak(text, voice, speed)
        except SpeakFailed as e:
            raise HTTPException(503, str(e)) from None
        if not pcm:
            return Response(status_code=204)
        return Response(to_wav(pcm, rate), media_type="audio/wav")

    return app


def main():
    import uvicorn

    uvicorn.run(create_app(), host=os.environ.get("HOST", "0.0.0.0"), port=int(os.environ.get("PORT", "8000")))


if __name__ == "__main__":
    main()
