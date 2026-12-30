"""One-shot USB HID debugging. The HIDAPI module is loaded only in the worker."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile
import time

from aibox.core.debug_tools import ResourceLease, count
from aibox.core.process_tools import cancelled, run_process

ACTIONS = ('list', 'preview', 'read', 'write', 'exchange', 'get-feature', 'set-feature')
WRITES = ('write', 'exchange', 'set-feature')
FILTERS = {'device', 'vid', 'pid', 'serial', 'interface'}
FIELDS = FILTERS | {'action', 'report_id', 'length', 'timeout_ms', 'hex', 'pad',
                    'count', 'input_id', 'input_length'}
MAX_LENGTH = 4096


def _driver():
    try:
        import hid
        if not callable(getattr(hid, 'device', None)) or not callable(getattr(hid, 'enumerate', None)):
            raise ImportError('wrong hid package')
        return hid
    except (OSError, ImportError) as exc:
        raise ValueError('HID 驱动模块不可用，请核对 hidapi 依赖与系统 USB 权限') from exc


def _hex(raw):
    return bytes(raw).hex(' ').upper()


def _usb_number(value, label):
    if isinstance(value, str) and re.fullmatch(r'(?:0[xX])?[0-9a-fA-F]{1,4}', value):
        value = int(value, 16)
    if type(value) is not int or not 1 <= value <= 65535:
        raise ValueError(label + ' 需为 0001–FFFF 的十六进制值')
    return f'{value:04X}'


def selector(p):
    result = {}
    if ('vid' in p) != ('pid' in p):
        raise ValueError('VID 与 PID 必须成对指定')
    for name in ('vid', 'pid'):
        if name in p:
            result[name] = _usb_number(p[name], name.upper())
    if 'device' in p:
        if not isinstance(p['device'], str) or not re.fullmatch('[0-9a-fA-F]{24}', p['device']):
            raise ValueError('device 须为当前列表里的完整接口编号')
        result['device'] = p['device'].lower()
    if 'serial' in p:
        s = p['serial']
        if not isinstance(s, str) or not s.strip() or not s.isprintable() or len(s) > 256:
            raise ValueError('HID 序列号须为有效的单行文本')
        result['serial'] = s
    if 'interface' in p:
        result['interface'] = count(p['interface'], 0, 255, '接口号')
    return result


def overlaps(left, right):
    """Disjoint exact fields prove that two selections cannot pick the same endpoint."""
    a, b = selector(left), selector(right)
    return all(a[key] == b[key] for key in a.keys() & b.keys())


def validate(p):
    if not isinstance(p, dict) or p.get('action') not in ACTIONS:
        raise ValueError('未知 HID 操作')
    action = p['action']
    allowed = {'action'}
    if action != 'preview':
        allowed |= FILTERS
    if action != 'list':
        allowed |= {'length', 'report_id'}
    if action not in ('list', 'preview'):
        allowed.add('timeout_ms')
    if action in WRITES or action == 'preview':
        allowed |= {'hex', 'pad'}
    if action == 'read':
        allowed.add('count')
    if action == 'exchange':
        allowed |= {'input_id', 'input_length'}
    if set(p) - allowed:
        raise ValueError('该 HID 操作不支持参数 ' + ', '.join(sorted(map(str, set(p) - allowed))))
    match = selector(p)
    if action not in ('list', 'preview') and 'device' not in match and 'vid' not in match:
        raise ValueError('请选择具体 HID 接口，或指定 VID 和 PID')
    if action == 'list':
        return dict(action=action, match=match)
    number = count(p.get('report_id', 0), 0, 255, 'Report ID')
    timeout = count(p.get('timeout_ms', 2000), 1, 60000, '超时毫秒数')
    repeat = count(p.get('count', 1), 1, 128, '报告数')
    payload = b''
    if action in WRITES or action == 'preview':
        text = p.get('hex')
        if not isinstance(text, str) or not text.strip() or len(text) > 4 * MAX_LENGTH:
            raise ValueError('请提供十六进制数据区，不包含 Report ID')
        try:
            payload = bytes.fromhex(text)
        except ValueError as exc:
            raise ValueError('HEX 数据格式有误，请按完整字节填写') from exc
        if type(p.get('pad', False)) is not bool:
            raise ValueError('pad 必须为布尔值')
    length = count(p.get('length', len(payload) or 64), 1, MAX_LENGTH, '数据区长度')
    if payload:
        if len(payload) > length or (len(payload) < length and not p.get('pad')):
            raise ValueError('数据区长度不符。核对数据或明确选择末尾补零，超长数据不会截断')
        payload = payload.ljust(length, b'\0')
    return dict(action=action, match=match, report_id=number, length=length, timeout_ms=timeout,
                count=repeat, payload=payload,
                input_id=count(p.get('input_id', number), 0, 255, '输入 Report ID'),
                input_length=count(p.get('input_length', length), 1, MAX_LENGTH, '输入数据区长度'))


def _protected(page, usage):
    # Never open system input or authentication collections as board debugging endpoints.
    return (page in (0x07, 0x0C, 0xF1D0) or
            page == 1 and (usage in (1, 2, 6, 7) or 0x80 <= usage <= 0x8F))


def _devices(driver, match):
    found, reserved = {}, set()
    for raw in driver.enumerate():
        path = raw.get('path')
        if (not isinstance(path, bytes) or not path or b'\0' in path or
                raw.get('bus_type') not in (None, 0, 1)):
            continue
        usage, page = raw.get('usage') or 0, raw.get('usage_page') or 0
        if _protected(page, usage):
            reserved.add(path)
            continue
        if not raw.get('vendor_id') or not raw.get('product_id'):
            continue
        info = dict(vid=f"{raw['vendor_id']:04X}", pid=f"{raw['product_id']:04X}",
                    serial=str(raw.get('serial_number') or '')[:256], interface=raw.get('interface_number', -1),
                    manufacturer=str(raw.get('manufacturer_string') or '')[:256],
                    product=str(raw.get('product_string') or '')[:256],
                    usage_page=page, usage=usage, bus='USB' if raw.get('bus_type') == 1 else 'unknown')
        identity = [info[k] for k in ('vid', 'pid', 'serial', 'interface')]
        info['device'] = hashlib.sha256(path + b'\0' + json.dumps(identity).encode()).hexdigest()[:24]
        if all(info.get(k) == v for k, v in match.items()):
            found.setdefault(path, info)
    return [(path, info) for path, info in found.items() if path not in reserved]


def _report(number, data):
    return dict(report_id=number, hex=_hex(data), payload_bytes=len(data))


def _decode(raw, number, length, *, feature=False):
    if feature or number:
        if not raw or raw[0] != number:
            raise ValueError('收到的 Report ID 与约定不一致')
        raw = raw[1:]
    if not raw or len(raw) > length:
        raise ValueError('收到的数据区长度不符合配置')
    return _report(number, raw)


def _transfer(dev, options):
    action = options['action']
    number = options['report_id']
    payload = options['payload']
    sent = {}
    if action in WRITES:
        wire = bytes([number]) + payload
        send = dev.send_feature_report if action == 'set-feature' else dev.write
        if send(wire) != len(wire):
            raise ValueError('HID 写入不完整，请核对设备，未自动重试')
        if action != 'exchange':
            return _report(number, payload)
        sent = dict(sent_hex=_hex(payload), sent_report_id=number)
    if action == 'get-feature':
        raw = dev.get_feature_report(number, options['length'] + 1)
        return _decode(raw, number, options['length'], feature=True)

    reports = []
    end = time.monotonic() + options['timeout_ms'] / 1000
    while len(reports) < options['count']:
        remaining = end - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"HID 接收超时，收到 {len(reports)}/{options['count']} 份报告，未自动重试")
        raw = dev.read(MAX_LENGTH + 1, max(1, int(remaining * 1000)))
        if not raw:
            raise TimeoutError(f"HID 接收超时，收到 {len(reports)}/{options['count']} 份报告，未自动重试")
        reports.append(_decode(raw, options['input_id'], options['input_length']))
    return dict(reports[-1], reports=reports, **sent)


def native(params):
    options = validate(params)
    action = options['action']
    if action == 'preview':
        wire = bytes([options['report_id']]) + options['payload']
        return dict(_report(options['report_id'], options['payload']), action=action, wire_hex=_hex(wire))
    driver = _driver()
    devices = _devices(driver, options['match'])
    if action == 'list':
        return dict(action=action, devices=[item for _, item in devices])
    if len(devices) != 1:
        raise ValueError('匹配多个 HID 接口，请枚举后选择具体编号' if devices else '未找到匹配的可调试 HID 接口，请刷新列表并核对设备')
    path, info = devices[0]
    with ResourceLease('hid:' + path.hex()), closing(driver.device()) as dev:
        try:
            dev.open_path(path)
            value = _transfer(dev, options)
        except TimeoutError:
            raise
        except OSError as exc:
            raise ValueError(f'HID 访问失败，请检查连接、占用或设备权限。未自动重试。{exc}') from exc
    return dict(value, action=action, device=info['device'], vid=info['vid'], pid=info['pid'])


def worker(request):
    """Only produce the adjacent result file inside the private worker directory."""
    request = Path(request)
    try:
        params = json.loads(request.read_text('utf8'))
        response = dict(ok=True, result=native(params))
    except Exception as exc:
        response = dict(ok=False, error=str(exc), timed_out=isinstance(exc, TimeoutError))
    with request.with_name('result.json').open('x', encoding='utf8') as output:
        json.dump(response, output)
    return 0


def _isolated(params, cancel, register):
    # Opening, writing and synchronous Feature calls can block inside OS drivers.
    # Termination closes the process handles. An issued command is never repeated.
    with tempfile.TemporaryDirectory(prefix='aibox-hid-') as folder:
        request = Path(folder) / 'request.json'
        request.write_text(json.dumps(params), encoding='utf8')
        command = ([sys.executable, '--aibox-hid-worker'] if getattr(sys, 'frozen', False) else
                   [sys.executable, '-m', 'aibox.core.usb_hid'])
        status = run_process(command + [str(request)], timeout=10 + params.get('timeout_ms', 2000) / 1000,
                             cancel=cancel, register=register, max_output=8192, tail_bytes=8192)
        cancelled(cancel)
        if status['status'] == 'timeout':
            raise TimeoutError('HID 驱动操作超时，设备状态未确认，未自动重试')
        path = Path(folder) / 'result.json'
        if status['status'] != 'passed' or not path.is_file() or path.stat().st_size > 8 * 1024 ** 2:
            raise ValueError('HID 驱动进程异常结束，设备状态未确认，未自动重试')
        reply = json.loads(path.read_text('utf8'))
        if not reply['ok']:
            raise (TimeoutError if reply.get('timed_out') else ValueError)(reply['error'])
        return reply['result']


def execute(params, *, cancel=None, register=None):
    cancelled(cancel)
    validated = validate(params)
    if validated['action'] == 'preview':
        return native(params)
    return _isolated(params, cancel, register)


if __name__ == '__main__':
    raise SystemExit(worker(sys.argv[1]))
