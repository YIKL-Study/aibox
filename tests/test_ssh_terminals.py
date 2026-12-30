"""Independent PTYs on one simulated SSH transport. No sockets are opened."""
import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from aibox.core import ssh_session


class Channel:
    def __init__(self):
        self.closed = False
        self.rx = queue.Queue()
        self.tx = []
        self.size = None

    def close(self):
        self.closed = True
        self.rx.put(b'')

    def get_pty(self, term, width, height):
        assert term == 'xterm-256color'
        self.size = (width, height)

    def invoke_shell(self):
        assert not self.closed

    def settimeout(self, timeout):
        pass

    def recv(self, maximum):
        return self.rx.get(timeout=4)

    def sendall(self, raw):
        self.tx.append(raw)

    def resize_pty(self, width, height):
        self.size = (width, height)


class Transport:
    def __init__(self):
        self.channels = []
        self.closed = False

    def is_active(self):
        return not self.closed

    is_authenticated = is_active

    def open_session(self, timeout):
        channel = Channel()
        self.channels.append(channel)
        return channel

    def close(self):
        self.closed = True


@pytest.fixture
def connected(monkeypatch):
    transport = Transport()
    client = SimpleNamespace(get_transport=lambda: transport, close=transport.close,
                             connect=lambda *a, **kw: None, load_system_host_keys=lambda: None,
                             set_missing_host_key_policy=lambda policy: None)
    transport.get_remote_server_key = lambda: SimpleNamespace(asbytes=lambda: b'host-key')
    monkeypatch.setattr(ssh_session.paramiko, 'SSHClient', lambda: client)
    monkeypatch.setattr(ssh_session, 'connect_socket', lambda *args: None)
    session = ssh_session.SSHSession(dict(username='user', host='example.test'))
    try:
        yield session, transport
    finally:
        session.close()


def read(view):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        data = view.operation('terminal_read')
        if data['bytes'] or data['error']:
            return data
        time.sleep(.005)
    pytest.fail('terminal delivered no bytes or error')


def test_independent_ssh_views_share_transport_only(connected):
    session, transport = connected
    first, other = session.new_terminal(), session.new_terminal()
    assert not transport.channels and not first.status()['terminal_open']
    session.operation('terminal_open')
    assert not first.status()['terminal_open']
    first.operation('terminal_open')
    other.operation('terminal_open')
    cli, gui, second = transport.channels
    cli.rx.put(b'cli')
    gui.rx.put(b'first')
    second.rx.put(b'second')
    assert bytes.fromhex(read(first)['hex']) == b'first'
    assert bytes.fromhex(read(session)['hex']) == b'cli'
    assert bytes.fromhex(read(other)['hex']) == b'second'
    first.operation('terminal_send', dict(text='hello'))
    first.operation('terminal_resize', dict(columns=100, lines=30))
    assert gui.tx == [b'hello'] and not cli.tx and not second.tx
    assert gui.size == (100, 30) and cli.size == second.size == (80, 24)
    first.operation('terminal_close')
    assert gui.closed and not cli.closed and not second.closed
    first.operation('terminal_open')
    first.close()
    first.close()
    assert transport.channels[-1].closed and not first.status()['terminal_open']
    with pytest.raises(ValueError):
        first.operation('terminal_open')
    assert not transport.closed and session.status()['terminal_open'] and other.status()['terminal_open']
    session.close()
    assert all(channel.closed for channel in transport.channels)
    assert not other.status()['terminal_open']
    with pytest.raises(ValueError):
        other.operation('terminal_open')


def test_ssh_view_rejects_non_terminal_operations_and_preserves_parameter_validation(connected):
    session, transport = connected
    view = session.new_terminal()
    for op, params in [('exec', {'command': 'uname'}), ('list', {}), ('terminal_open', {'columns': 2}),
                       ('terminal_read', {'maximum': -1}), ('terminal_send', {'hex': 'invalid'})]:
        with pytest.raises(ValueError):
            view.operation(op, params)
    assert not transport.channels


def test_cli_overflow_does_not_close_gui_view(connected):
    session, transport = connected
    session._terminal_inbox.capacity = 2
    session.operation('terminal_open')
    view = session.new_terminal()
    view.operation('terminal_open')
    cli, gui = transport.channels
    cli.rx.put(b'overflow')
    gui.rx.put(b'ready')
    assert '缺失内容未记录' in read(session)['error']
    assert bytes.fromhex(read(view)['hex']) == b'ready'
    assert view.status()['terminal_open'] and not view.status()['terminal_error']


@pytest.mark.parametrize('interrupt', ['revoke', 'cancel', 'parent'])
def test_late_ssh_open_never_resurrects_a_channel(connected, interrupt):
    session, transport = connected
    session.operation('terminal_open')
    view = session.new_terminal()
    entered, release, cancel = threading.Event(), threading.Event(), threading.Event()
    original = transport.open_session

    def slow(timeout):
        entered.set()
        assert release.wait(2)
        return original(timeout)

    transport.open_session = slow
    with ThreadPoolExecutor(max_workers=1) as pool:
        opening = pool.submit(view.operation, 'terminal_open', None, cancel)
        try:
            assert entered.wait(1)
            if interrupt == 'revoke':
                view.close()
            elif interrupt == 'parent':
                session.close()
            else:
                cancel.set()
                time.sleep(.07)
            assert transport.closed == (interrupt == 'parent')
        finally:
            release.set()
        with pytest.raises(ValueError):
            opening.result(timeout=2)
    assert transport.channels[-1].closed and not view.status()['terminal_open']
    assert session.status()['terminal_open'] == (interrupt != 'parent')


def test_revoking_an_inflight_send_only_interrupts_its_own_channel(connected):
    session, transport = connected
    session.operation('terminal_open')
    view = session.new_terminal()
    view.operation('terminal_open')
    cli, gui = transport.channels
    entered = threading.Event()
    closed = threading.Event()
    original_close = gui.close

    def waiting_send(raw):
        entered.set()
        assert closed.wait(2)
        raise OSError('closed')

    def close_gui():
        original_close()
        closed.set()

    gui.sendall, gui.close = waiting_send, close_gui
    with ThreadPoolExecutor(max_workers=1) as pool:
        sent = pool.submit(view.operation, 'terminal_send', dict(text='test'))
        assert entered.wait(1)
        view.close()
        with pytest.raises(OSError):
            sent.result(timeout=2)
    assert gui.closed and not transport.closed and not cli.closed
    assert session.operation('terminal_send', dict(text='ok'))['bytes_sent'] == 2
    assert cli.tx == [b'ok']
