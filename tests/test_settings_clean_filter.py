"""设置页扩展测试：日志自动清理（天数+总大小）、手动清空（确认弹窗+关串口限制）、过滤 HEX 可选（批7）"""
import time

from PySide6.QtWidgets import QMessageBox

from aibox.core.config import ConfigStore
from aibox.core.log_writer import LogWriter
from aibox.ui.main_window import MainWindow
from tests.test_main_window import FastFakeSerial


def _build(qtbot, tmp_path, cfg=None):
    """构造注入 mock 串口与写入器的主窗口（写入器目录= tmp_path）"""
    fake = FastFakeSerial()
    writer = LogWriter(tmp_path)
    win = MainWindow(open_port_fn=lambda p, b, **kw: fake, writer=writer, cfg=cfg)
    qtbot.addWidget(win)
    win.show()
    return win, fake, writer


def _wait_log_file(path, timeout=5.0):
    """轮询等待日志文件出现（写入线程异步落盘）"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if path.exists():
            return True
        time.sleep(0.05)
    return False


# ---- 设置页：自动清理（保留天数 + 总大小）----

def test_clean_setting_widgets_present(qtbot, tmp_path):
    """设置页存在自动清理控件：保留天数、总大小上限、应用按钮、手动清空按钮"""
    win, fake, writer = _build(qtbot, tmp_path)
    assert win.spin_keep_days is not None
    assert win.spin_total_mb is not None
    assert win.btn_apply_clean is not None
    assert win.btn_clean_now is not None
    win.shutdown()
    writer.close()


def test_apply_clean_policy_persists_and_cleans(qtbot, tmp_path):
    """设置保留 30 天并点应用 → 立即删除超期旧日志 + 策略持久化到 config.json"""
    cfg = ConfigStore(tmp_path / "config.json")
    old_file = tmp_path / "serial_20200101.log"
    old_file.write_text("x" * 100, encoding="utf-8")
    win, fake, writer = _build(qtbot, tmp_path, cfg=cfg)
    win.spin_keep_days.setValue(30)
    win.spin_total_mb.setValue(0)  # 0 = 总大小不限
    win.btn_apply_clean.click()
    assert not old_file.exists(), "应用自动清理策略未立即清理超期文件"
    assert cfg.load().get("clean", {}).get("keep_days") == 30
    assert cfg.load().get("clean", {}).get("total_mb") == 0
    # 5MB 单文件轮转不受清理策略影响
    assert writer._max_file_bytes == 5 * 1024 * 1024
    win.close()
    writer.close()


def test_clean_policy_restored_on_start(qtbot, tmp_path):
    """config.json 的 clean 策略启动即回显到设置控件"""
    cfg_path = tmp_path / "config.json"
    ConfigStore(cfg_path).save({"clean": {"keep_days": 7, "total_mb": 100}})
    fake = FastFakeSerial()
    writer = LogWriter(tmp_path)
    win = MainWindow(open_port_fn=lambda p, b, **kw: fake, writer=writer,
                     cfg=ConfigStore(cfg_path))
    qtbot.addWidget(win)
    assert win.spin_keep_days.value() == 7
    assert win.spin_total_mb.value() == 100
    win.shutdown()
    writer.close()


# ---- 设置页：手动清空（必须关串口 + 确认弹窗）----

def test_manual_clean_blocked_while_port_open(qtbot, tmp_path, monkeypatch):
    """串口打开时点手动清空 → 拒绝执行：不弹窗、不删文件、状态栏提示先关闭"""
    calls = []
    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: calls.append(1) or QMessageBox.Yes))
    win, fake, writer = _build(qtbot, tmp_path)
    log_file = tmp_path / "serial_20990101.log"
    log_file.write_text("keep", encoding="utf-8")
    win.handle_open()  # 串口打开状态
    win.btn_clean_now.click()
    assert calls == [], "串口打开时不应弹确认窗"
    assert log_file.exists(), "串口打开时不应删除日志"
    assert "关闭串口" in win.statusBar().currentMessage()
    win.shutdown()
    writer.close()


def test_manual_clean_confirmed_deletes_all(qtbot, tmp_path, monkeypatch):
    """串口关闭时点手动清空 → 弹确认窗，确认后删除全部日志文件"""
    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: QMessageBox.Yes))
    win, fake, writer = _build(qtbot, tmp_path)
    (tmp_path / "serial_20200101.log").write_text("a", encoding="utf-8")
    (tmp_path / "serial_20200102_002.log").write_text("b", encoding="utf-8")
    win.btn_clean_now.click()
    assert list(tmp_path.glob("serial_*.log")) == [], "确认后应清空全部日志"
    assert "已清空" in win.statusBar().currentMessage()
    win.shutdown()
    writer.close()


def test_manual_clean_cancel_keeps_files(qtbot, tmp_path, monkeypatch):
    """确认弹窗选否 → 不删除任何文件"""
    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: QMessageBox.No))
    win, fake, writer = _build(qtbot, tmp_path)
    f = tmp_path / "serial_20200101.log"
    f.write_text("a", encoding="utf-8")
    win.btn_clean_now.click()
    assert f.exists(), "取消后不应删除文件"
    assert "取消" in win.statusBar().currentMessage()
    win.shutdown()
    writer.close()


def test_manual_clean_then_receiving_writes_new_file(qtbot, tmp_path, monkeypatch):
    """清空后再有数据落盘 → 重新生成新日志文件（写入器句柄已重置）"""
    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: QMessageBox.Yes))
    from datetime import datetime
    win, fake, writer = _build(qtbot, tmp_path)
    writer.push("RX", b"old")
    today = tmp_path / ("serial_%s.log" % datetime.now().strftime("%Y%m%d"))
    assert _wait_log_file(today)
    win.btn_clean_now.click()
    assert not today.exists()
    writer.push("RX", b"new")
    assert _wait_log_file(today), "清空后写入器应能重建日志文件"
    assert "new" in today.read_text(encoding="utf-8")
    win.shutdown()
    writer.close()


# ---- 过滤：HEX 显示下可选按原文/HEX 匹配 ----

def test_filter_mode_widget_present(qtbot, tmp_path):
    """过滤行存在模式下拉：原文 / HEX"""
    win, fake, writer = _build(qtbot, tmp_path)
    assert win.filter_mode_box is not None
    assert [win.filter_mode_box.itemText(i) for i in range(win.filter_mode_box.count())] == ["原文", "HEX"]
    win.shutdown()
    writer.close()


def test_hex_display_filter_by_original_text(qtbot, tmp_path):
    """HEX 显示 + 原文模式：按原始文本匹配（Error 命中；hex 串不命中）"""
    win, fake, writer = _build(qtbot, tmp_path)
    win.set_display_mode("hex")
    win.filter_mode_box.setCurrentText("原文")
    win._set_serial_filters(["Error"], [])
    win._on_data(b"Error: boom\n")
    win._flush_to_view()
    assert "45 72" in win.log_view.toPlainText(), "原文命中后行应以 hex 显示上屏"
    win._set_serial_filters(["45 72"], [])  # 原文模式不匹配显示的 hex 串
    assert "45 72" not in win.log_view.toPlainText(), "原文模式不应按 hex 串命中"
    win.shutdown()
    writer.close()


def test_hex_display_filter_by_hex_pattern(qtbot, tmp_path):
    """HEX 显示 + HEX 模式：按显示的 hex 字节匹配（45 72 命中；Error 不命中）"""
    win, fake, writer = _build(qtbot, tmp_path)
    win.set_display_mode("hex")
    win.filter_mode_box.setCurrentText("HEX")
    win._set_serial_filters(["45 72"], [])
    win._on_data(b"Error: boom\n")
    win._flush_to_view()
    assert "45 72" in win.log_view.toPlainText(), "hex 模式应按 hex 串命中"
    win._set_serial_filters(["Error"], [])  # HEX 模式不匹配原始文本
    assert "45 72" not in win.log_view.toPlainText(), "HEX 模式不应按原文命中"
    win.shutdown()
    writer.close()


def test_filter_mode_persisted_on_close(qtbot, tmp_path):
    """过滤模式选择随关闭持久化到 config.json ui.filter_mode"""
    cfg = ConfigStore(tmp_path / "config.json")
    win, fake, writer = _build(qtbot, tmp_path, cfg=cfg)
    win.filter_mode_box.setCurrentText("HEX")
    win.close()
    assert cfg.load().get("ui", {}).get("filter_mode") == "HEX"
    writer.close()
