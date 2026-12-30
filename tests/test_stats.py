"""批14 功能A：aibox stats 统计命令

统计引擎 compute_stats：从日志行列表计算吞吐量（RX/TX 字节、时长、速率）、
关键词频率（不区分大小写）、错误行统计（含样本）；CLI stats 子命令输出 JSON。
"""

import json

from aibox.core.log_writer import LogWriter
from aibox.core.log_query import query_lines
from aibox.core.stats import compute_stats
from aibox.cli.__main__ import main as cli_main


# ---- 统计引擎（纯逻辑） ----

LINES = [
    "[10:00:00.000] [RX] hello world",
    "[10:00:01.000] [TX] AT+RST",
    "[10:00:02.000] [RX] ERROR: wifi fail",
    "[10:00:03.000] [RX] temp=25.5",
    "[10:00:04.000] [TX] OK",
    "[10:00:05.000] [RX] Fatal: heap low",
]


def test_stats_line_and_direction_count():
    """行数与 RX/TX 行数统计"""
    s = compute_stats(LINES)
    assert s["lines"] == 6
    assert s["rx_lines"] == 4
    assert s["tx_lines"] == 2


def test_stats_bytes_counted_by_payload():
    """吞吐量按方向行数据负载的 UTF-8 字节数统计（不含时间戳与方向标记）"""
    s = compute_stats(LINES)
    assert s["rx_bytes"] == len("hello world") + len("ERROR: wifi fail") \
        + len("temp=25.5") + len("Fatal: heap low")
    assert s["tx_bytes"] == len("AT+RST") + len("OK")


def test_stats_duration_and_rate():
    """时长取首尾时间戳差，速率 = 字节/时长"""
    s = compute_stats(LINES)
    assert abs(s["duration_s"] - 5.0) < 0.01
    assert s["rx_rate"] == s["rx_bytes"] / 5.0
    assert s["tx_rate"] == s["tx_bytes"] / 5.0


def test_stats_single_line_no_duration():
    """仅一行（无时间跨度）时时长 0、速率为 0 而非除零崩溃"""
    s = compute_stats(LINES[:1])
    assert s["duration_s"] == 0
    assert s["rx_rate"] == 0


def test_stats_keyword_frequency():
    """关键词频率不区分大小写，默认错误词表含 error/fail/fatal"""
    s = compute_stats(LINES)
    kws = s["keywords"]
    assert kws.get("error") == 1
    assert kws.get("fail") == 1
    assert kws.get("fatal") == 1


def test_stats_custom_keywords():
    """自定义关键词表覆盖默认表，如统计 temp 出现次数"""
    s = compute_stats(LINES, keywords=["temp", "wifi"])
    assert s["keywords"] == {"temp": 1, "wifi": 1}


def test_stats_error_lines_and_samples():
    """错误行数按默认错误词匹配，样本截取前 3 条"""
    s = compute_stats(LINES)
    assert s["error_lines"] == 2
    assert len(s["error_samples"]) == 2
    assert any("ERROR: wifi fail" in x for x in s["error_samples"])
    assert any("Fatal: heap low" in x for x in s["error_samples"])


def test_stats_skips_malformed_lines():
    """空行/无方向标记行被跳过不崩溃"""
    s = compute_stats(["", "not a log line", *LINES])
    assert s["lines"] == 6  # 只有带 [RX]/[TX] 标记的行计入


def test_stats_empty_input():
    """空输入 → 全零字段而非异常"""
    s = compute_stats([])
    assert s["lines"] == 0 and s["rx_bytes"] == 0 and s["error_lines"] == 0


# ---- CLI 集成（经 LogWriter 落盘 → query → stats JSON） ----

def test_cli_stats_json_output(tmp_path, capsys):
    """CLI stats 子命令：落盘数据 → JSON 统计输出到 stdout"""
    w = LogWriter(tmp_path)
    w.push("RX", "Error: over temp")
    w.push("TX", "AT")
    w.close()
    lines = query_lines(tmp_path)
    s = compute_stats(lines)
    assert json.dumps(s, ensure_ascii=False)  # 可序列化
    assert s["rx_lines"] == 1 and s["tx_lines"] == 1
    assert s["keywords"].get("error") == 1


def test_cli_stats_subcommand(tmp_path, monkeypatch, capsys):
    """CLI stats 子命令端到端：--log-dir 指定目录，stdout 为合法 JSON"""
    w = LogWriter(tmp_path)
    w.push("RX", "ERROR x")
    w.close()
    code = cli_main(["stats", "--log-dir", str(tmp_path)])
    assert code == 0
    out = capsys.readouterr().out
    data = json.loads(out)
    assert data["rx_lines"] == 1
    assert data["keywords"].get("error") == 1


def test_cli_stats_custom_keywords_arg(tmp_path, capsys):
    """CLI stats --keywords 自定义关键词生效"""
    w = LogWriter(tmp_path)
    w.push("RX", "warn: low battery")
    w.close()
    code = cli_main(["stats", "--log-dir", str(tmp_path), "--keywords", "warn,battery"])
    assert code == 0
    data = json.loads(capsys.readouterr().out)
    assert data["keywords"] == {"warn": 1, "battery": 1}
