"""Aria's Kokoro voice from the app's side: /api/config, /api/speak and the admin voice test,
against a fake voice service (the real one is tested in voice/tests)."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient

from assistant import app as appmod, auth, db, voice

H = {"X-Admin": "1"}
WAV = b"RIFF....WAVEfake"


class FakeVoice(BaseHTTPRequestHandler):
    calls = []
    fail = False

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeVoice.calls.append(body)
        if FakeVoice.fail:
            self.send_response(503); self.end_headers(); return
        if body["text"] == "—":
            self.send_response(204); self.end_headers(); return
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Content-Length", str(len(WAV)))
        self.end_headers()
        self.wfile.write(WAV)

    def log_message(self, *a):
        pass


@pytest.fixture()
def service(monkeypatch):
    srv = HTTPServer(("127.0.0.1", 0), FakeVoice)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    FakeVoice.calls, FakeVoice.fail = [], False
    monkeypatch.setattr(voice, "VOICE_URL", f"http://127.0.0.1:{srv.server_port}")
    voice._cache.clear()
    yield FakeVoice
    srv.shutdown()


@pytest.fixture()
def client(fresh_db, monkeypatch):
    monkeypatch.setattr(auth, "_setup_code", None)
    monkeypatch.setattr(auth, "SETUP_CODE_PATH", str(fresh_db.DB_PATH) + ".code")
    auth._fails.clear()
    appmod._ask_hits.clear()
    appmod._speak_hits.clear()
    with TestClient(appmod.app, base_url="https://testserver") as c:
        yield c


def login(c):
    r = c.post("/admin/api/setup", json={"code": auth.setup_code(), "username": "owner", "password": "correct horse"}, headers=H)
    assert r.status_code == 200


def test_without_voice_service_orb_uses_browser(client, monkeypatch):
    monkeypatch.setattr(voice, "VOICE_URL", "")
    assert client.get("/api/config").json()["voice"] == "browser"
    assert client.post("/api/speak", json={"text": "Hello"}).status_code == 404


def test_speak_uses_saved_voice_and_caches(client, service):
    assert client.get("/api/config").json()["voice"] == "kokoro"
    for _ in range(2):
        r = client.post("/api/speak", json={"text": "Hello  there."})
        assert r.status_code == 200 and r.content == WAV and r.headers["content-type"] == "audio/wav"
    assert service.calls == [{"text": "Hello there.", "voice": "bf_emma", "speed": 0.95}]   # second from cache
    assert client.post("/api/speak", json={"text": "—"}).status_code == 204


def test_voice_off_in_settings(client, service):
    db.set_settings({"voice_engine": "browser"})
    assert client.get("/api/config").json()["voice"] == "browser"
    assert client.post("/api/speak", json={"text": "Hello"}).status_code == 404


def test_voice_service_down_gives_503(client, service):
    service.fail = True
    assert client.post("/api/speak", json={"text": "Hello"}).status_code == 503


def test_speak_rate_limited(client, service, monkeypatch):
    monkeypatch.setattr(appmod, "SPEAK_PER_MINUTE", 3)
    codes = [client.post("/api/speak", json={"text": f"Hi {i}"}).status_code for i in range(4)]
    assert codes == [200, 200, 200, 429]


def test_admin_voice_settings_and_test(client, service):
    assert client.post("/admin/api/voice-test", json={"voice_name": "bf_lily", "voice_speed": "1"}, headers=H).status_code == 401
    login(client)
    assert client.post("/admin/api/settings", json={"voice_name": "am_adam"}, headers=H).status_code == 400
    assert client.post("/admin/api/settings", json={"voice_speed": "3"}, headers=H).status_code == 400
    assert client.post("/admin/api/settings", json={"voice_name": "bf_isabella", "voice_speed": "0.9"}, headers=H).status_code == 200
    r = client.post("/admin/api/voice-test", json={"voice_name": "bf_lily", "voice_speed": "1.0", "text": "Hi"}, headers=H)
    assert r.status_code == 200 and service.calls[-1] == {"text": "Hi", "voice": "bf_lily", "speed": 1.0}
    client.post("/api/speak", json={"text": "Saved voice"})
    assert service.calls[-1]["voice"] == "bf_isabella" and service.calls[-1]["speed"] == 0.9
    assert client.post("/admin/api/settings", json={"voice_name": "af_heart"}, headers=H).status_code == 200
    assert client.post("/admin/api/settings", json={"voice_name": "af_sky"}, headers=H).status_code == 200


def test_titles_are_said_in_full():
    assert voice.sayable("Dr. Manjunath Haridas, e.g. hernia, vs. open. Call No. 5.") == \
        "Doctor Manjunath Haridas, for example, hernia, versus open. Call Number 5."
    assert voice.sayable("Ask Dr Haridas. Drs. Rao and Mr. Iyer.") == "Ask Doctor Haridas. Doctors Rao and Mister Iyer."
    assert voice.sayable("Address: 12 Drive Rd.") == "Address: 12 Drive Rd."
