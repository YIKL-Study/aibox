"""告警规则测试 —— T4-1 验证标准（AC-015）"""
from datetime import datetime

from aibox.core.alert import AlertEngine
from aibox.core.config import ConfigStore
from aibox.core.log_writer import LogWriter


def test_match_returns_hit_rules():
    """配置 HardFault → 含该词的行命中，无该词不命中（T4-1，AC-015）"""
    eng = AlertEngine(rules=["HardFault", "Error"])
    assert eng.match("HardFault at 0x08001234") == ["HardFault"]
    assert eng.match("Error: timeout") == ["Error"]
    assert eng.match("init ok") == []


def test_case_insensitive_match():
    """关键词大小写不敏感（T4-1）"""
    eng = AlertEngine(rules=["error"])
    assert eng.match("ERROR: fail") == ["error"]


def test_empty_rules_never_match():
    """无规则 → 永不命中（T4-1）"""
    eng = AlertEngine(rules=[])
    assert eng.match("HardFault") == []


def test_alert_count_increments():
    """连续命中 3 次 → 计数 3（T4-1，AC-015 计数提醒）"""
    eng = AlertEngine(rules=["Error"])
    eng.match("Error 1")
    eng.match("Error 2")
    eng.match("ok")
    eng.match("Error 3")
    assert eng.count == 3


def test_rules_persist_via_config(tmp_path):
    """规则存入 config.json 重启后仍生效（T4-1，AC-015）"""
    cfg = ConfigStore(tmp_path / "config.json")
    cfg.save({**cfg.load(), "alert_rules": ["Error"]})
    reloaded = cfg.load()
    eng = AlertEngine(rules=reloaded["alert_rules"])
    assert eng.match("Error here") == ["Error"]


def test_add_remove_rules():
    """添加规则后命中、删除规则后不命中（T4-1）"""
    eng = AlertEngine()
    eng.add_rule("BootError")
    assert eng.match("BootError occurred") == ["BootError"]
    eng.remove_rule("BootError")
    assert eng.match("BootError occurred") == []


def test_log_writer_line_is_alertable(tmp_path):
    """写入器产生的含关键词日志行可被规则命中（端到端：落盘→读取→告警）"""
    w = LogWriter(tmp_path)
    w.push("RX", "HardFault exception")
    w.close()
    log_file = tmp_path / ("serial_%s.log" % datetime.now().strftime("%Y%m%d"))
    line = log_file.read_text(encoding="utf-8")
    eng = AlertEngine(rules=["HardFault"])
    assert eng.match(line) != []
