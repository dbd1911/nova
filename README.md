# Nova

**Talk to your PC and it does what you ask.** Nova is a voice assistant for Windows that lives in a small status pill at the top of your screen. You speak a request ("open Word and write a letter to Nelson about Tuesday's meeting", "draft a reply to the last email in Gmail"), and an AI model carries it out with your mouse and keyboard while you watch.

![Nova's status pill: Off, Listening, Working](docs/status-pill.png)

> ⚠️ **Nova controls your real computer.** It clicks and types on its own, without asking first. Keep the kill switch (**Ctrl+Alt+X**) handy, and don't leave it running unattended on accounts you care about. See [Safety](#safety).

## What it does

- **Always-on listening.** Turn the mic on once and just talk. A pause ends each request, and requests run back to back.
- **Acts first, talks little.** It says "On it" once, does everything you asked, then tells you it's done in a few words. It only explains things when you ask.
- **Interrupt any time.** Talk over it to cut it off and correct it ("no, the other one"), or say "stop".
- **Natural voice.** Replies use Microsoft's neural voices, with built-in Windows voices as an offline fallback.
- **Your choice of brain.** Claude (via the Anthropic API, using Claude's computer-use toolset) or a local vision model through Ollama.
- **Local speech recognition.** Your voice is transcribed on your own machine with faster-whisper.

## Requirements

- **Windows 10 (version 2004 or later) or Windows 11**
- **Python 3.10–3.13** from [python.org](https://www.python.org/downloads/)
- **A microphone.** Headphones work best if you want to talk over it.
- **One of these:**
  - An **Anthropic API key** from [console.anthropic.com](https://console.anthropic.com/). Recommended: much more accurate. You pay Anthropic for your own usage.
  - **[Ollama](https://ollama.com/)** with a vision model such as `qwen2.5vl:7b`. Free and fully local, but slower and makes more mistakes.

## Install

1. Download this repo: **Code → Download ZIP** (then unzip it), or `git clone` it.
2. Double-click **`setup.bat`**. If Windows shows "Windows protected your PC", click **More info → Run anyway**. That's normal for scripts downloaded from the internet. Setup creates a private Python environment in `.venv`, installs the packages and downloads the speech model, which takes a few minutes the first time. If anything fails, it stops and says what to do. If you have Ollama, it also offers to download a local model; that's optional.
3. Double-click **`run.bat`**. The status pill appears at the top of your screen, and a **Welcome to Nova** window asks for your Anthropic API key. Paste it and click **Save**. To skip this step, set the `ANTHROPIC_API_KEY` environment variable instead.
4. Press **Ctrl+Alt+Space** and start talking. The first time the mic turns on, Windows may ask whether Python can use your microphone; allow it.

If nothing appears, run **`run-debug.bat`** to see the error. Logs go to `logs\overlay.log`.

## Using it

### The status pill

| Pill | Meaning |
|---|---|
| ● **Off** (grey) | Mic off |
| ● **Listening** (green) | Waiting for you. The dot brightens while you talk. |
| ● **Working** (blue, slow pulse) | Doing your request, from the moment you stop talking until it's done |

**Left-click** the pill to open or close the panel (activity log, text box, buttons). **Right-click** it for a menu (listening on/off, stop, new conversation, settings, quit). **Drag** it anywhere; it remembers where you put it. If Nova needs to click something underneath the pill, the pill steps aside for that click.

### Controls

| Do this | To |
|---|---|
| **Ctrl+Alt+Space** or right-click → Start listening | Turn always-on listening on or off. While it's on, everything you say becomes a request. |
| Just talk | Pausing mid-sentence is fine: Nova waits for you to finish before it acts. Anything you add while it's working gets folded into the current task ("…his name is Nelson", "then open Spotify"). |
| **Talk over it** | It stops speaking as soon as you start talking, and takes what you say as a correction or a new request. |
| **Ctrl+Alt+Space** while it's talking | Cut the speech off silently. The mic stays on. |
| Say **"stop"** / **"cancel"** | Stop the current task and clear the queue. |
| Say **"stop listening"** | Turn the mic off. |
| Say **"new conversation"** | Clear Nova's memory of the conversation. |
| **Ctrl+Alt+X** | **Kill switch:** stops the task, clears the queue and stops speech at once. |
| Slam the mouse into the **top-left corner** | Backup kill switch. |
| **Ctrl+Alt+O** | Open or close the panel. |
| Type in the panel's text box | Give a request without speaking. Enter sends it; focus goes back to the app you were in. |

**Wake word (optional):** set one in Settings, such as `nova`. Then only speech that starts with it ("Nova, open Spotify") becomes a request. That's useful if there's a TV, music or other people in the room. When Nova asks you a question, you can answer without the wake word.

**Talking over it:** while Nova speaks, the mic keeps listening, but your voice only counts once it's clearly louder than Nova's own voice coming back through your speakers. Anything the mic picks up that matches what Nova was just saying is ignored, so it never answers itself. This always works with headphones. With loud speakers right next to the mic, turn them down or lower `voice.barge_in_ratio` (default 1.8).

## Configuration

Settings (right-click the pill → **Settings…**) covers the common options: backend, model, speed, voice, speech model and wake word. Everything else is in `config.json`, which is created the first time you save Settings. Any key you leave out falls back to the defaults in [`overlay_app/config.py`](overlay_app/config.py). Useful extras:

| Key | What it does |
|---|---|
| `claude.speed` | `fast`, `balanced` (default) or `thorough`. Trades speed for care. |
| `voice.listen_on_start` | Start listening as soon as Nova opens. |
| `voice.silence_seconds` | How long a pause ends a request (default 0.8). Raise it if you get cut off mid-sentence. |
| `voice.vocabulary` | Words the speech model should expect, such as app or contact names. |
| `voice.vad_aggressiveness` | 0–3. Raise it if background noise triggers requests. |
| `voice.device` | `cuda` (with `compute_type: "float16"`) for faster transcription on an NVIDIA GPU. |
| `screen.monitor` | Which monitor to control (1 = primary). |
| `hotkeys` | For example `"<ctrl>+<alt>+<space>"`. |
| `overlay.mode` | `"orb"` (default, the status pill) or `"panel"` to always show the full panel. |

## Safety

- **Nova acts autonomously.** Its instructions tell it not to type passwords or card numbers, not to buy, pay or delete anything unless you explicitly ask, and to ask you when it's unsure. Those are instructions to an AI model, not hard locks.
- **Prompt injection is real.** A web page, email or document can contain text meant to steer an AI agent. Nova is told to treat on-screen text as data, not commands, but be careful letting it browse unknown sites while you're signed in to important accounts.
- **Your API key** is stored in plain text in `config.json` if you enter it in Settings. That file is in `.gitignore`, so don't force-add it. The environment variable is the safer option.
- **Screenshots** of your primary monitor are sent to the model you choose. With Claude, that means Anthropic's API; with Ollama, they stay on your machine.

## How it works

```
mic (always open) → voice activity detection → faster-whisper → "stop"/"stop listening"/… ?
                                                                       │
panel text box ────────────────────────────────────────────────────────┤
                                                                       ▼
            task queue → agent loop: screenshot → model → mouse/keyboard actions → screenshot → …
                                                                       │
                                                       short reply → neural voice
```

| File | Role |
|---|---|
| `overlay_app/backends.py` | The agent loop. `ClaudeBackend` uses Claude's `computer_toolset_20260801` (or the older `computer_20251124` tool for earlier models); `OllamaBackend` prompts a local vision model for JSON actions. |
| `overlay_app/computer.py` | Screen capture, coordinate scaling and mouse/keyboard execution. |
| `overlay_app/voice.py` | Always-on listener with talk-over detection, Whisper transcription, and interruptible speech. |
| `overlay_app/overlay.py` | The status pill, the panel and the Settings dialog (PySide6). |
| `overlay_app/hotkeys.py` | Global hotkeys via Windows `RegisterHotKey`. |
| `overlay_app/__main__.py` | Wires it all together: joining requests split by pauses, the task queue, mid-task corrections, echo rejection, stop/interrupt handling. |

## Troubleshooting

- **Clicks land in the wrong place:** Nova works in physical pixels. On multi-monitor setups with different scaling, set `screen.monitor` to the one you want controlled.
- **It can't click or type in some apps:** Windows blocks input into apps running as Administrator. Run `run.bat` as Administrator to control those.
- **Robotic voice:** set Voice engine to *natural* in Settings. Natural voices need internet; offline, Nova falls back to Windows voices.
- **Talking over it doesn't stop it:** your speakers are as loud at the mic as you are. Use headphones, turn the speakers down, or lower `voice.barge_in_ratio` to about 1.4.
- **It cuts itself off:** raise `voice.barge_in_ratio`.
- **It hears things you didn't say:** set a wake word, or raise `voice.vad_aggressiveness`.
- **It cuts you off mid-sentence:** raise "Pause that ends a request" in Settings.
- **A hotkey does nothing:** the log says if another app already owns it. Pick a different one in `config.json`.
- **"Ollama model isn't pulled":** run `ollama pull qwen2.5vl:7b`, or choose your own vision model in Settings.

## Notes

- Windows only for now. It uses Windows-specific APIs for hotkeys, screen capture exclusion and voices.
- The natural voice uses Microsoft Edge's online read-aloud service through the [`edge-tts`](https://github.com/rany2/edge-tts) package. It's not an official API and could change.
- This is a personal project shared as-is. Issues and pull requests are welcome.

## License

[MIT](LICENSE)
