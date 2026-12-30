"""串口读取线程测试 —— T1-2 验证标准（pyserial 以注入式 mock 替代）"""
import time

import pytest

from aibox.core.log_writer import LogWriter
from aibox.core.serial_reader import SerialReader


class FakeSerial:
    """模拟 pyserial.Serial 的最小实现：可编程数据与断线"""

    def __init__(self, chunks=None, fail_on_read=False):
        self._chunks = list(chunks or [])
        self.fail_on_read = fail_on_read
        self.is_open = True
        self.written = []

    def read(self, size=1):
        if self.fail_on_read:
            raise OSError("device disconnected")
        if self._chunks:
            time.sleep(0.01)
            return self._chunks.pop(0)
        time.sleep(0.01)
        return b""

    def write(self, data):
        self.written.append(bytes(data))
        return len(data)

    def close(self):
        self.is_open = False


def test_reads_bytes_from_port():
    """虚拟口写入 b'hello' → 回调收到相同字节（T1-2，AC-002）"""
    received = []
    fake = FakeSerial(chunks=[b"hello"])
    r = SerialReader(fake, on_data=received.append)
    r.start()
    deadline = time.time() + 2
    while not received and time.time() < deadline:
        time.sleep(0.01)
    r.stop()
    assert received[0] == b"hello"


def test_data_forwarded_to_writer(tmp_path):
    """读取线程收到数据 → 同步投递给写入器，文件出现该数据（T1-2，AC-014）"""
    fake = FakeSerial(chunks=[b"logged"])
    writer = LogWriter(tmp_path)
    r = SerialReader(fake, writer=writer)
    r.start()
    deadline = time.time() + 2
    log_file = tmp_path / ("serial_%s.log" % __import__("datetime").datetime.now().strftime("%Y%m%d"))
    while time.time() < deadline:
        if log_file.exists() and "[RX] logged" in log_file.read_text(encoding="utf-8"):
            break
        time.sleep(0.01)
    r.stop()
    writer.close()
    assert "[RX] logged" in log_file.read_text(encoding="utf-8")


def test_open_nonexistent_port_raises():
    """打开不存在端口 → 抛出含端口号的异常，可捕获重试（T1-2，AC-007）"""
    import serial

    with pytest.raises(serial.SerialException) as exc:
        SerialReader.open_port("COM_NO_SUCH_PORT", 115200)
    assert "COM_NO_SUCH_PORT" in str(exc.value)


def test_disconnect_emits_signal_and_thread_exits():
    """运行中断线 → 发出断连回调、线程自行退出、不崩（T1-2，AC-008）"""
    events = []
    fake = FakeSerial(fail_on_read=True)
    r = SerialReader(fake, on_disconnect=lambda: events.append("down"))
    r.start()
    deadline = time.time() + 2
    while not events and time.time() < deadline:
        time.sleep(0.01)
    r.stop()
    assert events == ["down"]
    assert not r.is_alive()


def test_stop_joins_thread():
    """stop 后线程退出（T1-2 生命周期）"""
    r = SerialReader(FakeSerial(), on_data=lambda d: None)
    r.start()
    r.stop()
    assert not r.is_alive()
