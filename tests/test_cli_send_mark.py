"""批17：CLI send（AI 发命令闭环）与 CLI mark（日志事件锚点）

send：独立进程打开串口发数据（文本/HEX），可选 --expect 等待回应命中，
全程 [TX]/[RX] 落盘；串口被占用报错非 0 退出。
mark：往当天日志插 [MARK] 锚点行，read 可读出，stats 不计入。
"""

import json

import pytest
import serial as pyserial

from aibox.cli.__main__ import main as cli_main
from aibox.core.log_query import query_lines
from aibox.core.log_writer import LogWriter


@pytest.fixture(autouse=True)
def _isolate_bridge(tmp_path, monkeypatch):
    """批22：CLI send 会探测运行中的 GUI 命令桥；测试把 APPDATA 指到空目录，
    保证直连路径不被本机正在运行的 GUI 实例劫持"""
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))


class FakePort:
    """fake 串口：记录写入，read 返回预设回应"""

    def __init__(self, reply=b""):
        self.written = []
        self._reply = reply
        self._read_done = False

    def write(self, data):
        self.written.append(bytes(data))
        return len(data)

    def read(self, size=1):
        if self._read_done or not self._reply:
            return b""
        self._read_done = True
        return self._reply

    def close(self):
        pass


@pytest.fixture
def fake_port(monkeypatch):
    """把 CLI 里的 serial.Serial 替换为 FakePort 工厂"""
    holder = {}

    def factory(port=None, baud=115200, **kw):
        p = holder.get("port_cls_reply", b"")
        if isinstance(p, Exception):
            raise p
        fp = FakePort(p)
        holder["inst"] = fp
        return fp

    monkeypatch.setattr(pyserial, "Serial", factory)
    return holder


# ---- CLI send ----

def test_send_text_writes_and_logs(tmp_path, fake_port, capsys):
    """文本发送：写出 UTF-8 字节，[TX] 落盘，JSON 输出"""
    code = cli_main(["send", "--port", "COM9", "--text", "AT+GMR",
                     "--log-dir", str(tmp_path)])
    assert code == 0
    assert fake_port["inst"].written == [b"AT+GMR"]
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True and data["sent_bytes"] == 6
    lines = query_lines(tmp_path, direction="TX")
    assert any("AT+GMR" in l for l in lines)


def test_send_hex_parses_bytes(tmp_path, fake_port, capsys):
    """HEX 发送：0xAA 与 AA 两种写法均按字节写出"""
    cli_main(["send", "--port", "COM9", "--hex", "01 0xAA", "--log-dir", str(tmp_path)])
    assert fake_port["inst"].written == [b"\x01\xaa"]


def test_send_invalid_hex_fails(tmp_path, fake_port, capsys):
    """非法 HEX → stderr + 非 0 退出码，不打开串口"""
    code = cli_main(["send", "--port", "COM9", "--hex", "zz", "--log-dir", str(tmp_path)])
    assert code != 0
    assert "inst" not in fake_port  # 串口根本没打开


def test_send_text_and_hex_mutex(tmp_path, fake_port):
    """--text 与 --hex 同时给 → argparse 参数错误（SystemExit 2）"""
    with pytest.raises(SystemExit) as ei:
        cli_main(["send", "--port", "COM9", "--text", "a", "--hex", "01"])
    assert ei.value.code != 0


def test_send_expect_hit(tmp_path, fake_port, capsys):
    """--expect 回应含目标串 → JSON expected_found=True，回应落 [RX]"""
    fake_port["port_cls_reply"] = b"OK\r\n"
    code = cli_main(["send", "--port", "COM9", "--text", "AT",
                     "--expect", "OK", "--timeout", "2",
                     "--log-dir", str(tmp_path)])
    assert code == 0
    data = json.loads(capsys.readouterr().out)
    assert data["expected_found"] is True
    rx = query_lines(tmp_path, direction="RX")
    assert any("OK" in l for l in rx)


def test_send_expect_timeout(tmp_path, fake_port, capsys):
    """--expect 超时未命中 → 非 0 退出码（AI 据此判断失败）"""
    fake_port["port_cls_reply"] = b""
    code = cli_main(["send", "--port", "COM9", "--text", "AT",
                     "--expect", "OK", "--timeout", "0.3",
                     "--log-dir", str(tmp_path)])
    assert code != 0


def test_send_port_busy_fails(tmp_path, fake_port, capsys):
    """串口被占用（Serial 抛异常）→ stderr 明确提示 + 非 0"""
    fake_port["port_cls_reply"] = pyserial.SerialException("PermissionError: COM9 busy")
    code = cli_main(["send", "--port", "COM9", "--text", "AT",
                     "--log-dir", str(tmp_path)])
    assert code != 0
    assert "COM9" in capsys.readouterr().err


# ---- CLI mark ----

def test_mark_appends_marker_line(tmp_path):
    """mark 往当天日志插 [MARK] 行，read 能读出"""
    code = cli_main(["mark", "--text", "开始压力测试", "--log-dir", str(tmp_path)])
    assert code == 0
    lines = query_lines(tmp_path)
    assert any("[MARK] 开始压力测试" in l for l in lines)


def test_mark_empty_text_fails(tmp_path):
    """空文本 → 非 0 退出码"""
    assert cli_main(["mark", "--text", "  ", "--log-dir", str(tmp_path)]) != 0
    assert cli_main(["mark", "--log-dir", str(tmp_path)]) != 0


def test_mark_not_counted_in_stats(tmp_path, capsys):
    """MARK 行不计入 stats 行数/方向统计（方向过滤也不含 MARK）"""
    w = LogWriter(tmp_path)
    w.push("RX", "hello")
    w.close()
    cli_main(["mark", "--text", "锚点", "--log-dir", str(tmp_path)])
    from aibox.core.stats import compute_stats
    s = compute_stats(query_lines(tmp_path))
    assert s["lines"] == 1 and s["rx_lines"] == 1  # MARK 行不计


def test_mark_direction_filter_excludes(tmp_path):
    """read --dir RX / TX 均不含 MARK 行"""
    cli_main(["mark", "--text", "锚点", "--log-dir", str(tmp_path)])
    assert query_lines(tmp_path, direction="RX") == []
    assert query_lines(tmp_path, direction="TX") == []
