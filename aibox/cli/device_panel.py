"""Read-only panel operations, with a separate explicit send through an existing GUI."""
import json
import sys


def register_parser(sub):
    parser = sub.add_parser('panel', help='设备控制面板校验、数据解码、预览指令和发送')
    parser.add_argument('operation', choices=['validate', 'decode', 'preview', 'send'])
    parser.add_argument('--input', required=True, help='面板 JSON 文件')
    parser.add_argument('--line', help='一行 JSON 或键值对')
    parser.add_argument('--id', help='控件 id')
    parser.add_argument('--value', help='滑块或数值框的值')
    parser.add_argument('--pid', type=int, help='已打开主串口的 GUI 进程')
    parser.add_argument('--port', help='已打开的主串口名称')
    parser.add_argument('--confirm', action='store_true', help='仅发送时明确确认')


def run(args):
    from aibox.core.device_panel import Panel
    try:
        panel = Panel.load(args.input)
        if args.operation == 'validate':
            result = dict(title=panel.config['title'], widgets=len(panel.widgets), fields=sorted(panel.fields))
        elif args.operation == 'decode':
            if not args.line:
                raise ValueError('请用 --line 指定数据')
            result = dict(values=panel.decode(args.line))
        else:
            data = panel.command(args.id, args.value)
            if args.operation == 'send':
                if not args.confirm or not args.pid or args.pid < 1 or not args.port:
                    raise ValueError('面板发送需要核对已打开的 --port、--pid，并指定 --confirm')
                from aibox.cli.serial_commands import send
                args.baud = args.text = args.expect = None
                args.timeout = 3.0
                args.crlf = False
                args.hex_data = data.hex(' ')
                return send(args)
            result = dict(id=args.id, hex=data.hex(' '), size=len(data))
        print(json.dumps(dict(sent=False, **result), ensure_ascii=False, allow_nan=False))
        return 0
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
