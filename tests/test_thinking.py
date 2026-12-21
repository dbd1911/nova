"""Simulates the API's thinking-block prefix check to make sure history edits never break it."""
import copy, hashlib, json, sys, threading, time, types
import test_app  # fakes
from test_app import C, B, DEFAULTS, _merge, FakeResp


def canon(msgs):
    def clean(o):
        if isinstance(o, dict):
            return {k: clean(v) for k, v in o.items() if k != "cache_control"}
        if isinstance(o, list):
            return [clean(x) for x in o]
        return o
    return json.dumps(clean(msgs), sort_keys=True)


class FakeAPI:
    """Signs thinking blocks against the prefix; rejects edited prefixes like the real API."""
    def __init__(self, script):
        self.script = script   # list of callables(payload)->content
        self.calls = []
        self.payloads = []
        self.usage = {}

    def post(self, url, headers=None, json=None):
        payload = copy.deepcopy(json)
        self.payloads.append(payload)
        msgs = payload["messages"]
        for i, m in enumerate(msgs):
            if m["role"] != "assistant":
                continue
            for j, b in enumerate(m["content"]):
                if b.get("type") == "thinking":
                    prefix = canon(msgs[:i]) + canon(m["content"][:j])
                    if b["signature"] != hashlib.sha1(prefix.encode()).hexdigest():
                        return FakeResp({"error": {"message": f"messages.{i}.content.{j}: Invalid `signature` in `thinking` block. The block is bound to a different conversation."}}, 400)
        # tool-use turn must keep its thinking
        last_a = [m for m in msgs if m["role"] == "assistant"]
        if (payload["model"].startswith("claude-sonnet") and last_a and msgs[-1]["role"] == "user"
                and any(b.get("type") == "tool_result" for b in msgs[-1]["content"])):
            if not any(b.get("type") == "thinking" for b in last_a[-1]["content"]):
                return FakeResp({"error": {"message": "thinking block required in tool-use turn"}}, 400)
        content = self.script.pop(0)(payload)
        if content and content[0].get("type") == "thinking":
            content[0]["signature"] = hashlib.sha1((canon(msgs) + canon([])).encode()).hexdigest()
        return FakeResp({"content": content, "usage": self.usage})


def think():
    return {"type": "thinking", "thinking": "", "signature": None}


def step(name, inp, i):
    return lambda p: [think(), {"type": "tool_use", "id": f"t{i}", "name": name, "input": inp, "toolset_name": "computer"}]


def final(text):
    return lambda p: [think(), {"type": "text", "text": text}]


def make(script, **cfgover):
    over = {"claude": {"model": "claude-sonnet-5-5", "routing": "fixed"}, "agent": {"keep_screenshots": 2}}
    for k, v in cfgover.items():
        over[k] = {**over.get(k, {}), **v} if isinstance(v, dict) else v
    cfg = _merge(DEFAULTS, over)
    s = C.Screen(max_long_edge=1366, image_format="jpeg")
    comp = C.Computer(s, settle_delay=0)
    logs = []
    be = B.ClaudeBackend(cfg, "k", comp, lambda k, t: logs.append((k, t)), lambda *a: None)
    api = FakeAPI(script)
    be.http = types.SimpleNamespace(post=api.post)
    return be, api, logs


def test_many_tasks_many_screenshots_no_signature_errors():
    script = []
    n = 0
    for task in range(4):
        for k in range(6):
            n += 1
            script.append(step("screenshot", {}, n))
        script.append(final(f"done {task}"))
    be, api, logs = make(script)
    for task in range(4):
        assert be.run(f"task {task}", threading.Event()) == f"done {task}"
    assert not any(k == "info" and "rejected" in t for k, t in logs), logs
    # old screenshots were trimmed between tasks
    imgs = canon(api.payloads[-1]["messages"]).count('"type": "image"')
    assert imgs <= 2 + 7, imgs


def test_stop_mid_task_then_next_task_ok():
    script = [step("wait", {"duration": 5}, 1), final("second done")]
    be, api, _ = make(script)
    ev = threading.Event()
    threading.Timer(0.3, ev.set).start()
    try:
        be.run("first", ev)
        assert False
    except C.Stopped:
        pass
    assert be.run("second", threading.Event()) == "second done"


def test_stop_during_slow_http_is_immediate():
    be, api, _ = make([])
    def slow_post(url, headers=None, json=None):
        time.sleep(3)
        return FakeResp({"content": [{"type": "text", "text": "late"}]})
    be.http = types.SimpleNamespace(post=slow_post)
    ev = threading.Event()
    threading.Timer(0.3, ev.set).start()
    t0 = time.time()
    try:
        be.run("x", ev)
        assert False
    except C.Stopped:
        pass
    assert time.time() - t0 < 1.0


def test_updates_folded_into_running_task():
    seen = []
    def s1(p):
        be.add_update("his name is Nelson")
        return [think(), {"type": "tool_use", "id": "a", "name": "screenshot", "input": {}, "toolset_name": "computer"}]
    def s2(p):
        seen.append(canon(p["messages"][-1]))
        return [think(), {"type": "text", "text": "ok"}]
    be, api, _ = make([s1, s2])
    assert be.run("write letter", threading.Event()) == "ok"
    assert "his name is Nelson" in seen[0]


def test_update_during_final_call_continues():
    def s1(p):
        be.add_update("also open spotify")
        return [think(), {"type": "text", "text": "letter done"}]
    def s2(p):
        assert "also open spotify" in canon(p["messages"])
        return [think(), {"type": "text", "text": "both done"}]
    be, api, _ = make([s1, s2])
    assert be.run("letter", threading.Event()) == "both done"


def test_speed_params_and_fallback():
    be, api, logs = make([final("x")])
    assert be._speed_params() == {"output_config": {"effort": "medium"}, "thinking": {"type": "between_tools"}}
    calls = []
    def post(url, headers=None, json=None):
        calls.append(json)
        if "output_config" in json:
            return FakeResp({"error": {"message": "output_config.effort: not supported"}}, 400)
        return FakeResp({"content": [{"type": "text", "text": "fine"}]})
    be.http = types.SimpleNamespace(post=post)
    assert be.run("x", threading.Event()) == "fine"
    assert "output_config" not in calls[-1] and len(calls) == 2


def test_poisoned_history_recovers():
    be, api, logs = make([final("recovered")])
    # simulate legacy broken state: a thinking block with a bad signature in history
    be.messages = [{"role": "user", "content": [{"type": "text", "text": "old"}]},
                   {"role": "assistant", "content": [{"type": "thinking", "thinking": "", "signature": "bad"},
                                                     {"type": "text", "text": "hi"}]}]
    # new-task prep strips old thinking, so this works without needing recovery
    assert be.run("new", threading.Event()) == "recovered"


def test_task_announces_its_opening_line_once():
    script = [
        lambda p: [think(), {"type": "text", "text": "Opening Notepad."},
                   {"type": "tool_use", "id": "a", "name": "key", "input": {"text": "super"}, "toolset_name": "computer"}],
        lambda p: [think(), {"type": "text", "text": "Typing now."},
                   {"type": "tool_use", "id": "b", "name": "type", "input": {"text": "notepad"}, "toolset_name": "computer"}],
        final("Done."),
    ]
    be, api, logs = make(script)
    said = []
    be.announce = said.append
    assert be.run("open notepad", threading.Event()) == "Done."
    assert said == ["Opening Notepad."]
    assert ("model", "Typing now.") in logs


def test_question_is_answered_without_announcing():
    be, api, logs = make([final("It's 3 PM in Tokyo.")])
    said = []
    be.announce = said.append
    assert be.run("what time is it in Tokyo?", threading.Event()) == "It's 3 PM in Tokyo."
    assert said == []


def test_silent_first_step_asks_for_a_generic_ack():
    be, api, logs = make([step("screenshot", {}, 1), final("Done.")])
    said = []
    be.announce = said.append
    be.run("look", threading.Event())
    assert said == [None]


def test_prompt_rules_out_canned_acknowledgements():
    p = B.system_prompt(1366, 768)
    assert "just answer it" in p and "No \"Got it\"" in p
