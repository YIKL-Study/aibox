"""Main UART recovery. USB discovery, opening and disposal never block Qt."""
from concurrent.futures import Future
import os
import threading

from PySide6.QtCore import QObject, QTimer

from aibox.core import board_profiles
from aibox.core.runtime_info import same_serial_port
from aibox.core.serial_reconnect import IdentityError, ReopenAttempt, find_port, identify


class SerialReconnect(QObject):
    DELAYS = (1, 2, 4, 8, 15)

    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self.timer = QTimer(self, singleShot=True)
        self.timer.timeout.connect(self._search)
        self.poll = QTimer(self, interval=30)
        self.poll.timeout.connect(self._poll)
        self.state = 'disabled'
        self.attempt = 0
        self.port = self.baud = self.frame = self.identity = None
        self.lookup = self.job = None
        owner.chk_auto_reconnect.toggled.connect(self.toggle)

    @property
    def active(self):
        return self.state in ('releasing', 'waiting', 'searching', 'reconnecting', 'cancelling', 'close_failed')

    @property
    def locked(self):
        return self.state in ('cancelling', 'close_failed')

    def snapshot(self):
        # USB identifiers stay in memory. A runtime record only describes the reservation.
        return dict(enabled=self.owner.chk_auto_reconnect.isChecked(), state=self.state,
                    active=self.active, port=self.port, baud=self.baud, attempt=self.attempt,
                    candidate=self.job.port if self.job else None)

    def _show(self, state, note=''):
        self.state = state
        win = self.owner
        win.reconnect_note.setText(note)
        win.reconnect_note.setVisible(bool(note))
        win.open_btn.setText('等待释放' if self.locked else '取消重连' if self.active
                             else '关闭' if win._sender is not None else '打开')
        win._set_serial_controls_locked(win._flash_busy)
        win._publish_serial_state()

    def toggle(self, checked):
        if checked and self.owner._sender is not None:
            self.connected()
        else:
            self.cancel()

    def connected(self, recovered=False):
        win = self.owner
        self.attempt = 0
        if not win.chk_auto_reconnect.isChecked():
            return
        self.port, self.baud = win._connected_port, win._connected_baud
        self.frame = dict(win._connected_framing)
        if recovered:
            self._show('armed', '已确认 USB 设备')
            return
        self.identity = None
        self._show('identifying', '正在确认 USB 设备…')
        self._enumerate()

    def _enumerate(self):
        # Replacing the future invalidates a stale lookup without waiting on an OS scan.
        result = self.lookup = Future()

        def scan():
            try:
                result.set_result(board_profiles.enumerate_ports())
            except Exception as exc:
                result.set_exception(exc)

        threading.Thread(target=scan, daemon=True).start()
        self.poll.start()

    def cancel(self, *, quitting=False):
        self.timer.stop()
        self.lookup = self.identity = None
        if self.active:
            self.owner.dual_serial_page.main_stopped()
            if not quitting and self.state != 'close_failed':
                self.owner.statusBar().showMessage('已取消重连，等待驱动释放' if self.job else '已取消重连')
        if self.job:
            self.job.cancel()
            if quitting:
                self.poll.stop()
            if self.state != 'close_failed':
                self._show('cancelling', '正在释放重连端口…')
            return
        self.poll.stop()
        self.port = self.baud = self.frame = None
        self.attempt = 0
        self._show('idle' if self.owner.chk_auto_reconnect.isChecked() else 'disabled')

    def lost(self):
        win = self.owner
        if (self.state != 'armed' or not self.identity or win._bridge_shutdown or
                win._flash_busy or win._automation_active() or win._workspace_switching):
            if self.state != 'unavailable':
                self.cancel()
            return
        self._show('releasing', '等待旧串口释放…')

    def released(self, error):
        if self.state == 'releasing':
            if error:
                self._unavailable('驱动释放失败')
            else:
                self._wait('连接已断开')

    def _wait(self, message):
        delay = self.DELAYS[min(self.attempt, len(self.DELAYS) - 1)]
        self.timer.start(delay * 1000)
        self._show('waiting', f'{message}，{delay} 秒后重试')
        self.owner.statusBar().showMessage(f'{self.port} 等待重连 · {message}，{delay} 秒后重试')

    def _unavailable(self, reason):
        self.identity = None
        if self.active:
            self.owner.dual_serial_page.main_stopped()
        message = reason + ('，断线后需手动重连' if self.owner._sender else '，请手动连接')
        self._show('unavailable', message)
        if not self.owner._sender:
            self.owner.statusBar().showMessage(message)

    def _search(self):
        if self.state != 'waiting':
            return
        self.attempt += 1
        self._show('searching', f'第 {self.attempt} 次查找设备…')
        self._enumerate()

    def _blocked(self, port):
        win = self.owner
        if (win._bridge_shutdown or win._workspace_switching or win._flash_busy or win._sender is not None
                or win._serial_closing is not None or not win._serial_released.is_set()
                or win.modbus_page.owns_serial or win.esp_page.active or win._automation_active()):
            return True
        return any(same_serial_port(row['port'], port)
                   and not (row['pid'] == os.getpid() and row['owner'] == 'main')
                   for row in win._serial_owners(all_windows=True))

    def _poll(self):
        if self.job:
            self._poll_open()
            return
        if not self.lookup or not self.lookup.done():
            return
        self.poll.stop()
        lookup, self.lookup = self.lookup, None
        if lookup.exception() is not None:
            if self.state == 'identifying':
                self._unavailable('无法枚举 USB 设备')
            else:
                self._wait('无法枚举 USB 设备')
            return
        try:
            if self.state == 'identifying':
                self.identity = identify(self.port, lookup.result())
                self._show('armed', '已确认 USB 设备')
                return
            candidate = find_port(self.identity, lookup.result())
        except IdentityError as exc:
            self._unavailable(str(exc))
            return
        if not candidate:
            self._wait('未找到原设备')
        elif self._blocked(candidate):
            self._wait('设备正在使用')
        else:
            self.job = ReopenAttempt(self.owner._open_port_fn, candidate, self.baud, self.frame, self.identity)
            self._show('reconnecting', f'正在重连 {candidate}…')
            self.poll.start()

    def _poll_open(self):
        job = self.job
        if self.state == 'reconnecting' and job.ready.is_set():
            if self._blocked(job.port):
                job.cancel()
            else:
                self.poll.stop()
                self.job = None
                self.owner._start_serial(job.take(), job.port, self.baud, self.frame, recovered=True)
                return
        if not job.finished.is_set():
            return
        self.poll.stop()
        if job.close_failed:
            self.owner.dual_serial_page.main_stopped()
            self._show('close_failed', '重连端口释放失败，请退出后重试')
            return
        self.job = None
        if self.state == 'cancelling':
            self.cancel()
        elif job.unsafe:
            self._unavailable(job.unsafe)
        else:
            self._wait('暂时无法打开设备')
