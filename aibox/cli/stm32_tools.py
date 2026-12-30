"""CLI bridge. GDB uses one explicit connection per batch; CLI session/GUI retain sessions."""
from aibox.core.app_paths import default_logs

import json
import sys
from pathlib import Path


def register_parser(sub):
    for name, choices, help_text in (
        ('build', ('inspect', 'run'), '固件编译/构建计划与产物'),
        ('crash', ('inspect', 'symbolize', 'fault'), 'ELF 地址与 Cortex-M 故障定位'),
        ('context', ('collect',), '统一调试快照'),
        ('net', ('inspect', 'dns', 'tcp'), '本机网络、DNS 与 TCP 诊断'),
        ('gdb', ('run',), 'GDB/MI 批处理（GUI/CLI session 支持持久会话）'),
    ):
        parser = sub.add_parser(name, help=help_text)
        parser.add_argument('operation', choices=choices)
        parser.add_argument('--parameters', default='{}', help='参数 JSON；见 STM32 工具文档/--help')
        parser.add_argument('--project', help='绑定 .aibox.json 工程，路径相对于工程目录')
        parser.add_argument('--log-dir', default=default_logs())


def run(args):
    try:
        from aibox.core.stm32_tools import execute, gdb_batch
        if len(args.parameters) > 1024 ** 2:
            raise ValueError('参数最多 1 MiB')
        p = json.loads(args.parameters)
        if not isinstance(p, dict):
            raise ValueError('参数须为 JSON 对象')
        project = None
        if args.project:
            from aibox.core.workspace import Project
            project = Project.open(args.project)
        base = project.path.parent if project else Path.cwd()
        logs = project.log_dir if project else args.log_dir
        if args.command == 'gdb':
            result = gdb_batch(p, base_dir=base)
        else:
            result = execute('network' if args.command == 'net' else args.command, args.operation, p,
                             base_dir=base, log_dir=logs, project=project.path if project else None)
        print(json.dumps(result, ensure_ascii=True, allow_nan=False))
        return 1 if result.get('status') in ('failed', 'timeout', 'cancelled') or result.get('connected') is False else 0
    except KeyboardInterrupt:
        print('操作已中断，已请求释放本次进程/会话', file=sys.stderr)
        return 130
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, TimeoutError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
