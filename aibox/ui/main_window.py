"""主窗口：串口选择、打开/关闭、实时日志显示、数据发送（T1-3/T2-2）。

数据流（技术方案 §4.2/§4.3）：
- 读取线程（后台）收到数据 → 只进 pending 缓冲，不碰 UI
- 10ms QTimer 分轮 flush → 每轮批量修改文档并让出事件循环（AC-009 节流）
- 数据同步经 SerialReader 投递给 LogWriter 落盘（AC-014，与 UI 显示无关）
- 发送经后台串行队列写端口并以 [TX] 落盘，完成后主线程显示橙色 TX 行
- 显示模式（文本/Hex）切换时按事件流重建显示（AC-012）
- 日志区按终端式渲染（批6）：数据未带换行则续在当前行尾部（按位置即知有无回车），
  遇到换行才折行；时间戳/行号/告警颜色在行首一次性应用
"""
import os
import codecs
import uuid
import re
import threading
import time
from collections import deque
from concurrent.futures import Future, TimeoutError as FutureTimeout
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from aibox import __author__, __version__  # 版本与作者（标题栏展示）
from aibox.core.runtime_info import same_serial_port
from aibox.core.serial_params import bridge_baud, check_baud

from PySide6.QtCore import QEvent, QByteArray, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QIcon, QTextCursor
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QStyle,
    QStyleOptionSpinBox,
    QVBoxLayout,
)

from aibox.core.checksum import append_checksum
from aibox.core.frame_parser import FrameParser
from aibox.core.log_writer import DEFAULT_MAX_FILE_BYTES
from aibox.core.network_forward import NetworkForwarder
from aibox.core.plot_model import PlotModel
from aibox.core.sender import Sender
from aibox.core.serial_tx import SerialWriteQueue, WRITE_TIMEOUT, MAX_FRAME_BYTES
from aibox.core.serial_reader import SerialReader
from aibox.flash import flasher_label

from aibox.ui.presentation import (
    FLUSH_INTERVAL_MS, DISPLAY_MAX_LINES, TX_COLOR, AT_OK_COLOR, AT_ERR_COLOR,
    DISPLAY_SLICE_SECONDS, DISPLAY_SLICE_BYTES, DISPLAY_CHUNK_BYTES,
    AT_INFO_COLOR, FRAME_COLOR, FRAME_CRC_MAP, _at_line_color, HISTORY_MAX,
    ALERT_COLORS, SERIAL_BOOT_PROTOCOLS, APP_ICON_PATH,
    configure_workbench_application, network_status, SendEdit,
    POPUP_DEBOUNCE_S, POPUP_TRIGGER_DEFAULT,
)
from aibox.ui.pages import ToolPagesMixin
from aibox.ui.panels import Badge, Section, hint as panel_hint, primary, row as panel_row
from aibox.ui.data_highlight import DirectionTotals, line_format
from aibox.ui.theme import set_tone
from aibox.ui.toolbox import ToolboxShell, ToolPageTabs
from aibox.ui.workspace_views import SerialForwardPage, ReportsPage
from aibox.ui.data_tools import DataToolsPage
from aibox.ui.firmware import FirmwarePage
from aibox.ui.calculators import CalculatorsPage
from aibox.ui.workspace import WorkspaceMixin
from aibox.ui.modbus import ModbusPage
from aibox.ui.esp import ESPPage
from aibox.ui.network_tools import NetworkToolsPage
from aibox.ui.ble import BLEPage
from aibox.ui.lora import LoRaPage
from aibox.ui.can_tools import CANPage
from aibox.ui.protocol import ProtocolPage
from aibox.ui.iot_codec import CodecPage
from aibox.ui.debug_tools import DebugPage
from aibox.ui.production import ProductionPage
from aibox.ui.diagnostics import DiagnosticsPage
from aibox.ui.stm32_tools import STM32ToolsPage
from aibox.ui.linux_workbench import LinuxWorkbenchPage
from aibox.ui.dual_serial import DualSerialPage
from aibox.core.serial_monitor import SerialFeed
from aibox.ui.serial_terminal import SerialTerminalPage
from aibox.ui.serial_ownership import SerialOwnershipMixin
from aibox.ui.serial_reconnect import SerialReconnect
from aibox.ui.device_profiles import DeviceProfilesPage
from aibox.ui.gc_guard import install_gui_gc
from aibox.core.protocol_recording import network_observer
from aibox.ui.resources import ResourcesPage
from aibox.ui.timeline import TimelinePage
from aibox.ui.automation import AutomationPage


class MainWindow(WorkspaceMixin, SerialOwnershipMixin, ToolPagesMixin, QMainWindow):
    """串口调试主窗口（串口打开函数与写入器可注入，便于测试）"""

    # 断连信号：读取线程 → 主线程（Qt 自动跨线程排队投递）
    _disconnected = Signal()
    _serial_disconnected = Signal(object)
    _tx_done = Signal(object, object, int, str)
    _serial_closed = Signal(object, str)
    # 批9：后台检测/烧录任务完成（工作线程 → 主线程排队投递）
    _task_done = Signal(str, object, str)   # (任务类型, 结果, 错误文本)
    _task_progress = Signal(str, int)       # (任务类型, 进度 0-100)
    # 批14：网络转发来数据（后台 socket 线程 → 主线程排队投递）
    _net_to_serial = Signal(bytes, object)
    # 批15：网络助手收到的数据（后台 socket 线程 → 主线程排队投递）
    _assist_data = Signal(bytes)
    # 批23：AI 命令桥请求打开/关闭串口（含端口/波特率覆盖参数，主线程应用）
    _bridge_ctl = Signal(dict)

    def __init__(self, open_port_fn=None, writer=None, alert=None, cfg=None, parent=None):
        install_gui_gc()
        super().__init__(parent)
        configure_workbench_application()
        self.setWindowTitle("aibox V%s by %s"
                            % (__version__, __author__))  # 标题栏含版本与作者
        self.resize(1280, 800)

        self._open_port_fn = open_port_fn or SerialReader.open_port
        self._writer = writer
        self._alert = alert  # 告警规则引擎（AC-015，可注入便于测试）
        self._cfg = cfg      # 配置存储：关闭时保存 UI 设置、启动时恢复（None=不持久化）
        self._prepare_workspace(cfg, writer)
        self._reader = None
        self._sender = None
        self._connected_port = None
        self._connected_baud = None
        self._serial_feed = None
        self._tx_queue = None
        self._tx_pending = 0
        self._serial_closing = None
        self._closing_port = self._closing_baud = None
        self._serial_close_failed = False
        self._serial_released = threading.Event(); self._serial_released.set()
        self._tx_done.connect(self._on_tx_done, Qt.QueuedConnection)
        self._serial_closed.connect(self._on_serial_closed, Qt.QueuedConnection)
        self._serial_disconnected.connect(self._on_serial_disconnected, Qt.QueuedConnection)
        # 批14：网络转发器实例（启动转发时创建）
        self._fwd = None
        self._net_to_serial.connect(self._handle_net_data)
        # 批15：网络助手连接实例（启动连接时创建，独立于串口转发）
        self._assist = None
        self._assist_data.connect(self._handle_assist_data)
        # 批22：AI 命令桥（run() 启动；测试可直接调 _bridge_handle）
        self._bridge = None
        self._bridge_shutdown = False
        self._rx_capture = None  # 桥等回应时的 RX 捕获队列（queue.Queue，_on_data 投递）
        self._bridge_ctl.connect(self._handle_bridge_ctl)  # 批23：桥串口控制回主线程
        # 批9：后台任务状态与字节计数
        self._task_thread = None    # 后台检测/烧录线程引用
        self._flash_busy = False    # 检测/烧录任务互斥标记（串口控制随之锁定）
        self._flash_serial_boot = False  # 当前任务是否串口Boot烧录（复用当前串口）
        self._rx_bytes = 0          # 累计接收字节数（状态栏 RX/TX 计数）
        self._tx_bytes = 0          # 累计发送字节数
        self._task_on_done = None   # 后台任务完成回调（主线程执行）

        self._pending = deque()  # 单生产者 append / Qt 消费者 popleft，不交换容器
        self._render_cursor = None
        self._rx_decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
        self.flush_count = 0     # 实际上屏次数（验证节流用，AC-009）

        # 显示模式与重建缓冲（AC-012）：保存原始 RX 字节与 TX 文本，切换模式时重建显示
        self._display_mode = "text"                          # "text" | "hex"
        self._filter_include = ()
        self._filter_exclude = ()
        self._rx_chunks = deque(maxlen=DISPLAY_MAX_LINES)    # RX 原始字节块
        self._tx_entries = deque(maxlen=DISPLAY_MAX_LINES)   # TX 行文本（落盘用可见表示）
        # 终端式渲染事件流：按到达顺序交错保存 ("rx"/"tx", 字节, 时间戳)，
        # 无过滤时按位置续行/换行，模式切换与过滤清空时按序重建
        self._events = deque(maxlen=DISPLAY_MAX_LINES)
        # 终端式渲染行状态机（批6）：_line_buf 累积当前行，遇到换行才折行
        self._line_open = False      # 是否正处于某一行的书写中
        self._line_buf = ""          # 当前行文本（含装饰前缀与 [TX] 标记）
        self._line_raw = ""          # 当前行原文（HEX 显示时为解码前原文，供原文过滤）
        self._line_shown = 0         # 当前行已上屏字符数（未上屏为 0）
        self._line_start_rx = True   # 行由 RX 起头（黑色/告警）还是 TX 起头（橙色）
        self._line_counted = False   # 当前行告警是否已计数（防重复计数）
        self._lineno = 0             # ⑧ 递增行号（重建时重置）
        self._rebuilding = False     # 重建回放中：告警只着色不计数
        self._history = []                                   # ⑤ 发送历史（去重置顶）
        self._timer_active = False                           # ④ 定时发送状态
        self._timer = QTimer(self)                           # ④ 定时发送计时器
        self._timer.timeout.connect(self.handle_send)
        self._log_dir = str(self._global_log_dir)

        self._build_ui()
        self.reconnect = SerialReconnect(self)
        # 批12 功能①：曲线数据模型与运行状态（规则变更/启停由按钮 handler 管理）
        self._plot_epoch = 0
        self._plot_partial = b''
        self._plot_model = PlotModel()
        self.plot_view.set_model(self._plot_model)
        self._plot_running = False
        # 批12 功能②：帧解析器（配置经"应用"生效）与待显示帧行（行边界处上屏）
        self._frame_parser = None
        self._frame_enabled = False
        self._pending_frames = []
        # 批13：弹窗防抖记录（规则 → 上次弹出的 monotonic 时间）与速率窗口基值
        self._popup_last = {}
        self._last_rx = 0
        self._last_tx = 0
        # 断连信号 → 主线程槽（跨线程安全更新 UI）
        self._disconnected.connect(self._handle_disconnected)
        # 批9：后台任务结果/进度 → 主线程槽
        self._task_done.connect(self._on_task_done)
        self._task_progress.connect(self._on_task_progress)

        # 正常 10ms；积压时每轮最多处理一个预算，1ms 后继续。
        self._flush_timer = QTimer(self)
        self._flush_timer.setTimerType(Qt.PreciseTimer)
        self._flush_timer.setInterval(FLUSH_INTERVAL_MS)
        self._flush_timer.timeout.connect(self._flush_to_view)

        # 批13：实时吞吐率定时器（常驻 1 秒节拍，窗口差值即速率）
        self._rate_timer = QTimer(self)
        self._rate_timer.setInterval(1000)
        self._rate_timer.timeout.connect(self._tick_rate)
        self._rate_timer.start()

        # 恢复上次关闭时保存的 UI 设置（勾选项、串口参数等，无需重复配置）
        self._workspace_defaults = self._workspace_snapshot()
        self._workspace_defaults['alert_rules'] = []
        self._load_settings()
        # 恢复快捷按钮预设（⑥ 持久化）
        self._load_quick_presets()
        # 恢复发送历史（⑤ 持久化，批9）
        self._load_history()
        self._setup_workspace_actions()
        self._apply_theme()
        self._publish_serial_state()

    def _build_ui(self):
        """注册现有工具页面，导航和首页由独立容器管理。"""
        self.tabs = ToolPageTabs()
        pages = [
            ("serial", "串口", "通信调试", "串口收发、终端日志、快捷命令与网络透传。", self._build_serial_page),
            ("flash", "烧录", "固件工具", "使用烧录器检测芯片、写入固件，或通过串口 Boot 传输固件。", self._build_flash_page),
            ("plot", "曲线", "通信调试", "从串口数据提取数值，实时显示多通道曲线。", self._build_plot_page),
            ("network", "网络助手", "通信调试", "独立 TCP / UDP 连接、收发与报文查看。", self._build_network_page),
            ("terminal", "串口终端", "Linux 工作台", "开发板 Shell、ANSI/VT、方向键/Tab/Ctrl+C 和全屏应用。", self._build_terminal_page),
            ("data", "数据转换与校验", "数据工具", "进制、位域、文本/HEX、CRC 与文件哈希。", self._build_data_page),
            ("firmware", "固件文件工具", "固件工具", "BIN/HEX 查看、转换、合并、裁剪、填充与比较。", self._build_firmware_page),
            ("calc", "工程计算", "工程计算", "波特率、PWM、ADC、电阻、RC 与电池续航。", self._build_calculators_page),
            ("modbus", "Modbus 工作台", "通信调试", "RTU/TCP 主站、寄存器读写、周期轮询与解释。", self._build_modbus_page),
            ("esp", "ESP 烧录", "固件工具", "ESP 芯片识别、多文件烧录、擦除与校验。", self._build_esp_page),
            ("iot", "HTTP / MQTT", "通信调试", "HTTP 请求与 MQTT 连接、订阅、发布及消息检索。", self._build_network_tools_page),
            ("ble", "蓝牙 BLE", "通信调试", "原生 BLE 扫描、GATT 读写、通知订阅和广播解析。", self._build_ble_page),
            ("protocol", "通用协议", "通信调试", "声明式组帧、字段/校验解析、样例和跨通道录制回放。", self._build_protocol_page),
            ("diagnostics", "诊断 / 稳定性检查", "设置", "依赖与日志健康、离线有界管线检查和诊断报告。", self._build_diagnostics_page),
            ("production", "固件清单 / 逐台测试", "自动化调试", "哈希清单、序列号、固件快照与逐台报告。", self._build_production_page),
            ("debug", "RTT / SWO / SCPI", "通信调试", "RTT TCP 日志、ITM 导入与网口仪器命令。", self._build_debug_page),
            ("codec", "Matter TLV / CBOR", "数据工具", "离线编解码、类型 JSON、结构树与字节定位。", self._build_codec_page),
            ("can", "CAN / CAN FD", "通信调试", "报文/J1939、DBC、离线日志回放和信号曲线。", self._build_can_page),
            ("lora", "LoRa / LoRaWAN", "通信调试", "LoRaWAN 报文、空中时间、应用负载和串口模块调试。", self._build_lora_page),
            ("resources", "显示资源", "显示资源", "图片/字体取模、LVGL v8/v9 与颜色转换。", self._build_resources_page),
            ("timeline", "统一时间线", "自动化调试", "检索串口、协议、网络、烧录与任务事件。", self._build_timeline_page),
            ("automation", "调试任务", "自动化调试", "声明式步骤、取消、断言与 JSON/HTML 报告。", self._build_automation_page),
            ("devices", "设备档案", "工程工作区", "按板卡保存连接、固件、BLE、DBC、协议模板与关联任务。", self._build_devices_page),
            ("stm32", "STM32 / AI 工作台", "开发调试", "固件编译、ELF/故障定位、调试快照、GDB 与网络诊断。", self._build_stm32_page),
            ("linux", "Linux 工作台", "开发调试", "SSH 终端、SFTP 文件、远程命令与日志、系统诊断和部署任务。", self._build_linux_page),
            ("forward", "串口网络透传", "串口", "主机串口与虚拟机 TCP/UDP 双向转发。", self._build_forward_page),
            ("reports", "历史报告", "自动化调试", "查看当前工程已生成的任务与逐台报告。", self._build_reports_page),
            ("dual_serial", "双串口同屏", "串口", "独立收发或只读共享主串口，两栏使用同一计时起点。", self._build_dual_serial_page),
            ("serial_options", "串口高级选项", "串口", "串口参数、发送校验、定时发送及日志字号。", lambda: self.serial_options_page),
            ("simulator", "虚拟串口设备", "串口", "从录制生成模拟任务，离线试发、分包、超时与断线测试。", self._build_simulator_page),
            ("panel", "设备控制面板", "串口", "导入 JSON，复用主串口监看数值、仪表和控制设备。", self._build_device_panel),
            ("connections", "共享连接", "AI 工作台", "复用本机 CLI 会话中的 BLE、SSH、GDB 连接。", self._build_connections_page),
            ("library", "固件版本库", "固件工具", "保存固件、对比版本，按板卡查询烧录历史。", self._build_library_page),
            ("hid", "USB HID 调试", "通信调试", "枚举 USB 接口、预览报告、收发 HEX 和 Feature Report。", self._build_hid_page),
            ("analysis", "协议分析助手", "通信调试", "从 HEX 或 JSONL 推测帧结构、校验和字段，生成可编辑模板。", self._build_analysis_page),
            ("settings", "设置", "设置", "告警规则、协议帧解析和日志清理策略。", self._build_settings_page),
        ]
        for key, title, category, description, builder in pages:
            self.tabs.addTab(builder(), title)
        self.stm32_page.gdb.activity_changed.connect(self._modbus_ownership_changed)
        self.toolbox = ToolboxShell(self.tabs, pages, self)
        self.setCentralWidget(self.toolbox)
        self.log_view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.log_view.customContextMenuRequested.connect(self._log_context_menu)
        self.statusBar().showMessage("串口未连接")
        self.rate_label = DirectionTotals("↓ 0 B/s  ↑ 0 B/s")
        self.rate_label.setProperty("mono", True)
        self.statusBar().addPermanentWidget(self.rate_label)

    def _build_device_panel(self):
        from aibox.ui.device_panel import DevicePanel
        self.device_panel = DevicePanel(self)
        return self.device_panel

    def _build_simulator_page(self):
        from aibox.ui.serial_simulator import SerialSimulatorPage
        self.simulator_page = SerialSimulatorPage(self)
        return self.simulator_page

    def _build_connections_page(self):
        from aibox.ui.shared_connections import SharedConnectionsPage
        self.shared_connections = SharedConnectionsPage(self)
        return self.shared_connections

    def _build_stm32_page(self):
        self.stm32_page = STM32ToolsPage(self)
        return self.stm32_page

    def _build_forward_page(self):
        self.forward_page = SerialForwardPage(self)
        return self.forward_page

    def _build_reports_page(self):
        self.reports_page = ReportsPage(self)
        return self.reports_page

    def _build_linux_page(self):
        self.linux_page = LinuxWorkbenchPage(self)
        return self.linux_page

    def _build_dual_serial_page(self):
        self.dual_serial_page = DualSerialPage(self)
        return self.dual_serial_page

    def _build_terminal_page(self):
        self.terminal_page = SerialTerminalPage(self)
        return self.terminal_page

    def _build_data_page(self):
        self.data_page = DataToolsPage()
        self.data_page.send_requested.connect(self._stage_data_for_send)
        return self.data_page

    def _build_library_page(self):
        from aibox.ui.firmware_library import LibraryPage
        self.library_page = LibraryPage(self)
        return self.library_page

    def _build_firmware_page(self):
        self.firmware_page = FirmwarePage()
        self.firmware_page.flash_requested.connect(self._stage_firmware)
        return self.firmware_page

    def _build_calculators_page(self):
        self.calculators_page = CalculatorsPage()
        return self.calculators_page

    def _build_modbus_page(self):
        self.modbus_page = ModbusPage(self)
        self.modbus_page.ownership_changed.connect(self._modbus_ownership_changed)
        return self.modbus_page

    def _build_esp_page(self):
        self.esp_page = ESPPage(self)
        return self.esp_page

    def _build_network_tools_page(self):
        self.network_tools_page = NetworkToolsPage(self)
        return self.network_tools_page

    def _build_devices_page(self):
        self.devices_page=DeviceProfilesPage(self)
        return self.devices_page

    def _build_analysis_page(self):
        from aibox.ui.protocol_analysis import AnalysisPage
        self.analysis_page = AnalysisPage(self)
        return self.analysis_page

    def _build_protocol_page(self):
        self.protocol_page = ProtocolPage(self)
        return self.protocol_page

    def _build_diagnostics_page(self):
        self.diagnostics_page = DiagnosticsPage(self)
        return self.diagnostics_page

    def _build_production_page(self):
        self.production_page = ProductionPage(self)
        return self.production_page

    def _build_debug_page(self):
        self.debug_page = DebugPage(self)
        return self.debug_page

    def _build_codec_page(self):
        self.codec_page = CodecPage(self)
        return self.codec_page

    def _build_can_page(self):
        self.can_page = CANPage(self)
        return self.can_page

    def _build_lora_page(self):
        self.lora_page = LoRaPage(self)
        return self.lora_page

    def _build_hid_page(self):
        from aibox.ui.usb_hid import HIDPage
        self.hid_page = HIDPage(self)
        return self.hid_page

    def _build_ble_page(self):
        self.ble_page = BLEPage(self)
        return self.ble_page

    def _build_resources_page(self):
        self.resources_page = ResourcesPage()
        return self.resources_page

    def _build_timeline_page(self):
        self.timeline_page = TimelinePage(self)
        return self.timeline_page

    def _build_automation_page(self):
        self.automation_page = AutomationPage(self)
        return self.automation_page

    def _workbench_task_active(self):
        return any(page is not None and page.active for page in (
            getattr(self, 'automation_page', None), getattr(self, 'production_page', None)))

    def _automation_active(self):
        development = getattr(self, 'stm32_page', None)
        # A remote debugger owned by the CLI does not own this window's serial port.
        return self._workbench_task_active() or bool(development and (
            development.build.active or (development.gdb.active and development.gdb.shared_link is None)))

    def _flash_blocked(self):
        if self.reconnect.active:
            self.statusBar().showMessage('请先取消串口重连')
            return True
        if self.stm32_page.gdb.active:
            self.statusBar().showMessage('请先结束 GDB 调试，再检测或烧录')
            return True
        return self._modbus_blocks_serial() or self._flash_busy

    def _modbus_ownership_changed(self):
        locked = self._serial_closing is not None or self.modbus_page.owns_serial or self._flash_busy or self.esp_page.active or self._automation_active()
        self._set_serial_controls_locked(locked)
        development = getattr(self, 'stm32_page', None)
        flash_locked = locked or (development is not None and development.gdb.active)
        for button in (self.btn_detect, self.btn_flash, self.btn_boot_flash):
            button.setEnabled(not flash_locked)

    def _modbus_blocks_serial(self):
        if self._automation_active():
            self.statusBar().showMessage('自动化任务正在使用设备，请先结束或取消任务')
            return True
        if self.esp_page.active:
            self.statusBar().showMessage('ESP 任务正在占用串口，请等待或取消')
            return True
        if self.modbus_page.owns_serial:
            self.statusBar().showMessage('Modbus RTU 正在占用串口，请先在工作台断开连接')
            return True
        return False

    def _stage_firmware(self, path, kind):
        target = self.boot_fw_input if kind == "boot" else self.flash_input
        target.setText(path)
        self.toolbox.open_related("flash")
        self.statusBar().showMessage("已带入固件路径，请确认烧录方式后手动烧录")

    def _log_context_menu(self, position):
        menu = self.log_view.createStandardContextMenu()
        menu.addSeparator()
        action = menu.addAction("选中内容 → 数据转换")
        action.setEnabled(self.log_view.textCursor().hasSelection())
        action.triggered.connect(self._import_selected_data)
        menu.exec(self.log_view.mapToGlobal(position))
        menu.deleteLater()

    def _import_selected_data(self):
        text = self.log_view.textCursor().selectedText().replace("\u2029", "\n")
        self.data_page.import_serial_text(text)
        if self._display_mode == "hex":
            self.data_page.input_mode.setCurrentText("hex")
        self.toolbox.open_tool("data")

    def _stage_data_for_send(self, hex_text):
        if self._timer_active:
            self._timer.stop()
            self._timer_active = False
            self.btn_timer_send.setText("开始定时")
        self.send_mode_box.setCurrentText("HEX")
        self.send_input.setPlainText(hex_text)
        self.toolbox.open_tool("serial")
        self.statusBar().showMessage("已带入发送区，请检查自动回车和校验设置后点击发送")

    def _apply_theme(self):
        """批10：设置窗口图标并应用全局主题（视觉层，不改变任何功能行为）"""
        if APP_ICON_PATH.exists():
            self.setWindowIcon(QIcon(str(APP_ICON_PATH)))
        self.toolbox.apply_theme()
        # 批11：SpinBox 开启鼠标跟踪并装光标过滤器（按钮=选择箭头，文本=输入光标）；
        # 同时修正内嵌文本框对按钮区的覆盖（修打字光标/点击失效根因）
        for sp in self.findChildren(QSpinBox):
            sp.setMouseTracking(True)
            sp.setCursor(Qt.CursorShape.IBeamCursor)
            sp.installEventFilter(self)
            QTimer.singleShot(0, lambda s=sp: self._fix_spin_edit_geometry(s))

    def handle_quick_config(self):
        """⑥ 打开快捷预设设置对话框：编辑 6 个按钮文本，保存并持久化"""
        if getattr(self, 'quick_dialog', None) and self.quick_dialog.isVisible():
            self.quick_dialog.raise_()
            self.quick_dialog.activateWindow()
            return
        self.quick_dialog = QDialog(self)
        self.quick_dialog.setMinimumWidth(440)
        self.quick_dialog.setWindowTitle("快捷发送设置")
        layout = QVBoxLayout(self.quick_dialog)
        commands = Section('快捷发送', 'commands', 'accent', Badge('6 条预设', 'violet'))
        layout.addWidget(commands)
        box = commands.body
        box.addWidget(panel_hint('每行对应串口页的一个按钮。保存只会更新预设，留空可清除。'))
        self.quick_edits = []
        presets = self._collect_quick_presets()
        for i in range(6):
            row = QHBoxLayout()
            row.addWidget(Badge(f'{i + 1:02}', 'accent'))
            edit = QLineEdit(presets[i])
            edit.setAccessibleName(f'快捷指令 {i + 1}')
            edit.setPlaceholderText('未设置')
            row.addWidget(edit, 1)
            box.addLayout(row)
            self.quick_edits.append(edit)
        self.btn_quick_save = primary(QPushButton('保存'))
        self.btn_quick_save.clicked.connect(self.handle_quick_save)
        cancel = QPushButton('取消')
        cancel.clicked.connect(self.quick_dialog.reject)
        layout.addLayout(panel_row(None, cancel, self.btn_quick_save))
        self.quick_dialog.show()  # 非模态：便于测试与操作主窗口

    def handle_quick_save(self):
        """保存快捷预设：更新按钮文案/属性、写入 config.json"""
        presets = [e.text().strip() for e in self.quick_edits]
        for i, btn in enumerate(self.quick_btns):
            btn.setProperty("preset", presets[i])
            btn.setText(presets[i] or ("快捷%d" % (i + 1)))
            btn.setToolTip(presets[i] or '可在编辑快捷指令中设置')
        if self._cfg is not None:
            self._cfg.save({**self._cfg.load(), "quick_buttons": presets})
        self.quick_dialog.close()
        self.statusBar().showMessage("快捷预设已保存")

    def _collect_quick_presets(self):
        """读取 6 个快捷按钮的当前预设（property 优先，缺省用按钮文案）"""
        out = []
        for index, btn in enumerate(self.quick_btns):
            preset = btn.property("preset")
            out.append((btn.text() if index < 2 else "") if preset is None else preset)
        return out

    def _load_quick_presets(self):
        """启动时从 config.json 恢复快捷预设（⑥ 持久化）"""
        if self._cfg is None:
            return
        presets = self._cfg.load().get("quick_buttons")
        presets = presets if isinstance(presets, list) else ['AT+GMR', 'AT+RST', '', '', '', '']
        for i, btn in enumerate(self.quick_btns):
            preset = presets[i] if i < len(presets) else ''
            btn.setProperty("preset", preset)
            btn.setText(preset or ("快捷%d" % (i + 1)))
            btn.setToolTip(preset or '可在编辑快捷指令中设置')

    def _on_display_combo(self, label):
        """显示模式下拉联动：中文标签映射为内部模式值（AC-012）"""
        self.set_display_mode("hex" if label == "HEX" else "text")

    # ---- 芯片检测 / 烧录（T5-3/T6-2 + 批9 后台线程与互斥）----

    def _get_flasher(self, choice=None, port=None, baud=None):
        """取所选烧录器实例；串口协议烧录器注入串口页端口/波特率（批8）

        choice/port/baud：任务期由主线程预取传入（工作线程不读控件），缺省回退读控件。
        """
        from aibox.flash import get_flasher
        fl = get_flasher(choice or self.combo_flasher.currentData())
        if hasattr(fl, "configure"):  # ymodem/xmodem：端口参数复用串口页设置
            fl.configure(port=port if port is not None else self.port_box.currentText().strip(),
                         baud=baud if baud is not None else self.baud_box.currentText())
            # 批9：串口已打开时直接注入端口对象（复用，不二次 open）
            port_obj = getattr(self._reader, "_port", None)
            if port_obj is not None:
                fl.configure(use_current_port=port_obj)
        return fl

    def _detect_chip(self, choice=None):
        """按所选烧录器检测芯片，返回信息 dict；失败抛出带友好提示的异常（可测试桩替换）"""
        p = getattr(self, "_task_params", None) or {}  # 主线程预取的参数（批9）
        return self._get_flasher(
            choice or p.get("choice"), port=p.get("port"), baud=p.get("baud"),
        ).detect(**p.get('options', {}))

    def _check_programmer(self, kind):
        if self._flash_blocked():
            return
        from aibox.flash.daplink import connected_probes, DaplinkFlasher
        path = self.flash_input.text().strip()
        self._task_params = {'choice': 'daplink'}
        if kind == 'scan':
            self._start_task(kind, lambda done: done(kind, connected_probes(), ''),
                             '枚举烧录器…', self.btn_probe_scan)
            return
        try:
            options = self.programmer.options()
            if not path:
                raise ValueError('请选择固件文件')
        except ValueError as exc:
            self.statusBar().showMessage(str(exc))
            return
        def check(done):
            from aibox.ui.firmware_library import PREFIX, Library
            if path.startswith(PREFIX):
                with Library().checked(path[len(PREFIX):], base=options.get('base')) as (private, item):
                    options['base'] = item['base']
                    result = DaplinkFlasher().check(private, check_target=kind == 'live', **options)
            else:
                result = DaplinkFlasher().check(path, check_target=kind == 'live', **options)
            done(kind, result, '')
        self._start_task(kind, check, '连接预检…' if kind == 'live' else '离线检查…',
                         self.btn_target_check if kind == 'live' else self.btn_flash_check)

    def handle_detect(self):
        """检测按钮（批9 后台线程）：任务期间禁用控件，结果经信号回主线程（AC-018/AC-021）"""
        if self._flash_blocked():
            return
        if self._tx_pending or (self._tx_queue is not None and self._tx_queue.pending):
            self.statusBar().showMessage('请等待串口发送完成后再检测/烧录')
            return
        try:
            options = self.programmer.options(detect=True)
        except ValueError as exc:
            self.statusBar().showMessage(str(exc))
            return
        self._task_params = {
            "options": options,
            "choice": self.combo_flasher.currentData(),
            "port": self.port_box.currentText().strip(),
            "baud": self.baud_box.currentText(),
        }
        self._start_task("detect", lambda done: done("detect", self._detect_chip(), ""),
                         status="检测中...", button=self.btn_detect)

    # ---- 后台任务基础设施（批9）：检测/烧录不阻塞 UI 主线程 ----

    def _start_task(self, kind, work, status, button, on_done=None):
        """启动后台任务：置互斥、锁控件，工作在工作线程执行，结果经信号回主线程

        kind：任务标识；work(done) 在工作线程调用，应通过 done(kind, result, err) 上报；
        button：任务期间禁用的任务按钮；on_done：主线程完成回调（可选）。
        """
        self._flash_busy = True
        if kind != 'flash':
            self._flash_serial_boot = False
        self._publish_serial_state()
        detecting = kind != 'flash'
        self.flash_state.show_value('检测中' if detecting else '烧录中', 'accent')
        self.flash_progress.setVisible(not detecting)
        self.flash_progress.setValue(0)
        if detecting:
            self.label_chip_info.hide()
        self.flash_log.appendPlainText(f"[{flasher_label(self._task_params['choice'])}] {status}")
        self._task_on_done = on_done
        self._set_serial_controls_locked(True)
        button.setEnabled(False)
        self.statusBar().showMessage(status)

        def run():
            """工作线程入口：执行任务并经信号投递结果（不触碰任何控件）"""
            try:
                work(lambda k, result, err: self._task_done.emit(k, result, err))
            except Exception as exc:  # noqa: BLE001 — 任何异常都回主线程展示
                self._task_done.emit(kind, None, str(exc))

        self._task_thread = threading.Thread(target=run, daemon=True)
        self._task_thread.start()

    def _set_serial_controls_locked(self, locked):
        """互斥锁定：检测/烧录期间禁用串口页开关与烧录页入口，防止并发冲突"""
        locked = locked or self._serial_closing is not None or self.modbus_page.owns_serial or self.esp_page.active or self._automation_active()
        recovery = getattr(self, 'reconnect', None)
        self.open_btn.setEnabled(not locked and not (recovery and recovery.locked))
        editable = not locked and self._sender is None and not (recovery and recovery.active)
        for widget in (self.port_box, self.baud_box, self.databits_box, self.stopbits_box, self.parity_box):
            widget.setEnabled(editable)
        self.combo_flasher.setEnabled(not locked)
        self.combo_boot.setEnabled(not locked)
        for field in (self.flash_board, self.programmer, self.btn_flash_check, self.btn_target_check, self.flash_input,
                      self.btn_flash_browse, self.btn_flash, self.btn_detect, self.btn_boot_flash):
            field.setEnabled(not locked)

    def _unlock_task_ui(self, button):
        """任务结束解锁：恢复按钮与串口控制"""
        self._flash_busy = False
        button.setEnabled(True)
        self._publish_serial_state()
        self._set_serial_controls_locked(False)
        self._task_thread = None

        self._modbus_ownership_changed()

    def _on_task_progress(self, kind, p):
        """工作线程进度 → 主线程状态栏（批9：烧录进度实时刷新不卡死）"""
        if kind == "flash":
            self.flash_progress.setValue(max(0, min(100, p)))
            self.statusBar().showMessage("烧录中... %d%%" % p)

    def _on_task_done(self, kind, result, err):
        """工作线程任务结果 → 主线程更新 UI（kind: detect/flash）"""
        if kind in ('scan', 'live', 'offline'):
            from aibox.ui.probe_settings import format_check
            self._unlock_task_ui({'scan': self.btn_probe_scan, 'live': self.btn_target_check,
                                  'offline': self.btn_flash_check}[kind])
            if err:
                message = '检查失败 ' + err
            elif kind == 'scan':
                self.programmer.show_probes(result)
                message = '\n'.join(f"{d['name']} · {d['probe_id'] or '编号未知'}" for d in result) or '未检测到烧录器'
            else:
                message = format_check(result)
            self.flash_state.show_value('检查失败' if err else '检查完成', 'error' if err else 'ok')
            self.flash_log.appendPlainText(message)
            self.statusBar().showMessage(message.splitlines()[0])
            return
        if kind == "detect":
            self._unlock_task_ui(self.btn_detect)
            if err:
                self.flash_state.show_value('检测失败', 'error')
                self.flash_log.appendPlainText('检测失败 ' + err)
                self.label_chip_info.setText("")
                self.statusBar().showMessage(err)
                return
            info = result or {}
            flash = int(info.get("flash_size", 0))
            probe = info.get("probe") or "型号未知"
            capacity = f"{flash // 1024}KB" if flash else "Flash 容量未知"
            self.label_chip_info.setText(
                f"{probe} | {info.get('chip') or '芯片型号未知'} | {info.get('core') or '内核未知'} | {capacity}"
            )
            self.label_chip_info.show()
            self.flash_state.show_value('检测成功', 'ok')
            self.flash_log.appendPlainText('检测成功 ' + self.label_chip_info.text())
            self.statusBar().showMessage("检测成功")
            return
        # flash 任务
        btn = self.btn_boot_flash if self._flash_serial_boot else self.btn_flash
        self._unlock_task_ui(btn)
        if err:
            self.statusBar().showMessage("烧录失败 " + err)
        elif not result:
            self.statusBar().showMessage("烧录失败: 硬件异常（检查接线）")
        else:
            self.statusBar().showMessage("烧录完成 100% — 可打开串口验证新固件日志")  # AC-020
        if result and not err:
            self.flash_progress.setValue(100)
            self.flash_state.show_value('烧录完成', 'ok')
        else:
            self.flash_state.show_value('烧录失败', 'error')
        record = self._task_params.get('record')
        if record:
            from aibox.ui.firmware_library import STATES
            state = STATES[record['flash_state']]
            if 'version_id' in record:
                self.flash_log.appendPlainText(f"{state} · 版本 {record['version_id']} · 记录 #{record['flash_record_id']}")
            else:
                self.flash_log.appendPlainText(record['note'])
            if result and record['flash_state'] in ('transferred', 'unverified'):
                self.flash_state.show_value(state, 'accent')
                self.statusBar().showMessage(state + ' 100% · 请打开串口验证设备运行状态')
        self.flash_log.appendPlainText(self.statusBar().currentMessage())
        # 串口 Boot 烧录结束 → 恢复读取线程接收
        if self._flash_serial_boot and self._reader is not None:
            self._reader.resume()
            self._flush_timer.start()
        if self._task_on_done is not None:
            cb, self._task_on_done = self._task_on_done, None
            cb()

    # ---- 烧录（T6-2，AC-019/AC-020/AC-022）----

    def _do_flash(self, firmware_path, progress_cb):
        """执行烧录：按所选烧录器调 flash，进度回传（可测试桩替换，签名保持 (fw, progress)）

        任务参数（烧录器名/端口/波特率）来自 handle_* 主线程预取的 _task_params（批9）。
        """
        p = getattr(self, "_task_params", None) or {}
        from aibox.core.firmware_library import flash_file
        flasher = self._get_flasher(p.get("choice"), port=p.get("port"), baud=p.get("baud"))
        version = p.get('version_id')
        record = flash_file(flasher, None if version else firmware_path, progress_cb, p.get('options', {}),
                            board_id=p.get('board_id', ''), version_id=version, port=p.get('port'))
        p['record'] = record
        return record['ok']

    def handle_flash(self):
        """烧录按钮（批9 后台线程）：进度经信号回主线程，期间互斥（AC-019/AC-020/AC-021/022）"""
        if self._flash_blocked():
            return
        if self._tx_pending or (self._tx_queue is not None and self._tx_queue.pending):
            self.statusBar().showMessage('请等待串口发送完成后再检测/烧录')
            return
        fw = self.flash_input.text().strip()
        if not fw:
            self.statusBar().showMessage("请选择固件文件")
            return
        try:
            from aibox.ui.firmware_library import Library, PREFIX, _base
            options = self.programmer.options()
            board = self.flash_board.text().strip()
            version = None
            if fw.startswith(PREFIX):
                import html
                if not board:
                    raise ValueError('重烧历史版本前请填写板卡编号')
                version = fw[len(PREFIX):]
                saved = Library().get(version)
                if options.get('base', saved['base']) != saved['base']:
                    raise ValueError('历史固件的基址已变更，请重新带入版本')
                options['base'] = saved['base']
                message = (f"确认向板卡 {board} 写入 {saved['label']}（{saved['filename']}）？\n"
                           f"{_base(saved)} · {saved['size']} 字节\n"
                           f"烧录器 {options.get('probe_id', '唯一已连接设备')} · 目标 {options.get('target', '自动')}\n"
                           f"SHA-256 {saved['sha256']}\n现有固件可能被覆盖。")
                if QMessageBox.question(self, '确认重新烧录', html.escape(message),
                                        QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                    return
        except Exception as exc:
            self.statusBar().showMessage(str(exc))
            return
        self._task_params = {
            "board_id": board,
            "version_id": version,
            "options": options,
            "choice": self.combo_flasher.currentData(),
            "port": self.port_box.currentText().strip(),
            "baud": self.baud_box.currentText(),
        }
        self._flash_serial_boot = False

        def work(done):
            """工作线程：执行烧录，进度经信号、结果经 done 上报"""

            def on_progress(p):
                """烧录进度 → 主线程状态栏"""
                self._task_progress.emit("flash", p)

            done("flash", self._do_flash(fw, on_progress), "")

        self._start_task("flash", work, status="烧录中... 0%", button=self.btn_flash)

    def handle_boot_flash(self):
        """串口 Boot 烧录（批9）：必须先打开串口页的连接，复用该端口后台执行烧录"""
        if self._flash_blocked():
            return
        if self._tx_pending or (self._tx_queue is not None and self._tx_queue.pending):
            self.statusBar().showMessage('请等待串口发送完成后再检测/烧录')
            return
        fw = self.boot_fw_input.text().strip()
        if not fw:
            self.statusBar().showMessage("请选择固件文件")
            return
        if self._reader is None:  # 复用当前串口的前提：必须已打开
            self.statusBar().showMessage("请先在串口页打开串口，再执行串口 Boot 烧录")
            return
        # 主线程预取全部任务参数（工作线程不读任何控件）
        self._task_params = {
            "board_id": self.flash_board.text().strip(),
            "choice": self.combo_boot.currentText(),
            "port": self.port_box.currentText().strip(),
            "baud": self.baud_box.currentText(),
        }
        self._flash_serial_boot = True
        # 暂停读取线程：烧录协议独占应答字节，避免读线程抢走 0x43/ACK
        self._reader.pause()

        def work(done):
            """工作线程：执行串口 Boot 烧录，进度经信号、结果经 done 上报"""

            def on_progress(p):
                """烧录进度 → 主线程状态栏"""
                self._task_progress.emit("flash", p)

            done("flash", self._do_flash(fw, on_progress), "")

        self._start_task("flash", work, status="烧录中... 0%", button=self.btn_boot_flash)

    # ---- 打开/关闭 ----

    def handle_refresh_ports(self):
        """刷新串口列表：重新枚举系统串口并填充下拉（刷新串口功能）

        - 保留当前可编辑文本：无串口或用户已输入端口名时不被清空
        - 枚举异常不外抛，状态栏提示
        """
        from aibox.core.ports import list_ports
        current = self.port_box.currentText()
        try:
            ports = list_ports()
        except Exception as exc:
            self.statusBar().showMessage("刷新失败: %s" % exc)
            return
        self.port_box.clear()
        if ports:
            self.port_box.addItems(ports)
        # 无串口时保留原值（不强制清空用户输入）
        if current:
            self.port_box.setEditText(current)
        self.statusBar().showMessage(
            "已刷新: %d 个串口" % len(ports) if ports else "已刷新: 无可用串口"
        )

    def handle_open(self):
        """打开/关闭切换：已连接时点击走关闭分支，未连接时打开端口并启动读取线程（AC-007）

        sscom 扩展⑫：数据位/停止位/校验位透传；⑬：DTR/RTS 复选框随之启用。
        """
        if self.reconnect.active:
            self.handle_close()
            return
        if self._modbus_blocks_serial() or self._workspace_switching or self._flash_busy or self._bridge_shutdown:
            return
        if self._serial_closing is not None and self._serial_released.is_set():
            self._on_serial_closed(self._serial_closing, '')
        if self._serial_closing is not None:
            self.statusBar().showMessage('正在关闭旧串口，请等待驱动释放后重新连接')
            return
        if self._reader is not None:
            self.handle_close()
            return
        port = self.port_box.currentText().strip()
        conflict = self.serial_conflict(port)
        if conflict:
            self.statusBar().showMessage(conflict)
            return
        try:
            baud = check_baud(int(self.baud_box.currentText().strip()))
        except ValueError:  # 批11：自定义输入非法时友好提示，不抛异常
            self.statusBar().showMessage("波特率必须为数字，范围 1–10000000，如 115200")
            return
        parity = {"None": "N", "Even": "E", "Odd": "O"}[self.parity_box.currentText()]
        frame = dict(databits=int(self.databits_box.currentText()),
                     stopbits=float(self.stopbits_box.currentText()), parity=parity)
        try:
            port_obj = self._open_port_fn(
                port, baud,
                databits=int(self.databits_box.currentText()),
                stopbits=self.stopbits_box.currentText(),
                parity=parity,
            )
            from aibox.core.serial_params import confirm_framing
            try:
                confirm_framing(port_obj, frame)
            except Exception:
                port_obj.close()
                raise
        except Exception as exc:
            self.statusBar().showMessage("打开失败: %s" % exc)
            return
        self._start_serial(port_obj, port, baud, frame)

    def _start_serial(self, port_obj, port, baud, frame, *, recovered=False):
        """Install a fresh queue and session only after the driver has been verified."""
        if recovered:
            self.port_box.setCurrentText(port)
            self.baud_box.setCurrentText(str(baud))
            self.databits_box.setCurrentText(str(frame['databits']))
            self.stopbits_box.setCurrentText(f"{frame['stopbits']:g}")
            self.parity_box.setCurrentText({'N': 'None', 'E': 'Even', 'O': 'Odd'}[frame['parity']])
        self._connected_port = port
        self._connected_baud = baud
        self._connected_framing = frame
        self._serial_feed = SerialFeed()
        self._sender = Sender(port_obj, writer=self._writer, feed=self._serial_feed)
        sender = self._sender
        self._tx_queue = SerialWriteQueue(sender)
        self._tx_pending = 0
        channel=port+'/'+uuid.uuid4().hex
        self._protocol_serial_channel=channel
        self.terminal_page.session_started(sender,channel)
        self.dual_serial_page.main_started()
        self.device_panel.connect_feed(self._serial_feed)
        self._reader = SerialReader(
            port_obj, on_data=lambda data: self._on_serial_data(sender,channel,data),
            on_disconnect=lambda: self._on_disconnect(sender), writer=self._writer,
        )
        # Reset incremental decoding in stream order, after any previous session
        # backlog; a partial UTF-8 character must not join bytes from a new port.
        self._pending.append(None)
        self._reader.start()
        # 定时器必须在主线程启动（读取线程不得碰 QTimer）
        self._flush_timer.start()
        self.open_btn.setText("关闭")
        # ⑬ 连接后启用 DTR/RTS 控制
        self.chk_dtr.setEnabled(True)
        self.chk_rts.setEnabled(True)
        self.statusBar().showMessage(f'已重连 {port} @ {baud}，未恢复发送或透传' if recovered
                                     else "已连接 %s @ %d" % (port, baud))
        # 批19 会话标记：经 LogWriter 队列写入（与数据行严格串行，避免并发 append 丢行）
        try:
            self._writer.push("SESSION", "START port=%s baud=%d" % (port, baud))
        except Exception:
            pass  # 写入器异常不影响串口功能
        self.reconnect.connected(recovered)
        self._set_serial_controls_locked(False)
        self._publish_serial_state()

    def handle_close(self):
        """主动关闭端口：停读取线程、关端口、停 flush/定时发送并复位按钮（与 shutdown 共用清理）"""
        cancelling = self.reconnect.active
        self._close_serial()
        if self._timer_active:  # 关闭串口后定时发送无意义，一并停止（④）
            self._timer.stop()
            self._timer_active = False
            self.btn_timer_send.setText("开始定时")
        self.open_btn.setText('等待释放' if self.reconnect.locked else '打开')
        self.chk_dtr.setEnabled(False)
        self.chk_rts.setEnabled(False)
        self.statusBar().showMessage("正在关闭串口..." if self._serial_closing is not None else "已关闭串口")
        if cancelling:
            self.statusBar().showMessage('正在等待驱动释放' if self.reconnect.locked else '已取消重连')

    def _apply_line_ctrl(self, *_):
        """⑬ 把 DTR/RTS 复选框状态应用到当前端口（未连接或端口不支持则忽略）"""
        port = getattr(self._reader, "_port", None)
        if port is None:
            return
        try:
            port.dtr = self.chk_dtr.isChecked()
            port.rts = self.chk_rts.isChecked()
        except Exception:
            pass  # 某些驱动不支持，静默忽略

    def _edit_serial_filters(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("串口筛选规则")
        dialog.resize(560, 275)
        layout = QVBoxLayout(dialog)
        instructions = QLabel("每行一个关键词，区分大小写。命中任一屏蔽词就隐藏。")
        instructions.setWordWrap(True)
        layout.addWidget(instructions)

        editors = QHBoxLayout()
        include_edit, exclude_edit = QPlainTextEdit(), QPlainTextEdit()
        include_edit.setObjectName("serialFilterInclude")
        exclude_edit.setObjectName("serialFilterExclude")
        for label, editor, terms, hint in (
            ("筛选显示", include_edit, self._filter_include, "命中任一条才显示，留空则不限"),
            ("筛选屏蔽", exclude_edit, self._filter_exclude, "命中任一条就隐藏，留空则不屏蔽"),
        ):
            included = editor is include_edit
            column = Section(label, 'search' if included else 'clear', 'rx' if included else 'warn')
            column.title.setBuddy(editor)
            editor.setPlaceholderText(hint)
            editor.setPlainText("\n".join(terms))
            column.body.addWidget(editor)
            editors.addWidget(column, 1)
        layout.addLayout(editors, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        primary(buttons.button(QDialogButtonBox.StandardButton.Ok)).setText('应用')
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self._set_serial_filters(
                    include_edit.toPlainText().split("\n"),
                    exclude_edit.toPlainText().split("\n"),
                )
        finally:
            dialog.deleteLater()

    def _set_serial_filters(self, include, exclude):
        self._filter_include = self._filter_terms(include)
        self._filter_exclude = self._filter_terms(exclude)
        self.btn_serial_filters.setText(f"筛选规则（显示 {len(self._filter_include)} / 屏蔽 {len(self._filter_exclude)}）")
        self._rebuild()

    @staticmethod
    def _filter_terms(values):
        if not isinstance(values, (list, tuple)):
            return ()
        return tuple(dict.fromkeys(value for value in values if isinstance(value, str) and value.strip()))

    def _on_hide_tx_changed(self, *_):
        """① 隐藏发送勾选变化 → 按事件流重建（TX 即时显示/隐藏，①⑪ 共用回放）"""
        self._rebuild()

    def _on_decoration_changed(self, *_):
        """⑦⑧ 时间戳/行号勾选变化 → 按事件流重建（批9：旧行立即带前缀，无需等新数据）"""
        self._rebuild()

    def _on_pause_scroll_changed(self, *_):
        """暂停滚动（批9）：取消勾选立即回到底部恢复跟随"""
        if not self.chk_pause_scroll.isChecked():
            sb = self.log_view.verticalScrollBar()
            sb.setValue(sb.maximum())

    def _on_disconnect(self, sender=None):
        """读取线程断线回调：更新状态栏并复位按钮，主窗口保持存活（AC-008）

        注意：在读取线程中调用，通过信号转发到主线程操作控件。
        """
        if sender is None:self._disconnected.emit()
        else:self._serial_disconnected.emit(sender)

    def wait_serial_release(self, cancel=None, timeout=3):
        """Background consumers wait for actual driver release before opening that port."""
        released=self._serial_released;deadline=time.monotonic()+timeout
        while not released.wait(.05):
            if cancel is not None and cancel.is_set():raise ValueError('任务已取消')
            if time.monotonic()>=deadline:raise TimeoutError('旧串口驱动仍未释放，请等待后再执行任务')
        if cancel is not None and cancel.is_set():raise ValueError('任务已取消')

    def _on_serial_disconnected(self, sender):
        if self._sender is sender:self._handle_disconnected()

    def _on_serial_closed(self, token, error):
        if self._serial_closing is not token:return
        if error:
            self._serial_close_failed = True
            self.reconnect.released(error)
            self._publish_serial_state()
            self.statusBar().showMessage('串口关闭异常，驱动未确认释放：'+error+'；请断开蓝牙设备或退出程序后再试')
            return
        self._serial_closing = None
        self._closing_port = self._closing_baud = None
        self.reconnect.released('')
        self._publish_serial_state()
        self._set_serial_controls_locked(self._flash_busy)
        if self.statusBar().currentMessage().startswith('正在关闭'):
            self.statusBar().showMessage('已关闭串口')

    def _handle_disconnected(self):
        """主线程槽：断线后清理连接状态并复位 UI（AC-008）"""
        if self._writer:
            try:
                self._writer.push("SESSION", "DISCONNECTED")
            except RuntimeError:
                pass  # A failed log writer must never prevent serial cleanup.
        self._close_serial(unexpected=True)
        if self._timer_active:  # 断线后停止定时发送，避免反复发送失败（④）
            self._timer.stop()
            self._timer_active = False
            self.btn_timer_send.setText("开始定时")
        self.open_btn.setText('取消重连' if self.reconnect.active else '打开')
        self.chk_dtr.setEnabled(False)
        self.chk_rts.setEnabled(False)
        self._stop_forward()  # 批14：串口断开自动停止转发（透传对端失效）
        self.statusBar().showMessage("连接断开")
        # 批13：弹窗开启时断连弹提示（异常监控：拔线/驱动异常第一时间感知）
        if self.chk_popup.isChecked():
            self._show_alert_popup("连接断开", "串口连接已断开（可能被拔出或驱动异常）")

    def _popup_trigger_hit(self, buf):
        """返回行内容命中的第一个弹窗触发词（不区分大小写），无命中返回 None"""
        low = buf.lower()
        for t in self.popup_trigger_edit.text().split(","):
            t = t.strip()
            if t and t.lower() in low:
                return t
        return None

    def _maybe_popup(self, trig, buf):
        """弹窗触发判定：同一触发词在配置的防抖秒数内不重复弹（防刷屏）"""
        now = time.monotonic()
        if now - self._popup_last.get(trig, 0.0) < self.spin_popup_debounce.value():
            return
        self._popup_last[trig] = now
        self._show_alert_popup(
            "告警: %s" % trig,
            "触发词 [%s] 命中\n最近内容: %s" % (trig, buf[:80]),
        )

    def _show_alert_popup(self, title, text):
        """非模态异常提示弹窗：不阻塞串口读取线程与 UI 主循环"""
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setText(text)
        box.setModal(False)
        box.setAttribute(Qt.WA_DeleteOnClose)
        box.show()

    def shutdown(self):
        """窗口退出时才销毁命令桥；关闭设备后仍允许按原 PID 重新连接。"""
        self._bridge_shutdown = True
        self._stop_bridge()
        self._close_serial()

    def _close_serial(self, *, unexpected=False):
        """立即停止投递，后台取消/关闭驱动；不在 Qt 线程等待串口 I/O。"""
        if unexpected:
            self.reconnect.lost()
        else:
            self.reconnect.cancel(quitting=self._bridge_shutdown)
        self.fault_panel.stop()
        self.device_panel.disconnect_feed()
        self._stop_forward()  # 批14：退出时停止网络转发
        self._stop_assist()   # 批15：退出时断开网络助手
        self._timer.stop();self._timer_active=False;self.btn_timer_send.setText('开始定时')
        reader, sender, tx = self._reader, self._sender, self._tx_queue
        if reader is not None:
            self._closing_port, self._closing_baud = self._connected_port, self._connected_baud
        self._reader = self._sender = self._tx_queue = None
        self._serial_feed = None
        self._connected_port = None
        self._connected_baud = None
        self.dual_serial_page.main_stopped(waiting=self.reconnect.state == 'releasing')
        if getattr(self,'terminal_page',None) is not None:self.terminal_page.session_stopped()
        capture=self._rx_capture;self._rx_capture=None
        if capture is not None:capture.put(None)
        self._tx_pending = 0
        if tx is not None:tx.close()
        elif sender is not None and hasattr(sender, 'invalidate'):sender.invalidate()
        if reader is not None:
            reader.request_stop()
            token=object();self._serial_closing=token
            released=threading.Event();self._serial_released=released
            self.open_btn.setEnabled(False)
            try:self._writer.push("SESSION", "END")
            except Exception:pass
            self._publish_serial_state()
            def cleanup():
                error=''
                try:
                    for method in ('cancel_write','cancel_read'):
                        callback=getattr(reader._port,method,None)
                        if callback:
                            try:callback()
                            except Exception:pass
                    reader.stop(raise_on_close=True)
                except Exception as exc:
                    error = str(exc) or type(exc).__name__
                if not error:released.set()
                try:self._serial_closed.emit(token,error)
                except RuntimeError:pass
            threading.Thread(target=cleanup,daemon=True).start()
        self._flush_timer.stop()
        self._flush_to_view()

    # ---- AI 命令桥（批22）：CLI send 经此由 GUI 代发，TX/RX 全走 GUI 显示与落盘 ----

    def _start_bridge(self):
        """启动命令桥（GUI 运行期间常驻），端口写入 runtime.json 供 AI 发现"""
        try:
            from aibox.core.ai_bridge import AIBridgeServer
            from aibox.core.runtime_info import update_runtime_bridge
            self._bridge = AIBridgeServer(self._bridge_handle)
            bridge_port = self._bridge.start()
            update_runtime_bridge(bridge_port)
            return bridge_port
        except Exception:
            self._bridge = None  # 桥启动失败不阻断主功能（仅失去 CLI 代发能力）
            return None

    def _stop_bridge(self):
        """停止命令桥并从 runtime.json 摘除端口"""
        if self._bridge is None:
            return
        try:
            self._bridge.stop()
        finally:
            self._bridge = None
        try:
            from aibox.core.runtime_info import update_runtime_bridge
            update_runtime_bridge(None)
        except Exception:
            pass

    def _bridge_handle(self, req):
        """Validate the selected process again before touching this window."""
        target = req.get('target_pid')
        if target is not None and target != os.getpid():
            return dict(ok=False, error='命令桥 PID 已变化，请重新运行 where 核对窗口')
        cmd = req.get('cmd', 'send')
        if cmd not in ('status', 'open', 'close', 'send'):
            return dict(ok=False, error='未知命令桥操作')
        if cmd in ('open', 'send'):
            try:
                req = dict(req, baud=bridge_baud(req.get('baud')))
            except ValueError as exc:
                return dict(ok=False, error=str(exc))
        error = self._bridge_unavailable(cmd)
        if error:
            return error
        reply = self._bridge_send(req) if cmd == 'send' else self._bridge_control(cmd, req)
        return dict(reply, pid=os.getpid())

    def _bridge_unavailable(self, action):
        if self._bridge_shutdown:
            return dict(ok=False, error='窗口正在退出，本次操作未执行')
        if self._workspace_switching:
            return dict(ok=False, error='工程切换中，请稍后重试')
        if action not in ('status', 'close') and self.reconnect.active:
            return dict(ok=False, error='主串口正在重连，请先核对设备，未执行')
        if action != 'status' and (self._flash_busy or self.modbus_page.owns_serial or
                                   self.esp_page.active or self._automation_active()):
            return dict(ok=False, error='Modbus RTU、ESP 或自动化任务正在占用串口')
        return None

    def _bridge_control(self, action, req):
        """Run the check and the associated GUI action together on the Qt thread."""
        future = Future()
        self._bridge_ctl.emit(dict(action=action, port=str(req.get('port') or '').strip(),
                                   baud=str(req.get('baud') or '').strip(), future=future))
        try:
            reply = future.result(timeout=5)
        except FutureTimeout:
            future.cancel()  # Prevent a still-queued command from running after timeout.
            return dict(ok=False, error='等待 GUI 处理超时，结果未确认，未自动重试')
        released = reply.pop('_released', None)
        if released is not None and not released.wait(5):
            return dict(ok=False, connected=False, closing=True, error='关闭串口超时，驱动尚未确认释放')
        return reply

    def _handle_bridge_ctl(self, req):
        future = req['future']
        if not future.set_running_or_notify_cancel():
            return
        try:
            reply = self._bridge_unavailable(req['action']) or self._apply_bridge_control(req)
        except Exception as exc:
            reply = dict(ok=False, error=str(exc))
        future.set_result(reply)

    def _apply_bridge_control(self, req):
        """Only an explicit open may change the configured port of an idle window."""
        action, port = req['action'], req['port']
        connected = self._sender is not None
        current = self._connected_port or self._closing_port or (
            self.reconnect.port if self.reconnect.active else self.port_box.currentText().strip())
        claims = self._serial_owners()
        claim = next((row for row in claims if same_serial_port(row['port'], port or current)), None)
        if port and claim and (claim['owner'] != 'main' or
                               (action == 'status' and not same_serial_port(current, port))):
            if action != 'status':
                from aibox.core.runtime_info import serial_conflict
                return dict(ok=False, error=serial_conflict(claim))
            return dict(ok=True, connected=claim['state'] == 'connected',
                        closing=claim['state'] in ('closing', 'close_failed'), serial_owners=claims,
                        serial_reconnect=self.reconnect.snapshot(), **claim)
        if port and (connected or action != 'open') and not same_serial_port(current, port):
            return dict(ok=False, connected=connected, port=current,
                        error=f'GUI 端口 {current} 与请求的 {port} 不一致，未操作')
        if action == 'status':
            return dict(ok=True, connected=connected, closing=not self._serial_released.is_set(),
                        port=current, baud=str(self._connected_baud or self._closing_baud
                                               or (self.reconnect.baud if self.reconnect.active else self.baud_box.currentText().strip())),
                        owner=claim['owner'] if claim else None, serial_owners=claims,
                        serial_reconnect=self.reconnect.snapshot(),
                        task_busy=self._flash_busy, log_dir=self._log_dir,
                        project_path=str(self._project.path) if self._project else None)
        if action == 'close':
            already_closed = not connected and self._serial_released.is_set() and not self.reconnect.active
            if connected or self.reconnect.active:
                self.handle_close()
            if self.reconnect.active:
                return dict(ok=False, connected=False, closing=True, error='已取消重连，驱动尚未确认释放')
            return dict(ok=True, connected=False, already_closed=already_closed,
                        _released=self._serial_released)
        if connected and req['baud'] and int(req['baud']) != self._connected_baud:
            return dict(ok=False, baud=self._connected_baud, error='已连接的波特率与请求不一致，未切换')
        if not connected:
            if not self._serial_released.is_set():
                return dict(ok=False, connected=False, closing=True, error='旧串口正在关闭')
            if action == 'open' and port:
                self.port_box.setCurrentText(port)
            if req['baud']:
                self.baud_box.setCurrentText(req['baud'])
            self.handle_open()
            if self._sender is None:
                return dict(ok=False, connected=False, error='打开串口失败，' + self.statusBar().currentMessage())
        return dict(ok=True, connected=True, already_open=connected, port=self._connected_port,
                    baud=str(self._connected_baud))

    def _bridge_send(self, req):
        """命令桥 send 代发（批22 逻辑）：编码 → Sender 通道 → 可选 expect 等回应。

        - GUI 未开串口 → 信号排队回主线程自动打开（按窗口当前配置，保持打开）
        - 发送与 TX 落盘复用 UI 同一通道（Sender），显示/日志/计数与手动发送一致
        - expect 在读取线程捕获队列上匹配（wait_expect），回包照常全量落盘
        """
        import math
        import queue as _queue

        from aibox.core.ai_bridge import wait_expect
        from aibox.core.serial_guard import permitted, wait_write

        started = time.monotonic()
        permit = req.get('permit')
        if not permitted(permit):
            return dict(ok=False, sent_bytes=0, error='串口任务已取消或到期，未发送')
        req_port = str(req.get("port") or "").strip()
        expect = req.get("expect") or ""
        timeout = req.get("timeout", 3)
        if not isinstance(expect, str) or type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
            return dict(ok=False, error='expect 应为文本，timeout 应为正的有限秒数')
        from aibox.core.serial_params import framing
        try:
            requested = framing(req['serial_params']) if 'serial_params' in req else None
        except ValueError as exc:
            return dict(ok=False, error=str(exc))
        if req.get('match', 'contains') not in ('contains', 'line'):
            return dict(ok=False, error='未知串口匹配方式，未发送')
        if req.get('match') == 'line' and (not expect or '\r' in expect or '\n' in expect):
            return dict(ok=False, error='整行匹配须提供不含换行符的 expect，未发送')
        # ---- 编码（与 handle_send 同规则：HEX 去 0x/空格，crlf 按字节追加）----
        text = str(req.get("text") or "")
        hexstr = str(req.get("hex") or "")
        is_hex = bool(hexstr)
        try:
            if is_hex:
                data = bytes.fromhex(hexstr.replace("0x", "").replace("0X", "")
                                     .replace(" ", ""))
            else:
                data = text.encode("utf-8", errors="replace")
            if req.get("crlf"):
                data += b"\r\n"
        except ValueError:
            return {"ok": False, "error": "非法 HEX 输入: %s" % hexstr}
        if not data or (not is_hex and not data.strip()):
            return {"ok": False, "error": "空内容不发送（与 UI 发送规则一致）"}
        # ---- 发送：与 UI 同一 Sender 通道，TX 显示/落盘/计数完全一致 ----
        if is_hex:
            log_text = data.hex(" ")
        else:
            log_text = (data.decode("utf-8", errors="replace")
                        .replace("\r\n", "\\r\\n")
                        .replace("\r", "\\r").replace("\n", "\\n"))
        if len(data) > MAX_FRAME_BYTES:
            return dict(ok=False, error='单次数据不能超过 1 MiB')
        auto_opened = False
        sender = self._sender
        if sender is None:
            if req.get('require_connected'):
                return dict(ok=False, error='目标串口已经断开，未重新打开或发送')
            opened = self._bridge_control('send_open', req)
            if not opened['ok']:
                return opened
            auto_opened = not opened['already_open']
            sender = self._sender
        cur_port = self._connected_port
        cur_baud = self._connected_baud
        if requested is not None and requested != self._connected_framing:
            return dict(ok=False, error='已连接的串口帧参数与请求不一致，未发送')
        if req.get('baud') is not None and req['baud'] != cur_baud:
            return dict(ok=False, baud=cur_baud, error='已连接的波特率与请求不一致，未发送')
        if req_port and not same_serial_port(req_port, cur_port):
            return dict(ok=False, error=f'GUI 端口 {cur_port} 与请求的 {req_port} 不一致，未发送')
        tx = self._tx_queue
        if sender is None or tx is None or tx.sender is not sender:
            return dict(ok=False, error='发送前串口状态已变化，未发送')
        cap = _queue.Queue() if expect else None
        try:
            def before_write():
                # Activate capture when this command reaches the writer, not while
                # older manual/network packets are still ahead of it in the queue.
                if self._sender is not sender:raise RuntimeError('发送前串口已关闭')
                if not permitted(permit, check_owner=True):
                    return False
                if cap is not None:
                    self._rx_capture=cap
                    if self._sender is not sender:
                        if self._rx_capture is cap:self._rx_capture=None
                        cap.put(None)
                        raise RuntimeError('发送前串口已关闭')
                return True
            future = tx.submit(lambda: sender.send_bytes(data, log=log_text, before_write=before_write))
            try:
                n = wait_write(future, permit, WRITE_TIMEOUT + 1)
                if not n:
                    return dict(ok=False, sent_bytes=0, error='串口任务已取消或到期，未发送')
            except Exception as exc:
                # A timed-out queued command must never be sent later or replayed directly.
                tx.close()
                try:self._tx_done.emit(sender,dict(source='bridge',data=data,log=log_text),0,str(exc) or '命令桥写入超时')
                except RuntimeError:pass
                return dict(ok=False,error=str(exc) or '命令桥写入超时；未重试')
            try:self._tx_done.emit(sender,dict(source='bridge',data=data,log=log_text),n,'')
            except RuntimeError:pass
            result = {"ok": True, "port": cur_port, "baud": cur_baud, "sent_bytes": n, "sent_hex": data.hex(" "),
                      "expected": expect or None, "expected_found": None,
                      "elapsed_s": round(time.monotonic() - started, 3), "auto_opened": auto_opened}
            if expect:
                def capture(remaining):
                    if not permitted(permit):
                        return None
                    return cap.get(timeout=min(remaining, .05) if permit else remaining)
                matched,buf=wait_expect(capture,expect.encode('utf-8'),timeout,match=req.get('match','contains'),max_bytes=1024**2)
                result.update(expected_found=matched,reply_text=buf.decode('utf-8',errors='replace'),reply_hex=buf.hex(' '),elapsed_s=round(time.monotonic()-started,3))
                if self._sender is not sender:result.update(ok=False,error='等待应答时串口已关闭，未自动重试')
            if not permitted(permit):
                result.update(ok=False, error='串口任务已取消或到期，数据已写入，未自动重试')
            return result
        except Exception as exc:
            return dict(ok=False,error=str(exc))
        finally:
            if self._rx_capture is cap:self._rx_capture=None

    # ---- 网络透传转发（批14 功能B）----

    def handle_forward_toggle(self):
        """启动/停止网络转发：启动要求串口已连接（透传对端），断开串口自动停止"""
        if self._fwd is not None and self._fwd.status()["running"]:
            self._stop_forward()
            self.statusBar().showMessage("网络转发已停止")
            return
        if self._sender is None:
            self.statusBar().showMessage("启动转发失败: 请先打开串口")
            return
        mode_map = {"TCP客户端": "tcp_client", "TCP服务器": "tcp_server", "UDP": "udp"}
        mode = mode_map.get(self.forward_mode_box.currentText())
        addr = self.forward_addr_edit.text().strip()
        try:
            # 网络来数据经信号排队回主线程（后台 socket 线程不直接碰 UI/串口）
            fwd = NetworkForwarder(mode, addr, on_to_serial=lambda data: self._net_to_serial.emit(data, fwd),
                                   on_event=network_observer(self.protocol_page.capture, mode))
            fwd.start()
        except (ValueError, OSError) as exc:
            self.statusBar().showMessage("启动转发失败: %s" % exc)
            return
        self._fwd = fwd
        self.forward_btn.setText("停止转发")
        self.forward_mode_box.setEnabled(False)
        self.forward_addr_edit.setEnabled(False)
        self.forward_status_label.setText('当前地址  ' + addr)
        self.statusBar().showMessage("网络转发已启动")

    def _stop_forward(self):
        """停止转发并恢复控件状态（幂等）"""
        if self._fwd is not None:
            self._fwd.stop()
            self._fwd = None
        self.forward_btn.setText("启动转发")
        self.forward_mode_box.setEnabled(True)
        self.forward_addr_edit.setEnabled(True)
        self.forward_status_label.setText("")

    def _handle_net_data(self, data, source=None):
        """网络来数据 → 写串口（TX 语义）：复用 send_bytes 落盘，UI 显示橙色 TX 行"""
        if self._sender is None or (source is not None and source is not self._fwd):
            return
        log_text = data.hex(" ")
        if self._flash_busy:return
        sender=self._sender
        self._submit_tx(lambda:sender.send_bytes(data,log=log_text),dict(source='network',data=data,log=log_text))

    # ---- 网络助手（批15，纯 TCP/UDP 调试，与串口无关）----

    def handle_assist_toggle(self):
        """连接/断开网络助手：三模式建连，收发均在后台线程经信号回主线程"""
        if self._assist is not None and self._assist.status()["running"]:
            self._stop_assist()
            self.statusBar().showMessage("网络助手已断开")
            return
        mode_map = {"TCP客户端": "tcp_client", "TCP服务器": "tcp_server", "UDP": "udp"}
        mode = mode_map.get(self.assist_mode_box.currentText())
        addr = self.assist_addr_edit.text().strip()
        try:
            # 网络来数据经信号排队回主线程上屏（后台 socket 线程不碰 UI）
            fwd = NetworkForwarder(mode, addr, on_to_serial=self._assist_data.emit, on_event=network_observer(self.protocol_page.capture,mode))
            fwd.start()
        except (ValueError, OSError) as exc:
            self.assist_status_label.show_value('连接失败', 'error')
            self.statusBar().showMessage("网络助手连接失败: %s" % exc)
            return
        self._assist = fwd
        self.assist_btn.setText("断开")
        self.assist_mode_box.setEnabled(False)
        self.assist_addr_edit.setEnabled(False)
        self._update_assist_status()
        self.statusBar().showMessage('网络助手' + self.assist_status_label.text())

    def _update_assist_status(self):
        if self._assist is not None:
            self.assist_status_label.show_value(*network_status(self._assist))

    def _stop_assist(self):
        """断开网络助手并恢复控件状态（幂等）"""
        if self._assist is not None:
            self._assist.stop()
            self._assist = None
        self.assist_btn.setText("连接")
        self.assist_mode_box.setEnabled(True)
        self.assist_addr_edit.setEnabled(True)
        self.assist_status_label.show_value('未连接', 'muted')

    def handle_assist_send(self):
        """网络助手发送：文本模式原样 UTF-8，HEX 模式按 0xAA/AA 兼容解码"""
        if self._assist is None or not self._assist.status()["running"]:
            self.statusBar().showMessage("网络助手未连接")
            return
        if self._assist.mode == 'tcp_server' and not self._assist.status()['clients']:
            self._update_assist_status()
            self.statusBar().showMessage('正在监听，尚无客户端连接')
            return
        text = self.assist_input.text()
        if not text.strip():
            return
        if self.assist_hex_box.isChecked():
            try:
                data = bytes.fromhex(text.replace("0x", "").replace("0X", "").replace(" ", ""))
            except ValueError:
                self.statusBar().showMessage("非法 HEX 输入: %s" % text)
                return
        else:
            data = text.encode("utf-8")
        try:
            self._assist.send_to_net(data)
        except OSError as exc:
            self.statusBar().showMessage("发送失败: %s" % exc)
            return
        self._append_assist("TX", data)
        self.statusBar().showMessage("网络助手已发送 %d 字节" % len(data))

    def _handle_assist_data(self, data):
        """网络来数据上屏（RX），不落盘不进串口日志"""
        self._append_assist("RX", data)

    def _append_assist(self, direction, data):
        """收发区追加一行：文本模式原样渲染，HEX 模式按空格分隔字节串"""
        total, count = self._assist_totals[direction]
        total += len(data)
        count += 1
        self._assist_totals[direction] = (total, count)
        self.assist_counts[direction].setText(f'{direction} {total:,} B · {count:,} 次')
        if self.assist_hex_box.isChecked():
            body = data.hex(" ")
        else:
            body = data.decode("utf-8", errors="replace")
        from PySide6.QtCore import QTime
        self.assist_view.appendPlainText(
            "[%s] [%s] %s" % (QTime.currentTime().toString("HH:mm:ss.zzz"), direction, body)
        )
        self.assist_view.moveCursor(QTextCursor.MoveOperation.End)

    # ---- 配置持久化（关闭保存，重启恢复）----

    def _load_settings(self):
        self._loading_settings = True
        self.toolbox._routing = True
        try:
            self._apply_saved_settings()
        finally:
            self._loading_settings = False
            self.toolbox._routing = False
        from aibox.ui.tool_catalog import CATALOG
        route = CATALOG.get(self.toolbox.current_route)
        if route:
            self.toolbox._routing = True
            try:self.toolbox._select_panel(route)
            finally:self.toolbox._routing = False
        self.tabs.updateGeometry()

    def _apply_saved_settings(self):
        """启动时从 config.json 恢复 UI 设置：勾选项、串口参数、显示/发送选项"""
        # 告警规则列表回显（引擎启动时已从 alert_rules 构建，与 cfg 无关）
        self._refresh_alert_list()
        if self._cfg is None:
            return
        cfg = self._cfg.load()
        self.firmware_page.restore_settings(cfg.get("firmware_tools", {}))
        self.calculators_page.restore_settings(cfg.get("calculators", {}))
        self.modbus_page.restore_settings(cfg.get("modbus", {}))
        self.esp_page.restore_settings(cfg.get('esp', {}))
        self.network_tools_page.restore_settings(cfg.get('network_tools', {}))
        self.resources_page.restore_settings(cfg.get('resources', {}))
        self.ble_page.restore_settings(cfg.get('ble', {}))
        self.lora_page.restore_settings(cfg.get('lora', {}))
        self.can_page.restore_settings(cfg.get('can', {}))
        self.protocol_page.restore_settings(cfg.get('protocol', {}))
        self.codec_page.restore_settings(cfg.get('codec', {}))
        self.debug_page.restore_settings(cfg.get('debug', {}))
        self.production_page.restore_settings(cfg.get('production', {}))
        self.terminal_page.restore_settings(cfg.get('terminal', {}))
        self.dual_serial_page.restore_settings(cfg.get('dual_serial', {}))
        try:
            self.device_panel.restore(cfg.get('device_panel', {}))
        except ValueError as exc:
            self.device_panel.restore({})
            self.device_panel.status.setText('面板配置无效 ' + str(exc))
        self.simulator_page.clear_scene()
        self.stm32_page.restore_settings(cfg.get('stm32', {}))
        self.linux_page.restore_settings(cfg.get('linux', {}))
        self.automation_page.restore_settings(cfg.get('automation', {}))
        flash = cfg.get("flash", {})
        self.boot_fw_input.setText(str(flash.get("boot_firmware", "")))
        self.flash_input.setText(str(flash.get("probe_firmware", "")))
        self.flash_board.clear()
        self.programmer.restore(flash)
        self.combo_boot.setCurrentText(str(flash.get("boot_protocol", "")))
        probe_index = self.combo_flasher.findData(flash.get("probe_type", ""))
        if probe_index >= 0:
            self.combo_flasher.setCurrentIndex(probe_index)
        # 批10：恢复窗口几何（尺寸/位置），布局不被打回默认
        geo = cfg.get("geometry")
        if geo and not self._workspace_switching:
            try:
                self.restoreGeometry(QByteArray.fromHex(geo.encode("ascii")))
            except Exception:
                pass  # 几何数据异常时保持默认窗口大小
        # 串口参数：端口/波特率/数据位/停止位/校验
        if "port" in cfg:
            self.port_box.setCurrentText(cfg["port"])
        if cfg.get("baud"):
            self.baud_box.setCurrentText(str(cfg["baud"]))
        params = cfg.get("serial_params", {})
        for box, key in (
            (self.databits_box, "databits"),
            (self.stopbits_box, "stopbits"),
            (self.parity_box, "parity"),
        ):
            if params.get(key):
                box.setCurrentText(str(params[key]))
        # 显示选项⑦⑧⑩与显示模式、发送选项①②⑥
        ui = cfg.get("ui", {})
        self.chk_auto_reconnect.setChecked(ui.get('auto_reconnect') == 1)
        self.chk_timestamp.setChecked(bool(ui.get("timestamp", False)))
        self.chk_lineno.setChecked(bool(ui.get("lineno", False)))
        self.chk_hide_tx.setChecked(bool(ui.get("hide_tx", False)))
        if ui.get("font_size"):
            self.spin_font.setValue(int(ui["font_size"]))
        if ui.get("crlf"):
            self.crlf_box.setCurrentText(ui["crlf"])
        if ui.get("checksum"):  # 批12：恢复发送校验算法选择
            self.checksum_box.setCurrentText(ui["checksum"])
        if ui.get("send_mode"):
            self.send_mode_box.setCurrentText(ui["send_mode"])
        self.display_mode_box.setCurrentText("HEX" if ui.get("display_mode") == "hex" else "文本")
        self.filter_mode_box.setCurrentText("HEX" if ui.get("filter_mode") == "HEX" else "原文")
        self._set_serial_filters(ui.get("filter_include"), ui.get("filter_exclude"))
        # 批12 功能④：恢复 AT 命令模式勾选
        self.chk_at.setChecked(bool(ui.get("at_mode", False)))
        # 批13：恢复异常监控弹窗勾选与防抖秒数
        self.chk_popup.setChecked(bool(ui.get("alert_popup", False)))
        self.spin_popup_debounce.setValue(int(ui.get("popup_debounce", POPUP_DEBOUNCE_S)))
        self.popup_trigger_edit.setText(
            str(ui.get("popup_trigger", POPUP_TRIGGER_DEFAULT))
        )
        # 批14：恢复网络转发模式与地址（不自动启动）
        if ui.get("forward_mode") in ("关闭", "TCP客户端", "TCP服务器", "UDP"):
            self.forward_mode_box.setCurrentText(ui["forward_mode"])
        self.forward_addr_edit.setText(str(ui.get("forward_addr", "")))
        # 批15：恢复网络助手模式/地址/HEX（不自动连接）
        if ui.get("assist_mode") in ("TCP客户端", "TCP服务器", "UDP"):
            self.assist_mode_box.setCurrentText(ui["assist_mode"])
        self.assist_addr_edit.setText(str(ui.get("assist_addr", "")))
        self.assist_hex_box.setChecked(bool(ui.get("assist_hex", False)))
        # 批12 功能①：恢复曲线提取规则
        self.plot_pattern_edit.setText(str(ui.get("plot_pattern", "")))
        # 批12 功能②：恢复协议帧解析模板（勾选触发 handle_frame_apply 重建解析器）
        self.frame_header_edit.setText(str(ui.get("frame_header", "AA 55")))
        if "frame_len_off" in ui:
            self.spin_frame_len_off.setValue(int(ui["frame_len_off"]))
        if ui.get("frame_len_size") in ("1", "2"):
            self.combo_frame_len_size.setCurrentText(ui["frame_len_size"])
        if ui.get("frame_crc") in FRAME_CRC_MAP:
            self.frame_crc_box.setCurrentText(ui["frame_crc"])
        self.frame_fields_edit.setText(str(ui.get("frame_fields", "")))
        self.chk_frame.setChecked(bool(ui.get("frame_enable", False)))
        # 自动清理策略（批7：保留天数 + 总大小上限，0=永久/不限），启动即生效
        clean = cfg.get("clean", {})
        if "keep_days" in clean or "total_mb" in clean:
            keep_days = int(clean.get("keep_days") or 0) or None
            total_mb = int(clean.get("total_mb") or 0) or None
            self.spin_keep_days.setValue(int(clean.get("keep_days") or 0))
            self.spin_total_mb.setValue(int(clean.get("total_mb") or 0))
            if self._writer is not None:
                self._writer.update_limits(
                    max_file_bytes=DEFAULT_MAX_FILE_BYTES,
                    max_total_bytes=(total_mb * 1024 * 1024) if total_mb else None,
                    keep_days=keep_days,
                )
                if self._timeline is not None:
                    self._timeline.update_limits((total_mb * 1024 * 1024) if total_mb else None, keep_days)

    def _load_history(self):
        """⑤ 启动时从 config.json 恢复发送历史（批9 持久化：新窗口回显上次记录）"""
        self._history = []
        self.history_box.blockSignals(True)
        self.history_box.clear()
        self.history_box.blockSignals(False)
        if self._cfg is None:
            return
        history = self._cfg.load().get("send_history") or []
        if not history:
            return
        self._history = list(history)[:HISTORY_MAX]
        self.history_box.blockSignals(True)
        self.history_box.clear()
        self.history_box.addItems(self._history)
        self.history_box.setCurrentIndex(-1)  # 不自动回填干扰输入
        self.history_box.blockSignals(False)

    def _collect_settings(self):
        """收集当前 UI 设置为可持久化 dict（串口参数 + 勾选项/下拉/字号）"""
        try:
            baud = int(self.baud_box.currentText().strip())
        except ValueError:  # 批11：自定义波特率输入非法时回退默认，不阻断保存
            baud = 115200
        return {
            "toolbox": self.toolbox.settings(),
            "port": self.port_box.currentText().strip(),
            "baud": baud,
            # 批10：窗口几何（hex 序列化），下次启动恢复尺寸/位置
            "geometry": bytes(self.saveGeometry().toHex()).decode("ascii"),
            "firmware_tools": self.firmware_page.settings(),
            "calculators": self.calculators_page.settings(),
            "modbus": self.modbus_page.settings(),
            "esp": self.esp_page.settings(),
            "network_tools": self.network_tools_page.settings(),
            "resources": self.resources_page.settings(),
            "ble": self.ble_page.settings(),
            "lora": self.lora_page.settings(),
            "can": self.can_page.settings(),
            "protocol": self.protocol_page.settings(),
            "codec": self.codec_page.settings(),
            "debug": self.debug_page.settings(),
            "production": self.production_page.settings(),
            "terminal": self.terminal_page.settings(),
            "dual_serial": self.dual_serial_page.settings(),
            "device_panel": self.device_panel.settings(),
            "stm32": self.stm32_page.settings(),
            "linux": self.linux_page.settings(),
            "automation": self.automation_page.settings(),
            "quick_buttons": self._collect_quick_presets(),
            "send_history": list(self._history),
            "flash": {
                **self.programmer.settings(),
                "boot_firmware": self.boot_fw_input.text(),
                "probe_firmware": self.flash_input.text(),
                "boot_protocol": self.combo_boot.currentText(),
                "probe_type": self.combo_flasher.currentData(),
            },
            "serial_params": {
                "databits": self.databits_box.currentText(),
                "stopbits": self.stopbits_box.currentText(),
                "parity": self.parity_box.currentText(),
            },
            "ui": {
                "auto_reconnect": self.chk_auto_reconnect.isChecked(),
                "timestamp": self.chk_timestamp.isChecked(),
                "lineno": self.chk_lineno.isChecked(),
                "hide_tx": self.chk_hide_tx.isChecked(),
                "font_size": self.spin_font.value(),
                "crlf": self.crlf_box.currentText(),
                "checksum": self.checksum_box.currentText(),  # 批12：发送校验算法
                "send_mode": self.send_mode_box.currentText(),
                "display_mode": "hex" if self._display_mode == "hex" else "text",
                "filter_mode": self.filter_mode_box.currentText(),
                "filter_include": list(self._filter_include),
                "filter_exclude": list(self._filter_exclude),
                "at_mode": self.chk_at.isChecked(),  # 批12：AT 命令模式
                "alert_popup": self.chk_popup.isChecked(),  # 批13：异常监控弹窗
                "popup_debounce": self.spin_popup_debounce.value(),  # 批13：弹窗防抖秒数
                "popup_trigger": self.popup_trigger_edit.text(),  # 批13：弹窗触发词
                "forward_mode": self.forward_mode_box.currentText(),  # 批14：转发模式
                "forward_addr": self.forward_addr_edit.text(),  # 批14：转发地址
                "assist_mode": self.assist_mode_box.currentText(),  # 批15：助手模式
                "assist_addr": self.assist_addr_edit.text(),  # 批15：助手地址
                "assist_hex": self.assist_hex_box.isChecked(),  # 批15：助手 HEX 收发
                "plot_pattern": self.plot_pattern_edit.text(),  # 批12：曲线提取规则
                # 批12 功能②：协议帧解析模板
                "frame_enable": self.chk_frame.isChecked(),
                "frame_header": self.frame_header_edit.text(),
                "frame_len_off": self.spin_frame_len_off.value(),
                "frame_len_size": self.combo_frame_len_size.currentText(),
                "frame_crc": self.frame_crc_box.currentText(),
                "frame_fields": self.frame_fields_edit.text(),
            },
            # 告警规则随配置保存（引擎序列化，disk 字段由 load 合并保留）
            "alert_rules": self._alert.rules if self._alert is not None else [],
            # 自动清理策略（批7：0=永久/不限）
            "clean": {
                "keep_days": self.spin_keep_days.value(),
                "total_mb": self.spin_total_mb.value(),
            },
        }

    def _save_settings(self):
        """保存 UI 设置到 config.json：合并写入，不覆盖 alert_rules/disk 等其他配置"""
        if self._cfg is None or self._loading_settings:
            return
        settings = {**self._cfg.load(), **self._collect_settings()}
        # Remove the legacy connection setting when saving an existing configuration.
        settings.pop('inventory', None)
        self._cfg.save(settings)

    def closeEvent(self, event):
        """窗口关闭：先保存 UI 设置（下次启动恢复），再清理连接"""
        if self.fault_panel.active:
            event.ignore()
            if not self.fault_panel._cancel.is_set():
                self.fault_panel.stop('window_closed')
            if not getattr(self, '_waiting_for_report', False):
                self._waiting_for_report = True
                self.fault_panel.activity_changed.connect(self._after_capture, Qt.SingleShotConnection)
            return
        try:
            self._save_settings()
        except (OSError, ValueError, TypeError) as exc:
            self.statusBar().showMessage('保存失败，窗口已保留：%s；请检查工程文件权限或导出工程配置' % exc)
            event.ignore()
            return
        self.data_page.shutdown()
        self.library_page.shutdown()
        self.firmware_page.shutdown()
        self.calculators_page.shutdown()
        self.modbus_page.shutdown()
        self.esp_page.shutdown()
        self.network_tools_page.shutdown()
        self.resources_page.shutdown()
        self.shared_connections.shutdown()
        self.hid_page.shutdown()
        self.ble_page.shutdown()
        self.lora_page.shutdown()
        self.can_page.shutdown()
        self.analysis_page.shutdown()
        self.protocol_page.shutdown()
        self.codec_page.shutdown()
        self.debug_page.shutdown()
        self.production_page.shutdown()
        self.diagnostics_page.shutdown()
        self.terminal_page.shutdown()
        self.dual_serial_page.shutdown()
        self.simulator_page.shutdown()
        self.stm32_page.shutdown()
        self.linux_page.shutdown()
        self.forward_page.shutdown()
        self.reports_page.shutdown()
        self.toolbox.shutdown()
        self.devices_page.shutdown()
        self.automation_page.shutdown()
        self.timeline_page.shutdown()
        self.shutdown()
        self.close_workspace_resources()
        super().closeEvent(event)

    # ---- 发送（T2-2）----

    def handle_send(self):
        """发送按钮/回车触发：按发送模式编码发出，成功后显示橙色 TX 行（AC-003/011/012）

        sscom 扩展：② 自动追加回车换行；① 隐藏发送时 TX 不显示但仍入缓冲与落盘。
        """
        if self._sender is None:
            self.statusBar().showMessage("发送失败: 串口未连接")
            return
        text = self.send_input.text()
        # ② 自动回车：按所选换行方式追加到实际发出的数据尾部
        crlf = {"\\r\\n": "\r\n", "\\n": "\n"}.get(self.crlf_box.currentText(), "")
        is_hex = self.send_mode_box.currentText() == "HEX"
        try:
            if is_hex:
                # HEX 模式：换行以字节 token 追加（此前拼进字符串被 split 吞掉，回车实际不生效）
                payload = (text + " " + crlf.encode("ascii").hex(" ")) if crlf else text
                data = Sender._parse_hex(payload)
            else:
                payload = text + crlf
                data = payload.encode("utf-8", errors="replace")
        except ValueError as exc:
            self.statusBar().showMessage(str(exc))
            return
        # 空输入保护（AC-011）：与原 Sender 行为一致，空/纯空白不发送
        if is_hex:
            if not data:
                return
        elif not data.strip():
            return
        # 批12 功能③：按所选算法在数据尾部附加校验字节（"无"时原样返回）
        algo = self.checksum_box.currentText()
        try:
            final = append_checksum(data, algo)
        except ValueError as exc:
            self.statusBar().showMessage(str(exc))
            return
        cs_tail = final[len(data):]  # 本次附加的校验字节（可能为空）
        if is_hex:
            log_text = final.hex(" ")  # 显示/落盘用可见 hex 表示（含校验字节）
        else:
            # 落盘/显示用可见表示：真实换行转义成 \r\n 字面量 →
            # 1) 能看出这次发送是否带回车；2) 日志始终单行，不破坏 AI 读取（AC-014/017）
            log_text = (
                data.decode("utf-8", errors="replace")
                .replace("\r\n", "\\r\\n").replace("\r", "\\r").replace("\n", "\\n")
            )
            if cs_tail:  # 附加了校验：以 hex 后缀显式标注，AI/人都能看出校验内容
                log_text += " +CS:" + cs_tail.hex(" ")
        sender = self._sender
        if self._flash_busy:
            self.statusBar().showMessage('烧录期间不能发送串口数据')
            return
        if len(final)>MAX_FRAME_BYTES:
            self.statusBar().showMessage('发送失败：单次数据不能超过 1 MiB')
            return
        if cs_tail:action=lambda:sender.send_bytes(final, log=log_text)
        elif is_hex:action=lambda:sender.send_hex(payload, log=log_text)
        else:action=lambda:sender.send_text(payload, log=log_text)
        self._submit_tx(action, dict(source='manual', data=final, log=log_text, text=text))

    def _submit_tx(self, action, metadata):
        sender=self._sender
        if sender is None:return None
        if len(metadata['data'])>MAX_FRAME_BYTES:
            self.statusBar().showMessage('发送失败：单次数据不能超过 1 MiB');return None
        if self._tx_queue is None or self._tx_queue.sender is not sender:
            self._tx_queue=SerialWriteQueue(sender)
        try:future=self._tx_queue.submit(action)
        except RuntimeError as exc:
            self._timer.stop();self._timer_active=False;self.btn_timer_send.setText('开始定时')
            self._stop_forward()
            self.statusBar().showMessage(str(exc));return None
        self._tx_pending+=1
        def completed(done):
            try:n,error=done.result(),''
            except Exception as exc:n,error=0,str(exc)
            try:self._tx_done.emit(sender,metadata,n,error)
            except RuntimeError:pass
        future.add_done_callback(completed)
        self.statusBar().showMessage('发送已排队（%d），等待驱动完成' % self._tx_pending)
        return future

    def _on_tx_done(self, sender, metadata, n, error):
        if self._sender is not sender:return
        if metadata['source']!='bridge':self._tx_pending=max(0,self._tx_pending-1)
        if metadata['source'] == 'panel':
            self.device_panel.sent(metadata['key'], n, error)
        if error:
            if self.reconnect.state == 'armed':
                self._handle_disconnected()
            else:
                self.handle_close()
            self._stop_forward()
            self.statusBar().showMessage('发送失败：'+error+'；未自动重试，请确认蓝牙连接后重新打开串口')
            if metadata['source']=='terminal':self.terminal_page.status.setText('终端发送失败：'+error+'；未自动重试')
            return
        if n:self.protocol_page.capture.add('serial',getattr(self,'_protocol_serial_channel','serial'),'TX',metadata['data'])
        if metadata['source']=='terminal':
            if n:
                self._tx_bytes+=n;self._update_stats()
            self.terminal_page.sent(metadata['data'] if n else b'',metadata.get('echo',True))
            return
        if metadata['source']=='manual':
            self._finish_manual_send(n,metadata['data'],metadata['log'],metadata['text'])
        elif n:
            self._tx_bytes+=n;self._update_stats();self._tx_entries.append(metadata['log']);self._events.append(('tx',metadata['data']))
            self.statusBar().showMessage('已发送 %d 字节' % n)

    def _finish_manual_send(self, n, final, log_text, text):
        if n == 0:
            return
        # 批9：累计发送字节数并刷新 RX/TX 计数栏
        self._tx_bytes += n
        self._update_stats()
        # TX 入重建缓冲与事件流（始终保留，供切显示模式/取消隐藏后恢复）
        self._tx_entries.append(log_text)
        # 事件流存实际发送字节（含校验）：终端式渲染按真实换行折行/续行
        self._events.append(("tx", final))
        # ⑤ 发送历史：去重置顶（记录用户原始输入，回填时不含转义/追加换行）
        if text.strip():
            if text in self._history:
                self._history.remove(text)
            self._history.insert(0, text)
            del self._history[HISTORY_MAX:]
            self.history_box.blockSignals(True)
            self.history_box.clear()
            self.history_box.addItems(self._history)
            self.history_box.setCurrentIndex(-1)  # 不自动回填干扰输入
            self.history_box.blockSignals(False)
            if self._cfg is not None:  # ⑤ 持久化：立即写入 config.json，重启可恢复
                self._cfg.save({**self._cfg.load(), "send_history": self._history})
        # ① 隐藏发送：不即时上屏；事件流仍保留，重建时按勾选状态回放
        if not self.chk_hide_tx.isChecked():
            self._ingest("tx", final)
        # 保留发送内容：不清空输入框，使定时发送（④）能重复发出同一内容
        self.statusBar().showMessage("已发送 %d 字节" % n)

    # ---- sscom 批2：回车发送③ / 历史⑤ / 快捷⑥ / 定时④ ----

    @staticmethod
    def _fix_spin_edit_geometry(spin):
        """批11：修正 SpinBox 内嵌文本框几何 —— QSS 下 EditField 会越过上按钮
        左缘（盖住按钮 14px），导致按钮区命中 lineEdit（打字光标 + 点击步进失效）"""
        opt = QStyleOptionSpinBox()
        opt.initFrom(spin)
        st = spin.style()
        up = st.subControlRect(QStyle.CC_SpinBox, opt, QStyle.SC_SpinBoxUp, spin)
        ef = st.subControlRect(QStyle.CC_SpinBox, opt, QStyle.SC_SpinBoxEditField, spin)
        edit = spin.findChild(QLineEdit)
        if edit is not None and ef.right() >= up.left() and up.left() > 0:
            ef.setRight(up.left() - 1)
            edit.setGeometry(ef)

    def eventFilter(self, obj, event):
        """事件过滤：③ 多行发送框回车发送；批11 QSpinBox 上/下按钮与文本区光标区分"""
        if isinstance(obj, QSpinBox):
            et = event.type()
            if et in (QEvent.Type.Resize, QEvent.Type.StyleChange,
                      QEvent.Type.LayoutRequest, QEvent.Type.Polish):
                # Qt 自身会把文本框恢复为重叠布局，待其处理完后异步修正
                QTimer.singleShot(0, lambda sp=obj: self._fix_spin_edit_geometry(sp))
            if et in (QEvent.Type.Enter, QEvent.Type.MouseMove):
                # 悬停上/下按钮 → 选择箭头光标；文本区 → 输入光标（修复按钮上显示打字光标）
                opt = QStyleOptionSpinBox()
                opt.initFrom(obj)
                st = obj.style()
                up = st.subControlRect(QStyle.CC_SpinBox, opt, QStyle.SC_SpinBoxUp, obj)
                dn = st.subControlRect(QStyle.CC_SpinBox, opt, QStyle.SC_SpinBoxDown, obj)
                p = event.position().toPoint()
                over_btn = up.contains(p) or dn.contains(p)
                obj.setCursor(
                    Qt.CursorShape.ArrowCursor if over_btn else Qt.CursorShape.IBeamCursor
                )
            elif et == QEvent.Type.Leave:
                obj.setCursor(Qt.CursorShape.IBeamCursor)
        if obj is self.send_input and event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (
                event.modifiers() & Qt.KeyboardModifier.ShiftModifier
            ):
                self.handle_send()
                return True
        # 批15：网络助手输入框回车发送（getattr 防御：窗口构建早期该控件尚未创建）
        assist_input = getattr(self, "assist_input", None)
        if assist_input is not None and obj is assist_input \
                and event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self.handle_assist_send()
                return True
        return super().eventFilter(obj, event)

    def _on_history_pick(self, text):
        """⑤ 选历史项 → 回填发送框"""
        if text:
            self.send_input.setPlainText(text)
            self.send_input.setFocus()

    def handle_quick(self, btn):
        """⑥ 快捷按钮：把预设文本填入发送框并立即发送"""
        preset = btn.property("preset")
        if preset is None:
            preset = btn.text()
        if not preset or preset.startswith("快捷"):
            self.statusBar().showMessage("请先配置该快捷按钮的预设指令")
            return
        self.send_input.setPlainText(preset)
        self.handle_send()

    def handle_timer_toggle(self):
        """④ 定时发送：开始/停止状态切换，按间隔周期调用 handle_send"""
        if self._timer_active:
            self._timer.stop()
            self._timer_active = False
            self.btn_timer_send.setText("开始定时")
            self.statusBar().showMessage("已停止定时发送")
            return
        if self.reconnect.active or self._sender is None:
            self.statusBar().showMessage('请先连接串口，再开始定时发送')
            return
        if not self.send_input.toPlainText().strip():
            self.statusBar().showMessage("定时发送需要先输入内容")
            return
        self._timer.setInterval(self.spin_interval.value())
        self._timer.start()
        self._timer_active = True
        self.btn_timer_send.setText("停止定时")
        self.statusBar().showMessage("定时发送中（每 %dms）" % self.spin_interval.value())

    # ---- 显示模式切换（AC-012）----

    def handle_open_dir(self):
        """⑮ 打开日志目录：以系统资源管理器打开落盘目录（不存在则先创建）"""
        import os
        import subprocess

        directory = self._log_dir
        try:
            os.makedirs(directory, exist_ok=True)
            if os.name == "nt":
                subprocess.Popen(["explorer", os.path.abspath(directory)])
            else:
                subprocess.Popen(["xdg-open", directory])
        except Exception as exc:
            self.statusBar().showMessage("打开目录失败: %s" % exc)
            return
        self.statusBar().showMessage("已打开日志目录: %s" % directory)

    def set_display_mode(self, mode):
        """切换文本/Hex 显示：清空后按事件流重建显示（叠加⑪过滤/①隐藏，AC-012）"""
        if mode not in ("text", "hex"):
            return
        self._display_mode = mode
        self.log_view.highlighter.hex_mode = mode == 'hex'
        self._rebuild()

    # ---- 终端式渲染（批6）：未带换行续在行尾，遇换行才折行 ----

    def _rebuild(self):
        """按事件流回放重建显示：模式切换/过滤变化/隐藏发送切换共用"""
        self._rebuilding = True
        self.log_view.clear()
        self._reset_line_state()
        try:
            with self._render_batch():
                for kind, data in self._events:
                    if kind == "tx" and self.chk_hide_tx.isChecked():
                        continue  # ① 隐藏发送：事件流保留，回放时跳过
                    self._ingest(kind, data)
        finally:
            self._rebuilding = False

    def _reset_line_state(self):
        """重置末行状态机（重建/折行后回到行首）"""
        self._line_open = False
        self._line_buf = ""
        self._line_raw = ""
        self._line_shown = 0
        self._line_start_rx = True
        self._line_counted = False
        self._line_color = None
        self._lineno = 0
        self._rx_decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')

    def _ingest(self, kind, data):
        """喂入一段 TX/RX 字节：按当前显示模式转文本，逐换行折行/续写上屏"""
        if kind == 'rx_boundary':
            tail = self._rx_decoder.decode(b'', final=True)
            self._rx_decoder.reset()
            if tail and self._display_mode == 'text':
                if self._line_open and not self._line_start_rx:
                    self._close_line()
                self._append_chunk(tail, 'rx')
            return
        # 方向切换即另起一行：TX/RX 是独立事件，不与正在书写的对侧方向行粘连，
        # 保证边收边发时收发内容各自独立成行；同方向未带换行仍按终端式续行
        if self._line_open and self._line_start_rx != (kind == "rx"):
            self._close_line()
        if self._display_mode == "hex":
            # Hex 模式：每段强制成一行（hex 文本无换行，避免全部挤进同一行）
            # raw 保留原文供"匹配: 原文"过滤（批7：HEX 显示下可选匹配原文/HEX）
            raw = data.decode("utf-8", errors="replace") if not isinstance(data, str) else data
            self._append_chunk(data.hex(" "), kind, raw=raw)
            self._close_line()
            return
        # Serial read boundaries and display slices can split a UTF-8 codepoint.
        seg = (self._rx_decoder.decode(data) if kind == 'rx'
               else data.decode("utf-8", errors="replace"))
        idx = 0
        add_prefix = True  # [TX] 前缀只加在本次发送的首行（多行发送后续行不重复加）
        for m in re.finditer("\r\n|\r|\n", seg):
            chunk = seg[idx:m.start()]
            if chunk:
                self._append_chunk(chunk, kind, add_prefix)
                add_prefix = False
            self._close_line()
            idx = m.end()
        if idx < len(seg):
            self._append_chunk(seg[idx:], kind, add_prefix)

    def _append_chunk(self, chunk, kind, add_prefix=True, raw=None):
        """把非换行片段并入当前行：无行则开行，可随时上屏或续写已上屏行

        raw：该片段的原文（HEX 显示时为解码前原文），供"匹配: 原文"过滤使用。
        """
        if not self._line_open:
            self._line_open = True
            self._line_buf = ""
            self._line_raw = ""
            self._line_shown = 0
            self._line_start_rx = kind == "rx"
            self._line_counted = False
            self._line_color = None
            if kind == "tx" and add_prefix:
                self._line_buf = "[TX] "  # TX 起头标记（与 RX 落盘 [TX] 对应）
        self._line_buf += chunk
        if raw is not None:
            self._line_raw += raw
        if not self._line_passes_filter():
            if self._line_shown:
                self._hide_current_line()
            return
        if self._line_shown:
            self._continue_line(chunk)  # 已上屏行：续写到行尾（按位置看出未回车）
        else:
            # 挂起行已经通过筛选，补上此前收到的全部片段。
            self._line_shown = len(self._line_buf)
            self._line_color = self._line_color_of(self._line_buf)
            self._write_line(self._decorate_line(self._line_buf), self._line_color)

    def _line_passes_filter(self):
        """包含匹配，任一屏蔽词优先于显示词。"""
        if not (self._filter_include or self._filter_exclude):
            return True
        if self._display_mode == "hex" and self.filter_mode_box.currentText() == "原文":
            target = self._line_raw
        else:
            target = self._line_buf
        return (
            not any(term in target for term in self._filter_exclude)
            and (not self._filter_include or any(term in target for term in self._filter_include))
        )

    def _hide_current_line(self):
        """A keyword completed by a later read retracts the entire open line."""
        cursor = self._render_cursor
        if cursor is None:
            cursor = QTextCursor(self.log_view.document())
        start = self.log_view.document().lastBlock().position()
        cursor.setPosition(max(0, start - 1))
        cursor.movePosition(QTextCursor.End, QTextCursor.KeepAnchor)
        cursor.removeSelectedText()
        if self._line_start_rx and self.chk_lineno.isChecked():
            self._lineno -= 1
        self._line_shown = 0
        self._line_color = None

    def _line_color_of(self, buf):
        """行首次上屏取色（只着色不计数）：TX 起头整行橙；RX 起头按告警规则取色

        批12 功能④：告警未命中且勾选 AT 时，按 AT 语义着色（OK绿/ERROR红/+XXX蓝）。
        """
        if not self._line_start_rx:
            return TX_COLOR
        if self._alert is not None:
            color = self._alert.peek_color(buf)[1]  # 上屏即着色；计数在行关闭时按最终内容判定
            if color:
                return color
        if self.chk_at.isChecked():
            return _at_line_color(buf)
        return None

    @contextmanager
    def _render_batch(self):
        """Defer document layout and scrolling until this display slice ends."""
        if self._render_cursor is not None:
            yield
            return
        cursor = QTextCursor(self.log_view.document())
        cursor.movePosition(QTextCursor.End)
        cursor.beginEditBlock()
        self._render_cursor = cursor
        try:
            yield
        finally:
            cursor.endEditBlock()
            self._render_cursor = None
            if not self.chk_pause_scroll.isChecked():
                cursor.movePosition(QTextCursor.End)
                self.log_view.setTextCursor(cursor)

    def _write_line(self, text, color, *, frame=False):
        """把整行写入文档末尾（新块），按行色设字符格式（首次上屏）"""
        cursor = self._render_cursor
        if cursor is None:
            cursor = QTextCursor(self.log_view.document())
            cursor.movePosition(QTextCursor.End)
        if self.log_view.document().characterCount() > 1:
            cursor.insertBlock()  # 非空文档：先开新块
        direction = '帧' if frame else 'RX' if self._line_start_rx else 'TX'
        cursor.setCharFormat(line_format(color, direction, self.log_view.highlighter.dark))
        cursor.insertText(text)
        # 跟随滚动到行尾（批9：勾选"暂停滚动"时不跟随，保持用户当前视口）
        if self._render_cursor is None and not self.chk_pause_scroll.isChecked():
            self.log_view.setTextCursor(cursor)

    def _continue_line(self, chunk):
        """已上屏行的续写片段：按行色追加到行尾（保持续行语义与行色一致）"""
        cursor = self._render_cursor
        if cursor is None:
            cursor = QTextCursor(self.log_view.document())
            cursor.movePosition(QTextCursor.End)
        direction = 'RX' if self._line_start_rx else 'TX'
        cursor.setCharFormat(line_format(self._line_color, direction, self.log_view.highlighter.dark))
        cursor.insertText(chunk)
        if self._render_cursor is None and not self.chk_pause_scroll.isChecked():
            self.log_view.setTextCursor(cursor)

    def _close_line(self):
        """当前行结束（遇到换行）：按最终内容判定告警着色/计数与弹窗触发，重置状态机"""
        # 批13：弹窗触发词判定不依赖告警引擎注入（独立功能，始终可用）
        if (not self._rebuilding and self.chk_popup.isChecked()
                and self._line_open and self._line_shown and self._line_start_rx
                and self._line_buf):
            trig = self._popup_trigger_hit(self._line_buf)
            if trig:
                self._maybe_popup(trig, self._line_buf)
        if self._line_open and self._line_shown and self._line_start_rx:
            # A device may split an AT result or alert keyword over several reads.
            # Resolve the full line once, with user alert rules taking priority.
            color = None
            if self._alert is not None:
                if self._rebuilding:
                    color = self._alert.peek_color(self._line_buf)[1]
                else:
                    hits, color = self._alert.match_color(self._line_buf)
                    if hits and not self._line_counted:
                        self._line_counted = True
                        self._update_alert_count()
            if not color and self.chk_at.isChecked():
                color = _at_line_color(self._line_buf)
            if color != self._line_color:
                self._recolor_last_line(color)
                self._line_color = color
        # 批12 功能①：行关闭时喂曲线（仅运行中 + RX 行 + 实时数据，重建回放不重复采样）
        # Plot sampling uses the original RX stream, independently of display mode.
        self._line_open = False
        self._line_buf = ""
        self._line_raw = ""
        self._line_shown = 0
        self._line_color = None
        self._line_counted = False
        # 批12 功能②：行边界处显示待输出的帧解析行（避免撕裂书写中的行）
        self._flush_frames()

    def _recolor_last_line(self, color):
        """按整行内容更新告警或 AT 颜色。"""
        sel = QTextCursor(self.log_view.document().lastBlock())
        fmt = line_format(color, 'RX', self.log_view.highlighter.dark)
        sel.select(QTextCursor.SelectionType.BlockUnderCursor)
        sel.setCharFormat(fmt)

    def _decorate_line(self, line):
        """⑦⑧ 行装饰：按勾选状态加时间戳前缀与递增行号前缀（仅 RX 起头行）"""
        if not self._line_start_rx:
            return line  # TX 行保持 [TX] 标记原样（与落盘一致，便于对照）
        if self.chk_timestamp.isChecked():
            line = "[%s] %s" % (datetime.now().strftime("%H:%M:%S.%f")[:-3], line)
        if self.chk_lineno.isChecked():
            self._lineno += 1
            line = "%d. %s" % (self._lineno, line)
        return line

    # ---- 数据接收与节流上屏 ----

    def _on_serial_data(self,sender,channel,data):
        feed = self._serial_feed
        if self._sender is not sender:return
        if feed is not None:
            feed.publish('RX', data)
        self.protocol_page.capture.add('serial',channel,'RX',data)
        self.terminal_page.accept(sender,data)
        self._on_data(data)

    def _on_data(self, data):
        """读取线程回调：只进缓冲，UI 操作一律留给主线程（AC-009）"""
        self._pending.append((data, time.monotonic(), self._plot_epoch if self._plot_running else None))
        # 批22：AI 命令桥在等回应 → RX 原始字节同步投递捕获队列（expect 匹配数据源）
        capture=self._rx_capture
        if capture is not None:
            capture.put(data)
        # 批14：转发运行中 → 串口 RX 同步转发到网络（读线程内直发，socket 单连接安全）
        if self._fwd is not None and self._fwd.status()["running"]:
            try:
                self._fwd.send_to_net(data)
            except OSError:
                pass  # 发送失败由转发器状态兜底，不阻塞串口读取

    def _on_font_changed(self, value):
        """⑩ 字号调节：实时改显示区字体"""
        f = QFont(self.log_view.font())
        f.setPointSize(value)
        self.log_view.setFont(f)

    def _flush_to_view(self):
        """按时间与字节预算分轮上屏，避免一次排空积压导致界面长时间失去响应。"""
        if not self._pending:
            if self._reader is None:
                self._flush_timer.stop()
            else:
                self._flush_timer.setInterval(FLUSH_INTERVAL_MS)
            return
        started = time.monotonic()
        consumed = 0
        # Syntax highlighting runs at endEditBlock, outside the ingestion
        # timer. Limit the additional work on bursts of numeric measurements.
        budget = min(DISPLAY_SLICE_BYTES, 8192) if self.chk_color_data.isChecked() else DISPLAY_SLICE_BYTES
        with self._render_batch():
            while self._pending:
                chunk = self._pending.popleft()
                if chunk is None:
                    self._plot_partial = b''
                    self._events.append(('rx_boundary', b''))
                    self._ingest('rx_boundary', b'')
                    continue
                chunk, stamp, epoch = chunk
                if len(chunk) > DISPLAY_CHUNK_BYTES:
                    self._pending.appendleft((chunk[DISPLAY_CHUNK_BYTES:], stamp, epoch))
                    chunk = chunk[:DISPLAY_CHUNK_BYTES]
                if self._plot_running and epoch == self._plot_epoch:
                    self._sample_plot(chunk, stamp)
                self._rx_chunks.append(chunk)
                consumed += len(chunk)
                self._events.append(("rx", chunk))
                self._ingest("rx", chunk)
                if self._frame_enabled and self._frame_parser is not None:
                    for fr in self._frame_parser.feed(chunk):
                        self._pending_frames.append((fr["values"], fr["raw"]))
                if (consumed >= budget
                        or time.monotonic() - started >= DISPLAY_SLICE_SECONDS):
                    break
            self._flush_frames()
        self._rx_bytes += consumed
        self._update_stats()
        self.flush_count += 1
        if self._pending:
            # Also finish displaying a disconnected session without blocking close.
            self._flush_timer.start(1)
        elif self._reader is None:
            self._flush_timer.stop()
        else:
            self._flush_timer.setInterval(FLUSH_INTERVAL_MS)

    def _update_alert_count(self):
        """告警命中后刷新计数栏（AC-015）"""
        self.alert_label.setText("告警: %d" % self._alert.count)
        set_tone(self.alert_label, 'error' if self._alert.count else 'muted')

    def _update_stats(self):
        """批9：刷新状态栏 RX/TX 字节累计计数显示"""
        self.stats_label.setText("RX: %d  TX: %d" % (self._rx_bytes, self._tx_bytes))

    def _tick_rate(self):
        """批13：1 秒节拍刷新吞吐率（当前累计 - 上次基值 = 窗口速率）"""
        dr = self._rx_bytes - self._last_rx
        dt = self._tx_bytes - self._last_tx
        self._last_rx = self._rx_bytes
        self._last_tx = self._tx_bytes
        self.rate_label.setText("↓ %s  ↑ %s" % (self._fmt_rate(dr), self._fmt_rate(dt)))
        self.toolbox.traffic.sample(dr, dt, self._rx_bytes, self._tx_bytes)
        self.serial_chart.append(dr, dt)
        if self._assist is not None and self.assist_status_label.isVisible():
            self._update_assist_status()

    @staticmethod
    def _fmt_rate(n):
        """速率格式化：B/s → KB/s → MB/s 自动换算"""
        if n < 1024:
            return "%d B/s" % n
        if n < 1024 * 1024:
            return "%.1f KB/s" % (n / 1024)
        return "%.2f MB/s" % (n / 1024 / 1024)

    def handle_reset_alert_count(self):
        """告警计数清零（批9）：归零引擎计数并同步界面（清屏会顺带调用）"""
        if self._alert is None:
            self.statusBar().showMessage("告警引擎未启用")
            return
        self._alert.reset_count()
        self._update_alert_count()
        self.statusBar().showMessage("告警计数已清零")

    def handle_clear_view(self):
        """清屏（批11）：清显示区、告警计数与 RX/TX 字节计数，磁盘日志原样保留（AI read 仍可读到）

        与"手动清空日志"（删文件、需串口关闭+二次确认）不同：清屏无破坏性，
        串口打开时随时可用，不弹确认窗。
        """
        self._pending.clear()       # 待上屏数据
        self._events.clear()        # 事件流（否则切模式/过滤重建会复活旧内容）
        self._rx_chunks.clear()     # 显示模式重建缓冲
        self._tx_entries.clear()
        self.log_view.clear()       # 屏幕内容
        self._reset_line_state()
        if self._alert is not None:  # 计数描述的是本轮显示内容，随清屏归零
            self._alert.reset_count()
            self._update_alert_count()
        # 批11：RX/TX 字节计数一并归零（与显示内容同属"本轮统计"）
        self._rx_bytes = 0
        self._tx_bytes = 0
        self._last_rx = self._last_tx = 0
        self._update_stats()
        self.rate_label.setText("↓ 0 B/s  ↑ 0 B/s")
        self.toolbox.traffic.reset()
        self.serial_chart.reset()
        self.statusBar().showMessage("已清屏（磁盘日志已保留，AI read 仍可读取）")

    # ---- 实时曲线（批12 功能①）----

    def _after_capture(self):
        self._waiting_for_report = False
        QTimer.singleShot(0, self.close)

    def _sample_plot(self, chunk, stamp):
        parts = re.split(br'[\r\n]', self._plot_partial + chunk)
        self._plot_partial = parts.pop()[-65536:]
        changed = False
        for part in parts:
            if part and self._plot_model.feed_line(part.decode('utf-8', 'replace'), stamp):
                changed = True
                if self._plot_model.frozen:
                    self.handle_plot_toggle()
                    self.statusBar().showMessage(f'采集已冻结 · 触发点 #{self._plot_model.trigger_sample}')
                    break
        if changed:
            self.plot_view.refresh()

    def export_plot_csv(self):
        from PySide6.QtWidgets import QFileDialog
        name, _ = QFileDialog.getSaveFileName(self, '导出最近的采样点', '', 'CSV (*.csv)')
        if name:
            try:
                path = self._plot_model.export_csv(name)
                self.statusBar().showMessage('曲线数据已保存到 ' + path)
            except (OSError, ValueError) as exc:
                self.statusBar().showMessage(str(exc))

    def _plot_options_enabled(self, enabled):
        for control in (self.plot_pattern_edit, self.plot_edge, self.plot_channel, self.plot_level, self.plot_post):
            control.setEnabled(enabled)

    def handle_plot_toggle(self):
        """曲线启停切换：非法/空规则不允许启动，停止后已收集数据保留供查看"""
        if self._plot_running:
            self._plot_running = False
            self.btn_plot_toggle.setText("启动")
            self.btn_plot_example.setEnabled(True)
            self._plot_options_enabled(True)
            self.statusBar().showMessage("曲线已停止")
            return
        try:
            pattern = self.plot_pattern_edit.text().strip()
            if not pattern:
                raise ValueError('请输入曲线提取规则')
            edge = (None, 'rising', 'falling')[self.plot_edge.currentIndex()]
            level = float(self.plot_level.text()) if edge else 0
            model = self._plot_model
            if pattern != model.pattern_text:
                model = PlotModel()
                model.set_pattern(pattern)
            model.arm(self.plot_channel.text().strip(), edge, level, self.plot_post.value())
            if model is not self._plot_model:
                self._plot_model = model
                self.plot_view.set_model(model)
                self.plot_view.reset_view()
        except ValueError as e:
            self.statusBar().showMessage(str(e))
            return
        self._plot_epoch += 1
        self._plot_partial = b''
        self._plot_options_enabled(False)
        self.btn_plot_example.setChecked(False)
        self.btn_plot_example.setEnabled(False)
        self.plot_view.refresh()
        self._plot_running = True
        self.btn_plot_toggle.setText("停止")
        self.statusBar().showMessage("曲线运行中: %s" % self._plot_model.pattern_text)

    def handle_plot_clear(self):
        """清空曲线数据（运行状态与规则不变）"""
        self._plot_epoch += 1
        self._plot_partial = b''
        self._plot_model.clear()
        self.plot_view.reset_view()

    # ---- 协议帧解析（批12 功能②）----

    def _parse_frame_fields(self, text):
        """字段声明文本 → [(名称, 字节数, 类型)]；格式非法抛 ValueError"""
        fields = []
        for item in text.replace("，", ",").split(","):
            item = item.strip()
            if not item:
                continue
            parts = item.split(":")
            if len(parts) != 3:
                raise ValueError("字段格式应为 名称:字节数:类型（逗号分隔）")
            name, size_s, typ = parts
            try:
                size = int(size_s.strip())
            except ValueError:
                raise ValueError("字段 %s 字节数必须是整数" % name.strip()) from None
            fields.append((name.strip(), size, typ.strip()))
        return fields

    def handle_frame_apply(self):
        """应用帧解析配置：勾选时校验并构建解析器，非法则回退不启用"""
        if not self.chk_frame.isChecked():
            self._frame_enabled = False
            self._frame_parser = None
            self.frame_state.show_value('已关闭', 'muted')
            return
        try:
            parser = FrameParser(
                header=self.frame_header_edit.text(),
                len_off=self.spin_frame_len_off.value(),
                len_size=int(self.combo_frame_len_size.currentText()),
                crc=FRAME_CRC_MAP[self.frame_crc_box.currentText()],
                fields=self._parse_frame_fields(self.frame_fields_edit.text()),
            )
        except ValueError as e:
            self.chk_frame.setChecked(False)  # 回退勾选（不递归触发：已是 False 后 set 不再发信号）
            self._frame_enabled = False
            self._frame_parser = None
            self.frame_state.show_value('配置错误', 'error')
            self.statusBar().showMessage("帧解析配置错误: %s" % e)
            return
        self._frame_parser = parser
        self.frame_state.show_value('已启用', 'ok')
        self._frame_enabled = True
        self._save_settings()
        self.statusBar().showMessage("协议帧解析已启用")

    def _flush_frames(self):
        """把已解析帧显示为绿色 [帧] 行：仅在行边界（无书写中的行）插入，避免撕裂"""
        if not self._pending_frames or self._line_open:
            return
        for values, raw in self._pending_frames:
            parts = ["%s=%g" % (n, v) for n, v in values]
            parts.append("crc=OK")
            self._write_line("[帧] " + " ".join(parts), FRAME_COLOR, frame=True)
        self._pending_frames.clear()

    # ---- 告警规则与磁盘清理配置（批6）----

    def handle_add_alert(self):
        """添加告警规则：关键词 + 所选颜色 → 引擎生效并刷新列表"""
        if self._alert is None:
            self.statusBar().showMessage("告警引擎未启用")
            return
        pattern = self.alert_pattern_edit.text().strip()
        if not pattern:
            self.statusBar().showMessage("请输入告警关键词")
            return
        self._alert.add_rule({"pattern": pattern, "color": ALERT_COLORS[self.alert_color_box.currentText()]})
        self.alert_pattern_edit.clear()
        self._refresh_alert_list()
        self._save_settings()  # 立即落盘，异常退出也不丢规则
        self.statusBar().showMessage("已添加告警规则: %s" % pattern)

    def handle_del_alert(self):
        """删除列表选中的告警规则（按 pattern 从引擎移除）"""
        row = self.alert_rule_list.currentRow()
        if row < 0 or self._alert is None:
            self.statusBar().showMessage("请先选中要删除的规则")
            return
        # 列表项显示文本 = 引擎规则列表顺序
        rules = self._alert.rules
        if row < len(rules):
            self._alert.remove_rule(rules[row])
        self._refresh_alert_list()
        self._save_settings()
        self.statusBar().showMessage("已删除告警规则")

    def _refresh_alert_list(self):
        """按引擎当前规则刷新列表显示（含颜色后缀便于区分）"""
        self.alert_rule_list.clear()
        count = len(self._alert.rules) if self._alert else 0
        self.rule_count.show_value(f'{count} 条', 'warn' if count else 'muted')
        if self._alert is None:
            return
        for rule in self._alert.rules:
            if isinstance(rule, dict):
                text = "%s (%s)" % (rule["pattern"], rule["color"])
            else:
                text = "%s (红)" % rule
            self.alert_rule_list.addItem(text)
            color = rule['color'] if isinstance(rule, dict) else ALERT_COLORS['红']
            self.alert_rule_list.item(self.alert_rule_list.count() - 1).setIcon(self._color_icon(color))

    # ---- 日志清理（批7：自动策略 + 手动清空）----

    def handle_apply_clean(self):
        """应用自动清理策略：立即按新策略清理 + 持久化到 config.json（下次启动恢复）"""
        keep_days = self.spin_keep_days.value() or None   # 0 = 永久保留
        total_mb = self.spin_total_mb.value() or None     # 0 = 不限
        if self._timeline is not None:self._timeline.update_limits(total_mb*1024*1024 if total_mb else None,keep_days)
        if self._writer is not None:
            # 单文件 5MB 轮转固定不变，仅更新按天/总大小策略（批6 约定）
            self._writer.update_limits(
                max_file_bytes=DEFAULT_MAX_FILE_BYTES,
                max_total_bytes=(total_mb * 1024 * 1024) if total_mb else None,
                keep_days=keep_days,
            )
        if self._cfg is not None:
            self._cfg.save({**self._cfg.load(), "clean": {
                "keep_days": self.spin_keep_days.value(),
                "total_mb": self.spin_total_mb.value(),
            }})
        self.statusBar().showMessage("自动清理策略已应用")

    def handle_clean_now(self):
        """手动清空全部日志：仅串口关闭时允许，弹确认窗二次确认后执行（批7 约束）"""
        if self._reader is not None:
            self.statusBar().showMessage("请先关闭串口，再手动清空日志")
            return
        if self._workspace_busy():
            self.statusBar().showMessage('请先关闭所有连接或等待任务完成，再清空日志')
            return
        ans = QMessageBox.question(
            self, "确认清空日志",
            "将删除 logs 目录下全部日志文件，AI 读取的历史数据将不可恢复。确定清空？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if ans != QMessageBox.Yes:
            self.statusBar().showMessage("已取消清空")
            return
        try:
            if self._writer is not None:
                self._writer.clear_logs()  # 经写入线程串行执行，避免与写入竞态
                if self._timeline is not None:self._timeline.clear()
            else:  # 无写入器（测试/未接落盘）：直接按目录删
                for f in Path(self._log_dir).glob("serial_*.log"):
                    try:
                        f.unlink()
                    except OSError:
                        pass
        except Exception as exc:
            self.statusBar().showMessage("清空失败: %s" % exc)
            return
        # 批9 #5：磁盘清空同步清 UI —— 事件流/挂起缓冲/显示区一并归零
        self._events.clear()
        self._pending.clear()
        self._rx_chunks.clear()
        self._tx_entries.clear()
        self.log_view.clear()
        self.timeline_page.reset()
        self._reset_line_state()
        self.statusBar().showMessage("已清空全部日志文件（磁盘与显示区同步清空）")
