"""批12 功能①：实时曲线绘图（第四标签页）

覆盖：曲线数据模型（正则提取/多捕获组/命名组/非数值跳过/500点上限/清空）、
非法规则报错、曲线标签页 UI（启停/清除）、RX 行实时接入（仅运行时接收）、
提取规则持久化到 config.json。
"""

import pytest

from aibox.core.config import ConfigStore
from aibox.core.log_writer import LogWriter
from aibox.core.plot_model import PlotModel
from tests.test_main_window import FastFakeSerial


def _build(qtbot, tmp_path):
    """构造注入 fake 串口/写入器/配置的主窗口"""
    fake = FastFakeSerial()
    writer = LogWriter(tmp_path)
    cfg = ConfigStore(tmp_path / "config.json")
    from aibox.ui.main_window import MainWindow

    win = MainWindow(open_port_fn=lambda p, b, **kw: fake, writer=writer, cfg=cfg)
    qtbot.addWidget(win)
    win.show()
    return win, fake, writer, cfg


# ---- 纯逻辑：曲线数据模型 ----

def test_extract_single_group():
    """单捕获组：一行一个通道，命中返回该组数值"""
    m = PlotModel()
    m.set_pattern(r"temp=(-?\d+\.?\d*)")
    assert m.feed_line("temp=25.5") == [25.5]
    assert m.feed_line("no match here") == []


def test_extract_multiple_groups():
    """多捕获组：一行多通道（温度+湿度）"""
    m = PlotModel()
    m.set_pattern(r"T=(\d+\.?\d*) H=(\d+\.?\d*)")
    assert m.feed_line("T=25.5 H=60") == [25.5, 60.0]


def test_named_groups_channel_names():
    """命名捕获组作为通道名，未命名组依次为 ch1/ch2…"""
    m = PlotModel()
    m.set_pattern(r"T=(?P<temp>\d+) H=(?P<humi>\d+)")
    m.feed_line("T=1 H=2")
    assert list(m.channels) == ["temp", "humi"]

    m2 = PlotModel()
    m2.set_pattern(r"(\d+) (\d+)")
    m2.feed_line("3 4")
    assert list(m2.channels) == ["ch1", "ch2"]


def test_non_numeric_capture_skipped():
    """捕获组内容非数值时该行跳过，不产生数据点也不抛异常"""
    m = PlotModel()
    m.set_pattern(r"val=(\w+)")
    assert m.feed_line("val=abc") == []
    assert m.feed_line("val=12") == [12.0]


def test_invalid_pattern_raises():
    """非法正则 → ValueError，模型保持无规则状态"""
    m = PlotModel()
    with pytest.raises(ValueError):
        m.set_pattern(r"temp=([unclosed")
    assert m.pattern_text == ""


def test_max_points_eviction():
    """每通道只保留最近 500 点，超限自动丢最旧"""
    m = PlotModel()
    m.set_pattern(r"v=(\d+)")
    for i in range(505):
        m.feed_line("v=%d" % i)
    ch = m.channels["ch1"]
    assert len(ch) == 500
    assert ch[0] == 5      # 0~4 已被挤出
    assert ch[-1] == 504


def test_clear_channels():
    """clear 清空全部通道数据（启停不断数据，规则变更重置）"""
    m = PlotModel()
    m.set_pattern(r"v=(\d+)")
    m.feed_line("v=1")
    m.clear()
    assert len(m.channels["ch1"]) == 0


def test_pattern_change_resets_channels():
    """规则变更后通道结构重建（旧通道/旧数据不复用）"""
    m = PlotModel()
    m.set_pattern(r"a=(\d+)")
    m.feed_line("a=1")
    m.set_pattern(r"b=(\d+) c=(\d+)")
    assert list(m.channels) == ["ch1", "ch2"]  # 未命名组依次编号
    assert all(len(d) == 0 for d in m.channels.values())


# ---- UI：曲线标签页与实时接入 ----

def test_plot_tab_exists(qtbot, tmp_path):
    """主窗口含"曲线"标签页，含规则输入/启停/清除/绘图/使用说明控件"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    tabs = [win.tabs.tabText(i) for i in range(win.tabs.count())]
    assert "曲线" in tabs
    assert win.plot_pattern_edit is not None
    assert win.btn_plot_toggle.text() == "启动"
    assert win.btn_plot_clear is not None
    assert win.plot_view is not None
    assert "捕获组" in win.plot_help_label.text()  # 正则写法说明常驻
    win.shutdown()
    writer.close()


def test_plot_live_feed_appends_points(qtbot, tmp_path):
    """启动后 RX 行命中规则 → 曲线模型追加数据点"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.plot_pattern_edit.setText(r"temp=(\d+\.?\d*)")
    win.btn_plot_toggle.click()
    win._on_data(b"temp=25.5\r\n")
    win._flush_to_view()
    assert list(win._plot_model.channels["ch1"]) == [25.5]
    win.shutdown()
    writer.close()


def test_plot_disabled_no_points(qtbot, tmp_path):
    """未启动时 RX 数据不进曲线（回归保护：不勾选无副作用）"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.plot_pattern_edit.setText(r"temp=(\d+\.?\d*)")
    win._on_data(b"temp=25.5\r\n")
    win._flush_to_view()
    assert sum(len(d) for d in win._plot_model.channels.values()) == 0
    win.shutdown()
    writer.close()


def test_plot_toggle_stop_keeps_data(qtbot, tmp_path):
    """停止后不再追加新点，但已收集数据保留（供查看）"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.plot_pattern_edit.setText(r"v=(\d+)")
    win.btn_plot_toggle.click()
    win._on_data(b"v=1\r\n")
    win._flush_to_view()
    win.btn_plot_toggle.click()
    assert win.btn_plot_toggle.text() == "启动"
    win._on_data(b"v=2\r\n")
    win._flush_to_view()
    assert list(win._plot_model.channels["ch1"]) == [1.0]
    win.shutdown()
    writer.close()


def test_plot_clear_button(qtbot, tmp_path):
    """清除按钮：模型数据清空且运行状态不变"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.plot_pattern_edit.setText(r"v=(\d+)")
    win.btn_plot_toggle.click()
    win._on_data(b"v=1\r\n")
    win._flush_to_view()
    win.btn_plot_clear.click()
    assert len(win._plot_model.channels["ch1"]) == 0
    assert win.btn_plot_toggle.text() == "停止"  # 仍在运行
    win.shutdown()
    writer.close()


def test_plot_invalid_pattern_rejected(qtbot, tmp_path):
    """非法规则启动 → 不进入运行状态，状态栏提示"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.plot_pattern_edit.setText(r"temp=([bad")
    win.btn_plot_toggle.click()
    assert win.btn_plot_toggle.text() == "启动"
    win.shutdown()
    writer.close()


def test_plot_tx_lines_not_plotted(qtbot, tmp_path):
    """TX 行（用户发送回显）不参与曲线提取，仅 RX"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.handle_open()
    win.plot_pattern_edit.setText(r"v=(\d+)")
    win.btn_plot_toggle.click()
    win.send_input.setPlainText("v=99")
    win.handle_send()
    qtbot.waitUntil(lambda: win._tx_pending == 0)
    win._flush_to_view()
    assert len(win._plot_model.channels["ch1"]) == 0
    win.shutdown()
    writer.close()


def test_plot_pattern_persisted(qtbot, tmp_path):
    """提取规则持久化到 config.json，重启后恢复"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.plot_pattern_edit.setText(r"temp=(\d+\.?\d*)")
    win._save_settings()
    win.shutdown()
    writer.close()

    win2, fake2, writer2, cfg2 = _build(qtbot, tmp_path)
    assert win2.plot_pattern_edit.text() == r"temp=(\d+\.?\d*)"
    win2.shutdown()
    writer2.close()
