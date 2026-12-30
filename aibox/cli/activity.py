"""Local activity inspection and one-shot command tracking."""
import json
from pathlib import Path
import sys

from aibox.core.app_paths import default_logs
from aibox.core.collaboration import Activity, device_owners, export_context, history


def register_parser(sub):
    parser = sub.add_parser('activity', help='查看本机协作记录、导出调试上下文')
    actions = parser.add_subparsers(dest='activity_action', required=True)
    listing = actions.add_parser('list', help='本用户操作记录及活动会话')
    listing.add_argument('--limit', type=int, default=100)
    export = actions.add_parser('export', help='只保存到本地新 JSON 文件')
    export.add_argument('--output', required=True, type=Path)
    export.add_argument('--job-id', help='仅导出指定会话任务的记录与日志')
    export.add_argument('--include-logs', action='store_true', help='包含最近最多 100 行串口日志，分享前请人工检查')
    for action in (listing, export):
        scope = action.add_mutually_exclusive_group()
        scope.add_argument('--project', type=Path)
        scope.add_argument('--log-dir', type=Path)


def run(args):
    from aibox.cli.session import list_sessions
    from aibox.core.workspace import Project
    try:
        project = Project.open(args.project) if args.project else None
        root = project.log_dir if project else args.log_dir
        if args.activity_action == 'list':
            sessions = [s for s in list_sessions()
                        if (root is None or root.resolve() == Path(s['log_dir']))
                        and (not project or s['project'] == str(project.path))]
            result = dict(events=history(root, args.limit, args.project), sessions=sessions,
                          devices=device_owners(root, args.project))
        else:
            result = dict(output=export_context(args.output, root or default_logs(), project=project,
                                                include_logs=args.include_logs, job_id=args.job_id))
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1


def track(args, handler):
    if args.command in ('read', 'stats', 'where', 'timeline', 'session', 'activity', 'task', 'update'):
        return handler(args)
    event = Activity('cli', args.command, getattr(args, 'log_dir', None) or default_logs(),
                             port=getattr(args, 'port', None), gui_pid=getattr(args, 'pid', None))
    if args.command in ('ctrl', 'send', 'device'):
        args.activity = event
    status = 'failed'
    try:
        rc = handler(args)
        if rc == 0:
            status = 'passed'
        return rc
    finally:
        event.finish(status)
