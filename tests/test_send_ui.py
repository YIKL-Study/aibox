"""发送区 UI 与显示模式切换测试 —— T2-2 验证标准（pytest-qt）"""
import time
from datetime import datetime

from aibox.core.log_writer import LogWriter
from aibox.ui.main_window import MainWindow
from aibox.ui.presentation import TX_COLOR, log_foreground
from tests.test_main_window import FastFakeSerial


class LoopbackSerial(FastFakeSerial):
    """回环模拟串口：write 的数据立即进入 read 队列，模拟设备回显"""

    def write(self, data):
        data = bytes(data)
        self.written.append(data)
        self._chunks.append(data)
        return len(data)


def _build(qtbot, tmp_path, serial_cls=LoopbackSerial):
    """构造注入回环串口与写入器的主窗口"""
    fake = serial_cls()
    writer = LogWriter(tmp_path)
    win = MainWindow(open_port_fn=lambda p, b, **kw: fake, writer=writer)
    qtbot.addWidget(win)
    win.show()
    win.handle_open()
    return win, fake, writer


def test_send_text_via_ui(qtbot, tmp_path):
    """输入 hello 点发送 → 端口收到 b'hello'，日志区出现 [TX] hello，输入框保留内容供定时发送复用（AC-003/④）"""
    win, fake, writer = _build(qtbot, tmp_path)
    win.send_input.setText("hello")
    win.send_btn.click()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    assert fake.written == [b"hello"]
    assert "[TX] hello" in win.log_view.toPlainText()
    assert win.send_input.text() == "hello"  # 发送后不清空，定时发送才能重复发出
    win.shutdown()
    writer.close()


def test_send_empty_input_no_write(qtbot, tmp_path):
    """输入空白点发送 → 端口零写入，日志区无 TX 行（T2-2，AC-011）"""
    win, fake, writer = _build(qtbot, tmp_path)
    win.send_input.setText("   ")
    win.send_btn.click()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    assert fake.written == []
    assert "[TX]" not in win.log_view.toPlainText()
    win.shutdown()
    writer.close()


def test_send_hex_via_ui(qtbot, tmp_path):
    """Hex 模式输入 0xAA 0xBB 点发送 → 端口收到 b'\\xaa\\xbb'（T2-2，AC-012）"""
    win, fake, writer = _build(qtbot, tmp_path)
    win.send_mode_box.setCurrentText("HEX")
    win.send_input.setText("0xAA 0xBB")
    win.send_btn.click()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    assert fake.written == [b"\xaa\xbb"]
    win.shutdown()
    writer.close()


def test_tx_line_shown_in_color(qtbot, tmp_path):
    """发送行以特殊颜色显示：文档 fragment 前景色为橙色（T2-2，AC-003）"""
    win, fake, writer = _build(qtbot, tmp_path)
    win.send_input.setText("ping")
    win.send_btn.click()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    doc = win.log_view.document()
    colors = []
    for i in range(doc.blockCount()):
        block = doc.findBlockByNumber(i)
        if "[TX]" not in block.text():
            continue
        it = block.begin()
        while not it.atEnd():
            frag = it.fragment()
            colors.append(frag.charFormat().foreground().color().name().lower())
            it += 1
    assert colors, "未找到 [TX] 行"
    assert log_foreground(TX_COLOR).name() in colors, "TX 行颜色不是橙色: %s" % colors
    win.shutdown()
    writer.close()


def test_rx_line_after_tx_not_orange(qtbot, tmp_path):
    """TX 行之后独立的 RX 行必须是默认黑色：格式不泄漏（终端式下用带换行 TX + 回显构造独立 RX 行）"""
    win, fake, writer = _build(qtbot, tmp_path)
    win.crlf_box.setCurrentText("\\r\\n")
    win.send_input.setText("ping")
    win.send_btn.click()  # 产生橙色 TX 行（带换行自成一行），回环回显另起独立 RX 行
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    # 等待回显的 RX 行上屏（文档块数 > 1 表示 TX 之后又有新行）
    qtbot.waitUntil(lambda: win.log_view.document().blockCount() > 1, timeout=5000)
    doc = win.log_view.document()
    rx_color = None
    for i in range(doc.blockCount()):
        block = doc.findBlockByNumber(i)
        if "[TX]" in block.text():
            continue
        it = block.begin()
        while not it.atEnd():
            frag = it.fragment()
            rx_color = frag.charFormat().foreground().color().name().lower()
            it += 1
    assert rx_color is not None, "未找到 RX 行"
    assert rx_color != log_foreground(TX_COLOR).name(), "RX 行继承了 TX 橙色: %s" % rx_color
    win.shutdown()
    writer.close()


def test_tx_shows_positional_crlf_when_auto_crlf_on(qtbot, tmp_path):
    """自动回车 \\r\\n → 终端式显示：[TX] cmd 自成一行，回显另起新行（按位置看出带了回车）"""
    win, fake, writer = _build(qtbot, tmp_path)
    win.crlf_box.setCurrentText("\\r\\n")
    win.send_input.setText("cmd")
    win.send_btn.click()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    assert fake.written == [b"cmd\r\n"]  # 实际端口收到带换行
    # 回显上屏后：TX 行独立成行，回显另起一行（无需 \\r\\n 字面量）
    qtbot.waitUntil(
        lambda: any(l == "cmd" for l in win.log_view.toPlainText().splitlines()),
        timeout=5000,
    )
    lines = win.log_view.toPlainText().splitlines()
    assert "[TX] cmd" in lines, lines
    assert "\\r\\n" not in win.log_view.toPlainText()  # 不再显示字面量换行
    win.shutdown()
    writer.close()


def test_tx_without_auto_crlf_shows_plain(qtbot, tmp_path):
    """自动回车关闭 → TX 行只显示原文，不带 \\r\\n 后缀（两种情况可区分）"""
    win, fake, writer = _build(qtbot, tmp_path)
    win.crlf_box.setCurrentText("不加")
    win.send_input.setText("cmd")
    win.send_btn.click()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    assert fake.written == [b"cmd"]
    assert "[TX] cmd\n" in win.log_view.toPlainText() or "[TX] cmd" in win.log_view.toPlainText()
    assert "\\r\\n" not in win.log_view.toPlainText()  # 未开启时无可见换行标记
    win.shutdown()
    writer.close()


def test_multiline_tx_log_stays_one_line(qtbot, tmp_path):
    """多行输入发送 → 显示按真实换行折行（终端式），日志文件仍单行转义（AI 读取根基）"""
    win, fake, writer = _build(qtbot, tmp_path)
    win.send_input.setText("line1\nline2")
    win.send_btn.click()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    assert fake.written == [b"line1\nline2"]  # 端口收到原始多行
    lines = win.log_view.toPlainText().splitlines()
    assert "[TX] line1" in lines, lines          # 显示按真实换行折行
    assert "line2" in lines, lines
    win.shutdown()
    writer.close()
    log_file = tmp_path / ("serial_%s.log" % datetime.now().strftime("%Y%m%d"))
    content = log_file.read_text(encoding="utf-8")
    assert "[TX] line1\\nline2" in content, content  # 文件单行转义不破坏行结构


def test_hex_mode_auto_crlf_appended(qtbot, tmp_path):
    """HEX 模式 + 自动回车 → 实际发送数据末尾追加 0d 0a（修复此前 \\r\\n 被 split 吞掉的 bug）"""
    win, fake, writer = _build(qtbot, tmp_path)
    win.send_mode_box.setCurrentText("HEX")
    win.crlf_box.setCurrentText("\\r\\n")
    win.send_input.setText("AA")
    win.send_btn.click()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    assert fake.written == [b"\xaa\r\n"]
    win.shutdown()
    writer.close()


def test_display_mode_switch(qtbot, tmp_path):
    """回环收 b'AB'（0x41 0x42）→ 文本模式显示 AB，切 Hex 显示 41 42，切回文本显示 AB（T2-2，AC-012）"""
    win, fake, writer = _build(qtbot, tmp_path)
    win.send_mode_box.setCurrentText("HEX")
    win.send_input.setText("0x41 0x42")
    win.send_btn.click()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    # 等待回环数据上屏（文本模式默认显示 AB）
    qtbot.waitUntil(lambda: "AB" in win.log_view.toPlainText(), timeout=5000)
    # 切 Hex 显示 → 41 42
    win.set_display_mode("hex")
    assert "41 42" in win.log_view.toPlainText()
    # 切回文本 → AB
    win.set_display_mode("text")
    assert "AB" in win.log_view.toPlainText()
    assert "41 42" not in win.log_view.toPlainText()
    win.shutdown()
    writer.close()


def test_display_combo_triggers_mode_switch(qtbot, tmp_path):
    """显示模式下拉框切换 → 联动 set_display_mode（T2-2，AC-012）"""
    win, fake, writer = _build(qtbot, tmp_path)
    win.send_input.setText("x")
    win.send_btn.click()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    qtbot.waitUntil(lambda: "x" in win.log_view.toPlainText(), timeout=5000)
    win.display_mode_box.setCurrentText("HEX")
    assert win._display_mode == "hex"
    win.shutdown()
    writer.close()
