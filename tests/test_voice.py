import sys, wave
import numpy as np
from pathlib import Path

FIX = Path(__file__).resolve().parent / "fixtures"
from overlay_app import voice as V


def load(path):
    w = wave.open(path)
    a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
    sr = w.getframerate()
    idx = np.arange(0, len(a), sr / 16000)
    return np.interp(idx, np.arange(len(a)), a).astype(np.int16)


def stream(*parts):
    rng = np.random.default_rng(0)
    out = []
    for p in parts:
        if isinstance(p, float):
            out.append((rng.normal(0, 60, int(16000 * p))).astype(np.int16))   # quiet room noise
        else:
            out.append(p)
    return np.concatenate(out)


def click():
    c = np.zeros(int(16000 * 0.04), dtype=np.int16)
    c[:200] = (np.random.default_rng(1).normal(0, 9000, 200)).astype(np.int16)
    return c


def run(audio, use_vad=True, muted=lambda: False):
    got = []
    L = V.ContinuousListener(lambda a, m: got.append(a), is_muted=muted)
    if not use_vad:
        L.vad = None
    for i in range(0, len(audio) - 480, 480):
        L.feed(audio[i:i + 480])
    return got


def test_two_utterances_and_click_ignored():
    s1, s2 = load(str(FIX / "s1.wav")), load(str(FIX / "s2.wav"))
    audio = stream(1.0, s1, 1.5, click(), 1.0, click(), 1.0, s2, 1.5)
    for vad in (True, False):
        got = run(audio, use_vad=vad)
        assert len(got) == 2, (vad, [len(g) / 16000 for g in got])
        assert abs(len(got[0]) / 16000 - (len(s1) / 16000 + 1.1)) < 0.8


def test_muted_drops_audio():
    s1 = load(str(FIX / "s1.wav"))
    assert run(stream(1.0, s1, 1.5), muted=lambda: True) == []


def test_clean_transcript():
    assert V.clean_transcript(" Thank you. ") == ""
    assert V.clean_transcript("[Music]") == ""
    assert V.clean_transcript("Open Notepad.") == "Open Notepad."
    assert V.normalize("Stop!") == "stop"


def run_barge(audio, speaking_until, ratio=1.8):
    """Feed frames; is_speaking() is true for the first `speaking_until` seconds."""
    got, barges = [], []
    pos = {"t": 0.0}
    L = V.ContinuousListener(lambda a, m: got.append(m), is_speaking=lambda: pos["t"] < speaking_until,
                             on_barge_in=lambda: barges.append(pos["t"]), barge_in_ratio=ratio)
    for i in range(0, len(audio) - 480, 480):
        pos["t"] = i / 16000
        L.feed(audio[i:i + 480])
    return got, barges


def echo_of(x, gain=0.25, delay=0.05):
    d = int(16000 * delay)
    y = np.zeros(len(x) + d, dtype=np.float32)
    y[d:] = x.astype(np.float32) * gain
    # crude room: add a smeared copy
    y[d + 400:] += x[: len(x) - 400 + 0].astype(np.float32)[: len(y) - d - 400] * gain * 0.3
    return y


def mix(*tracks):
    n = max(len(t) for t in tracks)
    out = np.zeros(n, dtype=np.float32)
    for t in tracks:
        out[: len(t)] += t
    return np.clip(out, -32768, 32767).astype(np.int16)


def test_echo_alone_does_not_barge_in():
    tts = load(str(FIX / "tts.wav"))
    audio = mix(stream(0.5).astype(np.float32), np.concatenate([np.zeros(8000), echo_of(tts)]))
    got, barges = run_barge(audio, speaking_until=len(audio) / 16000)
    assert barges == [] and got == []


def test_user_talking_over_assistant_barges_in():
    tts, user = load(str(FIX / "tts.wav")), load(str(FIX / "s2.wav"))
    start = 3.0   # user starts talking 3 s into the assistant's reply
    user_track = np.concatenate([np.zeros(int(16000 * (0.5 + start))), user.astype(np.float32)])
    audio = mix(stream(0.5 + len(tts) / 16000 + 2).astype(np.float32),
                np.concatenate([np.zeros(8000), echo_of(tts)]), user_track)
    got, barges = run_barge(audio, speaking_until=0.5 + len(tts) / 16000)
    assert len(barges) == 1 and start + 0.5 < barges[0] < start + 0.5 + 0.8, barges
    assert got and got[0]["barge_in"] is True


def test_sentence_in_progress_survives_mute():
    """If Nova starts talking while you're mid-sentence, your sentence isn't cut in half."""
    s1 = load(str(FIX / "s1.wav"))
    audio = stream(1.0, s1, 1.5)
    got = []
    state = {"t": 0.0}
    L = V.ContinuousListener(lambda a, m: got.append(a), is_muted=lambda: 1.6 < state["t"] < 2.4)
    for i in range(0, len(audio) - 480, 480):
        state["t"] = i / 16000
        L.feed(audio[i:i + 480])
    assert len(got) == 1 and len(got[0]) / 16000 > len(s1) / 16000 - 0.2
