"""Local immutable firmware images, provenance and independent flash evidence."""
from contextlib import ExitStack, contextmanager
import json
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import uuid

from aibox.core.firmware import compare_images, load_image
from aibox.core.process_tools import cancelled, fingerprint, process_options
from aibox.flash.preflight import DEFAULT_BASE, snapshot


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def _storage():
    data = os.environ.get('LOCALAPPDATA') or os.environ.get('XDG_DATA_HOME') or Path.home() / '.local' / 'share'
    return Path(os.environ.get('AIBOX_FIRMWARE_DIR') or Path(data) / 'aibox' / 'firmware').expanduser().resolve()


def git_head(project):
    """An optional build hint. Missing tools and unversioned projects remain usable."""
    git = shutil.which('git')
    if not git or not project:
        return None
    try:
        result = subprocess.run([git, '-C', str(project), 'rev-parse', '--verify', 'HEAD'],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=3, check=True, **process_options())
        value = result.stdout.decode('ascii').strip()
        if re.fullmatch('[a-f0-9]{40}|[a-f0-9]{64}', value):
            return value
    except (OSError, UnicodeError, subprocess.SubprocessError):
        pass
    return None


def short_text(value, name):
    if not isinstance(value, str) or len(value) > 128 or not value.isprintable():
        raise ValueError(f'{name} 需要不超过 128 字的单行文本')
    return value.strip()


class Library:
    def __init__(self):
        self.root = _storage()

    @contextmanager
    def _db(self):
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        db = sqlite3.connect(self.root / 'library.sqlite3', timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute('PRAGMA foreign_keys=ON')
            db.executescript("""
                CREATE TABLE IF NOT EXISTS versions(
                    id TEXT PRIMARY KEY, label TEXT NOT NULL, filename TEXT NOT NULL, sha256 TEXT NOT NULL,
                    size INTEGER NOT NULL, base INTEGER NOT NULL, git_commit TEXT, built_at TEXT NOT NULL,
                    saved_at TEXT NOT NULL, origin TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS by_image ON versions(sha256,base);
                CREATE TABLE IF NOT EXISTS flashes(
                    record_id INTEGER PRIMARY KEY, version_id TEXT NOT NULL REFERENCES versions(id),
                    board_id TEXT NOT NULL, backend TEXT NOT NULL, probe_id TEXT, port TEXT, target TEXT,
                    started_at TEXT NOT NULL, finished_at TEXT, state TEXT NOT NULL, detail TEXT, parts TEXT);
                CREATE INDEX IF NOT EXISTS by_board ON flashes(board_id,state);
            """)
            with db:
                yield db
        finally:
            db.close()

    def _image(self, item):
        name = item['filename']
        suffix = Path(name).suffix.lower()
        if (suffix not in ('.bin', '.hex') or Path(name).name != name or
                not re.fullmatch('[a-f0-9]{64}', item['sha256'])):
            raise ValueError('固件记录无效')
        path = self.root / 'images' / (item['sha256'] + suffix)
        if path.resolve() != path:
            raise ValueError('版本库文件不可指向链接')
        return path

    @staticmethod
    def _name_copy(path, name):
        # YMODEM sends the original filename in block zero.
        source = Path(path)
        actual = source.with_name(name)
        if source != actual:
            source.rename(actual)
        return str(actual)

    def _save(self, src, copy, sha, base, label, origin, commit, expected, cancel):
        stamp = src.stat()
        size = Path(copy).stat().st_size
        if expected and (sha != expected['sha256'] or size != expected['size'] or
                         stamp.st_mtime_ns != expected['mtime_ns']):
            raise ValueError('产物已经变化，拒绝归档')
        now = _now()
        built_at = datetime.fromtimestamp(stamp.st_mtime, timezone.utc).isoformat(timespec='milliseconds')
        item = dict(id=uuid.uuid4().hex, label=short_text(label, '版本名') or src.stem[:128],
                    filename=src.name, sha256=sha, size=size, base=base, git_commit=commit,
                    built_at=built_at, saved_at=now, origin=origin)
        dest = self._image(item)
        dest.parent.mkdir(exist_ok=True, parents=True, mode=0o700)
        if not dest.exists():
            temp = dest.with_name(item['id'] + '.part')
            try:
                with open(copy, 'rb') as source, temp.open('xb') as out:
                    while data := source.read(1024 * 1024):
                        cancelled(cancel)
                        out.write(data)
                os.replace(temp, dest)
            finally:
                temp.unlink(missing_ok=True)
        if fingerprint(dest, cancel)['sha256'] != sha:
            raise ValueError('版本库文件校验不通过，请检查本地存储')
        with self._db() as db:
            if origin in ('flash', 'esp'):
                previous = db.execute("""SELECT * FROM versions WHERE sha256=? AND base=? AND filename=?
                                         AND (origin='esp')=? ORDER BY rowid DESC LIMIT 1""",
                                      (sha, base, src.name, origin == 'esp')).fetchone()
                if previous:
                    return dict(previous)
            db.execute("""INSERT INTO versions VALUES(:id,:label,:filename,:sha256,:size,:base,
                          :git_commit,:built_at,:saved_at,:origin)""", item)
        return item

    def add(self, path, label='', base=DEFAULT_BASE, *, origin='manual', commit=None, expected=None, cancel=None):
        cancelled(cancel)
        with snapshot(path, base) as (copy, _, sha):
            return self._save(Path(path), copy, sha, base, label, origin, commit, expected, cancel)

    def versions(self, limit=200, offset=0):
        with self._db() as db:
            return [dict(row) for row in db.execute(
                'SELECT * FROM versions ORDER BY rowid DESC LIMIT ? OFFSET ?', (limit, offset))]

    def get(self, version_id):
        if not isinstance(version_id, str) or not re.fullmatch('[a-f0-9]{32}', version_id):
            raise ValueError('请提供完整的固件版本 ID')
        with self._db() as db:
            row = db.execute('SELECT * FROM versions WHERE id=?', (version_id,)).fetchone()
        if not row:
            raise ValueError('找不到指定的固件版本')
        return dict(row)

    @contextmanager
    def checked(self, version_id, *, base=None):
        item = self.get(version_id)
        if base is not None and base != item['base']:
            raise ValueError('历史版本使用保存的基址，请核对地址或另行导入')
        with snapshot(self._image(item), item['base']) as (copy, _, sha):
            if sha != item['sha256'] or Path(copy).stat().st_size != item['size']:
                raise ValueError('历史固件校验不一致，已停止')
            yield self._name_copy(copy, item['filename']), item

    def diff(self, left, right, cancel=None):
        with self.checked(left) as (pa, a), self.checked(right) as (pb, b):
            diff = compare_images(load_image(pa, a['base'], cancel), load_image(pb, b['base'], cancel), cancel)
            return dict(diff, left=a, right=b, size_delta=b['size'] - a['size'])

    def history(self, board_id='', limit=200, offset=0, *, verified_only=False):
        query = """SELECT f.*,v.label,v.filename,v.sha256,v.base,v.git_commit,v.size
                   FROM flashes f JOIN versions v ON f.version_id=v.id WHERE 1=1"""
        args = []
        if board_id:
            query += ' AND f.board_id=?'
            args.append(short_text(board_id, '板卡编号'))
        if verified_only:
            query += " AND f.state='verified'"
        with self._db() as db:
            order = 'f.finished_at DESC, f.record_id DESC' if verified_only else 'f.record_id DESC'
            rows = db.execute(query + ' ORDER BY ' + order + ' LIMIT ? OFFSET ?', (*args, limit, offset))
            return [dict(row, parts=json.loads(row['parts'] or '[]')) for row in rows]

    def last(self, board_id):
        board_id = short_text(board_id, '板卡编号')
        if not board_id:
            raise ValueError('请输入板卡编号')
        rows = self.history(board_id, 1, verified_only=True)
        return rows[0] if rows else None

    @contextmanager
    def _prepare(self, path, version_id, base, cancel, origin='flash'):
        cancelled(cancel)
        if version_id is not None:
            if path is not None:
                raise ValueError('历史版本和外部固件只能选择一种')
            with self.checked(version_id, base=base) as verified:
                yield verified
            return
        base = DEFAULT_BASE if base is None else base
        with snapshot(path, base) as (copy, _, sha):
            item = self._save(Path(path), copy, sha, base, '', origin, None, None, cancel)
            yield self._name_copy(copy, item['filename']), item

    def _finish(self, record, state, probe_id, detail=''):
        with self._db() as db:
            db.execute("""UPDATE flashes SET finished_at=?,state=?,probe_id=?,detail=? WHERE record_id=?""",
                       (_now(), state, probe_id, detail[:1024], record))

    def flash(self, path, backend, action, *, board_id='', version_id=None, base=None, probe_id='',
              target='', port='', cancel=None):
        board_id = short_text(board_id, '板卡编号')
        if backend not in ('daplink', 'ymodem', 'xmodem'):
            raise ValueError('固件库不支持此烧录方式')
        if version_id is not None and not board_id:
            raise ValueError('重新烧录历史固件需要板卡编号')
        with self._prepare(path, version_id, base, cancel) as (private, item):
            cancelled(cancel)
            if item['origin'] == 'esp':
                raise ValueError('请从烧录记录选择完整的 ESP 文件组')
            return self._record(item, backend, action, private, board_id, probe_id, port, target, cancel)

    def esp_parts(self, record_id):
        if type(record_id) is not int or not 0 < record_id < 2**63:
            raise ValueError('请填写有效的 ESP 烧录记录编号')
        with self._db() as db:
            row = db.execute("SELECT parts FROM flashes WHERE record_id=? AND backend='esp'",
                             (record_id,)).fetchone()
        if not row or not row['parts']:
            raise ValueError('找不到指定的 ESP 烧录记录')
        return json.loads(row['parts'])

    def flash_esp(self, files, action, *, board_id, port, chip, limit, cancel, record_id=None, confirm=False):
        from aibox.core.esp import validate_files
        board_id = short_text(board_id, '板卡编号')
        with ExitStack() as stack:
            if record_id is not None:
                if files or not board_id or confirm is not True:
                    raise ValueError('重烧 ESP 记录须确认并指定板卡编号，不可混用其他文件')
                parts = self.esp_parts(record_id)
                frozen = [stack.enter_context(self.checked(p['id'], base=p['base'])) for p in parts]
                if parts != [item for _, item in frozen]:
                    raise ValueError('ESP 固件组与原始记录不符')
            else:
                frozen = [stack.enter_context(self._prepare(path, None, address, cancel, 'esp'))
                          for address, path, _ in validate_files(files, limit)]
                parts = [item for _, item in frozen]
            private = [(item['base'], path) for path, item in frozen]
            validate_files(private, limit)
            cancelled(cancel)
            return self._record(parts[0], 'esp', action, private, board_id, '', port, chip, cancel, parts)

    def _record(self, item, backend, action, private, board_id, probe_id, port, target, cancel, parts=None):
        with self._db() as db:
            record = db.execute("""INSERT INTO flashes(version_id,board_id,backend,probe_id,port,target,
                started_at,state,parts) VALUES(?,?,?,?,?,?,?,'pending',?)""",
                (item['id'], board_id, backend, probe_id, port, target, _now(), json.dumps(parts or []))).lastrowid
        # Do not hold a database transaction or retry a device command while writing.
        try:
            result = action(private)
            probe_id = result.get('probe_id') or probe_id
            if not result.get('ok'):
                state = 'failed'
            elif result.get('startup', {}).get('expected_found') is False:
                state = 'boot_failed'
            elif backend == 'esp':
                state = 'verified' if result.get('verified') is True else 'unverified'
            elif backend != 'daplink':
                state = 'transferred'
            elif result.get('verified') is True:
                if item['sha256'] != result.get('sha256'):
                    raise ValueError('烧录读回对应的固件与版本库校验不一致')
                state = 'verified'
            else:
                state = 'unverified'
        except BaseException as exc:
            state = 'cancelled' if cancel is not None and cancel.is_set() else 'failed'
            try:
                self._finish(record, state, probe_id, str(exc))
            except sqlite3.Error as error:
                raise RuntimeError(f'{exc}，记录失败 {error}。请检查设备，勿自动重试') from exc
            raise
        try:
            self._finish(record, state, probe_id, result.get('note', ''))
        except sqlite3.Error as exc:
            raise RuntimeError(f'烧录已执行，历史更新失败 {exc}。请检查设备，勿自动重试') from exc
        return dict(result, version_id=item['id'], flash_record_id=record, flash_state=state,
                    **({'version_ids': [part['id'] for part in parts]} if parts else {}))


def flash_file(flasher, path, progress, options, *, board_id='', version_id=None, port=''):
    """Same direct GUI and CLI path. Keep protocol-specific progress and port reuse."""
    library = Library()
    options = dict(options)
    if getattr(flasher, 'name', None) not in ('daplink', 'xmodem', 'ymodem'):
        # Third-party adapters own their file format and do not provide readback evidence.
        if version_id is not None:
            raise ValueError('自定义烧录器不支持重烧历史版本')
        ok = flasher.flash(path, progress=progress, **options)
        return dict(ok=bool(ok), verified=False, flash_state='unverified' if ok else 'failed',
                    note='自定义烧录器未提供版本与读回记录')
    if version_id is not None and flasher.name == 'daplink':
        options.setdefault('base', library.get(version_id)['base'])

    def program(private):
        ok = flasher.flash(private, progress=progress, **options)
        sha = getattr(flasher, 'verified_sha256', None)
        return dict(ok=bool(ok), verified=bool(ok and sha), sha256=sha,
                    probe_id=getattr(flasher, 'actual_probe_id', None) or options.get('probe_id'))

    return library.flash(path, flasher.name, program, board_id=board_id, version_id=version_id,
                         base=options.get('base'), probe_id=options.get('probe_id'), target=options.get('target'),
                         port=port if flasher.name != 'daplink' else '')


def archive_build(result, cancel=None):
    """Keep only fresh, successfully built BIN/HEX files, not stale project outputs."""
    if result.get('status') != 'passed':
        return
    images = [a for a in result['artifacts'] if a.get('modified_during_build') and a['kind'] in ('bin', 'hex')]
    if not images:
        return
    library = Library()
    commit = git_head(result.get('project_dir'))
    for image in images:
        cancelled(cancel)
        try:
            item = library.add(image['path'], origin='build', commit=commit, expected=image, cancel=cancel)
            image['version_id'] = item['id']
        except (OSError, ValueError, sqlite3.Error) as exc:
            cancelled(cancel)
            image.pop('version_id', None)
            image['archive_error'] = str(exc)
