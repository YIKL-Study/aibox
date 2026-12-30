"""告警规则与磁盘清理配置区测试：界面可设置规则颜色与清理上限（批6）"""
from datetime import datetime

from aibox.core.alert import AlertEngine
from aibox.core.config import ConfigStore
from aibox.core.log_writer import LogWriter
from aibox.ui.main_window import MainWindow
from tests.test_main_window import FastFakeSerial


def _build(qtbot, tmp_path, alert=None, cfg=None):
    """构造注入 mock 串口与写入器的主窗口"""
    fake = FastFakeSerial()
    writer = LogWriter(tmp_path)
    win = MainWindow(
        open_port_fn=lambda p, b, **kw: fake,
        writer=writer,
        alert=alert,
        cfg=cfg,
    )
    qtbot.addWidget(win)
    win.show()
    return win, writer


# ---- 告警规则配置 ----

def test_alert_rule_widgets_present(qtbot, tmp_path):
    """界面存在告警规则配置：关键词输入、颜色选择、添加/删除按钮（批6）"""
    win, writer = _build(qtbot, tmp_path)
    assert win.alert_pattern_edit is not None
    assert win.alert_color_box is not None
    assert win.btn_add_alert is not None
    assert win.btn_del_alert is not None
    # 颜色至少 7 种可选（批7）
    assert win.alert_color_box.count() >= 7
    win.shutdown()
    writer.close()


def test_add_alert_rule_makes_error_red(qtbot, tmp_path):
    """添加规则 Error → 含 Error 的日志行按所选颜色高亮（默认红）"""
    alert = AlertEngine()
    win, writer = _build(qtbot, tmp_path, alert=alert)
    win.alert_pattern_edit.setText("Error")
    win.btn_add_alert.click()
    assert alert.match_color("Error: boom")[1] == "#C0392B"  # 默认红
    win.shutdown()
    writer.close()


def test_add_alert_rule_with_custom_color(qtbot, tmp_path):
    """添加规则并选蓝色 → match_color 返回所选蓝色（颜色可自定义）"""
    alert = AlertEngine()
    win, writer = _build(qtbot, tmp_path, alert=alert)
    win.alert_pattern_edit.setText("warn")
    win.alert_color_box.setCurrentText("蓝")
    win.btn_add_alert.click()
    hits, color = alert.match_color("WARN: low battery")
    assert hits == ["warn"]
    assert color == "#2980B9"
    win.shutdown()
    writer.close()


def test_delete_alert_rule(qtbot, tmp_path):
    """从列表选中规则点删除 → 引擎不再命中"""
    alert = AlertEngine(rules=["Error"])
    win, writer = _build(qtbot, tmp_path, alert=alert)
    win.alert_rule_list.setCurrentRow(0)
    win.btn_del_alert.click()
    assert alert.match("Error here") == []
    win.shutdown()
    writer.close()


def test_alert_colors_offer_at_least_seven(qtbot, tmp_path):
    """告警颜色下拉至少 7 种可选，且各规则映射到不同 hex 颜色（批7）"""
    from aibox.ui.main_window import ALERT_COLORS
    assert len(ALERT_COLORS) >= 7
    assert len(set(ALERT_COLORS.values())) == len(ALERT_COLORS), "颜色值不应重复"
    # 每种颜色都能作为规则色添加并生效
    alert = AlertEngine()
    win, writer = _build(qtbot, tmp_path, alert=alert)
    name = list(ALERT_COLORS)[-1]  # 新增的第 7 色（青）
    win.alert_pattern_edit.setText("latency")
    win.alert_color_box.setCurrentText(name)
    win.btn_add_alert.click()
    hits, color = alert.match_color("latency spike")
    assert hits == ["latency"]
    assert color == ALERT_COLORS[name]
    win.shutdown()
    writer.close()


def test_alert_rules_persist_on_close(qtbot, tmp_path):
    """添加规则后关闭窗口 → alert_rules 写入 config.json，重启可恢复"""
    cfg = ConfigStore(tmp_path / "config.json")
    alert = AlertEngine()
    win, writer = _build(qtbot, tmp_path, alert=alert, cfg=cfg)
    win.alert_pattern_edit.setText("HardFault")
    win.alert_color_box.setCurrentText("紫")
    win.btn_add_alert.click()
    win.close()
    saved = cfg.load()
    rules = saved.get("alert_rules", [])
    assert {"pattern": "HardFault", "color": "#8E44AD"} in rules
    writer.close()


# ---- 运行中动态更新清理上限（LogWriter 核心能力，批6 界面入口移除后保留此能力）----

def test_update_limits_cleans_now(tmp_path):
    """写入器运行中更新总量上限 → 立即清理超限历史文件（应用按钮即时生效）"""
    old_file = tmp_path / "serial_20200101.log"
    old_file.write_text("x" * 3000, encoding="utf-8")
    w = LogWriter(tmp_path, max_total_bytes=None)
    w.update_limits(max_total_bytes=1000)  # 总量上限 1KB < 3KB
    assert not old_file.exists(), "运行中更新上限未立即清理"
    w.close()
