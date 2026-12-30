"""批9 修复与完善测试：串口Boot烧录复用当前串口、后台线程烧录、
时间戳/行号即时回刷、清空同步UI、告警计数清零、历史持久化、RX/TX计数、暂停滚动"""
import time

import pytest

from aibox.core.alert import AlertEngine
from aibox.core.config import ConfigStore
from aibox.core.log_writer import LogWriter
from aibox.ui.main_window import MainWindow
from tests.test_serial_boot import FakeBootPort, _bin_fw
from tests.test_main_window import FastFakeSerial


def _build(qtbot, tmp_path, cfg_path=None, alert=None):
    """构造注入 fake 串口/写入器/配置的主窗口（串口保持打开状态用 fake 本体）"""
    fake = FastFakeSerial()
    writer = LogWriter(tmp_path)
    cfg = ConfigStore(cfg_path or (tmp_path / "config.json"))
    win = MainWindow(
        open_port_fn=lambda p, b, **kw: fake,
        writer=writer,
        alert=alert,
        cfg=cfg,
    )
    qtbot.addWidget(win)
    win.show()
    return win, fake, writer, cfg


# ---- #2 CLI detect 补串口参数 ----

def test_cli_detect_ymodem_with_port(tmp_path, monkeypatch, capsys):
    """CLI detect --flasher ymodem --port：串口烧录器检测路径可执行（JSON 输出）"""
    from aibox.cli.__main__ import main
    from aibox.flash import uart

    fake = FakeBootPort(an3155=True)
    monkeypatch.setattr(uart, "_open_port", lambda p, b, timeout=1.0: fake)
    code = main(["detect", "--flasher", "ymodem", "--port", "COM9"])
    out = capsys.readouterr()
    assert code == 0, out.err
    import json
    info = json.loads(out.out)
    assert info["chip"] == "STM32F1"


def test_cli_detect_ymodem_without_port(tmp_path, capsys):
    """CLI detect 串口烧录器未给 --port → stderr 提示、非 0 退出码"""
    from aibox.cli.__main__ import main

    code = main(["detect", "--flasher", "ymodem"])
    out = capsys.readouterr()
    assert code == 1
    assert "未指定串口" in out.err


# ---- #4 时间戳/行号勾选即时回刷 ----

def test_toggle_timestamp_rebuilds_existing_lines(qtbot, tmp_path):
    """已有日志后勾选时间戳 → 旧行立即带上时间戳前缀（无需等待新数据）"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win._on_data(b"hello\n")
    win._flush_to_view()
    assert not win.log_view.toPlainText().startswith("[")
    win.chk_timestamp.setChecked(True)
    first = win.log_view.toPlainText().splitlines()[0]
    assert first.startswith("[") and "hello" in first
    win.shutdown()
    writer.close()


def test_toggle_lineno_rebuilds_existing_lines(qtbot, tmp_path):
    """已有日志后勾选行号 → 旧行立即带上递增行号"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win._on_data(b"a\nb\n")
    win._flush_to_view()
    win.chk_lineno.setChecked(True)
    lines = [l for l in win.log_view.toPlainText().splitlines() if l]
    assert lines[0].startswith("1.") and lines[1].startswith("2.")
    win.shutdown()
    writer.close()


# ---- #5 手动清空后 UI 日志一并清空 ----

def test_clean_now_clears_ui_and_events(qtbot, tmp_path, monkeypatch):
    """确认清空 → 显示区清空、事件流清空、磁盘文件删除"""
    from PySide6.QtWidgets import QMessageBox

    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: QMessageBox.Yes))
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.handle_open()
    win._on_data(b"data\n")
    win._flush_to_view()
    assert "data" in win.log_view.toPlainText()
    win.handle_close()
    qtbot.waitUntil(lambda: win._serial_closing is None)
    win.handle_clean_now()
    assert win.log_view.toPlainText().strip() == ""  # UI 同步清空
    assert len(win._events) == 0                     # 事件流同步清空
    win.shutdown()
    writer.close()


# ---- #1 串口Boot烧录复用当前打开的串口（不再二次打开）----

def test_flash_ymodem_reuses_open_port(qtbot, tmp_path, monkeypatch):
    """串口页已打开 → ymodem 烧录直接复用该端口对象，不二次 open（不报占用）"""
    from aibox.flash import uart

    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.handle_open()  # 串口已打开
    opened = []

    def _open(port, baud, timeout=1.0):
        opened.append(port)
        raise AssertionError("复用已打开串口时不应再次 open")

    monkeypatch.setattr(uart, "_open_port", _open)
    monkeypatch.setattr(uart, "_to_contiguous_bin", lambda p: b"X" * 300)

    captured = []

    class _ProbeSender:
        """桩：捕获烧录协议拿到的端口对象是否为当前打开的 fake"""

        def __init__(self, port):
            captured.append(port)

        def send(self, data, filename="fw.bin", progress=None):
            return True

    monkeypatch.setattr(uart, "YmodemSender", _ProbeSender)

    win.combo_boot.setCurrentText("ymodem")
    win.boot_fw_input.setText(str(_bin_fw(tmp_path)))
    win.btn_boot_flash.click()
    # 批9 烧录已后台线程化：等待工作线程完成后再断言
    qtbot.waitUntil(lambda: bool(captured) or not win.btn_boot_flash.isEnabled(),
                    timeout=5000)
    qtbot.waitUntil(lambda: win.btn_boot_flash.isEnabled(), timeout=5000)
    assert captured and captured[0] is fake, "必须复用当前打开的串口对象"
    assert opened == [], "复用期间不应二次打开端口"
    win.shutdown()
    writer.close()


def test_flash_guard_when_port_closed(qtbot, tmp_path):
    """串口关闭状态下选 ymodem 烧录 → 明确提示先打开串口，不打开端口不炸"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.combo_boot.setCurrentText("ymodem")
    win.boot_fw_input.setText(str(_bin_fw(tmp_path)))
    win.btn_boot_flash.click()
    assert "打开串口" in win.statusBar().currentMessage()
    assert win.btn_boot_flash.isEnabled() is True
    win.shutdown()
    writer.close()


def test_uart_flasher_accepts_port_object():
    """UartFlasher.configure 支持注入已打开端口对象（use_current_port）"""
    from aibox.flash.uart import YmodemFlasher

    obj = object()
    fl = YmodemFlasher().configure(port="COM1", use_current_port=obj)
    assert fl.current_port is obj


# ---- #3 烧录/检测后台线程 + 互斥 ----

def test_detect_runs_in_background_and_releases(qtbot, tmp_path):
    """检测在线程中执行：点击后按钮禁用，完成后恢复（主线程不被阻塞）"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)

    def slow_detect():
        time.sleep(0.2)
        return {"probe": "DAPLink", "chip": "STM32F103C8",
                "core": "Cortex-M3", "flash_size": 65536}

    win._detect_chip = slow_detect
    win.btn_detect.click()
    assert not win.btn_detect.isEnabled()  # 任务期间互斥
    qtbot.waitUntil(lambda: win.btn_detect.isEnabled(), timeout=5000)
    assert "STM32F103C8" in win.label_chip_info.text()
    win.shutdown()
    writer.close()


def test_flash_runs_in_background_and_releases(qtbot, tmp_path):
    """烧录在线程中执行：进度经信号回主线程，完成后按钮恢复"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)

    def slow_flash(fw, progress=None):
        for p in (0, 50, 100):
            if progress:
                progress(p)
            time.sleep(0.05)
        return True

    win._do_flash = slow_flash
    win.flash_input.setText(str(_bin_fw(tmp_path)))
    win.btn_flash.click()
    assert not win.btn_flash.isEnabled()  # 烧录期间互斥
    qtbot.waitUntil(lambda: win.btn_flash.isEnabled(), timeout=5000)
    assert "100" in win.statusBar().currentMessage()
    win.shutdown()
    writer.close()


def test_flash_busy_blocks_serial_page_controls(qtbot, tmp_path):
    """串口Boot烧录任务运行期间：打开按钮与烧录器选择禁用（互斥）"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.handle_open()

    def slow_flash(fw, progress=None):
        time.sleep(0.2)
        return True

    win._do_flash = slow_flash
    win.combo_boot.setCurrentText("ymodem")
    win.boot_fw_input.setText(str(_bin_fw(tmp_path)))
    win.btn_boot_flash.click()
    assert not win.open_btn.isEnabled() and not win.combo_boot.isEnabled()
    qtbot.waitUntil(lambda: win.btn_boot_flash.isEnabled(), timeout=5000)
    assert win.open_btn.isEnabled() and win.combo_boot.isEnabled()
    win.shutdown()
    writer.close()


# ---- 告警计数清零 ----

def test_reset_alert_count(qtbot, tmp_path):
    """命中后点清零 → 计数归零，界面同步"""
    alert = AlertEngine(rules=["Error"])
    win, fake, writer, cfg = _build(qtbot, tmp_path, alert=alert)
    alert.match_color("Error occurred")
    win._update_alert_count()
    assert "1" in win.alert_label.text()
    win.handle_reset_alert_count()
    assert alert.count == 0
    assert "告警: 0" in win.alert_label.text()
    win.shutdown()
    writer.close()


# ---- 批11：清零按钮 → 清屏（用户反馈：期望清的是屏幕）----

def test_clear_view_button_clears_display_keeps_files(qtbot, tmp_path):
    """点清屏 → 显示区与事件流清空；磁盘日志文件保留（硬约束：显示可清，文件不可少）"""
    from datetime import datetime

    win, fake, writer, cfg = _build(qtbot, tmp_path)

    log_file = tmp_path / ("serial_%s.log" % datetime.now().strftime("%Y%m%d"))
    log_file.write_text("hello\n", encoding="utf-8")
    win.handle_open()
    win._on_data(b"hello\n")
    win._flush_to_view()
    assert "hello" in win.log_view.toPlainText()
    assert win.btn_clear_view.text() == "清屏"
    win.btn_clear_view.click()
    assert win.log_view.toPlainText().strip() == ""   # 屏幕清空
    assert len(win._events) == 0                      # 事件流清空（重建不复活）
    assert "hello" in log_file.read_text(encoding="utf-8")  # 文件原样保留
    win.shutdown()
    writer.close()


def test_clear_view_survives_rebuild(qtbot, tmp_path):
    """清屏后切显示模式/过滤触发重建 → 旧内容不复活（事件流已清）"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.handle_open()
    win._on_data(b"old-data\n")
    win._flush_to_view()
    win.btn_clear_view.click()
    win.set_display_mode("hex")   # 触发按事件流重建
    win._set_serial_filters(["old-data", "other"], [])
    assert win.log_view.toPlainText() == ""
    win.shutdown()
    writer.close()


def test_clear_view_resets_alert_count(qtbot, tmp_path):
    """清屏顺带告警计数归零（计数描述的是本轮显示内容）"""
    alert = AlertEngine(rules=["Error"])
    win, fake, writer, cfg = _build(qtbot, tmp_path, alert=alert)
    alert.match_color("Error occurred")
    win._update_alert_count()
    assert "1" in win.alert_label.text()
    win.btn_clear_view.click()
    assert alert.count == 0
    assert "告警: 0" in win.alert_label.text()
    win.shutdown()
    writer.close()


def test_clear_view_resets_rx_tx_counters(qtbot, tmp_path):
    """清屏同时 RX/TX 字节计数归零（用户反馈：光清屏不清数值说不通）"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.handle_open()
    win._on_data(b"12345")          # RX 累计 5 字节
    win._flush_to_view()
    win._tx_bytes = 8               # 模拟 TX 累计 8 字节
    win._update_stats()
    assert "RX: 5" in win.stats_label.text()
    assert "TX: 8" in win.stats_label.text()
    win.btn_clear_view.click()
    assert win._rx_bytes == 0 and win._tx_bytes == 0
    assert win.stats_label.text() == "RX: 0  TX: 0"  # 计数栏同步归零
    win.shutdown()
    writer.close()


# ---- 批11：自定义波特率 ----

def test_baud_box_editable_custom_baud(qtbot, tmp_path):
    """波特率可自定义：下拉可编辑，输入任意数值以该值打开串口"""
    opened = {}

    def open_fn(port, baud, **kw):
        opened["baud"] = baud
        return FastFakeSerial()

    writer = LogWriter(tmp_path)
    win = MainWindow(open_port_fn=open_fn, writer=writer)
    qtbot.addWidget(win)
    assert win.baud_box.isEditable(), "波特率下拉应可编辑（自定义）"
    win.baud_box.setEditText("250000")   # 非预设值
    win.handle_open()
    assert opened["baud"] == 250000, "自定义波特率应透传给串口打开接口"
    win.shutdown()
    writer.close()


def test_baud_invalid_input_shows_error_no_crash(qtbot, tmp_path):
    """非数字波特率 → 状态栏友好提示，不抛异常，串口保持关闭"""
    opened = {}

    def open_fn(port, baud, **kw):
        opened["used"] = True
        return FastFakeSerial()

    writer = LogWriter(tmp_path)
    win = MainWindow(open_port_fn=open_fn, writer=writer)
    qtbot.addWidget(win)
    win.baud_box.setEditText("abc")
    win.handle_open()   # 不应抛 ValueError
    assert not opened, "非法波特率不应触发端口打开"
    assert win._reader is None
    assert "波特率" in win.statusBar().currentMessage()
    win.shutdown()
    writer.close()


def test_baud_box_wide_enough_for_long_value(qtbot):
    """波特率框宽度足够：921600/2000000 等长数值不被截断（用户反馈框太小）"""
    win = MainWindow()
    qtbot.addWidget(win)
    win.baud_box.setCurrentText("2000000")
    assert win.baud_box.currentText() == "2000000"
    assert win.baud_box.minimumWidth() >= 100, "框最小宽度应保证长波特率可读"
    win.shutdown()


# ---- 批11：数据位精简 + 下拉箭头标志 ----

def test_databits_options_standard_two(qtbot):
    """数据位精简为正儿八经的两种：8 / 7（用户反馈无需 6/5 等冷门选项）"""
    win = MainWindow()
    qtbot.addWidget(win)
    bits = [win.databits_box.itemText(i) for i in range(win.databits_box.count())]
    assert bits == ["8", "7"]
    win.shutdown()


def test_opening_another_window_keeps_the_application_theme(qtbot, qapp, monkeypatch):
    """Opening a second workbench must not repolish existing Qt controls."""
    first = MainWindow()
    qtbot.addWidget(first)
    calls = []
    monkeypatch.setattr(qapp, 'setStyle', lambda *_: calls.append('style'))
    monkeypatch.setattr(qapp, 'setPalette', lambda *_: calls.append('palette'))
    second = MainWindow()
    qtbot.addWidget(second)
    assert second.styleSheet()
    assert not calls


def test_combobox_has_down_arrow_indicator(qtbot):
    """The combo shows a readable indicator in its native arrow area."""
    from PySide6.QtWidgets import QStyle, QStyleOptionComboBox

    win = MainWindow()
    qtbot.addWidget(win)
    win.toolbox.open_tool('serial')
    win.show()
    combo = win.display_mode_box
    qtbot.waitUntil(combo.isVisible)
    option = QStyleOptionComboBox()
    option.initFrom(combo)
    arrow = combo.style().subControlRect(QStyle.CC_ComboBox, option, QStyle.SC_ComboBoxArrow, combo)
    assert not arrow.isEmpty()

    image = combo.grab().toImage()
    scale = image.devicePixelRatio()
    crop = arrow.adjusted(2, 4, -2, -4)
    lightness = [
        image.pixelColor(int(x * scale), int(y * scale)).lightness()
        for x in range(crop.left(), crop.right() + 1)
        for y in range(crop.top(), crop.bottom() + 1)
    ]
    assert max(lightness) - min(lightness) >= 45


# ---- 批11：SpinBox 上/下按钮光标修复 ----

def test_spin_edit_field_does_not_cover_buttons(qtbot):
    """SpinBox 内嵌文本框右缘不得越过上按钮左缘（QSS 下重叠会盖住按钮 → 打字光标+点击失效）"""
    from PySide6.QtWidgets import QStyle, QStyleOptionSpinBox, QLineEdit

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    for spin in (win.spin_font, win.spin_interval):
        opt = QStyleOptionSpinBox()
        opt.initFrom(spin)
        up = spin.style().subControlRect(QStyle.CC_SpinBox, opt, QStyle.SC_SpinBoxUp, spin)
        edit = spin.findChild(QLineEdit)
        assert edit is not None
        # 修复经事件循环异步生效（singleShot）
        qtbot.waitUntil(
            lambda: edit.geometry().right() < up.left(),
            timeout=2000,
        )
    win.shutdown()


def test_spinbox_up_button_cursor_is_arrow(qtbot):
    """字号等 QSpinBox：悬停上/下按钮显示选择箭头光标，文本区保持输入光标（用户反馈按钮上是打字光标）"""
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication, QStyle, QStyleOptionSpinBox

    # 生产环境 run() 钉住 windowsvista 样式；测试绕过 run()，Qt 6.9+ 默认 windows11
    # 样式的按钮矩形几乎覆盖整个输入框，光标分区逻辑依赖经典布局，此处与生产对齐
    QApplication.setStyle("windowsvista")

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()   # 光标语义以可见窗口为准（真实使用场景）
    spin = win.spin_font

    opt = QStyleOptionSpinBox()
    opt.initFrom(spin)
    up = spin.style().subControlRect(QStyle.CC_SpinBox, opt, QStyle.SC_SpinBoxUp, spin)

    # 模拟鼠标移到上按钮中心
    c = up.center()
    ev = QMouseEvent(QEvent.Type.MouseMove, QPointF(c), QPointF(spin.mapToGlobal(c)),
                     Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
                     Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(spin, ev)
    assert spin.cursor().shape() == Qt.CursorShape.ArrowCursor, "上按钮区域应为选择箭头光标"

    # 模拟鼠标移到文本区：取 EditField 子控件中心（windowsvista 按钮在右、windows11 在左，按子控件定位与样式无关）
    ef = spin.style().subControlRect(QStyle.CC_SpinBox, opt, QStyle.SC_SpinBoxEditField, spin)
    t = ef.center()
    ev2 = QMouseEvent(QEvent.Type.MouseMove, QPointF(t), QPointF(spin.mapToGlobal(t)),
                      Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
                      Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(spin, ev2)
    assert spin.cursor().shape() == Qt.CursorShape.IBeamCursor, "文本区应保持输入光标"
    win.shutdown()


def test_invalid_baud_does_not_block_config_save(qtbot, tmp_path):
    """非法波特率输入下关闭窗口 → 配置保存不崩溃（回退默认值）"""
    from aibox.core.config import ConfigStore

    cfg_path = tmp_path / "config.json"
    win = MainWindow(cfg=ConfigStore(cfg_path))
    qtbot.addWidget(win)
    win.baud_box.setEditText("abc")
    win.close()   # closeEvent → _collect_settings，不得抛异常
    assert cfg_path.exists(), "非法波特率也应完成配置保存"
    win.shutdown()


# ---- 发送历史持久化 ----

def test_send_history_persisted_and_restored(qtbot, tmp_path):
    """发送过的指令写入 config.json，新窗口恢复历史"""
    cfg_path = tmp_path / "config.json"
    win1, fake1, writer1, cfg1 = _build(qtbot, tmp_path, cfg_path=cfg_path)
    win1._sender = type("S", (), {"send_text": lambda self, t, log=None: len(t)})()
    win1.send_input.setPlainText("AT+GMR")
    win1.handle_send()
    qtbot.waitUntil(lambda: win1._tx_pending == 0)
    win1.close()
    writer1.close()
    assert "AT+GMR" in cfg1.load().get("send_history", [])

    win2, fake2, writer2, cfg2 = _build(qtbot, tmp_path, cfg_path=cfg_path)
    items = [win2.history_box.itemText(i) for i in range(win2.history_box.count())]
    assert "AT+GMR" in items
    win2.shutdown()
    writer2.close()


# ---- RX/TX 字节计数 ----

def test_rx_tx_byte_counters(qtbot, tmp_path):
    """接收与发送均累计字节数，状态栏可显示"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.handle_open()
    win._on_data(b"hello\n")
    win._flush_to_view()
    win._sender = type(
        "S", (), {"send_text": lambda self, t, log=None: len(t.encode())}
    )()
    win.send_input.setPlainText("cmd")
    win.handle_send()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    assert win._rx_bytes >= 6
    assert win._tx_bytes >= 3
    txt = win.stats_label.text()
    assert "RX" in txt and "TX" in txt
    win.shutdown()
    writer.close()


# ---- 日志区暂停滚动 ----

def test_pause_scroll_stops_follow(qtbot, tmp_path):
    """勾选暂停滚动 → 新数据不再自动滚到底；取消后恢复跟随"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.handle_open()
    win.chk_pause_scroll.setChecked(True)
    win._on_data(b"line\n" * 50)
    win._flush_to_view()
    sb = win.log_view.verticalScrollBar()
    assert sb.value() < sb.maximum() or sb.maximum() == 0  # 未跟随到底
    win.chk_pause_scroll.setChecked(False)
    assert sb.value() == sb.maximum()  # 取消暂停回到底部
    win.shutdown()
    writer.close()
