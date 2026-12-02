"""The service with a fake voice: no Kokoro files needed."""

import asyncio
import io
import os
import wave

import pytest
from fastapi.testclient import TestClient
from pipecat.frames.frames import TTSAudioRawFrame, TTSStartedFrame, TTSStoppedFrame
from pipecat.services.tts_service import TTSService

from aria_voice import server
from aria_voice.pipeline import WebSpeaker


class FakeKokoro:
    voices = {"bf_emma": None, "bf_isabella": None}


class FakeTTS(TTSService):
    """Says every piece as 0.1 s of a quiet tone per word."""

    def __init__(self):
        super().__init__(push_start_frame=True, push_stop_frames=True, stop_frame_timeout_s=20.0,
                         sample_rate=24000)
        self._kokoro = FakeKokoro()
        self.heard: list[str] = []

    async def run_tts(self, text, context_id):
        self.heard.append(text)
        for _ in text.split():
            await asyncio.sleep(0.01)
            yield TTSAudioRawFrame(audio=b"\x10\x00" * 2400, sample_rate=24000, num_channels=1,
                                   context_id=context_id)


@pytest.fixture
def client():
    tts = FakeTTS()
    app = server.create_app(lambda: WebSpeaker(lambda: tts))
    with TestClient(app) as c:
        c.tts = tts
        yield c


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["ok"] and "bf_emma" in r.json()["voices"]


def test_speak_returns_wav_per_piece(client):
    for text, words in (("Hello there.", 2), ("How may I help you today?", 6)):
        r = client.post("/speak", json={"text": text, "voice": "bf_emma", "speed": 0.95})
        assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
        w = wave.open(io.BytesIO(r.content))
        assert w.getframerate() == 24000 and w.getnframes() == 2400 * words


def test_nothing_to_say(client):
    assert client.post("/speak", json={"text": "—"}).status_code == 204
    assert client.tts.heard == []


def test_bad_input(client):
    assert client.post("/speak", json={"text": "Hi", "voice": "nobody"}).status_code == 400
    assert client.post("/speak", json={"text": "Hi", "speed": "fast"}).status_code == 400
    assert client.post("/speak", content=b"x").status_code == 400


def test_token(client, monkeypatch):
    monkeypatch.setattr(server, "TOKEN", "s3cret")
    assert client.post("/speak", json={"text": "Hi"}).status_code == 403
    r = client.post("/speak", json={"text": "Hi"}, headers={"x-voice-token": "s3cret"})
    assert r.status_code == 200


@pytest.mark.skipif(not os.environ.get("KOKORO_MODEL"), reason="needs the real Kokoro files")
def test_real_kokoro():
    with TestClient(server.create_app()) as c:
        r = c.post("/speak", json={"text": "How may I help you?", "voice": "bf_emma"})
        w = wave.open(io.BytesIO(r.content))
        assert w.getnframes() / w.getframerate() > 0.8
