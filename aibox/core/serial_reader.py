"""串口读取线程：后台持续从 COM 口收取数据并转发。

职责（技术方案 §4.1）：
- open_port：打开串口，失败抛出含端口号的 SerialException（AC-007）
- 读循环：收到数据 → 交给 on_data 回调（UI）并同步投递给 LogWriter（AC-014）
- 断线：读取异常 → 触发 on_disconnect 回调、线程自行退出，进程不崩（AC-008）
"""
import threading
import time

import serial


class SerialReader:
    """串口后台读取线程（串口对象可注入，便于 mock 测试）"""

    def __init__(self, port_obj, on_data=None, on_disconnect=None, writer=None,
                 chunk_size=4096):
        self._port = port_obj
        self._on_data = on_data
        self._on_disconnect = on_disconnect
        self._writer = writer
        self._chunk_size = chunk_size
        self._running = False
        self._paused = False  # 批9：串口Boot烧录期间暂停读取，让出应答字节
        self._thread = None

    @staticmethod
    def open_port(port, baud, timeout=0.05, databits=8, stopbits=1, parity="N", write_timeout=2.0):
        """打开串口；端口不存在/被占用时抛出含端口号的 SerialException（AC-007）

        参数扩展（sscom ⑫）：数据位/停止位/校验位透传到 serial.Serial。
        """
        import serial as _serial
        import os
        from aibox.core.runtime_info import serial_port_in_use
        if str(port).strip().casefold() == '@sim':
            raise _serial.SerialException('@sim 仅限虚拟串口场景，不能作为真实端口打开')
        if serial_port_in_use(port):
            raise _serial.SerialException('串口被其他工具箱实例占用：%s' % port)
        parity_map = {"N": "N", "None": "N", "E": "E", "Even": "E", "O": "O", "Odd": "O"}
        stop_map = {"1": 1, "1.5": 1.5, "2": 2}
        try:
            return _serial.Serial(
                port, baud, timeout=timeout, write_timeout=write_timeout,
                bytesize=int(databits),
                stopbits=stop_map.get(str(stopbits), 1),
                parity=parity_map.get(str(parity), "N"),
                **({'exclusive': True} if os.name != 'nt' else {}),
            )
        except serial.SerialException as exc:
            raise serial.SerialException("无法打开端口 %s: %s" % (port, exc))

    def start(self):
        """启动读取线程"""
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def request_stop(self):
        """Stop delivery immediately without entering a potentially blocked serial driver."""
        self._running = False

    def stop(self, raise_on_close=False):
        """停止读取：关闭端口并等待线程退出"""
        self._running = False
        error = None
        try:
            self._port.close()
        except Exception as exc:
            error = exc
        if self._thread is not None:
            self._thread.join(timeout=2)
        if error is not None and raise_on_close:
            raise error

    def is_alive(self):
        """读取线程是否仍在运行"""
        return self._thread is not None and self._thread.is_alive()

    def pause(self):
        """暂停读取（批9）：烧录协议独占端口期间不再 read，应答字节留在 OS 缓冲"""
        self._paused = True

    def resume(self):
        """恢复读取（批9）：烧录完成后继续接收数据"""
        self._paused = False

    # ---- 内部实现 ----

    def _run(self):
        """读取主循环：收数据转发，异常视为断线"""
        try:
            while self._running:
                if self._paused:  # 批9：烧录期间让出端口，稍候再读
                    time.sleep(0.01)
                    continue
                # pyserial.read(n) waits for n bytes or the full timeout. Wait
                # only for the first byte on an idle port, then drain bytes
                # already available; never wait to fill a 4096-byte packet.
                waiting = getattr(self._port, "in_waiting", None)
                size = (self._chunk_size if waiting is None
                        else min(self._chunk_size, waiting or 1))
                data = self._port.read(size)
                if not self._running:
                    break
                if not data:
                    continue
                if len(data) < self._chunk_size:
                    waiting = getattr(self._port, "in_waiting", 0)
                    if waiting:
                        data += self._port.read(min(waiting, self._chunk_size - len(data)))
                if not self._running:
                    break
                if self._writer is not None:
                    self._writer.push("RX", data)
                if self._on_data is not None:
                    self._on_data(data)
        except Exception:
            # 端口被拔出/读取失败 → 断线通知（AC-008）
            if self._running and self._on_disconnect is not None:
                self._on_disconnect()
