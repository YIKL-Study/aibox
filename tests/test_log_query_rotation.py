"""轮转文件读取测试：AI read 必须读到轮转后的全部数据（批5）"""
from aibox.core.log_query import query_lines
from aibox.core.log_writer import LogWriter
from datetime import datetime

TODAY = datetime.now().strftime("%Y%m%d")


def test_query_reads_rotated_files(tmp_path):
    """轮转后（_002）的数据仍可被 read 读取，不漏行"""
    w = LogWriter(tmp_path, max_file_bytes=512)
    for i in range(100):
        w.push("RX", "line-%d-%s" % (i, "x" * 80))
    w.close()
    files = list(tmp_path.glob("serial_*.log"))
    assert len(files) >= 2  # 确认发生了轮转
    lines = query_lines(tmp_path, date=TODAY)
    # 总行数 = 100（全部落盘，不因轮转漏读）
    assert len(lines) == 100


def test_query_order_across_rotated_files(tmp_path):
    """跨轮转文件的行顺序保持时间序（旧→新）"""
    w = LogWriter(tmp_path, max_file_bytes=400)
    for i in range(60):
        w.push("RX", "marker-%03d-%s" % (i, "y" * 50))
    w.close()
    lines = query_lines(tmp_path, date=TODAY)
    markers = [l.split("marker-")[1][:3] for l in lines if "marker-" in l]
    assert markers == ["%03d" % i for i in range(60)]
