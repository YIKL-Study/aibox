"""可复用的后台任务页，关闭后不再操作控件。"""
import threading
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QWidget


class TaskPage(QWidget):
    completed = Signal(object, str)
    progress = Signal(str)
    activity_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._busy = False
        self._closed = False
        self._thread = None
        self._cancel = threading.Event()
        self.completed.connect(self._finish_task)

    @property
    def active(self):
        return self._busy

    def start_task(self, action):
        if self._busy or self._closed:
            return False
        self._busy = True
        self._cancel.clear()
        self.activity_changed.emit()

        def work():
            try:
                result, error = action(), ''
            except Exception as exc:
                result, error = None, str(exc)
            if not self._closed:
                try:
                    self.completed.emit(result, error)
                except RuntimeError:
                    if isinstance(result, dict) and result.get('resource') is not None:
                        result['resource'].close()
            elif isinstance(result, dict) and result.get('resource') is not None:
                result['resource'].close()
        self._thread = threading.Thread(target=work, daemon=True)
        self._thread.start()
        return True

    def _finish_task(self, result, error):
        if self._closed:
            return
        self._busy = False
        self.on_result(result, error)
        self.activity_changed.emit()

    def on_result(self, result, error):
        pass

    def shutdown(self):
        self._closed = True
        self._cancel.set()
