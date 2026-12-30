"""批19：read --follow 跟随 / 会话标记 SESSION / snapshot 导出"""

import json
import time
from datetime import datetime

from aibox.cli.__main__ import main as cli_main
from aibox.core.log_query import follow_new_lines
from aibox.core.log_writer import append_line


def _mk(log_dir, text, offset_s=0):
    append_line(log_dir, "RX", text,
                now=datetime.now() + __import__("datetime").timedelta(seconds=offset_s))


# ---- follow ----

def test_follow_returns_existing_then_only_new(tmp_path):
    """首次调用返回现有全部行，追加后再次调用只返回新增"""
    _mk(tmp_path, "a1")
    _mk(tmp_path, "a2")
    state = {}
    first = follow_new_lines(tmp_path, state)
    assert len(first) == 2 and "a2" in first[-1]
    _mk(tmp_path, "a3")
    second = follow_new_lines(tmp_path, state)
    assert len(second) == 1 and "a3" in second[0]


def test_follow_switches_to_rotated_file(tmp_path):
    """轮转出新文件（_002）后跟随自动切换且不重复读旧文件"""
    _mk(tmp_path, "old")
    state = {}
    follow_new_lines(tmp_path, state)
    # 模拟轮转：写 _002 文件（append_line 不会轮转，手动构造）
    f = tmp_path / ("serial_%s_002.log" % datetime.now().strftime("%Y%m%d"))
    f.write_text("[%s] [RX] new-in-002\n" % datetime.now().strftime("%H:%M:%S.%f")[:-3],
                 encoding="utf-8")
    got = follow_new_lines(tmp_path, state)
    assert len(got) == 1 and "new-in-002" in got[0]


def test_follow_no_new_data_returns_empty(tmp_path):
    """无新数据返回空列表（CLI 据此不打印）"""
    _mk(tmp_path, "a1")
    state = {}
    follow_new_lines(tmp_path, state)
    assert follow_new_lines(tmp_path, state) == []


# ---- session 标记 ----

def test_session_markers_on_open_and_close(qtbot, tmp_path):
    """打开串口落 SESSION START，关闭落 END（read 可见）"""
    from tests.test_main_window import FastFakeSerial
    from aibox.core.config import ConfigStore
    from aibox.core.log_writer import LogWriter
    from aibox.ui.main_window import MainWindow

    fake = FastFakeSerial()
    writer = LogWriter(tmp_path)
    win = MainWindow(open_port_fn=lambda p, b, **kw: fake,
                     writer=writer, cfg=ConfigStore(tmp_path / "config.json"))
    qtbot.addWidget(win)
    win.show()
    win.handle_open()
    win.handle_close()
    win.shutdown()
    writer.close()

    code = cli_main(["read", "--json", "--log-dir", str(tmp_path)])
    assert code == 0
    import io, contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        cli_main(["read", "--json", "--log-dir", str(tmp_path)])
    arr = json.loads(buf.getvalue())
    dirs = [a["dir"] for a in arr]
    assert "SESSION" in dirs
    texts = [a["text"] for a in arr if a["dir"] == "SESSION"]
    assert any("START" in t for t in texts)
    assert any("END" in t for t in texts)


# ---- snapshot ----

def test_snapshot_exports_recent_lines(tmp_path):
    """snapshot --last 1h --out 导出最近数据到文件"""
    _mk(tmp_path, "recent-data")
    out = tmp_path / "ctx.txt"
    code = cli_main(["snapshot", "--last", "1h", "--out", str(out),
                     "--log-dir", str(tmp_path)])
    assert code == 0
    assert "recent-data" in out.read_text(encoding="utf-8")


def test_snapshot_old_lines_excluded(tmp_path):
    """snapshot --last 30s 滤掉 1 分钟前的旧行"""
    _mk(tmp_path, "old-line", offset_s=-60)
    out = tmp_path / "ctx.txt"
    cli_main(["snapshot", "--last", "30s", "--out", str(out), "--log-dir", str(tmp_path)])
    assert "old-line" not in out.read_text(encoding="utf-8")


def test_snapshot_stdout_without_out(tmp_path, capsys):
    """不指定 --out 时打印到 stdout"""
    _mk(tmp_path, "snap-me")
    code = cli_main(["snapshot", "--last", "1h", "--log-dir", str(tmp_path)])
    assert code == 0
    assert "snap-me" in capsys.readouterr().out


def test_snapshot_invalid_duration(tmp_path):
    """非法时长（99x）→ 非 0"""
    assert cli_main(["snapshot", "--last", "99x", "--log-dir", str(tmp_path)]) != 0
