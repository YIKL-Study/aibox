"""Modbus 一次性读写 CLI，明确区分读写，不自动重试或广播写入。"""
from aibox.core.app_paths import default_logs

import json
import sys
from aibox.core.modbus import ModbusClient, decode_registers
from aibox.core.log_writer import LogWriter


def integer(text):
    try:
        return int(text, 0)
    except ValueError:
        return int(text, 10)


def register_parser(sub):
    root = sub.add_parser('modbus', help='Modbus RTU/TCP 主站，单次显式读写（JSON）')
    actions = root.add_subparsers(dest='modbus_action', required=True)
    for action, functions in (('read', [1, 2, 3, 4]), ('write', [5, 6, 15, 16])):
        parser = actions.add_parser(action)
        parser.add_argument('--mode', choices=['tcp', 'rtu'], default='tcp')
        parser.add_argument('--host', default='127.0.0.1')
        parser.add_argument('--tcp-port', type=int, default=502)
        parser.add_argument('--port', default='')
        parser.add_argument('--baud', type=int, default=9600)
        parser.add_argument('--parity', choices=['N', 'E', 'O'], default='E')
        parser.add_argument('--stopbits', type=int, choices=[1, 2], default=1)
        parser.add_argument('--timeout', type=float, default=2)
        parser.add_argument('--unit', type=int, default=1)
        parser.add_argument('--function', type=int, choices=functions, default=3 if action == 'read' else 6)
        parser.add_argument('--address', type=integer, required=True, help='不自动解释 40001；0/1 基准由 --address-base 指定')
        parser.add_argument('--address-base', type=int, choices=[0, 1], default=0)
        parser.add_argument('--log-dir', default=default_logs())
        if action == 'read':
            parser.add_argument('--count', type=int, default=1)
            parser.add_argument('--data-type', choices=['u16', 'i16', 'u32', 'i32', 'f32'], default='u16')
            parser.add_argument('--byte-order', choices=['big', 'little'], default='big')
            parser.add_argument('--word-order', choices=['big', 'little'], default='big')
            parser.add_argument('--scale', type=float, default=1)
            parser.add_argument('--offset', type=float, default=0)
        else:
            parser.add_argument('--values', required=True, help='逗号分隔的原始整数，线圈 0/1，不应用比例换算')


def run(args):
    writer, client = None, None
    try:
        from aibox.core.modbus import build_request
        values = [integer(value.strip()) for value in args.values.split(',')] if args.modbus_action == 'write' else None
        count = args.count if args.modbus_action == 'read' else 1
        build_request(args.function, args.address, count, values, args.address_base)
        if args.modbus_action == 'read':
            interpretation = dict(data_type=args.data_type, byte_order=args.byte_order, word_order=args.word_order, scale=args.scale, offset=args.offset)
            decode_registers([], **interpretation)
            if args.function in (3, 4) and args.data_type in ('u32', 'i32', 'f32') and count % 2:
                raise ValueError('32 位数值需要偶数个寄存器')
        writer = LogWriter(args.log_dir)
        client = ModbusClient(mode=args.mode, host=args.host, tcp_port=args.tcp_port, port=args.port,
                              baud=args.baud, parity=args.parity, stopbits=args.stopbits, timeout=args.timeout, logger=writer.push)
        client.connect()
        result = client.execute(args.unit, args.function, args.address, count, values, args.address_base)
        if args.modbus_action == 'read' and args.function in (3, 4):
            result['decoded_values'] = decode_registers(result['values'], **interpretation)
            result['interpretation'] = interpretation
        writer.push('MODBUS', json.dumps(result, ensure_ascii=False, allow_nan=False))
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 0
    except (OSError, ValueError, TypeError) as exc:
        if writer is not None:
            writer.push('MODBUS', json.dumps(dict(error=str(exc)), ensure_ascii=False))
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        if client is not None:
            client.close()
        if writer is not None:
            writer.close()
