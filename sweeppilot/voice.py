"""Hands-free commands with Vosk: offline, grammar-limited speech recognition.

Only the command phrases below can be recognised (anything else comes back as
[unk] and is ignored), and every word must clear a confidence threshold, so
talking at the bench doesn't trigger sweeps. The ~40 MB English model is
downloaded once on first use.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

from PySide6.QtCore import QObject, Signal

logger = logging.getLogger(__name__)

MODEL_NAME = "vosk-model-small-en-us-0.15"
MODEL_URL = f"https://alphacephei.com/vosk/models/{MODEL_NAME}.zip"

# phrase -> command
COMMANDS: dict[str, str] = {
    "sweep": "sweep",
    "run sweep": "sweep",
    "okay sweep": "sweep",
    "okay run sweep": "sweep",
    "take sweep": "sweep",
    "next sweep": "sweep",
    "sweep it": "sweep",
    "redo": "redo",
    "redo last": "redo",
    "redo that": "redo",
    "do it again": "redo",
    "again": "redo",
    "skip": "skip",
    "skip this": "skip",
    "skip step": "skip",
    "go back": "back",
    "back": "back",
    "previous": "back",
    "repeat": "repeat",
    "say again": "repeat",
    "what's next": "repeat",
    "where am i": "repeat",
    "status": "status",
    "how many left": "status",
    "result": "result",
    "read result": "result",
    "calibrate": "calibrate",
    "start calibration": "calibrate",
    "stop": "stop",
    "cancel": "stop",
    "abort": "stop",
    "pause listening": "pause",
    "stop listening": "pause",
    "resume listening": "resume",
    "start listening": "resume",
}


def match_command(text: str) -> str | None:
    """Map recognised text to a command. Accepts a leading 'okay'/'hey'."""
    t = " ".join(text.lower().replace("[unk]", " ").split())
    if not t:
        return None
    if t in COMMANDS:
        return COMMANDS[t]
    for lead in ("okay ", "ok ", "hey ", "please "):
        if t.startswith(lead) and t[len(lead):] in COMMANDS:
            return COMMANDS[t[len(lead):]]
    return None


def grammar() -> str:
    words = sorted(set(COMMANDS) | {"okay", "hey", "please"})
    return json.dumps(words + ["[unk]"])


def model_dir(base: Path) -> Path:
    return base / MODEL_NAME


def ensure_model(base: Path, progress=None) -> Path:
    """Download and unpack the model into base/ if it isn't there yet."""
    target = model_dir(base)
    if (target / "am").exists() or (target / "conf").exists():
        return target
    base.mkdir(parents=True, exist_ok=True)
    tmp = base / (MODEL_NAME + ".zip.part")
    with urllib.request.urlopen(MODEL_URL, timeout=30) as r:  # noqa: S310
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        with open(tmp, "wb") as f:
            while chunk := r.read(1 << 16):
                f.write(chunk)
                got += len(chunk)
                if progress and total:
                    progress(got / total)
    with zipfile.ZipFile(tmp) as z:
        z.extractall(base)
    os.remove(tmp)
    if not target.exists():
        raise IOError("Model archive did not contain " + MODEL_NAME)
    return target


class VoiceListener(QObject):
    command = Signal(str, str)  # command, heard text
    heard = Signal(str, float)  # anything recognised (incl. rejected), confidence
    status = Signal(str)
    level = Signal(float)  # mic level 0..1
    failed = Signal(str)

    def __init__(self, model_path: Path, min_conf: float = 0.7, device=None) -> None:
        super().__init__()
        self.model_path = Path(model_path)
        self.min_conf = min_conf
        self.device = device
        self.paused = False
        self._muted_until = 0.0
        self._mute = False
        self._stop = threading.Event()
        self._t: threading.Thread | None = None

    # the computer's own voice must not be heard as a command
    def set_muted(self, speaking: bool) -> None:
        self._mute = speaking
        if not speaking:
            self._muted_until = time.time() + 0.4

    def start(self) -> None:
        if self._t and self._t.is_alive():
            return
        self._stop.clear()
        self._t = threading.Thread(target=self._run, name="voice", daemon=True)
        self._t.start()

    def stop(self) -> None:
        self._stop.set()

    def running(self) -> bool:
        return bool(self._t and self._t.is_alive())

    def handle_result(self, res: dict) -> None:
        """Process one Vosk final result (separate for testing)."""
        text = res.get("text", "").strip()
        if not text:
            return
        words = res.get("result") or []
        conf = min((w.get("conf", 0.0) for w in words), default=0.0)
        self.heard.emit(text, conf)
        cmd = match_command(text)
        if cmd is None or "[unk]" in text:
            return
        if conf < self.min_conf:
            self.status.emit(f'Ignored "{text}" (confidence {conf:.2f})')
            return
        if self.paused and cmd != "resume":
            return
        if cmd == "pause":
            self.paused = True
        elif cmd == "resume":
            self.paused = False
        self.command.emit(cmd, text)

    def _run(self) -> None:
        try:
            import sounddevice as sd  # type: ignore
            import vosk  # type: ignore
        except ImportError as exc:
            self.failed.emit(f"Voice needs vosk and sounddevice: {exc}")
            return
        try:
            vosk.SetLogLevel(-1)
            model = vosk.Model(str(self.model_path))
            rate = 16000
            rec = vosk.KaldiRecognizer(model, rate, grammar())
            rec.SetWords(True)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(f"Could not load the speech model: {exc}")
            return
        q: queue.Queue = queue.Queue()

        def cb(indata, frames, t, st):  # noqa: ARG001
            q.put(bytes(indata))

        try:
            with sd.RawInputStream(samplerate=rate, blocksize=4000, dtype="int16",
                                   channels=1, callback=cb, device=self.device):
                self.status.emit("Listening")
                import array

                while not self._stop.is_set():
                    try:
                        data = q.get(timeout=0.3)
                    except queue.Empty:
                        continue
                    a = array.array("h", data)
                    peak = max((abs(x) for x in a), default=0) / 32768
                    self.level.emit(min(1.0, peak * 3))
                    if self._mute or time.time() < self._muted_until:
                        rec.Reset()
                        continue
                    if rec.AcceptWaveform(data):
                        self.handle_result(json.loads(rec.Result()))
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(f"Microphone error: {exc}")
            return
        self.status.emit("Voice off")


__all__ = ["VoiceListener", "ensure_model", "match_command", "COMMANDS"]
