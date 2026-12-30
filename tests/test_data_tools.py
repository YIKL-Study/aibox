import hashlib
import json
import threading

import pytest
from aibox.core.data_tools import (
    CRC_PRESETS, calculate_check, convert_bytes, convert_integer, crc, hash_file, parse_hex,
)
from aibox.cli.__main__ import main
from aibox.ui.main_window import MainWindow


@pytest.mark.parametrize('algorithm,expected', [
    ('CRC-8/SMBUS', 'F4'), ('CRC-16/MODBUS', '4B37'),
    ('CRC-16/CCITT-FALSE', '29B1'), ('CRC-32/ISO-HDLC', 'CBF43926'),
    ('SUM8', 'DD'), ('XOR8', '31'), ('LRC', '23'),
])
def test_standard_check_vectors(algorithm, expected):
    assert calculate_check(b'123456789', algorithm)['hex'] == expected


@pytest.mark.parametrize('name', list(CRC_PRESETS))
def test_parameterized_crc_matches_catalogue(name):
    assert calculate_check(b'123456789', 'custom', **CRC_PRESETS[name])['hex'] == calculate_check(b'123456789', name)['hex']


@pytest.mark.parametrize('text', ['A', '0x', '0xA', 'GG', 'AA Z0', 'A A', 'AA0xBB'])
def test_hex_rejects_invalid_and_half_bytes(text):
    with pytest.raises(ValueError):
        parse_hex(text)


def test_byte_and_number_boundaries():
    assert parse_hex('0xAA 0x55 0102') == b'\xaa\x55\x01\x02'
    assert convert_bytes('中文', encoding='utf-8')['text'] == '中文'
    assert convert_bytes('00 00 80 3F', 'hex', number_type='f32')['number'] == 1.0
    assert convert_bytes('1.0', 'number', number_type='f32', endian='big')['hex'] == '3F 80 00 00'
    assert convert_bytes('+0xFF', 'number', number_type='u8')['hex'] == 'FF'
    assert convert_bytes('-32768', 'number', number_type='i16')['hex'] == '00 80'
    assert convert_bytes('ff', 'hex')['text'] is None
    assert convert_bytes('ff', 'hex')['decode_error']
    assert convert_bytes('00 00 80 7F', 'hex', number_type='f32')['number'] == 'inf'
    assert convert_bytes('', 'hex')['size'] == 0
    assert '需要 4 字节' in convert_bytes('01', 'hex')['number_note']
    for value, kind in [('256', 'u8'), ('-1', 'u8'), ('1e99', 'f32'), ('nan', 'f32')]:
        with pytest.raises(ValueError):
            convert_bytes(value, 'number', number_type=kind)


def test_signed_integer_and_width():
    result = convert_integer('-128', width=8, signed=True)
    assert result['hex'] == '80'
    assert result['binary'] == '10000000'
    assert convert_integer('FFFFFFFFFFFFFFFF', 16, 64)['value'] == (1 << 64) - 1
    for value, signed in [('256', False), ('-1', False), ('128', True), ('-129', True)]:
        with pytest.raises(ValueError):
            convert_integer(value, width=8, signed=signed)
    with pytest.raises(ValueError):
        crc(b'', width=8, poly=0x107)


def test_file_hash_streaming_and_cancel(tmp_path):
    data = b'embedded\x00' * 300000
    path = tmp_path / 'firmware.bin'
    path.write_bytes(data)
    result = hash_file(path)
    assert result['digest'] == hashlib.sha256(data).hexdigest()
    assert result['size'] == len(data)
    event = threading.Event()
    event.set()
    with pytest.raises(ValueError, match='取消'):
        hash_file(path, cancel=event)
    with pytest.raises(OSError):
        hash_file(tmp_path / 'missing')


@pytest.mark.parametrize('args,key,value', [
    (['integer', '--value=-1', '--signed', '--width', '8'], 'hex', 'FF'),
    (['bytes', '--value', '1', '--mode', 'number', '--type', 'f32', '--endian', 'big'], 'hex', '3F 80 00 00'),
    (['check', '--value', '123456789', '--mode', 'text'], 'hex', '4B37'),
    (['check', '--value', '123456789', '--mode', 'text', '--algorithm', 'custom', '--width', '8', '--poly', '0x07'], 'hex', 'F4'),
])
def test_cli_shared_results(args, key, value, capsys):
    assert main(['data'] + args) == 0
    assert json.loads(capsys.readouterr().out)[key] == value


def test_cli_hash_and_errors(tmp_path, capsys):
    path = tmp_path / 'a.bin'
    path.write_bytes(b'abc')
    assert main(['data', 'hash', '--file', str(path)]) == 0
    assert json.loads(capsys.readouterr().out)['digest'] == hashlib.sha256(b'abc').hexdigest()
    assert main(['data', 'bytes', '--value', 'A', '--mode', 'hex']) == 1
    assert capsys.readouterr().err
    assert main(['data', 'check', '--value', '', '--algorithm', 'custom']) == 1
    assert '--poly' in capsys.readouterr().err


def test_gui_serial_handoff_does_not_send(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    page = win.data_page
    win.log_view.setPlainText('hello')
    win.log_view.selectAll()
    win._import_selected_data()
    assert win.toolbox.current_tool == 'data'
    assert page.byte_input.toPlainText() == 'hello'
    page.convert_bytes()
    assert json.loads(page.byte_output.toPlainText())['hex'] == '68 65 6C 6C 6F'
    win._timer_active = True
    win._timer.start(50)
    page.send_button.click()
    assert not win._timer.isActive()
    assert not win._timer_active
    assert win.toolbox.current_tool == 'serial'
    assert win.send_mode_box.currentText() == 'HEX'
    assert win.send_input.toPlainText() == '68 65 6C 6C 6F'
    page.byte_input.setPlainText('changed')
    assert not page.send_button.isEnabled()
    win.close()


def test_gui_bits_crc_and_async_file(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    page = win.data_page
    page.integer_input.setText('0')
    next(button for bit, button in page.bit_buttons if bit == 7).click()
    assert json.loads(page.integer_output.toPlainText())['value'] == 128
    page.signed_box.setChecked(True)
    page.integer_input.setText('-1')
    page.bit_count.setValue(4)
    page.extract_field()
    assert 'bit[3:0] = 15' in page.integer_output.toPlainText()
    page.algorithm_box.setCurrentText('CRC-16/MODBUS')
    page.calculate_check()
    assert json.loads(page.check_output.toPlainText())['hex'] == '4B37'
    path = tmp_path / 'a.bin'
    path.write_bytes(b'abc')
    page.hash_path.setText(str(path))
    page.start_hash()
    qtbot.waitUntil(lambda: page.hash_button.isEnabled())
    assert json.loads(page.hash_output.toPlainText())['digest'] == hashlib.sha256(b'abc').hexdigest()
    # 关闭串口不应终止独立的数据工具。
    win.handle_close()
    assert not page._closed
    win.close()
    assert page._closed


def test_gui_file_hash_can_cancel_and_close(qtbot, monkeypatch):
    from aibox.ui import data_tools
    started = threading.Event()

    def slow_hash(path, algorithm, cancel):
        started.set()
        if cancel.wait(timeout=3):
            raise ValueError('文件哈希已取消')
        raise AssertionError('取消信号未传递')

    monkeypatch.setattr(data_tools, 'hash_file', slow_hash)
    win = MainWindow()
    qtbot.addWidget(win)
    page = win.data_page
    page.hash_path.setText('test.bin')
    page.start_hash()
    qtbot.waitUntil(started.is_set)
    page.cancel_button.click()
    qtbot.waitUntil(lambda: page.hash_button.isEnabled())
    assert '取消' in page.hash_output.toPlainText()
    started.clear()
    page.start_hash()
    qtbot.waitUntil(started.is_set)
    win.close()
    qtbot.waitUntil(lambda: not page._hash_thread.is_alive())
    assert page._cancel.is_set()
