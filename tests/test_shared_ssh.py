"""The desktop is a client of the selected SSH endpoint, never its owner."""
import threading

import pytest

from aibox.ui.linux_workbench import LinuxWorkbenchPage


class Endpoint:
    kind = 'ssh'
    session_id = 'example-session'
    connection_id = 'example-connection'
    base_dir = '/session-root'

    def __init__(self):
        self.state = dict(connected=True, host='board.test', username='guest', port=2200,
                          fingerprint='SHA256:example', terminal_open=False)
        self.calls = []
        self.gate = threading.Event()
        self.gate.set()

    def status(self):
        return dict(self.state)

    def call(self, action, *, operation, parameters):
        self.calls.append((action, operation, parameters, threading.current_thread()))
        assert self.gate.wait(3)
        if not self.state['connected']:
            raise RuntimeError('会话已失联')
        if operation in ('terminal_open', 'terminal_close'):
            self.state['terminal_open'] = operation == 'terminal_open'
            return self.status()
        return {
            'terminal_read': dict(hex='4f4b', bytes=2, terminal_open=True, error=''),
            'terminal_send': dict(bytes_sent=2),
            'terminal_resize': dict(columns=80, lines=24),
            'exec': dict(status='ok', exit_code=0, truncated=False, stdout='ready', stderr=''),
            'logs': dict(text='shared log'),
            'list': dict(entries=[dict(name='file', kind='file', size=8, mode=0o644)]),
            'upload': dict(verified=True),
            'download': dict(downloaded=True),
            'diagnostics': dict(machine='arm'),
        }[operation]


class Owner:
    def __init__(self):
        self.shared_connections = self
        self.requests = []

    def request_disconnect(self, kind):
        self.requests.append(('disconnect', kind))

    def detach(self, kind):
        self.requests.append(('detach', kind))


@pytest.fixture
def workbench(qtbot):
    owner = Owner()
    page = LinuxWorkbenchPage(owner)
    qtbot.addWidget(page)
    endpoint = Endpoint()
    yield page, endpoint
    endpoint.gate.set()
    page.shutdown()


def test_ssh_attachment_keeps_settings_and_cli_terminal_private(workbench):
    page, endpoint = workbench
    page.values['host'].setText('local.test')
    page.command.command.setPlainText('old target command')
    page.command.timeout.setValue(73)
    page.files.overwrite.setChecked(True)
    before = page.settings()
    endpoint.state['terminal_open'] = True
    page.attach_shared(endpoint)
    assert 'guest@board.test:2200' in page.status.text() and endpoint.session_id in page.status.text()
    assert not page.values['host'].isEnabled() and not page.connect_button.isEnabled()
    assert not page.files.overwrite.isChecked() and not page.command.command.toPlainText()
    assert not page.files.deploy_button.isEnabled()
    page.files.deployment_task()
    page.command.command.setPlainText('temporary')
    page.command.timeout.setValue(10)
    page.files.remote.setText('/private')
    assert page.settings() == before
    assert page.session.status()['terminal_open']
    page.terminal.tick()
    page.terminal.send(b'hello')
    page.terminal.control('terminal_close')
    assert not page.terminal.outgoing and not page.terminal.active
    assert not endpoint.calls and not page.terminal.timer.isActive()
    page.disconnect_button.click()
    page.detach_button.click()
    assert page.owner.requests == [('disconnect', 'ssh'), ('detach', 'ssh')]
    page.detach_shared()
    assert page.status.text() == '已解除本窗口 SSH 绑定'
    assert page.settings() == before and page.session is None and page.shared_link is None
    assert page.values['host'].isEnabled() and not page.terminal.timer.isActive()
    assert page.command.timeout.value() == 73
    assert page.files.deploy_button.isEnabled() and not endpoint.calls


def test_shared_terminal_only_polls_explicitly_opened_view_on_workers(workbench, qtbot):
    page, endpoint = workbench
    page.attach_shared(endpoint)
    terminal = page.terminal
    terminal.tick()
    assert not endpoint.calls
    terminal.open_button.click()
    qtbot.waitUntil(lambda: 'OK' in terminal.widget.model.text())
    terminal.send(b'hi')
    qtbot.waitUntil(lambda: any(c[1] == 'terminal_send' for c in endpoint.calls))
    terminal.size_pending = (80, 24)
    qtbot.waitUntil(lambda: any(c[1] == 'terminal_resize' for c in endpoint.calls))
    qtbot.waitUntil(lambda: not terminal.active)
    terminal.close_button.click()
    qtbot.waitUntil(lambda: not terminal.active)
    assert endpoint.calls[0][1] == 'terminal_open' and endpoint.calls[-1][1] == 'terminal_close'
    assert not terminal.timer.isActive()
    assert all(c[3] is not threading.current_thread() for c in endpoint.calls)


def test_detaching_while_terminal_polls_discards_pending_reply(workbench, qtbot):
    page, endpoint = workbench
    page.attach_shared(endpoint)
    page.terminal.open_terminal()
    qtbot.waitUntil(lambda: not page.terminal.active)
    endpoint.gate.clear()
    qtbot.waitUntil(lambda: endpoint.calls[-1][1] == 'terminal_read')
    assert not page.shared_busy
    page.detach_shared()
    page.attach_shared(Endpoint())
    endpoint.gate.set()
    qtbot.waitUntil(lambda: not page.terminal.active)
    assert 'OK' not in page.terminal.widget.model.text()
    assert not page.terminal.timer.isActive() and not page.shared_link.calls
    assert endpoint.calls[-1][1] == 'terminal_read'


def test_ssh_shared_operations_stay_on_workers_and_preserve_session_relative_paths(workbench, qtbot):
    page, endpoint = workbench
    page.attach_shared(endpoint)
    page.command.command.setPlainText('uname')
    page.command.run()
    qtbot.waitUntil(lambda: not page.command.active)
    assert 'ready' in page.command.output.toPlainText()
    page.files.local.setText('relative.bin')
    page.files.upload()
    qtbot.waitUntil(lambda: not page.files.active)
    assert endpoint.calls[-1][2]['local'] == 'relative.bin'
    page.files.invoke('download', dict(remote='/file', local='copy.bin'))
    qtbot.waitUntil(lambda: not page.files.active)
    page.files.invoke('list', dict(path='/'))
    qtbot.waitUntil(lambda: not page.files.active)
    assert page.files.tree.topLevelItemCount() == 1
    page.logs.read()
    qtbot.waitUntil(lambda: not page.logs.active)
    assert page.logs.output.toPlainText() == 'shared log'
    page.diagnostics.invoke('diagnostics')
    qtbot.waitUntil(lambda: not page.diagnostics.active)
    assert [row[1] for row in endpoint.calls] == ['exec', 'upload', 'download', 'list', 'logs', 'diagnostics']
    assert all(row[0] == 'ssh_operation' and row[3] is not threading.current_thread() for row in endpoint.calls)
    page.detach_shared()
    assert page.files.tree.topLevelItemCount() == 0 and not page.command.output.toPlainText()


def test_ssh_busy_and_lost_endpoint_never_switch_or_retry(workbench, qtbot):
    page, endpoint = workbench
    page.attach_shared(endpoint)
    endpoint.gate.clear()
    page.logs.toggle()
    qtbot.waitUntil(lambda: bool(endpoint.calls))
    assert page.shared_busy and not page.detach_button.isEnabled()
    endpoint.state['connected'] = False
    endpoint.gate.set()
    qtbot.waitUntil(lambda: not page.shared_busy)
    page.refresh_shared()
    assert page.shared_link is endpoint and not page.session.status()['connected']
    assert not page.logs.timer.isActive() and not page.logs.following
    assert not page.connect_button.isEnabled()
    page.command.run()
    page.terminal.tick()
    assert len(endpoint.calls) == 1
    page.shutdown()
    assert not page.owner.requests and len(endpoint.calls) == 1
    assert page.shared_link is None and page.session is None


def test_ssh_does_not_replace_local_connection(workbench):
    page, endpoint = workbench
    local = object()
    page.session = local
    try:
        assert page.shared_busy
        with pytest.raises(ValueError):
            page.attach_shared(endpoint)
        assert page.session is local and page.shared_link is None
    finally:
        page.session = None


def test_shared_ssh_refresh_never_replaces_an_attached_link(workbench):
    page, endpoint = workbench
    page.attach_shared(endpoint)
    page.command.command.setPlainText('keep this draft')
    page.attach_shared(endpoint)
    assert page.command.command.toPlainText() == 'keep this draft'
    with pytest.raises(ValueError):
        page.attach_shared(Endpoint())
    assert page.shared_link is endpoint


def test_shared_terminal_failure_stops_polling_without_closing_other_views(workbench, qtbot):
    page, endpoint = workbench
    page.attach_shared(endpoint)
    page.terminal.open_terminal()
    qtbot.waitUntil(lambda: not page.terminal.active)
    calls = []

    def reject(action, **kwargs):
        calls.append(kwargs['operation'])
        raise RuntimeError('cannot read')

    endpoint.call = reject
    qtbot.waitUntil(lambda: not page.terminal.timer.isActive())
    page.terminal.tick()
    assert calls == ['terminal_read']
    assert 'cannot read' in page.terminal.status.text()
    page.shutdown()
    assert calls == ['terminal_read'] and not page.owner.requests


def test_shared_terminal_does_not_drop_close_while_a_read_is_pending(workbench, qtbot):
    page, endpoint = workbench
    page.attach_shared(endpoint)
    page.terminal.open_terminal()
    qtbot.waitUntil(lambda: not page.terminal.active)
    endpoint.gate.clear()
    qtbot.waitUntil(lambda: endpoint.calls[-1][1] == 'terminal_read')
    assert page.terminal.close_button.isEnabled()
    page.terminal.close_button.click()
    assert page.shared_busy
    endpoint.gate.set()
    qtbot.waitUntil(lambda: not page.shared_busy)
    assert endpoint.calls[-1][1] == 'terminal_close' and not page.terminal.timer.isActive()
