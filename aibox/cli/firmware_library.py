"""Inspect local firmware versions without opening a programmer."""
import json
import sqlite3
import sys


def register_parser(sub):
    parser = sub.add_parser('library', help='固件版本库与烧录记录')
    actions = parser.add_subparsers(dest='library_action', required=True)
    add = actions.add_parser('add', help='保存固件副本')
    add.add_argument('path')
    add.add_argument('--label', default='')
    add.add_argument('--base', type=lambda value: int(value, 0), default=0x08000000)
    add.add_argument('--project', help='记录该本地 Git 工程当前的 HEAD')
    for name in ('list', 'history'):
        page = actions.add_parser(name)
        page.add_argument('--limit', type=int, default=200)
        page.add_argument('--offset', type=int, default=0)
        if name == 'history':
            page.add_argument('--board', default='')
    actions.add_parser('show', help='核对存档并读取元数据').add_argument('id')
    actions.add_parser('last', help='上一次读回校验成功的固件').add_argument('board')
    diff = actions.add_parser('diff', help='按实际地址比较历史版本')
    diff.add_argument('left')
    diff.add_argument('right')


def run(args):
    from aibox.core.firmware_library import Library, git_head
    try:
        library = Library()
        action = args.library_action
        if action == 'add':
            value = library.add(args.path, args.label, args.base, commit=git_head(args.project))
        elif action == 'show':
            with library.checked(args.id) as (_, value):
                pass
        elif action == 'diff':
            value = library.diff(args.left, args.right)
        elif action == 'last':
            value = library.last(args.board)
        else:
            if not 1 <= args.limit <= 1000 or args.offset < 0:
                raise ValueError('limit 需要 1–1000，offset 至少为 0')
            value = (library.versions(args.limit, args.offset) if action == 'list'
                     else library.history(args.board, args.limit, args.offset))
        print(json.dumps(value, ensure_ascii=False))
        return 0
    except (ValueError, OSError, sqlite3.Error, OverflowError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
