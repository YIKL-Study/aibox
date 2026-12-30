"""串口 Bootloader 烧录（批8）：YMODEM/XMODEM 协议栈 + 烧录器注册 + CLI 入口"""
import json

import pytest

from aibox.cli.__main__ import main
from aibox.flash import get_flasher, list_flashers, uart
from aibox.flash.xmodem import XmodemSender, YmodemSender, crc16


class FakeBootPort:
    """模拟串口 Bootloader 接收端：按 XMODEM/YMODEM 应答并累积文件数据（含 AN3155 应答）"""

    def __init__(self, ymodem=True, crc=True, an3155=False, can_on_data=False):
        self.ymodem = ymodem
        self.crc = crc
        self.an3155 = an3155
        self.can_on_data = can_on_data
        self._rxbuf = b""
        self._replies = b"" if an3155 else (b"C" if crc else b"\x15")
        self._eot = 0
        self._can_sent = False
        self.block0 = None      # YMODEM 文件头（文件名/大小）
        self.data = bytearray()  # 收到的数据块累积
        self.closed = False

    def write(self, data):
        data = bytes(data)
        if self.an3155:
            # AN3155 应答：0x7F 同步 / 0x02 GetID → ACK；主机 ACK → ACK + N + ID
            if data == b"\x7f":
                self._replies += b"\x79"
            elif data == b"\x02":
                self._replies += b"\x79\x01\x04\x10"  # ACK, N=1, ID=0x0410(F1)
            elif data == b"\x79":
                pass  # 主机结束应答，无需再回
            return len(data)
        self._rxbuf += data
        self._parse()
        return len(data)

    def read(self, n=1):
        if self._replies:
            out, self._replies = self._replies[:n], self._replies[n:]
            return out
        return b""

    def close(self):
        self.closed = True

    def _parse(self):
        """解析发送端写入的完整包并生成应答（ACK/NAK/C/EOT 应答）"""
        while self._rxbuf:
            h = self._rxbuf[0]
            if h == 0x04:  # EOT：首 EOT 回 NAK，次 EOT 回 ACK（YMODEM 再发 C 请求收尾）
                self._eot += 1
                self._rxbuf = self._rxbuf[1:]
                if self._eot == 1:
                    self._replies += b"\x15"
                else:
                    self._replies += b"\x06"
                    if self.ymodem:
                        self._replies += b"C"
                continue
            if h in (0x01, 0x02):  # SOH=128B / STX=1024B 数据块
                blk = 128 if h == 0x01 else 1024
                has_crc = self.ymodem or self.crc
                need = 3 + blk + (2 if has_crc else 1)
                if len(self._rxbuf) < need:
                    return  # 包未收全，等下次 write
                seq = self._rxbuf[1]
                payload = self._rxbuf[3:3 + blk]
                tail = self._rxbuf[3 + blk:need]
                ok = (tail == crc16(payload).to_bytes(2, "big")) if has_crc else (
                    tail == bytes([sum(payload) & 0xFF]))
                self._rxbuf = self._rxbuf[need:]
                if not ok:
                    self._replies += b"\x15"
                    continue
                if self.ymodem and seq == 0:
                    if self.block0 is None:
                        # YMODEM 块 0：文件头（名称\0大小\0…），ACK 后发 C 请求数据
                        parts = payload.split(b"\0")
                        self.block0 = {
                            "name": parts[0].decode("ascii", errors="replace"),
                            "size": int(parts[1]) if len(parts) > 1 and parts[1] else None,
                        }
                        self._replies += b"\x06C"
                    else:
                        self._replies += b"\x06"  # 收尾空块 0：仅 ACK，不计数据
                    continue
                if self.can_on_data and not self._can_sent:
                    self._can_sent = True
                    self._replies += b"\x18"  # CAN：目标中止传输
                    continue
                self.data += payload
                self._replies += b"\x06"
                continue
            self._rxbuf = self._rxbuf[1:]  # 忽略意外字节


class DeadPort:
    """完全无应答的串口（握手超时场景）"""

    def write(self, data):
        return len(data)

    def read(self, n=1):
        return b""

    def close(self):
        pass


def _bin_fw(tmp_path, payload=b"X" * 300):
    """生成临时 bin 固件"""
    fw = tmp_path / "fw.bin"
    fw.write_bytes(payload)
    return fw


# ---- 注册与界面入口 ----

def test_uart_flashers_registered():
    """ymodem/xmodem 烧录器已注册进抽象层（AC-023 可插拔）"""
    names = list_flashers()
    assert "ymodem" in names and "xmodem" in names and "daplink" in names


def test_flasher_combo_lists_uart_protocols(qtbot):
    """批9：串口 Boot 协议在独立的 combo_boot 分区，烧录器下拉不含（避免杂乱）"""
    from aibox.ui.main_window import MainWindow
    win = MainWindow()
    qtbot.addWidget(win)
    boot_items = [win.combo_boot.itemText(i) for i in range(win.combo_boot.count())]
    assert "ymodem" in boot_items and "xmodem" in boot_items
    flasher_items = [win.combo_flasher.itemText(i) for i in range(win.combo_flasher.count())]
    assert "ymodem" not in flasher_items and "xmodem" not in flasher_items
    win.shutdown()


def test_ui_injects_port_into_serial_flasher(qtbot, monkeypatch):
    """UI 选串口烧录器烧录时，注入串口页的端口/波特率（configure）"""
    from aibox.ui.main_window import MainWindow

    class Stub:
        """记录 configure 注入参数的烧录器桩"""

        def __init__(self):
            self.cfg = None

        def configure(self, port=None, baud=None):
            self.cfg = (port, baud)
            return self

        def flash(self, firmware_path, progress=None):
            return True

    stub = Stub()
    monkeypatch.setattr("aibox.flash.get_flasher", lambda name: stub)
    win = MainWindow()
    qtbot.addWidget(win)
    win.combo_flasher.setCurrentText("ymodem")
    win.port_box.setEditText("COM7")
    win._do_flash("fw.bin", None)
    assert stub.cfg[0] == "COM7"
    assert int(stub.cfg[1]) == 115200
    win.shutdown()


# ---- 协议栈 ----

def test_ymodem_roundtrip_with_header_and_progress():
    """YMODEM：块0含文件名/大小，数据完整回环，进度 0→100"""
    fake = FakeBootPort(ymodem=True)
    payload = b"firmware-image" * 100
    progress = []
    ok = YmodemSender(fake).send(payload, filename="fw.bin", progress=progress.append)
    assert ok is True
    assert fake.block0 == {"name": "fw.bin", "size": len(payload)}
    assert bytes(fake.data[:len(payload)]) == payload
    assert progress[0] == 0 and progress[-1] == 100
    assert progress == sorted(progress)


def test_xmodem_crc_roundtrip():
    """XMODEM-CRC（目标发 C）：数据完整回环"""
    fake = FakeBootPort(ymodem=False, crc=True)
    payload = b"A" * 300  # 300B → 3 个 128B 块（末块填充）
    ok = XmodemSender(fake).send(payload)
    assert ok is True
    assert bytes(fake.data[:300]) == payload


def test_xmodem_checksum_roundtrip():
    """XMODEM-Checksum（目标发 NAK）：简单自制 Bootloader 场景"""
    fake = FakeBootPort(ymodem=False, crc=False)
    payload = b"B" * 200
    ok = XmodemSender(fake).send(payload)
    assert ok is True
    assert bytes(fake.data[:200]) == payload


def test_can_cancels_transfer(tmp_path, monkeypatch):
    """目标发 CAN 中止 → flash 返回 False（不抛异常）"""
    fake = FakeBootPort(can_on_data=True)
    monkeypatch.setattr(uart, "_open_port", lambda p, b: fake)
    fl = get_flasher("ymodem").configure(port="COM1")
    ok = fl.flash(str(_bin_fw(tmp_path)))
    assert ok is False


# ---- 烧录器行为 ----

def test_validate_rejects_bad_extension(tmp_path):
    """非法固件扩展名 → ValueError（与 DAPLink 同规则 AC-022）"""
    bad = tmp_path / "fw.txt"
    bad.write_text("x")
    fl = get_flasher("ymodem")
    with pytest.raises(ValueError):
        fl.validate(str(bad))


def test_flash_without_port_raises(tmp_path):
    """未指定串口（未注入端口）→ 明确报错提示 --port/界面选端口"""
    fl = get_flasher("ymodem")
    with pytest.raises(RuntimeError, match="未指定串口"):
        fl.flash(str(_bin_fw(tmp_path)))


def test_flash_handshake_timeout_raises(tmp_path, monkeypatch):
    """目标无应答 → 握手超时报错（含进入 Bootloader 提示）"""
    monkeypatch.setattr(uart, "_open_port", lambda p, b: DeadPort())
    fl = get_flasher("ymodem").configure(port="COM1")
    with pytest.raises(RuntimeError, match="超时"):
        fl.flash(str(_bin_fw(tmp_path)))


def test_flash_ymodem_ok(tmp_path, monkeypatch):
    """串口 YMODEM 烧录成功：进度到 100、端口被关闭、数据回环"""
    fake = FakeBootPort()
    monkeypatch.setattr(uart, "_open_port", lambda p, b: fake)
    progress = []
    fl = get_flasher("ymodem").configure(port="COM9", baud=115200)
    ok = fl.flash(str(_bin_fw(tmp_path)), progress=progress.append)
    assert ok is True
    assert progress[-1] == 100
    assert bytes(fake.data[:300]) == b"X" * 300
    assert fake.closed is True


def test_detect_an3155_reads_chip_id(monkeypatch):
    """AN3155 同步+GetID 成功 → 芯片信息（DEV_ID 对齐 DBGMCU 表）"""
    fake = FakeBootPort(an3155=True)
    monkeypatch.setattr(uart, "_open_port", lambda p, b: fake)
    info = get_flasher("xmodem").configure(port="COM9").detect()
    assert info["chip"] == "STM32F1"       # 0x41 → 0x410
    assert info["probe"] == "COM9"
    assert info["protocol"] == "xmodem"
    assert fake.closed is True


def test_to_contiguous_bin_hex(tmp_path):
    """HEX 单段 → 连续字节流；多段不连续 → 报错提示转 BIN"""
    ok_hex = tmp_path / "ok.hex"
    ok_hex.write_text(":020000040800F2\n:0300000041424337\n:00000001FF\n")
    assert uart._to_contiguous_bin(str(ok_hex)) == b"ABC"

    bad_hex = tmp_path / "bad.hex"
    bad_hex.write_text(
        ":020000040800F2\n"
        ":0300000041424337\n"
        ":031000004445461E\n"
        ":00000001FF\n"
    )
    with pytest.raises(ValueError, match="连续"):
        uart._to_contiguous_bin(str(bad_hex))


@pytest.mark.parametrize('entry', [':0400000508000001EE', ':0400000300000001F8'])
@pytest.mark.parametrize('protocol', ['ymodem', 'xmodem'])
def test_hex_entry_metadata_is_not_sent_or_used_as_data_address(tmp_path, monkeypatch, entry, protocol):
    # Independent Intel HEX records: ELA 0x0800, ABC, entry metadata, DE, EOF.
    source = tmp_path / 'entry.hex'
    source.write_text(':020000040800F2\n:0300000041424337\n' + entry + '\n:02000300444572\n:00000001FF\n', encoding='ascii')
    from aibox.flash.daplink import _parse_hex
    assert _parse_hex(source) == [(0x08000000, b'ABCDE')]
    fake = FakeBootPort(ymodem=protocol == 'ymodem')
    monkeypatch.setattr(uart, '_open_port', lambda *args: fake)
    progress = []
    assert get_flasher(protocol).configure(port='COM9').flash(str(source), progress=progress.append)
    assert bytes(fake.data[:5]) == b'ABCDE'
    if protocol == 'ymodem':
        assert fake.block0['size'] == 5
    assert fake.closed and progress[-1] == 100


@pytest.mark.parametrize('records', [
    ':0400000508000001EF\n:00000001FF\n',  # Wrong entry checksum.
    ':03000005080001EF\n:00000001FF\n',  # Entry must contain four bytes.
    ':00000006FA\n:00000001FF\n',  # Unknown record type remains invalid.
    ':\n:00000001FF\n',  # Truncated record, not IndexError.
    ':0300000041424337\n',  # Missing EOF.
    ':0300000041424337\n:0300000041424337\n:00000001FF\n',  # Overlap.
])
def test_invalid_hex_rejected_before_serial_boot_opens_port(tmp_path, monkeypatch, records):
    source = tmp_path / 'invalid.hex'
    source.write_text(records, encoding='ascii')
    monkeypatch.setattr(uart, '_open_port', lambda *args: pytest.fail('Invalid HEX must not open a port'))
    with pytest.raises(ValueError):
        get_flasher('ymodem').configure(port='COM9').flash(str(source))


# ---- CLI 入口 ----

def test_cli_flash_ymodem_ok(tmp_path, monkeypatch, capsys):
    """CLI flash --flasher ymodem --port：JSON 输出 ok+进度 100，数据回环"""
    fake = FakeBootPort()
    monkeypatch.setattr(uart, "_open_port", lambda p, b: fake)
    fw = _bin_fw(tmp_path, b"Y" * 512)
    code = main(["flash", "--firmware", str(fw), "--flasher", "ymodem", "--port", "COM9"])
    out = capsys.readouterr()
    assert code == 0
    payload = json.loads(out.out)
    assert payload["ok"] is True
    assert payload["progress"][-1] == 100
    assert bytes(fake.data[:512]) == b"Y" * 512


def test_cli_flash_without_port_fails(tmp_path, capsys):
    """CLI 串口烧录未给 --port → stderr 友好提示、退出码非 0"""
    fw = _bin_fw(tmp_path)
    code = main(["flash", "--firmware", str(fw), "--flasher", "ymodem"])
    out = capsys.readouterr()
    assert code == 1
    assert "未指定串口" in out.err
