"""日志写入器测试 —— T1-1 验证标准"""
import re
from datetime import datetime

from aibox.core.log_writer import LogWriter


def test_line_format_rx(tmp_path):
    """投递 (RX, abc) → 文件出现含时间戳与 [RX] abc 的行（T1-1，AC-016/AC-017）"""
    w = LogWriter(tmp_path)
    w.push("RX", "abc")
    w.close()
    log_file = tmp_path / ("serial_%s.log" % datetime.now().strftime("%Y%m%d"))
    lines = log_file.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert re.match(r"^\[\d{2}:\d{2}:\d{2}\.\d{3}\] \[RX\] abc$", lines[0])


def test_undecodable_bytes_escaped(tmp_path):
    """投递字节 b"\\xff\\x00" → 写出 \\xff\\x00 转义，无异常（T1-1，AC-012）"""
    w = LogWriter(tmp_path)
    w.push("RX", b"\xff\x00")
    w.close()
    log_file = tmp_path / ("serial_%s.log" % datetime.now().strftime("%Y%m%d"))
    content = log_file.read_text(encoding="utf-8")
    assert "[RX] \\xff\\x00" in content


def test_ascii_bytes_kept_readable(tmp_path):
    """ASCII 字节直接可读显示（T1-1）"""
    w = LogWriter(tmp_path)
    w.push("RX", b"hello")
    w.close()
    log_file = tmp_path / ("serial_%s.log" % datetime.now().strftime("%Y%m%d"))
    assert "[RX] hello" in log_file.read_text(encoding="utf-8")


def test_1000_entries_all_written_in_order(tmp_path):
    """连续投递 1000 条 → 恰好 1000 行且顺序一致（T1-1，AC-014）"""
    w = LogWriter(tmp_path)
    for i in range(1000):
        w.push("RX", f"msg {i}")
    w.close()
    log_file = tmp_path / ("serial_%s.log" % datetime.now().strftime("%Y%m%d"))
    lines = log_file.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1000
    for i, line in enumerate(lines):
        assert line.endswith(f"msg {i}")


def test_date_rollover_switches_file(tmp_path):
    """时间戳跨天 → 写入切换到新日期文件，旧文件保留（T1-1，AC-005）"""
    times = iter([
        datetime(2026, 10, 15, 23, 59, 59),
        datetime(2026, 10, 16, 0, 0, 1),
    ])
    w = LogWriter(tmp_path, now_fn=lambda: next(times))
    w.push("RX", "day1")
    w.push("RX", "day2")
    w.close()
    day1 = (tmp_path / "serial_20261015.log").read_text(encoding="utf-8")
    day2 = (tmp_path / "serial_20261016.log").read_text(encoding="utf-8")
    assert "day1" in day1 and "day2" not in day1
    assert "day2" in day2 and "day1" not in day2


def test_close_drains_pending_queue(tmp_path):
    """关闭写入器 → 队列残留数据全部落盘后线程退出（T1-1）"""
    w = LogWriter(tmp_path)
    w.push("RX", "first")
    w.push("RX", "second")
    w.close()
    log_file = tmp_path / ("serial_%s.log" % datetime.now().strftime("%Y%m%d"))
    content = log_file.read_text(encoding="utf-8")
    assert "first" in content and "second" in content
    assert not w.is_alive()


def test_push_after_close_raises(tmp_path):
    """已关闭后继续投递 → 明确报错（防误用）"""
    w = LogWriter(tmp_path)
    w.close()
    try:
        w.push("RX", "late")
        assert False, "应抛出异常"
    except RuntimeError:
        pass
