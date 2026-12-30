"""共享界面常量、主题和发送编辑框。"""
from functools import lru_cache
from pathlib import Path

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QPlainTextEdit

from aibox.ui.theme import DARK, LIGHT, apply_workbench_theme, configure_workbench_application

def network_status(link):
    """Use the listener count only for servers. UDP has no connected peer."""
    if link.mode == 'tcp_server':
        count = link.status()['clients']
        return f'监听中 · {count} 个客户端', 'ok' if count else 'accent'
    if link.mode == 'udp':
        return f'UDP 本地端口 {link.local_port}', 'rx'
    if link.tcp_peer_closed:
        return '对端已断开', 'error'
    return 'TCP 已连接', 'ok'


# 正常刷新周期；积压时缩短到 1ms，单轮按时间/字节预算让出 Qt 事件循环。
FLUSH_INTERVAL_MS = 10
DISPLAY_SLICE_SECONDS = 0.008
DISPLAY_SLICE_BYTES = 64 * 1024
DISPLAY_CHUNK_BYTES = 2048

# 显示区行数上限：超限自动丢最旧行，不影响文件记录（AC-010）
DISPLAY_MAX_LINES = 10000

# TX 行显示颜色（橙色，与 RX 区分，AC-003）
TX_COLOR = "#E67E22"

# 批12 功能④：AT 命令模式着色（OK=绿 / ERROR=红 / "+XXX:"信息回显=蓝）
AT_OK_COLOR = "#2E7D32"
AT_ERR_COLOR = "#C0392B"
AT_INFO_COLOR = "#1565C0"

# 批12 功能②：协议帧解析行颜色（绿）与 CRC 下拉 → 引擎键映射
FRAME_COLOR = "#27AE60"
FRAME_CRC_MAP = {"无": "none", "累加和8": "sum8", "CRC16-Modbus": "crc16_modbus"}

# 批13：告警弹窗默认防抖秒数与默认触发词（均可在设置页调整）
POPUP_DEBOUNCE_S = 3
POPUP_TRIGGER_DEFAULT = "error"


def _at_line_color(buf):
    """AT 模式 RX 行语义取色：含 OK→绿、含 ERROR→红、"+XXX:"/"^" 开头→蓝，否则 None

    优先级：ERROR > OK（失败结果更显眼）；仅作用于 RX 行（调用方保证）。
    """
    if "ERROR" in buf:
        return AT_ERR_COLOR
    if "OK" in buf:
        return AT_OK_COLOR
    if buf.startswith("+") and ":" in buf or buf.startswith("^"):
        return AT_INFO_COLOR
    return None

# 发送历史条数上限（⑤，超出丢最旧）
HISTORY_MAX = 100

# 告警配置保留原色，日志渲染时保证当前主题的对比度。
ALERT_COLORS = {
    "红": "#C0392B",
    "蓝": "#2980B9",
    "紫": "#8E44AD",
    "绿": "#27AE60",
    "橙": "#E67E22",
    "黄": "#B7950B",
    "青": "#16A085",
}

# 串口 Boot 协议烧录器（批9：必须使用界面当前打开的串口，不自行打开）
SERIAL_BOOT_PROTOCOLS = ("ymodem", "xmodem")

# 应用图标（批10：由用户头像图生成的多尺寸 .ico，任务栏/标题栏显示）
APP_ICON_PATH = Path(__file__).parent / "app.ico"

CONSOLE_SURFACE = LIGHT['field']


def _luminance(rgb):
    channels = [component / 12.92 if component <= 0.04045 else ((component + 0.055) / 1.055) ** 2.4
                for component in rgb]
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


@lru_cache(maxsize=256)
def log_foreground(value, dark=False):
    """Adjust only the display color to a contrast ratio of at least 4.5."""
    palette = DARK if dark else LIGHT
    color = QColor(value)
    if not color.isValid():
        return QColor(palette['text'])
    background = _luminance(QColor(palette['field']).getRgbF()[:3])
    rgb = color.getRgbF()[:3]
    for step in range(11):
        weight = step / 10
        adjusted = tuple(channel * (1 - weight) + int(dark) * weight for channel in rgb)
        light = _luminance(adjusted)
        minimum = 6.0 if dark else 4.5
        if (max(background, light) + 0.05) / (min(background, light) + 0.05) >= minimum:
            return color if step == 0 else QColor.fromRgbF(*adjusted)
    return QColor(palette['text'])


class SendEdit(QPlainTextEdit):
    """多行发送输入框（③）：保留 QLineEdit 风格 setText/text 接口便于复用与测试"""

    def setText(self, text):
        """等价 setPlainText（兼容旧调用）"""
        self.setPlainText(text)

    def text(self):
        """等价 toPlainText（兼容旧调用）"""
        return self.toPlainText()


