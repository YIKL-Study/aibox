"""UI 配置持久化测试：关闭/重开窗口后勾选项与串口参数保持（config.json）"""
from aibox.core.config import ConfigStore
from aibox.core.log_writer import LogWriter
from aibox.ui.main_window import MainWindow
from tests.test_main_window import FastFakeSerial


def _build(qtbot, tmp_path, cfg_path):
    """构造注入 mock 串口、写入器与配置存储的主窗口"""
    fake = FastFakeSerial()
    writer = LogWriter(tmp_path)
    cfg = ConfigStore(cfg_path)
    win = MainWindow(
        open_port_fn=lambda p, b, **kw: fake,
        writer=writer,
        cfg=cfg,
    )
    qtbot.addWidget(win)
    win.show()
    return win, fake, writer, cfg


def test_close_saves_display_options(qtbot, tmp_path):
    """勾选时间戳/行号后关闭窗口 → 选项写入 config.json（关闭保存配置）"""
    cfg_path = tmp_path / "config.json"
    win, fake, writer, cfg = _build(qtbot, tmp_path, cfg_path)
    win.chk_timestamp.setChecked(True)
    win.chk_lineno.setChecked(True)
    win.close()  # 模拟关闭窗口（触发 closeEvent 保存）
    saved = cfg.load()
    assert saved.get("ui", {}).get("timestamp") is True
    assert saved.get("ui", {}).get("lineno") is True
    writer.close()


def test_reopen_window_restores_options(qtbot, tmp_path):
    """上一会话保存了时间戳与串口参数 → 新窗口启动即恢复勾选（无需重复勾选）"""
    cfg_path = tmp_path / "config.json"
    # 第一个窗口：勾选时间戳、选 9600，关闭保存
    win1, fake1, writer1, cfg1 = _build(qtbot, tmp_path, cfg_path)
    win1.chk_timestamp.setChecked(True)
    win1.baud_box.setCurrentText("9600")
    win1.close()
    writer1.close()
    # 第二个窗口：模拟重启后加载
    win2, fake2, writer2, cfg2 = _build(qtbot, tmp_path, cfg_path)
    assert win2.chk_timestamp.isChecked() is True
    assert win2.baud_box.currentText() == "9600"
    win2.close()
    writer2.close()


def test_close_saves_send_and_display_settings(qtbot, tmp_path):
    """发送模式/自动回车/隐藏发送/字号/显示模式也随关闭持久化"""
    cfg_path = tmp_path / "config.json"
    win, fake, writer, cfg = _build(qtbot, tmp_path, cfg_path)
    win.send_mode_box.setCurrentText("HEX")
    win.crlf_box.setCurrentText("\\n")
    win.chk_hide_tx.setChecked(True)
    win.spin_font.setValue(14)
    win.display_mode_box.setCurrentText("HEX")
    win.close()
    ui = cfg.load().get("ui", {})
    assert ui.get("send_mode") == "HEX"
    assert ui.get("crlf") == "\\n"
    assert ui.get("hide_tx") is True
    assert ui.get("font_size") == 14
    assert ui.get("display_mode") == "hex"
    writer.close()
