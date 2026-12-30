"""XMODEM/YMODEM 发送协议栈（批8，串口 Bootloader 烧录）。

- XmodemSender：XMODEM-Checksum（NAK 起手）与 XMODEM-CRC（C 起手）双模式，
  128 字节块，EOT 两段式握手（首 EOT→NAK，次 EOT→ACK），目标 CAN 即中止
- YmodemSender：YMODEM-CRC，块0 传文件名+文件大小，数据后 EOT 握手再发空块0 收尾
- 目标须实现匹配的 XMODEM/YMODEM 接收端；不实现 STM32 ROM AN3155 写入协议
"""
import time

# 协议控制字符
SOH = 0x01   # 128 字节块起始
EOT = 0x04   # 传输结束
ACK = 0x06   # 应答正确
NAK = 0x15   # 应答错误/校验和模式请求
CAN = 0x18   # 目标中止
C = 0x43     # 'C'：请求 CRC 模式

# 等待应答超时（秒）：目标未进入 Bootloader 时报错而不是死等
DEFAULT_TIMEOUT = 2.0

# 单块最大重发次数（链路噪声下重试）
MAX_RETRY = 10

# XMODEM/YMODEM 块大小
BLOCK = 128


def crc16(data):
    """CRC-16/XMODEM（多项式 0x1021，初值 0）：YMODEM 与 XMODEM-CRC 校验"""
    crc = 0
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


class _Sender:
    """发送端公共逻辑：带超时的应答读取与块发送（子类定义握手流程）"""

    def __init__(self, port, timeout=DEFAULT_TIMEOUT):
        self.port = port
        self.timeout = timeout

    def _recv(self, timeout=None):
        """读 1 字节（轮询带超时）；超时返回 None，收到 CAN 返回 CAN"""
        deadline = time.time() + (timeout if timeout is not None else self.timeout)
        while time.time() < deadline:
            b = self.port.read(1)
            if b:
                return b[0]
            time.sleep(0.005)
        return None

    def _handshake_error(self, got):
        """握手阶段失败统一报错（提示进入 Bootloader）"""
        if got is None:
            raise RuntimeError(
                "握手超时: 接收端未返回 C/NAK（请启动匹配的 XMODEM/YMODEM Bootloader；"
                "VSPD 只连接串口，不模拟接收程序）"
            )
        return RuntimeError("握手失败: 收到 0x%02X（非 XMODEM/YMODEM 应答）" % got)

    def _send_block(self, seq, payload, use_crc=True):
        """发送一个数据块并等待应答：ACK→True；CAN→None（中止）；重试耗尽→False"""
        if len(payload) < BLOCK:
            payload = payload + b"\xFF" * (BLOCK - len(payload))  # 末块 0xFF 填充
        head = bytes([SOH if BLOCK == 128 else 0x02, seq & 0xFF, (~seq) & 0xFF])
        if use_crc:
            tail = crc16(payload).to_bytes(2, "big")
        else:
            tail = bytes([sum(payload) & 0xFF])
        packet = head + payload + tail
        for _ in range(MAX_RETRY):
            self.port.write(packet)
            r = self._recv()
            if r is None:
                return False  # 等待应答超时
            if r == CAN:
                return None  # 目标中止传输
            if r == ACK:
                return True
            # NAK/意外字节 → 重发
        return False

    def _finish_eot(self):
        """EOT 两段式握手：EOT→NAK→EOT→ACK；返回是否完成"""
        self.port.write(b"\x04")
        r = self._recv()
        if r == CAN:
            return None
        if r == NAK:
            self.port.write(b"\x04")
            r = self._recv()
            # 部分实现首 EOT 直接 ACK，兼容两种
        return r == ACK


class XmodemSender(_Sender):
    """XMODEM 发送端：按目标首应答自动选择 CRC（C）或校验和（NAK）模式"""

    def send(self, data, progress=None):
        """发送字节流：成功 True；目标 CAN 中止 False；握手失败抛 RuntimeError"""
        r = self._recv()
        if r == CAN:
            return False
        if r is None or r not in (C, NAK):
            raise self._handshake_error(r)
        use_crc = r == C
        seq = 1
        total = len(data)
        last_p = -1
        if progress:
            progress(0)
            last_p = 0
        for off in range(0, max(total, 1), BLOCK):
            chunk = data[off:off + BLOCK]
            if not chunk and total:
                break
            r = self._send_block(seq, chunk, use_crc=use_crc)
            if r is None:
                return False  # CAN 中止
            if r is False:
                return False  # 重试耗尽/超时
            seq = (seq + 1) & 0xFF or 1  # 0 为 YMODEM 文件头，数据块避开 0
            sent = min(off + BLOCK, total)
            if progress and total:
                p = int(sent * 100 / total)
                if p != last_p:
                    progress(p)
                    last_p = p
        if not self._finish_eot():
            return False
        if progress and last_p != 100:
            progress(100)
        return True


class YmodemSender(_Sender):
    """YMODEM 发送端：块0 传文件名/大小，末尾发空块0 收尾。"""

    def send(self, data, filename="fw.bin", progress=None):
        """发送字节流（带文件头）：成功 True；目标 CAN 中止 False；握手失败抛 RuntimeError"""
        r = self._recv()
        if r == CAN:
            return False
        if r != C:
            raise self._handshake_error(r)  # YMODEM 必须 CRC 模式（C 起手）
        last_p = -1
        if progress:
            progress(0)
            last_p = 0
        # 块0：文件名\0十进制大小\0（目标 ACK 后回发 C 请求数据）
        name = filename.encode("ascii", errors="replace")[:100]
        header = name + b"\0" + str(len(data)).encode("ascii") + b"\0"
        r = self._send_block(0, header, use_crc=True)
        if r is not True:
            return False if r is not None else False
        r = self._recv()  # 等目标回发 C（请求第一块数据）
        if r == C:
            seq = 1
            total = len(data)
            for off in range(0, total, BLOCK):
                chunk = data[off:off + BLOCK]
                r = self._send_block(seq, chunk, use_crc=True)
                if r is not True:
                    return False  # CAN 中止或重试耗尽
                seq = (seq + 1) & 0xFF or 1
                sent = min(off + BLOCK, total)
                if progress and total:
                    p = int(sent * 100 / total)
                    if p != last_p:
                        progress(p)
                        last_p = p
        elif r is None:
            return False  # CAN
        else:
            raise RuntimeError("YMODEM 文件头未获确认（收到 0x%02X）" % (r if r is not None else 0))
        # EOT 握手：EOT→NAK→EOT→ACK→C→空块0→ACK
        if self._finish_eot() is not True:
            return False
        r = self._recv()  # 目标发 C 请求收尾文件头
        if r == C:
            r = self._send_block(0, b"", use_crc=True)
            if r is not True:
                return False if r is not None else False
        elif r is None:
            return False
        # r 为其他值时视为收尾完成（宽松兼容）
        if progress and last_p != 100:
            progress(100)
        return True
