"""CLI read 子命令端到端测试 —— T3-1（AC-004/013/017）"""
from aibox.cli.__main__ import main
from aibox.core.log_writer import LogWriter


def _seed(tmp_path):
    """投放含 Error 与正常行、TX 与 RX 行的日志"""
    w = LogWriter(tmp_path)
    for direction, text in [
        ("RX", "Error: timeout"),
        ("RX", "init ok"),
        ("TX", "ping"),
    ]:
        w.push(direction, text)
    w.close()


def test_cli_read_tail(tmp_path, capsys):
    """read --tail 10 → 输出最近行，退出码 0（T3-1，AC-004）"""
    _seed(tmp_path)
    code = main(["read", "--log-dir", str(tmp_path), "--tail", "10"])
    out = capsys.readouterr().out
    assert code == 0
    assert "init ok" in out


def test_cli_read_grep(tmp_path, capsys):
    """read --grep Error → 只输出含 Error 行（T3-1，AC-004）"""
    _seed(tmp_path)
    code = main(["read", "--log-dir", str(tmp_path), "--grep", "Error"])
    out = capsys.readouterr().out
    assert code == 0
    assert "Error: timeout" in out
    assert "init ok" not in out


def test_cli_read_dir_tx(tmp_path, capsys):
    """read --dir TX → 只输出发送行（T3-1，AC-017）"""
    _seed(tmp_path)
    code = main(["read", "--log-dir", str(tmp_path), "--dir", "TX"])
    out = capsys.readouterr().out
    assert code == 0
    assert "[TX] ping" in out
    assert "[RX]" not in out
