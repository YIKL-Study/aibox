"""Local hypotheses for a batch of complete frames. No device or network access."""
from collections import Counter
from dataclasses import dataclass
import math
from pathlib import Path
from statistics import median

from aibox.core.process_tools import cancelled
from aibox.core.protocol import (CHECKS, MAX_FRAME, Template, binary, calculate_check,
                                 integer, object_keys, read_text)
from aibox.core.protocol_recording import load_records

MAX_TEXT = 2 * 1024 ** 2
MAX_DATA = 256 * 1024
MAX_SAMPLES = 1024
MAX_COLUMNS = 256


@dataclass
class Samples:
    frames: list
    times: list
    warnings: list


def _plain(text):
    for index, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        stamp, sep, part = line.partition('|')
        try:
            time_s = float(stamp) if sep else None
            yield time_s, binary((part if sep else line).strip(), MAX_FRAME)
        except ValueError as exc:
            raise ValueError(f'样本第 {index} 行需要 HEX 或 秒数 | HEX，{exc}') from exc


def _recorded(text, filters, frame_size, warnings, cancel):
    if not all(isinstance(v, str) and v.strip() for v in filters.values()):
        raise ValueError('录制筛选条件须为非空文本')
    records = [r for r in load_records(text, cancel) if all(r[k] == v for k, v in filters.items())]
    streams = {(r['source'], r['channel'], r['direction']) for r in records}
    if len(streams) != 1:
        raise ValueError('请用 source、channel、direction 筛选单一来源、通道和方向')
    if not frame_size and any(not r['boundary'] for r in records):
        warnings.append('录制分块不一定对应完整帧。现按每条记录一帧分析，分包或粘包时请先指定固定帧长。')
    if frame_size:
        warnings.append('已按指定长度拼帧，时间取最后一段的到达时间，可能出现同一时刻的多帧。')
    pending = bytearray()
    for record in records:
        raw = bytes.fromhex(record['data'])
        if not frame_size:
            yield record['time_s'], raw
            continue
        if record['boundary'] and (pending or len(raw) % frame_size):
            raise ValueError('固定帧长与消息边界冲突，不跨消息拼接')
        pending.extend(raw)
        size = len(pending) - len(pending) % frame_size
        for offset in range(0, size, frame_size):
            yield record['time_s'], bytes(pending[offset:offset + frame_size])
        del pending[:size]
    if pending:
        raise ValueError(f'拼帧后剩余 {len(pending)} 字节，请核对帧长和分块边界')


def samples(data='', *, path=None, base_dir=None, filters=None, frame_size=None, cancel=None):
    cancelled(cancel)
    if path is not None:
        if data or not isinstance(path, (str, Path)) or not str(path).strip():
            raise ValueError('请只选一种输入方式，直接提供样本或指定文件路径')
        data = read_text(Path(base_dir or '.') / path, MAX_TEXT)
    if not isinstance(data, str) or len(data.encode('utf8')) > MAX_TEXT:
        raise ValueError('样本文件或文本上限 2 MiB')
    data = data.lstrip('\ufeff \r\n\t')
    result = Samples([], [], [])
    if frame_size is not None:
        integer(frame_size, '固定帧长', 1, MAX_FRAME)
    filters = {} if filters is None else filters
    object_keys(filters, {'direction', 'channel', 'source'}, '录制筛选')
    if data.startswith('{'):
        source = _recorded(data, filters, frame_size, result.warnings, cancel)
    else:
        if filters or frame_size:
            raise ValueError('通道筛选和定长拼帧只适用于录制 JSONL')
        source = _plain(data)
    size = 0
    for stamp, frame in source:
        cancelled(cancel)
        if not 1 <= len(frame) <= MAX_FRAME:
            raise ValueError('每帧需为 1 至 4096 个字节')
        if stamp is not None:
            if not math.isfinite(stamp) or not 0 <= stamp <= 1e12 or result.times and stamp < result.times[-1]:
                raise ValueError('时间戳须为非负、递增或相等的有限秒数')
            result.times.append(stamp)
        result.frames.append(frame)
        size += len(frame)
        if len(result.frames) > MAX_SAMPLES or size > MAX_DATA:
            raise ValueError('分析最多 1024 帧、原始数据合计最多 256 KiB')
    if len(result.frames) < 2:
        raise ValueError('至少需要两帧完整报文')
    if result.times and len(result.times) != len(result.frames):
        raise ValueError('请为全部样本填写时间，或全部省略时间')
    return result


def verify(document, batch, cancel=None):
    """Use the regular decoder on every input. Do not discard outliers."""
    decoder = Template(document)
    bad, matched = [], 0
    for index, frame in enumerate(batch.frames, 1):
        cancelled(cancel)
        try:
            decoder.decode(frame)
            matched += 1
        except (ValueError, OverflowError) as exc:
            if len(bad) < 20:
                bad.append(dict(sample=index, error=str(exc)))
    return dict(matched=matched, total=len(batch.frames), passed=matched == len(batch.frames),
                failures=bad, truncated=len(batch.frames) - matched > len(bad))


def _common(frames, limit):
    common = bytearray()
    for column in zip(*(frame[:limit] for frame in frames)):
        if len(set(column)) > 1:
            break
        common.append(column[0])
    return bytes(common)


def _intervals(times):
    if not times:
        return None
    gaps = [(b - a) * 1000 for a, b in zip(times, times[1:])]
    return dict(count=len(gaps), min_ms=round(min(gaps), 6), max_ms=round(max(gaps), 6),
                median_ms=round(median(gaps), 6), mean_ms=round(sum(gaps) / len(gaps), 6))


def _checksum_candidates(frames, prefix, suffix, cancel):
    """Compare known non-cryptographic frame checks only. Never fit custom polynomials."""
    unique = list(dict.fromkeys(frames))
    if len(unique) < 3:
        return []
    weights = Counter(frames)
    minimum = min(map(len, unique))
    starts = sorted({0, 1, 2, 3, 4, len(prefix), len(prefix) + 1})
    result = []
    threshold = math.ceil(len(unique) * 0.75)
    for algorithm, width in CHECKS.items():
        if not width:
            continue
        for tail in range(len(suffix) + 1):
            for start in starts:
                if start + width + tail >= minimum:
                    continue
                orders = ('little', 'big') if width > 1 else ('little',)
                matched = {order: [] for order in orders}
                # A constant last byte cannot distinguish a trailer from a check value.
                endings = {raw[len(raw) - width - tail:len(raw) - tail] for raw in unique}
                if len(endings) < 2:
                    continue
                for index, raw in enumerate(unique):
                    cancelled(cancel)
                    end = len(raw) - width - tail
                    value = calculate_check(raw[start:end], algorithm)['value']
                    for order in orders:
                        if int.from_bytes(raw[end:end + width], order) == value:
                            matched[order].append(raw)
                    if max(map(len, matched.values())) + len(unique) - index - 1 < threshold:
                        break
                for order in orders:
                    hits = matched[order]
                    if len(hits) < threshold:
                        continue
                    if len({r[len(r) - width - tail:len(r) - tail] for r in hits}) < 2:
                        continue
                    result.append(dict(algorithm=algorithm, endian=order, start=start, footer_size=tail,
                                       matches=sum(weights[raw] for raw in hits), distinct_matches=len(hits),
                                       total=len(frames)))
    result.sort(key=lambda c: (-c['distinct_matches'], -c['matches'], -CHECKS[c['algorithm']],
                               c['footer_size'], c['start']))
    return result


def _lengths(frames, end_size):
    if len({len(frame) for frame in frames}) < 2:
        return []
    candidates = []
    end = min(map(len, frames)) - end_size
    for pos in range(min(16, end)):
        for width in (1, 2, 4):
            if pos + width > end:
                continue
            for order in ('little', 'big') if width > 1 else ('little',):
                def adjustment(frame):
                    return len(frame) - int.from_bytes(frame[pos:pos + width], order)
                delta = adjustment(frames[0])
                if not 0 <= delta <= pos + width + end_size + 8:
                    continue
                if all(adjustment(frame) == delta for frame in frames[1:]):
                    candidates.append(dict(offset=pos, size=width, endian=order, adjust=delta))
    return sorted(candidates, key=lambda x: (x['adjust'] not in (0, x['offset'] + x['size'] + end_size),
                                              x['size'], x['offset']))


def _columns(frames, cancel):
    columns = []
    for pos, values in enumerate(zip(*(frame[:MAX_COLUMNS] for frame in frames))):
        cancelled(cancel)
        columns.append(dict(offset=pos, distinct=len(set(values)), first=values[0],
                            changes=sum(x != y for x, y in zip(values, values[1:])),
                            minimum=min(values), maximum=max(values)))
    return columns


def _endian(frames, columns, reserved, end_size, cancel):
    """Smoothness hints only. No inference about signedness, scaling or engineering units."""
    limit = min(len(columns), min(map(len, frames)) - end_size)
    hints = []
    if len(frames) < 3:
        return hints
    for offset in range(limit):
        cancelled(cancel)
        for width in (2, 4):
            if offset + width > limit or any(i in reserved for i in range(offset, offset + width)):
                continue
            if not any(c['distinct'] >= 3 for c in columns[offset:offset + width]):
                continue
            series = {}
            for order in ('little', 'big'):
                series[order] = [int.from_bytes(raw[offset:offset + width], order) for raw in frames]
            distance = {order: sum(abs(b - a) for a, b in zip(values, values[1:]))
                        for order, values in series.items()}
            low, high = sorted(distance, key=distance.get)
            if distance[low] > 0 and distance[high] >= 8 * distance[low]:
                hints.append(dict(offset=offset, size=width, endian=low, variation=distance,
                                  examples=series[low][:5]))
    return hints


def _fields(begin, end, length, hints, columns):
    # Combine only pairs where both bytes change. Keep other bytes individually editable.
    fields = []
    ranges = [(begin, end)] if not length else [(begin, length['offset']),
              (length['offset'] + length['size'], end)]
    for start, stop in ranges:
        position = start
        while position < stop:
            spec = dict(name=f'field_{position}', offset=position, type='u8')
            width = 1
            if len(fields) >= 120 or position >= MAX_COLUMNS:
                width = stop - position
                spec.update(type='bytes', length=width)
            else:
                hint = next((h for h in hints if h['offset'] == position and h['size'] == 2), None)
                if (hint and position + 2 <= stop
                        and all(c['changes'] for c in columns[position:position + 2])):
                    spec.update(type='u16', endian=hint['endian'])
                    width = 2
            fields.append(spec)
            position += width
    return fields


def _validate_name(name):
    if not isinstance(name, str) or not name.strip() or len(name) > 128:
        raise ValueError('模板名称须为 1–128 个字符')


def prepare(data, parameters, base_dir=None, cancel=None):
    """Validate task inputs without computing the statistics twice."""
    if parameters is None:
        parameters = {}
    object_keys(parameters, {'path', 'name', 'filters', 'frame_size'}, '分析参数')
    options = parameters.copy()
    name = options.pop('name', '样本协议草稿')
    _validate_name(name)
    return samples(data, base_dir=base_dir, cancel=cancel, **options), name


def inspect(batch, name='样本协议草稿', cancel=None):
    cancelled(cancel)
    _validate_name(name)
    frames = batch.frames
    counts = Counter(map(len, frames))
    shortest = min(counts)
    unique = len(set(frames))
    warnings = list(batch.warnings)
    if unique < len(frames):
        warnings.append('存在重复样本。重复帧不增加协议推断的独立证据。')
    if unique < 3:
        warnings.append('独立样本不足三帧，不自动选择校验算法。')
    if len(counts) == 1:
        warnings.append('当前帧等长，无法据此证明有长度字段。草稿按固定长度生成。')
    if shortest > MAX_COLUMNS:
        warnings.append('变化和字节序统计限于前 256 个字节，剩余公共数据合并为原始字节字段。')

    prefix = _common(frames, 32)
    suffix = _common([raw[::-1] for raw in frames], 4)[::-1]
    checks = _checksum_candidates(frames, prefix, suffix, cancel)
    best = checks[0] if checks else None
    if not best:
        warnings.append('没有足够证据选定通信校验。草稿不会检查未知校验值。')
    elif best['matches'] < len(frames):
        warnings.append('部分帧与候选校验不一致，保留异常样本。请核对帧边界和设备说明。')
    if len(checks) > 1 and checks[1]['matches'] == best['matches']:
        warnings.append('多种校验解释同样匹配，请增加不同内容的样本并人工确认。')
    tail = best['footer_size'] if best else 0
    end_size = tail + (CHECKS[best['algorithm']] if best else 0)
    lengths = _lengths(frames, end_size)
    length = next((c for c in lengths if c['offset'] > 0 and prefix), None)
    if len(lengths) > 1:
        warnings.append('有多个长度候选，请核对长度字节是否包含头、尾或校验。')
    header = prefix[:min(2, length['offset'] if length else shortest - end_size)]
    if prefix:
        warnings.append('共同前缀可能包含命令和固定数据，草稿最多取前两个字节作为候选帧头。')
    if len(counts) > 1 and not length:
        warnings.append('变长报文缺少稳定帧头或可解释的长度字段，请分组后再分析。')
    reserved = set(range(len(header)))
    if length:
        reserved.update(range(length['offset'], length['offset'] + length['size']))
    columns = _columns(frames, cancel)
    hints = _endian(frames, columns, reserved, end_size, cancel)
    if hints:
        warnings.append('大小端仅按相邻数值变化幅度推测。字节可能属于不同字段，需人工确认类型、单位、比例和符号。')
    if length:
        warnings.append('变长草稿只定义最短帧也具有的数据位置，较长报文的扩展数据需要人工定义。')
    doc = None
    verification = dict(passed=False, matched=0, total=len(frames), failures=[])
    if length or len(counts) == 1:
        fields = _fields(len(header), shortest - end_size, length, hints, columns)
        doc = dict(version=1, name=name, header=header.hex(' '), fields=fields)
        if length:
            doc['length'] = length
        else:
            doc['fixed_size'] = shortest
        if best:
            doc['checksum'] = {key:best[key] for key in ('algorithm','endian','start')}
        if tail:
            doc['footer'] = suffix[-tail:].hex(' ')
        verification = verify(doc, batch, cancel)
    return dict(count=len(frames), distinct=unique, sizes={str(k): v for k,v in sorted(counts.items())},
                common_prefix=prefix.hex(' ').upper(), common_suffix=suffix.hex(' ').upper(),
                intervals=_intervals(batch.times), columns=columns, endian=hints,
                length_candidates=lengths, checksum_candidates=checks,
                warnings=warnings, template=doc, verification=verification)


def analyze(data='', *, base_dir=None, cancel=None, **parameters):
    batch, name = prepare(data, parameters, base_dir, cancel)
    return inspect(batch, name, cancel)
