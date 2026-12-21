"""Configuration: defaults merged with config.json next to the app."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = APP_DIR / "config.json"
LOG_DIR = APP_DIR / "logs"

CONFIG_VERSION = 3

HOTKEY_FALLBACKS = {
    "talk": ["<ctrl>+<alt>+m", "<ctrl>+<alt>+n", "<ctrl>+<shift>+m", "<ctrl>+<alt>+f9"],
    "stop": ["<ctrl>+<alt>+x", "<ctrl>+<shift>+x", "<ctrl>+<alt>+f10"],
    "toggle_overlay": ["<ctrl>+<alt>+o", "<ctrl>+<shift>+o", "<ctrl>+<alt>+f11"],
}

DEFAULTS: dict = {
    "config_version": CONFIG_VERSION,
    # "claude" or "ollama"
    "backend": "claude",
    "claude": {
        # Main model: handles hard requests and anything the cheap model hands over.
        "model": "claude-sonnet-5-5",
        # "step_up": try each request on cheap_model first (about 20x cheaper) and hand it to the main model
        # when it gets stuck. "fixed": always use the main model.
        "routing": "step_up",
        "cheap_model": "claude-haiku-5-5",
        "step_up_after": 8,           # cheap-model steps before handing a long task over
        # "auto" picks the toolset for current models, the legacy tool for older ones.
        # Force with "toolset" (computer_toolset_20260801) or "legacy" (computer_20251124).
        "tool_mode": "auto",
        "max_tokens": 4096,
        # "fast" (low effort), "balanced" (medium effort, minimal thinking) or "thorough" (model defaults)
        "speed": "balanced",
        # Leave empty to use the ANTHROPIC_API_KEY environment variable.
        "api_key": "",
        "base_url": "https://api.anthropic.com",
    },
    "ollama": {
        "host": "http://localhost:11434",
        # Must be a vision model. Good options: qwen2.5vl:7b, qwen2.5vl:32b, llama3.2-vision
        "model": "qwen2.5vl:7b",
        "draw_grid": True,
        "temperature": 0.1,
        "num_ctx": 16384,
        "max_long_edge": 1120,
        "round_to_multiple": 28,
    },
    "screen": {
        # mss monitor index: 1 = primary monitor
        "monitor": 1,
        "max_long_edge": 1366,
        "draw_cursor": True,
        # jpeg is much smaller to encode and upload than png; png is lossless
        "image_format": "jpeg",
        "jpeg_quality": 80,
    },
    "agent": {
        "max_steps": 25,              # stops a stuck task from running up the bill
        "forget_after_minutes": 10,   # start a fresh conversation after this long idle (0 = never)
        "keep_screenshots": 3,
        "settle_delay": 0.25,
    },
    "voice": {
        "whisper_model": "base.en",   # faster; "small.en" is more accurate
        "device": "cpu",          # "cuda" if you have an NVIDIA GPU + CUDA libs
        "compute_type": "int8",   # "float16" on cuda
        "language": "en",
        # Always-on listening
        "listen_on_start": False,     # start listening as soon as the app opens
        "silence_seconds": 0.8,       # pause that ends a request
        "max_record_seconds": 30,
        "vad_aggressiveness": 2,      # 0-3, higher ignores more background noise
        "barge_in": False,            # keep listening while Nova talks so you can talk over it (headphones only)
        "barge_in_ratio": 1.8,        # how much louder than its own echo you must be; raise if it cuts itself off
        "acknowledge": True,          # speak Nova's short "here's what I'm doing" line when a task starts
        "mute_while_speaking": True,  # pause the mic while Nova talks, so it never hears itself
        "vocabulary": "Nova, Claude, Chrome, Edge, Gmail, Google, Word, Excel, Outlook, Notepad, Spotify, YouTube, "
                      "File Explorer, desktop, Downloads, Documents, tab, window, email, draft, Sonnet, Haiku.",
        "ignore_fillers": True,       # don't treat a lone "okay"/"um" as a request
        "wake_word": "",              # e.g. "computer": only requests starting with it are acted on
        "sample_rate": 16000,
        "tts_enabled": True,
        "tts_engine": "natural",      # "natural" = neural voices (online, free); "windows" = built-in voices
        "natural_voice": "en-US-AvaMultilingualNeural",
        "tts_rate": 1,            # -10 .. 10
        "tts_voice": "",          # part of a Windows voice name, e.g. "Zira"; empty = default
    },
    "hotkeys": {
        # Turns the microphone on/off. (Ctrl+Alt+Space belongs to the Claude desktop app.)
        # If a combination is taken by another app, Nova tries the next free one in HOTKEY_FALLBACKS.
        "talk": "<ctrl>+<alt>+m",
        "stop": "<ctrl>+<alt>+x",
        "toggle_overlay": "<ctrl>+<alt>+o",
    },
    "overlay": {
        # "orb": a small glowing dot at the top of the screen (click it for the panel); "panel": the full panel
        "mode": "orb",
        "orb_x": None,
        "orb_y": None,
        "position": "bottom-right",
        "x": None,
        "y": None,
        "opacity": 0.94,
        "exclude_from_capture": True,
    },
}


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _migrate(data: dict) -> dict:
    """Older versions saved every setting, defaults included; move old defaults to the new ones."""
    if data.get("config_version", 1) < 2:
        hk = data.get("hotkeys", {})
        if hk.get("talk") == "<ctrl>+<alt>+<space>":   # clashes with the Claude desktop app
            hk["talk"] = DEFAULTS["hotkeys"]["talk"]
        v = data.get("voice", {})
        if v.get("barge_in") is True:                  # old default; caused Nova to hear itself
            v["barge_in"] = False
    if data.get("config_version", 1) < 3:
        a = data.get("agent", {})
        if a.get("max_steps") == 60:                   # old default
            a["max_steps"] = DEFAULTS["agent"]["max_steps"]
        v = data.get("voice", {})
        vocab = v.get("vocabulary")
        if isinstance(vocab, str) and "Haiku" not in vocab:   # so "use Sonnet" / "use Haiku" are heard right
            v["vocabulary"] = vocab.rstrip(" .,") + ", Sonnet, Haiku."
    data["config_version"] = CONFIG_VERSION
    return data


def load_config() -> dict:
    data = {}
    if CONFIG_PATH.exists():
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            old = raw.get("config_version", 1)
            data = _migrate(raw)
            if old < CONFIG_VERSION:
                data["_migrated"] = True
        except Exception as e:  # keep running with defaults on a broken file
            print(f"[config] could not read {CONFIG_PATH}: {e}")
    return _merge(DEFAULTS, data)


def save_config(cfg: dict) -> None:
    out = {k: v for k, v in cfg.items() if not k.startswith("_")}
    CONFIG_PATH.write_text(json.dumps(out, indent=2), encoding="utf-8")


def anthropic_key(cfg: dict) -> str:
    return (cfg["claude"].get("api_key") or os.environ.get("ANTHROPIC_API_KEY") or "").strip()
