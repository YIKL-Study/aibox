import json
import socket
import struct
import threading
import time
from contextlib import contextmanager

import pytest
from aibox.core.modbus import ModbusClient, ModbusError, ModbusException, build_request, decode_registers, parse_response
from aibox.core.checksum import crc16_modbus


def response_for(request):
    function, _, quantity = struct.unpack('>BHH', request[:5])
    if function in (1, 2):
        return bytes([function, (quantity + 7) // 8]) + bytes([0x55]) * ((quantity + 7) // 8)
    if function in (3, 4):
        return bytes([function, quantity * 2]) + struct.pack('>%dH' % quantity, *range(quantity))
    return request[:5]


class SerialSlave:
    def __init__(self, handler=response_for, corrupt=None, **kwargs):
        self.handler, self.corrupt = handler, corrupt
        self.buffer = bytearray()
        self.requests = []
        self.closed = False
        self.timeout = 0.1

    def write(self, frame):
        assert crc16_modbus(frame[:-2]) == int.from_bytes(frame[-2:], 'little')
        self.requests.append(frame)
        response = bytes([frame[0]]) + self.handler(frame[1:-2])
        response += crc16_modbus(response).to_bytes(2, 'little')
        self.buffer.extend(self.corrupt(response) if self.corrupt else response)
        return len(frame)

    def read(self, count):
        if not self.buffer:
            time.sleep(min(0.001, self.timeout))
            return b''
        count = min(count, 2)  # 强制半包分段。
        result = bytes(self.buffer[:count])
        del self.buffer[:count]
        return result

    def reset_input_buffer(self):
        self.buffer.clear()

    def flush(self):
        pass

    def close(self):
        self.closed = True


@contextmanager
def tcp_slave(handler=response_for, corrupt_header=None, delay=0):
    server = socket.socket()
    server.bind(('127.0.0.1', 0))
    server.listen(1)
    server.settimeout(3)
    requests, errors = [], []
    stop = threading.Event()

    def exact(conn, count):
        data = b''
        while len(data) < count:
            chunk = conn.recv(count - len(data))
            if not chunk:
                return None
            data += chunk
        return data

    def serve():
        try:
            conn, _ = server.accept()
            with conn:
                conn.settimeout(3)
                while not stop.is_set():
                    header = exact(conn, 7)
                    if header is None:
                        return
                    transaction, protocol, length, unit = struct.unpack('>HHHB', header)
                    request = exact(conn, length - 1)
                    requests.append(request)
                    pdu = handler(request)
                    frame_header = struct.pack('>HHHB', transaction, 0, len(pdu) + 1, unit)
                    if corrupt_header:
                        frame_header = corrupt_header(frame_header)
                    if delay:
                        stop.wait(delay)
                    frame = frame_header + pdu
                    for i in range(0, len(frame), 2):
                        conn.sendall(frame[i:i + 2])
        except (OSError, TypeError):
            pass
        except BaseException as exc:
            errors.append(exc)
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield server.getsockname()[1], requests
    finally:
        stop.set()
        server.close()
        thread.join(4)
        assert not errors, errors


@pytest.mark.parametrize('function', [1, 2, 3, 4, 5, 6, 15, 16])
def test_all_functions_rtu_fragmented(function):
    slave = SerialSlave()
    logs = []
    client = ModbusClient('rtu', port='TEST', serial_factory=lambda **kw: slave, logger=lambda *args: logs.append(args))
    client.connect()
    try:
        values = [1] if function == 5 else [42] if function == 6 else [1, 0, 1] if function == 15 else [0x1234, 0xABCD] if function == 16 else None
        result = client.execute(1, function, 1, 3, values, address_base=1)
        assert result['wire_address'] == 0
        assert result['function'] == function
        assert result['elapsed_ms'] >= 0
        if function <= 4:
            assert result['values'] == ([1, 0, 1] if function <= 2 else [0, 1, 2])
        else:
            assert result['acknowledged']
        assert len(slave.requests) == 1
        assert {entry[0] for entry in logs} == {'TX', 'RX'}
    finally:
        client.close()


@pytest.mark.parametrize('function', [1, 2, 3, 4, 5, 6, 15, 16])
def test_all_functions_tcp_fragmented(function):
    with tcp_slave() as (port, requests):
        client = ModbusClient(tcp_port=port, timeout=1)
        client.connect()
        values = [1] if function in (5, 15) else [0xABCD] if function in (6, 16) else None
        try:
            result = client.execute(1, function, 0, 2, values)
            assert result['function'] == function
            assert len(requests) == 1
        finally:
            client.close()


def test_request_vectors_and_boundaries():
    assert build_request(3, 1, 2, address_base=1).hex() == '0300000002'
    assert build_request(5, 0, values=[1]).hex() == '050000ff00'
    assert build_request(15, 0, values=[1, 0, 1, 0, 0, 0, 0, 1, 1]).hex() == '0f00000009028501'
    assert build_request(16, 16, values=[0x1234, 0xABCD]).hex() == '1000100002041234abcd'
    build_request(3, 65536, 1, address_base=1)
    for function, address, count, values in [(3, 0, 126, None), (1, 0, 2001, None), (3, 65535, 2, None),
                                              (5, 0, 1, [2]), (6, 0, 1, [65536]), (16, 0, 1, [0] * 124), (15, 0, 1, [0] * 1969)]:
        with pytest.raises(ModbusError):
            build_request(function, address, count, values)
    with pytest.raises(ModbusError):
        build_request(3, 0, address_base=1)


@pytest.mark.parametrize('response', [b'', b'\x04\x02\x00\x00', b'\x03\x01\x00', b'\x03\x02\x00\x00\x00'])
def test_strict_response_lengths(response):
    with pytest.raises(ModbusError):
        parse_response(build_request(3, 0, 1), response)


@pytest.mark.parametrize('corrupt', [lambda raw: raw[:-1] + bytes([raw[-1] ^ 1]), lambda raw: b'\x02' + raw[1:]])
def test_crc_or_station_error_disconnects_without_retry(corrupt):
    slave = SerialSlave(corrupt=corrupt)
    client = ModbusClient('rtu', port='TEST', serial_factory=lambda **kw: slave)
    client.connect()
    with pytest.raises(ModbusError):
        client.execute(1, 3, 0)
    assert slave.closed and not client.connected
    assert len(slave.requests) == 1


def test_rtu_timeout_and_broadcast_rejected_before_write():
    slave = SerialSlave(corrupt=lambda raw: raw[:3])
    client = ModbusClient('rtu', port='TEST', timeout=0.05, serial_factory=lambda **kw: slave)
    client.connect()
    with pytest.raises(ModbusError):
        client.execute(0, 6, 0, values=[123])
    assert not slave.requests
    with pytest.raises(TimeoutError):
        client.execute(1, 3, 0)
    assert len(slave.requests) == 1


def test_modbus_exception_retains_valid_connection():
    slave = SerialSlave(handler=lambda request: bytes([request[0] | 128, 2]))
    client = ModbusClient('rtu', port='TEST', serial_factory=lambda **kw: slave)
    client.connect()
    with pytest.raises(ModbusException, match='非法数据地址') as exc:
        client.execute(1, 3, 0)
    assert exc.value.code == 2
    assert client.connected
    client.close()


@pytest.mark.parametrize('header', [
    lambda raw: bytes([raw[0] ^ 1]) + raw[1:],
    lambda raw: raw[:2] + b'\x00\x01' + raw[4:],
    lambda raw: raw[:4] + b'\xff\xff' + raw[6:],
    lambda raw: raw[:6] + b'\x02',
])
def test_invalid_mbap_disconnects(header):
    with tcp_slave(corrupt_header=header) as (port, requests):
        client = ModbusClient(tcp_port=port, timeout=1)
        client.connect()
        with pytest.raises(ModbusError):
            client.execute(1, 3, 0)
        assert not client.connected and len(requests) == 1


def test_tcp_timeout_has_no_automatic_write_retry():
    with tcp_slave(delay=0.2) as (port, requests):
        client = ModbusClient(tcp_port=port, timeout=0.05)
        client.connect()
        with pytest.raises(TimeoutError):
            client.execute(1, 6, 0, values=[42])
        assert len(requests) == 1 and not client.connected


def test_register_orders_signed_scaling_and_nonfinite():
    assert decode_registers([0x3F80, 0], 'f32') == [1]
    assert decode_registers([0, 0x3F80], 'f32', word_order='little') == [1]
    assert decode_registers([0x803F, 0], 'f32', byte_order='little') == [1]
    assert decode_registers([0xFFFF], 'i16', scale=0.1, offset=1) == [0.9]
    assert decode_registers([0xFFFF, 0xFFFF], 'i32') == [-1]
    assert decode_registers([0x7F80, 0], 'f32') == ['inf']
    with pytest.raises(ModbusError):
        decode_registers([1], 'u32')


class GuiClient:
    instances = []

    def __init__(self, **kwargs):
        self.params = kwargs
        self.connected = False
        self.requests = []
        self.mode = kwargs.get('mode', 'tcp')
        self.__class__.instances.append(self)

    def connect(self):
        self.connected = True

    def close(self):
        self.connected = False

    def execute(self, unit, function, address, count=1, values=None, address_base=0):
        request = build_request(function, address, count, values, address_base)
        self.requests.append(request)
        result = parse_response(request, response_for(request))
        result.update(unit=unit, address=address, address_base=address_base, elapsed_ms=1, mode=self.mode)
        self.params['logger']('TX', 'simulated Modbus request')
        return result


def set_field(page, name, value):
    from PySide6.QtWidgets import QComboBox
    widget = page.fields[name]
    if isinstance(widget, QComboBox):
        widget.setCurrentText(value)
    else:
        widget.setText(value)


def test_gui_rtu_ownership_raw_flash_bridge_and_workspace(qtbot, tmp_path):
    from aibox.ui.main_window import MainWindow
    from aibox.core.log_writer import LogWriter
    writer = LogWriter(tmp_path / 'logs')
    win = MainWindow(writer=writer)
    qtbot.addWidget(win)
    page = win.modbus_page
    page.client_factory = GuiClient
    set_field(page, 'mode', 'rtu')
    set_field(page, 'port', 'TEST')
    try:
        page.toggle_connection()
        assert page.owns_serial
        qtbot.waitUntil(lambda: not page._busy)
        assert not win.open_btn.isEnabled()
        assert not win.btn_flash.isEnabled()
        win.handle_open()
        assert win._reader is None
        win.handle_flash()
        assert not win._flash_busy
        assert not win._bridge_handle({'cmd': 'send', 'text': 'AT'})['ok']
        assert not win.create_project(tmp_path / 'blocked.json')
        page.request()
        qtbot.waitUntil(lambda: not page._busy)
        assert page.table.rowCount() == 4
        assert page.table.item(1, 3).text() == '1.0'
        page.toggle_connection()
        assert not page.owns_serial and win.open_btn.isEnabled()
        assert win.create_project(tmp_path / 'open.json')
    finally:
        win.close()
        writer.close()
    assert 'simulated Modbus request' in ''.join(p.read_text() for p in (tmp_path / 'logs').glob('*.log'))
    assert '[MODBUS]' in ''.join(p.read_text() for p in (tmp_path / 'logs').glob('*.log'))


def test_poll_is_read_only_and_manual_write_occurs_once(qtbot):
    from aibox.ui.main_window import MainWindow
    win = MainWindow()
    qtbot.addWidget(win)
    page = win.modbus_page
    page.client_factory = GuiClient
    try:
        page.toggle_connection()
        qtbot.waitUntil(lambda: not page._busy)
        client = page._client
        assert not client.requests
        page.interval.setValue(100)
        page.toggle_poll()
        set_field(page, 'function', '06 写单寄存器')  # 即使代码修改禁用控件，轮询仍用只读快照。
        set_field(page, 'values', '123')
        qtbot.waitUntil(lambda: len(client.requests) >= 2)
        page.stop_poll()
        qtbot.waitUntil(lambda: not page._busy)
        assert all(request[0] == 3 for request in client.requests)
        count = len(client.requests)
        page.request(True)
        qtbot.waitUntil(lambda: not page._busy)
        assert len(client.requests) == count + 1 and client.requests[-1][0] == 6
        page.toggle_poll()
        assert not page._polling
        assert len(client.requests) == count + 1
    finally:
        win.close()


def test_gui_modbus_project_parameters_and_labels(qtbot, tmp_path):
    from aibox.ui.main_window import MainWindow
    from aibox.core.config import ConfigStore
    win = MainWindow(cfg=ConfigStore(tmp_path / 'global.json'))
    qtbot.addWidget(win)
    try:
        assert win.create_project(tmp_path / 'a.json')
        page = win.modbus_page
        page.client_factory = GuiClient
        set_field(page, 'host', 'device-a')
        set_field(page, 'address_base', '1')
        set_field(page, 'address', '1')
        page.toggle_connection()
        qtbot.waitUntil(lambda: not page._busy)
        page.request()
        qtbot.waitUntil(lambda: not page._busy)
        page.table.item(0, 1).setText('Temperature A')
        page.toggle_connection()
        assert win.create_project(tmp_path / 'b.json')
        set_field(page, 'host', 'device-b')
        set_field(page, 'address', '101')
        page._names = {'1:3:0': 'B'}
        assert win.open_project(tmp_path / 'a.json')
        assert page.value('host') == 'device-a'
        assert page.value('address') == '1'
        assert page._names['1:3:0'] == 'Temperature A'
        assert not page.active
        assert page.table.rowCount() == 0
    finally:
        win.close()


def test_cli_read_write_and_invalid_values(tmp_path, capsys, monkeypatch):
    from aibox.cli.__main__ import main
    from aibox.cli import modbus as cli
    monkeypatch.setattr(cli, 'ModbusClient', GuiClient)
    assert main(['modbus', 'read', '--address', '1', '--address-base', '1', '--count', '2', '--log-dir', str(tmp_path)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload['wire_address'] == 0
    assert payload['decoded_values'] == [0.0, 1.0]
    assert main(['modbus', 'write', '--address', '0', '--values', '0xABCD', '--log-dir', str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out)['acknowledged']
    count = len(GuiClient.instances)
    assert main(['modbus', 'write', '--address', '0', '--values', '65536', '--log-dir', str(tmp_path)]) == 1
    assert capsys.readouterr().err
    assert len(GuiClient.instances) == count


def test_posix_rtu_and_raw_serial_share_exclusive_lock():
    import os
    if os.name == 'nt':
        pytest.skip('POSIX 伪终端集成测试')
    import pty
    import serial
    from aibox.core.serial_reader import SerialReader
    master, slave = pty.openpty()
    path = os.ttyname(slave)
    client = ModbusClient('rtu', port=path, parity='N')
    try:
        client.connect()
        with pytest.raises(serial.SerialException):
            SerialReader.open_port(path, 9600)
    finally:
        client.close()
        os.close(master)
        os.close(slave)


def test_other_runtime_instance_rtu_port_is_reserved(tmp_path, monkeypatch):
    import os
    from aibox.core.runtime_info import serial_port_in_use
    from aibox.core import runtime_info
    monkeypatch.setenv('APPDATA', str(tmp_path))
    directory = tmp_path / 'aibox'
    directory.mkdir()
    (directory / 'runtime_123456.json').write_text(json.dumps(dict(pid=123456, connected=False, modbus=dict(mode='rtu', connected=False, reserved=True, port='TEST'))))
    monkeypatch.setattr(runtime_info, '_pid_alive', lambda pid: True)
    assert serial_port_in_use('TEST')
    assert not serial_port_in_use('OTHER')


def test_valid_crc_wrong_station_and_write_echo_rejected():
    def wrong_unit(raw):
        payload = b'\x02' + raw[1:-2]
        return payload + crc16_modbus(payload).to_bytes(2, 'little')
    slave = SerialSlave(corrupt=wrong_unit)
    client = ModbusClient('rtu', port='TEST', serial_factory=lambda **kw: slave)
    client.connect()
    with pytest.raises(ModbusError, match='站号'):
        client.execute(1, 3, 0)
    assert not client.connected
    slave = SerialSlave(handler=lambda request: bytes([request[0]]) + b'\x00\x01' + request[3:5])
    client = ModbusClient('rtu', port='TEST', serial_factory=lambda **kw: slave)
    client.connect()
    with pytest.raises(ModbusError, match='应答'):
        client.execute(1, 6, 0, values=[42])
    assert len(slave.requests) == 1


def test_rtu_timing_budget_and_shutdown_during_connect(qtbot):
    slave = SerialSlave()
    client = ModbusClient('rtu', port='TEST', baud=300, timeout=0.05, serial_factory=lambda **kw: slave)
    client.connect()
    with pytest.raises(ModbusError, match='理论传输时间'):
        client.execute(1, 6, 0, values=[42])
    assert not slave.requests
    from aibox.ui.main_window import MainWindow
    started, release = threading.Event(), threading.Event()

    class SlowConnect(GuiClient):
        def connect(self):
            started.set()
            release.wait(2)
            super().connect()

    win = MainWindow()
    qtbot.addWidget(win)
    page = win.modbus_page
    page.client_factory = SlowConnect
    page.toggle_connection()
    qtbot.waitUntil(started.is_set)
    win.close()
    release.set()
    qtbot.waitUntil(lambda: not page._thread.is_alive())
    assert not SlowConnect.instances[-1].connected


def test_gui_rejects_empty_write_tokens_before_transport(qtbot):
    from aibox.ui.main_window import MainWindow
    win = MainWindow()
    qtbot.addWidget(win)
    page = win.modbus_page
    page.client_factory = GuiClient
    page.toggle_connection()
    qtbot.waitUntil(lambda: not page._busy)
    client = page._client
    set_field(page, 'function', '16 写多寄存器')
    set_field(page, 'values', '10,,20')
    page.request(True)
    assert not client.requests
    assert '逗号' in page.state_label.text()
    win.close()
