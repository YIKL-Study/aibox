"""DAPLink 烧录测试 —— T6-1 验证标准（mock pyOCD 会话，AC-019/AC-022）

mock 对齐 pyOCD 公共 API：target.flash_erase / target.flash_program / memory_map
"""
import pytest

import aibox.flash.daplink as dl
from aibox.flash.base import get_flasher


class FakeRegion:
    is_flash = True

    def __init__(self, length):
        self.length = length


class FakeTarget:
    """模拟 pyOCD Target：flash_erase/flash_program + memory_map"""

    def __init__(self, flash_size=65536, fail_erase=False):
        self.memory_map = [FakeRegion(flash_size)]
        self._fail_erase = fail_erase
        self.erased = []      # (addr, length) 记录
        self.written = 0      # program 写入字节量

    def flash_erase(self, addr, length):
        """模拟擦除：fail_erase 时抛硬件异常"""
        if self._fail_erase:
            raise RuntimeError("erase timeout")
        self.erased.append((addr, length))

    def flash_program(self, addr, data):
        """模拟编程：记录写入字节"""
        self.written += len(data)


class FakeSession:
    def __init__(self, flash_size=65536, fail_erase=False):
        self.target = FakeTarget(flash_size, fail_erase)
        self.closed = False

    def close(self):
        self.closed = True


def _patch_open(monkeypatch, flash_size=65536, fail_erase=False):
    fake = FakeSession(flash_size, fail_erase)
    monkeypatch.setattr(dl, "_open_session", lambda: fake)
    return fake


def test_flash_writes_bin_and_reports_progress(monkeypatch, tmp_path):
    """烧 .bin：擦写调用、进度 0→100、返回 True、会话关闭（T6-1，AC-019）"""
    fw = tmp_path / "fw.bin"
    fw.write_bytes(b"\xAA" * 100)
    fake = _patch_open(monkeypatch, flash_size=65536)

    seen = []
    ok = get_flasher("daplink").flash(str(fw), progress=seen.append)
    assert ok is True
    assert fake.target.written == 100              # 字节写入量一致
    assert fake.target.erased                      # 擦除被调用
    assert seen[0] == 0 and seen[-1] == 100        # 进度 0→100（AC-019）
    assert fake.closed is True                     # 会话用完关闭


def test_flash_writes_hex_segments(monkeypatch, tmp_path):
    """烧 .hex：解析段地址正确写入、进度 0→100（T6-1，AC-019 合法 hex）"""
    fw = tmp_path / "fw.hex"
    # Intel HEX: 扩展线性地址 0x0800 + 4 字节数据 + EOF（校验和已算好）
    fw.write_text(":020000040800F2\n:0400000001020304F2\n:00000001FF\n")
    fake = _patch_open(monkeypatch, flash_size=65536)

    seen = []
    ok = get_flasher("daplink").flash(str(fw), progress=seen.append)
    assert ok is True
    assert fake.target.written == 4                 # 4 字节数据段
    assert fake.target.erased[0] == (0x08000000, 4)  # 地址按扩展记录修正
    assert seen[0] == 0 and seen[-1] == 100


@pytest.mark.parametrize('entry', [':0400000508000001EE', ':0400000300000001F8'])
def test_probe_flash_accepts_hex_start_address_metadata(monkeypatch, tmp_path, entry):
    fw = tmp_path / 'entry.hex'
    fw.write_text(':020000040800F2\n:0400000001020304F2\n' + entry + '\n:00000001FF\n', encoding='ascii')
    fake = _patch_open(monkeypatch)
    assert get_flasher('daplink').flash(str(fw))
    assert fake.target.written == 4
    assert fake.target.erased == [(0x08000000, 4)]
    assert fake.closed


def test_flash_rejects_oversize_bin(monkeypatch, tmp_path):
    """固件超 Flash 容量 → ValueError 拒绝且零写入（T6-1，AC-022）"""
    fw = tmp_path / "big.bin"
    fw.write_bytes(b"\x00" * 200)
    fake = _patch_open(monkeypatch, flash_size=100)  # 容量 100 < 200

    with pytest.raises(ValueError) as exc:
        get_flasher("daplink").flash(str(fw))
    msg = str(exc.value)
    assert "超出" in msg or "容量" in msg
    assert fake.target.written == 0                 # 拒绝前不写任何字节（AC-022）
    assert fake.closed is True


def test_flash_rejects_bad_format(monkeypatch, tmp_path):
    """错误格式 .txt → ValueError，不建立烧录会话写入（T6-1，AC-022）"""
    fw = tmp_path / "fw.txt"
    fw.write_bytes(b"data")
    fake = _patch_open(monkeypatch)

    with pytest.raises(ValueError) as exc:
        get_flasher("daplink").flash(str(fw))
    assert "固件格式错误" in str(exc.value)
    assert fake.target.written == 0


def test_flash_erase_failure_returns_false(monkeypatch, tmp_path):
    """烧录中擦除失败 → 返回 False（不抛未捕获异常），会话仍关闭（T6-1 错误边界）"""
    fw = tmp_path / "fw.bin"
    fw.write_bytes(b"\x01" * 16)
    fake = _patch_open(monkeypatch, fail_erase=True)

    ok = get_flasher("daplink").flash(str(fw), progress=lambda p: None)
    assert ok is False
    assert fake.target.written == 0
    assert fake.closed is True


def test_flash_without_probe_friendly_error(monkeypatch, tmp_path):
    """无探头 → RuntimeError 含'未发现 DAPLink'（T6-1，AC-021 烧录场景）"""
    fw = tmp_path / "fw.bin"
    fw.write_bytes(b"\x00" * 4)
    monkeypatch.setattr(
        dl, "_open_session",
        lambda: (_ for _ in ()).throw(RuntimeError("未检测到任何调试探头")),
    )
    with pytest.raises(RuntimeError) as exc:
        get_flasher("daplink").flash(str(fw))
    assert "未发现 DAPLink" in str(exc.value)
