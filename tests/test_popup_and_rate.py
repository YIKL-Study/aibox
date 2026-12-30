"""批13：异常监控弹窗 + 实时吞吐率显示

异常监控弹窗：显示栏"弹窗"勾选后——告警规则命中弹非模态提示（同一规则 3 秒防抖）、
串口断连弹提示；未勾选不弹；勾选状态持久化。
实时吞吐率：状态栏速率栏按 1 秒窗口显示 RX/TX 速率（B/s → KB/s → MB/s 自动换算）。
"""

import time

from aibox.core.alert import AlertEngine
from aibox.core.config import ConfigStore
from aibox.core.log_writer import LogWriter
from tests.test_main_window import FastFakeSerial


def _build(qtbot, tmp_path, alert=None):
    """构造注入 fake 串口/写入器/配置/告警引擎的主窗口"""
    fake = FastFakeSerial()
    writer = LogWriter(tmp_path)
    cfg = ConfigStore(tmp_path / "config.json")
    from aibox.ui.main_window import MainWindow

    win = MainWindow(
        open_port_fn=lambda p, b, **kw: fake, writer=writer, cfg=cfg, alert=alert
    )
    qtbot.addWidget(win)
    win.show()
    return win, fake, writer, cfg


# ---- 异常监控弹窗 ----

def test_trigger_word_pops_popup(qtbot, tmp_path):
    """默认触发词 error（不区分大小写）命中 → 弹窗含触发词与行内容"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    pops = []
    win._show_alert_popup = lambda t, x: pops.append((t, x))
    win.chk_popup.setChecked(True)
    win._on_data(b"Error: over temperature\r\n")
    win._flush_to_view()
    assert len(pops) == 1
    assert "error" in pops[0][0].lower()
    assert "over temperature" in pops[0][1]
    win.shutdown()
    writer.close()


def test_trigger_word_independent_of_alert_rules(qtbot, tmp_path):
    """触发词与告警规则解耦：无告警规则时触发词命中仍弹窗"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)  # 无 alert 注入
    pops = []
    win._show_alert_popup = lambda t, x: pops.append((t, x))
    win.chk_popup.setChecked(True)
    win._on_data(b"FAIL: boom\r\n")
    win._flush_to_view()
    assert pops == []  # 默认触发词 error 不命中 FAIL
    win.popup_trigger_edit.setText("fail")
    win._on_data(b"FAIL: boom\r\n")
    win._flush_to_view()
    assert len(pops) == 1
    win.shutdown()
    writer.close()


def test_trigger_case_insensitive(qtbot, tmp_path):
    """触发词匹配不区分大小写：触发词小写、数据大写也命中"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    pops = []
    win._show_alert_popup = lambda t, x: pops.append((t, x))
    win.chk_popup.setChecked(True)
    win.popup_trigger_edit.setText("overflow")
    win._on_data(b"OVERFLOW!\r\n")
    win._flush_to_view()
    assert len(pops) == 1
    win.shutdown()
    writer.close()


def test_trigger_empty_no_data_popup(qtbot, tmp_path):
    """触发词清空 → 数据不弹窗，但断连弹窗不受影响"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    pops = []
    win._show_alert_popup = lambda t, x: pops.append((t, x))
    win.chk_popup.setChecked(True)
    win.popup_trigger_edit.setText("")
    win._on_data(b"Error: boom\r\n")
    win._flush_to_view()
    assert pops == []
    win._handle_disconnected()
    assert len(pops) == 1 and "断开" in pops[0][0]
    win.shutdown()
    writer.close()


def test_alert_popup_debounce_same_rule(qtbot, tmp_path):
    """同一触发词在防抖秒数内连续命中只弹一次（防刷屏），不同触发词互不抑制"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    pops = []
    win._show_alert_popup = lambda t, x: pops.append((t, x))
    win.chk_popup.setChecked(True)
    win.popup_trigger_edit.setText("Error, Warn")
    win._on_data(b"Error a\r\n")
    win._flush_to_view()
    win._on_data(b"Error b\r\n")
    win._flush_to_view()  # 防抖窗内同触发词：不再弹
    assert len(pops) == 1
    win._on_data(b"Warn c\r\n")
    win._flush_to_view()  # 另一触发词：正常弹
    assert len(pops) == 2
    win.shutdown()
    writer.close()


def test_alert_popup_reopens_after_debounce(qtbot, tmp_path):
    """防抖窗口过期后同触发词再次命中可再弹"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    pops = []
    win._show_alert_popup = lambda t, x: pops.append((t, x))
    win.chk_popup.setChecked(True)
    win._on_data(b"Error a\r\n")
    win._flush_to_view()
    win._popup_last["error"] = time.monotonic() - 4.0  # 人为把上次弹出拨回 4 秒前
    win._on_data(b"Error b\r\n")
    win._flush_to_view()
    assert len(pops) == 2
    win.shutdown()
    writer.close()


def test_disconnect_pops_popup(qtbot, tmp_path):
    """弹窗开启 + 串口断连 → 弹断连提示；未勾选不弹"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    pops = []
    win._show_alert_popup = lambda t, x: pops.append((t, x))
    win._handle_disconnected()  # 未勾选：不弹
    assert pops == []
    win.chk_popup.setChecked(True)
    win._handle_disconnected()
    assert len(pops) == 1
    assert "断开" in pops[0][0] + pops[0][1]
    win.shutdown()
    writer.close()


def test_popup_toggle_persisted(qtbot, tmp_path):
    """弹窗勾选状态持久化到 config.json，重启恢复"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.chk_popup.setChecked(True)
    win._save_settings()
    win.shutdown()
    writer.close()

    win2, fake2, writer2, cfg2 = _build(qtbot, tmp_path)
    assert win2.chk_popup.isChecked()
    win2.shutdown()
    writer2.close()


def test_popup_config_in_settings_page(qtbot, tmp_path):
    """弹窗开关/防抖秒数/触发词位于设置页且可配置，均持久化恢复"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    assert not win.chk_popup.isChecked()  # 默认关闭
    assert win.spin_popup_debounce.value() == 3
    assert win.popup_trigger_edit.text() == "error"  # 默认触发词
    win.spin_popup_debounce.setValue(10)
    win.popup_trigger_edit.setText("fail,timeout")
    win._save_settings()
    win.shutdown()
    writer.close()

    win2, fake2, writer2, cfg2 = _build(qtbot, tmp_path)
    assert win2.spin_popup_debounce.value() == 10
    assert win2.popup_trigger_edit.text() == "fail,timeout"
    win2.shutdown()
    writer2.close()


def test_debounce_uses_configured_value(qtbot, tmp_path):
    """防抖窗口使用设置页配置值而非固定 3 秒：拨回 1.5 秒前，配置 1 秒 → 可再弹"""
    alert = AlertEngine(rules=["Error"])
    win, fake, writer, cfg = _build(qtbot, tmp_path, alert=alert)
    pops = []
    win._show_alert_popup = lambda t, x: pops.append((t, x))
    win.chk_popup.setChecked(True)
    win.spin_popup_debounce.setValue(1)
    win._on_data(b"Error a\r\n")
    win._flush_to_view()
    win._popup_last["error"] = time.monotonic() - 1.5  # 超过配置的 1 秒防抖窗
    win._on_data(b"Error b\r\n")
    win._flush_to_view()
    assert len(pops) == 2
    win.shutdown()
    writer.close()


# ---- 实时吞吐率 ----

def test_rate_label_in_statusbar_right(qtbot, tmp_path):
    """速率栏挂在状态栏 permanent 区域（窗口最底右侧，不随临时消息消失）"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    assert win.rate_label.parent() is win.statusBar()
    win.shutdown()
    writer.close()

def test_rate_label_exists(qtbot, tmp_path):
    """状态栏含速率栏，初始显示 0 B/s"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    assert "0 B/s" in win.rate_label.text()
    win.shutdown()
    writer.close()


def test_rate_after_rx(qtbot, tmp_path):
    """收到数据后 1 秒节拍 → 速率栏显示 RX 增量"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win._on_data(b"x" * 100)
    win._flush_to_view()
    win._tick_rate()
    assert "100 B/s" in win.rate_label.text()
    win.shutdown()
    writer.close()


def test_rate_decays_to_zero(qtbot, tmp_path):
    """无新数据的下一秒 → 速率归零（窗口差值语义）"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win._on_data(b"x" * 100)
    win._flush_to_view()
    win._tick_rate()
    win._tick_rate()
    assert win.rate_label.text().count("0 B/s") == 2  # RX/TX 都归零
    win.shutdown()
    writer.close()


def test_rate_kb_format(qtbot, tmp_path):
    """速率超 1KB/s 自动换算 KB/s 显示"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win._on_data(b"x" * 2048)
    win._flush_to_view()
    win._tick_rate()
    assert "KB/s" in win.rate_label.text()
    win.shutdown()
    writer.close()
