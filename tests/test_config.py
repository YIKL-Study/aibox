"""配置读写模块测试 —— T0-1 验证标准"""
import json

from aibox.core.config import DEFAULT_CONFIG, ConfigStore


def test_roundtrip_returns_same_data(tmp_path):
    """写入配置后重新读取，内容完全一致（T0-1）"""
    store = ConfigStore(tmp_path / "config.json")
    data = {"port": "COM3", "baud": 115200}
    store.save(data)
    assert store.load() == data


def test_missing_file_returns_default(tmp_path):
    """文件不存在 → 返回默认配置，不抛异常（T0-1）"""
    store = ConfigStore(tmp_path / "config.json")
    assert store.load() == DEFAULT_CONFIG


def test_invalid_json_returns_default(tmp_path):
    """非法 JSON（截断文件）→ 返回默认配置，不抛异常（T0-1）"""
    path = tmp_path / "config.json"
    path.write_text('{"port": "COM3', encoding="utf-8")
    store = ConfigStore(path)
    assert store.load() == DEFAULT_CONFIG


def test_first_save_creates_file(tmp_path):
    """文件不存在时可首次写入（T0-1）"""
    path = tmp_path / "config.json"
    store = ConfigStore(path)
    store.save({"port": "COM5"})
    assert json.loads(path.read_text(encoding="utf-8")) == {"port": "COM5"}


def test_default_config_shape():
    """默认配置包含端口/波特率/告警规则字段（技术方案 §3.4/§4.4）"""
    assert DEFAULT_CONFIG["port"] == ""
    assert DEFAULT_CONFIG["baud"] == 115200
    assert isinstance(DEFAULT_CONFIG["alert_rules"], list)
