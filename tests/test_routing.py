"""Haiku-first routing, the step-up to the main model, and the usage meter."""
import json, threading
from datetime import date

import test_thinking as T
from overlay_app import usage as U


def hstep(name, inp, i, text=None):
    """A Haiku turn: no thinking block."""
    def f(p):
        c = [{"type": "tool_use", "id": f"h{i}", "name": name, "input": inp, "toolset_name": "computer"}]
        return ([{"type": "text", "text": text}] if text else []) + c
    return f


def hfinal(text):
    return lambda p: [{"type": "text", "text": text}]


def auto(script, **claude):
    be, api, logs = T.make(script, claude={"routing": "step_up", "step_up_after": 3, **claude})
    said = []
    be.announce = said.append
    return be, api, logs, said


def models(api):
    return [p["model"] for p in api.payloads]


def test_simple_question_stays_on_haiku():
    be, api, logs, said = auto([hfinal("It's 3 PM in Tokyo.")])
    assert be.run("what time is it in Tokyo?", threading.Event()) == "It's 3 PM in Tokyo."
    assert models(api) == ["claude-haiku-5-5"] and said == []


def test_short_task_finishes_on_haiku():
    be, api, logs, said = auto([hstep("key", {"text": "super"}, 1, "Opening Notepad."), hfinal("Done.")])
    assert be.run("open notepad", threading.Event()) == "Done."
    assert models(api) == ["claude-haiku-5-5"] * 2 and said == ["Opening Notepad."]


def test_long_task_steps_up_to_sonnet():
    script = [hstep("left_click", {"coordinate": [10, 10]}, i, "Filling in the form." if i == 1 else None)
              for i in range(1, 4)]
    script += [T.step("left_click", {"coordinate": [20, 20]}, 9), T.final("Submitted.")]
    be, api, logs, said = auto(script)
    assert be.run("fill in the form", threading.Event()) == "Submitted."
    assert models(api) == ["claude-haiku-5-5"] * 3 + ["claude-sonnet-5-5"] * 2
    first_sonnet = api.payloads[3]["messages"]
    dump = json.dumps(first_sonnet)
    assert '"h1"' not in dump                          # Haiku's attempt was dropped from the history
    assert "faster assistant" in dump and "still going after 3 steps" in dump
    assert "click (10, 10)" in dump or "10, 10" in dump  # but Sonnet is told what was already done
    assert said == ["Filling in the form."]          # announced once, not again after the hand-over
    assert any(k == "info" and "Handing this to Sonnet 5.5" in t for k, t in logs)


def test_haiku_giving_up_steps_up():
    be, api, logs, said = auto([hstep("screenshot", {}, 1, "Looking for it."),
                                hfinal("I couldn't find the Save button."),
                                T.final("Saved.")])
    assert be.run("save the file", threading.Event()) == "Saved."
    assert models(api) == ["claude-haiku-5-5", "claude-haiku-5-5", "claude-sonnet-5-5"]


def test_haiku_api_error_steps_up():
    script = [T.final("Here you go.")]
    be, api, logs, said = auto(script)
    real = api.post

    def post(url, headers=None, json=None):
        if json["model"].startswith("claude-haiku"):
            return T.FakeResp({"error": {"message": "model does not support this tool"}}, 400)
        return real(url, headers=headers, json=json)
    be.http.post = post
    assert be.run("do it", threading.Event()) == "Here you go."
    assert models(api) == ["claude-sonnet-5-5"]


def test_correction_survives_step_up():
    script = [hstep("left_click", {"coordinate": [1, 1]}, i) for i in range(1, 4)]
    script += [T.final("Done.")]
    be, api, logs, said = auto(script)
    be.add_update("His name is Nelson.")
    be.run("write the letter", threading.Event())
    assert "Nelson" in json.dumps(api.payloads[-1]["messages"])


def test_saying_use_sonnet_skips_haiku():
    be, api, logs, said = auto([T.final("Done.")])
    be.run("Use Sonnet for this: reorganize my desktop", threading.Event())
    assert models(api) == ["claude-sonnet-5-5"]


def test_saying_use_haiku_never_steps_up():
    script = [hstep("left_click", {"coordinate": [1, 1]}, i) for i in range(1, 6)] + [hfinal("Done.")]
    be, api, logs, said = auto(script, routing="fixed")
    assert be.run("use the fast model and click around", threading.Event()) == "Done."
    assert set(models(api)) == {"claude-haiku-5-5"}


def test_fixed_routing_uses_main_model():
    be, api, logs, said = auto([T.final("Done.")], routing="fixed")
    be.run("open notepad", threading.Event())
    assert models(api) == ["claude-sonnet-5-5"]


def test_next_request_starts_on_haiku_again():
    script = [hstep("left_click", {"coordinate": [1, 1]}, i) for i in range(1, 4)] + [T.final("Done.")]
    script += [hfinal("Sure, it's sunny.")]
    be, api, logs, said = auto(script)
    be.run("long task", threading.Event())
    be.run("what's the weather?", threading.Event())
    assert models(api)[-1] == "claude-haiku-5-5"
    # Sonnet's thinking blocks were stripped before Haiku saw the history
    assert '"thinking"' not in json.dumps(api.payloads[-1]["messages"])


def test_usage_is_logged_per_task():
    be, api, logs, said = auto([hfinal("Hi.")])
    api.usage = {"input_tokens": 2000, "output_tokens": 100, "cache_creation_input_tokens": 6000,
                 "cache_read_input_tokens": 0}
    be.run("hello?", threading.Event())
    line = [t for k, t in logs if k == "usage"][0]
    assert line.startswith("Haiku 5.5: 1 step, 8.1k tokens, $0.001") and "today" in line


# -- the meter itself
def test_cost_math():
    m = U.UsageMeter()
    m.start_task()
    m.add("claude-sonnet-5-5", {"input_tokens": 1_000_000})
    m.add("claude-sonnet-5-5", {"output_tokens": 100_000, "cache_read_input_tokens": 1_000_000})
    m.add("claude-haiku-5-5", {"cache_creation_input_tokens": 50_000})
    line = m.finish_task()
    assert "Sonnet 5.5: 2 steps, 2100k tokens, $3.10" in line      # 2 + 1.00 + 0.10
    assert "Haiku 5.5: 1 step, 50k tokens, $0.006" in line          # 50k x $0.125/M
    assert line.endswith("today $3.11")


def test_haiku_long_prompt_price():
    assert U.price_for("claude-haiku-5-5", 150_000) == (0.50, 2.50, 0.625, 0.05)
    assert U.price_for("claude-haiku-5-5", 5_000)[0] == 0.10
    assert U.price_for("some-other-model") is None


def test_unknown_model_shows_tokens_only():
    m = U.UsageMeter()
    m.start_task()
    m.add("claude-future-9", {"input_tokens": 500})
    assert "price unknown" in m.finish_task()


def test_totals_persist(tmp_path):
    p = tmp_path / "usage.json"
    m = U.UsageMeter(p)
    m.start_task()
    m.add("claude-sonnet-5-5", {"output_tokens": 100_000})
    m.finish_task()
    today, month = U.UsageMeter(p).totals()
    assert round(today, 2) == 1.00 and round(month, 2) == 1.00
    data = json.loads(p.read_text())
    assert data["days"][date.today().isoformat()]["tasks"] == 1


def test_empty_task_logs_nothing():
    m = U.UsageMeter()
    m.start_task()
    assert m.finish_task() is None
