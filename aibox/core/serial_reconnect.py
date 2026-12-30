"""Find a known USB adapter and hand off a newly verified driver exactly once."""
import threading

from aibox.core import board_profiles
from aibox.core.runtime_info import same_serial_port
from aibox.core.serial_params import confirm_framing


class IdentityError(ValueError):
    """The USB identity is missing or ambiguous. A human must select the device."""


def find_port(identity, devices):
    matches = [d['port'] for d in devices if board_profiles.matches(identity, d)]
    if len(matches) > 1:
        raise IdentityError('多台设备的 USB 标识相同')
    return matches[0] if matches else None


def identify(port, devices):
    matches = [d for d in devices if same_serial_port(d['port'], port)]
    if len(matches) != 1:
        raise IdentityError('无法确认 USB 设备')
    identity = {key: matches[0].get(key) for key in ('vid', 'pid', 'serial')}
    if not all(isinstance(v, str) and v.strip() for v in identity.values()):
        raise IdentityError('缺少 USB 标识或序列号')
    find_port(identity, devices)
    return identity


class ReopenAttempt:
    """The worker owns the handle until the GUI accepts it. Cancellation needs no Qt event loop."""

    def __init__(self, opener, port, baud, frame, identity):
        self.port = port
        self.ready = threading.Event()
        self.finished = threading.Event()
        self._decided = threading.Event()
        self._accepted = False
        self._driver = None
        self.unsafe = ''
        self.close_failed = False
        threading.Thread(target=self._run, args=(opener, baud, frame, identity), daemon=True).start()

    def cancel(self):
        self._decided.set()
        self.ready.clear()

    def take(self):
        if self._decided.is_set() or not self.ready.is_set():
            raise RuntimeError('重连已取消或尚未完成')
        self._accepted = True
        self._decided.set()
        return self._driver

    def _verify(self, identity):
        actual = find_port(identity, board_profiles.enumerate_ports())
        if not same_serial_port(actual, self.port):
            raise IdentityError('打开期间 USB 设备发生变化')

    def _run(self, opener, baud, frame, identity):
        try:
            self._verify(identity)
            if self._decided.is_set():
                return
            self._driver = opener(self.port, baud, **dict(frame, stopbits=f"{frame['stopbits']:g}"))
            if self._decided.is_set():
                return
            confirm_framing(self._driver, frame)
            self._verify(identity)
            self.ready.set()
            self._decided.wait()
        except IdentityError as exc:
            self.unsafe = str(exc)
        except ValueError:
            self.unsafe = '驱动无法确认串口参数'
        except Exception:
            # Busy or disappearing devices are retried by the controller with backoff.
            pass
        finally:
            if self._driver is not None and not self._accepted:
                try:
                    self._driver.close()
                except Exception:
                    self.close_failed = True
            self.finished.set()
