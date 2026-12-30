"""One-shot serial commands, with explicit GUI ownership and one JSON outcome."""
import json
import math
import sys
import time

from aibox.core.ai_bridge import request_gui
from aibox.core.runtime_info import select_gui_bridge
from aibox.core.serial_params import check_baud
from aibox.core.serial_reply import read_reply, send_result


def _output(result):
    print(json.dumps(result, ensure_ascii=False))
    if result['ok']:
        return 0
    print(result.get('error', '操作失败'), file=sys.stderr)
    return 1


def control(args):
    try:
        instance = select_gui_bridge(args.action, args.port, args.pid)
    except ValueError as exc:
        return _output(dict(ok=False, error=str(exc)))
    if hasattr(args, 'activity'):
        args.activity.bind_gui(instance)
    result = request_gui(instance, dict(cmd=args.action, port=args.port or '', baud=args.baud or ''))
    return _output(result)


def send(args):
    if args.baud is not None:
        try:
            check_baud(args.baud)
        except ValueError as exc:
            return _output(dict(ok=False, error=str(exc)))
    if not args.port.strip():
        return _output(dict(ok=False, error='串口名不能为空'))
    if args.expect == '':
        return _output(dict(ok=False, error='expect 须为非空文本'))
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        return _output(dict(ok=False, error='--timeout 须为正的有限秒数'))
    try:
        if args.hex_data is not None:
            data = bytes.fromhex(args.hex_data.replace('0x', '').replace('0X', '').replace(' ', ''))
        else:
            data = args.text.encode('utf-8')
    except ValueError:
        return _output(dict(ok=False, error=f'非法 HEX 输入: {args.hex_data}'))
    if args.crlf:
        data += b'\r\n'
    if not data:
        return _output(dict(ok=False, error='空内容不发送'))

    try:
        instance = select_gui_bridge('send', args.port, args.pid)
    except ValueError as exc:
        return _output(dict(ok=False, error=str(exc)))
    if instance is not None:
        if hasattr(args, 'activity'):
            args.activity.bind_gui(instance)
        result = request_gui(instance, dict(cmd='send', port=args.port, baud=args.baud, text=args.text or '',
                                            hex=args.hex_data or '', crlf=args.crlf,
                                            expect=args.expect or '', timeout=args.timeout))
        return _output(result)
    return _output(_send_direct(args, data))


def _send_direct(args, data):
    from aibox.core.log_writer import LogWriter, append_line
    from aibox.core.serial_reader import SerialReader

    started = time.monotonic()
    baud = args.baud if args.baud is not None else 115200
    try:
        ser = SerialReader.open_port(args.port, baud, timeout=min(.1, args.timeout))
    except Exception as exc:
        return dict(ok=False, error=f'打开串口 {args.port} 失败（可能被占用）: {exc}')
    try:
        written = ser.write(data)
        if written != len(data):
            return dict(ok=False, port=args.port, sent_bytes=written,
                        error=f'串口写入不完整：{written}/{len(data)} 字节，未自动重试')
        append_line(args.log_dir, 'TX', args.text if args.text else data.hex(' '))
        result = dict(ok=True, port=args.port, baud=baud, sent_bytes=written,
                      sent_hex=data.hex(' '), expected=args.expect, expected_found=None,
                      elapsed_s=None)
        if args.expect:
            matched, buf = read_reply(ser, args.expect, args.timeout,
                                      lambda chunk: append_line(args.log_dir, 'RX', LogWriter._to_text(chunk)))
            result['expected_found'] = matched
            result.update(elapsed_s=round(time.monotonic() - started, 3),
                          reply_text=buf.decode('utf-8', errors='replace'), reply_hex=buf.hex(' '))
        return send_result(result, args.expect)
    except (OSError, ValueError) as exc:
        return dict(ok=False, port=args.port, error=f'串口操作失败，未自动重试: {exc}')
    finally:
        ser.close()
