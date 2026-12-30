"""Serial parameter checks shared by the CLI, GUI and automation runner."""


def check_baud(baud):
    if type(baud) is not int or not 1 <= baud <= 10_000_000:
        raise ValueError('波特率须为 1–10000000 的整数')
    return baud


def bridge_baud(value):
    # Previous GUI controls encoded the combo box value as a decimal string.
    if value is None or value == '':
        return None
    if isinstance(value, str) and value.strip().isdecimal():
        value = int(value)
    return check_baud(value)


def framing(settings):
    """Normalize portable project fields for SerialReader.open_port."""
    if not isinstance(settings, dict) or set(settings) - {'databits', 'stopbits', 'parity'}:
        raise ValueError('serial_params 只支持 databits、stopbits、parity')
    try:
        return dict(databits={'7': 7, '8': 8}[str(settings.get('databits', 8))],
                    stopbits={'1': 1, '1.5': 1.5, '2': 2}[str(settings.get('stopbits', 1))],
                    parity={'None': 'N', 'Even': 'E', 'Odd': 'O'}[settings.get('parity', 'None')])
    except (TypeError, KeyError):
        raise ValueError('串口参数须为 7/8 位，1/1.5/2 个停止位，None/Even/Odd 校验') from None


def confirm_framing(connection, expected):
    """Verify the driver's reported configuration when the adapter exposes it."""
    get_settings = getattr(connection, 'get_settings', None)
    actual = get_settings() if callable(get_settings) else None
    if not isinstance(actual, dict):
        return
    for key, value in expected.items():
        field = 'bytesize' if key == 'databits' else key
        if field in actual and actual[field] != value:
            raise ValueError(f'串口驱动返回的 {field} 与要求不一致，期望 {value}，实际 {actual[field]}')


def serial_payload(params):
    """Parse a literal or resolved task payload exactly as it will be sent."""
    from aibox.core.checksum import append_checksum
    from aibox.core.data_tools import parse_hex
    from aibox.core.serial_tx import MAX_FRAME_BYTES

    if len({'text', 'hex', 'hex_from'} & params.keys()) > 1:
        raise ValueError('串口 text、hex、hex_from 互斥')
    for key in ('text', 'hex'):
        if key in params and not isinstance(params[key], str):
            if params[key] is None:
                raise ValueError(f'串口 {key} 为空或已脱敏，请核对并重新填写指令')
            raise ValueError(f'串口 {key} 须为文本')
    if type(params.get('crlf', False)) is not bool:
        raise ValueError('串口 crlf 须为布尔值')
    if 'ending' in params and ('crlf' in params or params['ending'] not in ('none', 'lf', 'crlf')):
        raise ValueError('ending 须为 none、lf 或 crlf，与 crlf 互斥')
    checksum = params.get('checksum')
    if checksum is not None and not isinstance(checksum, str):
        raise ValueError('串口 checksum 须为校验算法名称')
    data = parse_hex(params['hex']) if 'hex' in params else params.get('text', '').encode('utf-8')
    ending = params.get('ending', 'crlf' if params.get('crlf') else 'none')
    data += {'none': b'', 'lf': b'\n', 'crlf': b'\r\n'}[ending]
    data = append_checksum(data, checksum)
    if len(data) > MAX_FRAME_BYTES:
        raise ValueError('串口单次数据不能超过 1 MiB')
    if not data and 'hex_from' not in params and not (params.get('expect') or params.get('capture_s')):
        raise ValueError('串口步骤须提供发送数据或指定 expect / capture_s 接收数据')
    return data


def validate_serial(params, *, allow_bindings):
    port = params.get('port')
    if not isinstance(port, str) or not port.strip() or '\x00' in port:
        raise ValueError('串口 port 须为非空串口名')
    if not allow_bindings and port.startswith('@device.'):
        raise ValueError('请先解析设备档案中的串口绑定')
    baud = params.get('baud', 115200)
    if not (allow_bindings and baud == '@device.baud'):
        check_baud(baud)
    expect = params.get('expect')
    if 'serial_params' in params:
        framing(params['serial_params'])
    if params.get('match', 'contains') not in ('line', 'contains'):
        raise ValueError('匹配方式须为 line 或 contains')
    if params.get('match') == 'line' and (not isinstance(expect, str) or not expect or '\r' in expect or '\n' in expect):
        raise ValueError('整行匹配须提供不含换行符的 expect')
    if expect is not None and (not isinstance(expect, str) or not expect):
        raise ValueError('expect 须为非空文本')
    if expect:
        try:
            expect.encode('utf-8')
        except UnicodeEncodeError as exc:
            raise ValueError('expect 须为有效的 UTF-8 文本') from exc
    timeout, capture = params.get('timeout', 3), params.get('capture_s', 0)
    if (type(timeout) not in (int, float) or not 0.05 <= timeout <= 60 or
            type(capture) not in (int, float) or not 0 <= capture <= timeout):
        raise ValueError('串口超时 0.05–60 秒，capture_s 不超过超时')
    serial_payload(params)
