"""批12 功能④：AT 命令模式（显示着色增强）

AT 模式勾选后 RX 行按语义着色：含 OK → 绿、含 ERROR → 红、
"+XXX:" / "^" 开头 → 蓝；告警规则优先级更高；关闭恢复默认；
勾选切换即时重建旧行；选择持久化到 config.json。
"""

from PySide6.QtGui import QTextCursor

from aibox.core.config import ConfigStore
from aibox.core.log_writer import LogWriter
from aibox.ui.main_window import MainWindow
from aibox.ui.presentation import AT_ERR_COLOR, AT_INFO_COLOR, AT_OK_COLOR, TX_COLOR, log_foreground
from tests.test_main_window import FastFakeSerial


def _build(qtbot, tmp_path, alert=None):
    """构造注入 fake 串口/写入器/配置的主窗口（串口保持打开状态用 fake 本体）"""
    fake = FastFakeSerial()
    writer = LogWriter(tmp_path)
    cfg = ConfigStore(tmp_path / "config.json")
    win = MainWindow(
        open_port_fn=lambda p, b, **kw: fake, writer=writer, cfg=cfg, alert=alert
    )
    qtbot.addWidget(win)
    win.show()
    return win, fake, writer, cfg


def _line_color(doc, needle):
    """在文档中找含 needle 的块，返回该块首片段前景色名（统一小写比较）"""
    block = doc.firstBlock()
    while block.isValid():
        if needle in block.text():
            it = block.begin()
            if it != block.end():
                return it.fragment().charFormat().foreground().color().name().lower()
            return None
        block = block.next()
    return None


def test_at_ok_line_green(qtbot, tmp_path):
    """AT 模式下 RX 行含 OK → 绿色"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.chk_at.setChecked(True)
    win._on_data(b"OK\r\n")
    win._flush_to_view()
    assert _line_color(win.log_view.document(), "OK") == log_foreground(AT_OK_COLOR).name()
    win.shutdown()
    writer.close()


def test_at_error_line_red(qtbot, tmp_path):
    """AT 模式下 RX 行含 ERROR → 红色"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.chk_at.setChecked(True)
    win._on_data(b"AT+CWJAP\r\nERROR\r\n")
    win._flush_to_view()
    assert _line_color(win.log_view.document(), "ERROR") == log_foreground(AT_ERR_COLOR).name()
    win.shutdown()
    writer.close()


def test_at_plus_info_line_blue(qtbot, tmp_path):
    """AT 模式下 RX 行以 "+XXX:" 开头 → 蓝色（信息回显）"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.chk_at.setChecked(True)
    win._on_data(b"+SYSVER:1.2.3\r\n")
    win._flush_to_view()
    assert _line_color(win.log_view.document(), "+SYSVER") == log_foreground(AT_INFO_COLOR).name()
    win.shutdown()
    writer.close()


def test_at_off_lines_default_color(qtbot, tmp_path):
    """未勾选 AT → 行沿用默认前景色"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win._on_data(b"OK\r\n")
    win._flush_to_view()
    assert _line_color(win.log_view.document(), "OK") == "#000000"
    win.shutdown()
    writer.close()


def test_at_toggle_rebuilds_existing_lines(qtbot, tmp_path):
    """已显示的行在勾选 AT 后立即重新着色（走 _rebuild 回放）"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win._on_data(b"OK\r\n")
    win._flush_to_view()
    assert _line_color(win.log_view.document(), "OK") == "#000000"
    win.chk_at.setChecked(True)
    assert _line_color(win.log_view.document(), "OK") == log_foreground(AT_OK_COLOR).name()
    win.shutdown()
    writer.close()


def test_at_tx_lines_stay_orange(qtbot, tmp_path):
    """AT 模式只作用于 RX 行：TX 行保持橙色"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.handle_open()
    win.chk_at.setChecked(True)
    win.send_input.setPlainText("OK")  # 发送内容含 OK 也不改 TX 行颜色
    win.handle_send()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    assert _line_color(win.log_view.document(), "[TX]") == log_foreground(TX_COLOR).name()
    win.shutdown()
    writer.close()


def test_alert_rule_overrides_at_color(qtbot, tmp_path):
    """告警规则优先级高于 AT 着色：命中规则行用规则色"""
    from aibox.core.alert import AlertEngine

    alert = AlertEngine(rules=[{"pattern": "OK", "color": "#8E44AD"}])
    win, fake, writer, cfg = _build(qtbot, tmp_path, alert=alert)
    win.chk_at.setChecked(True)
    win._on_data(b"OK\r\n")
    win._flush_to_view()
    assert _line_color(win.log_view.document(), "OK") == log_foreground("#8E44AD").name()
    win.shutdown()
    writer.close()


def test_at_mode_persisted(qtbot, tmp_path):
    """AT 勾选状态持久化到 config.json，重启恢复"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.chk_at.setChecked(True)
    win._save_settings()
    win.shutdown()
    writer.close()

    win2, fake2, writer2, cfg2 = _build(qtbot, tmp_path)
    assert win2.chk_at.isChecked()
    win2.shutdown()
    writer2.close()
