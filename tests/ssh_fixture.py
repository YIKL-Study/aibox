"""Real encrypted SSH/SFTP loopback fixture; commands emulate a test board."""
import errno
import os
import socket
import stat
import threading
import time
from pathlib import Path

import paramiko

from aibox.core.ssh_session import fingerprint


class Handle(paramiko.SFTPHandle):
    def stat(self):
        return paramiko.SFTPAttributes.from_stat(os.fstat((self.readfile or self.writefile).fileno()))


class Files(paramiko.SFTPServerInterface):
    def __init__(self, server, root):
        super().__init__(server)
        self.root = Path(root).resolve()

    def path(self, name):
        path = (self.root / name.lstrip('/')).resolve()
        if not path.is_relative_to(self.root):
            raise PermissionError(errno.EACCES, 'outside test root')
        return path

    def stat(self, name):
        try:
            return paramiko.SFTPAttributes.from_stat(self.path(name).stat())
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    lstat = stat

    def list_folder(self, name):
        try:
            result = []
            for path in self.path(name).iterdir():
                item = paramiko.SFTPAttributes.from_stat(path.stat())
                item.filename = path.name
                result.append(item)
            return result
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    def open(self, name, flags, attr):
        try:
            fd = os.open(self.path(name), flags | getattr(os, 'O_BINARY', 0), attr.st_mode or 0o644)
            stream = os.fdopen(fd, 'r+b' if flags & os.O_RDWR else 'wb' if flags & os.O_WRONLY else 'rb')
            handle = Handle(flags)
            handle.readfile = stream if not flags & os.O_WRONLY else None
            handle.writefile = stream if flags & (os.O_RDWR | os.O_WRONLY) else None
            return handle
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    def remove(self, name):
        try:
            self.path(name).unlink()
            return paramiko.SFTP_OK
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    def rename(self, old, new):
        if self.path(new).exists():
            return paramiko.SFTP_FAILURE
        return self.posix_rename(old, new)

    def posix_rename(self, old, new):
        try:
            os.replace(self.path(old), self.path(new))
            return paramiko.SFTP_OK
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    def mkdir(self, name, attr):
        try:
            self.path(name).mkdir(mode=attr.st_mode or 0o755)
            return paramiko.SFTP_OK
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    def chattr(self, name, attr):
        try:
            paramiko.SFTPServer.set_file_attr(str(self.path(name)), attr)
            return paramiko.SFTP_OK
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)


class Board(paramiko.ServerInterface):
    def __init__(self, fixture):
        self.fixture = fixture

    def get_allowed_auths(self, username):
        return 'publickey,password'

    def check_auth_password(self, username, password):
        return paramiko.AUTH_SUCCESSFUL if username == 'tester' and password == 'test-only-password' else paramiko.AUTH_FAILED

    def check_auth_publickey(self, username, key):
        return paramiko.AUTH_SUCCESSFUL if username == 'tester' and key == self.fixture.client_key else paramiko.AUTH_FAILED

    def check_channel_request(self, kind, channel_id):
        return paramiko.OPEN_SUCCEEDED if kind == 'session' else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_exec_request(self, channel, command):
        self.fixture.commands.append(command.decode())
        def run():
            # Let Paramiko send CHANNEL_SUCCESS before a fast command closes.
            time.sleep(.02)
            try:
                if command == b'never':
                    channel.sendall(b'waiting\n')
                    while not channel.closed and not self.fixture.closed.is_set():
                        time.sleep(.01)
                    return
                if command == b'large':
                    channel.sendall(b'x' * 65536)
                    channel.sendall_stderr(b'y' * 65536)
                    code = 0
                elif command == b'fail':
                    channel.sendall_stderr(b'compile failed\n')
                    code = 7
                elif command == b'df -Pk':
                    channel.sendall(b'Filesystem 1024-blocks Used Available Capacity Mounted on\n/dev/root 1000 250 750 25% /\n')
                    code = 0
                else:
                    channel.sendall(b'READY\n')
                    channel.sendall_stderr(b'diagnostic\n')
                    code = 0
                channel.send_exit_status(code)
            except (OSError, EOFError):
                pass
            finally:
                try:channel.close()
                except (OSError,EOFError):pass
        threading.Thread(target=run, daemon=True).start()
        return True

    def check_channel_pty_request(self, channel, term, width, height, pixelwidth, pixelheight, modes):
        self.fixture.sizes.append((width, height))
        return True

    def check_channel_window_change_request(self, channel, width, height, pixelwidth, pixelheight):
        self.fixture.sizes.append((width, height))
        return True

    def check_channel_shell_request(self, channel):
        def run():
            try:
                channel.sendall(b'\x1b[32mBOARD$ \x1b[0m')
                while not channel.closed and not self.fixture.closed.is_set():
                    raw = channel.recv(4096)
                    if not raw:
                        break
                    self.fixture.keystrokes.extend(raw)
                    channel.sendall(raw.replace(b'\x03', b'^C\r\nBOARD$ '))
            except (OSError, EOFError):
                pass
            finally:
                try:channel.close()
                except (OSError,EOFError):pass
        threading.Thread(target=run, daemon=True).start()
        return True


class SSHBoard:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.host_key = paramiko.RSAKey.generate(2048)
        self.client_key = paramiko.RSAKey.generate(2048)
        self.key_path = self.root.parent / ('client-' + self.root.name)
        self.client_key.write_private_key_file(str(self.key_path))
        self.closed = threading.Event()
        self.commands, self.sizes, self.keystrokes = [], [], bytearray()
        self.transports = []
        self.sock = socket.socket()
        self.sock.bind(('127.0.0.1', 0))
        self.port = self.sock.getsockname()[1]
        self.sock.listen()
        self.sock.settimeout(.1)
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    @property
    def connection(self):
        return dict(host='127.0.0.1', port=self.port, username='tester', key_filename=str(self.key_path),
                    host_fingerprint=fingerprint(self.host_key), timeout=5)

    def serve(self):
        while not self.closed.is_set():
            try:
                sock, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            transport = paramiko.Transport(sock)
            self.transports.append(transport)
            transport.add_server_key(self.host_key)
            transport.set_subsystem_handler('sftp', paramiko.SFTPServer, Files, root=self.root)
            try:
                transport.start_server(server=Board(self))
            except (OSError, EOFError, paramiko.SSHException):
                transport.close()

    def close(self):
        self.closed.set()
        self.sock.close()
        for transport in self.transports:
            transport.close()
        self.thread.join(1)
