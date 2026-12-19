"""Always-on speech input (mic + VAD + faster-whisper) and interruptible speech output (Windows SAPI)."""
from __future__ import annotations

import collections
import os
import queue
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutTimeout
from typing import Callable, Optional

import numpy as np

try:
    import webrtcvad  # provided by the webrtcvad-wheels package
except Exception:  # falls back to an energy detector
    webrtcvad = None

FRAME_MS = 30


class ContinuousListener:
    """Keeps the microphone open and hands over one numpy clip per spoken utterance.

    Speech start needs ~180 ms of voiced audio inside a 300 ms window; the utterance ends after
    `silence_seconds` without speech. 300 ms of audio before the start is kept so first syllables
    aren't clipped. Audio is ignored while `is_muted()` is true.

    Barge-in: while `is_speaking()` is true (the assistant is talking through the speakers), the mic
    stays live but speech only counts once it is clearly louder than the assistant's own echo (the
    recent echo level times `barge_in_ratio`) for ~180 ms. Then `on_barge_in()` fires (the controller
    cuts the speech off) and the utterance is captured as usual.
    """

    def __init__(self, on_utterance: Callable[[np.ndarray], None], sample_rate: int = 16000,
                 silence_seconds: float = 0.8, max_seconds: float = 30, min_speech_seconds: float = 0.35,
                 aggressiveness: int = 2,
                 on_level: Optional[Callable[[float], None]] = None,
                 on_speech: Optional[Callable[[bool], None]] = None,
                 is_muted: Callable[[], bool] = lambda: False,
                 is_speaking: Callable[[], bool] = lambda: False,
                 on_barge_in: Optional[Callable[[], None]] = None,
                 barge_in_ratio: float = 1.8):
        self.sr = sample_rate
        self.frame = int(sample_rate * FRAME_MS / 1000)
        self.silence_seconds = silence_seconds
        self.max_seconds = max_seconds
        self.min_speech_seconds = min_speech_seconds
        self.on_utterance, self.on_level, self.on_speech, self.is_muted = on_utterance, on_level, on_speech, is_muted
        self.is_speaking, self.on_barge_in, self.barge_in_ratio = is_speaking, on_barge_in, float(barge_in_ratio)
        self.echo_hist: collections.deque = collections.deque(maxlen=60)   # mic level while we talk
        self._was_speaking = False
        self.barge_frames = 6   # of the last 10 frames (30 ms each) must be clearly louder than the echo
        self.vad = webrtcvad.Vad(int(aggressiveness)) if webrtcvad else None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.error: Optional[str] = None
        self._reset_state()
        self.noise = 0.004

    # ---- lifecycle
    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self):
        if self.running:
            return
        self._stop.clear()
        self.error = None
        self._thread = threading.Thread(target=self._run, daemon=True, name="listener")
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1.5)
        self._thread = None

    # ---- state machine (pure; fed 30 ms int16 frames, so it can be tested without a mic)
    def _reset_state(self):
        self.in_speech = False
        self.pre = collections.deque(maxlen=10)       # 300 ms pre-roll
        self.window = collections.deque(maxlen=10)    # recent voiced flags
        self.buf: list[np.ndarray] = []
        self.silence = 0.0
        self.voiced_time = 0.0
        self.barged = False

    def _is_voiced(self, frame: np.ndarray, rms: float) -> bool:
        loud = rms > max(0.005, self.noise * 2.2)
        if self.vad is not None:
            try:
                return loud and self.vad.is_speech(frame.tobytes(), self.sr)
            except Exception:
                pass
        return rms > max(0.012, self.noise * 3.0)

    def _echo_threshold(self) -> float:
        hist = list(self.echo_hist)[:-10]          # ignore the newest 300 ms (may be the user)
        audible = [h for h in hist if h > self.noise * 2.5]
        if len(audible) >= 10:
            base = float(np.percentile(audible, 75))   # typical level of our own voice at the mic
        elif len(hist) >= 30:
            base = self.noise * 2                        # nothing audible: headphones
        else:
            base = 0.05                                  # not enough to judge yet: be strict
        return max(base * self.barge_in_ratio, self.noise * 4, 0.015)

    def _start_speech(self, barged: bool):
        self.speech_started_at = time.time() - len(self.pre) * FRAME_MS / 1000
        self.in_speech = True
        self.barged = barged
        self.buf = list(self.pre)
        self.silence = 0.0
        self.voiced_time = sum(self.window) * FRAME_MS / 1000
        if self.on_speech:
            self.on_speech(True)
        if barged and self.on_barge_in:
            self.on_barge_in()

    def feed(self, frame: np.ndarray):
        # While Nova is talking, nothing new is picked up. If you were already mid-sentence when it
        # started (say, a quick "On it"), your sentence keeps recording so it isn't cut in half.
        if self.is_muted() and not self.in_speech:
            self.pre.clear()
            self.window.clear()
            if self.on_level:
                self.on_level(0.0)
            return
        f = frame.astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(f * f)) + 1e-9)
        if self.on_level:
            self.on_level(min(1.0, rms * 14))
        voiced = self._is_voiced(frame, rms)
        if not self.in_speech:
            speaking = self.is_speaking()
            if speaking != self._was_speaking:
                self.window.clear()
                self._was_speaking = speaking
            self.pre.append(frame)
            if speaking:
                self.echo_hist.append(rms)
                self.window.append(voiced and rms > self._echo_threshold())
                if sum(self.window) >= self.barge_frames:
                    self._start_speech(barged=True)
                return
            if not voiced:  # track the background level so the threshold adapts to the room
                self.noise = 0.95 * self.noise + 0.05 * rms
            self.window.append(voiced)
            if sum(self.window) >= 6:
                self._start_speech(barged=False)
            return
        self.buf.append(frame)
        if voiced:
            self.silence = 0.0
            self.voiced_time += FRAME_MS / 1000
        else:
            self.silence += FRAME_MS / 1000
        if self.silence >= self.silence_seconds or len(self.buf) * FRAME_MS / 1000 >= self.max_seconds:
            audio = np.concatenate(self.buf).astype(np.float32) / 32768.0
            long_enough = self.voiced_time >= self.min_speech_seconds
            barged = self.barged
            started = getattr(self, "speech_started_at", time.time() - len(self.buf) * FRAME_MS / 1000)
            self._reset_state()
            if self.on_speech:
                self.on_speech(False)
            if long_enough:
                self.on_utterance(audio, {"barge_in": barged, "start": started, "end": time.time()})

    def _run(self):
        try:
            import sounddevice as sd
        except Exception as e:
            self.error = f"sounddevice unavailable: {e}"
            return
        q: "queue.Queue[np.ndarray]" = queue.Queue()
        pending = np.zeros(0, dtype=np.int16)

        def cb(indata, frames, t, status):
            q.put(indata[:, 0].copy())

        try:
            with sd.InputStream(samplerate=self.sr, channels=1, dtype="int16", blocksize=self.frame, callback=cb):
                while not self._stop.is_set():
                    try:
                        data = q.get(timeout=0.2)
                    except queue.Empty:
                        continue
                    pending = np.concatenate([pending, data])
                    while len(pending) >= self.frame:
                        self.feed(pending[:self.frame])
                        pending = pending[self.frame:]
        except Exception as e:
            self.error = f"Microphone error: {e}"
        finally:
            self._reset_state()
            if self.on_level:
                self.on_level(0.0)


# Phrases Whisper tends to invent from noise or silence.
HALLUCINATIONS = {
    "you", "thank you", "thanks for watching", "thank you for watching", "thank you so much for watching",
    "please subscribe", "subscribe", "bye", "bye bye", "the end", "subtitles by the amaraorg community",
}


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s']", " ", text.lower())).strip()


def clean_transcript(text: str) -> str:
    text = re.sub(r"[\[\(][^\]\)]*[\]\)]", " ", text)   # [music], (silence)
    text = re.sub(r"\s+", " ", text).strip()
    n = normalize(text)
    if len(re.sub(r"[^a-z0-9]", "", n)) < 2 or n in HALLUCINATIONS:
        return ""
    return text


FILLERS = {"okay", "ok", "um", "uh", "hmm", "mm", "mhm", "yeah", "yep", "alright", "all right", "so", "right",
           "oh", "ah", "huh", "well", "cool", "nice", "great", "wow", "hello", "hi", "hey"}


class Transcriber:
    def __init__(self, model: str = "base.en", device: str = "cpu", compute_type: str = "int8", language: str = "en",
                 vocabulary: str = ""):
        self.model_name, self.device, self.compute_type, self.language = model, device, compute_type, language
        # Words Whisper should expect (app names etc.) noticeably improve short commands.
        self.prompt = vocabulary.strip() or None
        self._model = None
        self._lock = threading.Lock()

    def load(self):
        with self._lock:
            if self._model is None:
                from faster_whisper import WhisperModel
                threads = max(2, min(8, (os.cpu_count() or 4) // 2))   # ~physical cores
                self._model = WhisperModel(self.model_name, device=self.device, compute_type=self.compute_type,
                                           cpu_threads=threads if self.device == "cpu" else 0)
        return self._model

    def transcribe(self, audio: np.ndarray, sr: int = 16000) -> str:
        if audio.size < sr * 0.3:
            return ""
        model = self.load()
        segments, _ = model.transcribe(
            audio, language=self.language or None, beam_size=1, vad_filter=False,
            condition_on_previous_text=False, without_timestamps=True, initial_prompt=self.prompt,
        )
        kept = [s.text.strip() for s in segments
                if not (s.no_speech_prob > 0.6 and s.avg_logprob < -0.7)]
        return clean_transcript(" ".join(kept))


NATURAL_VOICES = [
    "en-US-AvaMultilingualNeural", "en-US-AndrewMultilingualNeural", "en-US-EmmaMultilingualNeural",
    "en-US-BrianMultilingualNeural", "en-US-AriaNeural", "en-US-GuyNeural", "en-US-JennyNeural",
    "en-GB-SoniaNeural", "en-GB-RyanNeural", "en-AU-NatashaNeural",
]


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    out: list[str] = []
    for p in parts:
        if out and len(out[-1]) < 25:   # don't make tiny fragments
            out[-1] += " " + p
        else:
            out.append(p)
    return [p for p in out if p.strip()]


class Speaker:
    """Background speech that can be interrupted instantly.

    engine "natural": Microsoft's neural voices through the free Edge read-aloud service (needs internet),
    decoded with miniaudio and played with sounddevice. Falls back to the built-in Windows (SAPI)
    voices if that fails. engine "windows": SAPI only.
    """

    SVSF_ASYNC = 1
    SVSF_PURGE = 2
    SR = 24000

    def __init__(self, enabled: bool = True, rate: int = 1, voice_hint: str = "",
                 on_start: Optional[Callable[[], None]] = None, on_done: Optional[Callable[[], None]] = None,
                 engine: str = "natural", natural_voice: str = "en-US-AvaMultilingualNeural",
                 on_error: Optional[Callable[[str], None]] = None):
        self.enabled = enabled
        self.rate = int(rate)
        self.voice_hint = voice_hint
        self.engine = engine
        self.natural_voice = natural_voice or NATURAL_VOICES[0]
        self.on_start, self.on_done, self.on_error = on_start, on_done, on_error
        self._q: "queue.Queue[Optional[str]]" = queue.Queue()
        self._interrupt = threading.Event()
        self._speaking = False
        self._last_end = 0.0
        self._natural_failed_at = 0.0
        self._sapi = None
        self._cache: dict[str, np.ndarray] = {}
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tts-synth")
        self.last_text = ""
        self.last_text_at = 0.0
        self._playing = False
        self._play_end = 0.0
        self._out_latency = 0.15                          # updated from the real output stream
        self._spoken: collections.deque = collections.deque(maxlen=30)   # (start, end, text)
        self._t = threading.Thread(target=self._run, daemon=True, name="tts")
        self._t.start()

    def busy(self, tail: Optional[float] = None) -> bool:
        """True while speaking, and until the sound has left the speakers and the room, so the mic
        doesn't pick up Nova's own voice."""
        if tail is None:
            tail = 0.5 + self._out_latency
        return self._speaking or not self._q.empty() or (time.time() - self._last_end) < tail

    def playing(self, tail: Optional[float] = None) -> bool:
        """True while audio is coming out of the speakers, plus the device's output delay and room echo."""
        if tail is None:
            tail = 0.35 + self._out_latency
        return self._playing or (time.time() - self._play_end) < tail

    def spoke_during(self, start: float, end: float, pad: float = 0.8) -> str:
        """The text Nova was saying at any point in [start, end] (padded for delay and echo)."""
        hits = [t for (s0, s1, t) in self._spoken if s0 - pad <= end and s1 + pad + self._out_latency >= start]
        if self._speaking and self.last_text_at <= end + pad:
            hits.append(self.last_text)
        return " ".join(hits)

    def say(self, text: str):
        if self.enabled and text.strip():
            self._interrupt.clear()
            self._q.put(text)

    def stop(self):
        self._interrupt.set()
        try:
            while True:
                self._q.get_nowait()
        except queue.Empty:
            pass

    def prewarm(self, phrases: list[str]):
        """Synthesize short stock phrases ahead of time so they play instantly."""
        if self.engine != "natural":
            return
        for p in phrases:
            try:
                self._cache[p] = self._synth(p)
            except Exception:
                return

    def close(self):
        self.stop()
        self._q.put(None)

    # ---- natural (neural) voice
    def _synth(self, text: str) -> np.ndarray:
        if text in self._cache:
            return self._cache[text]
        import asyncio

        import edge_tts
        import miniaudio

        rate = f"{self.rate * 5:+d}%"

        async def fetch() -> bytes:
            data = bytearray()
            async for chunk in edge_tts.Communicate(text, self.natural_voice, rate=rate).stream():
                if chunk["type"] == "audio":
                    data.extend(chunk["data"])
            return bytes(data)

        mp3 = asyncio.run(asyncio.wait_for(fetch(), timeout=12))
        if not mp3:
            raise RuntimeError("no audio returned")
        dec = miniaudio.decode(mp3, output_format=miniaudio.SampleFormat.SIGNED16, nchannels=1, sample_rate=self.SR)
        return np.frombuffer(dec.samples, dtype=np.int16)

    def _wait(self, fut):
        """Wait for a synthesis result, giving up the moment we're interrupted."""
        while True:
            if self._interrupt.is_set():
                return None
            try:
                return fut.result(timeout=0.03)
            except FutTimeout:
                continue

    def _speak_natural(self, text: str):
        import sounddevice as sd

        sentences = split_sentences(text) or [text]
        fut = self._pool.submit(self._synth, sentences[0])
        for i in range(len(sentences)):
            audio = self._wait(fut)
            if audio is None:
                return
            # synthesize the next sentence while this one plays
            fut = self._pool.submit(self._synth, sentences[i + 1]) if i + 1 < len(sentences) else None
            sd.play(audio, self.SR)
            try:
                lat = sd.get_stream().latency
                self._out_latency = float(lat if not isinstance(lat, (tuple, list)) else lat[-1])
            except Exception:
                pass
            self._playing = True
            try:
                while True:
                    if self._interrupt.is_set():
                        sd.stop()
                        return
                    if not sd.get_stream().active:
                        break
                    time.sleep(0.02)
            finally:
                self._playing = False
                self._play_end = time.time()

    # ---- Windows SAPI voice
    def _sapi_voice(self):
        if self._sapi is None and sys.platform == "win32":
            import pythoncom
            import win32com.client
            pythoncom.CoInitialize()
            v = win32com.client.Dispatch("SAPI.SpVoice")
            v.Rate = self.rate
            if self.voice_hint:
                for tok in v.GetVoices():
                    if self.voice_hint.lower() in tok.GetDescription().lower():
                        v.Voice = tok
                        break
            self._sapi = v
        return self._sapi

    def _speak_sapi(self, text: str):
        voice = self._sapi_voice()
        if voice is None:
            print(f"[tts] {text}")
            return
        voice.Speak(text, self.SVSF_ASYNC)
        self._playing = True
        try:
            while not voice.WaitUntilDone(30):
                if self._interrupt.is_set():
                    voice.Speak("", self.SVSF_ASYNC | self.SVSF_PURGE)
                    break
        finally:
            self._playing = False
            self._play_end = time.time()

    def _run(self):
        while True:
            text = self._q.get()
            if text is None:
                return
            if self._interrupt.is_set():
                continue
            self._speaking = True
            self.last_text, self.last_text_at = text, time.time()
            if self.on_start:
                self.on_start()
            try:
                use_natural = self.engine == "natural" and time.time() - self._natural_failed_at > 120
                if use_natural:
                    try:
                        self._speak_natural(text)
                    except Exception as e:
                        self._natural_failed_at = time.time()
                        if self.on_error:
                            self.on_error(f"Natural voice unavailable ({e}); using the Windows voice.")
                        if not self._interrupt.is_set():
                            self._speak_sapi(text)
                else:
                    self._speak_sapi(text)
            except Exception as e:
                print(f"[tts] error: {e}")
            self._speaking = False
            self._last_end = time.time()
            self._spoken.append((self.last_text_at, self._last_end, text))
            if self.on_done:
                self.on_done()
