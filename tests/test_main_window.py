"""日志显示区测试 —— T1-3 验证标准（pytest-qt 驱动真实控件）"""
import time
from datetime import datetime

from aibox.core.log_writer import LogWriter
from aibox.ui.main_window import MainWindow


class FastFakeSerial:
    """高速模拟串口：立即吐出预置数据块，供节流测试注入大量帧"""

    def __init__(self, chunks=None):
        self._chunks = list(chunks or [])
        self.is_open = True
        self.written = []
        self.fail_on_read = False  # 置 True 模拟设备断线

    def read(self, size=1):
        if self.fail_on_read:
            raise OSError("device disconnected")
        if self._chunks:
            return self._chunks.pop(0)
        time.sleep(0.001)
        return b""

    def write(self, data):
        self.written.append(bytes(data))
        return len(data)

    def close(self):
        self.is_open = False


def _build(qtbot, tmp_path, chunks):
    """构造注入了 mock 串口与写入器的主窗口"""
    fake = FastFakeSerial(chunks)
    writer = LogWriter(tmp_path)
    win = MainWindow(open_port_fn=lambda p, b, **kw: fake, writer=writer)
    qtbot.addWidget(win)
    win.show()
    win.handle_open()  # 直接触发打开（端口列表在测试中不重要）
    return win, fake, writer


def test_injected_data_appears_in_log_view(qtbot, tmp_path):
    """打开端口注入数据 → 日志区出现该文本（T1-3，AC-001）"""
    win, fake, writer = _build(qtbot, tmp_path, [b"hello\n", b"world\n"])
    qtbot.waitUntil(lambda: "world" in win.log_view.toPlainText(), timeout=3000)
    assert "hello" in win.log_view.toPlainText()
    win.shutdown()
    writer.close()


def test_refresh_is_throttled(qtbot, tmp_path):
    """注入 1000 帧 → 50ms 节流批量刷新，刷新次数远小于 1000（T1-3，AC-009）"""
    chunks = [b"msg %d\n" % i for i in range(1000)]
    win, fake, writer = _build(qtbot, tmp_path, chunks)
    # 等待全部 1000 帧显示完成
    qtbot.waitUntil(
        lambda: len(win.log_view.toPlainText().splitlines()) == 1000, timeout=15000
    )
    # 刷新（flush）次数应远小于 1000
    assert win.flush_count < 50, "flush 次数 %d 未体现节流" % win.flush_count
    win.shutdown()
    writer.close()


def test_same_batch_fully_written_to_file(qtbot, tmp_path):
    """UI 合并刷新的同时，文件仍全量落盘（T1-3，AC-014）"""
    chunks = [b"file %d\n" % i for i in range(200)]
    win, fake, writer = _build(qtbot, tmp_path, chunks)
    qtbot.waitUntil(
        lambda: len(win.log_view.toPlainText().splitlines()) == 200, timeout=10000
    )
    win.shutdown()
    writer.close()
    log_file = tmp_path / ("serial_%s.log" % datetime.now().strftime("%Y%m%d"))
    lines = log_file.read_text(encoding="utf-8").splitlines()
    # 批19 起：打开/关闭串口自动落 [SESSION] START/END 锚点，数据行仍须全量 200
    assert len([l for l in lines if "[SESSION]" not in l]) == 200
    assert any("[SESSION] START" in l for l in lines)
    assert any("[SESSION] END" in l for l in lines)
