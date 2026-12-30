"""发送逻辑测试 —— T2-1 验证标准"""
import time
from datetime import datetime

from aibox.core.log_writer import LogWriter
from aibox.core.sender import Sender
from tests.test_main_window import FastFakeSerial


def test_send_text_utf8():
    """发送 hello（UTF-8）→ 端口收到 b'hello'（T2-1，AC-003）"""
    fake = FastFakeSerial()
    s = Sender(fake)
    n = s.send_text("hello", encoding="utf-8")
    assert fake.written == [b"hello"]
    assert n == 5


def test_send_empty_makes_no_write():
    """发送空字符串 → 端口零写入（T2-1，AC-011）"""
    fake = FastFakeSerial()
    s = Sender(fake)
    assert s.send_text("") == 0
    assert s.send_text("   ") == 0  # 纯空白同样不发
    assert fake.written == []


def test_send_hex_mode():
    """Hex 模式 '0xAA 0xBB' → 端口收到 b'\\xaa\\xbb'（T2-1，AC-012）"""
    fake = FastFakeSerial()
    s = Sender(fake)
    n = s.send_hex("0xAA 0xBB")
    assert fake.written == [b"\xaa\xbb"]
    assert n == 2


def test_send_hex_invalid_raises():
    """非法 Hex 输入 → 抛出含具体内容的错误，不写端口"""
    fake = FastFakeSerial()
    s = Sender(fake)
    try:
        s.send_hex("zz xx")
        assert False, "应抛出异常"
    except ValueError as exc:
        assert "zz" in str(exc)
    assert fake.written == []


def test_sent_data_logged_as_tx(tmp_path):
    """发送 ping → 文件出现 [TX] ping 行，与 [RX] 可区分（T2-1，AC-017）"""
    fake = FastFakeSerial()
    writer = LogWriter(tmp_path)
    s = Sender(fake, writer=writer)
    s.send_text("ping")
    writer.close()
    log_file = tmp_path / ("serial_%s.log" % datetime.now().strftime("%Y%m%d"))
    content = log_file.read_text(encoding="utf-8")
    assert "[TX] ping" in content
    assert "[RX]" not in content


def test_send_without_port_or_writer():
    """未连接时发送 → 抛出明确错误（防止误用）"""
    s = Sender(None)
    try:
        s.send_text("x")
        assert False, "应抛出异常"
    except RuntimeError as exc:
        assert "未连接" in str(exc)
