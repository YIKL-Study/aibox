"""Explicit SSH/SFTP sessions; no implicit trust, reconnect, sudo or command replay."""
import base64
import hashlib
import hmac
import os
import re
import socket
import stat
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

import paramiko

from aibox.core.process_tools import cancelled, resolve_path
from aibox.core.terminal import TerminalInbox

MAX_FILE = 512 * 1024 ** 2
TERMINAL_OVERFLOW = 'SSH 终端显示缓冲已满，已关闭终端通道；可重新打开终端，缺失内容未记录'
CONNECTION_KEYS = {'host', 'port', 'username', 'timeout', 'known_hosts', 'host_fingerprint',
                   'key_filename', 'password_env', 'passphrase_env', 'allow_agent'}
OPERATION_KEYS = {
    'status': set(), 'exec': {'command', 'timeout', 'max_bytes'},
    'list': {'path', 'limit', 'timeout'}, 'stat': {'path', 'timeout'},
    'upload': {'local', 'remote', 'overwrite', 'verify', 'mode', 'timeout'},
    'download': {'remote', 'local', 'timeout'}, 'mkdir': {'path', 'mode', 'timeout'},
    'logs': {'path', 'max_bytes', 'lines', 'timeout'}, 'diagnostics': {'sample_seconds', 'timeout'},
    'terminal_open': {'columns', 'lines'}, 'terminal_read': {'maximum'},
    'terminal_send': {'text', 'hex'}, 'terminal_resize': {'columns', 'lines'}, 'terminal_close': set(),
}


def close_quietly(resource):
    try:
        resource.close()
    except (OSError, EOFError):
        pass  # Peer may already have closed while we were cancelling/cleaning up.


def number(value, name, low, high, integer=False):
    if type(value) not in ((int,) if integer else (int, float)) or not low <= value <= high:
        raise ValueError(f'{name} 须为 {low}–{high}' + (' 的整数' if integer else ' 的数值'))
    return value


def text(value, name, maximum=4096, empty=False):
    if not isinstance(value, str) or len(value) > maximum or '\x00' in value or (not empty and not value.strip()):
        raise ValueError(f'{name} 须为非空文本，最多 {maximum} 字符')
    return value


def remote_path(value):
    value = text(value, '远端路径')
    if not value.startswith('/'):
        raise ValueError('远端路径须为绝对 POSIX 路径，不展开 ~ 或环境变量')
    return str(PurePosixPath(value))


def fingerprint(key):
    return 'SHA256:' + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip('=')


def validate_connection(value, draft=False):
    if not isinstance(value, dict) or set(value) - CONNECTION_KEYS:
        raise ValueError('SSH connection 包含未知字段；密码仅从内存或指定环境变量读取')
    for key in CONNECTION_KEYS - {'port', 'timeout', 'allow_agent'}:
        if key in value:
            text(value[key], key, 4096, empty=True)
    host = value.get('host', '')
    if host and (len(host) > 253 or any(c.isspace() or c in '/\\' for c in host)):
        raise ValueError('SSH host 须为主机名/IP，不含协议或路径')
    if not draft:
        text(host, 'host', 253)
        text(value.get('username', ''), 'username', 256)
    if 'port' in value:
        number(value['port'], 'SSH port', 1, 65535, True)
    if 'timeout' in value:
        number(value['timeout'], 'SSH timeout', .1, 30)
    if 'allow_agent' in value and type(value['allow_agent']) is not bool:
        raise ValueError('allow_agent 须为布尔值')
    for name in ('password_env', 'passphrase_env'):
        if value.get(name) and not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', value[name]):
            raise ValueError(name + ' 须为环境变量名称')
    pin = value.get('host_fingerprint', '')
    if pin and not re.fullmatch(r'SHA256:[A-Za-z0-9+/]{43}=?', pin):
        raise ValueError('主机指纹须为完整 SHA256:...，请与可信来源核对')
    return dict(value)


def validate_operation(operation, parameters=None):
    p = {} if parameters is None else parameters
    if operation not in OPERATION_KEYS or not isinstance(p, dict) or set(p) - OPERATION_KEYS[operation]:
        raise ValueError('未知 SSH 操作或参数')
    if operation == 'exec':
        text(p.get('command'), 'command', 16384)
    for key in ('remote', 'path'):
        if key in OPERATION_KEYS[operation]:
            remote_path(p.get(key, '/' if operation == 'list' else None))
    if operation in ('upload', 'download'):
        text(p.get('local'), 'local')
    for key in ('overwrite', 'verify'):
        if key in p and type(p[key]) is not bool:
            raise ValueError(key + ' 须为布尔值')
    if 'mode' in p:
        number(p['mode'], 'mode', 0, 0o777, True)
    for key, low, high in (('limit', 1, 1000), ('lines', 1, 2000), ('maximum', 1, 65536),
                           ('columns', 20, 240)):
        if key in p:
            number(p[key], key, low, high, True)
    if 'lines' in p and operation.startswith('terminal_'):
        number(p['lines'], 'terminal lines', 4, 100, True)
    if 'max_bytes' in p:
        number(p['max_bytes'], 'max_bytes', 1, 2 * 1024 ** 2 if operation == 'exec' else 256 * 1024, True)
    if 'timeout' in p:
        number(p['timeout'], 'timeout', .1, 3600)
    if operation == 'diagnostics':
        number(p.get('sample_seconds', .2), 'sample_seconds', .1, 2)
    if operation == 'terminal_send':
        if ('text' in p) == ('hex' in p):
            raise ValueError('terminal_send 需要 text 或 hex，且不能同时提供')
        raw = text(p.get('text', p.get('hex')), 'terminal data', 131072, empty=True)
        try:
            data = raw.encode() if 'text' in p else bytes.fromhex(raw)
        except ValueError:
            raise ValueError('无效终端 HEX') from None
        if len(data) > 65536:
            raise ValueError('终端单次发送限制 64 KiB')
    return dict(p)


class _ConnectionOwner:
    def __init__(self):
        self.socket = None
        self.client = None
        self.transport = None
        self.lock = threading.RLock()
        self.closed = False

    def close(self):
        with self.lock:
            self.closed = True
            sock, client, transport = self.socket, self.client, self.transport
        if sock:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            close_quietly(sock)
        if client:
            close_quietly(client)
        if transport:
            close_quietly(transport)


@contextmanager
def watch(resource, cancel=None, timeout=10):
    """Interrupt native blocking calls without waiting for an SFTP response."""
    stop = threading.Event()
    reason = []
    deadline = time.monotonic() + timeout

    def monitor():
        while not stop.wait(.025):
            if cancel is not None and cancel.is_set() or time.monotonic() >= deadline:
                reason.append('操作已取消' if cancel is not None and cancel.is_set() else '操作超时')
                close_quietly(resource)
                return

    cancelled(cancel)
    thread = threading.Thread(target=monitor, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(.2)
        if reason:
            error = TimeoutError if reason[0] == '操作超时' else ValueError
            raise error(reason[0] + '；未自动重试，远端命令可能仍在运行')
        cancelled(cancel)


def connect_socket(connection, owner, cancel=None, register=None):
    from aibox.core.network_diagnostics import resolve
    host, port, timeout = connection['host'], connection.get('port', 22), connection.get('timeout', 10)
    entries = resolve(host, port, timeout, cancel, register)
    error = None
    for entry in entries:
        cancelled(cancel)
        sock = socket.socket(entry['family'], socket.SOCK_STREAM)
        with owner.lock:
            if owner.closed:
                sock.close()
                raise ValueError('SSH 连接已取消')
            owner.socket = sock
        sock.settimeout(timeout)
        try:
            sock.connect(tuple(entry['address']))
            return sock
        except OSError as exc:
            error = exc
            sock.close()
    raise ValueError('SSH TCP 连接失败：' + str(error or '没有可用地址'))


def probe_host(connection, cancel=None, register=None):
    if not isinstance(connection, dict):
        raise ValueError('SSH connection 须为对象')
    c = validate_connection(dict(connection, username=connection.get('username') or 'probe'))
    owner = _ConnectionOwner()
    if register:
        register(owner)
    try:
        with watch(owner, cancel, c.get('timeout', 10)):
            sock = connect_socket(c, owner, cancel, register)
            owner.transport = paramiko.Transport(sock)
            owner.transport.start_client(timeout=c.get('timeout', 10))
            key = owner.transport.get_remote_server_key()
            return dict(host=c['host'], port=c.get('port', 22), key_type=key.get_name(),
                        fingerprint=fingerprint(key), verified=False,
                        note='仅读取指纹，尚未信任或认证；请与板端/可信渠道的主机公钥核对')
    finally:
        owner.close()


class _PinnedKey(paramiko.MissingHostKeyPolicy):
    def __init__(self, expected):
        self.expected = expected.rstrip('=')

    def missing_host_key(self, client, hostname, key):
        actual = fingerprint(key)
        if not self.expected or not hmac.compare_digest(actual, self.expected):
            raise ValueError(f'SSH 主机密钥未信任或指纹不匹配：{hostname} {actual}；核对后指定指纹或 known_hosts')


class SSHSession:
    def __init__(self, connection, base_dir=None, cancel=None, register=None, password=None, passphrase=None):
        c = validate_connection(connection)
        self.connection = c
        self.base_dir = Path(base_dir or '.').resolve()
        self.owner = _ConnectionOwner()
        self._lock = threading.RLock()
        self._operation_lock = threading.Lock()
        self._channels = set()
        self._default_terminal = self.new_terminal()
        self._terminal_inbox = self._default_terminal.inbox
        if register:
            register(self)
        timeout = c.get('timeout', 10)
        client = paramiko.SSHClient()
        self.owner.client = client
        pin = c.get('host_fingerprint', '')
        if not pin:
            if c.get('known_hosts'):
                client.load_host_keys(str(resolve_path(c['known_hosts'], self.base_dir)))
            else:
                client.load_system_host_keys()
        client.set_missing_host_key_policy(_PinnedKey(pin))
        try:
            for name, value in (('password_env', password), ('passphrase_env', passphrase)):
                if value is None and c.get(name):
                    if c[name] not in os.environ:
                        raise ValueError('未设置 SSH 凭据环境变量：' + c[name])
                    if name == 'password_env':
                        password = os.environ[c[name]]
                    else:
                        passphrase = os.environ[c[name]]
            with watch(self.owner, cancel, timeout):
                sock = connect_socket(c, self.owner, cancel, register)
                client.connect(c['host'], port=c.get('port', 22), username=c['username'],
                               sock=sock, password=password, passphrase=passphrase,
                               key_filename=str(resolve_path(c['key_filename'], self.base_dir)) if c.get('key_filename') else None,
                               allow_agent=c.get('allow_agent', False), look_for_keys=False,
                               timeout=timeout, banner_timeout=timeout, auth_timeout=timeout)
            self.host_fingerprint = fingerprint(client.get_transport().get_remote_server_key())
        except BaseException:
            self.close()
            raise

    def new_terminal(self):
        """Reserve an independent PTY inbox without opening a remote shell."""
        if self.owner.closed:
            raise ValueError('SSH 会话已关闭')
        return _SSHTerminal(self)

    def _connection_status(self):
        transport = self.owner.client.get_transport() if self.owner.client else None
        return dict(connected=bool(not self.owner.closed and transport and transport.is_authenticated() and transport.is_active()),
                    host=self.connection['host'], port=self.connection.get('port', 22), username=self.connection['username'],
                    fingerprint=getattr(self, 'host_fingerprint', ''))

    def status(self):
        return dict(self._connection_status(), **self._default_terminal.status())

    def close(self):
        self.owner.close()
        with self._lock:
            channels = list(self._channels)
            self._channels.clear()
        for channel in channels:
            close_quietly(channel)

    def _open_channel(self, cancel, timeout):
        if not self._connection_status()['connected']:
            raise ValueError('SSH 会话未连接；未自动重连')
        cancelled(cancel)
        transport = self.owner.client.get_transport()
        # Use Paramiko's per-channel timeout. Cancelling one open must never tear
        # down a shared transport, including when it returns a late channel.
        channel = transport.open_session(timeout=timeout)
        try:
            with self._lock:
                cancelled(cancel)
                if self.owner.closed:
                    raise ValueError('SSH 会话已关闭')
                self._channels.add(channel)
            return channel
        except BaseException:
            close_quietly(channel)
            raise

    def _release_channel(self, channel):
        close_quietly(channel)
        with self._lock:
            self._channels.discard(channel)

    @contextmanager
    def channel(self, cancel=None, timeout=30, sftp=False):
        channel = self._open_channel(cancel, min(timeout, 30))
        try:
            channel.settimeout(min(timeout, 5))
            with watch(channel, cancel, timeout):
                if sftp:
                    channel.invoke_subsystem('sftp')
                    yield paramiko.SFTPClient(channel)
                else:
                    yield channel
        finally:
            self._release_channel(channel)

    def execute(self, command, timeout=30, max_bytes=256 * 1024, cancel=None):
        stdout, stderr = bytearray(), bytearray()
        total = 0
        with self.channel(cancel, timeout) as channel:
            channel.exec_command(command)
            while True:
                cancelled(cancel)
                read = False
                for ready, receive, output in ((channel.recv_ready, channel.recv, stdout),
                                                (channel.recv_stderr_ready, channel.recv_stderr, stderr)):
                    if ready():
                        raw = receive(16384)
                        total += len(raw)
                        room = max(0, max_bytes - len(stdout) - len(stderr))
                        output.extend(raw[:room])
                        read = True
                if channel.exit_status_ready() and not channel.recv_ready() and not channel.recv_stderr_ready():
                    code = channel.recv_exit_status()
                    break
                if channel.closed and not read:
                    code = -1
                    break
                if not read:
                    time.sleep(.005)
        return dict(status='passed' if code == 0 else 'failed', exit_code=code,
                    stdout=stdout.decode('utf-8', errors='replace'), stderr=stderr.decode('utf-8', errors='replace'),
                    bytes_received=total, truncated=total > len(stdout) + len(stderr))

    def operation(self, operation='status', parameters=None, cancel=None):
        p = validate_operation(operation, parameters)
        cancelled(cancel)
        if operation == 'status':
            return self.status()
        if operation.startswith('terminal_'):
            return self.terminal_operation(operation, p, cancel)
        # Commands/file operations are explicit and serialized; terminal I/O stays independent.
        if not self._operation_lock.acquire(blocking=False):
            raise ValueError('SSH 正在执行另一个命令/文件任务，请等待完成')
        try:
            if operation == 'exec':
                return self.execute(cancel=cancel, **p)
            if operation == 'diagnostics':
                from aibox.core.linux_tools import diagnostics
                return diagnostics(self, p, cancel)
            with self.channel(cancel, p.get('timeout', 60), sftp=True) as sftp:
                if operation == 'list':
                    entries = []
                    iterator = sftp.listdir_iter(p.get('path', '/'), read_aheads=1)
                    for item in iterator:
                        cancelled(cancel)
                        if len(entries) >= p.get('limit', 200):
                            return dict(entries=entries, truncated=True)
                        entries.append(self._attributes(item, item.filename))
                    return dict(entries=entries, truncated=False)
                if operation == 'stat':
                    return self._attributes(sftp.lstat(p['path']), p['path'])
                if operation == 'mkdir':
                    sftp.mkdir(p['path'], p.get('mode', 0o755))
                    return dict(path=p['path'], created=True)
                if operation == 'logs':
                    return self.read_log(sftp, p, cancel)
                if operation == 'upload':
                    return self.upload(sftp, p, cancel)
                return self.download(sftp, p, cancel)
        finally:
            self._operation_lock.release()

    @staticmethod
    def _attributes(item, name):
        mode = item.st_mode or 0
        return dict(name=name, size=item.st_size, mtime=item.st_mtime, mode=mode & 0o7777,
                    kind='directory' if stat.S_ISDIR(mode) else 'file' if stat.S_ISREG(mode) else 'symlink' if stat.S_ISLNK(mode) else 'other')

    @staticmethod
    def read_log(sftp, p, cancel=None):
        before = sftp.stat(p['path'])
        if not stat.S_ISREG(before.st_mode):
            raise ValueError('日志路径须为普通文件')
        maximum = p.get('max_bytes', 65536)
        offset = max(0, before.st_size - maximum)
        with sftp.open(p['path'], 'rb') as stream:
            stream.seek(offset)
            cancelled(cancel)
            raw = stream.read(maximum)
        after = sftp.stat(p['path'])
        return dict(path=p['path'], size=before.st_size, offset=offset, bytes_read=len(raw),
                    text='\n'.join(raw.decode('utf-8', errors='replace').splitlines()[-p.get('lines', 100):]),
                    truncated=offset > 0 or len(raw.splitlines()) > p.get('lines', 100),
                    changed_during_read=(before.st_size, before.st_mtime) != (after.st_size, after.st_mtime))

    def upload(self, sftp, p, cancel):
        source = resolve_path(p['local'], self.base_dir)
        before = source.stat()
        if not source.is_file() or before.st_size > MAX_FILE:
            raise ValueError('上传文件须存在且不超过 512 MiB')
        target = remote_path(p['remote'])
        existing = None
        try:
            existing = sftp.lstat(target)
        except OSError as exc:
            if getattr(exc, 'errno', None) != 2:
                raise
        if existing is not None and (not p.get('overwrite', False) or not stat.S_ISREG(existing.st_mode)):
            raise ValueError('远端目标已存在；覆盖必须显式启用，且目标须为普通文件')
        temporary = str(PurePosixPath(target).with_name('.' + PurePosixPath(target).name + '.aibox-' + uuid.uuid4().hex + '.part'))
        digest = hashlib.sha256()
        count = 0
        created = False
        try:
            with sftp.open(temporary, 'wx') as output, source.open('rb') as stream:
                created = True
                while True:
                    cancelled(cancel)
                    raw = stream.read(65536)
                    if not raw:
                        break
                    count += len(raw)
                    if count > MAX_FILE:
                        raise ValueError('上传文件已增长超过 512 MiB')
                    output.write(raw)
                    digest.update(raw)
            after = source.stat()
            if count != before.st_size or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise ValueError('上传期间本地文件发生变化，未发布到目标路径')
            verified = False
            if p.get('verify', True):
                check = hashlib.sha256()
                read = 0
                with sftp.open(temporary, 'rb') as stream:
                    while True:
                        cancelled(cancel)
                        raw = stream.read(65536)
                        if not raw:
                            break
                        read += len(raw)
                        if read > MAX_FILE:
                            raise ValueError('远端校验文件超限')
                        check.update(raw)
                if read != count or check.digest() != digest.digest():
                    raise ValueError('上传 SHA256 回读校验失败，未发布到目标路径')
                verified = True
            mode = p.get('mode', existing.st_mode & 0o777 if existing else 0o644)
            sftp.chmod(temporary, mode)
            cancelled(cancel)
            if p.get('overwrite', False):
                # No remove-then-rename fallback: unsupported extension keeps original intact.
                sftp.posix_rename(temporary, target)
            else:
                sftp.rename(temporary, target)
            created = False
            return dict(status='passed', local=str(source), remote=target, size=count,
                        sha256=digest.hexdigest(), verified=verified, mode=mode)
        finally:
            if created:
                try:
                    sftp.remove(temporary)
                except OSError:
                    pass

    def download(self, sftp, p, cancel):
        target = resolve_path(p['local'], self.base_dir)
        if target.exists() or target.is_symlink():
            raise ValueError('下载目标必须为新文件，不覆盖本地文件')
        before = sftp.stat(p['remote'])
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_FILE:
            raise ValueError('下载源须为不超过 512 MiB 的普通文件')
        target.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        count = 0
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=target.parent, prefix='.aibox-', delete=False) as output:
                temporary = Path(output.name)
                with sftp.open(p['remote'], 'rb') as stream:
                    while True:
                        cancelled(cancel)
                        raw = stream.read(65536)
                        if not raw:
                            break
                        count += len(raw)
                        if count > MAX_FILE:
                            raise ValueError('下载文件已增长超过 512 MiB')
                        output.write(raw)
                        digest.update(raw)
            after = sftp.stat(p['remote'])
            if count != before.st_size or (before.st_size, before.st_mtime) != (after.st_size, after.st_mtime):
                raise ValueError('下载期间远端文件发生变化，未发布本地输出')
            cancelled(cancel)
            os.link(temporary, target)  # Atomic no-clobber publish, including Windows NTFS.
            return dict(status='passed', remote=p['remote'], local=str(target), size=count, sha256=digest.hexdigest())
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def terminal_operation(self, operation, p, cancel=None):
        return self._default_terminal.operation(operation, p, cancel)


class _SSHTerminal:
    """One PTY on a parent session. Revocation never closes the transport."""

    def __init__(self, session):
        self._session = session
        self._lock = session._lock
        self._channel = None
        self._opening = None
        self._revoked = False
        self._error = ''
        self.inbox = TerminalInbox()

    def status(self):
        with self._lock:
            opened = (not self._revoked and not self._session.owner.closed and self._opening is None
                      and self._channel is not None and not self._channel.closed)
            return dict(terminal_open=opened, terminal_error=self._error)

    def _check(self):
        if self._revoked or self._session.owner.closed:
            raise ValueError('SSH 终端视图已关闭')

    def close(self):
        self._close(revoke=True)

    def _close(self, revoke=False):
        with self._lock:
            if revoke:
                self._revoked = True
                self.inbox.reset()
            self._opening = None
            channel, self._channel = self._channel, None
        if channel is not None:
            self._session._release_channel(channel)

    def _open(self, p, cancel):
        with self._lock:
            self._check()
            if self._opening is not None or self.status()['terminal_open']:
                raise ValueError('SSH 终端已打开')
            # A concurrent close invalidates this attempt even if open_session
            # hasn't returned a channel to interrupt yet.
            token = self._opening = object()
        channel = None
        try:
            channel = self._session._open_channel(cancel, 10)
            with self._lock:
                self._check()
                if self._opening is not token:
                    raise ValueError('SSH 终端打开已取消')
                self._channel = channel
            with watch(channel, cancel, 10):
                channel.get_pty(term='xterm-256color', width=p.get('columns', 80), height=p.get('lines', 24))
                channel.invoke_shell()
            channel.settimeout(.2)
            with self._lock:
                self._check()
                if self._opening is not token or channel.closed:
                    raise ValueError('SSH 终端打开已取消')
                self.inbox.reset(channel)
                self._error = ''
                self._opening = None
                threading.Thread(target=self._receive, args=(channel,), daemon=True).start()
                return dict(self._session._connection_status(), **self.status())
        except BaseException:
            with self._lock:
                if self._opening is token:
                    self._opening = None
                if self._channel is channel:
                    self._channel = None
            if channel is not None:
                self._session._release_channel(channel)
            raise

    def _receive(self, channel):
        try:
            while not self._session.owner.closed and not channel.closed:
                try:
                    raw = channel.recv(16384)
                except socket.timeout:
                    continue
                if not raw:
                    break
                with self._lock:
                    if self._channel is not channel:
                        break
                    self.inbox.push(channel, raw)
                    if self.inbox.error:
                        self._error = TERMINAL_OVERFLOW
                        break
        except Exception as exc:
            with self._lock:
                if not self._session.owner.closed and self._channel is channel:
                    self._error = str(exc)
        finally:
            with self._lock:
                if self._channel is channel:
                    self._channel = None
            self._session._release_channel(channel)

    def operation(self, operation, parameters=None, cancel=None):
        if not isinstance(operation, str) or not operation.startswith('terminal_'):
            raise ValueError('SSH 终端视图仅支持终端操作')
        p = validate_operation(operation, parameters)
        cancelled(cancel)
        with self._lock:
            self._check()
            if operation == 'terminal_read':
                raw, error = self.inbox.take(p.get('maximum', 16384))
                return dict(hex=raw.hex(' '), bytes=len(raw), error=TERMINAL_OVERFLOW if error else self._error,
                            **self._session._connection_status(), **self.status())
            channel = self._channel if self.status()['terminal_open'] else None
        if operation == 'terminal_close':
            self._close()
            return dict(terminal_open=False)
        if operation == 'terminal_open':
            return self._open(p, cancel)
        if channel is None:
            raise ValueError('请先打开 SSH 终端')
        with watch(channel, cancel, 5):
            if operation == 'terminal_resize':
                channel.resize_pty(width=p.get('columns', 80), height=p.get('lines', 24))
                return dict(columns=p.get('columns', 80), lines=p.get('lines', 24))
            raw = p['text'].encode() if 'text' in p else bytes.fromhex(p['hex'])
            try:
                channel.sendall(raw)
            except BaseException:
                close_quietly(channel)
                raise
            return dict(bytes_sent=len(raw))
