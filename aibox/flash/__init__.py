"""flash 包：烧录器抽象层与 DAPLink 实现

导入时自动注册已实现的烧录器（@register_flasher），
使 get_flasher('daplink') 在仅导入包时即可用（AC-023）。
"""
from aibox.flash.base import Flasher, get_flasher, list_flashers, register_flasher
from aibox.flash import daplink  # noqa: F401  导入即注册
from aibox.flash import uart  # noqa: F401  导入即注册（ymodem/xmodem 串口烧录器）
