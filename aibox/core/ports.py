"""系统串口枚举：供 UI 刷新按钮与自动化使用（刷新串口功能）。

双来源合并：
1. pyserial SetupAPI 枚举（带友好名，物理串口/多数虚拟串口）
2. 注册表 DEVICEMAP\\SERIALCOMM（sscom 等工具采用的方式，VSPD 等虚拟串口兜底）

枚举失败（驱动异常等）返回空列表，保证刷新按钮不会因底层异常崩溃。
"""
import re

import serial.tools.list_ports as _lp

try:  # winreg 仅 Windows 可用；非 Windows 平台优雅降级
    import winreg as _winreg
except ImportError:  # pragma: no cover - Linux/CI 环境
    _winreg = None

_SERIALCOMM = r"HARDWARE\DEVICEMAP\SERIALCOMM"


def _serialcomm_ports():
    """从注册表 SERIALCOMM 枚举 COM 口（VSPD 等虚拟串口的兜底来源）

    - 读 HKLM\\HARDWARE\\DEVICEMAP\\SERIALCOMM 全部值名（值数据即 COMx）
    - 非 Windows / 读失败返回空列表
    """
    if _winreg is None:
        return []
    out = []
    try:
        with _winreg.OpenKey(_winreg.HKEY_LOCAL_MACHINE, _SERIALCOMM) as key:
            for i in range(_winreg.QueryInfoKey(key)[1]):  # 值数量
                try:
                    name = _winreg.QueryValueEx(key, _winreg.EnumValue(key, i)[0])[0]
                except OSError:
                    continue
                if isinstance(name, str) and name not in out:
                    out.append(name)
    except OSError:
        return []
    return out


def _sort_key(name):
    """自然排序：COM2 < COM10（按数字段比较，避免字典序 COM10 排在 COM2 前）"""
    parts = re.split(r"(\d+)", name)
    return [int(p) if p.isdigit() else p for p in parts]


def list_ports():
    """枚举当前系统可用串口，返回设备名列表（如 ['COM3', 'COM7']）

    - 双来源合并去重：SetupAPI + 注册表 SERIALCOMM（虚拟串口兜底）
    - 自然排序输出
    - 枚举失败返回空列表（不抛异常，UI 刷新更稳健）
    """
    seen = []
    try:
        infos = _lp.comports()
        for info in infos:
            dev = getattr(info, "device", "") or ""
            if dev and dev not in seen:
                seen.append(dev)
    except Exception:
        pass  # SetupAPI 失败仍有注册表来源
    for dev in _serialcomm_ports():
        if dev not in seen:
            seen.append(dev)
    try:
        return sorted(seen, key=_sort_key)
    except TypeError:  # 异常混合类型兜底（理论上不会发生）
        return sorted(seen)
