"""Read-only checks for task inputs, before starting any device operations."""
import os
from pathlib import Path

from aibox.core.debug_tools import count, number


def flash_options(p):
    """Check literals even when the task is still in the visual editor."""
    if 'board_id' in p:
        from aibox.core.firmware_library import short_text
        if not short_text(p['board_id'], '板卡编号'):
            raise ValueError('板卡编号不可为空')
    if 'firmware_path' in p:
        path = p['firmware_path']
        if not isinstance(path, str) or not path.strip() or '\0' in path:
            raise ValueError('固件路径不能为空')
        if not path.startswith(('@image.', '@device.')) and Path(path).suffix.lower() not in ('.bin', '.hex'):
            raise ValueError('固件须为 BIN 或 HEX 文件')
    if p.get('backend') in ('xmodem', 'ymodem') or 'startup' in p:
        if not isinstance(p.get('port'), str) or not p['port'].strip():
            raise ValueError('串口烧录或启动监听需要端口')
    if p.get('baud') != '@device.baud':
        count(p.get('baud', 115200), 1200, 2000000, '波特率')
    count(p.get('base', 0x08000000), 0, 2**32 - 1, 'BIN 基址')
    number(p.get('timeout', 300), 1, 3600, '烧录超时')
    if 'frequency' in p:
        if p.get('backend') != 'daplink':
            raise ValueError('仅 pyOCD 支持 SWD 频率')
        count(p['frequency'], 1, 100_000_000, 'SWD 频率 (Hz)')
    for field in ('probe_id', 'target'):
        if field in p and not isinstance(p[field], str):
            raise ValueError(field + ' 须为文本')


def _file(root, name):
    if not isinstance(name, str) or not name.strip() or name.startswith(('@image.', '@device.')):
        raise ValueError('文件路径为空或绑定尚未解析')
    path = (root / name).resolve()
    if not path.is_file():
        raise ValueError('找不到输入文件：' + str(path))
    return path


def _check_bindings(value):
    if isinstance(value, dict):
        for child in value.values():
            _check_bindings(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            _check_bindings(child)
    elif isinstance(value, str) and value.startswith(('@device.', '@image.', '@unit.', '@release.')):
        raise ValueError('任务包含未解析的设备或固件绑定')


def _inspect(kind, p, root, cancel):
    if kind != 'production':
        _check_bindings(p)
    if kind == 'build':
        from aibox.core.build_tools import build_plan
        options = dict(p.get('parameters', {}))
        if 'artifact' in p:
            options['artifact_patterns'] = [p['artifact']]
        number(options.get('timeout', 600), 1, 7200, '构建超时')
        plan = build_plan(p['operation'], options, root)
        if p['operation'] == 'run' and options.get('executable') and not plan['available']:
            raise ValueError(plan['missing'])
    elif kind == 'flash':
        from aibox.core.firmware import load_image
        if 'firmware_path' in p:
            load_image(_file(root, p['firmware_path']), p.get('base', 0x08000000), cancel)
        # firmware_from has no file yet. Freshness, size and SHA are checked at build/flash time.
    elif kind == 'esp':
        from aibox.core.esp import build_commands
        from aibox.core.firmware_library import short_text
        options = dict(p)
        short_text(options.pop('board_id', ''), '板卡编号')
        number(options.pop('timeout', 600), 1, 3600, 'ESP 超时')
        if type(options.get('verify', True)) is not bool:
            raise ValueError('ESP verify 须为布尔值')
        if 'files' in options:
            options['files'] = [(int(a, 0) if isinstance(a, str) else a, str(_file(root, path)))
                                for a, path in p['files']]
        build_commands(**options)
    elif kind == 'production':
        from aibox.core.release_tools import unit_task, validate_unit, verify
        _check_bindings({k: v for k, v in p.items() if k != 'document'})
        validate_unit(p['serial'], p['document'], p.get('allow_retest', False))
        release = verify(str(_file(root, p['manifest'])), root, cancel)
        bound = unit_task(p['document'], release['files'], p['serial'], release['firmware_version'])
        preflight(bound, root, cancel)
    elif kind == 'modbus':
        from aibox.core.modbus import ModbusClient, build_request, decode_registers
        client = ModbusClient(**{k: p[k] for k in ('mode', 'host', 'tcp_port', 'port', 'baud',
                                                      'parity', 'stopbits', 'timeout') if k in p})
        if client.mode == 'rtu' and not client.port.strip():
            raise ValueError('请选择 RTU 串口')
        if client.mode == 'rtu':
            count(p['unit'], 1, 247, 'RTU 站号')
        else:
            count(p['unit'], 0, 255, 'TCP 站号')
        build_request(**{k: p[k] for k in ('function', 'address', 'count', 'values', 'address_base') if k in p})
        if p['function'] in (3, 4):
            decode_registers([0] * p.get('count', 1), **{k: p[k] for k in (
                'data_type', 'byte_order', 'word_order', 'scale', 'offset') if k in p})
    elif kind == 'hid':
        from aibox.core.usb_hid import validate
        validate(p)
    elif kind == 'ble':
        from aibox.core.ble import timeout_value
        from aibox.core.data_tools import parse_hex
        if p['action'] not in ('write', 'notify', 'read') or 'text' in p and 'hex' in p:
            raise ValueError('BLE 操作或载荷不合法')
        if not isinstance(p['device'], str) or not p['device'].strip() or not p['characteristic']:
            raise ValueError('BLE 需要设备和特征')
        if 'expect' in p and (not isinstance(p['expect'], str) or not p['expect']):
            raise ValueError('BLE expect 须为非空文本')
        timeout_value(p.get('timeout', 10))
        timeout_value(p.get('seconds', 5))
        if p['action'] == 'write' or 'hex' in p or 'text' in p:
            data = parse_hex(p['hex']) if 'hex' in p else p.get('text', '').encode()
            count(len(data), 1, 1024**2, 'BLE 数据长度')
            if type(p.get('response', True)) is not bool:
                raise ValueError('BLE response 须为布尔值')
            if p.get('chunk_size') is not None:
                count(p['chunk_size'], 1, 512, 'BLE 分包字节数')
            number(p.get('interval_ms', 0), 0, 1000, 'BLE 分包间隔')
    elif kind == 'monitor' and 'input' in p:
        _file(root, p['input'])
    elif kind in ('http', 'mqtt_publish'):
        from aibox.core.network_tools import MQTTSession, http_options
        options = dict(p)
        for name in ('upload', 'ca_file'):
            if p.get(name):
                options[name] = str(_file(root, p[name]))
        if kind == 'http':
            env = options.pop('headers_env', {})
            if not isinstance(env, dict) or any(not isinstance(v, str) or v not in os.environ for v in env.values()):
                raise ValueError('HTTP 认证环境变量未配置')
            http_options(**options)
        else:
            password = options.pop('password_env', None)
            if password and password not in os.environ:
                raise ValueError('MQTT 密码环境变量未配置')
            MQTTSession.validate_publish(**{k: options.pop(k) for k in ('topic', 'payload', 'qos', 'retain')
                                            if k in options})
            MQTTSession(**options)  # Constructor only, never call connect().
    elif kind == 'snapshot':
        number(p.get('seconds', 600), 0, 86400, '切片时长')
        if p.get('seconds') == 0:
            raise ValueError('切片时长须大于 0')
        count(p.get('limit', 200), 1, 1000, '切片条数')
    elif kind == 'diagnose' and p.get('operation') == 'soak':
        number(p.get('seconds', 30), .05, 600, '离线检查秒数')
    elif kind == 'gdb':
        _file(root, p['elf'])
    elif kind == 'debug' and p.get('operation') == 'scpi':
        from aibox.core.debug_tools import validate_scpi
        validate_scpi(**p.get('parameters', {}))
    elif kind == 'protocol' and p.get('operation') == 'analyze':
        from aibox.core.protocol_analysis import prepare
        prepare(p.get('data', ''), p.get('parameters'), base_dir=root, cancel=cancel)
    elif kind in ('protocol', 'codec', 'debug', 'can', 'crash'):
        options = p.get('parameters', {})
        for name in ('path', 'template_path', 'dbc_path', 'elf'):
            if options.get(name):
                _file(root, options[name])


def preflight(document, base_dir, cancel=None):
    from aibox.core.automation import validate_task
    validate_task(document, allow_bindings=False)
    root = Path(base_dir).resolve()
    from aibox.core.task_flow import leaves
    for step in leaves(document['steps']):
        if cancel is not None and cancel.is_set():
            return  # TaskRunner.check records cancellation before dispatch.
        try:
            _inspect(step['type'], step.get('params', {}), root, cancel)
        except (OSError, ValueError, TypeError, AttributeError, OverflowError, KeyError) as exc:
            raise ValueError(f"步骤 {step['id']} 预检失败：{exc}") from exc
