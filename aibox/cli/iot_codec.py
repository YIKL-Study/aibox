"""CLI for local Matter TLV / CBOR conversions."""
import json
import sys
from aibox.core.iot_codec import FORMATS, OPERATIONS, MAX_JSON, execute


def register_parser(sub):
    parser = sub.add_parser('codec', help='Matter TLV / CBOR 离线编解码、字节位置和类型 JSON')
    parser.add_argument('format', choices=FORMATS)
    parser.add_argument('operation', choices=OPERATIONS)
    parser.add_argument('--data', default='', help='解码输入 HEX')
    parser.add_argument('--parameters', default='{}', help='JSON: document 或 json、path（二进制输入文件）、sequence')


def run(args):
    try:
        if len(args.parameters)>MAX_JSON: raise ValueError('参数 JSON 限制 4 MiB 字符')
        result = execute(args.format, args.operation, args.data, json.loads(args.parameters))
        # Escaped JSON remains lossless on Windows redirected cp1252/GBK streams
        # and on ASCII terminals; clients recover Unicode with json.loads.
        print(json.dumps(result, ensure_ascii=True, allow_nan=False))
        return 0
    except (ValueError, TypeError, KeyError, OSError, OverflowError, RecursionError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
