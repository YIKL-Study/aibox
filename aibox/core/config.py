"""配置持久化：读写 config.json（端口、波特率、告警规则等）。

容忍缺失与非法内容：文件不存在或 JSON 损坏时返回默认配置，
保证工具启动不因配置文件问题而失败（T0-1）。
"""
import json
from pathlib import Path

# 默认配置：端口未选、常见波特率、无告警规则
DEFAULT_CONFIG = {
    "port": "",
    "baud": 115200,
    "alert_rules": [],
}


class ConfigStore:
    """单个 config.json 文件的读写句柄"""

    def __init__(self, path):
        self.path = Path(path)

    def load(self):
        """读取配置；文件不存在或非法 JSON 时返回默认配置"""
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return dict(DEFAULT_CONFIG)

    def save(self, data):
        """写入配置（UTF-8），父目录不存在时自动创建"""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
