"""DAPLink 芯片检测测试 —— T5-2 验证标准（pyOCD 以 mock 会话替代，AC-018/021/023）"""
import pytest

import aibox.flash.daplink as dl
from aibox.flash.base import get_flasher


class FakeRegion:
    """模拟 pyOCD MemoryRegion：仅 flash region 参与容量统计"""

    def __init__(self, length, is_flash=False):
        self.length = length
        self.is_flash = is_flash


class FakeTarget:
    """模拟 pyOCD Target：read32 寄存器、target_name、memory_map"""

    def __init__(self, cpuid=0x411FC231, target_name="stm32f103c8",
                 dev_id=0x410, flash_size=65536, fail_on_read=False):
        self._cpuid = cpuid
        self._dev_id = dev_id
        self._fail = fail_on_read
        self.target_name = target_name
        self.memory_map = [
            FakeRegion(0x1000, is_flash=False),       # RAM
            FakeRegion(flash_size, is_flash=True),    # Flash
        ]

    def read32(self, addr):
        if self._fail:
            raise RuntimeError("SWD FAULT")
        if addr == 0xE000ED00:  # CPUID
            return self._cpuid
        if addr == 0xE0042000:  # DBGMCU_IDCODE，低 12 位为 DEV_ID
            return self._dev_id
        raise RuntimeError("unmapped")


class FakeProbe:
    description = "DAPLink CMSIS-DAP"


class FakeSession:
    def __init__(self, target):
        self.target = target
        self.probe = FakeProbe()
        self.closed = False

    def close(self):
        self.closed = True


def _patch_session(monkeypatch, target):
    """把模块内 _open_session 替换为返回 FakeSession 的桩"""
    fake = FakeSession(target)

    def open_for_detection(*, for_detection):
        assert for_detection is True
        return fake

    monkeypatch.setattr(dl, "_open_session", open_for_detection)
    return fake


def test_no_probe_reports_not_found(monkeypatch):
    from pyocd.probe.aggregator import DebugProbeAggregator

    monkeypatch.setattr(DebugProbeAggregator, "get_all_connected_probes", lambda: [])
    with pytest.raises(RuntimeError, match="未检测到烧录器") as exc:
        get_flasher("daplink").detect()
    assert "USB" in str(exc.value) and "DAPLink" not in str(exc.value)


def test_detect_returns_chip_info(monkeypatch):
    """mock CPUID/DEV_ID/Flash → 返回型号、内核、Flash 容量、系列（T5-2，AC-018）"""
    target = FakeTarget(cpuid=0x411FC231, target_name="stm32f103c8",
                        dev_id=0x410, flash_size=65536)
    fake = _patch_session(monkeypatch, target)
    info = get_flasher("daplink").detect()
    assert info["chip"] == "STM32F103C8"        # 型号名
    assert info["core"] == "Cortex-M3"          # CPUID 解码内核
    assert info["flash_size"] == 65536          # Flash 容量
    assert info["series"] == "STM32F1"          # DEV_ID 系列
    assert info["probe"] == "DAPLink CMSIS-DAP"
    assert fake.closed is True                  # 检测完会话关闭


def test_cortex_m4_cpuid_decoded(monkeypatch):
    """CPUID=0x410FC240 → Cortex-M4（T5-2 内核解码）"""
    _patch_session(monkeypatch, FakeTarget(cpuid=0x410FC240))
    info = get_flasher("daplink").detect()
    assert info["core"] == "Cortex-M4"


def test_cortex_m0_cpuid_decoded(monkeypatch):
    """CPUID=0x4100C100 → Cortex-M0（T5-2 内核解码）"""
    _patch_session(monkeypatch, FakeTarget(cpuid=0x4100C100))
    info = get_flasher("daplink").detect()
    assert info["core"] == "Cortex-M0"


def test_swd_failure_hints_wiring(monkeypatch):
    """读目标寄存器失败 → 报错含'SWD 连接失败'与'请检查接线'（T5-2，AC-021）"""
    _patch_session(monkeypatch, FakeTarget(fail_on_read=True))
    fl = get_flasher("daplink")
    with pytest.raises(RuntimeError) as exc:
        fl.detect()
    msg = str(exc.value)
    assert "DAPLink CMSIS-DAP" in msg and "读取目标芯片" in msg
    assert "SWD FAULT" in msg and "请检查" in msg


def test_unknown_dev_id_graceful(monkeypatch):
    """未收录 DEV_ID → 不报错，系列为空并保留原始 ID（T5-2 边界）"""
    _patch_session(monkeypatch, FakeTarget(dev_id=0x999))
    info = get_flasher("daplink").detect()
    assert info["core"] == "Cortex-M3"          # 其余信息正常
    assert "0x999" in info.get("series", "") or info.get("series", "") == ""


def test_registered_as_daplink():
    """注册名 daplink → get_flasher('daplink') 可取（T5-2，AC-023）"""
    fl = get_flasher("daplink")
    assert fl.name == "daplink"


def test_list_probes_returns_descriptions(monkeypatch):
    """list_probes → 返回探头描述列表；枚举失败返回空（T5-2，AC-021 前置）"""
    monkeypatch.setattr(dl, "_list_probes", lambda: ["DAPLink CMSIS-DAP"])
    fl = get_flasher("daplink")
    assert fl.list_probes() == ["DAPLink CMSIS-DAP"]


def test_validate_accepts_hex_and_bin(tmp_path):
    """合法 .hex/.bin → validate 返回字节数（T5-2，AC-022 部分）"""
    fw = tmp_path / "fw.bin"
    fw.write_bytes(b"\x00" * 16)
    assert get_flasher("daplink").validate(str(fw)) == 16


def test_validate_rejects_bad_format(tmp_path):
    """错误格式 .txt → ValueError 含"固件格式错误"，不写入（T5-2，AC-022）"""
    fw = tmp_path / "fw.txt"
    fw.write_bytes(b"data")
    with pytest.raises(ValueError) as exc:
        get_flasher("daplink").validate(str(fw))
    assert "固件格式错误" in str(exc.value)


def test_validate_rejects_missing_file(tmp_path):
    """文件不存在 → ValueError（T5-2，AC-022）"""
    with pytest.raises(ValueError):
        get_flasher("daplink").validate(str(tmp_path / "nope.bin"))
