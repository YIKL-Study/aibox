"""Modbus RTU/TCP 主站；严格验证响应，不自动重试任何写操作。"""
import math
import os
import socket
import struct
import threading
import time

from aibox.core.checksum import crc16_modbus

FUNCTIONS = (1, 2, 3, 4, 5, 6, 15, 16)
EXCEPTIONS = {1: '非法功能', 2: '非法数据地址', 3: '非法数据值', 4: '从站设备故障',
              5: '确认，设备正在处理', 6: '从站忙', 8: '存储奇偶校验错误', 10: '网关路径不可用', 11: '网关目标设备无响应'}
TYPES = {'u16': 'H', 'i16': 'h', 'u32': 'I', 'i32': 'i', 'f32': 'f'}


class ModbusError(ValueError):
    pass


class ModbusException(ModbusError):
    def __init__(self, code):
        self.code = code
        super().__init__('Modbus 异常 0x%02X：%s' % (code, EXCEPTIONS.get(code, '未知异常')))


def wire_address(address, address_base=0):
    if type(address_base) is not int or address_base not in (0, 1) or type(address) is not int:
        raise ModbusError('地址须为整数；地址基准须为 0 或 1')
    result = address - address_base
    if not 0 <= result <= 65535:
        raise ModbusError('地址超出 16 位范围；1 基准下地址 1 对应线上地址 0，不自动解释 40001')
    return result


def build_request(function, address, count=1, values=None, address_base=0):
    if function not in FUNCTIONS or type(function) is not int:
        raise ModbusError('不支持的功能码')
    address = wire_address(address, address_base)
    if function in (1, 2, 3, 4):
        limit = 2000 if function in (1, 2) else 125
        if type(count) is not int or not 1 <= count <= limit:
            raise ModbusError('读取数量须为 1–%d' % limit)
        quantity = count
        pdu = struct.pack('>BHH', function, address, count)
    else:
        if not isinstance(values, (list, tuple)) or not values:
            raise ModbusError('写操作必须显式提供原始值数组')
        limit = 1968 if function == 15 else 123 if function == 16 else 1
        if not 1 <= len(values) <= limit or function in (5, 6) and len(values) != 1:
            raise ModbusError('写入数量不符合所选功能码限制')
        is_bit = function in (5, 15)
        maximum = 1 if is_bit else 65535
        if any(type(value) is not int or not 0 <= value <= maximum for value in values):
            raise ModbusError('写入值须为 0–%d 的整数' % maximum)
        quantity = len(values)
        if function == 5:
            pdu = struct.pack('>BHH', function, address, 0xFF00 if values[0] else 0)
        elif function == 6:
            pdu = struct.pack('>BHH', function, address, values[0])
        else:
            if is_bit:
                data = bytearray((quantity + 7) // 8)
                for i, value in enumerate(values):
                    data[i // 8] |= value << (i % 8)
            else:
                data = struct.pack('>%dH' % quantity, *values)
            pdu = struct.pack('>BHHB', function, address, quantity, len(data)) + data
    if address + quantity > 65536:
        raise ModbusError('地址加数量超出 16 位范围')
    return pdu


def parse_response(request, response):
    if not response:
        raise ModbusError('空响应')
    function = request[0]
    if response[0] == function | 0x80:
        if len(response) != 2:
            raise ModbusError('异常响应长度错误')
        raise ModbusException(response[1])
    if response[0] != function:
        raise ModbusError('响应功能码不匹配')
    address, quantity = struct.unpack('>HH', request[1:5])
    if function in (1, 2, 3, 4):
        expected = (quantity + 7) // 8 if function in (1, 2) else quantity * 2
        if len(response) != expected + 2 or response[1] != expected:
            raise ModbusError('响应字节数与请求数量不匹配')
        if function in (1, 2):
            values = [(response[2 + i // 8] >> (i % 8)) & 1 for i in range(quantity)]
        else:
            values = list(struct.unpack('>%dH' % quantity, response[2:]))
        return dict(function=function, wire_address=address, count=quantity, values=values)
    if len(response) != 5 or response != request[:5]:
        raise ModbusError('写入应答的地址、数值或数量不匹配')
    return dict(function=function, wire_address=address, written_count=1 if function in (5, 6) else quantity,
                acknowledged=True)


def decode_registers(registers, data_type='u16', byte_order='big', word_order='big', scale=1.0, offset=0.0):
    if data_type not in TYPES or byte_order not in ('big', 'little') or word_order not in ('big', 'little'):
        raise ModbusError('数值类型、字节序或字序非法')
    if not math.isfinite(scale) or not math.isfinite(offset):
        raise ModbusError('比例和偏移须为有限数')
    if any(type(value) is not int or not 0 <= value <= 65535 for value in registers):
        raise ModbusError('原始寄存器值须为 16 位无符号整数')
    width = struct.calcsize('>' + TYPES[data_type]) // 2
    if len(registers) % width:
        raise ModbusError('寄存器数量须为所选类型宽度（%d 个寄存器）的整数倍' % width)
    values = []
    for start in range(0, len(registers), width):
        words = [value.to_bytes(2, 'big') for value in registers[start:start + width]]
        if byte_order == 'little':
            words = [word[::-1] for word in words]
        if word_order == 'little':
            words.reverse()
        value = struct.unpack('>' + TYPES[data_type], b''.join(words))[0]
        converted = value * scale + offset
        values.append(converted if math.isfinite(converted) else str(converted))
    return values


class ModbusClient:
    def __init__(self, mode='tcp', host='127.0.0.1', tcp_port=502, port='', baud=9600,
                 parity='E', stopbits=1, timeout=2.0, logger=None, serial_factory=None):
        if mode not in ('tcp', 'rtu') or not math.isfinite(timeout) or not 0.05 <= timeout <= 30:
            raise ModbusError('模式须为 tcp/rtu，超时须为 0.05–30 秒')
        if type(tcp_port) is not int or not 1 <= tcp_port <= 65535:
            raise ModbusError('TCP 端口须为 1–65535')
        if type(baud) is not int or not 1 <= baud <= 10000000 or parity not in ('N', 'E', 'O') or stopbits not in (1, 2):
            raise ModbusError('RTU 串口参数非法（8 数据位、N/E/O 校验、1/2 停止位）')
        self.mode, self.host, self.tcp_port = mode, host, tcp_port
        self.port, self.baud, self.parity, self.stopbits = port, baud, parity, stopbits
        self.timeout, self.logger, self.serial_factory = timeout, logger, serial_factory
        self.transport = None
        self._transaction = 0
        self._lock = threading.Lock()
        self._last_io = 0.0
        self._closed = False

    @property
    def connected(self):
        return self.transport is not None and not self._closed

    def connect(self):
        if self.connected:
            return
        self._closed = False
        if self.mode == 'tcp':
            self.transport = socket.create_connection((self.host, self.tcp_port), self.timeout)
        else:
            if not self.port.strip():
                raise ModbusError('请选择 RTU 串口')
            if self.serial_factory is None:
                import serial
                from aibox.core.runtime_info import serial_port_in_use
                if serial_port_in_use(self.port):
                    raise ModbusError('串口被其他工具箱实例占用')
                factory = serial.Serial
            else:
                factory = self.serial_factory
            options = dict(port=self.port, baudrate=self.baud, bytesize=8, parity=self.parity,
                           stopbits=self.stopbits, timeout=self.timeout, write_timeout=self.timeout)
            if os.name != 'nt':
                options['exclusive'] = True
            self.transport = factory(**options)
        self._last_io = time.monotonic()

    def close(self):
        self._closed = True
        transport, self.transport = self.transport, None
        if transport is not None:
            if self.mode == 'tcp':
                try:
                    transport.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            else:
                try:
                    transport.cancel_read()
                except (AttributeError, OSError):
                    pass
                try:
                    transport.cancel_write()
                except (AttributeError, OSError):
                    pass
            try:
                transport.close()
            except OSError:
                pass  # 断连处理与窗口退出可能同时关闭同一设备。

    def _log(self, direction, frame):
        if self.logger:
            self.logger(direction, '[MODBUS %s] %s' % (self.mode.upper(), frame.hex(' ').upper()))

    def _receive(self, length, deadline):
        output = bytearray()
        while len(output) < length:
            if self._closed or self.transport is None:
                raise ModbusError('连接已关闭')
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('Modbus 响应超时（已收 %d/%d 字节）' % (len(output), length))
            if self.mode == 'tcp':
                self.transport.settimeout(remaining)
                try:
                    chunk = self.transport.recv(length - len(output))
                except socket.timeout as exc:
                    raise TimeoutError('Modbus TCP 响应超时') from exc
                if not chunk:
                    raise ConnectionError('Modbus TCP 对端断开连接')
            else:
                self.transport.timeout = remaining
                chunk = self.transport.read(length - len(output))
            if chunk:
                output.extend(chunk)
                self._log('RX', chunk)
                self._last_io = time.monotonic()
        return bytes(output)

    def execute(self, unit, function, address, count=1, values=None, address_base=0):
        maximum = 247 if self.mode == 'rtu' else 255
        minimum = 1 if self.mode == 'rtu' else 0
        if type(unit) is not int or not minimum <= unit <= maximum:
            raise ModbusError('站号须为 %d–%d；不支持 RTU 广播写入' % (minimum, maximum))
        request = build_request(function, address, count, values, address_base)
        with self._lock:
            if not self.connected:
                raise ModbusError('请先连接 Modbus')
            start = time.monotonic()
            deadline = start + self.timeout
            try:
                if self.mode == 'tcp':
                    self._transaction = (self._transaction + 1) & 65535
                    frame = struct.pack('>HHHB', self._transaction, 0, len(request) + 1, unit) + request
                    self.transport.sendall(frame)
                    self._log('TX', frame)
                    header = self._receive(7, deadline)
                    transaction, protocol, length, response_unit = struct.unpack('>HHHB', header)
                    if transaction != self._transaction or protocol != 0 or response_unit != unit or not 2 <= length <= 254:
                        raise ModbusError('TCP MBAP 事务号、协议号、站号或长度错误')
                    response = self._receive(length - 1, deadline)
                else:
                    # T3.5：>19200 baud 使用固定 1.75 ms，否则按字符长度计算。
                    char_bits = 1 + 8 + (self.parity != 'N') + self.stopbits
                    silence = 0.00175 if self.baud > 19200 else 3.5 * char_bits / self.baud
                    quantity = struct.unpack('>H', request[3:5])[0]
                    response_size = 5 + ((quantity + 7) // 8 if function in (1, 2) else quantity * 2) if function in (1, 2, 3, 4) else 8
                    if (len(request) + 3 + response_size) * char_bits / self.baud + silence >= self.timeout:
                        raise ModbusError('RTU 超时小于报文理论传输时间，请增加超时或提高波特率；未发送')
                    delay = self._last_io + silence - time.monotonic()
                    if delay > 0:
                        time.sleep(delay)
                    self.transport.reset_input_buffer()
                    raw = bytes([unit]) + request
                    frame = raw + crc16_modbus(raw).to_bytes(2, 'little')
                    if self.transport.write(frame) != len(frame):
                        raise ModbusError('RTU 写入不完整，未重试')
                    self.transport.flush()
                    self._log('TX', frame)
                    self._last_io = time.monotonic()
                    raw = self._receive(2, deadline)
                    if raw[1] & 0x80:
                        raw += self._receive(3, deadline)
                    elif raw[1] in (1, 2, 3, 4):
                        byte_count = self._receive(1, deadline)
                        if not 1 <= byte_count[0] <= 250:
                            raise ModbusError('RTU 字节数非法')
                        raw += byte_count + self._receive(byte_count[0] + 2, deadline)
                    elif raw[1] in (5, 6, 15, 16):
                        raw += self._receive(6, deadline)
                    else:
                        raise ModbusError('RTU 响应功能码非法')
                    if crc16_modbus(raw[:-2]) != int.from_bytes(raw[-2:], 'little'):
                        raise ModbusError('RTU CRC 校验错误')
                    if raw[0] != unit:
                        raise ModbusError('RTU 响应站号不匹配')
                    response = raw[1:-2]
                result = parse_response(request, response)
                result.update(unit=unit, address=address, address_base=address_base,
                              elapsed_ms=(time.monotonic() - start) * 1000, mode=self.mode)
                return result
            except ModbusException:
                raise
            except BaseException:
                self.close()  # 非完整可信帧的错误必须重连，避免残留响应串入下一事务。
                raise
