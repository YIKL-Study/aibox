"""告警 UI 高亮测试 —— T4-1（AC-015 红字高亮 + 计数提醒）"""
from aibox.core.alert import AlertEngine, DEFAULT_ALERT_COLOR
from aibox.core.log_writer import LogWriter
from aibox.ui.main_window import MainWindow
from aibox.ui.presentation import log_foreground
from tests.test_main_window import FastFakeSerial


def _build(qtbot, tmp_path, rules):
    """构造注入告警规则的主窗口"""
    fake = FastFakeSerial()
    writer = LogWriter(tmp_path)
    eng = AlertEngine(rules=rules)
    win = MainWindow(open_port_fn=lambda p, b, **kw: fake, writer=writer, alert=eng)
    qtbot.addWidget(win)
    win.show()
    win.handle_open()
    return win, fake, writer, eng


def test_hit_line_shown_red(qtbot, tmp_path):
    """注入含 HardFault 的行 → 文档 fragment 前景色为红色（T4-1，AC-015）"""
    win, fake, writer, eng = _build(qtbot, tmp_path, ["HardFault"])
    fake._chunks.append(b"HardFault exception\n")
    qtbot.waitUntil(
        lambda: "HardFault" in win.log_view.toPlainText(), timeout=5000
    )
    doc = win.log_view.document()
    reds = []
    for i in range(doc.blockCount()):
        block = doc.findBlockByNumber(i)
        if "HardFault" not in block.text():
            continue
        it = block.begin()
        while not it.atEnd():
            reds.append(it.fragment().charFormat().foreground().color().name().lower())
            it += 1
    assert reds, "未找到 HardFault 行"
    assert log_foreground(DEFAULT_ALERT_COLOR).name() in reds, reds
    win.shutdown()
    writer.close()


def test_alert_count_displayed(qtbot, tmp_path):
    """命中后计数栏显示 ≥1，且累计递增（T4-1，AC-015 计数提醒）"""
    win, fake, writer, eng = _build(qtbot, tmp_path, ["Error"])
    fake._chunks.append(b"Error: timeout\n")
    qtbot.waitUntil(lambda: eng.count >= 1, timeout=5000)
    # 计数栏显示（statusBar 或专用 label）
    assert win.alert_label.text() != ""
    assert "1" in win.alert_label.text()
    win.shutdown()
    writer.close()


def test_no_rules_no_highlight(qtbot, tmp_path):
    """无规则时不误报（T4-1 边界）"""
    win, fake, writer, eng = _build(qtbot, tmp_path, [])
    fake._chunks.append(b"HardFault exception\n")
    qtbot.waitUntil(
        lambda: "HardFault" in win.log_view.toPlainText(), timeout=5000
    )
    assert eng.count == 0
    assert "告警: 0" in win.alert_label.text()
    win.shutdown()
    writer.close()
