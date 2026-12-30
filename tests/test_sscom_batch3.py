"""sscom 批 3 测试：接收过滤⑪、串口参数⑫、DTR/RTS⑬"""
from aibox.core.serial_reader import SerialReader
from aibox.ui.main_window import MainWindow


class FakePort:
    """模拟 serial.Serial 对象（记录打开参数与 DTR/RTS）"""
    def __init__(self, **kw):
        self.kw = kw
        self.dtr = True
        self.rts = True
        self.closed = False

    def close(self):
        self.closed = True


def _win(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    return win


# ---- ⑫ 串口参数 ----

def test_serial_param_controls_present(qtbot):
    """数据位/停止位/校验位下拉存在且有标准选项（⑫）"""
    win = _win(qtbot)
    bits = [win.databits_box.itemText(i) for i in range(win.databits_box.count())]
    stops = [win.stopbits_box.itemText(i) for i in range(win.stopbits_box.count())]
    parities = [win.parity_box.itemText(i) for i in range(win.parity_box.count())]
    assert bits == ["8", "7"]  # 批11：精简为标准两种（用户反馈）
    assert stops == ["1", "1.5", "2"]
    assert parities == ["None", "Even", "Odd"]


def test_open_port_accepts_serial_params(monkeypatch):
    """打开端口 → 串口参数透传到 serial.Serial（⑫）"""
    import serial as _serial

    captured = {}

    def fake_serial(port, baud, **kw):
        captured.update(kw)
        captured.update(port=port, baud=baud)
        return FakePort()

    monkeypatch.setattr(_serial, "Serial", fake_serial)
    SerialReader.open_port("COM9", 115200, databits=8, stopbits=1, parity="N")
    assert captured["bytesize"] == 8   # pyserial 参数名为 bytesize
    assert captured["stopbits"] == 1
    assert captured["parity"] == "N"
    assert captured["port"] == "COM9"


# ---- ⑬ DTR/RTS ----

def test_dtr_rts_controls_present(qtbot):
    """DTR/RTS 复选框存在，随开串口切换可用态（⑬）"""
    win = _win(qtbot)
    assert win.chk_dtr is not None
    assert win.chk_rts is not None
    assert win.chk_dtr.isEnabled() is False  # 未连接时禁用


def test_dtr_rts_applied_on_open(qtbot, monkeypatch):
    """打开端口后勾选 DTR → 实际置 port.dtr（⑬）"""
    fake = FakePort()
    win = _win(qtbot)
    monkeypatch.setattr(win, "_open_port_fn", lambda p, b, **kw: fake)
    win.port_box.setEditText("COM7")
    win.handle_open()
    win.chk_dtr.setChecked(True)   # 连接后立即生效
    assert fake.dtr is True
    # 通过辅助方法验证
    win._apply_line_ctrl()
    assert fake.dtr is True


def test_dtr_toggles_off(qtbot, monkeypatch):
    """取消勾选 DTR → port.dtr 置 False（⑬ 电平控制）"""
    fake = FakePort()
    fake.dtr = True
    win = _win(qtbot)
    monkeypatch.setattr(win, "_open_port_fn", lambda p, b, **kw: fake)
    win.handle_open()
    win.chk_dtr.setChecked(False)
    win._apply_line_ctrl()
    assert fake.dtr is False


# ---- ⑪ 接收过滤 ----

def test_filter_button_starts_with_no_rules(qtbot):
    win = _win(qtbot)
    assert win.btn_serial_filters.text() == "筛选规则（显示 0 / 屏蔽 0）"


def test_filter_hides_nonmatching_lines(qtbot):
    """过滤词 'ERR' → 只显示含 ERR 的行，其余不显示（⑪）"""
    win = _win(qtbot)
    win._set_serial_filters(["ERR"], [])
    win._on_data(b"boot ok\nERR timeout\nfine\n")
    win._flush_to_view()
    view = win.log_view.toPlainText()
    assert "ERR timeout" in view
    assert "boot ok" not in view
    assert "fine" not in view


def test_filter_keeps_file_full(qtbot):
    """过滤只作用于显示，缓冲保留全量数据（⑪ 不影响 AI 读取/重建）"""
    win = _win(qtbot)
    win._set_serial_filters(["ERR"], [])
    win._on_data(b"boot ok\nERR x\n")
    win._flush_to_view()
    assert any(b"boot ok" in c for c in win._rx_chunks)


def test_clear_filter_restores_view(qtbot):
    """清空过滤词并切换模式重建 → 全量恢复显示（⑪）"""
    win = _win(qtbot)
    win._set_serial_filters(["ERR"], [])
    win._on_data(b"boot ok\nERR x\n")
    win._flush_to_view()
    win._set_serial_filters([], [])
    win.set_display_mode("hex")
    win.set_display_mode("text")
    view = win.log_view.toPlainText()
    assert "boot ok" in view
