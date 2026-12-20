"""Spoken prompts and beeps, on a background thread.

Windows: the built-in SAPI voice through pywin32 (no install, no internet).
Elsewhere: pyttsx3 if present, otherwise silent. ``speaking`` is emitted so
the voice listener can ignore the computer's own voice.
"""
from __future__ import annotations

import logging
import queue
import sys
import threading
import time

from PySide6.QtCore import QObject, Signal

logger = logging.getLogger(__name__)


class Speaker(QObject):
    speaking = Signal(bool)

    def __init__(self) -> None:
        super().__init__()
        self.enabled = True
        self.rate = 1  # SAPI rate, -10..10
        self._q: queue.Queue = queue.Queue()
        self._backend = "none"
        self._t = threading.Thread(target=self._run, name="speaker", daemon=True)
        self._t.start()

    @property
    def backend(self) -> str:
        return self._backend

    def say(self, text: str, interrupt: bool = False) -> None:
        if not self.enabled or not text:
            return
        if interrupt:
            self._drain()
        self._q.put(("say", text))

    def beep(self, kind: str = "start") -> None:
        self._q.put(("beep", kind))

    def _drain(self) -> None:
        try:
            while True:
                self._q.get_nowait()
        except queue.Empty:
            pass

    def _run(self) -> None:
        voice = None
        engine = None
        if sys.platform == "win32":
            try:
                import pythoncom  # type: ignore
                import win32com.client  # type: ignore

                pythoncom.CoInitialize()
                voice = win32com.client.Dispatch("SAPI.SpVoice")
                voice.Rate = self.rate
                self._backend = "Windows SAPI"
            except Exception as exc:  # noqa: BLE001
                logger.warning("SAPI unavailable: %s", exc)
        if voice is None:
            try:
                import pyttsx3  # type: ignore

                engine = pyttsx3.init()
                self._backend = "pyttsx3"
            except Exception as exc:  # noqa: BLE001
                logger.info("No text-to-speech: %s", exc)
        while True:
            kind, arg = self._q.get()
            self.speaking.emit(True)
            try:
                if kind == "beep":
                    self._beep(arg)
                elif voice is not None:
                    voice.Rate = self.rate
                    voice.Speak(arg)
                elif engine is not None:
                    engine.say(arg)
                    engine.runAndWait()
            except Exception as exc:  # noqa: BLE001
                logger.warning("speech failed: %s", exc)
            finally:
                time.sleep(0.25)  # room echo
                if self._q.empty():
                    self.speaking.emit(False)

    @staticmethod
    def _beep(kind: str) -> None:
        tones = {"start": [(880, 120)], "done": [(660, 90), (990, 140)],
                 "error": [(300, 350)], "tick": [(1200, 40)]}.get(kind, [(800, 100)])
        if sys.platform == "win32":
            import winsound

            for f, d in tones:
                winsound.Beep(f, d)
        else:
            time.sleep(sum(d for _, d in tones) / 1000)
