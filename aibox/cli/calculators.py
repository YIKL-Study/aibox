"""工程计算 CLI，与 GUI 共享参数目录与计算逻辑。"""
import json
import sys

from aibox.core.calculator_catalog import CALCULATORS, parse_parameters


def register_parser(sub):
    root = sub.add_parser('calc', help='嵌入式工程计算（JSON，输入单位见各参数说明）')
    actions = root.add_subparsers(dest='calculator', required=True)
    for key, (label, _, fields) in CALCULATORS.items():
        parser = actions.add_parser(key, help=label, description=label)
        for name, text, default, kind in fields:
            parser.add_argument('--' + name.replace('_', '-'), default=default,
                                choices=kind if isinstance(kind, tuple) else None,
                                help='%s（默认 %s）' % (text, default or '无'))


def run(args):
    try:
        params = parse_parameters(args.calculator, vars(args))
        result = CALCULATORS[args.calculator][1](**params)
        print(json.dumps(dict(calculator=args.calculator, parameters=params, result=result), ensure_ascii=True, allow_nan=False))
        return 0
    except (ValueError, OverflowError, ZeroDivisionError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
