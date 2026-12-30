"""sscom 批 2 测试：多行输入③、定时发送④、发送历史⑤、快捷按钮⑥"""
from PySide6.QtCore import Qt

from aibox.ui.main_window import MainWindow


def _win(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    return win


class FakeSender:
    """记录发送内容的桩"""
    def __init__(self):
        self.sent = []

    def send_text(self, text, **kw):
        self.sent.append(text)
        return len(text.encode()) if text.strip() else 0

    def send_hex(self, text, **kw):
        self.sent.append(text)
        return 1


def _with_sender(win):
    s = FakeSender()
    win._sender = s
    return s


# ---- ③ 多行输入 ----

def test_send_input_is_multiline(qtbot):
    """发送输入框为多行（QPlainTextEdit），支持长报文（③）"""
    from PySide6.QtWidgets import QPlainTextEdit
    win = _win(qtbot)
    assert isinstance(win.send_input, QPlainTextEdit)


def test_multiline_send_via_enter(qtbot):
    """多行输入中回车（无 Shift）触发发送，Shift+回车换行（③）"""
    win = _win(qtbot)
    s = _with_sender(win)
    win.send_input.setPlainText("cmd1")
    qtbot.keyClick(win.send_input, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    assert s.sent == ["cmd1"]


# ---- ⑤ 发送历史 ----

def test_history_combo_present(qtbot):
    """发送历史下拉存在（⑤），初始为空"""
    win = _win(qtbot)
    assert win.history_box.count() == 0


def test_history_records_sent_text(qtbot):
    """发送成功后 → 文本进历史且去重置顶（⑤）"""
    win = _win(qtbot)
    _with_sender(win)
    win.send_input.setPlainText("AT+RST")
    win.handle_send()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    win.send_input.setPlainText("AT+GMR")
    win.handle_send()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    win.send_input.setPlainText("AT+RST")
    win.handle_send()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    items = [win.history_box.itemText(i) for i in range(win.history_box.count())]
    assert items[0] == "AT+RST"
    assert items.count("AT+RST") == 1


def test_history_pick_fills_input(qtbot):
    """选历史项 → 填入发送框（⑤）"""
    win = _win(qtbot)
    _with_sender(win)
    win.send_input.setPlainText("reboot")
    win.handle_send()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    win.history_box.setCurrentIndex(0)
    assert win.send_input.toPlainText() == "reboot"


# ---- ⑥ 快捷按钮 ----

def test_quick_buttons_present(qtbot):
    """快捷按钮区存在（⑥），默认 6 个 + 设置入口"""
    win = _win(qtbot)
    assert len(win.quick_btns) == 6


def test_quick_button_sends_preset(qtbot, monkeypatch):
    """点快捷按钮 → 发送其预设文本（⑥）"""
    win = _win(qtbot)
    s = _with_sender(win)
    win.quick_btns[0].click()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    assert len(s.sent) == 1


def test_quick_button_settings_persist(tmp_path):
    """预设写入 config.json 并可读回（⑥ 持久化）"""
    from aibox.core.config import ConfigStore
    path = str(tmp_path / "c.json")
    cfg = ConfigStore(path)
    cfg.save({"quick_buttons": ["AT", "reboot", "", "", "", ""]})
    assert ConfigStore(path).load()["quick_buttons"][1] == "reboot"


# ---- ④ 定时发送 ----

def test_timer_send_controls_present(qtbot):
    """定时发送间隔输入与开始/停止按钮存在（④）"""
    win = _win(qtbot)
    assert win.spin_interval is not None
    assert win.btn_timer_send is not None
    assert win.btn_timer_send.text() == "开始定时"


def test_timer_send_starts_and_stops(qtbot):
    """开始定时 → 计时器运行、按钮变停止；停止 → 运行态复位（④ 状态机）"""
    win = _win(qtbot)
    _with_sender(win)
    win.send_input.setPlainText("ping")
    win.btn_timer_send.click()
    assert win._timer_active is True
    assert win.btn_timer_send.text() == "停止定时"
    win.btn_timer_send.click()
    assert win._timer_active is False
    assert win.btn_timer_send.text() == "开始定时"
