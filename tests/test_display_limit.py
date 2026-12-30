"""行数上限与断线状态栏测试 —— T1-4 验证标准"""
import time
from datetime import datetime

from aibox.core.log_writer import LogWriter
from aibox.ui.main_window import MainWindow
from tests.test_main_window import FastFakeSerial

# 显示区行数上限（AC-010）
DISPLAY_MAX_LINES = 10000


def test_display_caps_at_10000_lines(tmp_path, qtbot):
    """显示 10001 行 → 显示区剩 10000 行且文件仍有 10001 行（T1-4，AC-010）"""
    total = DISPLAY_MAX_LINES + 1
    chunks = [b"line %d\n" % i for i in range(total)]
    fake = FastFakeSerial(chunks)
    writer = LogWriter(tmp_path)
    win = MainWindow(open_port_fn=lambda p, b, **kw: fake, writer=writer)
    qtbot.addWidget(win)
    win.show()
    win.handle_open()
    # 等待文件全量落盘（UI 无需等 10001 行全部上屏；批19 起含 SESSION 锚点行）
    log_file = tmp_path / ("serial_%s.log" % datetime.now().strftime("%Y%m%d"))
    qtbot.waitUntil(
        lambda: log_file.exists()
        and len(log_file.read_text(encoding="utf-8").splitlines()) >= total,
        timeout=30000,
    )
    # 等待 UI 显示达到上限
    qtbot.waitUntil(
        lambda: len(win.log_view.toPlainText().splitlines()) >= DISPLAY_MAX_LINES,
        timeout=30000,
    )
    # 显示区被截断到 10000 行
    assert len(win.log_view.toPlainText().splitlines()) <= DISPLAY_MAX_LINES
    # 文件仍为全量 10001 行（批19 起额外含 SESSION 锚点行，不计入数据行）
    data_lines = log_file.read_text(encoding="utf-8").splitlines()
    assert len([l for l in data_lines if "[SESSION]" not in l]) == total
    win.shutdown()
    writer.close()


def test_disconnect_updates_status_bar(tmp_path, qtbot):
    """断连信号 → 状态栏显示'连接断开'，主窗口存活（T1-4，AC-008）"""
    fake = FastFakeSerial()
    fake.fail_on_read = True  # 立即触发断线
    writer = LogWriter(tmp_path)
    win = MainWindow(open_port_fn=lambda p, b, **kw: fake, writer=writer)
    qtbot.addWidget(win)
    win.show()
    win.handle_open()
    assert "已连接" in win.statusBar().currentMessage()
    qtbot.waitUntil(lambda: "连接断开" in win.statusBar().currentMessage(), timeout=5000)
    # 主窗口存活、按钮恢复为"打开"
    assert win.isVisible()
    assert win.open_btn.text() == "打开"
    win.shutdown()
    writer.close()


def test_close_button_closes_port(tmp_path, qtbot):
    """打开后按钮变为'关闭'，再点击 → 端口关闭、读取线程停止、按钮复位（可再次打开）"""
    fake = FastFakeSerial()

    def open_fn(p, b, **kw):
        fake.is_open = True  # 模拟真实 open_port：每次打开都返回已打开的端口
        return fake

    writer = LogWriter(tmp_path)
    win = MainWindow(open_port_fn=open_fn, writer=writer)
    qtbot.addWidget(win)
    win.show()
    win.handle_open()
    assert win.open_btn.text() == "关闭"
    # 再次点击 → 走关闭分支
    win.open_btn.click()
    qtbot.waitUntil(lambda: win._serial_closing is None)
    assert fake.is_open is False, "端口未被关闭"
    assert win._reader is None, "读取线程未被清理"
    assert win._sender is None, "发送器未被清理"
    assert win.open_btn.text() == "打开"
    assert not win._flush_timer.isActive(), "flush 定时器未停止"
    # 关闭后可重新打开
    win.handle_open()
    assert win.open_btn.text() == "关闭"
    assert fake.is_open is True
    win.shutdown()
    writer.close()
