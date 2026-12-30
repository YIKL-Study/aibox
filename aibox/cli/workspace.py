"""工程文件的独立 CLI；不会连接设备或切换正在运行的 GUI。"""
import json
import sys
from pathlib import Path

from aibox.core.workspace import Project, resolve_settings_paths


def register_parser(sub):
    root = sub.add_parser('project', help='创建、检查、导出工程文件（不控制 GUI）')
    actions = root.add_subparsers(dest='project_action', required=True)
    info = actions.add_parser('info', help='检查工程、解析固件与日志路径')
    info.add_argument('path')
    create = actions.add_parser('create', help='创建新工程，可从旧 config.json 复制配置')
    create.add_argument('--out', required=True)
    create.add_argument('--name', required=True)
    create.add_argument('--config')
    export = actions.add_parser('export', help='导出工程配置，不复制固件或日志')
    export.add_argument('path')
    export.add_argument('--out', required=True)


def run(args):
    try:
        if args.project_action == 'create':
            settings = {}
            if args.config:
                with open(args.config, encoding='utf-8') as stream:
                    settings = json.load(stream)
                if not isinstance(settings, dict) or 'format' in settings:
                    raise ValueError('请选择旧版 config.json')
                settings = resolve_settings_paths(settings, Path(args.config).resolve().parent)
            project = Project.create(args.out, args.name, settings)
        else:
            project = Project.open(args.path)
            if args.project_action == 'export':
                project = project.export(args.out)
        print(json.dumps(dict(path=str(project.path), name=project.name, version=project.data['version'],
                              log_dir=str(project.log_dir), settings=project.settings()), ensure_ascii=False))
        return 0
    except (OSError, ValueError, TypeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
