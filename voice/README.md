# Aria's voice service

Kokoro v1.0 through Pipecat 1.17, adapted from the JARVIS voice helper
(manjunathhari/jarvisdesktop, `helper/`). `text.py` is the helper's text rules unchanged;
`pipeline.py` is the helper's Kokoro pipeline with the speaker output swapped for one that hands
the audio back to the web request. The Kokoro files are downloaded at image build and checked
against the SHA-256 values JARVIS pins.

    POST /speak  {"text": "...", "voice": "bf_emma", "speed": 0.95}  ->  audio/wav (204: nothing to say)
    GET  /health

Tests: `pytest` here (set KOKORO_MODEL and KOKORO_VOICES to also run the real-voice test).
