import base64
import io
import json
import sys
import threading
import types
from pathlib import Path

import pytest
from PIL import Image


# ---- fake pyautogui / mss so the executor can run headless
calls = []


class FakeGUI(types.ModuleType):
    KEYBOARD_KEYS = ["enter", "esc", "win", "winright", "ctrl", "ctrlright", "alt", "altright", "shift",
                     "shiftright", "tab", "backspace", "delete", "pageup", "pagedown", "up", "down", "left",
                     "right", "home", "end", "space", "a", "l", "t", "v", "+", "-", "f5", "printscreen",
                     "volumeup", "capslock", "apps", "insert"]
    PAUSE = 0
    FAILSAFE = True
    FAILSAFE_POINTS = []

    def __getattr__(self, name):
        def f(*a, **k):
            calls.append((name, a, k))
            if name == "position":
                return (100, 200)
        return f


sys.modules["pyautogui"] = FakeGUI("pyautogui")


class FakeShot:
    def __init__(self, w, h):
        self.size = (w, h)
        self.bgra = bytes([10, 20, 30, 255]) * (w * h)


class FakeMSS:
    monitors = [{"left": 0, "top": 0, "width": 2560, "height": 1440},
                {"left": 0, "top": 0, "width": 2560, "height": 1440}]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def grab(self, mon):
        return FakeShot(mon["width"], mon["height"])


fake_mss = types.ModuleType("mss")
fake_mss.mss = FakeMSS
sys.modules["mss"] = fake_mss

from overlay_app import computer as C  # noqa: E402
from overlay_app import backends as B  # noqa: E402
from overlay_app.config import DEFAULTS, _merge  # noqa: E402


def test_key_parsing():
    assert C.parse_key_sequence("ctrl+shift+t") == [["ctrl", "shift", "t"]]
    assert C.parse_key_sequence("Return") == [["enter"]]
    assert C.parse_key_sequence("super") == [["win"]]
    assert C.parse_key_sequence("ctrl+a Delete") == [["ctrl", "a"], ["delete"]]
    assert C.parse_key_sequence("ctrl++") == [["ctrl", "+"]]
    assert C.parse_key_sequence("Page_Down") == [["pagedown"]]
    assert C.parse_key_sequence("F5") == [["f5"]]
    assert C.parse_key_sequence("A") == [["a"]]
    with pytest.raises(ValueError):
        C.parse_key_sequence("notakey")


def test_fit_size():
    assert C.fit_size(2560, 1440, 1366) == (1366, 768)
    assert C.fit_size(1280, 720, 1366) == (1280, 720)
    w, h = C.fit_size(2560, 1440, 1120, multiple=28)
    assert w % 28 == 0 and h % 28 == 0 and w <= 1120


def test_capture_and_scaling():
    s = C.Screen(max_long_edge=1366, cursor=True)
    f = s.capture()
    assert (f.width, f.height) == (1366, 768)
    img = Image.open(io.BytesIO(f.png))
    assert img.size == (1366, 768)
    # screenshot center maps to physical center
    assert s.to_physical(683, 384) == (1280, 720)
    assert s.to_screenshot(1280, 720) == (683, 384)


def test_zoom():
    s = C.Screen(max_long_edge=1366)
    s.capture()
    z = s.zoom([0, 0, 200, 100])
    assert z.width > 200 and abs(z.width / z.height - 2) < 0.05


def test_executor_actions():
    s = C.Screen(max_long_edge=1366)
    s.capture()
    calls.clear()
    comp = C.Computer(s, settle_delay=0)
    comp.execute("left_click", {"coordinate": [683, 384], "text": "shift"})
    names = [c[0] for c in calls]
    assert names == ["keyDown", "click", "keyUp"]
    assert calls[1][2]["x"] == 1280 and calls[1][2]["clicks"] == 1
    calls.clear()
    comp.execute("double_click", {"coordinate": [0, 0]})
    assert calls[0][2]["clicks"] == 2 and (calls[0][2]["x"], calls[0][2]["y"]) == (1, 1)  # failsafe avoided
    calls.clear()
    comp.execute("key", {"text": "ctrl+l", "repeat": 2})
    assert calls == [("hotkey", ("ctrl", "l"), {}), ("hotkey", ("ctrl", "l"), {})]
    calls.clear()
    comp.execute("type", {"text": "hello world"})
    assert calls[0][0] == "write"
    kind, out = comp.execute("cursor_position", {})
    assert kind == "text" and out == "X=53,Y=107"
    with pytest.raises(ValueError):
        comp.execute("fly", {})


def test_executor_stop():
    s = C.Screen()
    s.capture()
    comp = C.Computer(s, settle_delay=0)
    ev = threading.Event()
    ev.set()
    with pytest.raises(C.Stopped):
        comp.execute("wait", {"duration": 5}, ev)


def test_overlay_avoidance():
    calls.clear()
    s = C.Screen(max_long_edge=1366)
    s.capture()
    hidden = []
    comp = C.Computer(s, settle_delay=0, avoid_rect=lambda: (1200, 650, 1400, 800),
                      hide_overlay=lambda: hidden.append("h"), show_overlay=lambda: hidden.append("s"))
    comp.execute("left_click", {"coordinate": [683, 384]})   # inside the overlay rect
    assert hidden == ["h", "s"]
    hidden.clear()
    comp.execute("left_click", {"coordinate": [10, 10]})
    assert hidden == []


# ---------------- Claude backend with a fake HTTP server

class FakeResp:
    def __init__(self, body, code=200):
        self._b, self.status_code, self.text = body, code, json.dumps(body)

    def json(self):
        return self._b


def make_claude(responses, mode="auto", model="claude-sonnet-5-5"):
    cfg = _merge(DEFAULTS, {"claude": {"model": model, "tool_mode": mode, "routing": "fixed"}})
    s = C.Screen(max_long_edge=1366)
    comp = C.Computer(s, settle_delay=0)
    logs = []
    be = B.ClaudeBackend(cfg, "sk-test", comp, lambda k, t: logs.append((k, t)), lambda *a: None)
    sent = []

    def post(url, headers=None, json=None):
        sent.append((url, headers, __import__("copy").deepcopy(json)))
        return FakeResp(responses.pop(0))
    be.http = types.SimpleNamespace(post=post)
    return be, sent, logs


def tu(id_, name, inp, toolset=True):
    b = {"type": "tool_use", "id": id_, "name": name, "input": inp}
    if toolset:
        b["toolset_name"] = "computer"
    return b


def test_claude_toolset_loop_and_batch_failure():
    responses = [
        {"content": [{"type": "text", "text": "Opening start"},
                     tu("t1", "key", {"text": "super"}),
                     tu("t2", "left_click", {"coordinate": ["bad"]}),
                     tu("t3", "type", {"text": "notepad"})]},
        {"content": [{"type": "text", "text": "Notepad is open."}]},
    ]
    be, sent, logs = make_claude(responses)
    out = be.run("open notepad", threading.Event())
    assert out == "Notepad is open."
    url, headers, payload = sent[0]
    assert payload["tools"] == [{"type": "computer_toolset_20260801"}]
    assert "anthropic-beta" not in headers
    first_user = payload["messages"][0]["content"]
    assert first_user[0]["type"] == "text" and first_user[1]["type"] == "image"
    # second request: tool results
    msgs = sent[1][2]["messages"]
    results = msgs[-1]["content"]
    tr = [r for r in results if r["type"] == "tool_result"]
    assert [r["tool_use_id"] for r in tr] == ["t1", "t2", "t3"]
    assert all(r["toolset_name"] == "computer" for r in tr)
    assert "is_error" not in tr[0] and tr[1]["is_error"] and tr[2]["content"] == B.NOT_EXECUTED
    assert results[-1]["type"] == "image"   # follow-up screenshot attached after results


def test_claude_legacy_mode():
    responses = [
        {"content": [tu("t1", "computer", {"action": "screenshot"}, toolset=False)]},
        {"content": [{"type": "text", "text": "ok"}]},
    ]
    be, sent, _ = make_claude(responses, model="claude-opus-4-6")
    assert be.mode == "legacy"
    be.run("look", threading.Event())
    url, headers, payload = sent[0]
    assert headers["anthropic-beta"] == "computer-use-2025-11-24"
    t = payload["tools"][0]
    assert t["type"] == "computer_20251124" and t["display_width_px"] == 1366
    res = sent[1][2]["messages"][-1]["content"]
    assert len(res) == 1 and "toolset_name" not in res[0] and res[0]["content"][0]["type"] == "image"


def test_claude_image_trimming_and_followup():
    responses = []
    for i in range(5):
        responses.append({"content": [tu(f"t{i}", "screenshot", {})]})
    responses.append({"content": [{"type": "text", "text": "done"}]})
    responses.append({"content": [{"type": "text", "text": "second"}]})
    be, sent, _ = make_claude(responses)
    be.run("a", threading.Event())
    be.run("b", threading.Event())
    msgs = sent[-1][2]["messages"]
    dumped = json.dumps(msgs)
    n_images = dumped.count('"type": "image"')
    assert be.keep_images <= n_images <= be.keep_images + 3
    assert dumped.count("cache_control") == 1
    assert "cache_control" in json.dumps(msgs[-1]["content"][-1])
    assert "Current time" in msgs[-1]["content"][-2]["text"] or "Current time" in dumped
    roles = [m["role"] for m in msgs]
    assert all(roles[i] != roles[i + 1] for i in range(len(roles) - 1))


def test_claude_stop_keeps_history_valid():
    responses = [{"content": [tu("t1", "wait", {"duration": 3}), tu("t2", "screenshot", {})]},
                 {"content": [{"type": "text", "text": "fine"}]}]
    be, sent, _ = make_claude(responses)
    ev = threading.Event()
    threading.Timer(0.3, ev.set).start()
    with pytest.raises(C.Stopped):
        be.run("x", ev)
    last = be.messages[-1]
    # the unfinished tool-use exchange is rolled back so the next request is valid
    assert last["role"] == "user" and "interrupted" in last["content"][-1]["text"]
    assert not any(m["role"] == "assistant" for m in be.messages)
    be.run("y", threading.Event())
    msgs = sent[-1][2]["messages"]
    assert msgs[-1]["content"][-2]["text"].startswith("y\n")   # merged into the same user turn


# ---------------- Ollama backend

def test_extract_json():
    assert B.extract_json('{"a": 1}') == {"a": 1}
    assert B.extract_json('Sure! ```json\n{"done": true, "say": "hi"}\n```') == {"done": True, "say": "hi"}


def test_ollama_loop():
    cfg = _merge(DEFAULTS, {"backend": "ollama"})
    s = C.Screen(max_long_edge=1120, multiple=28, grid=True)
    comp = C.Computer(s, settle_delay=0)
    be = B.OllamaBackend(cfg, comp, lambda *a: None, lambda *a: None)
    replies = [
        "not json",
        json.dumps({"thought": "click start", "actions": [{"name": "key", "input": {"text": "win"}},
                                                          {"name": "rm_rf", "input": {}}], "done": False}),
        json.dumps({"thought": "done", "actions": [], "done": True, "say": "All set."}),
    ]
    seen = []

    def post(url, json=None):
        seen.append(json)
        return FakeResp({"message": {"content": replies.pop(0)}})
    be.http = types.SimpleNamespace(post=post)
    calls.clear()
    out = be.run("open start", threading.Event())
    assert out == "All set."
    assert ("hotkey", ("win",), {}) in calls
    last_msgs = seen[-1]["messages"]
    assert sum(1 for m in last_msgs if m.get("images")) == 1
    assert "Unknown action" in json.dumps(last_msgs)
    assert seen[0]["format"] == "json"


def test_jpeg_frames():
    s = C.Screen(max_long_edge=1366, image_format="jpeg")
    f = s.capture()
    assert f.media_type == "image/jpeg" and f.png[:2] == b"\xff\xd8"


def test_system_prompt_stable():
    assert B.system_prompt(1366, 768) == B.system_prompt(1366, 768)


def test_compact():
    be, _, _ = make_claude([])
    for i in range(50):
        be.messages.append({"role": "user", "content": [{"type": "text", "text": f"task {i}"}]})
        be.messages.append({"role": "assistant", "content": [{"type": "text", "text": "ok"}]})
    be._compact(80)
    assert len(be.messages) <= 80 and be.messages[0]["role"] == "user"
