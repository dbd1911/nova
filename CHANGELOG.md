# Changelog

All notable changes to Nova are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- Project logo, shown at the top of the README.
- Cheaper by default: each request starts on Claude Haiku 5.5 and is handed to the main model (Sonnet 5.5) only if Haiku gets stuck. Say "use Sonnet" or "use Haiku" to choose for one request, or set Model choice in Settings.
- Usage meter: tokens and estimated cost per request, a daily total in the panel, and today's and this month's totals in Settings.

### Changed
- After 10 idle minutes Nova starts a fresh conversation instead of resending the old one at full price (`agent.forget_after_minutes`).
- The step limit per request is now 25 (was 60), so a stuck task can't keep spending. Configs that still had the old default are updated.
- Nova no longer says a canned "Got it" before every answer. Questions are answered directly; for tasks, Nova says in a few words what it's doing as it starts (for example "Opening Spotify."), then a few words when it's done.

## [1.0.0] - 2026-12-18

First public version.

### Features
- Voice control of a Windows PC: speak a request and an AI model carries it out with the mouse and keyboard.
- Two backends: Claude via the Anthropic API (computer-use toolset, with the older `computer_20251124` tool for earlier models), or a local vision model through Ollama.
- Always-on listening with voice activity detection. A request split by pauses is joined back together before Nova acts on it.
- Local speech recognition with faster-whisper, plus a word list for app and contact names.
- Natural neural voice (Microsoft Edge read-aloud voices), with built-in Windows voices as an offline fallback.
- One short acknowledgement when work starts and one short reply when everything asked is done. Nova only explains when asked.
- Mid-task corrections: anything said while Nova works is folded into the current task.
- Voice commands: "stop", "stop listening", "new conversation", and an optional wake word.
- Status pill at the top of the screen (Off / Listening / Working), with a panel for the activity log and typed requests.
- Global hotkeys (Ctrl+Alt+M mic, Ctrl+Alt+X stop, Ctrl+Alt+O panel) that switch to a free combination if another app owns one.
- Safety: kill switch, mouse-corner failsafe, instructions not to enter credentials, buy, pay or delete unless asked, and to treat on-screen text as data rather than instructions.
- Speed: JPEG screenshots, prompt caching, a speed setting (fast / balanced / thorough) and actions batched per step.
- First-run welcome window that asks for the API key. Setup checks the Python version and stops with a clear message if any step fails.

### Reliability
- The mic pauses while Nova speaks, and anything that matches Nova's own words is ignored, so it never hears or answers itself. Talking over Nova is an opt-in setting for headphone users.
- Conversation history is handled so the API's thinking-block signatures stay valid; if the API ever rejects the history, it is cleared and the request retried once.
- Stop takes effect immediately, even during a request to the model.

[1.0.0]: https://github.com/dbd1911/nova/releases/tag/v1.0.0
