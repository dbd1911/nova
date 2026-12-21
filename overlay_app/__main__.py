"""Nova entry point: python -m overlay_app"""
from __future__ import annotations

import logging
import queue
import random
import re
import sys
import threading
import time
import traceback

from . import __version__, winutil

winutil.enable_dpi_awareness()  # before Qt and before any screen measurement

from PySide6.QtCore import QObject, Signal  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from .backends import ClaudeBackend, OllamaBackend  # noqa: E402
from .usage import short_name  # noqa: E402
from .computer import Computer, Screen, Stopped  # noqa: E402
from .config import HOTKEY_FALLBACKS, LOG_DIR, anthropic_key, load_config, save_config  # noqa: E402
from .hotkeys import start_hotkeys  # noqa: E402
from PySide6.QtCore import QTimer  # noqa: E402

from .overlay import Orb, Overlay, SettingsDialog, orb_menu, pretty_hotkey  # noqa: E402
from .voice import FILLERS, ContinuousListener, Speaker, Transcriber, normalize  # noqa: E402

RESET_PHRASES = {"new conversation", "start over", "reset", "new chat", "clear conversation"}
STOP_PHRASES = {"stop", "cancel", "never mind", "nevermind", "abort", "stop that", "cancel that", "halt",
                "stop stop", "stop it"}
ACKS = ["On it.", "Got it.", "Working on it.", "Sure thing.", "You got it."]
STOCK_PHRASES = ACKS + ["Okay, starting fresh.", "Yes?", "Something went wrong."]
SLEEP_PHRASES = {"stop listening", "go to sleep", "mic off", "pause listening", "turn off the mic",
                 "turn off listening"}

log = logging.getLogger("overlay")


class Bridge(QObject):
    """Thread-safe hops from worker threads to the UI thread."""
    invoke = Signal(object)
    status = Signal(str, str)
    log = Signal(str, str)
    heard = Signal(str)
    level = Signal(float)
    listening = Signal(bool)
    talk = Signal()
    stop = Signal()
    toggle = Signal()


class Controller:
    def __init__(self, app: QApplication):
        self.app = app
        self.cfg = load_config()
        self.bridge = Bridge()
        self.overlay = Overlay(self.cfg)
        self.orb = Orb(self.cfg)
        self.orb_mode = self.cfg["overlay"].get("mode", "orb") == "orb"

        self.tasks: "queue.Queue[str]" = queue.Queue()
        self.utterances: queue.Queue = queue.Queue()
        self.current_stop = threading.Event()
        self.busy = False
        self.agent_lock = threading.Lock()
        self.backend = None
        self.speaker = None
        self.transcriber = None
        self.listener = None
        self.wake_armed_until = 0.0
        self.hearing = False
        self._inflight = 0
        self._inflight_lock = threading.Lock()
        self._pending: list[str] = []
        self._pending_due = 0.0
        self._pending_lock = threading.Lock()
        self._last_ack = 0.0
        self._last_task_end = 0.0

        b, o = self.bridge, self.overlay
        b.invoke.connect(lambda job: job())
        b.status.connect(o.set_status)
        b.log.connect(o.add_log)
        b.log.connect(lambda kind, text: log.warning(text) if kind == "error" else None)
        b.heard.connect(o.set_heard)
        b.level.connect(o.set_level)
        b.listening.connect(o.set_listening)
        b.status.connect(self.orb.set_status)
        b.level.connect(self.orb.set_level)
        b.listening.connect(self.orb.set_listening)
        b.listening.connect(lambda on: setattr(self, "_mic_on", on))
        self._mic_on = False
        b.talk.connect(self.toggle_listening)
        b.stop.connect(self.stop_all)
        b.toggle.connect(self.toggle_panel)
        o.talk_clicked.connect(self.toggle_listening)
        o.capture_checked.connect(self._report_capture)
        o.stop_clicked.connect(self.stop_all)
        o.submitted.connect(self.enqueue)
        o.new_chat_clicked.connect(self.new_chat)
        o.settings_clicked.connect(self.open_settings)
        o.quit_clicked.connect(self.quit)
        o.moved.connect(self.remember_position)
        self.orb.clicked.connect(self.toggle_panel)
        self.orb.menu_requested.connect(self.show_orb_menu)
        self.orb.moved.connect(self.remember_orb_position)

        self._build_voice()
        self._build_backend()
        o.place()
        if self.orb_mode:
            o.user_hidden = True       # the panel opens from the orb
            self.orb.place()
            self.orb.show()
            QTimer.singleShot(800, lambda: self._report_capture(self.orb.capture_excluded))
        else:
            o.show()
        self._start_hotkeys()
        QTimer.singleShot(900, self._first_run_check)
        threading.Thread(target=self._task_loop, daemon=True, name="tasks").start()
        threading.Thread(target=self._stt_loop, daemon=True, name="stt").start()
        threading.Thread(target=self._dispatch_loop, daemon=True, name="dispatch").start()
        threading.Thread(target=self._warm_up, args=(True,), daemon=True).start()
        self.refresh_status()

    # ------------------------------------------------------------ building blocks
    def _build_voice(self):
        v = self.cfg["voice"]
        was_listening = bool(self.listener and self.listener.running)
        if self.listener:
            self.listener.stop()
        if self.speaker:
            self.speaker.close()
        self.transcriber = Transcriber(v["whisper_model"], v["device"], v["compute_type"], v["language"],
                                       v.get("vocabulary", ""))
        self.speaker = Speaker(
            v["tts_enabled"], v["tts_rate"], v.get("tts_voice", ""),
            on_start=self.refresh_status,
            on_done=self.refresh_status,
            engine=v.get("tts_engine", "natural"),
            natural_voice=v.get("natural_voice", ""),
            on_error=lambda m: self.bridge.log.emit("info", m),
        )
        barge = bool(v.get("barge_in", True))
        mute = bool(v.get("mute_while_speaking", True)) and not barge
        self.listener = ContinuousListener(
            on_utterance=self._on_utterance,
            sample_rate=v["sample_rate"],
            silence_seconds=v["silence_seconds"],
            max_seconds=v["max_record_seconds"],
            aggressiveness=v.get("vad_aggressiveness", 2),
            on_level=self.bridge.level.emit,
            on_speech=self._on_speech,
            is_muted=(lambda: self.speaker.busy()) if mute else (lambda: False),
            is_speaking=(lambda: self.speaker.playing()) if barge else (lambda: False),
            on_barge_in=self._on_barge_in,
            barge_in_ratio=v.get("barge_in_ratio", 1.8),
        )
        threading.Thread(target=self.speaker.prewarm, args=(STOCK_PHRASES,), daemon=True).start()
        if was_listening:
            self.start_listening()

    def _start_hotkeys(self):
        """Register the hotkeys, falling back to the next free combination if another app owns one."""
        hk = self.cfg["hotkeys"]
        actions = []
        for name, cb in (("talk", self.bridge.talk.emit), ("stop", self.bridge.stop.emit),
                         ("toggle_overlay", self.bridge.toggle.emit)):
            specs = [hk[name]] + [s for s in HOTKEY_FALLBACKS[name] if s != hk[name]]
            actions.append((name, specs, cb))
        self.hotkeys, chosen = start_hotkeys(actions, lambda msg: self.bridge.log.emit("error", msg))
        changed = False
        for name, spec in chosen.items():
            if spec != hk[name]:
                self.bridge.log.emit("info", f"{pretty_hotkey(hk[name])} is used by another app, "
                                             f"so Nova uses {pretty_hotkey(spec)} instead.")
                hk[name] = spec
                changed = True
        if chosen.get("talk"):
            self.bridge.log.emit("info", f"Mic on/off: {pretty_hotkey(chosen['talk'])}")
        log.info("hotkeys: %s", chosen)
        self.overlay.update_hotkey_labels(self.cfg)
        if changed or self.cfg.get("_migrated"):
            save_config(self.cfg)

    def _before_capture(self):
        # Only the big panel is worth hiding for a screenshot. The small status pill is left alone
        # (no blinking); the model is told to ignore it.
        self._hid_for_capture = False
        if not self.overlay.capture_excluded and self.overlay.isVisible():
            self.run_on_ui(self.overlay.hide_for_agent)
            self._hid_for_capture = True
            time.sleep(0.06)

    def _after_capture(self):
        if getattr(self, "_hid_for_capture", False):
            self.run_on_ui(self.overlay.show_after_agent)
            self._hid_for_capture = False

    def run_on_ui(self, fn, timeout: float = 1.0):
        """Run fn on the UI thread and wait briefly. Never blocks forever, so it can't deadlock."""
        if threading.current_thread() is threading.main_thread():
            fn()
            return
        done = threading.Event()

        def job():
            try:
                fn()
            finally:
                done.set()
        self.bridge.invoke.emit(job)
        done.wait(timeout)

    # Window changes go through Qt on the UI thread. Hiding the window natively from a worker
    # thread left Qt out of sync, which is what froze the panel's buttons.
    def _hide_overlay(self):
        self.run_on_ui(lambda: (self.overlay.hide_for_agent(), self.orb.hide_for_agent()))  # for clicks under them

    def _show_overlay(self):
        self.run_on_ui(lambda: (self.overlay.show_after_agent(), self.orb.show_after_agent()))

    def _our_rects(self):
        return [r for r in (self.overlay.physical_rect(), self.orb.physical_rect()) if r]

    def toggle_panel(self):
        o = self.overlay
        if o.isVisible():
            o.toggle_visible()
            return
        if self.orb_mode and self.orb.isVisible():
            # open just below the orb, kept on screen
            o.adjustSize()
            geo = QGuiApplication.screenAt(self.orb.geometry().center()) or QGuiApplication.primaryScreen()
            area = geo.availableGeometry()
            x = self.orb.x() + self.orb.width() // 2 - o.width() // 2
            y = self.orb.y() + self.orb.height() + 4
            o.move(max(area.left() + 4, min(x, area.right() - o.width() - 4)),
                   max(area.top() + 4, min(y, area.bottom() - o.height() - 4)))
        o.toggle_visible()

    def show_orb_menu(self, pos):
        orb_menu({
            "panel": self.toggle_panel,
            "listen": self.toggle_listening,
            "stop": self.stop_all,
            "new": self.new_chat,
            "settings": self.open_settings,
            "quit": self.quit,
        }, self._mic_on, pos, self.cfg["hotkeys"])

    def remember_orb_position(self, x: int, y: int):
        self.cfg["overlay"]["orb_x"], self.cfg["overlay"]["orb_y"] = x, y
        save_config(self.cfg)

    def _report_capture(self, ok: bool):
        log.info("overlay kept out of screenshots: %s (last error %s)", ok, winutil.last_capture_error)

    def _build_backend(self):
        cfg = self.cfg
        use_ollama = cfg["backend"] == "ollama"
        s, o = cfg["screen"], cfg["ollama"]
        screen = Screen(
            monitor=s["monitor"],
            max_long_edge=o["max_long_edge"] if use_ollama else s["max_long_edge"],
            multiple=o.get("round_to_multiple") if use_ollama else None,
            grid=bool(o.get("draw_grid")) if use_ollama else False,
            cursor=s.get("draw_cursor", True),
            image_format=s.get("image_format", "jpeg"),
            jpeg_quality=s.get("jpeg_quality", 80),
            before_capture=self._before_capture,
            after_capture=self._after_capture,
        )
        computer = Computer(
            screen, cfg["agent"]["settle_delay"],
            avoid_rect=self._our_rects,
            hide_overlay=self._hide_overlay, show_overlay=self._show_overlay,
        )
        emit_log = self.bridge.log.emit
        emit_status = self.bridge.status.emit
        if use_ollama:
            self.backend = OllamaBackend(cfg, computer, emit_log, emit_status)
        else:
            self.backend = ClaudeBackend(cfg, anthropic_key(cfg), computer, emit_log, emit_status)
            self.backend.usage.attach(LOG_DIR / "usage.json")
        self.backend.announce = self._announce
        if use_ollama:
            label = f"ollama: {cfg['ollama']['model']}"
        elif self.backend.stepping_up:
            label = (f"claude: {short_name(self.backend.cheap_model)} first, "
                     f"{short_name(self.backend.main_model)} when needed")
        else:
            label = f"claude: {cfg['claude']['model']}"
        log.info("Nova %s, backend %s", __version__, label)
        self.bridge.log.emit("info", f"Nova {__version__} · {label}")

    def _warm_up(self, startup: bool = False):
        if isinstance(self.backend, OllamaBackend):
            warn = self.backend.check()
            if warn:
                self.bridge.log.emit("error", warn)
        elif not anthropic_key(self.cfg):
            self.bridge.log.emit("error", "No Anthropic API key yet. Right-click the status pill → Settings…, "
                                          "or set ANTHROPIC_API_KEY.")
        try:
            self.bridge.status.emit("idle", "Loading speech model…")
            self.transcriber.load()
        except Exception as e:
            self.bridge.log.emit("error", f"Speech model failed to load: {e}")
        self.refresh_status()
        if startup and self.cfg["voice"].get("listen_on_start") and not self.listener.running:
            self.bridge.talk.emit()

    # ------------------------------------------------------------ status
    def refresh_status(self):
        n = self.tasks.qsize()
        queued = f" · {n} queued" if n else ""
        if self.busy:
            return  # the backend reports its own progress
        if self.speaker and self.speaker._speaking:
            self.bridge.status.emit("speaking", "Speaking…" + queued)
        elif self.listener and self.listener.running:
            if self.hearing:
                self.bridge.status.emit("hearing", "Hearing you…" + queued)
            else:
                ww = self.cfg["voice"].get("wake_word", "").strip()
                hint = f" (say “{ww}…”)" if ww else ""
                self.bridge.status.emit("listening", "Listening" + hint + queued)
        else:
            self.bridge.status.emit("idle", "Mic off" + queued)

    def _on_speech(self, active: bool):
        self.hearing = active
        self.refresh_status()

    # ------------------------------------------------------------ listening
    def start_listening(self):
        self.listener.start()
        time.sleep(0.15)
        if self.listener.error or not self.listener.running:
            self.bridge.log.emit("error", self.listener.error or "Microphone didn't start.")
            self.bridge.listening.emit(False)
        else:
            self.bridge.listening.emit(True)
        self.refresh_status()

    def stop_listening(self):
        self.listener.stop()
        self.hearing = False
        self.bridge.listening.emit(False)
        self.refresh_status()

    def toggle_listening(self):
        # Opening/closing the audio device can take a moment, so keep it off the UI thread.
        threading.Thread(target=self._toggle_listening, daemon=True).start()

    def _toggle_listening(self):
        if self.listener.running:
            self.stop_listening()
            self.bridge.log.emit("info", "Listening off.")
        else:
            self.speaker.stop()
            self.start_listening()
            if self.listener.running:
                self.bridge.log.emit("info", "Listening. Just talk; say “stop” to cancel or “stop listening” to turn off.")

    def _on_barge_in(self):
        """The user started talking over the assistant: stop speaking right away and listen."""
        if self.speaker._speaking or self.speaker.playing(0):
            self.speaker.stop()
            self.bridge.log.emit("info", "(interrupted)")

    def _is_echo(self, text: str, meta: dict) -> bool:
        """Did the mic pick up Nova's own voice from the speakers rather than the user?

        Only possible if Nova was speaking while this audio was recorded; then it's an echo when
        (nearly) every word heard is a word Nova was saying.
        """
        said_text = self.speaker.spoke_during(meta.get("start", 0), meta.get("end", time.time()))
        if not said_text:
            return False
        said = set(normalize(said_text).split())
        heard = normalize(text).split()
        if not heard or not said:
            return False
        overlap = sum(w in said for w in heard) / len(heard)
        return overlap >= (0.6 if len(heard) >= 4 else 0.99)

    def _on_utterance(self, audio, meta):
        with self._inflight_lock:
            self._inflight += 1
        self.utterances.put((audio, meta))

    def _stt_loop(self):
        while True:
            item = self.utterances.get()
            if item is None:
                return
            audio, meta = item
            try:
                if self.listener.error:
                    self.bridge.log.emit("error", self.listener.error)
                if not self.busy:
                    self.bridge.status.emit("transcribing", "Transcribing…")
                t0 = time.time()
                try:
                    text = self.transcriber.transcribe(audio, self.listener.sr)
                except Exception as e:
                    self.bridge.log.emit("error", f"Transcription failed: {e}")
                    text = ""
                dt = time.time() - t0
                if text and self._is_echo(text, meta):
                    log.info("ignored own voice: %s", text)
                    self.bridge.log.emit("info", f"(ignored own voice: “{text}”)")
                    text = ""
                if text:
                    log.info("heard (%.1fs, %.1fs audio): %s", dt, audio.size / self.listener.sr, text)
                    self.bridge.log.emit("timing", f"speech-to-text {dt:.1f}s")
                    self.on_heard(text)
            finally:
                with self._inflight_lock:
                    self._inflight -= 1
            self.refresh_status()

    def on_heard(self, text: str):
        """Route one transcribed utterance: a control phrase now, or part of a request."""
        n = normalize(text)
        ww = normalize(self.cfg["voice"].get("wake_word", ""))
        if n in STOP_PHRASES:
            self.bridge.heard.emit(text)
            self._drop_pending()
            self.stop_all()
            return
        if n in SLEEP_PHRASES:
            self.bridge.heard.emit(text)
            self._drop_pending()
            if self.listener.running:
                self.bridge.talk.emit()
            return
        continuing = bool(self._pending)
        if ww and continuing and self._starts_with_wake(n, ww):
            # "Hey Nova…" again starts a new request: send what was collected so far first.
            with self._pending_lock:
                earlier = " ".join(self._pending).strip()
                self._pending.clear()
            if earlier:
                self.enqueue(earlier)
            continuing = False
        if ww and not continuing:
            words = n.split()
            wwords = ww.split()
            for lead in (wwords, ["hey"] + wwords, ["ok"] + wwords, ["okay"] + wwords):
                if words[:len(lead)] == lead:
                    rest = text.split(None, len(lead))
                    text = rest[len(lead)] if len(rest) > len(lead) else ""
                    break
            else:
                if time.time() > self.wake_armed_until:
                    return  # not addressed to us
            self.wake_armed_until = 0.0
            if not text.strip(" ,.!?"):
                self.wake_armed_until = time.time() + 8
                self.speaker.say("Yes?")
                return
            text = text.strip(" ,")
            n = normalize(text)
        if (not continuing and self.cfg["voice"].get("ignore_fillers", True) and n in FILLERS
                and time.time() > self.wake_armed_until):
            self.bridge.log.emit("info", f"(ignored “{text}”)")
            return
        if n in RESET_PHRASES and not continuing:
            self.bridge.heard.emit(text)
            self.new_chat()
            self.speaker.say("Okay, starting fresh.")
            return
        self._add_pending(text)

    # ------------------------------------------------------------ joining a request split by pauses
    # People pause mid-sentence. Instead of acting on the first fragment, hold it briefly and glue on
    # whatever follows: wait while you're still talking or a fragment is still being transcribed, and
    # longer if the text so far sounds unfinished ("…and", "…how...").
    UNFINISHED = re.compile(r"(\.\.\.|…|,|\b(and|but|or|so|then|to|the|a|an|that|because|with|of|for|"
                            r"um|uh|like|my|your|is|are|which|who|if|when)\s*)$", re.I)

    @staticmethod
    def _starts_with_wake(n: str, ww: str) -> bool:
        words, wwords = n.split(), ww.split()
        return any(words[:len(lead)] == lead
                   for lead in (wwords, ["hey"] + wwords, ["ok"] + wwords, ["okay"] + wwords))

    def _add_pending(self, text: str):
        with self._pending_lock:
            self._pending.append(text.strip())
            joined = " ".join(self._pending)
            wait = 2.0 if self.UNFINISHED.search(joined.rstrip()) else 0.6
            self._pending_due = time.time() + wait
        self.bridge.heard.emit(joined)

    def _drop_pending(self):
        with self._pending_lock:
            self._pending.clear()

    def _dispatch_loop(self):
        while True:
            time.sleep(0.1)
            with self._pending_lock:
                if not self._pending or time.time() < self._pending_due:
                    continue
                if self.hearing or self._inflight > 0:
                    continue   # more of the same request is on its way
                text = " ".join(self._pending).strip()
                self._pending.clear()
            if text:
                self.enqueue(text)

    # ------------------------------------------------------------ tasks
    def _working(self) -> bool:
        return self.busy or not self.tasks.empty()

    def enqueue(self, text: str):
        text = text.strip()
        if not text:
            return
        if self.busy and self.tasks.empty() and hasattr(self.backend, "add_update"):
            # The task in progress picks this up at its next step ("also…", "no, the other one").
            # No spoken reply: it's already working, and talking now would talk over the user.
            self.backend.add_update(text)
            self.bridge.log.emit("queued", f"Added to current task: {text}")
        else:
            if self._working():
                self.bridge.log.emit("queued", f"Queued: {text}")
            self.tasks.put(text)
            # Nothing is said here. Claude decides: a question gets answered directly, a task gets a short
            # "here's what I'm doing" line when it starts acting (see _announce).
        self.refresh_status()

    def _announce(self, text):
        """Called by the backend when a request turns out to be a task and it starts acting."""
        if not self.cfg["voice"].get("acknowledge", True):
            return
        if text:
            self.bridge.log.emit("reply", text)
            self.speaker.say(text)
        elif time.time() - self._last_ack > 6:     # it gave no line of its own
            self.speaker.say(random.choice(ACKS))
        self._last_ack = time.time()

    def _task_loop(self):
        while True:
            text = self.tasks.get()
            if text is None:
                return
            with self.agent_lock:
                stop = threading.Event()
                self.current_stop = stop
                self.busy = True
                self.bridge.heard.emit(text)
                self.bridge.log.emit("user", text)
                self._forget_if_idle()
                t0 = time.time()
                try:
                    reply = self.backend.run(text, stop)
                    self.bridge.log.emit("reply", reply)
                    self.bridge.log.emit("timing", f"task {time.time() - t0:.1f}s")
                    asks = reply.rstrip().endswith("?")
                    # Speak when the whole job is finished, or when Nova needs an answer.
                    if asks or (self.tasks.empty() and not self._pending):
                        self.speaker.say(reply)
                    if asks:
                        # accept the answer without the wake word (and let a bare "yes"/"okay" through)
                        self.wake_armed_until = time.time() + 15 + len(reply) / 12
                except Stopped:
                    pass  # stop_all already reported it
                except Exception as e:
                    log.error("task failed\n%s", traceback.format_exc())
                    msg = str(e) or e.__class__.__name__
                    if e.__class__.__name__ == "FailSafeException":
                        msg = "Mouse moved to the top-left corner, so I stopped."
                    self.bridge.log.emit("error", msg)
                    self.speaker.say("Something went wrong.")
                finally:
                    self.busy = False
                    self._last_task_end = time.time()
            self.refresh_status()

    def _forget_if_idle(self):
        """After a long pause the API's cache has expired, so resending the old conversation costs full price.
        Start fresh instead; a follow-up right after a task still has the context."""
        minutes = float(self.cfg["agent"].get("forget_after_minutes", 10) or 0)
        if minutes <= 0 or not self._last_task_end or not getattr(self.backend, "messages", None):
            return
        if time.time() - self._last_task_end > minutes * 60:
            self.backend.reset()
            self.bridge.log.emit("info", "Starting a fresh conversation after a break.")

    def _clear_queue(self) -> int:
        n = 0
        try:
            while True:
                self.tasks.get_nowait()
                n += 1
        except queue.Empty:
            pass
        return n

    def stop_all(self):
        self._drop_pending()
        dropped = self._clear_queue()
        was_busy = self.busy
        self.current_stop.set()
        self.speaker.stop()
        if was_busy or dropped:
            self.bridge.log.emit("info", "Stopped" + (f", cleared {dropped} queued" if dropped else "") + ".")
        self.refresh_status()

    def new_chat(self):
        self.stop_all()

        def reset():
            with self.agent_lock:
                if self.backend:
                    self.backend.reset()
            self.bridge.heard.emit("")
            self.bridge.log.emit("info", "— New conversation —")
        threading.Thread(target=reset, daemon=True).start()

    # ------------------------------------------------------------ settings
    def _first_run_check(self):
        """A brand-new user with no API key gets Settings opened for them, with a short welcome."""
        if self.cfg["backend"] == "claude" and not anthropic_key(self.cfg):
            self.open_settings(welcome=True)

    def open_settings(self, welcome: bool = False):
        dlg = SettingsDialog(self.cfg, welcome=welcome)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        if not dlg.exec():
            if welcome:
                self.bridge.log.emit("error", "No API key yet. Right-click the status pill and choose Settings… when you're ready.")
                self.orb.setToolTip("Nova needs an API key: right-click → Settings…")
            return
        old_voice = dict(self.cfg["voice"])
        self.cfg = dlg.apply()
        save_config(self.cfg)
        self.overlay.cfg = self.cfg
        self.stop_all()
        voice_changed = self.cfg["voice"] != old_voice

        def rebuild():  # waits for the stopped task to unwind without freezing the panel
            if voice_changed:
                self._build_voice()
            with self.agent_lock:
                self._build_backend()
            self._warm_up()
            ready = self.cfg["backend"] == "ollama" or bool(anthropic_key(self.cfg))
            if welcome and ready:
                hk = pretty_hotkey(self.cfg["hotkeys"]["talk"])  # noqa: F841
                self.bridge.log.emit("info", f"All set. Press {hk} and start talking.")
                self.speaker.say(f"All set. Press {hk.replace('+', ' ')} and start talking.")
        threading.Thread(target=rebuild, daemon=True).start()

    def remember_position(self, x: int, y: int):
        self.cfg["overlay"]["x"], self.cfg["overlay"]["y"] = x, y
        save_config(self.cfg)

    def quit(self):
        self.stop_all()
        if self.listener:
            self.listener.stop()
        self.app.quit()


def main():
    LOG_DIR.mkdir(exist_ok=True)
    logging.basicConfig(filename=LOG_DIR / "overlay.log", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    app = QApplication(sys.argv)
    app.setApplicationName("Nova")
    app.setApplicationVersion(__version__)
    app.setQuitOnLastWindowClosed(False)
    Controller(app)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
