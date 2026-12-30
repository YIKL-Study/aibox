"""In-process, ordered virtual UART. No serial driver, socket or bridge is used."""
from copy import deepcopy
import json
from pathlib import Path
import threading
import time

from aibox.core.protocol import binary, object_keys
from aibox.core.protocol_recording import load_records, record
from aibox.core.serial_params import serial_payload
from aibox.core.serial_reply import ReplyBuffer

PORT = '@sim'
FORMAT = 'aibox-virtual-serial'
MAX_JSON = 1024**2
MAX_EXCHANGES = 200
MAX_CHUNKS = 4096
MAX_DATA = 256 * 1024
EVENTS = ('reply', 'timeout', 'disconnect')


def load(path, *, capture=False):
    limit = 8 * MAX_JSON if capture else MAX_JSON
    with Path(path).open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f'文件超过 {limit // MAX_JSON} MiB，请先截取需要的部分')
    text = raw.decode('utf-8-sig')
    return load_records(text) if capture else validate(json.loads(text))


def serialize(value):
    data = json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2).encode('utf-8')
    if len(data) > MAX_JSON:
        raise ValueError('场景或任务超过 1 MiB，请缩小交互范围')
    return data


def _delay(ms):
    if type(ms) is not int or not 0 <= ms <= 60000:
        raise ValueError('时间须为 0–60000 毫秒的整数')
    return ms


def validate(value):
    object_keys(value, {'format', 'version', 'name', 'exchanges'}, '虚拟串口场景')
    if value.get('format') != FORMAT or type(value.get('version')) is not int or value['version'] != 1:
        raise ValueError('需要版本 1 的虚拟串口场景')
    name, rows = value.get('name'), value.get('exchanges')
    if not isinstance(name, str) or not name.strip() or len(name) > 128:
        raise ValueError('场景名称须为 1–128 个字符')
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_EXCHANGES:
        raise ValueError('请选择 1–200 轮串口交互')
    total = chunks = 0
    for i, row in enumerate(rows, 1):
        try:
            object_keys(row, {'tx', 'rx', 'disconnect_ms'}, '交互')
            tx = binary(row.get('tx'), 65536)
            packets = row.get('rx')
            if not isinstance(packets, list) or (not tx and not packets and 'disconnect_ms' not in row):
                raise ValueError('rx 须为数组，空请求须有主动上报或断线事件')
            chunks += len(packets)
            total += len(tx)
            if chunks > MAX_CHUNKS:
                raise ValueError('场景最多 4096 个接收分包')
            previous = 0
            for block in packets:
                object_keys(block, {'at_ms', 'data'}, '回包')
                stamp = _delay(block.get('at_ms'))
                data = binary(block.get('data'), 65536)
                if stamp < previous or not data:
                    raise ValueError('回包时间不能倒退，数据不能为空')
                previous = stamp
                total += len(data)
            if 'disconnect_ms' in row:
                if _delay(row['disconnect_ms']) < previous or i != len(rows):
                    raise ValueError('断开必须是最后一个事件；重置后才能再次交互')
            if total > MAX_DATA:
                raise ValueError('收发总量超过 256 KiB，请缩小范围')
        except ValueError as exc:
            raise ValueError(f'第 {i} 轮：{exc}') from exc
    serialize(value)
    return value


def scenario(name, exchanges):
    return validate(dict(format=FORMAT, version=1, name=name, exchanges=exchanges))


def channels(records):
    return list(dict.fromkeys(r['channel'] for r in records if r['source'] == 'serial'))


def from_capture(records, channel=None, *, first=1, last=None, name='串口录制'):
    """Group one serial stream by TX, retaining an initial unsolicited RX burst."""
    options = channels(records)
    if channel is None and len(options) == 1:
        channel = options[0]
    if channel not in options:
        raise ValueError('请选择一个串口通道：' + '、'.join(options[:10]))
    rows = []
    origin = previous = 0
    for item in records:
        if item['source'] != 'serial' or item['channel'] != channel:
            continue
        r = record(item)
        stamp = r['time_s']
        if stamp < previous:
            raise ValueError('录制时间倒退')
        previous = stamp
        if not r['data']:
            continue
        if r['direction'] == 'TX' or not rows:
            origin = stamp
            rows.append(dict(tx=r['data'] if r['direction'] == 'TX' else '', rx=[]))
        if r['direction'] == 'RX':
            rows[-1]['rx'].append(dict(at_ms=round((stamp - origin) * 1000), data=r['data']))
    last = len(rows) if last is None else last
    if type(first) is not int or type(last) is not int or not 1 <= first <= last <= len(rows):
        raise ValueError(f'通道共有 {len(rows)} 轮，范围从 1 开始，含末轮')
    return scenario(name, rows[first-1:last])


def _difference(expected, actual, direction):
    offset = next((i for i, (a, b) in enumerate(zip(expected, actual)) if a != b),
                  min(len(expected), len(actual)))
    def show(data):
        return f'{data[offset]:02X}' if offset < len(data) else '已结束'
    return f'{direction} 不匹配，字节偏移 {offset}，期望 {show(expected)}，实际 {show(actual)}'


class VirtualSerial:
    """One synchronous scripted device per window or task. Each exchange consumes one row."""

    def __init__(self, value):
        self.rows = deepcopy(validate(value)['exchanges'])
        self.reset()

    def reset(self):
        self.index = 0
        self.connected = True

    def exchange(self, tx, timeout, *, cancel=None, on_rx=None, capture_s=0, buffer=None, stop_on_match=False):
        if not self.connected:
            raise ValueError('虚拟设备已断开，请重置')
        if self.index >= len(self.rows):
            raise ValueError('场景已结束，请重置')
        if type(timeout) not in (float, int) or not .05 <= timeout <= 60:
            raise ValueError('超时须为 0.05–60 秒')
        if type(capture_s) not in (float, int) or not 0 <= capture_s <= timeout:
            raise ValueError('capture_s 须为非负数且不超过超时')
        timeout = capture_s or timeout
        row = self.rows[self.index]
        expected = bytes.fromhex(row['tx'])
        if tx != expected:
            raise ValueError(_difference(expected, tx, 'TX'))
        cancel = cancel or threading.Event()
        started = time.monotonic()
        received = buffer or ReplyBuffer()
        chunks = 0

        def wait(ms):
            target = min(ms / 1000, timeout)
            if cancel.wait(max(0, started + target - time.monotonic())):
                raise ValueError('模拟已取消')
            return ms <= timeout * 1000

        event = 'timeout'
        for packet in row['rx']:
            if not wait(packet['at_ms']):
                break
            chunk = bytes.fromhex(packet['data'])
            matched = received.feed(chunk)
            chunks += 1
            if on_rx is not None:
                on_rx(chunk)
            if matched and stop_on_match:
                event = 'reply'
                break
        else:
            if 'disconnect_ms' in row:
                if wait(row['disconnect_ms']):
                    event = 'disconnect'
                    self.connected = False
            elif chunks:
                event = 'reply'
            else:
                wait(60001)
        self.index += 1
        return dict(event=event, data=bytes(received.data), chunks=chunks, exchange=self.index,
                    elapsed_ms=round((time.monotonic() - started) * 1000, 3))


def make_task(value):
    """Freeze expected replies separately so later fault injection can fail a test."""
    steps = []
    for i, row in enumerate(validate(value)['exchanges'], 1):
        response = b''.join(bytes.fromhex(b['data']) for b in row['rx'])
        event = 'disconnect' if 'disconnect_ms' in row else 'reply' if response else 'timeout'
        last = row.get('disconnect_ms', row['rx'][-1]['at_ms'] if response else 0)
        timeout = min(60, last / 1000 + .25)
        params = dict(port=PORT, expect_hex=response.hex(' '), expect_event=event, timeout=timeout)
        if bytes.fromhex(row['tx']):
            params['hex'] = row['tx']
        else:
            params['capture_s'] = timeout
        steps.append(dict(id=f'uart_{i}', type='serial', params=params))
    duration = sum(s['params']['timeout'] for s in steps)
    task = dict(version=1, name='虚拟串口 · ' + value['name'], simulation=deepcopy(value),
                timeout_s=int(duration) + 10, steps=steps)
    serialize(task)
    return task


def bind_task(value, template):
    """Run an existing serial test against a recording, without changing its source file."""
    from aibox.core.automation import validate_task
    validate_task(template)
    task = deepcopy(template)
    task.pop('report', None)
    task['simulation'] = deepcopy(validate(value))
    for step in task['steps']:
        if step['type'] == 'serial':
            p = step['params']
            p.pop('usb', None)
            p['port'] = PORT
            if p.get('baud') == '@device.baud':
                # No physical clock is needed to replay timestamped packets.
                p.pop('baud')
    from aibox.core.task_preflight import preflight
    preflight(task, '.')
    serialize(task)
    return task


def validate_task_simulation(document):
    if 'simulation' not in document:
        for step in document['steps']:
            p = step.get('params', {})
            if (str(p.get('port', '')).strip().casefold() == PORT or
                    step['type'] == 'serial' and ('expect_event' in p or 'expect_hex' in p)):
                raise ValueError('虚拟串口任务缺少 simulation 场景，禁止切换为真实串口')
        return
    rows = validate(document['simulation'])['exchanges']
    count = 0
    for step in document['steps']:
        if step['type'] in ('wait', 'assert', 'mark'):
            continue
        if step['type'] != 'serial':
            raise ValueError('模拟只允许 serial、wait、assert 和 mark 步骤')
        p = step['params']
        if p['port'] != PORT or 'usb' in p:
            raise ValueError('模拟只允许 @sim，不可绑定 USB 或真实串口')
        if 'expect_hex' in p:
            binary(p['expect_hex'], MAX_DATA)
        if p.get('expect_event', 'reply') not in EVENTS:
            raise ValueError('expect_event 须为 reply、timeout 或 disconnect')
        count += 1
    if count != len(rows):
        raise ValueError('虚拟串口步骤数必须与场景交互轮数一致')


def run_step(device, params, cancel):
    from aibox.core.automation import SerialFailure
    data = serial_payload(params)
    expected = params.get('expect_event', 'reply')
    expect = (params.get('expect') or '').encode()
    buffer = ReplyBuffer(expect, params.get('match', 'contains'))
    # A text query finishes when its marker arrives, even if the recording also
    # contains later unsolicited data. Byte-for-byte assertions need all chunks.
    observed = device.exchange(data, params.get('timeout', 3), cancel=cancel, buffer=buffer,
                               capture_s=0 if expect else params.get('capture_s', 0),
                               stop_on_match=expected == 'reply' and 'expect_hex' not in params)
    raw = observed.pop('data')
    result = dict(observed, simulated=True, sent_bytes=len(data), received_bytes=len(raw),
                  reply_text=raw.decode('utf8', errors='replace'), reply_hex=raw.hex(' '))
    error = None
    if observed['event'] != expected:
        error = f"期望 {expected}，实际 {observed['event']}"
    elif 'expect_hex' in params and bytes.fromhex(params['expect_hex']) != raw:
        error = _difference(bytes.fromhex(params['expect_hex']), raw, 'RX')
    elif expect and not buffer.found:
        error = '未命中 expect'
    result['expected_found'] = error is None
    if error:
        raise SerialFailure(dict(result, error='虚拟串口：' + error))
    return result
