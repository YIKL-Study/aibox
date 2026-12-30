"""现有工具页面的控件构建；设备生命周期由 MainWindow 统一管理。"""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFrame, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QPlainTextEdit, QProgressBar, QPushButton, QSizePolicy, QSpinBox, QSplitter,
    QToolButton, QVBoxLayout, QWidget,
)
from aibox.ui.plot_widget import PlotWidget
from aibox.ui.panels import Badge, OutputPanel, Section, form, hint, primary, row, split
from aibox.ui.dashboard import TrafficChart, label
from aibox.ui.data_highlight import DirectionTotals, SerialConsole
from aibox.ui.workbench_visuals import ActionButton, icon_badge, set_button_icon
from aibox.ui.presentation import (
    DISPLAY_MAX_LINES, ALERT_COLORS, FRAME_CRC_MAP, SERIAL_BOOT_PROTOCOLS, SendEdit,
)


def _serial_panel(title, glyph, tone='accent'):
    panel = QFrame()
    panel.setProperty('serialPanel', True)
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(11, 11, 11, 11)
    layout.setSpacing(8)
    header = QHBoxLayout()
    header.addWidget(icon_badge(glyph, tone=tone))
    heading = QLabel(title)
    heading.setProperty('panelTitle', True)
    header.addWidget(heading, 1)
    layout.addLayout(header)
    return panel, layout


def _inline_options(container, toggle, fields):
    holder = QWidget()
    layout = QVBoxLayout(holder)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(fields)
    container.addWidget(holder)
    holder.hide()
    toggle.toggled.connect(holder.setVisible)
    return layout


class ToolPagesMixin:
    def _build_serial_page(self):
        tab_serial = QWidget()
        ser = QVBoxLayout(tab_serial)
        ser.setContentsMargins(0, 0, 0, 0)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setObjectName('serialSplit')
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(8)

        connection_panel, connection = _serial_panel('串口连接', 'serial')
        stream_panel, stream = _serial_panel('收发日志', 'terminal', 'rx')
        commands_panel, commands = _serial_panel('快捷指令', 'commands', 'violet')
        for panel, name in ((connection_panel, 'serialConnectionPanel'),
                            (stream_panel, 'serialStreamPanel'),
                            (commands_panel, 'serialCommandsPanel')):
            panel.setObjectName(name)
            splitter.addWidget(panel)
        connection_panel.setMinimumWidth(156)
        commands_panel.setMinimumWidth(140)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([182, 620, 181])
        ser.addWidget(splitter, 1)

        connection_form = QFormLayout()
        connection_form.setHorizontalSpacing(7)
        self.port_box = QComboBox()
        self.port_box.setEditable(True)
        self.port_box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.port_box.setMinimumContentsLength(5)
        from aibox.core.ports import list_ports
        self.port_box.addItems(list_ports() or ["COM3", "COM4", "COM5"])
        connection_form.addRow('端口', self.port_box)

        self.baud_box = QComboBox()
        self.baud_box.setEditable(True)
        self.baud_box.addItems([
            "1200", "2400", "4800", "9600", "19200", "38400", "57600",
            "115200", "230400", "460800", "921600", "1000000", "1500000", "2000000",
        ])
        self.baud_box.setCurrentText("115200")
        self.baud_box.setMinimumWidth(100)
        connection_form.addRow('波特率', self.baud_box)
        connection.addLayout(connection_form)

        self.btn_refresh = QPushButton("刷新端口")
        set_button_icon(self.btn_refresh, 'refresh')
        self.btn_refresh.clicked.connect(self.handle_refresh_ports)
        connection.addWidget(self.btn_refresh)
        self.btn_serial_owners = QPushButton('串口占用')
        set_button_icon(self.btn_serial_owners, 'serial')
        self.btn_serial_owners.clicked.connect(self.show_serial_owners)
        connection.addWidget(self.btn_serial_owners)
        self.chk_auto_reconnect = QCheckBox('自动重连')
        self.chk_auto_reconnect.setToolTip(
            '意外断开后按 USB 厂商、产品和唯一序列号找回原设备。只恢复监听，不重发指令。')
        connection.addWidget(self.chk_auto_reconnect)
        self.reconnect_note = hint('')
        self.reconnect_note.setTextFormat(Qt.PlainText)
        self.reconnect_note.setWordWrap(True)
        self.reconnect_note.hide()
        connection.addWidget(self.reconnect_note)
        self.serial_advanced_button = QToolButton()
        self.serial_advanced_button.setText('串口参数')
        self.serial_advanced_button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        set_button_icon(self.serial_advanced_button, 'settings')
        self.serial_advanced_button.setCheckable(True)
        connection.addWidget(self.serial_advanced_button)

        advanced = QWidget()
        params = QFormLayout(advanced)
        params.setContentsMargins(0, 0, 0, 0)
        self.databits_box = QComboBox()
        self.databits_box.addItems(["8", "7"])
        params.addRow('数据位', self.databits_box)
        self.stopbits_box = QComboBox()
        self.stopbits_box.addItems(["1", "1.5", "2"])
        params.addRow('停止位', self.stopbits_box)
        self.parity_box = QComboBox()
        self.parity_box.addItems(["None", "Even", "Odd"])
        params.addRow('校验位', self.parity_box)
        lines = QHBoxLayout()
        self.chk_dtr = QCheckBox("DTR")
        self.chk_rts = QCheckBox("RTS")
        for checkbox in (self.chk_dtr, self.chk_rts):
            checkbox.setEnabled(False)
            checkbox.stateChanged.connect(self._apply_line_ctrl)
            lines.addWidget(checkbox)
        params.addRow(lines)
        inline_params = _inline_options(connection, self.serial_advanced_button, advanced)

        self.serial_chart = TrafficChart(compact=True)
        self.serial_chart.setMaximumHeight(100)
        chart_label = label('收发速率  ·  60 秒', muted=True)
        connection.addStretch()
        connection.addWidget(chart_label)
        connection.addWidget(self.serial_chart)
        self.serial_advanced_button.toggled.connect(chart_label.setHidden)
        self.serial_advanced_button.toggled.connect(self.serial_chart.setHidden)
        self.open_btn = ActionButton("打开", 'link')
        self.open_btn.setMinimumHeight(31)
        self.open_btn.clicked.connect(self.handle_open)
        connection.addWidget(self.open_btn)

        # ---- 接收过滤 ----
        filt = QHBoxLayout()
        self.btn_serial_filters = QPushButton("筛选规则（显示 0 / 屏蔽 0）")
        set_button_icon(self.btn_serial_filters, 'search')
        self.btn_serial_filters.clicked.connect(self._edit_serial_filters)
        filt.addWidget(self.btn_serial_filters)
        filt.addStretch(1)
        self.filter_mode_box = QComboBox()
        self.filter_mode_box.addItems(["原文", "HEX"])
        self.filter_mode_box.setToolTip("HEX 显示时可按原文或 HEX 字节串匹配")
        self.filter_mode_box.currentTextChanged.connect(self._rebuild)
        filt.addWidget(QLabel("匹配："))
        filt.addWidget(self.filter_mode_box)

        self.log_view = SerialConsole()
        self.log_view.setObjectName('serialConsole')
        self.log_view.setPlaceholderText('打开串口后，此处显示接收数据。')
        self.log_view.setReadOnly(True)
        # 显示行数超限自动丢弃最旧行（AC-010；文件不受影响）
        self.log_view.setMaximumBlockCount(DISPLAY_MAX_LINES)

        # ---- 显示模式切换栏（AC-012）----
        disp = QHBoxLayout()
        disp.addWidget(QLabel("显示"))
        self.display_mode_box = QComboBox()
        self.display_mode_box.addItems(["文本", "HEX"])
        self.display_mode_box.currentTextChanged.connect(self._on_display_combo)
        disp.addWidget(self.display_mode_box)
        # sscom 风格显示选项：时间戳⑦、行号⑧、字号⑩
        self.chk_timestamp = QCheckBox("时间戳")
        self.chk_timestamp.stateChanged.connect(self._on_decoration_changed)
        disp.addWidget(self.chk_timestamp)
        self.chk_lineno = QCheckBox("行号")
        self.chk_lineno.stateChanged.connect(self._on_decoration_changed)
        disp.addWidget(self.chk_lineno)
        # 暂停滚动（批9）：勾选停止跟随底部，取消回到底部
        self.chk_pause_scroll = QCheckBox("暂停滚动")
        self.chk_pause_scroll.stateChanged.connect(self._on_pause_scroll_changed)
        disp.addWidget(self.chk_pause_scroll)
        # 批12 功能④：AT 命令模式（OK 绿 / ERROR 红 / +XXX 蓝，仅 RX 行）
        self.chk_at = QCheckBox("AT")
        self.chk_at.stateChanged.connect(lambda _: self._rebuild())
        disp.addWidget(self.chk_at)
        self.chk_color_data = QCheckBox('彩色数据')
        self.chk_color_data.setToolTip('高亮数值、字段、单位和 HEX 分组。告警规则与 AT 配色优先。')
        self.chk_color_data.setChecked(True)
        self.chk_color_data.toggled.connect(self.log_view.highlighter.set_enabled)
        disp.addWidget(self.chk_color_data)
        disp.addStretch(1)
        self.spin_font = QSpinBox()
        self.spin_font.setRange(8, 72)
        self.spin_font.valueChanged.connect(self._on_font_changed)
        self.spin_font.setValue(max(11, self.log_view.font().pointSize()))
        stream.addLayout(disp)
        stream.addLayout(filt)
        stream.addWidget(self.log_view, 1)
        counts = QHBoxLayout()
        # RX/TX 字节计数（批9）
        self.stats_label = DirectionTotals("RX: 0  TX: 0")
        self.stats_label.setProperty("telemetry", True)
        counts.addWidget(self.stats_label)
        # 告警计数栏（AC-015）+ 清屏入口（批11：原"清零"仅清计数，用户期望清的是屏幕）
        self.alert_label = QLabel("告警: 0")
        self.alert_label.setProperty('tone', 'muted')
        counts.addWidget(self.alert_label)
        counts.addStretch(1)
        self.btn_clear_view = QPushButton("清屏")
        set_button_icon(self.btn_clear_view, 'clear')
        self.btn_clear_view.clicked.connect(self.handle_clear_view)
        counts.addWidget(self.btn_clear_view)
        # ⑮ 打开日志目录（保存日志按钮已移除：日志自动全量落盘，无需手动保存）
        self.btn_open_dir = QPushButton("打开日志目录")
        set_button_icon(self.btn_open_dir, 'folder')
        self.btn_open_dir.clicked.connect(self.handle_open_dir)
        counts.addWidget(self.btn_open_dir)
        stream.addLayout(counts)

        # ---- 发送栏（T2-2 + sscom 批2）----
        primary_send = QHBoxLayout()
        row1 = QHBoxLayout()
        primary_send.addWidget(QLabel("发送"))
        self.send_mode_box = QComboBox()
        self.send_mode_box.addItems(["文本", "HEX"])
        primary_send.addWidget(self.send_mode_box)
        # 自动回车②：发送时追加换行（不加/\r\n/\n）
        primary_send.addWidget(QLabel("行尾"))
        self.crlf_box = QComboBox()
        self.crlf_box.addItems(["不加", "\\r\\n", "\\n"])
        primary_send.addWidget(self.crlf_box)
        # 批12 功能③：发送自动附加校验（无/CRC16-Modbus/累加和8/XOR8）
        row1.addWidget(QLabel("校验:"))
        self.checksum_box = QComboBox()
        self.checksum_box.addItems(["无", "CRC16-Modbus", "累加和8", "XOR8"])
        row1.addWidget(self.checksum_box)
        # ⑤ 发送历史下拉
        row1.addWidget(QLabel("历史:"))
        self.history_box = QComboBox()
        self.history_box.setMinimumWidth(108)
        self.history_box.currentTextChanged.connect(self._on_history_pick)
        row1.addWidget(self.history_box, 1)
        # ④ 定时发送
        timed = QHBoxLayout()
        timed.addWidget(QLabel("间隔 ms"))
        self.spin_interval = QSpinBox()
        self.spin_interval.setRange(50, 600000)
        self.spin_interval.setValue(1000)
        timed.addWidget(self.spin_interval)
        self.btn_timer_send = QPushButton("开始定时")
        self.btn_timer_send.clicked.connect(self.handle_timer_toggle)
        timed.addWidget(self.btn_timer_send)
        # ① 隐藏发送：TX 不在日志区显示，但仍落盘进缓冲
        self.chk_hide_tx = QCheckBox("隐藏发送")
        self.chk_hide_tx.stateChanged.connect(self._on_hide_tx_changed)
        timed.addWidget(self.chk_hide_tx)
        timed.addStretch(1)
        self.serial_send_options_button = QToolButton()
        self.serial_send_options_button.setText('发送选项')
        self.serial_send_options_button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        set_button_icon(self.serial_send_options_button, 'settings')
        self.serial_send_options_button.setCheckable(True)
        primary_send.addStretch(1)
        primary_send.addWidget(self.serial_send_options_button)
        stream.addLayout(primary_send)
        send_options = QWidget()
        options_layout = QVBoxLayout(send_options)
        options_layout.setContentsMargins(0,0,0,0)
        row1.addWidget(QLabel('日志字号'))
        row1.addWidget(self.spin_font)
        options_layout.addLayout(row1)
        options_layout.addLayout(timed)
        inline_send = _inline_options(stream, self.serial_send_options_button, send_options)

        row2 = QHBoxLayout()
        # ③ 多行输入：Shift+回车换行，回车发送
        self.send_input = SendEdit()
        self.send_input.setPlaceholderText(
            "输入数据，回车发送，Shift+回车换行"
        )
        self.send_input.setMaximumHeight(64)
        self.send_input.installEventFilter(self)
        row2.addWidget(self.send_input, 1)
        self.send_btn = ActionButton("发送", 'send')
        self.send_btn.setMinimumSize(78, 42)
        self.send_btn.clicked.connect(self.handle_send)
        row2.addWidget(self.send_btn)
        stream.addLayout(row2)

        # 快捷指令使用原有预设、发送及持久化逻辑。
        self.quick_btns = []
        defaults = ["AT+GMR", "AT+RST", "", "", "", ""]
        for i, preset in enumerate(defaults):
            btn = QPushButton(preset or ("快捷%d" % (i + 1)))
            btn.clicked.connect(lambda _=False, b=btn: self.handle_quick(b))
            btn.setProperty('variant', 'command')
            set_button_icon(btn, 'terminal', 18)
            btn.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            btn.setMinimumHeight(32)
            self.quick_btns.append(btn)
            commands.addWidget(btn)
        commands.addStretch()
        self.btn_quick_config = QPushButton("编辑快捷指令…")
        set_button_icon(self.btn_quick_config, 'settings')
        self.btn_quick_config.clicked.connect(self.handle_quick_config)
        commands.addWidget(self.btn_quick_config)

        # ⑦ 网络透传转发（批14 功能B）：三模式，串口 ↔ 网络双向透传
        fwd_group = Section('网络转发', 'network', 'violet')
        self.forward_group = fwd_group
        fwd_row = QHBoxLayout()
        fwd_group.body.addLayout(fwd_row)
        self.forward_mode_box = QComboBox()
        self.forward_mode_box.addItems(["关闭", "TCP客户端", "TCP服务器", "UDP"])
        self.forward_mode_box.setToolTip("TCP服务器=本机监听可多机连接；TCP客户端=主动连远端；UDP=无连接对端收发")
        fwd_row.addWidget(self.forward_mode_box)
        self.forward_addr_edit = QLineEdit()
        self.forward_addr_edit.setPlaceholderText("ip:端口，如 0.0.0.0:9000 或 192.168.1.5:9000")
        fwd_row.addWidget(self.forward_addr_edit, 1)
        self.forward_btn = ActionButton("启动转发", 'network')
        self.forward_btn.clicked.connect(self.handle_forward_toggle)
        fwd_row.addWidget(self.forward_btn)
        self.forward_status_label = hint('')
        fwd_group.body.addWidget(self.forward_status_label)
        ser.addWidget(fwd_group)

        self.serial_options_page = self._build_serial_options_page((
            ("串口参数", advanced, inline_params),
            ("发送与显示", send_options, inline_send),
        ))
        return tab_serial

    def _build_serial_options_page(self, sections):
        page = QWidget()
        layout = QVBoxLayout(page)
        row = QHBoxLayout()
        layout.addLayout(row)
        self._serial_options_active = False
        self._serial_options_locations = []
        for (title, fields, inline_layout), (glyph, tone) in zip(sections, (('serial', 'accent'), ('send', 'tx'))):
            group = Section(title, glyph, tone)
            options_layout = group.body
            row.addWidget(group, 1, Qt.AlignmentFlag.AlignTop)
            self._serial_options_locations.append((fields, inline_layout, options_layout))

        commands = QPushButton("编辑快捷指令…")
        primary(commands, 'settings')
        commands.clicked.connect(self.handle_quick_config)
        layout.addWidget(commands, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addStretch()
        return page

    def _place_serial_options(self, dedicated):
        if self._serial_options_active == dedicated:
            return
        self._serial_options_active = dedicated
        # 两个页面共用同一组控件，切换时保留当前编辑状态。
        for fields, inline_layout, options_layout in self._serial_options_locations:
            source, target = (inline_layout, options_layout) if dedicated else (options_layout, inline_layout)
            source.removeWidget(fields)
            target.addWidget(fields)
            fields.show()

    def _build_flash_page(self):
        from aibox.flash import flasher_label, list_flashers
        from aibox.flash.daplink import DETECT_NOTE, PROBE_SUPPORT

        tab_flash = QWidget()
        layout = QVBoxLayout(tab_flash)
        self.flash_board = QLineEdit()
        self.flash_board.setMaxLength(128)
        self.flash_board.setPlaceholderText('选填板卡唯一编号 · 历史版本重烧必填 · 换板时请核对')
        self.flash_library = QPushButton('固件版本库')
        self.flash_library.clicked.connect(lambda: self.toolbox.open_tool('library'))
        layout.addLayout(row(QLabel('板卡编号'), self.flash_board, self.flash_library))
        probe = Section('芯片检测与烧录', 'chip', 'violet')
        self.combo_flasher = QComboBox()
        for backend in list_flashers():
            if backend not in SERIAL_BOOT_PROTOCOLS:
                self.combo_flasher.addItem(flasher_label(backend), backend)
        self.btn_detect = QPushButton('检测芯片')
        self.btn_detect.setToolTip(DETECT_NOTE)
        set_button_icon(self.btn_detect, 'chip')
        self.btn_detect.clicked.connect(self.handle_detect)
        probe.body.addLayout(row(QLabel('烧录方式'), self.combo_flasher, self.btn_detect))
        probe.body.addWidget(hint(PROBE_SUPPORT))
        from aibox.ui.probe_settings import ProgrammerFields
        self.programmer = ProgrammerFields()
        self.probe_id = self.programmer.probe
        self.probe_frequency = self.programmer.frequency
        self.btn_probe_scan = self.programmer.scan
        self.btn_probe_scan.clicked.connect(lambda: self._check_programmer('scan'))
        probe.body.addWidget(self.programmer)
        self.flash_input = QLineEdit()
        self.flash_input.setPlaceholderText('固件路径（.hex / .bin）')
        self.btn_flash_browse = QPushButton('选择固件…')
        set_button_icon(self.btn_flash_browse, 'folder')
        self.btn_flash_browse.clicked.connect(lambda: self._choose_firmware(self.flash_input))
        probe.body.addLayout(row(self.flash_input, self.btn_flash_browse))
        self.btn_flash = ActionButton('开始烧录', 'commands')
        self.btn_flash.clicked.connect(self.handle_flash)
        self.btn_flash_check = QPushButton('离线检查')
        self.btn_target_check = QPushButton('连接预检')
        self.btn_target_check.setToolTip(DETECT_NOTE + ' 仅核对目标 Flash 地址范围，不写入。')
        self.btn_flash_check.clicked.connect(lambda: self._check_programmer('offline'))
        self.btn_target_check.clicked.connect(lambda: self._check_programmer('live'))
        probe.body.addWidget(hint('HEX 使用记录地址。烧录前请核对芯片型号和写入范围。'))
        probe.body.addStretch()
        probe.body.addLayout(row(self.btn_flash_check, self.btn_target_check, self.btn_flash))

        boot = Section('串口 Boot 烧录', 'serial', 'tx')
        self.combo_boot = QComboBox()
        self.combo_boot.addItems(['ymodem', 'xmodem'])
        boot.body.addLayout(row(QLabel('传输协议'), self.combo_boot))
        self.boot_fw_input = QLineEdit()
        self.boot_fw_input.setPlaceholderText('Boot 固件路径（.hex / .bin）')
        self.btn_boot_browse = QPushButton('选择固件…')
        set_button_icon(self.btn_boot_browse, 'folder')
        self.btn_boot_browse.clicked.connect(lambda: self._choose_firmware(self.boot_fw_input))
        boot.body.addLayout(row(self.boot_fw_input, self.btn_boot_browse))
        self.btn_boot_flash = ActionButton('串口 Boot 烧录', 'commands')
        self.btn_boot_flash.clicked.connect(self.handle_boot_flash)
        boot.body.addWidget(hint('复用主串口。先打开串口并让设备进入接收状态，传输时会暂停常规读取。'))
        boot.body.addStretch()
        boot.body.addWidget(self.btn_boot_flash)
        choices = row(probe, boot)
        choices.setStretch(0, 3)
        choices.setStretch(1, 2)
        layout.addLayout(choices)

        self.flash_state = Badge('待操作')
        self.flash_log = QPlainTextEdit()
        self.flash_log.setMaximumBlockCount(300)
        feedback = OutputPanel('检测与烧录记录', self.flash_log, '检测芯片或执行烧录后，在这里查看结果。')
        feedback.head.insertWidget(3, self.flash_state)
        self.label_chip_info = label('', mono=True, tone='violet')
        self.label_chip_info.setTextFormat(Qt.PlainText)
        self.label_chip_info.setWordWrap(True)
        self.label_chip_info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.label_chip_info.setVisible(False)
        feedback.body.insertWidget(1, self.label_chip_info)
        self.flash_progress = QProgressBar()
        self.flash_progress.setRange(0, 100)
        self.flash_progress.setVisible(False)
        feedback.body.insertWidget(2, self.flash_progress)
        layout.addWidget(feedback, 1)

        return tab_flash

    def _choose_firmware(self, target):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择固件", target.text().strip(),
            "固件文件 (*.bin *.hex *.BIN *.HEX);;所有文件 (*)",
        )
        if path:
            target.setText(path)

    def _build_settings_page(self):
        tab_settings = QWidget()
        layout = QVBoxLayout(tab_settings)
        left, right = QWidget(), QWidget()
        alerts, parser = QVBoxLayout(left), QVBoxLayout(right)
        for stack in (alerts, parser):
            stack.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(split(left, right, (1, 1)))

        self.rule_count = Badge('0 条')
        rules = Section('告警配色', 'alert', 'warn', self.rule_count)
        self.alert_pattern_edit = QLineEdit()
        self.alert_pattern_edit.setPlaceholderText('告警关键词，如 Error')
        self.alert_color_box = QComboBox()
        for name, color in ALERT_COLORS.items():
            self.alert_color_box.addItem(self._color_icon(color), name)
        self.btn_add_alert = primary(QPushButton('添加'), 'plus')
        self.btn_add_alert.clicked.connect(self.handle_add_alert)
        self.alert_rule_list = QListWidget()
        self.alert_rule_list.setAlternatingRowColors(True)
        self.btn_del_alert = QPushButton('删除选中')
        self.btn_del_alert.setProperty('variant', 'danger')
        self.btn_del_alert.clicked.connect(self.handle_del_alert)
        rules.body.addLayout(row(self.alert_pattern_edit, self.alert_color_box, self.btn_add_alert))
        rules.body.addWidget(self.alert_rule_list, 1)
        rules.body.addLayout(row(hint('匹配的串口数据行将使用对应颜色。'), None, self.btn_del_alert))
        alerts.addWidget(rules, 1)

        popup = Section('异常提醒', 'activity', 'tx')
        self.chk_popup = QCheckBox('异常监控弹窗')
        self.chk_popup.setToolTip('命中触发词或串口断连时提示，不阻塞收发')
        self.spin_popup_debounce = QSpinBox()
        self.spin_popup_debounce.setRange(1, 300)
        self.spin_popup_debounce.setSuffix(' 秒')
        self.spin_popup_debounce.setToolTip('同一规则在这段时间内最多弹窗一次')
        self.popup_trigger_edit = QLineEdit()
        self.popup_trigger_edit.setPlaceholderText('用逗号分隔，如 error,fail')
        self.popup_trigger_edit.setToolTip('匹配时忽略大小写。留空时仅在串口断开时弹窗。')
        popup.body.addLayout(row(self.chk_popup, None, QLabel('防抖时间'), self.spin_popup_debounce))
        popup.body.addLayout(row(QLabel('触发词'), self.popup_trigger_edit))
        alerts.addWidget(popup)

        self.frame_state = Badge('已关闭')
        frames = Section('协议帧解析', 'chip', 'accent', self.frame_state)
        self.chk_frame = QCheckBox('解析协议帧')
        self.chk_frame.stateChanged.connect(lambda _: self.handle_frame_apply())
        self.frame_header_edit = QLineEdit('AA 55')
        self.frame_header_edit.setToolTip('十六进制帧头，空格可省略，如 AA 55')
        self.spin_frame_len_off = QSpinBox()
        self.spin_frame_len_off.setRange(0, 1024)
        self.spin_frame_len_off.setToolTip('长度字段在帧内的字节偏移，从帧头起算')
        self.combo_frame_len_size = QComboBox()
        self.combo_frame_len_size.addItems(['1', '2'])
        self.frame_crc_box = QComboBox()
        self.frame_crc_box.addItems(list(FRAME_CRC_MAP))
        self.frame_fields_edit = QLineEdit()
        self.frame_fields_edit.setToolTip('多个字段以逗号分隔，名称:字节数:类型')
        self.frame_fields_edit.setPlaceholderText('如 temp:4:f32le,humi:2:u16le')
        self.btn_frame_apply = primary(QPushButton('应用帧配置'))
        self.btn_frame_apply.clicked.connect(self.handle_frame_apply)
        frames.body.addLayout(row(self.chk_frame, None, self.btn_frame_apply))
        grid = form()
        grid.addRow('帧头', self.frame_header_edit)
        grid.addRow('长度位置', row(self.spin_frame_len_off, QLabel('偏移'), None,
                                self.combo_frame_len_size, QLabel('字节')))
        grid.addRow('校验', self.frame_crc_box)
        grid.addRow('字段', self.frame_fields_edit)
        frames.body.addLayout(grid)
        self.frame_help_label = hint(
            '字段格式为 名称:字节数:类型，多个字段用逗号分隔。留空仅检测帧。\n'
            '支持 u8、u16le、u16be、u32le、u32be、f32le、f32be。le 表示小端，be 表示大端。\n'
            '数据区按声明顺序连续解析，字节数须与类型宽度一致。')
        frames.body.addWidget(self.frame_help_label)
        frames.body.addStretch()
        parser.addWidget(frames, 1)

        logs = Section('日志保留', 'folder', 'violet')
        self.spin_keep_days = QSpinBox()
        self.spin_keep_days.setRange(0, 3650)
        self.spin_keep_days.setSuffix(' 天')
        self.spin_keep_days.setSpecialValueText('永久')
        self.spin_keep_days.setToolTip('超过该天数的历史日志在启动或应用时自动删除，0 表示永久保留')
        self.spin_total_mb = QSpinBox()
        self.spin_total_mb.setRange(0, 102400)
        self.spin_total_mb.setSuffix(' MB')
        self.spin_total_mb.setSpecialValueText('不限')
        self.spin_total_mb.setToolTip('总大小超过上限时从最旧文件开始删除，0 表示不限制')
        self.btn_apply_clean = QPushButton('应用保留策略')
        self.btn_apply_clean.clicked.connect(self.handle_apply_clean)
        self.btn_clean_now = QPushButton('手动清空日志…')
        self.btn_clean_now.setProperty('variant', 'danger')
        self.btn_clean_now.clicked.connect(self.handle_clean_now)
        logs.body.addLayout(row(QLabel('保留时间'), self.spin_keep_days, None, QLabel('总上限'), self.spin_total_mb))
        logs.body.addWidget(hint('应用时会立即清理过期或超出容量的旧日志。'))
        logs.body.addLayout(row(self.btn_apply_clean, None, self.btn_clean_now))
        parser.addWidget(logs)
        return tab_settings

    @staticmethod
    def _color_icon(color):
        sample = QPixmap(13, 13)
        sample.fill(QColor(color))
        return QIcon(sample)

    def _build_network_page(self):
        tab_assist = QWidget()
        layout = QVBoxLayout(tab_assist)
        self.assist_status_label = Badge('未连接')
        endpoint = Section('网络端点', 'network', 'accent', self.assist_status_label)
        self.assist_mode_box = QComboBox()
        self.assist_mode_box.addItems(['TCP服务器', 'TCP客户端', 'UDP'])
        self.assist_mode_box.setToolTip('服务器在本机监听，客户端和 UDP 使用远端地址')
        self.assist_addr_edit = QLineEdit()
        self.assist_mode_box.currentTextChanged.connect(self._assist_placeholder)
        self._assist_placeholder()
        self.assist_btn = ActionButton('连接', 'link')
        self.assist_btn.clicked.connect(self.handle_assist_toggle)
        endpoint.body.addLayout(row(self.assist_mode_box, self.assist_addr_edit, self.assist_btn))
        layout.addWidget(endpoint)

        self.assist_view = QPlainTextEdit()
        self.assist_view.setMaximumBlockCount(DISPLAY_MAX_LINES)
        output = OutputPanel('收发记录', self.assist_view, '连接后显示带时间戳的网络数据。此页独立于串口，不写入串口日志。')
        self.assist_highlight = self.assist_view.highlighter
        self._assist_totals = {}
        self.assist_counts = {}
        for index, direction in enumerate(('RX', 'TX')):
            badge = Badge('', direction.lower())
            badge.setToolTip('清屏以来的字节数和收发次数。TCP 按读写次数统计，广播发送按单次输入统计。')
            self.assist_counts[direction] = badge
            output.head.insertWidget(index + 3, badge)
        self._clear_assist()
        clear = QPushButton('清屏并归零')
        clear.clicked.connect(self._clear_assist)
        output.head.insertWidget(5, clear)
        layout.addWidget(output, 1)
        self.assist_hex_box = QCheckBox('HEX 收发')
        self.assist_hex_box.setToolTip('按 HEX 解码发送内容，新接收数据按十六进制显示')
        self.assist_input = QLineEdit()
        self.assist_input.setPlaceholderText('输入内容，回车发送。HEX 模式如 01 02 AA')
        self.assist_input.installEventFilter(self)
        self.assist_send_btn = ActionButton('发送', 'send')
        self.assist_send_btn.clicked.connect(self.handle_assist_send)
        layout.addLayout(row(self.assist_hex_box, self.assist_input, self.assist_send_btn))
        return tab_assist

    def _assist_placeholder(self):
        local = self.assist_mode_box.currentText() == 'TCP服务器'
        self.assist_addr_edit.setPlaceholderText(
            '本机监听地址，如 127.0.0.1:9000' if local else '远端地址，如 192.168.1.5:9000')

    def _clear_assist(self):
        self.assist_view.clear()
        for direction, badge in self.assist_counts.items():
            self._assist_totals[direction] = (0, 0)
            badge.setText(f'{direction} 0 B · 0 次')

    def _build_plot_page(self):
        # ---- 第四块：实时曲线（批12 功能①：正则捕获组即通道，QPainter 自绘）----
        tab_plot = QWidget()
        plot_layout = QVBoxLayout(tab_plot)
        plot_layout.setContentsMargins(0, 0, 0, 0)
        plot_layout.setSpacing(10)
        plot_ctrl = QHBoxLayout()
        plot_ctrl.addWidget(label('提取规则', heading=True))
        self.plot_pattern_edit = QLineEdit()
        self.plot_pattern_edit.setPlaceholderText(
            r"如 temp=(-?\d+\.?\d*)，捕获组即通道，多组=多通道"
        )
        plot_ctrl.addWidget(self.plot_pattern_edit, 1)
        self.btn_plot_toggle = ActionButton('启动', 'play')
        self.btn_plot_toggle.clicked.connect(self.handle_plot_toggle)
        plot_ctrl.addWidget(self.btn_plot_toggle)
        self.btn_plot_clear = QPushButton("清除")
        set_button_icon(self.btn_plot_clear, 'clear')
        self.btn_plot_clear.clicked.connect(self.handle_plot_clear)
        plot_ctrl.addWidget(self.btn_plot_clear)
        self.btn_plot_example = QPushButton('示例波形')
        self.btn_plot_example.setCheckable(True)
        self.btn_plot_example.setToolTip('预览三路模拟电压。不会读写串口或修改真实曲线。')
        set_button_icon(self.btn_plot_example, 'activity', tone='violet')
        plot_ctrl.addWidget(self.btn_plot_example)
        self.btn_plot_export = QPushButton('导出 CSV')
        self.btn_plot_export.clicked.connect(self.export_plot_csv)
        plot_ctrl.addWidget(self.btn_plot_export)
        plot_layout.addLayout(plot_ctrl)
        self.plot_channel = QLineEdit()
        self.plot_channel.setPlaceholderText('通道名，默认首路')
        self.plot_edge = QComboBox()
        self.plot_edge.addItems(['连续采集', '上升沿', '下降沿'])
        self.plot_level = QLineEdit()
        self.plot_level.setPlaceholderText('触发阈值')
        self.plot_post = QSpinBox()
        self.plot_post.setRange(0, 499)
        self.plot_post.setValue(50)
        self.plot_post.setSuffix(' 点')
        self.btn_plot_reset = QPushButton('重置视图')
        plot_layout.addLayout(row(QLabel('触发'), self.plot_edge, self.plot_channel, self.plot_level,
                                  QLabel('触发后'), self.plot_post, self.btn_plot_reset))
        # 批12：曲线使用说明（正则写法），常驻显示便于查阅
        self.plot_help_label = QLabel(
            "<b>写法：捕获组 () 即通道</b>，未命名组依次 ch1/ch2…，命名组取组名。示例："
            "<br>temp=(-?\\d+\\.?\\d*) 单通道　|　"
            "T=(\\d+\\.?\\d*)\\s+H=(\\d+\\.?\\d*) 双通道　|　"
            "RPM:\\s*(\\d+) 提取任意文本数字"
            "<br>要点：\\d+ 整数、\\.?\\d* 小数、-? 允许负数；"
            "(?:...) 非捕获组不算通道；一行多个捕获组=一拍采多点"
        )
        self.plot_help_label.setWordWrap(True)
        self.plot_help_label.setTextFormat(Qt.RichText)
        self.plot_help_label.setProperty('muted', True)
        self.plot_view = PlotWidget()
        self.btn_plot_example.toggled.connect(self.plot_view.set_preview)
        self.btn_plot_example.toggled.connect(self.btn_plot_clear.setDisabled)
        self.btn_plot_example.toggled.connect(
            lambda active: self.btn_plot_example.setText('退出示例' if active else '示例波形'))
        self.btn_plot_example.toggled.connect(self.btn_plot_export.setDisabled)
        self.btn_plot_reset.clicked.connect(self.plot_view.reset_view)
        plot_layout.addWidget(self.plot_view, 1)
        instructions = '横轴为主机接收时间，同一时刻用序号显示。滚轮缩放，左键游标 A，右键游标 B。'
        self.plot_measurement = QLabel(instructions)
        self.plot_measurement.setTextFormat(Qt.PlainText)
        self.plot_measurement.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.plot_measurement.setMinimumWidth(0)
        self.plot_measurement.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        def measurement(text):
            self.plot_measurement.setText(text or instructions)
            self.plot_measurement.setToolTip(text or instructions)
        self.plot_view.measured.connect(measurement)
        plot_layout.addWidget(self.plot_measurement)
        from aibox.ui.fault_panel import FaultPanel
        self.fault_panel = FaultPanel(self)
        plot_layout.addWidget(self.fault_panel)
        plot_layout.addWidget(self.plot_help_label)

        return tab_plot
