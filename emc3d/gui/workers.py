"""Background threads. Engines run off the GUI thread; operator prompts block the worker only."""
from __future__ import annotations

import threading
import traceback

from PySide6 import QtCore
from PySide6.QtCore import Signal

from ..engine import Aborted, Callbacks


class CallThread(QtCore.QThread):
    """Runs fn() in a thread; emits done(error_text_or_None, result)."""
    done = Signal(object, object)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self.fn = fn

    def run(self):
        try:
            self.done.emit(None, self.fn())
        except Exception as exc:  # noqa: BLE001 - reported to the GUI
            self.done.emit(str(exc) or exc.__class__.__name__, None)


class JobThread(QtCore.QThread):
    """Runs an engine job. `job(callbacks, abort_event)` does the work."""
    progress = Signal(str)
    trace = Signal(object)          # (ScanSet, angle, freq, peak, avg)
    marker = Signal(object)
    ask = Signal(str)
    finished_job = Signal(object, bool)   # error text or None, aborted

    def __init__(self, job, parent=None):
        super().__init__(parent)
        self.job = job
        self.abort_event = threading.Event()
        self._answer = False
        self._answered = threading.Event()

    def answer(self, ok: bool) -> None:
        self._answer = ok
        self._answered.set()

    def _ask(self, message: str) -> bool:
        self._answered.clear()
        self.ask.emit(message)
        while not self._answered.wait(0.1):
            if self.abort_event.is_set():
                return False
        return self._answer

    def run(self):
        cb = Callbacks(on_progress=self.progress.emit,
                       on_trace=lambda *a: self.trace.emit(a),
                       on_marker=self.marker.emit,
                       ask_operator=self._ask)
        try:
            self.job(cb, self.abort_event)
            self.finished_job.emit(None, False)
        except Aborted:
            self.finished_job.emit(None, True)
        except Exception as exc:  # noqa: BLE001
            aborted = self.abort_event.is_set()
            self.finished_job.emit(None if aborted else (str(exc) or traceback.format_exc()), aborted)
