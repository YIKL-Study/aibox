"""Manually check published aibox versions. No download or install command."""
import json

from aibox import __version__
from aibox.core import updates


def register_parser(sub):
    root = sub.add_parser('update', help='手动检查 aibox 正式版，不下载、不安装')
    root.add_argument('operation', choices=['check'], help='仅此命令访问公开仓库的 GitHub Releases')
    root.add_argument('--timeout', type=int, default=15, help='总时限 1–60 秒，默认 15 秒')


def run(args):
    try:
        result = updates.check(timeout=args.timeout)
    except (ValueError, OSError, RuntimeError) as exc:
        message = str(exc) if isinstance(exc, ValueError) else '更新检查无法完成，请检查本地运行环境。'
        details = exc.details if isinstance(exc, updates.UpdateError) else {}
        result = dict(status='error', current=__version__, code=getattr(exc, 'code', 'check'),
                      message=message, release_url=updates.RELEASES, **details)
    print(json.dumps(result, ensure_ascii=False))
    return int(result['status'] == 'error')
