"""sscom 风格功能批 1 测试：隐藏发送①、自动回车②、时间戳⑦、行号⑧、字体⑩"""
from aibox.ui.main_window import MainWindow


def _win(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    return win


# ---- ① 隐藏发送：TX 不显示但仍落盘 ----

def test_hide_tx_option_present(qtbot):
    """隐藏发送复选框存在，默认不隐藏（①）"""
    win = _win(qtbot)
    assert win.chk_hide_tx is not None
    assert win.chk_hide_tx.isChecked() is False


def test_hide_tx_suppresses_display_keeps_buffer(qtbot, monkeypatch):
    """勾选隐藏发送 → 日志区无 TX 行，但重建缓冲仍保留（①，切模式不丢）"""
    win = _win(qtbot)

    class FakeSender:
        def send_text(self, text, **kw):
            return len(text.encode())

    win._sender = FakeSender()
    win.chk_hide_tx.setChecked(True)
    win.send_input.setText("secret")
    win.handle_send()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    assert "[TX]" not in win.log_view.toPlainText()     # 不显示
    assert "secret" in list(win._tx_entries)             # 缓冲保留


def test_show_tx_after_uncheck_rebuild(qtbot, monkeypatch):
    """取消勾选 → 切换显示模式后 TX 重新可见（① 状态一致性）"""
    win = _win(qtbot)

    class FakeSender:
        def send_text(self, text, **kw):
            return len(text.encode())

    win._sender = FakeSender()
    win.chk_hide_tx.setChecked(True)
    win.send_input.setText("a1")
    win.handle_send()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    win.chk_hide_tx.setChecked(False)
    win.set_display_mode("hex")  # 触发重建
    assert "a1" in win.log_view.toPlainText() or "[TX]" in win.log_view.toPlainText()


# ---- ② 自动回车 ----

def test_auto_crlf_options(qtbot):
    """自动回车下拉存在，含 不加/\\r\\n/\\n 三选项，默认不加（②）"""
    win = _win(qtbot)
    items = [win.crlf_box.itemText(i) for i in range(win.crlf_box.count())]
    assert items == ["不加", "\\r\\n", "\\n"]
    assert win.crlf_box.currentText() == "不加"


def test_auto_crlf_appends_on_send(qtbot, monkeypatch):
    """选择 \\r\\n → 实际发出 'hi\\r\\n'（②）"""
    win = _win(qtbot)
    sent = []

    class FakeSender:
        def send_text(self, text, **kw):
            sent.append(text)
            return len(text.encode())

    win._sender = FakeSender()
    win.crlf_box.setCurrentText("\\r\\n")
    win.send_input.setText("hi")
    win.handle_send()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    assert sent == ["hi\r\n"]


# ---- ⑦ 时间戳显示 ----

def test_timestamp_option_present(qtbot):
    """显示时间戳复选框存在，默认关闭（⑦）"""
    win = _win(qtbot)
    assert win.chk_timestamp is not None
    assert win.chk_timestamp.isChecked() is False


def test_timestamp_prefix_on_flush(qtbot):
    """开启时间戳 → 显示行带 [HH:MM:SS.mmm] 前缀（⑦）"""
    import re

    win = _win(qtbot)
    win.chk_timestamp.setChecked(True)
    win._on_data(b"hello\n")
    win._flush_to_view()
    line = win.log_view.toPlainText().splitlines()[-1]
    assert re.match(r"\[\d{2}:\d{2}:\d{2}\.\d{3}\] hello", line)


# ---- ⑧ 行号 ----

def test_line_number_option_present(qtbot):
    """显示行号复选框存在，默认关闭（⑧）"""
    win = _win(qtbot)
    assert win.chk_lineno is not None
    assert win.chk_lineno.isChecked() is False


def test_line_number_prefixes_count(qtbot):
    """开启行号 → 每行带递增序号 '1.'（⑧）"""
    win = _win(qtbot)
    win.chk_lineno.setChecked(True)
    win._on_data(b"a\nb\n")
    win._flush_to_view()
    lines = [l for l in win.log_view.toPlainText().splitlines() if l]
    assert lines[-2].startswith("1.")
    assert lines[-1].startswith("2.")


# ---- ⑩ 字体 ----

def test_font_size_spin_present(qtbot):
    """字号调节控件存在，可改（⑩）"""
    win = _win(qtbot)
    assert win.spin_font is not None
    old = win.log_view.font().pointSize()
    win.spin_font.setValue(old + 3)
    assert win.log_view.font().pointSize() == old + 3
