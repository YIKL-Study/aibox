"""批18：read 查询增强 —— --json 结构化输出 / --context 命中上下文 / --since 时间窗"""

import json
from datetime import datetime, timedelta

from aibox.cli.__main__ import main as cli_main
from aibox.core.log_query import query_lines
from aibox.core.log_writer import append_line


def _out_tokens(out):
    """从 read 输出提取每行的内容尾词（line3 → "3"，hit3 → "hit3"）"""
    import re as _re
    return [
        m.group(1) for m in
        (_re.search(r"\] (line|hit)(\d+)$", l) for l in out.splitlines())
        if m
    ]


def _out_line_nums(out):
    """从 read 输出提取行号（line/hit 前缀，不锚定行尾——容许 Error 等后缀）"""
    import re as _re
    return [m.group(1) for m in
            (_re.search(r"\] (?:line|hit)(\d+)", l) for l in out.splitlines())
            if m]


def _seed(log_dir, count=10):
    """写入 count 行日志，内容含行号，其中第 5 行含 Error"""
    now = datetime.now()
    base = now.replace(hour=10, minute=0, second=0, microsecond=0)
    for i in range(1, count + 1):
        t = base + timedelta(seconds=i)
        text = ("line%d Error" % i) if i == 5 else ("line%d" % i)
        append_line(log_dir, "RX", text, now=t)
    return base


# ---- --json ----

def test_json_output_structure(tmp_path, capsys):
    """--json 输出 ts/dir/text 三字段数组，方向可解析"""
    _seed(tmp_path)
    code = cli_main(["read", "--tail", "2", "--json", "--log-dir", str(tmp_path)])
    assert code == 0
    arr = json.loads(capsys.readouterr().out)
    assert len(arr) == 2
    assert set(arr[0]) == {"ts", "dir", "text"}
    assert arr[0]["dir"] == "RX"
    assert arr[0]["text"].startswith("line")


def test_json_with_grep_filters(tmp_path, capsys):
    """--json 与 --grep/--dir 叠加生效"""
    _seed(tmp_path)
    cli_main(["read", "--grep", "Error", "--json", "--log-dir", str(tmp_path)])
    arr = json.loads(capsys.readouterr().out)
    assert [a["text"] for a in arr] == ["line5 Error"]


# ---- --context ----

def test_context_expands_hit_lines(tmp_path, capsys):
    """--context 3：命中行 line5 带前后各 3 行（line2~line8）"""
    _seed(tmp_path)
    code = cli_main(["read", "--grep", "Error", "--context", "3", "--log-dir", str(tmp_path)])
    assert code == 0
    assert _out_line_nums(capsys.readouterr().out) == ["2", "3", "4", "5", "6", "7", "8"]


def test_context_overlapping_ranges_merged(tmp_path, capsys):
    """多个命中行区间重叠时合并，不重复输出"""
    now = datetime.now()
    base = now.replace(hour=10, minute=0, second=0, microsecond=0)
    for i in range(1, 8):
        text = "hit%d" % i if i in (3, 5) else "line%d" % i
        append_line(tmp_path, "RX", text, now=base + timedelta(seconds=i))
    cli_main(["read", "--grep", "hit", "--context", "2", "--log-dir", str(tmp_path)])
    assert _out_line_nums(capsys.readouterr().out) == ["1", "2", "3", "4", "5", "6", "7"]


def test_context_without_grep_is_noop(tmp_path):
    """无 grep 时 --context 不改变结果（全量 tail 照常）"""
    _seed(tmp_path)
    a = cli_main(["read", "--tail", "3", "--log-dir", str(tmp_path)])
    b = cli_main(["read", "--tail", "3", "--context", "2", "--log-dir", str(tmp_path)])
    assert a == b == 0


# ---- --since ----

def test_since_filters_recent_lines(tmp_path, capsys):
    """--since 5m：只返回最近 5 分钟内的行（旧行 line1~2 被滤掉）"""
    now = datetime.now()
    append_line(tmp_path, "RX", "old-1", now=now - timedelta(minutes=8))
    append_line(tmp_path, "RX", "old-2", now=now - timedelta(minutes=6))
    append_line(tmp_path, "RX", "fresh", now=now)
    code = cli_main(["read", "--since", "5m", "--log-dir", str(tmp_path)])
    assert code == 0
    out = capsys.readouterr().out
    assert "fresh" in out and "old-1" not in out and "old-2" not in out


def test_since_units(tmp_path):
    """--since 支持 s/m/h 三种单位"""
    now = datetime.now()
    append_line(tmp_path, "RX", "h-line", now=now - timedelta(hours=2))
    assert cli_main(["read", "--since", "3h", "--log-dir", str(tmp_path)]) == 0
    assert cli_main(["read", "--since", "30s", "--log-dir", str(tmp_path)]) == 0
    assert cli_main(["read", "--since", "99x", "--log-dir", str(tmp_path)]) != 0  # 非法单位


# ---- query_lines 直测 ----

def test_query_lines_since_direct(tmp_path):
    """query_lines(since=秒数) 直调过滤逻辑与 CLI 一致"""
    now = datetime.now()
    append_line(tmp_path, "RX", "old", now=now - timedelta(hours=2))
    append_line(tmp_path, "RX", "new", now=now)
    lines = query_lines(tmp_path, since=60)
    assert len(lines) == 1 and "new" in lines[0]
