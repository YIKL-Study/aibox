import json
import sys
from aibox.core.protocol import OPERATIONS,execute


def register_parser(sub):
    root=sub.add_parser('protocol',help='声明式协议编解码、字节流、样例与本地录制回放（不发送）')
    root.add_argument('operation',choices=OPERATIONS)
    root.add_argument('--data',default='',help='HEX 或 replay JSONL；文件路径放在 parameters')
    root.add_argument('--parameters',default='{}',help='参数 JSON：template/template_path 以及操作参数')


def run(args):
    try:
        result=execute(args.operation,args.data,json.loads(args.parameters))
        print(json.dumps(result,ensure_ascii=False,allow_nan=False))
        return 1 if args.operation=='test' and not result['passed'] else 0
    except (ValueError,TypeError,KeyError,OSError,OverflowError) as exc:
        print(str(exc),file=sys.stderr);return 1
