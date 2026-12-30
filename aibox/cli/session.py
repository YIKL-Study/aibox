"""Explicitly owned local CLI sessions. No TCP port, automatic reconnect or replay."""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import threading
import time

from aibox.core.app_paths import default_logs

MAX_MESSAGE = 128 * 1024 * 1024


def register_parser(sub):
    parser = sub.add_parser('session', help='跨命令保持 BLE、SSH、GDB 和后台任务')
    actions = parser.add_subparsers(dest='session_action', required=True)
    start = actions.add_parser('start', help='创建本地会话，返回 session_id')
    start.add_argument('--log-dir', default=default_logs())
    start.add_argument('--project', help='绑定工程，使用工程日志目录')
    actions.add_parser('list', help='列出本用户的活动会话')
    actions.add_parser('stop', help='取消任务、断开连接并退出').add_argument('session_id')
    tools = actions.add_parser('tools', help='查看命令清单或单个操作的参数')
    tools.add_argument('operation', nargs='?')
    guide = actions.add_parser('guide', help='列出或读取离线操作指南')
    guide.add_argument('topic', nargs='?')
    call = actions.add_parser('call', help='在指定会话中执行一次操作，参数默认为空对象')
    call.add_argument('session_id')
    call.add_argument('operation')
    source = call.add_mutually_exclusive_group()
    source.add_argument('--args', help='JSON 参数对象')
    source.add_argument('--file', type=Path, help='UTF-8 JSON 参数文件')
    source.add_argument('--stdin', action='store_true', help='从标准输入读取 JSON 参数')


def _directory():
    root = Path(os.environ.get('LOCALAPPDATA', os.environ.get('APPDATA', Path.home())))
    return root / 'aibox' / 'sessions'


def _record(key):
    if not re.fullmatch('[a-f0-9]{32}', key):
        raise ValueError('无效的 session_id')
    return _directory() / (key + '.json')


def _address(key):
    # A short random filename also fits AF_UNIX on hosts with long home paths.
    if os.name == 'nt':
        return r'\\.\pipe\aibox-' + key
    return '/tmp/aibox-' + key + '.sock'


def _encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8')


def _read(path):
    from aibox.core.runtime_info import _pid_alive
    data = json.loads(path.read_text(encoding='utf-8'))
    if not _pid_alive(data['pid']):
        raise ValueError('会话已结束')
    return data


def _public(data):
    return {k: data[k] for k in ('session_id', 'pid', 'project', 'log_dir', 'version', 'base_dir')}


def start(args):
    key = secrets.token_hex(16)
    path = _record(key)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    command = [sys.executable]
    if not getattr(sys, 'frozen', False):
        command.extend(['-m', 'aibox'])
    command.extend(['--aibox-session-worker', key])
    settings = dict(project=args.project, log_dir=args.log_dir)
    options = (dict(creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
               if os.name == 'nt' else dict(start_new_session=True))
    # The worker inherits only the starting environment. No credentials in argv.
    env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT='1')
    child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, env=env, **options)
    try:
        with child.stdin:
            child.stdin.write(_encode(settings))
        until = time.monotonic() + 45
        while time.monotonic() < until:
            if path.exists():
                data = json.loads(path.read_text(encoding='utf-8'))
                if 'error' in data:
                    path.unlink(missing_ok=True)
                    raise ValueError(data['error'])
                return _public(data)
            if child.poll() is not None:
                raise RuntimeError('会话进程启动失败')
            time.sleep(.05)
        raise TimeoutError('会话启动超时')
    except BaseException:
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=10)
        path.unlink(missing_ok=True)
        raise


def _publish(path, value):
    temporary = path.with_suffix('.tmp')
    with os.fdopen(os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as stream:
        stream.write(_encode(value))
    temporary.replace(path)


def worker(key):
    from multiprocessing import AuthenticationError
    from multiprocessing.connection import Listener
    from aibox import __version__
    from aibox.cli.operations import registry, invoke, error
    from aibox.core.tool_service import ToolService

    path = _record(key)
    secret = secrets.token_bytes(32)
    service = None
    listener = None
    try:
        settings = json.loads(sys.stdin.buffer.read().decode('utf-8'))
        service = ToolService(**settings)
        service.session_id = key
        commands, _ = registry(service)
        listener = Listener(_address(key), authkey=secret, backlog=16)
        _publish(path, dict(session_id=key, pid=os.getpid(), version=__version__,
                            log_dir=str(service.log_dir), base_dir=str(service.base_dir),
                            project=str(service.project.path) if service.project else None,
                            auth=secret.hex()))
    except Exception as exc:
        if listener:
            listener.close()
        if service:
            service.close()
        _publish(path, dict(error=str(exc)))
        return 1

    def execute(conn, request):
        from aibox.core.collaboration import Activity
        with conn:
            name = request.get('operation')
            activity = None
            success = False
            try:
                params = request.get('params')
                # Do not flood the bounded activity history with a window's read-only polls.
                view_id = params.get('view_id') if isinstance(params, dict) else None
                polling = (view_id and (name == 'ble_events' or (
                    name == 'ssh_operation' and params.get('operation') == 'terminal_read')))
                if isinstance(name, str) and name in commands and not polling and name not in (
                        'job_status', 'logs_read', 'timeline_read', 'capabilities', 'devices_list', 'connections'):
                    activity = Activity('session', name, service.log_dir, session_id=key,
                                        gui_pid=service.view_pid(view_id),
                                        project=service.project.path if service.project else None)
                result = invoke(commands, request['operation'], request['params'])
                if name == 'connection_attach' and result.get('ok') and activity:
                    activity.row['gui_pid'] = service.view_pid(result['data']['view_id'])
                payload = _encode(result)
                if len(payload) > MAX_MESSAGE:
                    raise ValueError('响应过大，请分批读取')
                success = result.get('ok')
            except Exception as exc:
                payload = _encode(error(exc))
            finally:
                if activity:
                    activity.finish('passed' if success else 'failed')
            try:
                conn.send_bytes(payload)
            except OSError:
                # A window which never received its handle cannot detach it itself.
                # No device operation is retried on loss of its response.
                if name == 'connection_attach' and success:
                    service.connection_detach(result['data']['view_id'])

    try:
        while True:
            try:
                conn = listener.accept()
            except (AuthenticationError, EOFError, ConnectionError):
                continue
            try:
                # Only bounded UTF-8 JSON. Never unpickle data sent by a client.
                if not conn.poll(10):
                    conn.close()
                    continue
                request = json.loads(conn.recv_bytes(MAX_MESSAGE))
                if not isinstance(request, dict):
                    raise ValueError('Invalid request')
                if request.get('stop') is True:
                    with conn:
                        service.close()
                        path.unlink(missing_ok=True)
                        conn.send_bytes(_encode(dict(ok=True, data=dict(stopped=True, session_id=key))))
                    return 0
                # Keep cancellation and disconnect available during long operations.
                threading.Thread(target=execute, args=(conn, request), daemon=True).start()
            except (OSError, EOFError, ValueError):
                conn.close()
    finally:
        listener.close()
        path.unlink(missing_ok=True)
        service.close()


def request(key, message, *, timeout=None):
    from multiprocessing.connection import Client
    path = _record(key)
    if not path.is_file():
        raise ValueError('未找到会话，请用 session list 核对')
    data = _read(path)
    packet = _encode(message)
    if len(packet) > MAX_MESSAGE:
        raise ValueError('请求过大')
    try:
        with Client(_address(key), authkey=bytes.fromhex(data['auth'])) as conn:
            conn.send_bytes(packet)
            if timeout is not None and not conn.poll(timeout):
                raise TimeoutError('会话响应超时，操作结果未知，未重试')
            return json.loads(conn.recv_bytes(MAX_MESSAGE))
    except (EOFError, OSError) as exc:
        raise RuntimeError('会话通信中断，操作结果未知，未重试') from exc


def list_sessions():
    sessions = []
    for path in sorted(_directory().glob('*.json')):
        try:
            item = _public(_read(path))
            if path == _record(item['session_id']) and isinstance(item['log_dir'], str):
                sessions.append(item)
        except (OSError, ValueError, KeyError, TypeError, OverflowError):
            continue
    return sessions


def dispatch(args):
    action = args.session_action
    if action == 'start':
        return start(args)
    if action == 'list':
        return list_sessions()
    from aibox.cli.operations import describe, registry
    commands, guides = registry()
    if action == 'guide':
        if args.topic is None:
            return sorted(guides)
        if args.topic not in guides:
            raise ValueError('未知主题，请用 session guide 查看')
        return json.loads(guides[args.topic]())
    if args.operation is None:
        return sorted(commands)
    if args.operation not in commands:
        raise ValueError('未知操作，请用 session tools 查看')
    return describe(commands[args.operation])


def run(args):
    try:
        if args.session_action == 'call':
            text = args.args if args.args is not None else '{}'
            if args.file:
                text = args.file.read_text(encoding='utf-8-sig')
            if args.stdin:
                text = sys.stdin.buffer.read(MAX_MESSAGE + 1).decode('utf-8-sig')
            result = request(args.session_id, dict(operation=args.operation, params=json.loads(text)))
        elif args.session_action == 'stop':
            result = request(args.session_id, dict(stop=True))
        else:
            result = dict(ok=True, data=dispatch(args))
    except Exception as exc:
        from aibox.cli.operations import error
        result = error(exc)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result['ok'] else 1
