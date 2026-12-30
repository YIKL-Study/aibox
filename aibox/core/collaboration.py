"""Local operation summaries. Device operations never depend on a successful database write."""
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from uuid import uuid4

from aibox.core.runtime_info import _pid_alive

HISTORY_LIMIT = 500
ACTIVE = ('running', 'cancelling')


def _database():
    root = Path(os.environ.get('LOCALAPPDATA', os.environ.get('APPDATA', Path.home())))
    return root / 'aibox' / 'activity.sqlite3'


def _scope(path):
    return os.path.normcase(os.path.abspath(path)) if path else ''


def _store(row):
    path = _database()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=.2)) as db, db:
        db.execute('''CREATE TABLE IF NOT EXISTS events (
            id TEXT PRIMARY KEY, scope TEXT, active INTEGER, updated INTEGER, payload TEXT)''')
        db.execute('INSERT OR REPLACE INTO events VALUES (?,?,?,?,?)',
                   (row['id'], _scope(row['log_dir']), int(row['state'] in ACTIVE),
                    time.time_ns(), json.dumps(row, ensure_ascii=False)))
        if row['state'] not in ACTIVE:
            db.execute('''DELETE FROM events WHERE id IN (
                SELECT id FROM events WHERE active=0 ORDER BY updated DESC LIMIT -1 OFFSET ?)''',
                       (HISTORY_LIMIT,))


def history(log_dir=None, limit=100, project=None):
    if type(limit) is not int or not 1 <= limit <= HISTORY_LIMIT:
        raise ValueError(f'记录数须为 1–{HISTORY_LIMIT}')
    path = _database()
    if not path.is_file():
        return []
    query = 'SELECT payload FROM events'
    args = []
    if log_dir is not None:
        query += ' WHERE scope=?'
        args.append(_scope(log_dir))
    query += ' ORDER BY active DESC, updated DESC LIMIT ?'
    with closing(sqlite3.connect(path, timeout=.2)) as db:
        rows = db.execute(query, (*args, HISTORY_LIMIT)).fetchall()
    result = []
    for (payload,) in rows:
        row = json.loads(payload)
        if project and row.get('project') and _scope(row['project']) != _scope(project):
            continue
        if row['state'] in ACTIVE:
            if not _pid_alive(row['pid']):
                row['state'] = 'interrupted'
                _store(row)
            else:
                row['elapsed_ms'] = max(0, int((time.time() - row['started']) * 1000))
        result.append(row)
        if len(result) >= limit:
            break
    return result


def _port(value):
    # Do not store URI credentials, custom transport strings or arbitrary command data.
    return value if isinstance(value, str) and re.fullmatch(r'[\w./\\-]{1,100}', value) else ''


def device_owners(log_dir=None, project=None):
    from aibox.core.runtime_info import list_runtime, serial_owners
    result = []
    for item in list_runtime(cleanup=False):
        if log_dir and _scope(item.get('log_dir')) != _scope(log_dir):
            continue
        if project and _scope(item.get('project_path')) != _scope(project):
            continue
        for row in serial_owners(item):
            device = dict(pid=item['pid'], port=_port(row['port']), baud=row['baud'],
                          connected=row['state'] == 'connected')
            if row['owner'] != 'main' or row['state'] != 'connected' or row['observers']:
                device.update(owner=row['owner'], state=row['state'], observers=row['observers'])
            result.append(device)
    return result


class Activity:
    """Only identifiers, routes, timing and counters cross this boundary."""

    def __init__(self, source, operation, log_dir, *, project=None, session_id=None,
                 job_id=None, port=None, gui_pid=None, total=0):
        self.start = time.monotonic()
        self.row = dict(id=uuid4().hex, source=source, operation=operation, state='running',
                        pid=os.getpid(), gui_pid=gui_pid, session_id=session_id, job_id=job_id,
                        log_dir=os.path.abspath(log_dir) if log_dir else '', project=str(project) if project else None,
                        port=_port(port), step=None, completed=0, total=total,
                        started=time.time(), elapsed_ms=0, report=None)
        self.save()

    def save(self):
        self.row['elapsed_ms'] = round((time.monotonic() - self.start) * 1000)
        try:
            _store(self.row)
        except (OSError, ValueError, sqlite3.Error, RuntimeError):
            # A locked/full/corrupt history file is not a reason to retry hardware I/O.
            pass

    def bind_project(self, project):
        self.row.update(project=str(project.path), log_dir=str(project.log_dir))
        self.save()

    def bind_gui(self, instance):
        self.row.update(gui_pid=instance.get('pid'), log_dir=instance.get('log_dir', ''),
                        project=instance.get('project_path'))
        self.save()

    def step(self, event):
        if not event['step_id']:
            return
        self.row['step'] = event['step_id']
        if event['state'] == 'passed':
            self.row['completed'] += 1
        if event['state'] == 'step_start':
            self.save()

    def finish(self, state, result=None):
        self.row.update(state=state, report=(result or {}).get('report'))
        self.save()


def task_activity(source, document, log_dir, **context):
    from aibox.core.task_flow import leaves
    ports = {_port(s.get('params', {}).get('port')) for s in leaves(document['steps'])
             if s['type'] in ('serial', 'modbus', 'flash', 'esp')}
    ports.discard('')
    return Activity(source, 'task', log_dir, total=len(document['steps']),
                    port=next(iter(ports)) if len(ports) == 1 else None, **context)


def run_tracked(runner, document, report, activity):
    previous = getattr(runner, 'on_step', None)

    def observe(event):
        activity.step(event)
        if previous:
            previous(event)

    runner.on_step = observe
    result = None
    try:
        result = runner.run(document, report)
        return result
    finally:
        runner.on_step = previous
        activity.finish((result or {}).get('status', 'failed'), result)


def _recent_lines(directory):
    from aibox.core.log_files import log_key
    from aibox.core.debug_snapshot import scrub
    from itertools import islice
    files = []
    if directory.is_dir():
        for path in islice(directory.iterdir(), 4096):
            key = log_key(path.name)
            if key and not path.is_symlink() and path.is_file():
                files.append((key, path))
    lines = []
    for _, path in sorted(files, reverse=True)[:4]:
        with path.open('rb') as stream:
            offset = max(0, os.fstat(stream.fileno()).st_size - 65536)
            stream.seek(offset)
            raw = stream.read(65536)
        if offset:
            raw = raw.partition(b'\n')[2]
        lines = raw.decode('utf-8', errors='replace').splitlines()[-100:] + lines
        if len(lines) >= 100:
            break
    return [scrub(line)[:1024] for line in lines[-100:]]


def export_context(output, log_dir, *, project=None, include_logs=False, device=None, job_id=None):
    from aibox import __version__
    from aibox.core.debug_snapshot import scrub
    from aibox.core.resources import write_outputs
    target = Path(output)
    if target.suffix.lower() != '.json':
        raise ValueError('请选择新的 .json 文件')
    root = Path(log_dir).resolve()
    settings = project.settings() if project else {}
    flash = settings.get('flash', {})
    info = dict(port=_port(settings.get('port')), baud=settings.get('baud'),
                firmware=[Path(flash[k]).name for k in ('boot_firmware', 'probe_firmware')
                          if isinstance(flash.get(k), str) and flash[k]])
    if device:
        info.update(device)
        info['port'] = _port(info.get('port'))
    if project:
        catalog = project.data.get('devices', {})
        active = next((p for p in catalog.get('profiles', []) if p['id'] == catalog.get('active')), None)
        if active:
            info['board'] = active.get('board', '')
            artifact = active.get('board_config', {}).get('firmware')
            if artifact and Path(artifact).name not in info['firmware']:
                info['firmware'].append(Path(artifact).name)
    events = history(root, limit=HISTORY_LIMIT, project=project.path if project else None)
    if job_id:
        if not re.fullmatch('[a-f0-9]{32}', job_id):
            raise ValueError('无效的任务 ID')
        events = [e for e in events if e.get('job_id') == job_id and e['source'] == 'session']
        folder = root / 'jobs' / job_id
        if not events or folder.resolve() != folder:
            raise ValueError('当前日志目录没有该任务记录')
        root = folder
    public = [{k: v for k, v in e.items() if k not in ('project', 'log_dir', 'report')}
              for e in events[:50]]
    logs = _recent_lines(root) if include_logs else []
    alerts = [dict(operation=e['operation'], step=e['step'], state=e['state'])
              for e in public if e['state'] in ('failed', 'interrupted')]
    alerts.extend(dict(line=i) for i, line in enumerate(logs, 1)
                  if re.search('error|fail|fault|panic|exception|错误|异常', line, re.I))
    data = scrub(dict(format='aibox-activity', version=1, app_version=__version__,
                      created_at=datetime.now(timezone.utc).isoformat(),
                      project=dict(name=project.name, active_device=project.data.get('devices', {}).get('active'))
                      if project else None, device=info, events=public, alerts=alerts, logs=logs))
    return write_outputs({target: json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode()})[0]
