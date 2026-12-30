"""烧录区 UI 测试 —— T6-2（AC-019/AC-020/AC-022/AC-024 UI 侧）"""
from aibox.ui.main_window import MainWindow


def test_flash_zone_present(qtbot):
    """烧录区存在：固件输入 + 烧录按钮（T6-2，AC-024 UI 入口）"""
    win = MainWindow()
    qtbot.addWidget(win)
    assert win.flash_input is not None
    assert win.btn_flash is not None


def test_flash_success_shows_progress_and_hint(qtbot, monkeypatch):
    """点烧录成功 → 进度 100% + 提示打开串口验证（T6-2，AC-019/AC-020；批9 后台线程）"""
    win = MainWindow()
    qtbot.addWidget(win)

    def fake_flash(fw, progress=None):
        if progress:
            progress(0)
            progress(100)
        return True

    monkeypatch.setattr(win, "_do_flash", lambda fw, prog: fake_flash(fw, prog),
                        raising=False)
    win.flash_input.setText("C:/fake/fw.hex")
    win.btn_flash.click()
    qtbot.waitUntil(lambda: win.btn_flash.isEnabled(), timeout=5000)
    assert "100" in win.statusBar().currentMessage()          # 进度 100%
    assert "打开串口验证" in win.statusBar().currentMessage()  # 闭环提示（AC-020）


def test_flash_failure_status(qtbot, monkeypatch):
    """烧录失败 → 状态栏显示错误、窗口存活（T6-2，AC-021/AC-022 UI 侧；批9 后台线程）"""
    win = MainWindow()
    qtbot.addWidget(win)

    def boom(fw, prog=None):
        raise ValueError("固件超出 Flash 容量")

    monkeypatch.setattr(win, "_do_flash", boom, raising=False)
    win.flash_input.setText("C:/fake/big.bin")
    win.btn_flash.click()
    qtbot.waitUntil(lambda: win.btn_flash.isEnabled(), timeout=5000)
    assert "超出" in win.statusBar().currentMessage() or "容量" in win.statusBar().currentMessage()


def test_flash_empty_input_status(qtbot):
    """固件路径为空 → 不烧录，状态栏提示（T6-2 边界）"""
    win = MainWindow()
    qtbot.addWidget(win)
    win.flash_input.setText("")
    win.btn_flash.click()
    assert "请选择" in win.statusBar().currentMessage() or "固件" in win.statusBar().currentMessage()


def test_both_firmware_pickers_preserve_cancel(qtbot, monkeypatch, tmp_path):
    from aibox.ui.pages import QFileDialog
    win = MainWindow()
    qtbot.addWidget(win)
    selected = str(tmp_path / '含 空格的固件.bin')
    for button, field in ((win.btn_boot_browse, win.boot_fw_input),
                          (win.btn_flash_browse, win.flash_input)):
        monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *a: (selected, ''))
        button.click()
        assert field.text() == selected
        assert not win._flash_busy
        monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *a: ('', ''))
        button.click()
        assert field.text() == selected
    win.close()
