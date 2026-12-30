
from aibox.core.app_paths import default_logs
import json
import sqlite3
import sys
from aibox.core.esp import CHIPS, BEFORE, AFTER, run_esp
from aibox.core.log_writer import LogWriter


def register_parser(sub):
    root = sub.add_parser('esp', help='esptool 4.x ESP 固件工具')
    actions = root.add_subparsers(dest='esp_action', required=True)
    for action in ('detect', 'flash', 'verify', 'erase'):
        parser = actions.add_parser(action)
        parser.add_argument('--port', required=True)
        parser.add_argument('--chip', choices=CHIPS, default='auto')
        parser.add_argument('--baud', type=int, default=460800)
        parser.add_argument('--before', choices=BEFORE, default='default_reset')
        parser.add_argument('--after', choices=AFTER, default='hard_reset')
        if action == 'flash':
            parser.add_argument('--board', default='', help='板卡编号')
            parser.add_argument('--record-id', type=int, help='整组重烧历史记录中的所有 BIN 和地址')
            parser.add_argument('--confirm', action='store_true', help='确认重烧历史固件')
        parser.add_argument('--file', action='append', nargs=2, metavar=('ADDRESS', 'BIN'), default=[])
        parser.add_argument('--limit-mb', type=int, default=16)
        parser.add_argument('--no-verify', action='store_true')
        parser.add_argument('--timeout', type=int, default=600)
        parser.add_argument('--log-dir', default=default_logs())


def run(args):
    writer = None
    try:
        writer = LogWriter(args.log_dir)
        def log(text):
            writer.push('ESP', text.replace('\n', '\\n').replace('\r', '\\r'))
        result = run_esp(args.esp_action, args.port, [(int(address, 0), path) for address, path in args.file], args.chip,
                         args.baud, args.before, args.after, not args.no_verify, args.limit_mb * 1024 ** 2, output=log, timeout=args.timeout,
                         board_id=getattr(args, 'board', ''), record_id=getattr(args, 'record_id', None),
                         confirm=getattr(args, 'confirm', False))
        print(json.dumps(result, ensure_ascii=False)); return 0
    except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr); return 1
    finally:
        if writer is not None:
            writer.close()
