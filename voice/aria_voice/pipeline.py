"""Pipecat pipeline that makes Aria's voice with Kokoro.

Adapted from the JARVIS voice helper (manjunathhari/jarvisdesktop,
helper/jarvis_voice_helper/pipeline.py): the same Pipecat version, the same Kokoro v1.0 service
and settings, and the same rule that the voice never downloads anything. The one difference is
the end of the pipeline: the helper plays George on the PC's speaker, while Aria's audio is
collected (as the helper's self-test AudioCollector does) and sent to the visitor's browser.
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from loguru import logger
from pipecat.frames.frames import (
    Frame,
    TTSAudioRawFrame,
    TTSSpeakFrame,
    TTSStoppedFrame,
    TTSUpdateSettingsFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker, ProcessorUnusablePolicy
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.workers.runner import WorkerRunner

from aria_voice.text import speakable

SAMPLE_RATE = 24000  # Kokoro's native rate
MIN_SPEED, MAX_SPEED = 0.5, 2.0  # the range Kokoro accepts
START_TIMEOUT_SECS = 60.0
CLOSE_TIMEOUT_SECS = 5.0
PIECE_TIMEOUT_SECS = 30.0  # one piece of text, made on the CPU
# Pipecat ends a piece early if the voice is quiet this long. Kokoro makes the first chunk of a
# piece before any sound comes out, which can take a few seconds on a busy CPU, so this must be
# longer than that. (A finished piece ends at once; this is only the give-up time.)
STOP_AFTER_QUIET_SECS = 20.0
DEFAULT_VOICE = "bf_emma"


class ModelMissing(Exception):
    """A Kokoro file is not where it should be."""


def clamp_speed(speed: float) -> float:
    return min(MAX_SPEED, max(MIN_SPEED, float(speed)))


def kokoro_tts(model_path: str, voices_path: str, voice: str, speed: float) -> FrameProcessor:
    """The Kokoro voice. Never downloads: missing files raise ModelMissing first."""
    for label, path in (("model", model_path), ("voices", voices_path)):
        if not Path(path).is_file():
            raise ModelMissing(f"speech {label} file not found: {path}")

    from pipecat.services.kokoro.tts import KokoroTTSService
    from pipecat.transcriptions.language import Language

    return KokoroTTSService(
        model_path=model_path,
        voices_path=voices_path,
        # As in JARVIS: one odd piece of text that makes no sound must not write the voice off.
        max_consecutive_zero_audio_contexts=0,
        stop_frame_timeout_s=STOP_AFTER_QUIET_SECS,
        settings=KokoroTTSService.Settings(
            voice=voice, language=Language.EN_GB, speed=clamp_speed(speed)
        ),
    )


@dataclass
class Piece:
    """One piece of text being made into sound, and the sound so far."""

    text: str
    pcm: bytearray = field(default_factory=bytearray)
    rates: set[int] = field(default_factory=set)
    done: asyncio.Event = field(default_factory=asyncio.Event)


class WebOutput(FrameProcessor):
    """Takes the place of the helper's sound output: keeps each piece's audio for the request
    waiting for it, and passes every frame on."""

    def __init__(self):
        super().__init__()
        self.current: Piece | None = None

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        piece = self.current
        if piece is not None and direction == FrameDirection.DOWNSTREAM:
            if isinstance(frame, TTSAudioRawFrame):
                piece.rates.add(frame.sample_rate)
                piece.pcm += frame.audio
            elif isinstance(frame, TTSStoppedFrame):
                piece.done.set()
        await self.push_frame(frame, direction)


def build_pipeline(tts: FrameProcessor, output: FrameProcessor) -> PipelineWorker:
    """The voice, then the web output. Settings as in the JARVIS helper."""
    return PipelineWorker(
        Pipeline([tts, output]),
        params=PipelineParams(audio_out_sample_rate=SAMPLE_RATE),
        enable_rtvi=False,
        enable_turn_tracking=False,
        idle_timeout_secs=None,
        cancel_on_idle_timeout=False,
        # A voice that can no longer work ends the pipeline; /health then says so and the orb
        # falls back to the browser's own voice. Never alive but mute.
        processor_unusable_policy=ProcessorUnusablePolicy.CANCEL,
    )


class SpeakFailed(Exception):
    """The voice did not finish a piece in time, or is not running."""


class WebSpeaker:
    """Keeps one Kokoro pipeline running and makes pieces of text into sound, one at a time."""

    def __init__(self, tts_factory: Callable[[], FrameProcessor]):
        self._tts_factory = tts_factory
        self._tts: Any = None
        self._output = WebOutput()
        self._worker: PipelineWorker | None = None
        self._runner_task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()
        self._voice: str | None = None
        self._speed: float | None = None

    @property
    def running(self) -> bool:
        return self._runner_task is not None and not self._runner_task.done()

    def voices(self) -> list[str]:
        kokoro = getattr(self._tts, "_kokoro", None)
        return sorted(kokoro.voices) if kokoro is not None else []

    async def start(self) -> None:
        self._tts = self._tts_factory()
        settings = getattr(self._tts, "_settings", None)
        self._voice = getattr(settings, "voice", None)
        self._speed = getattr(settings, "speed", None)
        worker = build_pipeline(self._tts, self._output)
        started = asyncio.Event()

        @worker.event_handler("on_pipeline_started")
        async def _on_started(_worker: Any, _frame: Any) -> None:
            started.set()

        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(worker)
        runner_task = asyncio.create_task(runner.run())
        waiter = asyncio.create_task(started.wait())
        try:
            await asyncio.wait(
                {runner_task, waiter}, timeout=START_TIMEOUT_SECS, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            waiter.cancel()
        if not started.is_set():
            runner_task.cancel()
            raise RuntimeError("speech pipeline did not start")
        self._worker, self._runner_task = worker, runner_task

    async def speak(self, text: str, voice: str, speed: float) -> tuple[bytes, int]:
        """Make `text` into 16-bit mono PCM. Returns (pcm, sample rate); no sound gives b""."""
        text = " ".join(text.split())
        if not speakable(text):
            return b"", SAMPLE_RATE
        speed = clamp_speed(speed)
        async with self._lock:
            worker = self._worker
            if worker is None or not self.running:
                raise SpeakFailed("the voice is not running")
            if voice != self._voice or speed != self._speed:
                from pipecat.services.kokoro.tts import KokoroTTSService

                await worker.queue_frame(
                    TTSUpdateSettingsFrame(delta=KokoroTTSService.Settings(voice=voice, speed=speed))
                )
                self._voice, self._speed = voice, speed
            piece = Piece(text)
            self._output.current = piece
            try:
                await worker.queue_frame(TTSSpeakFrame(text))
                try:
                    await asyncio.wait_for(piece.done.wait(), PIECE_TIMEOUT_SECS)
                except TimeoutError:
                    if not piece.pcm:
                        raise SpeakFailed("the voice made no sound in time") from None
                    logger.warning("piece had sound but no end; sending what there is")
            finally:
                self._output.current = None
        if not piece.pcm:
            logger.warning(f"unspoken piece: chars={len(text)}")
            return b"", SAMPLE_RATE
        rate = piece.rates.pop() if len(piece.rates) == 1 else SAMPLE_RATE
        return bytes(piece.pcm[: len(piece.pcm) // 2 * 2]), rate

    async def close(self) -> None:
        worker, task = self._worker, self._runner_task
        self._worker = self._runner_task = None
        if worker is None or task is None:
            return
        await worker.cancel()
        try:
            await asyncio.wait_for(task, CLOSE_TIMEOUT_SECS)
        except (TimeoutError, asyncio.CancelledError):
            task.cancel()


__all__ = [
    "DEFAULT_VOICE",
    "SAMPLE_RATE",
    "ModelMissing",
    "SpeakFailed",
    "WebSpeaker",
    "kokoro_tts",
]
