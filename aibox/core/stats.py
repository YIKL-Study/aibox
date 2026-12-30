"""日志统计引擎（批14 功能A）：AI 一条命令掌握日志全貌。

从日志行（[HH:MM:SS.mmm] [RX/TX] text 格式）计算：
- 行数与方向分布（lines / rx_lines / tx_lines）
- 吞吐量（rx_bytes / tx_bytes，按负载 UTF-8 字节数；duration_s 首尾时间差；rx_rate / tx_rate 字节每秒）
- 关键词频率（keywords，不区分大小写，默认错误词表可覆盖）
- 错误行统计（error_lines / error_samples，样本最多 3 条）
"""

import re
from datetime import datetime

# 默认关键词表：常见错误词（不区分大小写匹配）
DEFAULT_KEYWORDS = ("error", "fail", "fatal", "assert", "timeout", "panic", "overflow")

# 日志行格式：[HH:MM:SS.mmm] [RX] text
_LINE_RE = re.compile(r"^\[(\d{2}:\d{2}:\d{2}\.\d{3})\] \[(RX|TX)\] (.*)$")

# 错误样本最多保留条数
_MAX_SAMPLES = 3


def compute_stats(lines, keywords=None):
    """统计日志行列表，返回统计 dict（可直接 json.dumps）。

    参数：
    - lines: 日志行列表（log_query.query_lines 的返回）
    - keywords: 自定义关键词列表（None=默认错误词表）
    """
    kws = [k.lower() for k in (keywords or DEFAULT_KEYWORDS)]
    kw_count = {k: 0 for k in kws}
    total = rx_lines = tx_lines = rx_bytes = tx_bytes = error_lines = 0
    first_ts = last_ts = None
    error_samples = []

    for line in lines:
        m = _LINE_RE.match(line)
        if not m:
            continue  # 空行/无方向标记行不计入
        total += 1
        ts_s, direction, text = m.groups()
        ts = datetime.strptime(ts_s, "%H:%M:%S.%f")
        if first_ts is None:
            first_ts = ts
        last_ts = ts
        payload = text.encode("utf-8")
        if direction == "RX":
            rx_lines += 1
            rx_bytes += len(payload)
        else:
            tx_lines += 1
            tx_bytes += len(payload)
        low = text.lower()
        hit_word = None
        for k in kws:
            if k in low:
                kw_count[k] += 1
                if hit_word is None:
                    hit_word = k  # 错误行按行去重：一行命中多词只计一次
        if hit_word is not None:
            if error_lines < _MAX_SAMPLES:
                error_samples.append(text)
            error_lines += 1

    # 时长与速率：无时间跨度时为 0（避免除零）
    duration = 0.0
    if first_ts is not None and last_ts is not None:
        duration = (last_ts - first_ts).total_seconds()
    return {
        "lines": total,
        "rx_lines": rx_lines,
        "tx_lines": tx_lines,
        "rx_bytes": rx_bytes,
        "tx_bytes": tx_bytes,
        "duration_s": round(duration, 3),
        "rx_rate": round(rx_bytes / duration, 1) if duration > 0 else 0,
        "tx_rate": round(tx_bytes / duration, 1) if duration > 0 else 0,
        "keywords": kw_count,
        "error_lines": error_lines,
        "error_samples": error_samples,
    }
