"""数据工具 CLI，输出 JSON，错误返回非零状态。"""
import json
import sys

from aibox.core.data_tools import (
    CRC_PRESETS, HASH_ALGORITHMS, calculate_check, convert_bytes, convert_integer,
    hash_data, hash_file, parse_hex,
)


def register_parser(sub):
    parser = sub.add_parser('data', help='进制、字节转换、校验与哈希（JSON）')
    actions = parser.add_subparsers(dest='data_action', required=True)
    integer = actions.add_parser('integer', help='进制与补码转换')
    integer.add_argument('--value', required=True)
    integer.add_argument('--base', type=int, choices=[2, 8, 10, 16], default=10)
    integer.add_argument('--width', type=int, choices=[8, 16, 32, 64], default=32)
    integer.add_argument('--signed', action='store_true')
    byte = actions.add_parser('bytes', help='文本、HEX、整数/浮点数转换')
    byte.add_argument('--value', required=True)
    byte.add_argument('--mode', choices=['text', 'hex', 'number'], default='text')
    byte.add_argument('--encoding', default='utf-8')
    byte.add_argument('--type', dest='number_type', choices=['u8', 'i8', 'u16', 'i16', 'u32', 'i32', 'u64', 'i64', 'f32', 'f64'], default='u32')
    byte.add_argument('--endian', choices=['little', 'big'], default='little')
    check = actions.add_parser('check', help='CRC/SUM8/XOR8/LRC；custom 参数用正常形式多项式')
    check.add_argument('--value', required=True)
    check.add_argument('--mode', choices=['text', 'hex'], default='hex')
    check.add_argument('--algorithm', choices=list(CRC_PRESETS) + ['SUM8', 'XOR8', 'LRC', 'custom'], default='CRC-16/MODBUS')
    check.add_argument('--width', type=int, choices=[8, 16, 32], default=16)
    check.add_argument('--poly', type=lambda v: int(v, 0))
    check.add_argument('--init', type=lambda v: int(v, 0), default=0)
    check.add_argument('--xorout', type=lambda v: int(v, 0), default=0)
    check.add_argument('--refin', action='store_true')
    check.add_argument('--refout', action='store_true')
    digest = actions.add_parser('hash', help='文本或文件的流式哈希')
    source = digest.add_mutually_exclusive_group(required=True)
    source.add_argument('--text')
    source.add_argument('--file')
    digest.add_argument('--algorithm', choices=HASH_ALGORITHMS, default='sha256')


def run(args):
    try:
        if args.data_action == 'integer':
            result = convert_integer(args.value, args.base, args.width, args.signed)
        elif args.data_action == 'bytes':
            result = convert_bytes(args.value, args.mode, args.encoding, args.number_type, args.endian)
        elif args.data_action == 'check':
            custom = {}
            if args.algorithm == 'custom':
                if args.poly is None:
                    raise ValueError('自定义 CRC 必须提供 --poly（正常形式，不含最高项）')
                custom = dict(width=args.width, poly=args.poly, init=args.init,
                              refin=args.refin, refout=args.refout, xorout=args.xorout)
            data = parse_hex(args.value) if args.mode == 'hex' else args.value.encode('utf-8')
            result = calculate_check(data, args.algorithm, **custom)
        else:
            result = hash_file(args.file, args.algorithm) if args.file is not None else hash_data(args.text.encode('utf-8'), args.algorithm)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 0
    except (ValueError, OSError, LookupError, TypeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
