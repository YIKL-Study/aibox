"""USB HID CLI. VID and PID are hexadecimal. Report length excludes the ID."""
import json
import sys

from aibox.core import usb_hid


def _number(value):
    return int(value, 16 if value.lower().startswith('0x') else 10)


def register_parser(sub):
    root = sub.add_parser('hid', help='USB HID 调试、报告预览和收发')
    subs = root.add_subparsers(dest='hid_action', required=True)
    labels = ('枚举调试接口', '仅离线预览输出字节', '接收输入报告', '发送输出报告',
              '在同一接口写入后接收一次', '读取 Feature Report', '发送 Feature Report')
    for name, label in zip(usb_hid.ACTIONS, labels):
        parser = subs.add_parser(name, help=label, description=label)
        if name != 'preview':
            parser.add_argument('--device', help='hid list 返回的接口编号')
            parser.add_argument('--vid', help='十六进制 VID')
            parser.add_argument('--pid', help='十六进制 PID')
            parser.add_argument('--serial', help='设备序列号')
            parser.add_argument('--interface', type=int)
        if name == 'list':
            continue
        parser.add_argument('--report-id', type=_number, help='十进制或 0x 前缀，默认为 0')
        parser.add_argument('--length', type=int, help='数据区字节数，不含 ID，读取时表示上限')
        if name != 'preview':
            parser.add_argument('--timeout-ms', type=int, help='接收总时限，默认 2000 毫秒')
        if name in usb_hid.WRITES or name == 'preview':
            parser.add_argument('--hex', required=True, help='仅填数据区，不含 ID')
            parser.add_argument('--pad', action='store_true', help='明确允许不足时末尾补零')
        if name == 'read':
            parser.add_argument('--count', type=int, help='报告数 1 至 128')
        if name == 'exchange':
            parser.add_argument('--input-id', type=_number, help='响应 ID，默认与输出一致')
            parser.add_argument('--input-length', type=int, help='响应数据区上限，默认与输出一致')


def run(args):
    p = {k: v for k, v in vars(args).items() if k in usb_hid.FIELDS and v is not None}
    p['action'] = args.hid_action
    try:
        result = usb_hid.execute(p)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (ValueError, RuntimeError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
