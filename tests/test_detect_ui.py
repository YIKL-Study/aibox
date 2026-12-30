"""检测栏 UI 测试 —— T5-3（AC-018/AC-023 UI 侧）"""
from PySide6.QtWidgets import QLabel

from aibox.core.workspace import MemoryStore
from aibox.ui.main_window import MainWindow
from aibox.ui.tool_catalog import search


def _make_window(qtbot, monkeypatch, info=None, exc=None):
    """构建主窗口并给 detect 打桩（info 成功 / exc 失败）"""
    win = MainWindow()
    qtbot.addWidget(win)

    def fake_detect():
        if exc:
            raise exc
        return info or {}

    monkeypatch.setattr(win, "_detect_chip", fake_detect, raising=False)
    return win


def test_flasher_select_present(qtbot):
    """显示通用名称，已有工程和板卡档案仍使用原烧录后端标识。"""
    win = MainWindow(cfg=MemoryStore({"flash": {"probe_type": "daplink", "boot_protocol": "xmodem"}}))
    qtbot.addWidget(win)
    combo = win.combo_flasher
    assert combo.currentText() == "烧录器" and combo.currentData() == "daplink"
    assert "自动解锁" in win.btn_detect.toolTip()
    assert win._collect_settings()["flash"]["probe_type"] == "daplink"
    assert win.combo_boot.currentText() == "xmodem"
    profile = win.devices_page.board_fields
    profile.load({"flash": {"backend": "daplink"}})
    assert profile.fields["backend"].currentText() == "烧录器"
    assert profile.value()["flash"]["backend"] == "daplink"
    assert any(all(name in label.text() for name in ("DAPLink", "ST-Link", "J-Link", "SEGGER"))
               for label in combo.parentWidget().findChildren(QLabel))
    for keyword in ("烧录器", "DAPLink", "STLink", "ST-Link", "J-Link", "JLink", "CMSIS-DAP"):
        assert "flash" in {route.key for route in search(keyword)}


def test_detect_button_shows_chip_info(qtbot, monkeypatch):
    """点检测按钮 → 显示型号/内核/Flash 三类信息（T5-3，AC-018；批9 后台线程，等完成）"""
    win = _make_window(qtbot, monkeypatch,
                       info={"probe": "ST-Link V2", "chip": "STM32F103C8",
                             "core": "Cortex-M3", "flash_size": 65536})
    win.btn_detect.click()
    qtbot.waitUntil(lambda: win.btn_detect.isEnabled(), timeout=5000)
    txt = win.label_chip_info.text()
    assert "STM32F103C8" in txt
    assert "Cortex-M3" in txt
    assert "65536" in txt or "64KB" in txt
    assert "ST-Link V2" in txt and "ST-Link V2" in win.flash_log.toPlainText()
    assert win.flash_log.toPlainText().startswith("[烧录器]")
    assert win._task_params["choice"] == "daplink"


def test_detect_failure_shows_error(qtbot, monkeypatch):
    """检测失败 → 状态栏提示错误且窗口存活（T5-3，AC-021；批9 后台线程，等完成）"""
    win = _make_window(qtbot, monkeypatch, exc=RuntimeError("未检测到烧录器，请检查 USB 连接。"))
    win.btn_detect.click()
    qtbot.waitUntil(lambda: win.btn_detect.isEnabled(), timeout=5000)
    assert "未检测到烧录器" in win.statusBar().currentMessage()
    assert "[daplink]" not in win.flash_log.toPlainText()
    assert "未检测到烧录器" in win.flash_log.toPlainText()


def test_stlink_target_failure_removes_previous_chip_info(qtbot, monkeypatch):
    from types import SimpleNamespace
    from pyocd.core import exceptions, session
    from pyocd.probe.aggregator import DebugProbeAggregator

    win = MainWindow(cfg=MemoryStore())
    qtbot.addWidget(win)
    win.label_chip_info.setText("STM32F103C8")
    win.label_chip_info.show()
    probe = SimpleNamespace(description="ST-Link V2")
    monkeypatch.setattr(DebugProbeAggregator, "get_all_connected_probes", lambda: [probe])

    def fail_connection(selected, **kwargs):
        assert selected is probe
        raise exceptions.Error("Target not detected. Check connection to target. Potentially reduce debug clock.")

    monkeypatch.setattr(session, "Session", fail_connection)
    win.btn_detect.click()
    qtbot.waitUntil(win.btn_detect.isEnabled, timeout=5000)
    assert win.label_chip_info.isHidden() and not win.label_chip_info.text()
    log = win.flash_log.toPlainText()
    assert "已检测到烧录器（ST-Link V2），但无法连接目标芯片" in log
    assert "未发现" not in log and "daplink" not in log.casefold()
