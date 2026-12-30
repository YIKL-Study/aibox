"""No USB access. Exercise the complete public CLI and the native flash tab."""
import json
from types import SimpleNamespace as NS

import pytest
from pyocd.probe.aggregator import DebugProbeAggregator

from aibox.cli.__main__ import main
from aibox.core.workspace import MemoryStore
from aibox.flash import daplink


@pytest.fixture
def firmware(tmp_path):
    path = tmp_path / 'board.bin'
    path.write_bytes(b'ABCD')
    return path


def test_probe_listing_is_passive_and_contains_full_ids(monkeypatch, capsys):
    probes = [NS(description='ST-Link', unique_id=i) for i in ('ABCD01', 'ABCD02')]
    monkeypatch.setattr(DebugProbeAggregator, 'get_all_connected_probes', lambda: probes)
    monkeypatch.setattr(daplink, '_open_session', lambda **kw: pytest.fail('connected'))
    assert main(['probes']) == 0
    assert json.loads(capsys.readouterr().out)['probes'] == [
        dict(name='ST-Link', probe_id=p.unique_id) for p in probes]


def test_offline_check_does_not_enumerate(monkeypatch, firmware, capsys):
    monkeypatch.setattr(DebugProbeAggregator, 'get_all_connected_probes', lambda: pytest.fail('enumerated'))
    assert main(['flash', '--check', '--firmware', str(firmware), '--base', '0x08004000']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['start'] == 0x08004000 and result['end'] == 0x08004004
    assert result['data_bytes'] == 4 and len(result['sha256']) == 64
    assert result['target_checked'] is False and not result['written']


def test_live_check_is_attach_and_never_writes(monkeypatch, firmware, capsys):
    calls = []
    fake = NS(target=NS(memory_map=[NS(is_flash=True, start=0x08004000, length=4)]),
              probe=NS(description='ST-Link', unique_id='123'),
              close=lambda: calls.append('closed'))
    monkeypatch.setattr(daplink, '_open_session', lambda **kw: calls.append(kw) or fake)
    assert main(['flash', '--check-target', '--firmware', str(firmware), '--probe-id', '123',
                 '--target', 'test', '--base', '0x08004000', '--frequency', '400000']) == 0
    assert calls == [dict(for_detection=True, probe_id='123', target='test', frequency=400000), 'closed']
    result = json.loads(capsys.readouterr().out)
    assert result['target_checked'] and result['probe_id'] == '123' and not result['written']


@pytest.mark.parametrize('options', [{'base': -1}, {'base': 0xfffffffe}, {'frequency': 0},
                                     {'frequency': True}, {'probe_id': '  '}, {'target': '  '}])
def test_options_fail_before_usb(options, firmware, monkeypatch):
    monkeypatch.setattr(daplink, '_open_session', lambda **kw: pytest.fail('connected'))
    with pytest.raises(ValueError):
        daplink.DaplinkFlasher().flash(str(firmware), **options)


@pytest.mark.parametrize('regions', [[], [(0x08000001, 4)], [(0x07fffff0, 18), (0x08000003, 6)]])
def test_holes_and_missing_maps_block_real_writes(monkeypatch, firmware, regions):
    calls = []
    mmap = [NS(is_flash=True, start=addr, length=size) for addr, size in regions]
    mmap.append(NS(is_flash=False, start=0x08000000, length=4))
    target = NS(memory_map=mmap, flash_program=lambda *a: calls.append('write'),
                flash_erase=lambda *a: calls.append('erase'))
    monkeypatch.setattr(daplink, '_open_session', lambda: NS(target=target, close=lambda: calls.append('closed')))
    with pytest.raises(ValueError, match='Flash'):
        daplink.DaplinkFlasher().flash(str(firmware))
    assert calls == ['closed']


def test_custom_address_and_exact_options_reach_flash(monkeypatch, firmware):
    calls = []
    target = NS(memory_map=[NS(is_flash=True, start=0, length=2), NS(is_flash=True, start=2, length=2)],
                flash_program=lambda *a: calls.append(a), flash_erase=lambda *a: calls.append(a))
    monkeypatch.setattr(daplink, '_open_session',
                        lambda **kw: calls.append(kw) or NS(target=target, close=lambda: calls.append('closed')))
    assert daplink.DaplinkFlasher().flash(str(firmware), base=0, frequency=500000, probe_id='P')
    assert calls == [dict(frequency=500000, probe_id='P'), (0, 4), (0, b'ABCD'), 'closed']


def test_serial_boot_rejects_swd_arguments(firmware, capsys):
    assert main(['flash', '--firmware', str(firmware), '--flasher', 'ymodem', '--check']) == 1
    assert 'pyOCD' in capsys.readouterr().err


def test_flash_options_in_task_and_profile():
    from aibox.core.task_preflight import flash_options
    from aibox.core.board_profiles import validate_board
    settings = dict(backend='daplink', frequency=1200000)
    assert validate_board({'flash': settings})['flash'] == settings
    flash_options(settings)
    for values in [dict(backend='xmodem', port='COM1', frequency=1234), dict(backend='daplink', frequency=-1)]:
        with pytest.raises(ValueError):
            flash_options(values)


def test_session_snapshot_survives_rebuild(monkeypatch, firmware):
    from pyocd.flash.file_programmer import FileProgrammer
    from pathlib import Path
    programmed = []
    def session():
        firmware.write_bytes(b'NEW BUILD')
        return NS(target=NS(memory_map=[NS(start=0x8000000, length=4, is_flash=True)],
                            read_memory_block8=lambda *args: b'ABCD'), close=lambda: None)
    monkeypatch.setattr(daplink, '_open_session', session)
    monkeypatch.setattr(FileProgrammer, '__init__', lambda self, *a, **kw: None)
    monkeypatch.setattr(FileProgrammer, 'program', lambda self, path, **kw: programmed.append(Path(path).read_bytes()))
    assert daplink.DaplinkFlasher().flash(str(firmware))
    assert programmed == [b'ABCD']


def test_native_settings_scan_and_check(qtbot, monkeypatch, firmware):
    from aibox.ui.main_window import MainWindow
    cfg = MemoryStore({'flash': {'probe_id': 'P2', 'target': 'part', 'frequency': 400000, 'base': 0x8002000}})
    win = MainWindow(cfg=cfg)
    qtbot.addWidget(win)
    monkeypatch.setattr(DebugProbeAggregator, 'get_all_connected_probes',
                        lambda: [NS(unique_id=p, description='DAPLink') for p in ['P1', 'P2']])
    win.btn_probe_scan.click()
    qtbot.waitUntil(lambda: not win._flash_busy)
    assert win.probe_id.currentText() == 'P2' and win.probe_id.count() == 2
    assert win._collect_settings()['flash']['frequency'] == 400000
    from aibox.core.workspace import validate_settings, merge_settings
    validate_settings({'flash': win._collect_settings()['flash']})
    win.flash_input.setText(str(firmware))
    win.btn_flash_check.click()
    qtbot.waitUntil(lambda: not win._flash_busy)
    assert '08002000' in win.flash_log.toPlainText() and '未连接' in win.flash_log.toPlainText()
    win.probe_frequency.setText('-1')
    win.handle_detect()
    assert not win._flash_busy and '频率' in win.statusBar().currentMessage()
    win.probe_id.clearEditText()
    win.probe_frequency.clear()
    saved = merge_settings(cfg.load(), win._collect_settings())
    assert not saved['flash']['frequency'] and not saved['flash']['probe_id']
    assert win.programmer.options()['base'] == 0x8002000
