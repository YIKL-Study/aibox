import hashlib
import threading
import time

import pytest

from aibox.core.linux_tools import execute, LinuxFailure
from aibox.core.ssh_session import SSHSession, fingerprint, probe_host, validate_connection, validate_operation
from tests.ssh_fixture import SSHBoard


@pytest.fixture
def board(tmp_path):
    value = SSHBoard(tmp_path / 'board')
    try:
        yield value
    finally:
        value.close()


def test_real_ssh_probe_pin_auth_and_command(board):
    pin = probe_host(board.connection)
    assert not pin['verified'] and pin['fingerprint'] == fingerprint(board.host_key)
    session = SSHSession(board.connection)
    try:
        result = session.operation('exec', {'command': 'ok'})
        assert result['status'] == 'passed' and result['exit_code'] == 0
        assert result['stdout'] == 'READY\n' and result['stderr'] == 'diagnostic\n'
    finally:
        session.close()
    assert not session.status()['connected']


def test_unknown_and_changed_keys_never_authenticate(board):
    connection = dict(board.connection)
    connection.pop('host_fingerprint')
    with pytest.raises(ValueError, match='未信任'):
        SSHSession(connection)
    connection['host_fingerprint'] = 'SHA256:' + 'A' * 43
    with pytest.raises(ValueError, match='指纹不匹配'):
        SSHSession(connection)
    assert not board.commands


def test_known_hosts_and_password_environment(board, tmp_path, monkeypatch):
    known = tmp_path / 'known_hosts'
    known.write_text(f'[127.0.0.1]:{board.port} {board.host_key.get_name()} {board.host_key.get_base64()}\n')
    connection = dict(board.connection, known_hosts=str(known), password_env='AIBOX_TEST_SSH_PASSWORD')
    connection.pop('host_fingerprint')
    connection.pop('key_filename')
    monkeypatch.setenv('AIBOX_TEST_SSH_PASSWORD', 'test-only-password')
    session = SSHSession(connection)
    try:
        assert session.status()['connected']
        assert 'password' not in str(session.status())
    finally:
        session.close()


def test_command_failure_output_limits_timeout_and_no_replay(board):
    session = SSHSession(board.connection)
    try:
        failed = session.operation('exec', dict(command='fail'))
        assert failed['status'] == 'failed' and failed['exit_code'] == 7
        large = session.operation('exec', dict(command='large', max_bytes=100))
        assert large['truncated'] and large['bytes_received'] == 131072
        assert len(large['stdout']) + len(large['stderr']) == 100
        with pytest.raises(TimeoutError, match='超时'):
            session.operation('exec', dict(command='never', timeout=.1))
        assert board.commands.count('never') == 1
        assert session.status()['connected']
    finally:
        session.close()


def test_sftp_roundtrip_atomic_publication_and_tail(board, tmp_path):
    source = tmp_path / 'app.bin'
    data = bytes(range(256)) * 900
    source.write_bytes(data)
    session = SSHSession(board.connection)
    try:
        result = session.operation('upload', dict(local=str(source), remote='/app.bin'))
        assert result['verified'] and result['sha256'] == hashlib.sha256(data).hexdigest()
        assert (board.root / 'app.bin').read_bytes() == data
        with pytest.raises(ValueError, match='已存在'):
            session.operation('upload', dict(local=str(source), remote='/app.bin'))
        source.write_bytes(b'new')
        session.operation('upload', dict(local=str(source), remote='/app.bin', overwrite=True, mode=0o755))
        assert (board.root / 'app.bin').read_bytes() == b'new'
        target = tmp_path / 'download.bin'
        result = session.operation('download', dict(remote='/app.bin', local=str(target)))
        assert target.read_bytes() == b'new' and result['size'] == 3
        with pytest.raises(ValueError, match='新文件'):
            session.operation('download', dict(remote='/app.bin', local=str(target)))
        (board.root / 'system.log').write_text('first\nsecond\nlast\n')
        log = session.operation('logs', dict(path='/system.log', lines=2))
        assert log['text'] == 'second\nlast' and log['truncated']
        listing = session.operation('list', dict(path='/', limit=1))
        assert len(listing['entries']) == 1 and listing['truncated']
        assert not list(board.root.glob('*.part'))
    finally:
        session.close()


def test_terminal_real_pty_request_resize_and_bidirectional_data(board):
    session = SSHSession(board.connection)
    try:
        assert session.operation('terminal_open')['terminal_open']
        reply = bytearray()
        end = time.monotonic() + 2
        while b'BOARD$' not in reply and time.monotonic() < end:
            reply.extend(bytes.fromhex(session.operation('terminal_read')['hex']))
            time.sleep(.01)
        assert b'BOARD$' in reply
        assert session.operation('terminal_send', dict(text='echo hello\r'))['bytes_sent'] == 11
        session.operation('terminal_resize', dict(columns=100, lines=30))
        end = time.monotonic() + 2
        while (100, 30) not in board.sizes and time.monotonic() < end:
            time.sleep(.01)
        assert (100, 30) in board.sizes
        session.operation('terminal_close')
    finally:
        session.close()


def test_ssh_terminal_overflow_reports_missing_data_and_closes_channel(board):
    session = SSHSession(board.connection)
    try:
        session._terminal_inbox.capacity = 32
        session.operation('terminal_open')
        session.operation('terminal_send', dict(text='x' * 100))
        end = time.monotonic() + 3
        while not session.status()['terminal_error'] and time.monotonic() < end:
            time.sleep(.01)
        result = session.operation('terminal_read')
        assert '缺失内容未记录' in result['error'] and '串口日志' not in result['error']
        assert not result['bytes']
        end = time.monotonic() + 1
        while session.status()['terminal_open'] and time.monotonic() < end:
            time.sleep(.01)
        assert not session.status()['terminal_open']
    finally:
        session.close()


def test_batch_failure_preserves_evidence_and_stops_next_command(board):
    with pytest.raises(LinuxFailure) as info:
        execute('batch', board.connection, {'operations': [
            dict(operation='exec', parameters=dict(command='fail')),
            dict(operation='exec', parameters=dict(command='must-not-run'))]})
    assert info.value.result['status'] == 'failed'
    assert info.value.result['results'][0]['result']['exit_code'] == 7
    assert 'must-not-run' not in board.commands


def test_disconnect_cancels_waiting_command(board):
    session = SSHSession(board.connection)
    results = []
    def work():
        try:
            results.append(session.operation('exec', dict(command='never', timeout=10)))
        except Exception as exc:
            results.append(str(exc))
    thread = threading.Thread(target=work)
    thread.start()
    end = time.monotonic() + 2
    while 'never' not in board.commands and time.monotonic() < end:
        time.sleep(.01)
    session.close()
    thread.join(2)
    assert not thread.is_alive() and results


def test_unsupported_atomic_replace_keeps_original_and_cleans_staging(board, tmp_path, monkeypatch):
    import paramiko
    from tests.ssh_fixture import Files
    (board.root / 'app').write_bytes(b'original')
    local = tmp_path / 'replacement'
    local.write_bytes(b'new')
    monkeypatch.setattr(Files, 'posix_rename', lambda *args: paramiko.SFTP_OP_UNSUPPORTED)
    session = SSHSession(board.connection)
    try:
        with pytest.raises(OSError):
            session.operation('upload', dict(local=str(local), remote='/app', overwrite=True))
        assert (board.root / 'app').read_bytes() == b'original'
        assert not list(board.root.glob('.*.part'))
    finally:
        session.close()


def test_download_publish_race_never_overwrites_local_file(board, tmp_path, monkeypatch):
    import aibox.core.ssh_session as module
    (board.root / 'source').write_bytes(b'download')
    target = tmp_path / 'target'
    original_link = module.os.link
    def concurrent_create(source, destination):
        target.write_bytes(b'another writer')
        return original_link(source, destination)
    monkeypatch.setattr(module.os, 'link', concurrent_create)
    session = SSHSession(board.connection)
    try:
        with pytest.raises(FileExistsError):
            session.operation('download', dict(remote='/source', local=str(target)))
        assert target.read_bytes() == b'another writer'
        assert not list(tmp_path.glob('.aibox-*'))
    finally:
        session.close()


def test_upload_changed_source_never_publishes(board, tmp_path, monkeypatch):
    from tests.ssh_fixture import Handle
    source = tmp_path / 'changing.bin'
    source.write_bytes(b'x' * 200000)
    original_write = Handle.write
    changed = threading.Event()
    def change(handle, offset, data):
        if not changed.is_set():
            changed.set()
            source.write_bytes(b'y' * 200001)
        return original_write(handle, offset, data)
    monkeypatch.setattr(Handle, 'write', change)
    session = SSHSession(board.connection)
    try:
        with pytest.raises(ValueError, match='发生变化'):
            session.operation('upload', dict(local=str(source), remote='/app.bin'))
        assert not (board.root / 'app.bin').exists()
        assert not list(board.root.glob('.*.part'))
    finally:
        session.close()


@pytest.mark.parametrize('value', [{'host':'ssh://board','username':'root'}, {'password':'secret'}, {'port':True}])
def test_invalid_connection_is_rejected(value):
    with pytest.raises(ValueError):
        validate_connection(value)


@pytest.mark.parametrize('op,params', [('upload',{'local':'x','remote':'~/x'}), ('exec',{'command':'x','timeout':float('nan')}),
    ('terminal_send',{'text':'x','hex':'00'}), ('terminal_resize',{'lines':1000}), ('exec',{'command':'x','unknown':1})])
def test_invalid_operation_is_rejected(op, params):
    with pytest.raises(ValueError):
        validate_operation(op, params)
