import json
import sys
from aibox.core.debug_tools import OPERATIONS,execute


def register_parser(sub):
    parser=sub.add_parser('debug',help='TCP SCPI / RTT 桥接采集 / 原始 ITM 解码')
    parser.add_argument('operation',choices=OPERATIONS);parser.add_argument('--parameters',default='{}')


def run(args):
    try:
        if len(args.parameters)>4*1024**2:raise ValueError('参数过大')
        print(json.dumps(execute(args.operation,json.loads(args.parameters)),ensure_ascii=True,allow_nan=False));return 0
    except (ValueError,TypeError,OSError,OverflowError) as exc:print(str(exc),file=sys.stderr);return 1
