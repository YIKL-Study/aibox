"""Portable board rules and read-only USB enumeration. No serial port is opened."""
from copy import deepcopy
from pathlib import PurePosixPath, PureWindowsPath
import re


def _keys(value, allowed, label):
    if not isinstance(value, dict) or set(value) - set(allowed):
        raise ValueError(f'{label} 包含未知字段或格式错误')


def _line(text, key, limit=256):
    if (not isinstance(text, str) or not text.strip() or len(text) > limit
            or any(c in text for c in '\r\n\0')):
        raise ValueError(f'{key} 须为 1–{limit} 字符的单行文本')
    return text


def usb_id(value):
    if type(value) is int and 0 <= value <= 65535:
        return f'{value:04X}'
    if isinstance(value, str) and re.fullmatch(r'(?:0[xX])?[a-fA-F0-9]{1,4}', value):
        return f'{int(value, 16):04X}'
    raise ValueError('USB VID/PID 须为 0–65535 整数或 1–4 位十六进制文本')


def validate_board(value):
    _keys(value, ('usb', 'firmware', 'flash', 'verify'), 'board_config')
    result = deepcopy(value)
    if 'usb' in result:
        usb = result['usb']
        _keys(usb, ('vid', 'pid', 'serial'), 'usb')
        if not usb or ('vid' in usb) != ('pid' in usb):
            raise ValueError('请成对输入 USB VID/PID，或填写序列号')
        if 'vid' in usb:
            usb.update(vid=usb_id(usb['vid']), pid=usb_id(usb['pid']))
        if 'serial' in usb:
            _line(usb['serial'], 'USB 序列号')
    if 'firmware' in result:
        path = _line(result['firmware'], '固件路径', 512).replace('\\', '/')
        if (PureWindowsPath(path).drive or path.startswith('/') or '..' in path.split('/')
                or any(c in path for c in '*?:[]"<>|') or
                PurePosixPath(path).suffix.lower() not in ('.bin', '.hex')):
            raise ValueError('固件须为构建目录下的单一相对 BIN / HEX 文件')
        result['firmware'] = str(PurePosixPath(path))
    if 'flash' in result:
        flash = result['flash']
        _keys(flash, ('backend', 'board_id', 'target', 'probe_id', 'frequency', 'base', 'timeout'), 'flash')
        if 'board_id' in flash:
            _line(flash['board_id'], '板卡编号', 128)
        if 'frequency' in flash:
            from aibox.core.debug_tools import count
            if flash.get('backend') != 'daplink':
                raise ValueError('仅 pyOCD 支持 SWD 频率')
            count(flash['frequency'], 1, 100_000_000, 'SWD 频率 (Hz)')
        if flash.get('backend') not in ('daplink', 'xmodem', 'ymodem'):
            raise ValueError('烧录方式须为烧录器（daplink）、XMODEM 或 YMODEM')
        for key in ('target', 'probe_id'):
            if key in flash:
                _line(flash[key], key)
                if flash['backend'] != 'daplink':
                    raise ValueError('仅使用烧录器时可指定 target 和 probe_id')
        if 'base' in flash and (type(flash['base']) is not int or not 0 <= flash['base'] < 2**32):
            raise ValueError('BIN 基址须为 32 位非负整数')
        if 'timeout' in flash and (type(flash['timeout']) is not int or not 1 <= flash['timeout'] <= 3600):
            raise ValueError('烧录超时须为 1–3600 秒整数')
    if 'verify' in result:
        verify = result['verify']
        _keys(verify, ('boot', 'command', 'expect', 'timeout', 'match', 'ending'), 'verify')
        for key in ('boot', 'command', 'expect'):
            if key in verify:
                _line(verify[key], key)
        if ('command' in verify) != ('expect' in verify):
            raise ValueError('版本查询命令和期望文本须同时填写')
        if verify.get('match', 'line') not in ('line', 'contains'):
            raise ValueError('板卡验证 match 须为 line 或 contains')
        if verify.get('ending', 'crlf') not in ('none', 'lf', 'crlf'):
            raise ValueError('版本命令 ending 须为 none、lf 或 crlf')
        seconds = verify.get('timeout', 10)
        if type(seconds) is not int or not 1 <= seconds <= 60:
            raise ValueError('验证超时须为 1–60 秒整数')
    return result


def enumerate_ports():
    from serial.tools.list_ports import comports
    records = []
    for item in comports():
        if not item.device:
            continue
        records.append(dict(port=item.device, vid=usb_id(item.vid) if item.vid is not None else None,
                            pid=usb_id(item.pid) if item.pid is not None else None,
                            serial=item.serial_number or None))
    return sorted(records, key=lambda r: r['port'])


def matches(rule, device):
    return bool(rule) and all(device.get(key) == value for key, value in rule.items())


def scan(profiles, devices=None):
    devices = enumerate_ports() if devices is None else devices
    rows = []
    for p in profiles:
        rule = p.get('board_config', {}).get('usb')
        candidates = [device['port'] for device in devices if matches(rule, device)]
        state = ('unconfigured' if not rule else 'missing' if not candidates else
                 'matched' if len(candidates) == 1 else 'ambiguous')
        rows.append(dict(profile_id=p['id'], name=p['name'], state=state, ports=candidates))
    return dict(devices=devices, matches=rows)


def confirm_port(profile, port, previous=None):
    _line(port, 'port')
    rule = profile.get('board_config', {}).get('usb')
    found = [device for device in enumerate_ports() if device['port'] == port]
    if len(found) != 1 or not matches(rule, found[0]) or (previous is not None and previous != found[0]):
        raise ValueError('设备已变化或与档案不匹配，请重新扫描')
    return port
