"""枚举系统串口测试 —— 刷新串口功能（core 层）"""
import aibox.core.ports as ports_mod
from aibox.core.ports import list_ports


def _no_registry(monkeypatch):
    """屏蔽注册表来源（单测只验证 SetupAPI 通路）"""
    monkeypatch.setattr(ports_mod, "_serialcomm_ports", lambda: [])


def test_list_ports_returns_list(monkeypatch):
    """list_ports → 返回字符串列表（无串口时为空列表，不抛异常）"""
    import serial.tools.list_ports as lp

    monkeypatch.setattr(lp, "comports", lambda: [])
    _no_registry(monkeypatch)
    assert list_ports() == []


def test_list_ports_maps_device_and_description(monkeypatch):
    """comports 结果 → 映射为 'COMx' 设备名列表（刷新按钮数据源）"""
    import serial.tools.list_ports as lp

    class P:
        device = "COM7"
        description = "USB-SERIAL CH340 (COM7)"

    monkeypatch.setattr(lp, "comports", lambda: [P()])
    _no_registry(monkeypatch)
    assert list_ports() == ["COM7"]


def test_list_ports_deduplicates(monkeypatch):
    """重复设备名 → 去重（部分驱动会返回重复项）"""
    import serial.tools.list_ports as lp

    class P:
        device = "COM3"

    monkeypatch.setattr(lp, "comports", lambda: [P(), P()])
    _no_registry(monkeypatch)
    assert list_ports() == ["COM3"]


def test_registry_fills_missing_virtual_ports(monkeypatch):
    """批24：VSPD 等虚拟串口 SetupAPI 漏报 → 注册表 SERIALCOMM 兜底合并"""
    import serial.tools.list_ports as lp

    class P:
        device = "COM8"

    monkeypatch.setattr(lp, "comports", lambda: [P()])
    monkeypatch.setattr(ports_mod, "_serialcomm_ports",
                        lambda: ["COM43", "COM8", "COM9"])  # COM8 重复应去重
    assert list_ports() == ["COM8", "COM9", "COM43"]


def test_natural_sort_com10_after_com2(monkeypatch):
    """批24：自然排序——COM2 < COM10（字典序会错排）"""
    import serial.tools.list_ports as lp

    class P:
        def __init__(self, d):
            self.device = d

    monkeypatch.setattr(lp, "comports", lambda: [P("COM10"), P("COM2")])
    _no_registry(monkeypatch)
    assert list_ports() == ["COM2", "COM10"]


def test_setupapi_failure_still_has_registry(monkeypatch):
    """批24：SetupAPI 抛异常 → 注册表来源仍可用（刷新不空转）"""
    import serial.tools.list_ports as lp

    def boom():
        raise OSError("setupapi broken")

    monkeypatch.setattr(lp, "comports", boom)
    monkeypatch.setattr(ports_mod, "_serialcomm_ports", lambda: ["COM5"])
    assert list_ports() == ["COM5"]


def test_list_ports_keeps_current_text_when_empty(qtbot):
    """刷新后无串口 → 端口下拉保留当前可编辑文本，不清空（UI 边界）"""
    from aibox.ui.main_window import MainWindow

    win = MainWindow()
    qtbot.addWidget(win)
    win.port_box.setCurrentText("COM99")
    win.handle_refresh_ports()  # 空枚举也应保留用户输入
    assert win.port_box.currentText() == "COM99"
