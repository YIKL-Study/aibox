"""日志查询逻辑测试 —— T3-1 验证标准（AI 读取接口核心）"""
from datetime import datetime, timedelta

from aibox.core.log_writer import LogWriter
from aibox.core.log_query import query_lines


def _seed(tmp_path, lines):
    """用写入器投放若干 RX/TX 行并关闭，构造确定日志内容"""
    w = LogWriter(tmp_path)
    for direction, text in lines:
        w.push(direction, text)
    w.close()


def test_tail_returns_last_n_lines(tmp_path):
    """写 12 行 → tail=10 返回最近 10 行（T3-1，AC-004）"""
    _seed(tmp_path, [("RX", "line %d" % i) for i in range(12)])
    out = query_lines(tmp_path, tail=10)
    assert len(out) == 10
    assert "line 11" in out[-1]
    assert "line 2" in out[0]


def test_grep_filters_by_keyword(tmp_path):
    """grep=Error → 只返回含 Error 的行（T3-1，AC-004）"""
    _seed(tmp_path, [
        ("RX", "Error: timeout"),
        ("RX", "init ok"),
        ("RX", "HardFault Error"),
    ])
    out = query_lines(tmp_path, grep="Error")
    assert len(out) == 2
    assert all("Error" in l for l in out)


def test_direction_filter_tx_only(tmp_path):
    """dir=TX → 只返回发送行，与 RX 可区分（T3-1，AC-017）"""
    _seed(tmp_path, [
        ("RX", "hello from device"),
        ("TX", "ping"),
        ("RX", "pong"),
        ("TX", "set mode 1"),
    ])
    out = query_lines(tmp_path, direction="TX")
    assert len(out) == 2
    assert all("[TX]" in l for l in out)
    assert all("[RX]" not in l for l in out)


def test_date_reads_specific_day(tmp_path):
    """date=昨天 → 读昨日文件而非今日（T3-1，AC-005/004）"""
    yesterday = datetime.now() - timedelta(days=1)
    yfile = tmp_path / ("serial_%s.log" % yesterday.strftime("%Y%m%d"))
    yfile.write_text("[10:00:00.000] [RX] old log from yesterday\n", encoding="utf-8")
    out = query_lines(tmp_path, date=yesterday.strftime("%Y%m%d"))
    assert len(out) == 1
    assert "yesterday" in out[0]


def test_read_while_writing_is_safe(tmp_path):
    """写入器持续写时查询 → 正常返回快照，不异常不阻塞（T3-1，AC-013）"""
    import time

    w = LogWriter(tmp_path)
    for i in range(50):
        w.push("RX", "live %d" % i)
    # 不关闭写入器，轮询等待后台线程落盘（模拟边写边读）
    deadline = time.time() + 2
    out = []
    while time.time() < deadline:
        out = query_lines(tmp_path)
        if len(out) >= 50:
            break
        time.sleep(0.02)
    w.close()
    assert len(out) >= 50


def test_missing_log_file_returns_empty(tmp_path):
    """无日志文件 → 返回空列表而非报错（T3-1 边界）"""
    out = query_lines(tmp_path)
    assert out == []
