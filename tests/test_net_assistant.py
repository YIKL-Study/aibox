"""批15：纯网络助手标签页（TCP 服务器 / TCP 客户端 / UDP，不碰串口）

复用 NetworkForwarder 三模式 socket 逻辑：连接/断开、收发区（文本/HEX 双向编码渲染）、
状态标签（含 tcp_server 已连客户端数）、模式/地址持久化。
"""

import json
import socket
import time

from PySide6.QtWidgets import QApplication

from aibox.core.config import ConfigStore
from tests.test_main_window import FastFakeSerial


def _free_port():
    """取一个空闲 TCP 端口避免测试间冲突"""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _build(qtbot, tmp_path):
    """构造主窗口（串口保持未连接：网络助手不依赖串口）"""
    fake = FastFakeSerial()
    writer = None  # 网络助手数据不落盘
    cfg = ConfigStore(tmp_path / "config.json")
    from aibox.ui.main_window import MainWindow

    win = MainWindow(
        open_port_fn=lambda p, b, **kw: fake, writer=writer, cfg=cfg
    )
    qtbot.addWidget(win)
    win.show()
    return win, fake, cfg


def _pump(s=1.5):
    """处理 Qt 事件循环（跨线程信号排队投递需要）"""
    deadline = time.time() + s
    while time.time() < deadline:
        QApplication.processEvents()
        time.sleep(0.02)


def test_assistant_tab_exists(qtbot, tmp_path):
    """存在"网络助手"标签页，含三模式下拉与连接按钮"""
    win, fake, cfg = _build(qtbot, tmp_path)
    tabs = [win.tabs.tabText(i) for i in range(win.tabs.count())]
    assert "网络助手" in tabs
    assert win.assist_mode_box.count() == 3
    assert win.assist_mode_box.currentText() == "TCP服务器"
    assert win.assist_btn.text() == "连接"
    win.shutdown()


def test_assistant_tcp_server_roundtrip(qtbot, tmp_path):
    """TCP服务器：客户端连入 → 助手发送文本到达客户端；客户端回包显示在收发区"""
    win, fake, cfg = _build(qtbot, tmp_path)
    port = _free_port()
    win.assist_addr_edit.setText("127.0.0.1:%d" % port)
    win.assist_btn.click()
    assert win.assist_btn.text() == "断开"
    try:
        cli = socket.create_connection(("127.0.0.1", port), timeout=2)
        _pump(0.5)
        win.assist_input.setText("hello net")
        win.assist_send_btn.click()
        cli.settimeout(2)
        assert cli.recv(4096) == b"hello net"
        cli.sendall(b"reply from client")
        _pump()
        assert "reply from client" in win.assist_view.toPlainText()
        cli.close()
    finally:
        win.assist_btn.click()
    assert win.assist_btn.text() == "连接"
    win.shutdown()


def test_assistant_hex_mode(qtbot, tmp_path):
    """HEX 收发模式：发送按 hex 解码字节，接收按 hex 渲染"""
    win, fake, cfg = _build(qtbot, tmp_path)
    port = _free_port()
    win.assist_mode_box.setCurrentText("TCP服务器")
    win.assist_addr_edit.setText("127.0.0.1:%d" % port)
    win.assist_hex_box.setChecked(True)
    win.assist_btn.click()
    try:
        cli = socket.create_connection(("127.0.0.1", port), timeout=2)
        _pump(0.5)
        win.assist_input.setText("01 02 aa")
        win.assist_send_btn.click()
        cli.settimeout(2)
        assert cli.recv(4096) == b"\x01\x02\xaa"
        cli.sendall(b"\x55\x66")
        _pump()
        assert "55 66" in win.assist_view.toPlainText()
        cli.close()
    finally:
        win.assist_btn.click()
    win.shutdown()


def test_assistant_udp_roundtrip(qtbot, tmp_path):
    """UDP 模式：助手发送到对端，对端回包显示"""
    win, fake, cfg = _build(qtbot, tmp_path)
    peer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    peer.bind(("127.0.0.1", 0))
    pport = peer.getsockname()[1]
    win.assist_mode_box.setCurrentText("UDP")
    win.assist_addr_edit.setText("127.0.0.1:%d" % pport)
    win.assist_btn.click()
    try:
        win.assist_input.setText("udp ping")
        win.assist_send_btn.click()
        peer.settimeout(2)
        data, addr = peer.recvfrom(4096)
        assert data == b"udp ping"
        peer.sendto(b"udp pong", addr)
        _pump()
        assert "udp pong" in win.assist_view.toPlainText()
    finally:
        win.assist_btn.click()
    win.shutdown()


def test_assistant_send_without_connect(qtbot, tmp_path):
    """未连接时点发送 → 状态栏提示且不崩溃"""
    win, fake, cfg = _build(qtbot, tmp_path)
    win.assist_input.setText("x")
    win.assist_send_btn.click()
    assert "未连接" in win.statusBar().currentMessage()
    win.shutdown()


def test_assistant_invalid_addr(qtbot, tmp_path):
    """非法地址连接 → 状态栏提示且不启动"""
    win, fake, cfg = _build(qtbot, tmp_path)
    win.assist_addr_edit.setText("bad-addr")
    win.assist_btn.click()
    assert "失败" in win.statusBar().currentMessage()
    assert win.assist_btn.text() == "连接"
    win.shutdown()


def test_assistant_settings_persisted(qtbot, tmp_path):
    """模式/地址/HEX 勾选持久化到 config.json，重启恢复"""
    win, fake, cfg = _build(qtbot, tmp_path)
    win.assist_mode_box.setCurrentText("UDP")
    win.assist_addr_edit.setText("192.168.1.8:6000")
    win.assist_hex_box.setChecked(True)
    win._save_settings()
    win.shutdown()

    data = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert data["ui"]["assist_mode"] == "UDP"
    assert data["ui"]["assist_addr"] == "192.168.1.8:6000"
    assert data["ui"]["assist_hex"] is True

    win2, fake2, cfg2 = _build(qtbot, tmp_path)
    assert win2.assist_mode_box.currentText() == "UDP"
    assert win2.assist_addr_edit.text() == "192.168.1.8:6000"
    assert win2.assist_hex_box.isChecked()
    win2.shutdown()
