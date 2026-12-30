"""串口 Bootloader 烧录器（批8）：YMODEM / XMODEM 协议接入 Flasher 抽象层。

- ymodem：实现 YMODEM-CRC 的自制/厂商 Bootloader；并非 STM32 ROM AN3155 写入协议
- xmodem：自制 Bootloader（XMODEM-CRC/校验和自动协商）
- detect：走 AN3155 通用命令（同步 0x7F + GetID 0x02，读 DEV_ID 对齐 DBGMCU 表）
- 串口参数由界面端口栏/CLI --port --baud 注入（configure）
"""
from aibox.flash.base import Flasher, register_flasher
from aibox.flash.xmodem import XmodemSender, YmodemSender

# AN3155 帧头/应答（STM32 内置 Bootloader，参 AN3155 应用笔记）
_AN_ACK = 0x79
_AN_NACK = 0x1F
_AN_CMD_GETID = 0x02
_AN_CMD_GET = 0x00

# DEV_ID（0x0410 等，16 位高字节后随）→ 系列名，与 DAPLink 同表口径
_AN_DEV_SERIES = {
    0x410: "STM32F1", 0x430: "STM32F411", 0x458: "STM32G0",
    0x446: "STM32F1", 0x448: "STM32F3", 0x460: "STM32G4",
}


def _open_port(port, baud, timeout=1.0):
    """打开串口（模块级函数，便于测试桩替换）：超时给足握手应答窗口"""
    import serial
    import os
    from aibox.core.runtime_info import serial_port_in_use
    if serial_port_in_use(port):
        raise serial.SerialException('串口被其他工具箱实例占用：%s' % port)
    return serial.Serial(port=port, baudrate=baud, timeout=timeout,
                         **({'exclusive': True} if os.name != 'nt' else {}))


def _to_contiguous_bin(path):
    """把固件读成连续字节流：BIN 直读；HEX 单段解析，多段不连续报错（YMODEM 按整体传输）

    YMODEM/XMODEM 传输的是文件内容整体，HEX 多段（跨页间隙）无法用单一基址表达，
    此时报错提示用户转为 BIN（地址由 Bootloader 决定）。
    """
    suffix = str(path).lower().rsplit(".", 1)[-1]
    if suffix == "bin":
        from pathlib import Path
        return Path(path).read_bytes()
    from aibox.flash.daplink import _parse_hex
    segments = _parse_hex(path)
    if len(segments) > 1:
        raise ValueError(
            "HEX 含多个不连续段，无法按连续字节传输（%d 段）——请转为 BIN 或用 DAPLink 烧录"
            % len(segments)
        )
    return segments[0][1]


def _read_an_sync(port, timeout=1.0):
    """AN3155 同步：发 0x7F 等 0x79 应答；失败返回 False"""
    import time
    port.write(b"\x7f")
    deadline = time.time() + timeout
    while time.time() < deadline:
        b = port.read(1)
        if b:
            return b[0] == _AN_ACK
        time.sleep(0.005)
    return False


def _read_an_id_full(port, timeout=1.0):
    """AN3155 GetID 完整读取：ACK(1) + N(1) + ID(2)，返回 ID 或 None"""
    import time
    port.write(b"\x02")
    deadline = time.time() + timeout
    got = b""
    while time.time() < deadline and len(got) < 4:
        b = port.read(1)
        if b:
            got += b
    if len(got) < 4 or got[0] != _AN_ACK:
        return None
    port.write(bytes([_AN_ACK]))  # ACK 结束 GetID（无 CRC 的标准握手收尾）
    return (got[2] << 8) | got[3]


class UartFlasher(Flasher):
    """串口 Bootloader 烧录器基类：端口注入 + AN3155 检测 + 校验"""

    name = ""
    protocol = ""  # "ymodem" | "xmodem"

    def __init__(self, port=None, baud=115200, current_port=None):
        self.port = port
        self.baud = baud
        self.current_port = current_port  # 批9：界面已打开的端口对象（复用，不二次打开）

    def configure(self, port=None, baud=None, use_current_port=None):
        """注入串口参数（UI 端口栏 / CLI --port --baud / 已打开端口对象），返回 self 支持链式调用"""
        if use_current_port is not None:
            self.current_port = use_current_port
        if port:
            self.port = port
        if baud:
            self.baud = int(baud)
        return self

    def _acquire_port(self):
        """取串口对象：优先复用界面已打开的端口（避免二次打开报占用），否则新打开"""
        if self.current_port is not None:
            return self.current_port, False  # (端口, 是否需要由我们关闭)
        if not self.port:
            raise RuntimeError("未指定串口: 请在界面选择端口或 CLI 传 --port")
        return _open_port(self.port, self.baud), True

    @staticmethod
    def _release_port(ser, owned):
        """仅关闭由本烧录器打开的端口（复用界面端口时保持连接不断）"""
        if owned:
            ser.close()

    def list_probes(self):
        """枚举系统可用串口（与串口页同源）"""
        from aibox.core.ports import list_ports
        return list_ports()

    def detect(self):
        """AN3155 检测：同步 + GetID → DEV_ID 解码芯片系列（AC-018）"""
        ser, owned = self._acquire_port()
        try:
            if not _read_an_sync(ser):
                raise RuntimeError(
                    "Bootloader 无应答: 请让芯片进入 ISP 模式（BOOT0/复位时序）并检查接线"
                )
            dev_id = _read_an_id_full(ser)
            if dev_id is None:
                raise RuntimeError("读取芯片 ID 失败（GetID 无应答）")
            return {
                "probe": self.port or "current",
                "chip": _AN_DEV_SERIES.get(dev_id, "Unknown(0x%03X)" % dev_id),
                "core": "",
                "flash_size": 0,
                "protocol": self.protocol,
                "dev_id": "0x%03X" % dev_id,
            }
        finally:
            self._release_port(ser, owned)

    @staticmethod
    def validate(firmware_path):
        """烧录前校验固件：扩展名/存在/非空（与 DAPLink 同规则 AC-022）"""
        from pathlib import Path
        p = Path(firmware_path)
        if p.suffix.lower() not in (".hex", ".bin"):
            raise ValueError("固件格式错误: 仅支持 .hex/.bin（%s）" % p.name)
        if not p.exists():
            raise ValueError("固件文件不存在: %s" % p)
        size = p.stat().st_size
        if size == 0:
            raise ValueError("固件文件为空: %s" % p.name)
        return size


@register_flasher
class YmodemFlasher(UartFlasher):
    """YMODEM 串口烧录器：目标须实现兼容的 YMODEM Bootloader"""

    name = "ymodem"
    protocol = "ymodem"

    def flash(self, firmware_path, progress=None):
        """YMODEM 发送（文件头含文件名与大小）"""
        self.validate(firmware_path)
        data = _to_contiguous_bin(firmware_path)
        ser, owned = self._acquire_port()  # 批9：复用界面端口 / CLI 自开
        try:
            from pathlib import Path
            fname = Path(firmware_path).name
            return bool(YmodemSender(ser).send(data, filename=fname, progress=progress))
        finally:
            self._release_port(ser, owned)


@register_flasher
class XmodemFlasher(UartFlasher):
    """XMODEM 串口烧录器：自制简单 Bootloader（CRC/校验和自动协商）"""

    name = "xmodem"
    protocol = "xmodem"

    def flash(self, firmware_path, progress=None):
        """XMODEM 发送（按目标首应答选 CRC 或校验和）"""
        self.validate(firmware_path)
        data = _to_contiguous_bin(firmware_path)
        ser, owned = self._acquire_port()  # 批9：复用界面端口 / CLI 自开
        try:
            return bool(XmodemSender(ser).send(data, progress=progress))
        finally:
            self._release_port(ser, owned)
