"""Configuration: defaults merged with config.json next to the app."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = APP_DIR / "config.json"
LOG_DIR = APP_DIR / "logs"

DEFAULTS: dict = {
    # "claude" or "ollama"
    "backend": "claude",
    "claude": {
        "model": "claude-sonnet-5-5",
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
        "max_steps": 60,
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
        "barge_in": True,             # talk over the assistant to cut it off
        "barge_in_ratio": 1.8,        # how much louder than its own echo you must be; raise if it cuts itself off
        "acknowledge": True,          # say "On it" as soon as a request is heard
        "mute_while_speaking": True,  # only used when barge_in is off
        "vocabulary": "Nova, Claude, Chrome, Edge, Gmail, Google, Word, Excel, Outlook, Notepad, Spotify, YouTube, "
                      "File Explorer, desktop, Downloads, Documents, tab, window, email, draft.",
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
        "talk": "<ctrl>+<alt>+<space>",   # turns always-on listening on/off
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


def load_config() -> dict:
    data = {}
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception as e:  # keep running with defaults on a broken file
            print(f"[config] could not read {CONFIG_PATH}: {e}")
    return _merge(DEFAULTS, data)


def save_config(cfg: dict) -> None:
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def anthropic_key(cfg: dict) -> str:
    return (cfg["claude"].get("api_key") or os.environ.get("ANTHROPIC_API_KEY") or "").strip()
