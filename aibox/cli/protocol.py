import json
import sys
from aibox.core.protocol import OPERATIONS,execute


def register_parser(sub):
    root=sub.add_parser('protocol',help='本地协议分析、编解码、字节流、样例与录制回放（不发送）')
    root.add_argument('operation',choices=OPERATIONS)
    root.add_argument('--data',default='',help='HEX 或录制 JSONL，analyze 可用 --input 读取文件')
    root.add_argument('--parameters',default='{}',help='参数 JSON，分析可用 path、filters 或 frame_size')
    root.add_argument('--input', help='analyze 读取逐行 HEX 或录制 JSONL')
    root.add_argument('--output', help='analyze 导出所有样本均通过的新模板文件')
    root.add_argument('--frame-size', type=int, help='仅用于录制数据，按固定字节数拼帧')
    root.add_argument('--direction', choices=['TX','RX'], help='仅分析指定方向的录制')
    root.add_argument('--channel', help='仅分析指定通道的录制')
    root.add_argument('--source', help='仅分析指定来源的录制')


def run(args):
    try:
        params = json.loads(args.parameters)
        if not isinstance(params, dict):
            raise ValueError('parameters 须为 JSON 对象')
        filters = {key: getattr(args, key) for key in ('source', 'channel', 'direction') if getattr(args, key)}
        options = {'path': args.input, 'frame_size': args.frame_size, 'filters': filters or None}
        for key, value in options.items():
            if value is not None:
                if key in params or args.operation != 'analyze':
                    raise ValueError('请只在 analyze 中指定一次 ' + key)
                params[key] = value
        if args.output and args.operation != 'analyze':
            raise ValueError('仅 analyze 支持 --output')
        result=execute(args.operation,args.data,params)
        if args.output:
            from aibox.core.resources import write_outputs
            if not result['verification']['passed']:
                print(json.dumps(result, ensure_ascii=False, allow_nan=False))
                raise ValueError('未找到能逐帧通过的模板，请检查异常样本和帧边界')
            body = json.dumps(result['template'], ensure_ascii=False, indent=2, allow_nan=False)
            write_outputs({args.output: (body + '\n').encode('utf8')})
            result['output'] = args.output
        print(json.dumps(result,ensure_ascii=False,allow_nan=False))
        return 1 if args.operation=='test' and not result['passed'] else 0
    except (ValueError,TypeError,KeyError,OSError,OverflowError) as exc:
        print(str(exc),file=sys.stderr);return 1
