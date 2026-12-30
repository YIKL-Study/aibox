"""Linux CI exercises the same client against actual OpenSSH and /proc."""
import getpass
import os
import shlex
import shutil
import socket
import subprocess
import time

import paramiko
import pytest

from aibox.core.ssh_session import SSHSession, fingerprint


@pytest.mark.skipif(os.name == 'nt', reason='OpenSSH server integration uses the Linux runner')
def test_real_openssh_exec_sftp_verified_deployment_and_diagnostics(tmp_path):
    sshd = shutil.which('sshd') or ('/usr/sbin/sshd' if os.path.isfile('/usr/sbin/sshd') else None)
    if sshd is None:
        if os.environ.get('CI'):
            pytest.fail('Linux CI must install openssh-server')
        pytest.skip('OpenSSH server not installed')
    host_key = paramiko.RSAKey.generate(2048)
    client_key = paramiko.RSAKey.generate(2048)
    host_path, client_path = tmp_path / 'host_key', tmp_path / 'client_key'
    host_key.write_private_key_file(str(host_path))
    client_key.write_private_key_file(str(client_path))
    host_path.chmod(0o600)
    client_path.chmod(0o600)
    authorized = tmp_path / 'authorized_keys'
    authorized.write_text(client_key.get_name() + ' ' + client_key.get_base64() + '\n')
    with socket.socket() as bound:
        bound.bind(('127.0.0.1', 0))
        port = bound.getsockname()[1]
    config = tmp_path / 'sshd_config'
    config.write_text(f'Port {port}\nListenAddress 127.0.0.1\nHostKey {host_path}\nPidFile {tmp_path / "pid"}\n'
                      f'AuthorizedKeysFile {authorized}\nStrictModes no\nUsePAM no\nPasswordAuthentication no\n'
                      'PubkeyAuthentication yes\nPermitRootLogin prohibit-password\nPrintLastLog no\n'
                      'Subsystem sftp internal-sftp\nLogLevel ERROR\n')
    log = (tmp_path / 'sshd.log').open('w+')
    process = subprocess.Popen([sshd, '-D', '-e', '-f', str(config)], stdout=log, stderr=log)
    session = None
    try:
        end = time.monotonic() + 5
        while time.monotonic() < end:
            if process.poll() is not None:
                log.seek(0)
                pytest.fail('OpenSSH exited: ' + log.read())
            try:
                with socket.create_connection(('127.0.0.1', port), timeout=.1):
                    break
            except OSError:
                time.sleep(.02)
        connection = dict(host='127.0.0.1', port=port, username=getpass.getuser(),
                          key_filename=str(client_path), host_fingerprint=fingerprint(host_key), timeout=5)
        session = SSHSession(connection)
        command = session.operation('exec', dict(command="printf 'NATIVE_OK\\n'; printf 'ERR\\n' >&2"))
        assert command['exit_code'] == 0 and command['stdout'] == 'NATIVE_OK\n' and command['stderr'] == 'ERR\n'
        source = tmp_path / 'local.sh'
        source.write_bytes(b'#!/bin/sh\nprintf "DEPLOY_OK\\n"\n')
        remote = str(tmp_path / 'remote-app.sh')
        uploaded = session.operation('upload', dict(local=str(source), remote=remote, mode=0o755))
        assert uploaded['verified']
        deployed = session.operation('exec', dict(command=shlex.quote(remote)))
        assert deployed['exit_code'] == 0 and deployed['stdout'] == 'DEPLOY_OK\n'
        result = session.operation('diagnostics')
        assert result['memory_bytes']['MemTotal'] > 0 and result['interfaces']
        assert result['disk_usage']['exit_code'] == 0
        assert result['cpu_percent'] is None or 0 <= result['cpu_percent'] <= 100
    finally:
        if session:
            session.close()
        process.terminate()
        try:
            process.wait(5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(5)
        log.close()
