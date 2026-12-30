"""Flasher 抽象层与注册表（T5-1，🔒 关键骨架，AC-023）。

任何烧录器（DAPLink、后续 ST-Link）都实现本抽象：
- list_probes()：枚举已连接探头（AC-021 前置）
- detect()：探测已连接探头与目标芯片，返回信息 dict（AC-018）
- validate()：烧录前校验固件格式与容量（AC-022）
- flash(firmware_path, progress)：擦写固件，可选进度回调 0-100（AC-019）

通过 register_flasher 注册后，get_flasher 按 name 取实例，
UI 与 CLI 的"选烧录器 → 检测 → 烧录"路径对所有烧录器保持一致（AC-023）。
"""
from abc import ABC, abstractmethod


class Flasher(ABC):
    """烧录器抽象基类：子类必须提供 name 与两个操作"""

    # 烧录器标识（注册表键与 UI 显示名）
    name = ""

    @abstractmethod
    def list_probes(self):
        """枚举已连接探头：返回描述列表（空=未连接）（AC-021 前置）"""

    @abstractmethod
    def detect(self):
        """探测芯片：返回 {"probe":..., "chip":..., "core":..., "flash_size":...}（AC-018）"""

    @abstractmethod
    def validate(self, firmware_path):
        """烧录前校验固件：格式错误/超容量抛 ValueError（AC-022），通过则返回字节数"""

    @abstractmethod
    def flash(self, firmware_path, progress=None):
        """烧录固件：progress(int 0-100) 可选进度回调，返回成功与否（AC-019）"""


# 模块级注册表：name → Flasher 子类
_REGISTRY = {}


def register_flasher(cls):
    """注册一个 Flasher 子类（按 name），返回该类以便装饰器用法"""
    if not issubclass(cls, Flasher):
        raise TypeError("%s 不是 Flasher 子类" % cls.__name__)
    if not getattr(cls, "name", ""):
        raise ValueError("Flasher 子类必须定义非空 name")
    _REGISTRY[cls.name] = cls
    return cls


def get_flasher(name):
    """按 name 取烧录器实例；未注册时报错并列出可用项（AC-023）"""
    if name not in _REGISTRY:
        available = ", ".join(sorted(_REGISTRY)) or "（无）"
        raise ValueError("未知烧录器 %r，可用: %s" % (name, available))
    return _REGISTRY[name]()


def list_flashers():
    """列出所有已注册烧录器名称（UI 选择框数据源，AC-023）"""
    return sorted(_REGISTRY)
