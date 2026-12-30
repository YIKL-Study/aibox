"""固件文件 CLI；所有地址支持 0x 前缀，结束地址为不包含的上界。"""
import json
import sys

from aibox.core.firmware import load_image, merge_images, write_image, preview, compare_images, validate_operation_range
from aibox.core.data_tools import hash_file


def register_parser(sub):
    root = sub.add_parser('firmware', help='BIN / Intel HEX 文件工具（JSON）')
    actions = root.add_subparsers(dest='firmware_action', required=True)
    inspect = actions.add_parser('inspect', help='检查文件、地址段与分页 HEX/ASCII 预览')
    inspect.add_argument('input')
    inspect.add_argument('--base', type=lambda value: int(value, 0), default=0x08000000)
    inspect.add_argument('--address', type=lambda value: int(value, 0))
    inspect.add_argument('--size', type=int, default=256)
    for name in ('convert', 'crop', 'fill', 'merge'):
        parser = actions.add_parser(name, help='转换 / 裁剪 / 填充 / 合并为新文件')
        if name == 'merge':
            parser.add_argument('inputs', nargs='+')
            parser.add_argument('--base', type=lambda value: int(value, 0), action='append', default=[], help='依输入顺序逐个指定 BIN 基址（HEX 对应项忽略）')
        else:
            parser.add_argument('input')
            parser.add_argument('--base', type=lambda value: int(value, 0), default=0x08000000)
        parser.add_argument('--out', required=True)
        parser.add_argument('--format', choices=['bin', 'hex'])
        parser.add_argument('--start', type=lambda value: int(value, 0), required=name in ('crop', 'fill'))
        parser.add_argument('--end', type=lambda value: int(value, 0), required=name in ('crop', 'fill'))
        parser.add_argument('--fill-byte', type=lambda value: int(value, 0), default=255)
    compare = actions.add_parser('compare', help='按地址比较，空洞与实际 FF 数据视为不同')
    compare.add_argument('left')
    compare.add_argument('right')
    compare.add_argument('--left-base', type=lambda value: int(value, 0), default=0x08000000)
    compare.add_argument('--right-base', type=lambda value: int(value, 0), default=0x08000000)


def run(args):
    try:
        action = args.firmware_action
        if action == 'compare':
            result = compare_images(load_image(args.left, args.left_base), load_image(args.right, args.right_base))
        else:
            if action == 'merge':
                if args.base and len(args.base) != len(args.inputs):
                    raise ValueError('--base 数量须与输入文件数量一致，或全部省略')
                bases = args.base or [0x08000000] * len(args.inputs)
                image = merge_images([load_image(path, base) for path, base in zip(args.inputs, bases)])
            else:
                image = load_image(args.input, args.base)
            if action == 'inspect':
                result = image.info()
                result['sha256'] = hash_file(args.input)['digest']
                result['preview'] = preview(image, args.address, args.size)
            else:
                validate_operation_range(image, action, args.start, args.end)
                result = write_image(image, args.out, args.format, args.start, args.end, args.fill_byte, action == 'fill')
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, ValueError, TypeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
