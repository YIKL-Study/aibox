"""Numeric validation shared by Watch controls and the GDB write path."""
import math
import re
import struct
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation


def integer_value(text):
    """GDB may render an 8-bit integer as a number followed by a quoted character."""
    if text in ('true', 'false'):
        return int(text == 'true')
    match = re.fullmatch(r"([+-]?(?:0[xX][\da-fA-F]+|0[bB][01]+|[0-9]+))(?:\s+'.*')?", text)
    if match and len(match[1]) <= 80:
        number = match[1]
        return int(number, 10 if number.lstrip('+-').isdigit() else 0)
    return None


@dataclass(frozen=True)
class WatchScalar:
    kind: str
    bits: int = 0

    def resolve(self, expression, evaluate):
        """Native C widths and the signedness of plain char depend on the target ABI."""
        if self.bits:
            return self
        kind = self.kind
        if kind == 'char':
            sign = evaluate('((char)-1) < 0')
            if sign not in ('true', 'false', '0', '1'):
                raise ValueError('无法确认目标 char 的有符号性，已停止写入')
            kind = 'signed' if sign in ('true', '1') else 'unsigned'
        size = evaluate(f'sizeof({expression})')
        if size not in ('1', '2', '4', '8') or kind == 'float' and size not in ('4', '8'):
            raise ValueError('无法确认目标变量宽度，已停止写入')
        return WatchScalar(kind, int(size) * 8)

    def number(self, text):
        """Return the value at the target precision or reject before assigning."""
        integer = integer_value(text)
        if self.kind == 'float':
            try:
                exact = Decimal(integer if integer is not None else text)
                value = float(exact)
                if self.bits == 32:
                    value = struct.unpack('>f', struct.pack('>f', value))[0]
                if math.isfinite(value) and (value != 0 or exact.is_zero()):
                    return value
            except (InvalidOperation, ValueError, OverflowError, struct.error):
                pass
            raise ValueError(f'数值超出 {self.bits} 位浮点范围')
        if integer is None:
            raise ValueError('整数变量只接受整数或布尔值')
        signed = self.kind == 'signed'
        lower = -(1 << (self.bits - 1)) if signed else 0
        upper = (1 << (self.bits - int(signed))) - 1
        if not lower <= integer <= upper:
            raise ValueError(f'数值超出范围，请输入 {lower} 到 {upper} 的整数')
        return integer

    def matches(self, text, expected):
        try:
            return isinstance(text, str) and self.number(text) == expected
        except ValueError:
            return False


def watch_scalar(type_name):
    """Recognize C scalar types explicitly. Unresolved aliases and pointers stay read-only."""
    name = ' '.join(t for t in type_name.split() if t not in ('volatile', 'restrict', '__restrict'))
    if name in ('bool', '_Bool'):
        return WatchScalar('bool', 1)
    if name in ('float', 'double'):
        return WatchScalar('float')
    fixed = re.fullmatch(r'(?:std::)?(u?)int(8|16|32|64)_t', name)
    if fixed:
        return WatchScalar('unsigned' if fixed[1] else 'signed', int(fixed[2]))
    if name == 'char':
        return WatchScalar('char')
    words = name.split()
    if words and all(t in ('signed', 'unsigned', 'char', 'short', 'int', 'long') for t in words):
        return WatchScalar('unsigned' if 'unsigned' in words else 'signed')
    return None
