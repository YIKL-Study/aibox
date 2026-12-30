"""The device dashboard only writes on an explicit, armed action."""
import json
from pathlib import Path

import pytest

from aibox.cli.__main__ import main

EXAMPLE = Path(__file__).resolve().parents[1] / 'examples/panels/motor.json'


def test_example_decodes_complete_lines_and_renders_commands():
    from aibox.core.device_panel import Panel
    panel = Panel.load(EXAMPLE)
    assert {'gauge', 'indicator', 'value', 'number', 'slider', 'button', 'plot'} <= {
        widget['type'] for widget in panel.widgets}
    assert panel.feed(b'rpm=12') == {}
    assert panel.feed(b'50,V=12.03 current=0.85 temp=38.5 running=1\r\n')['rpm'] == 1250
    assert panel.values['V'] == 12.03 and panel.values['current'] == .85
    assert panel.feed(b'{"rpm": 1320, "running":false}\n')['running'] == 0
    assert panel.values['rpm'] == 1320
    assert panel.command('speed', 1500) == b'SPEED 1500\r\n'
    assert panel.command('limit', 1.25) == b'LIMIT 1.25\r\n'
    assert panel.command('start') == b'START\r\n'
    assert panel.command('stop') == b'STOP\r\n'
    assert panel.command('read') == b'\xaa\x01\x55'
    for key, value in [('volts', None), ('missing', None), ('speed', -1),
                       ('speed', 6001), ('speed', 1.25), ('limit', 'NaN'),
                       ('limit', '0.001'), ('start', 2), ('speed', None)]:
        with pytest.raises(ValueError):
            panel.command(key, value)


@pytest.mark.parametrize('change', [
    {'version': 2}, {'on_load': 'START'}, {'title': '<img src=x>'}, {'widgets': []},
    {'widgets': [{'type': 'button', 'id': 'b', 'label': 'bad', 'text': '{value.attr}'}]},
    {'widgets': [{'type': 'slider', 'id': 'b', 'label': 'bad', 'min': 0, 'max': 1, 'text': 'SET'}]},
    {'widgets': [{'type': 'button', 'id': 'b', 'label': 'bad', 'hex': 'f', 'text': 'START'}]},
    {'widgets': [{'type': 'indicator', 'id': 'b', 'label': 'read', 'field': 'a', 'text': 'GO'}]},
    {'widgets': [dict(type='button', id='b', label='x', text='test')] * 2},
])
def test_panel_rejects_ambiguous_or_executable_config(change):
    from aibox.core.device_panel import Panel
    config = dict(version=1, title='panel', widgets=[dict(type='button', id='ok', label='Start', text='START')])
    with pytest.raises(ValueError):
        Panel({**config, **change})


def test_no_stale_rx_crossing_sessions_or_overlong_frames():
    from aibox.core.device_panel import Panel
    model = Panel.load(EXAMPLE)
    model.feed(b'rpm=1')
    model.reset()
    model.feed(b'00\n')
    assert not model.values
    assert not model.feed(b'x' * 70000 + b' rpm=55\n')
    assert model.feed(b'rpm=1e2\n')['rpm'] == 100
    assert not model.feed(b'{"rpm":NaN}\nrpm=1.2x\nnotrpm=4\n')
    assert model.values['rpm'] == 100


def test_cli_validate_preview_and_send_needs_confirmed_gui(monkeypatch, capsys):
    from aibox.cli import serial_commands
    from aibox.core.device_panel import Panel
    sent = []
    monkeypatch.setattr(serial_commands, 'send', lambda args: sent.append((args.port, args.pid, args.hex_data)) or 0)
    args = ['--input', str(EXAMPLE)]
    assert main(['panel', 'validate', *args]) == 0
    assert not json.loads(capsys.readouterr().out)['sent']
    assert main(['panel', 'decode', *args, '--line', 'rpm=1234']) == 0
    assert json.loads(capsys.readouterr().out)['values']['rpm'] == 1234
    action = [*args, '--id', 'speed', '--value', '1600']
    assert main(['panel', 'preview', *action]) == 0
    assert bytes.fromhex(json.loads(capsys.readouterr().out)['hex']) == b'SPEED 1600\r\n'
    assert main(['panel', 'send', *action, '--pid', '42', '--port', 'COM3']) == 1
    assert main(['panel', 'send', *action, '--confirm', '--port', 'COM3']) == 1
    assert not sent
    assert main(['panel', 'send', *action, '--confirm', '--pid', '42', '--port', 'COM3']) == 0
    assert len(sent) == 1 and sent[0][:2] == ('COM3', 42)
    assert bytes.fromhex(sent[0][2]) == Panel.load(EXAMPLE).command('speed', 1600)


def test_panel_gui_requires_explicit_writes_reuses_port_and_resets(qtbot, tmp_path):
    from aibox.core.workspace import MemoryStore, validate_settings
    from aibox.ui.main_window import MainWindow
    from tests.test_main_window import FastFakeSerial
    serial = FastFakeSerial()
    win = MainWindow(cfg=MemoryStore({}), open_port_fn=lambda *a, **kw: serial)
    qtbot.addWidget(win)
    win.port_box.setCurrentText('COM3')
    win.handle_open()
    win.toolbox.open_tool('panel')
    win.show()
    page = win.device_panel
    page.load_file(EXAMPLE)
    assert not page.armed.isChecked() and not serial.written
    page.actions['start'].click()
    assert not serial.written
    page.armed.click()
    page.controls['speed'].setValue(3000)
    assert not serial.written
    page.actions['speed'].click()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    assert b''.join(serial.written) == b'SPEED 3000\r\n'
    win._serial_feed.publish('RX', b'rpm=1234 running=1 temp=25.2 V=12.1\n')
    qtbot.waitUntil(lambda: page.model.values.get('rpm') == 1234)
    assert '12.1' in page.controls['volts'].text()
    assert page.controls['history']._model.times
    page.load_file(EXAMPLE)
    assert not page.armed.isChecked() and len(serial.written) == 1
    saved = win._collect_settings()
    validate_settings(saved)
    assert saved['device_panel']['title'] == page.model.config['title']
    bad = tmp_path / 'bad.json'
    bad.write_text('{"version":1}', encoding='utf8')
    with pytest.raises(ValueError):
        page.load_file(bad)
    assert page.model.config == saved['device_panel']
    page.armed.click()
    win._flash_busy = True
    page.actions['stop'].click()
    assert len(serial.written) == 1
    win._flash_busy = False
    win.handle_close()
    assert not page.armed.isChecked() and not page.model.values
    win.shutdown()


def test_manual_editor_creates_edits_and_validates_controls(qtbot):
    from aibox.ui.panel_editor import PanelEditor
    dialog = PanelEditor({})
    qtbot.addWidget(dialog)
    dialog.title.setText('泵控制')
    dialog.kind.setCurrentIndex(dialog.kind.findData('button'))
    dialog.key.setText('stop')
    dialog.name.setText('停止')
    dialog.payload.setText('STOP')
    dialog.ending.setCurrentIndex(dialog.ending.findData('crlf'))
    dialog.save_control.click()
    assert dialog.panel().command('stop') == b'STOP\r\n'
    dialog.new_control.click()
    dialog.kind.setCurrentIndex(dialog.kind.findData('value'))
    dialog.key.setText('current')
    dialog.name.setText('电流')
    dialog.field.setText('amps')
    dialog.save_control.click()
    assert dialog.panel().config['title'] == '泵控制'
    assert dialog.panel().fields == {'amps'}
    dialog.listing.setCurrentRow(0)
    dialog.payload.setText('OFF')
    dialog.save_control.click()
    assert dialog.panel().command('stop') == b'OFF\r\n'
    dialog.delete_control.click()
    assert len(dialog.panel().widgets) == 1
    dialog.new_control.click()
    dialog.kind.setCurrentIndex(dialog.kind.findData('slider'))
    dialog.key.setText('s')
    dialog.name.setText('速度')
    dialog.payload.setText('SET')
    dialog.save_control.click()
    assert len(dialog.panel().widgets) == 1 and 'value' in dialog.feedback.text()


def test_panel_send_explicit_pid_never_opens_unowned_port(monkeypatch, capsys):
    from aibox.core import runtime_info
    from aibox.cli import serial_commands
    monkeypatch.setattr(runtime_info, 'list_runtime', lambda: [])
    monkeypatch.setattr(serial_commands, '_send_direct', lambda *a: pytest.fail('direct open'))
    assert main(['panel', 'send', '--input', str(EXAMPLE), '--id', 'stop', '--pid', '888',
                 '--port', 'COM9', '--confirm']) == 1
    assert 'PID' in str(capsys.readouterr())
