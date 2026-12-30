"""工具箱导航应复用设备会话，并兼容既有配置。"""
from aibox.core.config import ConfigStore
from aibox.core.log_writer import LogWriter
from aibox.ui.main_window import MainWindow
from tests.test_main_window import FastFakeSerial


def test_home_links_and_navigation_share_pages(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    shell = win.toolbox
    assert shell.current_tool == "home"
    assert "aibox" in win.windowTitle()
    pages = [win.tabs.widget(i) for i in range(win.tabs.count())]
    for key, index in shell._indices.items():
        shell.home_buttons[key].click()
        assert shell.current_tool == key
        assert shell.stack.currentIndex() == 1
        assert win.tabs.currentWidget() is pages[index]
        shell.open_tool("home")
        assert shell.stack.currentIndex() == 0
    win.tabs.setCurrentIndex(2)
    assert shell.current_tool == "plot"
    win.shutdown()


def test_navigation_keeps_serial_logging_and_session(qtbot, tmp_path):
    fake = FastFakeSerial()
    writer = LogWriter(tmp_path / "logs")
    opened = []

    def open_port(*args, **kwargs):
        opened.append(args)
        return fake

    win = MainWindow(open_port_fn=open_port, writer=writer)
    qtbot.addWidget(win)
    try:
        win.handle_open()
        reader = win._reader
        for key in ("plot", "network", "flash", "settings", "home", "serial"):
            win.toolbox.open_tool(key)
            assert win._reader is reader
            assert fake.is_open
        fake._chunks.append(b"navigation-alive\n")
        qtbot.waitUntil(lambda: "navigation-alive" in win.log_view.toPlainText())
        assert len(opened) == 1
    finally:
        win.shutdown()
        writer.close()
    assert not fake.is_open
    assert "navigation-alive" in "".join(p.read_text() for p in (tmp_path / "logs").glob("*.log"))


def test_legacy_configuration_roundtrip(qtbot, tmp_path):
    cfg = ConfigStore(tmp_path / "config.json")
    cfg.save({"port": "TEST_PORT", "baud": 57600, "custom_extension": {"keep": True},
              "ui": {"timestamp": True, "assist_addr": "127.0.0.1:9000"}})
    win = MainWindow(cfg=cfg)
    qtbot.addWidget(win)
    assert win.port_box.currentText() == "TEST_PORT"
    assert win.baud_box.currentText() == "57600"
    assert win.chk_timestamp.isChecked()
    assert win.assist_addr_edit.text() == "127.0.0.1:9000"
    win.toolbox.open_tool("network")
    win.close()
    saved = cfg.load()
    assert saved["custom_extension"] == {"keep": True}
    assert saved["port"] == "TEST_PORT"
