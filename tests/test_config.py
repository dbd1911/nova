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
    assert "_migrated" not in saved and saved["config_version"] == 2
    cfg2 = C.load_config()
    assert not cfg2.get("_migrated")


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
