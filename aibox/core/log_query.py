"""日志查询：AI 读取接口的核心逻辑（T3-1）。

从按天日志文件中按 条数/关键词/方向/日期 过滤读取，
与写入器（LogWriter）并发安全：读取时拿到的是某个时刻的一致快照（AC-013）。
"""
import os
import sys
from collections import deque
from datetime import datetime, timedelta

from aibox.core.log_files import daily_files


def _parse_ts(line, day):
    """从日志行解析时间戳 → 当天 datetime；解析失败返回 None（批18 --since 用）"""
    try:
        ts = line[1:line.index("]")]
        return datetime.strptime("%s %s" % (day, ts), "%Y%m%d %H:%M:%S.%f")
    except (ValueError, IndexError):
        return None


def _select(lines, day, state, grep, direction, context, since):
    """Keep pending context between polls. Never emit an overlapping range twice."""
    if not grep and not direction and since is None:
        yield from lines
        return
    cutoff = datetime.now() - timedelta(seconds=since) if since is not None else None
    before = deque(state.get('before', ()), maxlen=min(sys.maxsize, max(0, context)))
    after = state.get('after', 0)
    for line in lines:
        if cutoff is not None and (_parse_ts(line, day) or cutoff) < cutoff:
            continue
        if (not grep or grep in line) and (not direction or line.partition('] ')[2].startswith(f'[{direction}] ')):
            for item in before:
                if cutoff is None or (_parse_ts(item, day) or cutoff) >= cutoff:
                    yield item
            before.clear()
            yield line
            after = max(0, context)
        elif after:
            yield line
            after -= 1
        elif context:
            before.append(line)
    state.update(before=list(before), after=after)


def _read_part(sequence, path, state):
    """None means the previous cursor was invalidated by a clear or rewrite."""
    offset, suffix = 0, b''
    with path.open('rb') as stream:
        stat = os.fstat(stream.fileno())
        identity = (stat.st_dev, stat.st_ino)
        if path.name == state.get('file'):
            offset, suffix = state['offset'], state['suffix']
            if identity != state['identity'] or stat.st_size < offset:
                return None
            # A file may be truncated and already longer than before at the next poll.
            stream.seek(offset - len(suffix))
            if stream.read(len(suffix)) != suffix:
                return None
        data = stream.read()
    end = data.rfind(b'\n') + 1
    suffix = (suffix + data[max(0, end - 64):end])[-64:]
    state.update(file=path.name, sequence=sequence, identity=identity, offset=offset + end, suffix=suffix)
    return data[:end].decode('utf-8', errors='replace').splitlines()


def _read_day(directory, day, state):
    """Drain the previous part and all new parts, yielding batches of complete lines."""
    files = daily_files(directory, day)
    if 'file' in state:
        previous = state['sequence'], state['file']
        newer = [(seq, path) for seq, path in files if (seq, path.name) >= previous]
        if newer and newer[0][1].name == state['file']:
            try:
                lines = _read_part(*newer[0], state)
            except FileNotFoundError:
                return  # Directory changed while polling. Recheck at the next poll.
            if lines is None:
                # A clear may be followed by several rotations before the next poll.
                state.clear()
            else:
                files = newer[1:]
                if lines:
                    yield lines
        elif newer:
            # Older parts have been pruned. Continue at the next surviving part.
            files = newer
        else:
            state.clear()
    for sequence, path in files:
        try:
            lines = _read_part(sequence, path, state)
        except FileNotFoundError:
            continue  # Retention may remove a part after enumeration.
        if lines:
            yield lines


def _tail(lines, count):
    # Even --tail 0 must consume the snapshot so the cursor and context advance.
    if count is None:
        return list(lines)
    return list(deque(lines, maxlen=min(sys.maxsize, max(0, count))))


def follow_new_lines(log_dir, state, date=None, *, tail=None, grep=None, direction=None,
                     context=0, since=None):
    """Read an initial snapshot and then only complete new lines using the same cursor."""
    day = date or datetime.now().strftime('%Y%m%d')
    initial = 'day' not in state

    def drain(selected_day):
        for lines in _read_day(log_dir, selected_day, state):
            yield from _select(lines, selected_day, state, grep, direction, context, since)

    def selected():
        if not initial and state['day'] != day:
            if date is None:
                # A write just before midnight can be newer than the last poll.
                yield from drain(state['day'])
            state.clear()
        yield from drain(day)

    result = _tail(selected(), tail if initial else None)
    state['day'] = day
    return result


def query_lines(log_dir, date=None, tail=None, grep=None, direction=None,
                context=0, since=None):
    """Read the requested day's parts in numeric order, then apply filters and tail."""
    day = date or datetime.now().strftime('%Y%m%d')

    def lines():
        for _, path in daily_files(log_dir, day):
            try:
                yield from path.read_text(encoding='utf-8', errors='replace').splitlines()
            except FileNotFoundError:
                continue

    selected = _select(lines(), day, {}, grep, direction, context, since)
    return _tail(selected, tail)
