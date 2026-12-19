import sys, time, types, threading
import numpy as np


class FakeStream:
    def __init__(self): self.end = 0
    @property
    def active(self): return time.time() < self.end


fake_sd = types.ModuleType("sounddevice")
_stream = FakeStream()
played = []
fake_sd.play = lambda a, sr: (played.append(len(a) / sr), setattr(_stream, "end", time.time() + len(a) / sr))
fake_sd.stop = lambda: setattr(_stream, "end", 0)
fake_sd.get_stream = lambda: _stream
sys.modules["sounddevice"] = fake_sd

from overlay_app import voice as V  # noqa: E402


def make(synth_delay=0.0):
    sp = V.Speaker(engine="natural")
    def synth(text):
        time.sleep(synth_delay)
        return np.zeros(int(24000 * 0.08 * len(text.split())), dtype=np.int16)   # ~80 ms per word
    sp._synth = synth
    return sp


def test_interrupt_during_playback_is_fast():
    sp = make()
    sp.say("This is a fairly long reply that keeps going for quite a while so we can interrupt it.")
    time.sleep(0.4)
    assert sp.playing(0)
    t0 = time.time(); sp.stop()
    while sp.playing(0) and time.time() - t0 < 1: time.sleep(0.005)
    assert time.time() - t0 < 0.1


def test_interrupt_while_synthesizing_next_sentence():
    sp = make(synth_delay=0.5)
    played.clear()
    sp.say("First sentence here is short enough. Second sentence takes a while to synthesize. Third one.")
    time.sleep(0.6 + 0.5)   # first played, second being synthesized
    t0 = time.time(); sp.stop()
    time.sleep(0.8)
    assert len(played) <= 2 and not sp._speaking, played


def test_cache_used():
    sp = make(synth_delay=0.3)
    sp._cache["On it."] = np.zeros(100, dtype=np.int16)
    t0 = time.time(); sp.say("On it.")
    while not played or time.time() - t0 > 2: time.sleep(0.005); break
    time.sleep(0.1)
    assert time.time() - t0 < 0.3
