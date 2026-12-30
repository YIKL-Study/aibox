"""Flasher 抽象层与注册表测试 —— T5-1 验证标准（🔒 骨架，AC-023）"""
import pytest

from aibox.flash.base import Flasher, get_flasher, register_flasher, list_flashers


class FakeFlasher(Flasher):
    """测试用假 Flasher：name 固定为 fake"""

    name = "fake"

    def list_probes(self):
        return ["fake-probe"]

    def detect(self):
        return {"probe": "fake-probe", "chip": "STM32F103C8T6", "flash_size": 65536}

    def validate(self, firmware_path):
        return 4

    def flash(self, firmware_path, progress=None):
        if progress:
            progress(100)
        return True


def test_register_and_get_flasher():
    """注册假 Flasher → get_flasher('fake') 返回该实例（T5-1，AC-023 骨架）"""
    register_flasher(FakeFlasher)
    fl = get_flasher("fake")
    assert isinstance(fl, FakeFlasher)
    assert fl.name == "fake"


def test_get_unknown_flasher_lists_available():
    """未注册名 → 报错并列出可用项（T5-1，AC-023）"""
    with pytest.raises(ValueError) as exc:
        get_flasher("stlink-not-yet")
    msg = str(exc.value)
    assert "stlink-not-yet" in msg
    assert "fake" in msg  # 已注册的列出


def test_list_flashers_contains_registered():
    """list_flashers 含已注册名称（T5-1 UI 烧录器选择框数据源）"""
    names = list_flashers()
    assert "fake" in names


def test_flasher_detect_and_flash_protocol():
    """抽象层协议：detect 返回芯片信息 dict，flash 接受进度回调（T5-1/AC-018/019 协议约定）"""
    fl = FakeFlasher()
    info = fl.detect()
    assert info["chip"] == "STM32F103C8T6"
    assert info["flash_size"] == 65536
    seen = []
    assert fl.flash("fw.bin", progress=seen.append) is True
    assert seen == [100]


def test_abstract_methods_enforced():
    """子类未实现四方法 → 实例化即 TypeError（T5-1 抽象契约）"""

    class Broken(Flasher):
        name = "broken"

    with pytest.raises(TypeError):
        Broken()


def test_flasher_protocol_four_methods():
    """协议四方法齐全：list_probes/detect/validate/flash（T5-1 规划契约）"""
    fl = FakeFlasher()
    assert fl.list_probes() == ["fake-probe"]
    assert fl.validate("fw.bin") == 4
    assert fl.detect()["chip"] == "STM32F103C8T6"
    assert fl.flash("fw.bin") is True
