import json, sys
import overlay_app.config as C
from overlay_app.hotkeys import parse_hotkey


def test_old_config_migrates(tmp_path, monkeypatch):
    p = tmp_path / "config.json"
    p.write_text(json.dumps({"hotkeys": {"talk": "<ctrl>+<alt>+<space>", "stop": "<ctrl>+<alt>+x",
                                         "toggle_overlay": "<ctrl>+<alt>+o"},
                             "voice": {"barge_in": True, "whisper_model": "small.en"},
                             "claude": {"api_key": "k"}}))
    monkeypatch.setattr(C, "CONFIG_PATH", p)
    cfg = C.load_config()
    assert cfg["hotkeys"]["talk"] == "<ctrl>+<alt>+m"
    assert cfg["voice"]["barge_in"] is False and cfg["voice"]["whisper_model"] == "small.en"
    assert cfg["claude"]["api_key"] == "k" and cfg["_migrated"]
    C.save_config(cfg)
    saved = json.loads(p.read_text())
    assert "_migrated" not in saved and saved["config_version"] == C.CONFIG_VERSION
    cfg2 = C.load_config()
    assert not cfg2.get("_migrated")


def test_v2_config_gets_cost_defaults(tmp_path, monkeypatch):
    """A config saved by 1.0 (every key written out) moves to the cheaper defaults but keeps user choices."""
    p = tmp_path / "config.json"
    old = C._merge(C.DEFAULTS, {})
    old["config_version"] = 2
    old["agent"]["max_steps"] = 60
    del old["agent"]["forget_after_minutes"]
    for k in ("routing", "cheap_model", "step_up_after"):
        del old["claude"][k]
    old["claude"]["speed"] = "fast"
    old["voice"]["vocabulary"] = "Nova, Claude, email, draft."
    p.write_text(json.dumps(old))
    monkeypatch.setattr(C, "CONFIG_PATH", p)
    cfg = C.load_config()
    assert cfg["agent"]["max_steps"] == 25 and cfg["agent"]["forget_after_minutes"] == 10
    assert cfg["claude"]["routing"] == "step_up" and cfg["claude"]["cheap_model"] == "claude-haiku-5-5"
    assert cfg["claude"]["model"] == "claude-sonnet-5-5" and cfg["claude"]["speed"] == "fast"
    assert cfg["voice"]["vocabulary"] == "Nova, Claude, email, draft, Sonnet, Haiku."


def test_custom_step_limit_is_kept(tmp_path, monkeypatch):
    p = tmp_path / "config.json"
    p.write_text(json.dumps({"config_version": 2, "agent": {"max_steps": 40}}))
    monkeypatch.setattr(C, "CONFIG_PATH", p)
    assert C.load_config()["agent"]["max_steps"] == 40


def test_user_choices_survive_migration(tmp_path, monkeypatch):
    p = tmp_path / "config.json"
    p.write_text(json.dumps({"hotkeys": {"talk": "<ctrl>+<shift>+k"}, "voice": {"barge_in": False}}))
    monkeypatch.setattr(C, "CONFIG_PATH", p)
    cfg = C.load_config()
    assert cfg["hotkeys"]["talk"] == "<ctrl>+<shift>+k"


def test_all_fallback_hotkeys_parse():
    for specs in C.HOTKEY_FALLBACKS.values():
        for s in specs:
            mods, vk = parse_hotkey(s)
            assert mods and vk
