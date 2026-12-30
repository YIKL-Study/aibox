"""Offline CAN structured CLI."""
import json
import sys
from aibox.core.can_tools import OPERATIONS


def register_parser(sub):
    root=sub.add_parser('can',help='CAN/FD、J1939、DBC、离线日志与信号（不发送）')
    root.add_argument('operation',choices=OPERATIONS)
    root.add_argument('--data',default='',help='candump/JSONL 文本；大日志用 parameters.path')
    root.add_argument('--parameters',default='{}',help='操作参数 JSON；参见 aibox://can-guide / 开发文档')


def run(args):
    from aibox.core.can_tools import execute
    try:
        print(json.dumps(execute(args.operation,args.data,json.loads(args.parameters)),ensure_ascii=False,allow_nan=False));return 0
    except (ValueError,TypeError,KeyError,OSError,OverflowError) as exc:
        print(str(exc),file=sys.stderr);return 1
