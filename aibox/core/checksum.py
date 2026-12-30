"""发送校验附加算法（批12 功能③）：CRC16-Modbus / 累加和8 / XOR8。

- crc16_modbus：标准 Modbus CRC16，初值 0xFFFF、多项式 0xA001（反射），
  已知向量 b"123456789" → 0x4B37
- sum8：全部字节累加取低 8 位
- xor8：全部字节异或
- append_checksum：按算法把校验字节追加到数据尾部；
  CRC16 附加低字节在前（小端），8 位算法附加 1 字节；
  算法为 None/"无" 时原样返回，未知算法抛 ValueError
"""


def crc16_modbus(data):
    """计算 CRC16-Modbus（Modbus RTU 标准校验），返回 16 位整数"""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc


def sum8(data):
    """累加和8：全部字节求和取低 8 位"""
    return sum(data) & 0xFF


def xor8(data):
    """XOR8：全部字节依次异或"""
    out = 0
    for byte in data:
        out ^= byte
    return out


def append_checksum(data, algo):
    """按算法附加校验字节，返回新字节串

    algo: "CRC16-Modbus"（附加小端 2 字节）| "累加和8" | "XOR8"（各附加 1 字节）
          | None / "无"（原样返回）| 其他值抛 ValueError
    """
    if not algo or algo == "无":
        return bytes(data)
    if algo == "CRC16-Modbus":
        crc = crc16_modbus(data)
        return bytes(data) + bytes([crc & 0xFF, (crc >> 8) & 0xFF])
    if algo == "累加和8":
        return bytes(data) + bytes([sum8(data)])
    if algo == "XOR8":
        return bytes(data) + bytes([xor8(data)])
    raise ValueError("未知校验算法: %s" % algo)
