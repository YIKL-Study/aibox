"""One-shot Linux commands; persistent shells belong to GUI/CLI session SSH sessions."""
import json
from pathlib import Path


def register_parser(sub):
    parser = sub.add_parser('linux', help='Linux 开发板 SSH/SFTP/日志/诊断与部署批处理')
    parser.add_argument('operation', choices=('probe', 'exec', 'list', 'stat', 'upload', 'download', 'mkdir', 'logs', 'diagnostics', 'batch'))
    parser.add_argument('--connection', default='{}', help='SSH 连接 JSON；凭据用 password_env/passphrase_env 指定')
    parser.add_argument('--parameters', default='{}', help='操作参数 JSON；batch 提供 operations 数组')
    parser.add_argument('--project', help='工程路径，解析本地相对路径；不自动连接工程中的其他设备')


def run(args):
    from aibox.core.process_tools import ToolScope
    from aibox.core.linux_tools import execute, LinuxFailure
    from aibox.core.workspace import Project
    scope = ToolScope()
    try:
        project = Project.open(args.project) if args.project else None
        connection = json.loads(args.connection)
        if not connection and project:
            connection = project.settings().get('linux', {}).get('connection', {})
        result = execute(args.operation, connection, json.loads(args.parameters),
                         base_dir=project.path.parent if project else Path.cwd(),
                         cancel=scope.cancel, register=scope.register)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except LinuxFailure as exc:
        print(json.dumps(exc.result, ensure_ascii=False, indent=2))
        return 1
    except KeyboardInterrupt:
        print(json.dumps(dict(status='cancelled', error='用户中断；未自动重试，远端进程可能仍在运行'), ensure_ascii=False))
        return 130
    except Exception as exc:
        print(json.dumps(dict(status='failed', error=str(exc)), ensure_ascii=False))
        return 1
    finally:
        scope.close()
