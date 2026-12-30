"""分块布局 / 快捷发送设置 / 终端式换行渲染 / 固定 5MB 清理（批6）"""
from datetime import datetime

from aibox.core.config import ConfigStore
from aibox.core.log_writer import DEFAULT_MAX_FILE_BYTES, LogWriter
from aibox.ui.main_window import MainWindow
from tests.test_main_window import FastFakeSerial


class _Sender:
    """记录发送内容的桩"""

    def __init__(self):
        self.sent = []

    def send_text(self, text, **kw):
        self.sent.append(text)
        return len(text.encode()) if text.strip() else 0

    def send_hex(self, text, **kw):
        self.sent.append(text)
        return 1


def _win(qtbot, cfg=None):
    """构造普通主窗口"""
    win = MainWindow(cfg=cfg)
    qtbot.addWidget(win)
    win.show()
    return win


def _tab_index(win, widget):
    """找到控件所属的标签页下标（验证分区归属）"""
    p = widget.parentWidget()
    while p is not None:
        # 页签层级：页 QWidget → QStackedWidget → QTabWidget
        par = p.parentWidget()
        if par is not None and par.parentWidget() is win.tabs:
            return win.tabs.indexOf(p)
        p = par
    return -1


def _open(qtbot, tmp_path, crlf="不加"):
    """打开串口的主窗口（注入 mock 串口与写入器）"""
    fake = FastFakeSerial()
    writer = LogWriter(tmp_path)
    win = MainWindow(open_port_fn=lambda p, b, **kw: fake, writer=writer)
    qtbot.addWidget(win)
    win.show()
    win.handle_open()
    win.crlf_box.setCurrentText(crlf)
    return win, fake, writer


# ---- 分块布局：串口 / 烧录 / 设置 / 曲线 ----

def test_three_tabs_present(qtbot):
    """窗口标签页顺序：串口、烧录、曲线、网络助手，"设置"固定最后"""
    win = _win(qtbot)
    tabs = [win.tabs.tabText(i) for i in range(win.tabs.count())]
    assert tabs[:4] == ["串口", "烧录", "曲线", "网络助手"]
    assert tabs[-1] == "设置"
    assert {"数据转换与校验", "固件文件工具", "工程计算", "Modbus 工作台", "ESP 烧录", "HTTP / MQTT"}.issubset(tabs)
    assert len(tabs) == len(set(tabs))


def test_widgets_in_correct_tabs(qtbot):
    """串口区控件在串口页、烧录控件在烧录页、告警规则在设置页（设置固定最后）"""
    win = _win(qtbot)
    assert _tab_index(win, win.port_box) == 0
    assert _tab_index(win, win.log_view) == 0
    assert _tab_index(win, win.send_input) == 0
    assert _tab_index(win, win.combo_flasher) == 1
    assert _tab_index(win, win.flash_input) == 1
    assert _tab_index(win, win.alert_pattern_edit) == win.tabs.count() - 1


# ---- 快捷发送设置 ----

def test_quick_config_entry_present(qtbot):
    """快捷按钮区存在设置入口（⑥ 设置缺失补齐）"""
    win = _win(qtbot)
    assert win.btn_quick_config is not None
    assert len(win.quick_btns) == 6


def test_quick_config_dialog_saves_and_sends(qtbot, tmp_path):
    """打开设置 → 改预设 → 保存 → 按钮文案/属性更新、落盘、点击即发该预设"""
    cfg = ConfigStore(tmp_path / "config.json")
    win = _win(qtbot, cfg)
    win.btn_quick_config.click()
    assert win.quick_dialog.isVisible(), "快捷设置对话框未打开"
    win.quick_edits[0].setText("AT+X")
    win.btn_quick_save.click()
    assert win.quick_btns[0].property("preset") == "AT+X"
    assert cfg.load().get("quick_buttons", [None])[0] == "AT+X"
    s = _Sender()
    win._sender = s
    win.quick_btns[0].click()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    assert s.sent == ["AT+X"]


def test_quick_presets_loaded_from_config(qtbot, tmp_path):
    """config.json 里的 quick_buttons 启动即恢复到快捷按钮"""
    cfg = ConfigStore(tmp_path / "config.json")
    cfg.save({**cfg.load(), "quick_buttons": ["AA", "BB", "", "", "", ""]})
    win = MainWindow(cfg=ConfigStore(tmp_path / "config.json"))
    qtbot.addWidget(win)
    assert win.quick_btns[0].property("preset") == "AA"
    assert win.quick_btns[0].text() == "AA"
    assert win.quick_btns[1].text() == "BB"
    assert win.quick_btns[2].text() == "快捷3"


# ---- 终端式换行渲染 ----

def test_tx_without_crlf_next_rx_starts_new_line(qtbot, tmp_path):
    """不带换行的 TX → 后续 RX 仍另起一行（收发方向切换即断行，边收边发不粘连）"""
    win, fake, writer = _open(qtbot, tmp_path, "不加")
    win.send_input.setText("cmd")
    win.handle_send()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    win._on_data(b"resp\n")
    win._flush_to_view()
    lines = win.log_view.toPlainText().splitlines()
    assert "[TX] cmd" in lines, lines
    assert any(l == "resp" for l in lines), lines
    assert not any("cmdresp" in l for l in lines), lines
    win.shutdown()
    writer.close()


def test_tx_with_crlf_next_rx_starts_new_line(qtbot, tmp_path):
    """带 \\r\\n 的 TX → 自成一行，后续 RX 另起一行（终端式还原）"""
    win, fake, writer = _open(qtbot, tmp_path, "\\r\\n")
    win.send_input.setText("cmd")
    win.handle_send()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    win._on_data(b"resp\n")
    win._flush_to_view()
    lines = win.log_view.toPlainText().splitlines()
    assert "[TX] cmd" in lines, lines
    assert any(l == "resp" for l in lines), lines
    win.shutdown()
    writer.close()


def test_tx_breaks_new_line_while_rx_line_open(qtbot, tmp_path):
    """边收边发：RX 未带回车（行保持打开）时发送 → TX 必须另起一行，不粘连在 RX 行尾"""
    win, fake, writer = _open(qtbot, tmp_path, "不加")
    # RX 先到一段不带换行的数据：当前行保持打开（终端式续行状态）
    win._on_data(b"boot...")
    win._flush_to_view()
    # 此时发送：TX 独立成行，而不是拼成 "boot...[TX] cmd"
    win.send_input.setText("cmd")
    win.handle_send()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    lines = win.log_view.toPlainText().splitlines()
    assert any(l == "boot..." for l in lines), lines
    assert any(l == "[TX] cmd" for l in lines), lines
    assert not any("boot...[TX]" in l for l in lines), lines
    # TX 之后新到的 RX 开新行并按终端式续写
    win._on_data(b"resp")
    win._flush_to_view()
    lines = win.log_view.toPlainText().splitlines()
    assert any(l == "resp" for l in lines), lines
    win.shutdown()
    writer.close()


def test_tx_new_line_after_rx_terminated_line(qtbot, tmp_path):
    """RX 已以换行结束（行已关闭）→ 不带回车的 TX 也另起一行"""
    win, fake, writer = _open(qtbot, tmp_path, "不加")
    win._on_data(b"log ok\n")
    win._flush_to_view()
    win.send_input.setText("cmd")
    win.handle_send()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    lines = win.log_view.toPlainText().splitlines()
    assert "log ok" in lines, lines
    assert "[TX] cmd" in lines, lines
    win.shutdown()
    writer.close()


def test_no_literal_crlf_symbol_in_display(qtbot, tmp_path):
    """显示区不再出现字面量 \\r\\n（用户反馈的可读性问题）"""
    win, fake, writer = _open(qtbot, tmp_path, "\\r\\n")
    win.send_input.setText("cmd")
    win.handle_send()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    assert "[TX] cmd" in win.log_view.toPlainText()
    assert "\\r\\n" not in win.log_view.toPlainText()
    win.shutdown()
    writer.close()


def test_multiline_tx_display_breaks_lines_file_single_line(qtbot, tmp_path):
    """多行发送：显示按真实换行折行；日志文件仍单行转义（AI 读取根基不变）"""
    win, fake, writer = _open(qtbot, tmp_path)
    win.send_input.setText("line1\nline2")
    win.handle_send()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    lines = win.log_view.toPlainText().splitlines()
    assert "[TX] line1" in lines, lines
    assert any(l == "line2" for l in lines), lines
    win.shutdown()
    writer.close()
    log_file = tmp_path / ("serial_%s.log" % datetime.now().strftime("%Y%m%d"))
    content = log_file.read_text(encoding="utf-8")
    assert "[TX] line1\\nline2" in content, content


# ---- 清理固定 5MB（不在界面配置）----

def test_disk_config_widgets_removed(qtbot):
    """磁盘清理不再在界面配置（固定 5MB 轮转）"""
    win = _win(qtbot)
    assert not hasattr(win, "spin_disk_file")
    assert not hasattr(win, "spin_disk_total")
    assert not hasattr(win, "spin_disk_days")
    assert not hasattr(win, "btn_apply_disk")


def test_log_writer_defaults_to_5mb_rotation(tmp_path):
    """写入器默认单文件 5MB 轮转（固定策略，无需配置）"""
    w = LogWriter(tmp_path)
    assert DEFAULT_MAX_FILE_BYTES == 5 * 1024 * 1024
    assert w._max_file_bytes == 5 * 1024 * 1024
    w.close()
