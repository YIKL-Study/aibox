"""批12 功能③：发送自动附加校验（CRC16-Modbus / 累加和8 / XOR8）

覆盖：纯算法已知向量、append_checksum 字节追加、非法算法报错、
Sender.send_bytes 通道、UI 发送链路（文本/HEX 两路）与校验选择持久化。
"""

import pytest

from aibox.core.checksum import (
    append_checksum,
    crc16_modbus,
    sum8,
    xor8,
)
from aibox.core.config import ConfigStore
from aibox.core.log_writer import LogWriter
from aibox.core.sender import Sender
from tests.test_main_window import FastFakeSerial


def _build(qtbot, tmp_path):
    """构造注入 fake 串口/写入器/配置的主窗口并打开串口"""
    fake = FastFakeSerial()
    writer = LogWriter(tmp_path)
    cfg = ConfigStore(tmp_path / "config.json")
    from aibox.ui.main_window import MainWindow

    win = MainWindow(
        open_port_fn=lambda p, b, **kw: fake, writer=writer, cfg=cfg
    )
    qtbot.addWidget(win)
    win.show()
    win.handle_open()
    return win, fake, writer, cfg


# ---- 纯算法已知向量 ----

def test_crc16_modbus_known_vector():
    """CRC16-Modbus 标准校验向量：b"123456789" → 0x4B37"""
    assert crc16_modbus(b"123456789") == 0x4B37


def test_crc16_modbus_empty():
    """空输入 CRC 初值 0xFFFF"""
    assert crc16_modbus(b"") == 0xFFFF


def test_sum8_vector():
    """累加和8：b"abc" = 97+98+99=294 → 截断 0x26"""
    assert sum8(b"abc") == 0x26


def test_xor8_vector():
    """XOR8：0x61^0x62^0x63 = 0x60"""
    assert xor8(b"abc") == 0x60


# ---- append_checksum ----

def test_append_crc16_little_endian():
    """CRC16-Modbus 附加低字节在前（小端）：37 4B"""
    out = append_checksum(b"123456789", "CRC16-Modbus")
    assert out == b"123456789" + bytes([0x37, 0x4B])


def test_append_sum8_single_byte():
    """累加和8 附加 1 字节"""
    assert append_checksum(b"abc", "累加和8") == b"abc\x26"


def test_append_xor8_single_byte():
    """XOR8 附加 1 字节"""
    assert append_checksum(b"abc", "XOR8") == b"abc\x60"


def test_append_unknown_algo_raises():
    """未知算法名 → ValueError，原数据不受影响"""
    with pytest.raises(ValueError):
        append_checksum(b"xx", "MD5")


def test_append_none_returns_original():
    """选择"无"（None/空串）→ 原样返回不附加"""
    assert append_checksum(b"data", None) == b"data"
    assert append_checksum(b"data", "无") == b"data"


# ---- Sender 字节通道 ----

def test_sender_send_bytes_writes_and_logs():
    """send_bytes：字节直写端口并按 [TX] 落盘"""
    class FakePort:
        def __init__(self):
            self.written = []

        def write(self, data):
            self.written.append(bytes(data))
            return len(data)

    class FakeWriter:
        def __init__(self):
            self.pushed = []

        def push(self, direction, text):
            self.pushed.append((direction, text))

    port, writer = FakePort(), FakeWriter()
    n = Sender(port, writer).send_bytes(b"\x01\x02", log="01 02")
    assert n == 2 and port.written == [b"\x01\x02"]
    assert writer.pushed == [("TX", "01 02")]


def test_sender_send_bytes_no_port_raises():
    """未连接时 send_bytes 明确报错"""
    with pytest.raises(RuntimeError):
        Sender(None).send_bytes(b"x")


# ---- UI 发送链路集成 ----

def test_ui_text_send_appends_crc16(qtbot, tmp_path):
    """文本发送选择 CRC16-Modbus → 实际写出字节尾部带小端 CRC"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.send_mode_box.setCurrentText("文本")
    win.crlf_box.setCurrentText("不加")
    win.checksum_box.setCurrentText("CRC16-Modbus")
    win.send_input.setPlainText("123456789")
    win.handle_send()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    assert fake.written[-1] == b"123456789\x37\x4B"
    win.shutdown()
    writer.close()


def test_ui_hex_send_appends_sum8(qtbot, tmp_path):
    """HEX 发送选择累加和8 → 写出字节尾部带 1 字节校验"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.send_mode_box.setCurrentText("HEX")
    win.crlf_box.setCurrentText("不加")
    win.checksum_box.setCurrentText("累加和8")
    win.send_input.setPlainText("01 02 03")
    win.handle_send()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    # 01+02+03 = 0x06
    assert fake.written[-1] == b"\x01\x02\x03\x06"
    win.shutdown()
    writer.close()


def test_ui_send_no_checksum_by_default(qtbot, tmp_path):
    """默认"无" → 发送内容与输入完全一致（回归保护）"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.send_mode_box.setCurrentText("文本")
    win.crlf_box.setCurrentText("不加")
    win.send_input.setPlainText("hello")
    win.handle_send()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    assert fake.written[-1] == b"hello"
    win.shutdown()
    writer.close()


def test_checksum_selection_persisted(qtbot, tmp_path):
    """校验选择随配置持久化，重启后恢复"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.checksum_box.setCurrentText("XOR8")
    win._save_settings()
    win.shutdown()
    writer.close()

    win2, fake2, writer2, cfg2 = _build(qtbot, tmp_path)
    assert win2.checksum_box.currentText() == "XOR8"
    win2.shutdown()
    writer2.close()
