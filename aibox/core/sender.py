"""发送逻辑：文本/Hex 编码发送 + TX 落盘（T2-1）。

职责（技术方案 §4.3）：
- send_text：按编码（默认 UTF-8）发送文本；空/纯空白不发（AC-011）
- send_hex：解析 "0xAA 0xBB" / "AA BB" 形式；非法输入抛 ValueError 不写端口
- 发送成功后以 [TX] 方向标记写入日志文件，与 [RX] 可区分（AC-017）
"""

import threading


class Sender:
    """串口发送器（串口对象与写入器可注入，便于测试）"""

    def __init__(self, port_obj, writer=None, *, feed=None):
        self._port = port_obj
        self._writer = writer
        self._feed = feed
        self._write_lock = threading.Lock()
        self._invalidated = False

    def send_text(self, text, encoding="utf-8", log=None):
        """按编码发送文本，返回发送字节数；空输入不发送（AC-011）

        log: 落盘/显示用文本（缺省用原文）。UI 传入可见表示（真实换行转义为
        \\r\\n 字面量），保证日志文件始终单行、且能看出实际是否带了回车。
        """
        if text is None or not text.strip():
            return 0
        data = text.encode(encoding, errors="replace")
        self._write(data, text if log is None else log)
        return len(data)

    def send_hex(self, hex_str, log=None):
        """解析 Hex 字符串发送（支持 0xAA 与 AA 两种写法），返回字节数

        log: 落盘/显示用文本（缺省用实际字节的 hex 表示）。
        """
        data = self._parse_hex(hex_str)
        if not data:
            return 0
        self._write(data, data.hex(" ") if log is None else log)
        return len(data)

    def send_bytes(self, data, log=None, *, before_write=None):
        """字节直写通道（批12 功能③）：供附加校验后的 payload 使用，返回字节数

        log: 落盘/显示用文本（缺省用实际字节的 hex 表示）；False 跳过 TX 内容日志，供交互终端使用。
        """
        if not data:
            return 0
        if self._write(bytes(data), bytes(data).hex(" ") if log is None else log, before_write) is False:
            return 0
        return len(data)

    # ---- 内部实现 ----

    def invalidate(self):
        """Nonblocking connection fence; do not wait for a driver holding write()."""
        self._invalidated = True

    def _write(self, data, log_text, before_write=None):
        """写端口并以 [TX] 落盘；未连接时明确报错"""
        if self._port is None:
            raise RuntimeError("串口未连接")
        with self._write_lock:
            if self._invalidated:
                raise RuntimeError("发送通道已关闭，未发送")
            if before_write is not None and not before_write():
                return False
            try:
                written = self._port.write(data)
                if self._invalidated:
                    raise RuntimeError("发送已取消，驱动返回较晚；结果不确定，未自动重试")
                if written != len(data):
                    raise IOError("串口写入不完整：%s/%d 字节，未自动重试" % (written, len(data)))
                # Publish only confirmed bytes. Terminal keystrokes opt out of
                # both TX logging and passive views, including local passwords.
                if self._feed is not None and log_text is not False:
                    self._feed.publish("TX", data)
                if self._writer is not None and log_text is not False:
                    self._writer.push("TX", log_text)
            except Exception as exc:
                if self._writer is not None:
                    try:self._writer.push("TX_ERROR", "requested=%d error=%s" % (len(data), exc))
                    except Exception:pass
                raise

    @staticmethod
    def _parse_hex(hex_str):
        """解析 Hex 输入为字节串；空输入返回 b''；非法内容抛 ValueError"""
        tokens = hex_str.replace(",", " ").split()
        if not tokens:
            return b""
        out = bytearray()
        for tok in tokens:
            tok = tok.lower().removeprefix("0x")
            try:
                out.append(int(tok, 16))
            except ValueError:
                raise ValueError("非法 Hex 输入: %s" % tok)
        return bytes(out)
