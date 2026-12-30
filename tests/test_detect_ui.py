"""检测栏 UI 测试 —— T5-3（AC-018/AC-023 UI 侧）"""
from aibox.ui.main_window import MainWindow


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
    """烧录器选择框存在且含 daplink（T5-3，AC-023 用户路径第一步）"""
    win = MainWindow()
    qtbot.addWidget(win)
    combo = win.combo_flasher
    assert "daplink" in [combo.itemText(i) for i in range(combo.count())]


def test_detect_button_shows_chip_info(qtbot, monkeypatch):
    """点检测按钮 → 显示型号/内核/Flash 三类信息（T5-3，AC-018；批9 后台线程，等完成）"""
    win = _make_window(qtbot, monkeypatch,
                       info={"probe": "DAPLink", "chip": "STM32F103C8",
                             "core": "Cortex-M3", "flash_size": 65536})
    win.btn_detect.click()
    qtbot.waitUntil(lambda: win.btn_detect.isEnabled(), timeout=5000)
    txt = win.label_chip_info.text()
    assert "STM32F103C8" in txt
    assert "Cortex-M3" in txt
    assert "65536" in txt or "64KB" in txt


def test_detect_failure_shows_error(qtbot, monkeypatch):
    """检测失败 → 状态栏提示错误且窗口存活（T5-3，AC-021；批9 后台线程，等完成）"""
    win = _make_window(qtbot, monkeypatch,
                       exc=RuntimeError("未发现 DAPLink: 未检测到任何调试探头"))
    win.btn_detect.click()
    qtbot.waitUntil(lambda: win.btn_detect.isEnabled(), timeout=5000)
    assert "未发现" in win.statusBar().currentMessage()
