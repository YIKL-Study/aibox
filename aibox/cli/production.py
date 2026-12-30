import json
import sys
from aibox.core.release_tools import execute,run_unit


def register_parser(sub):
    parser=sub.add_parser('production',help='固件清单与显式逐台任务（JSON 参数）')
    parser.add_argument('operation',choices=['build','verify','run']);parser.add_argument('--parameters',default='{}')


def run(args):
    try:
        if len(args.parameters)>1024**2:raise ValueError('参数 JSON 上限 1 MiB')
        p=json.loads(args.parameters)
        value=run_unit(**p) if args.operation=='run' else execute(args.operation,p)
        print(json.dumps(value,ensure_ascii=True,allow_nan=False));return 1 if args.operation=='run' and value['status']!='passed' else 0
    except (OSError,ValueError,TypeError,KeyError) as exc:print(str(exc),file=sys.stderr);return 1
