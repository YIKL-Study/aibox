"""Task start checks run before serial teardown or creating a device runner."""
import json
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QMessageBox

from aibox.ui.automation import AutomationPage


def document(*steps):
    return dict(version=1, name='checks', steps=list(steps))


def task_step(kind, params, nested=False):
    step = dict(id='step', type=kind, params=params)
    if nested:
        return dict(id='unit', type='production', params=dict(
            manifest='firmware.json', serial='001', document=document(step)))
    return step


def linux(host):
    return dict(connection=dict(host=host, username='deploy', port=2222, password_env='PRIVATE_ENV'),
                operations=[dict(operation='exec', parameters=dict(command='secret-command'))])


@pytest.fixture
def page(qtbot, monkeypatch, tmp_path):
    idle = SimpleNamespace(active=False)
    owner = SimpleNamespace(
        production_page=idle, debug_page=idle, lora_page=idle, ble_page=idle, hid_page=idle, modbus_page=idle,
        esp_page=idle, network_tools_page=idle, resources_page=idle, _assist=None, _bridge=None,
        _project=None, _timeline=None, _writer=None, _reader=object(), _log_dir=str(tmp_path),
        _workspace_switching=False, _flash_busy=False, _modbus_ownership_changed=lambda: None,
        stm32_page=SimpleNamespace(gdb=SimpleNamespace(active=False)),
        linux_page=SimpleNamespace(shared_link=None))
    monkeypatch.setattr('aibox.core.runtime_info.update_runtime_automation', lambda value: None)
    panel = AutomationPage(owner)
    qtbot.addWidget(panel)
    panel.resume.setChecked(False)
    panel.events = []
    owner.handle_close = lambda: panel.events.append('close')
    panel.runner_factory = lambda *args, **kwargs: panel.events.append('runner')
    monkeypatch.setattr(panel, 'start_task', lambda work: panel.events.append('start'))
    return panel


@pytest.mark.parametrize('nested', [False, True])
@pytest.mark.parametrize('kind,params', [
    ('flash', dict(backend='daplink', firmware_path='sample.hex')),
    ('build', dict(operation='run', parameters={})),
    ('gdb', dict(elf='sample.elf', commands=[])),
])
def test_active_gdb_blocks_conflicting_tasks_before_serial_close(page, kind, params, nested):
    page.owner.stm32_page.gdb.active = True
    page.editor.setPlainText(json.dumps(document(task_step(kind, params, nested))))
    page.run()
    assert not page.events and 'GDB' in page.output.toPlainText()


@pytest.mark.parametrize('kind,params', [
    ('build', dict(operation='inspect')), ('wait', dict(seconds=0)), ('monitor', dict(seconds=1)),
])
def test_active_gdb_allows_non_conflicting_tasks(page, kind, params):
    page.owner.stm32_page.gdb.active = True
    page.editor.setPlainText(json.dumps(document(task_step(kind, params))))
    page.run()
    assert page.events[-2:] == ['runner', 'start']


@pytest.mark.parametrize('answer', [QMessageBox.Yes, QMessageBox.Cancel])
def test_shared_ssh_confirms_recipe_targets_once_before_serial_close(page, monkeypatch, answer):
    page.owner.linux_page.shared_link = SimpleNamespace(
        session_id='cli-a', status=lambda: dict(username='root', host='bound.test', port=22))
    task = document(task_step('linux', linux('first.test')), task_step('linux', linux('second.test'), True))
    page.editor.setPlainText(json.dumps(task))
    dialogs = []

    def question(parent, title, message, buttons, default):
        dialogs.append(message)
        assert not page.events and default == QMessageBox.Cancel
        assert buttons & QMessageBox.Yes and buttons & QMessageBox.Cancel
        return answer

    monkeypatch.setattr(QMessageBox, 'question', question)
    page.run()
    assert len(dialogs) == 1
    text = dialogs[0]
    assert 'root@bound.test:22' in text and '另建' in text
    assert 'deploy@first.test:2222' in text and 'deploy@second.test:2222' in text
    assert 'secret-command' not in text and 'PRIVATE_ENV' not in text
    assert page.events == (['close', 'runner', 'start'] if answer == QMessageBox.Yes else [])
    assert json.loads(page.editor.toPlainText()) == task


def test_hid_operation_blocks_task_before_serial_close(page):
    page.owner.hid_page = SimpleNamespace(active=True)
    page.editor.setPlainText(json.dumps(document(task_step('monitor', dict(seconds=1)))))
    page.run()
    assert not page.events and '后台任务' in page.output.toPlainText()


def test_unbound_linux_task_uses_recipe_without_question_or_serial_close(page, monkeypatch):
    page.editor.setPlainText(json.dumps(document(task_step('linux', linux('first.test')))))
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: pytest.fail('unexpected confirmation'))
    page.run()
    assert page.events == ['runner', 'start']


def test_recheck_if_gdb_attach_finishes_during_ssh_confirmation(page, monkeypatch):
    page.owner.linux_page.shared_link = SimpleNamespace(
        status=lambda: dict(username='root', host='bound.test', port=22))
    task = document(task_step('linux', linux('first.test')),
                    task_step('flash', dict(backend='daplink', firmware_path='sample.hex'), True))
    page.editor.setPlainText(json.dumps(task))

    def finish_pending_attach(*args):
        page.owner.stm32_page.gdb.active = True
        return QMessageBox.Yes

    monkeypatch.setattr(QMessageBox, 'question', finish_pending_attach)
    page.run()
    assert not page.events and 'GDB' in page.output.toPlainText()
