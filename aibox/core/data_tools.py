"""与界面无关的数据转换、参数化 CRC 和流式哈希。"""
import hashlib
import math
import re
import struct
from pathlib import Path

from aibox.core.checksum import crc16_modbus, sum8, xor8

CRC_PRESETS = {
    'CRC-8/SMBUS': dict(width=8, poly=0x07, init=0, refin=False, refout=False, xorout=0),
    'CRC-16/MODBUS': dict(width=16, poly=0x8005, init=0xFFFF, refin=True, refout=True, xorout=0),
    'CRC-16/CCITT-FALSE': dict(width=16, poly=0x1021, init=0xFFFF, refin=False, refout=False, xorout=0),
    'CRC-32/ISO-HDLC': dict(width=32, poly=0x04C11DB7, init=0xFFFFFFFF, refin=True, refout=True, xorout=0xFFFFFFFF),
}
HASH_ALGORITHMS = ('md5', 'sha1', 'sha256', 'sha512')


def parse_hex(text):
    """空格分隔或连续 HEX；接受逐字节 0x 前缀，拒绝半字节。"""
    parts = text.split()
    if not parts:
        return b''
    normalized = []
    for part in parts:
        part = part[2:] if part.lower().startswith('0x') else part
        if not part or len(part) % 2 or re.fullmatch(r'[0-9a-fA-F]+', part) is None:
            raise ValueError('HEX 必须由完整字节组成，例如 AA 55 或 0xAA 0x55')
        normalized.append(part)
    return bytes.fromhex(''.join(normalized))


def convert_integer(text, base=10, width=32, signed=False):
    if base not in (2, 8, 10, 16) or width not in (8, 16, 32, 64):
        raise ValueError('进制须为 2/8/10/16，位宽须为 8/16/32/64')
    value = int(text.strip(), base)
    low, high = (-(1 << (width - 1)), (1 << (width - 1)) - 1) if signed else (0, (1 << width) - 1)
    if not low <= value <= high:
        raise ValueError('数值超出 %s 位%s整数范围 [%s, %s]' % (width, '有符号' if signed else '无符号', low, high))
    raw = value & ((1 << width) - 1)
    return dict(value=value, width=width, signed=signed, binary=format(raw, '0%db' % width),
                octal=format(raw, 'o'), decimal=str(value), hex=format(raw, '0%dX' % (width // 4)),
                bits=[(raw >> i) & 1 for i in reversed(range(width))])


def convert_bytes(text, mode='text', encoding='utf-8', number_type='u32', endian='little'):
    if endian not in ('little', 'big'):
        raise ValueError('字节序须为 little 或 big')
    formats = {'u8': 'B', 'i8': 'b', 'u16': 'H', 'i16': 'h', 'u32': 'I', 'i32': 'i',
               'u64': 'Q', 'i64': 'q', 'f32': 'f', 'f64': 'd'}
    if number_type not in formats:
        raise ValueError('未知数值类型')
    fmt = ('<' if endian == 'little' else '>') + formats[number_type]
    if mode == 'text':
        data = text.encode(encoding, errors='strict')
    elif mode == 'hex':
        data = parse_hex(text)
    elif mode == 'number':
        if number_type.startswith('f'):
            value = float(text)
        else:
            try:
                value = int(text.strip(), 0)
            except ValueError:
                value = int(text.strip(), 10)
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError('请输入有限浮点数')
        try:
            data = struct.pack(fmt, value)
        except (struct.error, OverflowError) as exc:
            raise ValueError('数值超出所选类型范围') from exc
    else:
        raise ValueError('输入模式须为 text / hex / number')
    try:
        decoded, decode_error = data.decode(encoding, errors='strict'), None
    except UnicodeDecodeError as exc:
        decoded, decode_error = None, str(exc)
    expected_size = struct.calcsize(fmt)
    number = struct.unpack(fmt, data)[0] if len(data) == expected_size else None
    # JSON 不输出非标准 NaN/Infinity；用字符串显示 IEEE 754 特殊值。
    if isinstance(number, float) and not math.isfinite(number):
        number = str(number)
    return dict(hex=data.hex(' ').upper(), size=len(data), text=decoded, decode_error=decode_error,
                number=number, number_type=number_type, endian=endian, encoding=encoding,
                number_note=None if len(data) == expected_size else '所选数值类型需要 %d 字节，当前为 %d 字节' % (expected_size, len(data)))


def _reflect(value, width):
    return int(format(value, '0%db' % width)[::-1], 2)


def crc(data, width, poly, init=0, refin=False, refout=False, xorout=0):
    if width not in (8, 16, 32):
        raise ValueError('CRC 位宽须为 8/16/32')
    mask = (1 << width) - 1
    if any(not 0 <= value <= mask for value in (poly, init, xorout)) or poly == 0:
        raise ValueError('CRC 参数须在位宽范围内，多项式不能为 0')
    value = init
    for byte in data:
        value ^= (_reflect(byte, 8) if refin else byte) << (width - 8)
        for _ in range(8):
            value = ((value << 1) ^ poly if value & (1 << (width - 1)) else value << 1) & mask
    return (_reflect(value, width) if refout else value) ^ xorout


def calculate_check(data, algorithm='CRC-16/MODBUS', **custom):
    width = 8
    if algorithm == 'SUM8':
        value = sum8(data)
    elif algorithm == 'XOR8':
        value = xor8(data)
    elif algorithm == 'LRC':
        value = (-sum(data)) & 0xFF
    else:
        if algorithm == 'custom':
            params = custom
        elif algorithm in CRC_PRESETS:
            params = CRC_PRESETS[algorithm]
        else:
            raise ValueError('未知校验算法')
        width = params.get('width', 16)
        value = crc16_modbus(data) if algorithm == 'CRC-16/MODBUS' else crc(data, **params)
    size = width // 8
    return dict(algorithm=algorithm, value=value, hex=format(value, '0%dX' % (size * 2)),
                little_endian=value.to_bytes(size, 'little').hex(' ').upper(),
                big_endian=value.to_bytes(size, 'big').hex(' ').upper())


def hash_data(data, algorithm='sha256'):
    if algorithm not in HASH_ALGORITHMS:
        raise ValueError('不支持的哈希算法')
    return dict(algorithm=algorithm, size=len(data), digest=hashlib.new(algorithm, data).hexdigest())


def hash_file(path, algorithm='sha256', cancel=None):
    if algorithm not in HASH_ALGORITHMS:
        raise ValueError('不支持的哈希算法')
    digest, size = hashlib.new(algorithm), 0
    with Path(path).open('rb') as stream:
        while True:
            if cancel is not None and cancel.is_set():
                raise ValueError('文件哈希已取消')
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
    return dict(algorithm=algorithm, size=size, digest=digest.hexdigest(), path=str(Path(path).resolve()))
