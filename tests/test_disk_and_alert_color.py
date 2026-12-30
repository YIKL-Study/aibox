"""批 5 测试：磁盘三策略（轮转/按天清理/总量上限）+ 告警规则配色"""
from datetime import datetime, timedelta

from aibox.core.alert import AlertEngine
from aibox.core.config import ConfigStore
from aibox.core.log_writer import LogWriter

TODAY = datetime.now().strftime("%Y%m%d")


def test_rotation_by_size(tmp_path):
    """单文件超限 → 自动切到 _002 文件（轮转）"""
    # 1KB = 1024 字节上限，写入大块数据触发轮转
    w = LogWriter(tmp_path, max_file_bytes=1024)
    for i in range(200):
        w.push("RX", "x" * 100)
    w.close()
    files = sorted(tmp_path.glob("serial_*.log"))
    assert len(files) >= 2, "应轮转出多个文件"
    # 每个文件都不应超过上限太多（留一行余量）
    for f in files:
        assert f.stat().st_size <= 1024 + 200


def test_rotation_filename_pattern(tmp_path):
    """轮转文件命名：serial_日期.log、serial_日期_002.log 顺序递增（AI read 仍可 glob 读取）"""
    w = LogWriter(tmp_path, max_file_bytes=512)
    for i in range(100):
        w.push("RX", "y" * 100)
    w.close()
    names = sorted(f.name for f in tmp_path.glob("serial_*.log"))
    assert names[0] == "serial_%s.log" % TODAY
    assert all(TODAY in n for n in names)


def test_total_limit_deletes_oldest(tmp_path):
    """总量超上限 → 删最旧文件（总量封顶）"""
    # 先造 3 个历史文件
    old1 = tmp_path / "serial_20200101.log"
    old2 = tmp_path / "serial_20200102.log"
    old1.write_text("a" * 2000, encoding="utf-8")
    old2.write_text("b" * 2000, encoding="utf-8")
    w = LogWriter(tmp_path, max_total_bytes=3000)
    w.push("RX", "hello")
    w.close()
    # 总量 3000 限制下，最旧的 old1 应被删
    assert not old1.exists()
    assert old2.exists()


def test_days_cleanup_on_start(tmp_path):
    """超保留天数的旧文件启动时删除"""
    stale = tmp_path / ("serial_%s.log" % (
        (datetime.now() - timedelta(days=10)).strftime("%Y%m%d")
    ))
    stale.write_text("old", encoding="utf-8")
    fresh = tmp_path / ("serial_%s.log" % TODAY)
    fresh.write_text("new", encoding="utf-8")
    w = LogWriter(tmp_path, keep_days=7)
    w.push("RX", "hello")
    w.close()
    assert not stale.exists()
    assert fresh.exists()


def test_defaults_keep_everything(tmp_path):
    """未配置策略 → 不轮转不清理（默认不限制，兼容旧行为）"""
    w = LogWriter(tmp_path)
    for i in range(50):
        w.push("RX", "z" * 100)
    w.close()
    files = list(tmp_path.glob("serial_*.log"))
    assert len(files) == 1


# ---- 告警规则配色 ----

def test_rule_with_color_returns_color():
    """dict 规则 {pattern, color} → 命中返回该行的显示色"""
    eng = AlertEngine(rules=[{"pattern": "Error", "color": "#C0392B"}])
    hits, color = eng.match_color("Error: timeout")
    assert hits == ["Error"]
    assert color == "#C0392B"


def test_string_rule_default_red():
    """字符串规则保持兼容 → 默认红色（AC-015 不回退）"""
    eng = AlertEngine(rules=["HardFault"])
    hits, color = eng.match_color("HardFault at PC")
    assert hits == ["HardFault"]
    assert color == "#C0392B"


def test_first_hit_rule_color_wins():
    """多规则命中 → 返回第一条命中的颜色"""
    eng = AlertEngine(rules=[
        {"pattern": "Error", "color": "#C0392B"},
        {"pattern": "timeout", "color": "#2980B9"},
    ])
    hits, color = eng.match_color("Error timeout")
    assert hits == ["Error", "timeout"]
    assert color == "#C0392B"  # 第一条


def test_mixed_rules_coexist():
    """字符串与 dict 规则混用不冲突"""
    eng = AlertEngine(rules=["Info", {"pattern": "Error", "color": "#E67E22"}])
    assert eng.match_color("Info boot")[1] == "#C0392B"     # 字符串→默认红
    assert eng.match_color("Error x")[1] == "#E67E22"       # dict→自定义色


def test_legacy_match_still_returns_hits_only():
    """旧接口 match() 仍返回命中列表（不破坏既有调用方）"""
    eng = AlertEngine(rules=["Error"])
    assert eng.match("Error here") == ["Error"]


def test_color_rules_persist_via_config(tmp_path):
    """配色规则存 config.json 重启后仍生效"""
    cfg = ConfigStore(tmp_path / "c.json")
    cfg.save({**cfg.load(), "alert_rules": [{"pattern": "Warn", "color": "#F39C12"}]})
    reloaded = cfg.load()
    eng = AlertEngine(rules=reloaded["alert_rules"])
    assert eng.match_color("Warn high temp")[1] == "#F39C12"
