import os, sys, time, threading
import test_app  # fakes for pyautogui/mss
os.environ["QT_QPA_PLATFORM"] = "offscreen"
import overlay_app.config as cfgmod
import tempfile
cfgmod.CONFIG_PATH = __import__("pathlib").Path(tempfile.gettempdir()) / "nova_test_config.json"
import overlay_app.__main__ as M
M.save_config = lambda c: None
M.Controller._first_run_check = lambda self: None
# keep tests offline and fast: no speech-model download, no voice pre-synthesis
M.Transcriber.load = lambda self: None
M.Speaker.prewarm = lambda self, phrases: None
from PySide6.QtWidgets import QApplication
import pytest

app = QApplication.instance() or QApplication([])


def pump(sec):
    end = time.time() + sec
    while time.time() < end:
        app.processEvents(); time.sleep(0.01)


@pytest.fixture
def ctl():
    c = M.Controller(app)
    c.said = []
    c.speaker.say = lambda t: c.said.append(t)
    c.ran = []
    c.task_time = 0.3

    class B:
        def __init__(s): s.updates = []
        def add_update(s, t): s.updates.append(t)
        def reset(s): pass
        def run(s, text, stop):
            c.ran.append(text)
            for _ in range(int(c.task_time / 0.02)):
                if stop.is_set(): raise M.Stopped()
                time.sleep(0.02)
            return f"Done with {text}."
    c.backend = B()
    yield c
    c.stop_all()
    if c.listener:
        c.listener.stop()
    if getattr(c.hotkeys, "stop", None):
        c.hotkeys.stop()
    c.orb.close()
    c.overlay.close()


def test_own_voice_is_ignored(ctl):
    now = time.time()
    ctl.speaker._spoken.append((now - 1.0, now - 0.3, "Got it."))
    assert ctl._is_echo("Got it.", {"start": now - 0.9, "end": now - 0.1})
    # the same words said later, when Nova was silent, are the user's
    assert not ctl._is_echo("Got it.", {"start": now + 5, "end": now + 6})
    # a real correction during speech is kept
    ctl.speaker._spoken.append((now - 3, now, "I sent the email to Nelson."))
    assert not ctl._is_echo("No, send it to Daniel instead", {"start": now - 1, "end": now})


def test_split_request_is_merged(ctl):
    ctl.on_heard("Open Word and write an email to my boss Nelson letting him know that I have")
    pump(0.2)
    ctl.on_heard("figured out how to port the app.")
    pump(1.5)
    assert ctl.ran == ["Open Word and write an email to my boss Nelson letting him know that I have "
                       "figured out how to port the app."]


def test_one_ack_and_one_final_reply(ctl):
    # three requests in a row: queued behind each other (the task loop hasn't started yet)
    ctl.tasks.put("open notepad.")
    ctl.tasks.put("type hello.")
    ctl.enqueue("save it.")
    pump(2.0)
    assert ctl.ran == ["open notepad.", "type hello.", "save it."]
    acks = [s for s in ctl.said if s in M.ACKS]
    replies = [s for s in ctl.said if s.startswith("Done with")]
    assert len(acks) <= 1 and replies == ["Done with save it.."], ctl.said


def test_correction_mid_task_is_silent(ctl):
    ctl.task_time = 2.0
    ctl.enqueue("write the letter.")
    pump(0.1)
    ctl.on_heard("His name is Nelson.")
    pump(2.5)
    assert ctl.backend.updates == ["His name is Nelson."], (ctl.backend.updates, ctl.ran)
    assert [s for s in ctl.said if s in M.ACKS] == [ctl.said[0]], ctl.said


def test_pill_states(ctl):
    o = ctl.orb
    o.set_listening(True); o.set_status("listening", "Listening")
    assert o.label == "Listening"
    o.set_status("thinking", ""); assert o.label == "Working"
    o.set_status("acting", ""); assert o.label == "Working"
    o.set_status("listening", "")           # brief gap between steps: no flicker
    assert o.label == "Working"
    pump(1.1)
    assert o.label == "Listening"
    o.set_listening(False); o.set_status("idle", "Mic off")
    assert o.label == "Off"
