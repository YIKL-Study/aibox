"""批14 功能B（UI 集成）：串口页"网络转发"分组框

启动/停止切换、未连串口启动提示、串口 RX → 网络转发、网络 → 串口 TX 落盘与显示、
断开串口自动停止、模式/地址持久化。
"""

import json
import socket
import time

from PySide6.QtWidgets import QApplication

from aibox.core.config import ConfigStore
from aibox.core.log_query import query_lines
from aibox.core.log_writer import LogWriter
from tests.test_main_window import FastFakeSerial


def _pump(deadline_s=2.0):
    """轮询并处理 Qt 事件循环（跨线程信号排队投递需要）"""
    deadline = time.time() + deadline_s
    while time.time() < deadline:
        QApplication.processEvents()
        time.sleep(0.02)


def _free_port():
    """取一个空闲 TCP 端口避免测试间冲突"""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _build(qtbot, tmp_path):
    """构造已打开 fake 串口的主窗口"""
    fake = FastFakeSerial()
    writer = LogWriter(tmp_path)
    cfg = ConfigStore(tmp_path / "config.json")
    from aibox.ui.main_window import MainWindow

    win = MainWindow(
        open_port_fn=lambda p, b, **kw: fake, writer=writer, cfg=cfg
    )
    qtbot.addWidget(win)
    win.show()
    win.handle_open()
    return win, fake, writer, cfg


def test_forward_controls_default(qtbot, tmp_path):
    """串口页含转发分组：默认"关闭"模式、按钮文本"启动转发" """
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    assert win.forward_mode_box.currentText() == "关闭"
    assert win.forward_btn.text() == "启动转发"
    assert win.forward_mode_box.count() == 4  # 关闭/客户端/服务器/UDP
    win.shutdown()
    writer.close()


def test_forward_requires_open_port(qtbot, tmp_path):
    """串口未连接（shutdown 后 _sender 为 None）时点启动 → 状态栏提示且不启动"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.shutdown()  # 模拟串口未连接状态
    win.forward_mode_box.setCurrentText("TCP服务器")
    win.forward_addr_edit.setText("127.0.0.1:%d" % _free_port())
    win.handle_forward_toggle()
    assert "先打开串口" in win.statusBar().currentMessage()
    assert win.forward_btn.text() == "启动转发"
    writer.close()


def test_forward_rx_to_network(qtbot, tmp_path):
    """串口 RX 数据实时转发到已连接的网络客户端"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    port = _free_port()
    win.forward_mode_box.setCurrentText("TCP服务器")
    win.forward_addr_edit.setText("127.0.0.1:%d" % port)
    win.handle_forward_toggle()
    assert win.forward_btn.text() == "停止转发"
    try:
        cli = socket.create_connection(("127.0.0.1", port), timeout=2)
        time.sleep(0.3)
        win._on_data(b"serial data")
        win._flush_to_view()
        cli.settimeout(2)
        assert cli.recv(4096) == b"serial data"
        cli.close()
    finally:
        win.handle_forward_toggle()
    win.shutdown()
    writer.close()


def test_forward_net_to_serial_tx(qtbot, tmp_path):
    """网络来数据 → 写入串口（TX）+ 落盘 [TX] + UI 橙色 TX 行"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.handle_forward_toggle.__self__  # noqa: 引用避免 lint
    port = _free_port()
    win.forward_mode_box.setCurrentText("TCP服务器")
    win.forward_addr_edit.setText("127.0.0.1:%d" % port)
    win.handle_forward_toggle()
    try:
        cli = socket.create_connection(("127.0.0.1", port), timeout=2)
        time.sleep(0.3)
        cli.sendall(b"\x01\x02")
        # 信号跨线程排队 → 事件循环处理后再断言 fake 串口写出
        _pump()
        assert fake.written[-1] == b"\x01\x02"
        # 落盘为 [TX] 方向
        _pump()
        lines = query_lines(tmp_path, direction="TX")
        assert any("01 02" in l for l in lines)
        cli.close()
    finally:
        win.handle_forward_toggle()
    win.shutdown()
    writer.close()


def test_forward_disconnect_stops(qtbot, tmp_path):
    """串口断开 → 转发自动停止，按钮恢复"启动转发" """
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.forward_mode_box.setCurrentText("TCP服务器")
    win.forward_addr_edit.setText("127.0.0.1:%d" % _free_port())
    win.handle_forward_toggle()
    assert win.forward_btn.text() == "停止转发"
    win._handle_disconnected()
    assert win.forward_btn.text() == "启动转发"
    win.shutdown()
    writer.close()


def test_forward_settings_persisted(qtbot, tmp_path):
    """转发模式与地址持久化到 config.json，重启恢复"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.forward_mode_box.setCurrentText("UDP")
    win.forward_addr_edit.setText("192.168.1.5:9000")
    win._save_settings()
    win.shutdown()
    writer.close()

    data = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert data["ui"]["forward_mode"] == "UDP"
    assert data["ui"]["forward_addr"] == "192.168.1.5:9000"

    win2, fake2, writer2, cfg2 = _build(qtbot, tmp_path)
    assert win2.forward_mode_box.currentText() == "UDP"
    assert win2.forward_addr_edit.text() == "192.168.1.5:9000"
    win2.shutdown()
    writer2.close()
