"""协议帧解析器（批12 功能②）：增量状态机，纯逻辑无 Qt 依赖

帧格式：帧头 + [长度字段@长度偏移] + 数据区 + [校验]
- 长度值 = 长度字段之后到帧尾的字节数（含校验）
- 帧总长 = 长度偏移 + 长度字节数 + 长度值
- 校验范围 = 帧起始到校验字段之前；类型 none/sum8/crc16_modbus
- 字段按声明顺序从数据区连续解析，支持 u8/u16le/u16be/u32le/u32be/f32le/f32be

行为：噪声自动重同步（搜帧头）、半包缓冲等待、坏校验帧整帧丢弃、
非法超长长度值丢弃该帧头继续搜，防止伪帧头卡死状态机。
"""
import struct

from aibox.core.checksum import crc16_modbus, sum8


class FrameParser:
    """帧解析状态机：feed() 喂原始 RX 字节，产出解析结果列表"""

    MAX_FRAME = 4096  # 帧总长上限：超过视为非法长度，丢弃重新同步

    CRC_SIZES = {"none": 0, "sum8": 1, "crc16_modbus": 2}
    TYPE_SIZES = {
        "u8": 1, "u16le": 2, "u16be": 2,
        "u32le": 4, "u32be": 4, "f32le": 4, "f32be": 4,
    }

    def __init__(self, header, len_off, len_size, crc, fields):
        """构建解析模板（配置非法抛 ValueError，状态不产生）

        header：hex 帧头（可含空格，如 "AA 55"）；len_off：长度字段在帧内偏移；
        len_size：长度字段字节数（1/2，小端）；crc：校验类型键；
        fields：[(名称, 字节数, 类型)]，字节数必须与类型宽度一致。
        """
        try:
            self._header = bytes.fromhex(header.replace(" ", ""))
        except ValueError:
            raise ValueError("帧头必须是十六进制（如 AA 55）") from None
        if not self._header:
            raise ValueError("帧头不能为空")
        if len_size not in (1, 2):
            raise ValueError("长度字节数只支持 1 或 2")
        if crc not in self.CRC_SIZES:
            raise ValueError("未知校验类型: %s" % crc)
        if len_off < 0 or len_off > self.MAX_FRAME:
            raise ValueError("长度偏移非法")
        norm_fields = []
        for name, size, typ in fields:
            if typ not in self.TYPE_SIZES:
                raise ValueError("未知字段类型: %s" % typ)
            if size != self.TYPE_SIZES[typ]:
                raise ValueError(
                    "字段 %s 字节数 %d 与类型 %s 宽度不符" % (name, size, typ)
                )
            norm_fields.append((name, size, typ))
        self._len_off = len_off
        self._len_size = len_size
        self._crc = crc
        self._fields = norm_fields
        self._buf = bytearray()  # 未消费的 RX 字节缓冲（半包等待）

    def reset(self):
        """清空缓冲（丢弃半包残片，如串口重开时）"""
        self._buf.clear()

    def feed(self, data):
        """喂入一段原始字节，返回本次完整解析出的帧列表

        结果项：{"values": [(字段名, 数值)], "raw": 整帧 hex 串}；
        坏校验/字段越界的帧整帧丢弃不产出。
        """
        self._buf.extend(data)
        frames = []
        while True:
            idx = self._buf.find(self._header)
            if idx < 0:
                # 无完整帧头：仅保留可能构成帧头前缀的尾部字节（半包）
                keep = len(self._header) - 1
                if len(self._buf) > keep:
                    del self._buf[: len(self._buf) - keep]
                break
            if idx > 0:
                del self._buf[:idx]  # 丢弃帧头前噪声
            if len(self._buf) < self._len_off + self._len_size:
                break  # 长度字段未到齐：半包等待
            len_val = int.from_bytes(
                self._buf[self._len_off : self._len_off + self._len_size], "little"
            )
            total = self._len_off + self._len_size + len_val
            if total > self.MAX_FRAME:
                del self._buf[:1]  # 非法长度：丢一个字节重搜（防伪帧头卡死）
                continue
            if len(self._buf) < total:
                break  # 帧体未到齐：半包等待
            frame = bytes(self._buf[:total])
            del self._buf[:total]
            if not self._crc_ok(frame):
                continue  # 坏校验：整帧丢弃
            values = self._parse_fields(frame)
            if values is None:
                continue  # 数据区长度与字段声明不符：视为坏帧丢弃
            frames.append(
                {"values": values, "raw": frame.hex(" ")}
            )
        return frames

    def _crc_ok(self, frame):
        """按模板校验帧：校验范围=帧首到校验字段前，比较与附加字节一致"""
        crc_size = self.CRC_SIZES[self._crc]
        if crc_size == 0:
            return True
        body, tail = frame[:-crc_size], frame[-crc_size:]
        if self._crc == "sum8":
            expect = bytes([sum8(body)])
        else:
            expect = crc16_modbus(body).to_bytes(2, "little")
        return tail == expect

    def _parse_fields(self, frame):
        """从数据区按声明顺序解析字段；长度不足返回 None（坏帧）"""
        payload = frame[self._len_off + self._len_size :]
        values = []
        pos = 0
        for name, size, typ in self._fields:
            raw = payload[pos : pos + size]
            if len(raw) < size:
                return None
            if typ == "u8":
                values.append((name, raw[0]))
            elif typ == "u16le":
                values.append((name, int.from_bytes(raw, "little")))
            elif typ == "u16be":
                values.append((name, int.from_bytes(raw, "big")))
            elif typ == "u32le":
                values.append((name, int.from_bytes(raw, "little")))
            elif typ == "u32be":
                values.append((name, int.from_bytes(raw, "big")))
            elif typ == "f32le":
                values.append((name, struct.unpack("<f", raw)[0]))
            elif typ == "f32be":
                values.append((name, struct.unpack(">f", raw)[0]))
            pos += size
        return values
