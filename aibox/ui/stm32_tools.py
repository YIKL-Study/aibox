"""STM32 development workbench. All tool/OS/probe I/O stays off the Qt thread."""
import json
import threading
import weakref
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QGridLayout, QHBoxLayout,
    QLabel, QLineEdit, QPlainTextEdit, QPushButton, QSizePolicy, QSpinBox, QVBoxLayout, QWidget)
from aibox.core.resources import write_outputs
from aibox.core.stm32_tools import execute
from aibox.ui.artifact_watch import ArtifactWatchPanel
from aibox.ui.gdb_watch import WatchPanel
from aibox.ui.workbench_visuals import ToolPageTabs
from aibox.ui.task_page import TaskPage
from aibox.ui.panels import Badge, OutputPanel, Section, form, highlight, hint, primary, split


class ToolPanel(TaskPage):
    def __init__(self, owner, note, title, result_title, glyph, *, compact=False):
        super().__init__()
        self.owner = weakref.proxy(owner)
        self.values = {}
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.inputs = Section(title, glyph, 'violet')
        self.form = form()
        self.inputs.body.addLayout(self.form)
        self.actions = QHBoxLayout()
        self.inputs.body.addStretch()
        self.inputs.body.addLayout(self.actions)
        self.output = QPlainTextEdit()
        self.output.setMaximumBlockCount(2000)
        self.results = OutputPanel(result_title, self.output, '运行操作后查看进度和结构化结果。')
        self.state = Badge('待运行')
        self.results.head.insertWidget(3, self.state)
        if compact:
            self.layout.addWidget(self.inputs)
            self.layout.addWidget(self.results, 1)
        else:
            self.layout.addWidget(split(self.inputs, self.results), 1)
        self.layout.addWidget(hint(note))
        self.progress.connect(self.output.appendPlainText)
        self.last_result = None
        self.activity_changed.connect(self.controls)
        self.activity_changed.connect(self._task_state)

    def _task_state(self):
        if self._busy and getattr(self, '_watch_operation', None) is None:
            self.state.show_value('执行中', 'accent')
            self.elapsed.hide()
        self.cancel_button.setEnabled(self._busy and getattr(self, 'shared_link', None) is None)
        self.export_button.setEnabled(not self._busy and self.last_result is not None)

    def controls(self):
        for widget in self.values.values():
            widget.setEnabled(not self._busy)

    def field(self, key, label, default='', choices=None, maximum=None, path=None, placeholder=''):
        if choices:
            widget = QComboBox()
            widget.addItems(choices)
            widget.setCurrentText(default)
        elif maximum:
            widget = QSpinBox()
            widget.setRange(0, maximum)
            widget.setValue(int(default))
        else:
            widget = QLineEdit(str(default))
            widget.setPlaceholderText(placeholder)
        self.values[key] = widget
        if path:
            row = QHBoxLayout()
            row.addWidget(widget, 1)
            button = QPushButton('选择…')
            def choose():
                value = QFileDialog.getExistingDirectory(self, label) if path == 'directory' else QFileDialog.getOpenFileName(self, label)[0]
                if value:
                    widget.setText(value)
            button.clicked.connect(choose)
            row.addWidget(button)
            self.form.addRow(label, row)
        else:
            self.form.addRow(label, widget)
        return widget

    def check(self, key, label, default=False):
        widget = QCheckBox(label)
        widget.setChecked(default)
        self.values[key] = widget
        self.form.addRow(widget)
        return widget

    def button(self, text, callback):
        button = QPushButton(text)
        button.clicked.connect(callback)
        self.actions.addWidget(button)
        return button

    def finish_controls(self):
        self.cancel_button = QPushButton('取消')
        self.cancel_button.clicked.connect(self._cancel.set)
        self.export_button = QPushButton('导出结果…')
        self.export_button.clicked.connect(self.export)
        self.elapsed = Badge('耗时 —')
        self.elapsed.hide()
        actions = QHBoxLayout()
        actions.addWidget(self.elapsed)
        actions.addStretch()
        actions.addWidget(self.cancel_button)
        actions.addWidget(self.export_button)
        self.results.body.addLayout(actions)
        self._task_state()

    def settings(self):
        return {key: widget.currentText() if isinstance(widget, QComboBox) else widget.value() if isinstance(widget, QSpinBox)
                else widget.isChecked() if isinstance(widget, QCheckBox) else widget.text() for key, widget in self.values.items()}

    def restore_settings(self, values):
        for key, value in {**getattr(self, 'defaults', {}), **values}.items():
            widget = self.values.get(key)
            if isinstance(widget, QComboBox) and widget.findText(str(value)) >= 0:
                widget.setCurrentText(str(value))
            elif isinstance(widget, QSpinBox):
                widget.setValue(int(value))
            elif isinstance(widget, QCheckBox):
                widget.setChecked(bool(value))
            elif isinstance(widget, QLineEdit):
                widget.setText(str(value))
        self.last_result = None
        self.output.clear()
        self.elapsed.hide()
        self.state.show_value('待运行', 'muted')
        self._task_state()
        if hasattr(self, 'artifacts'):
            self.artifacts.clear()
        if hasattr(self, 'firmware_artifacts'):
            self.firmware_artifacts.clear()
            self.controls()

    def invoke(self, domain, operation, parameters, allow_active=False):
        if self.active or self._closed:
            return
        if not allow_active and self.owner._automation_active():
            self.output.setPlainText('请先结束当前自动化/逐台任务')
            return
        project = self.owner._project
        base = project.path.parent if project else Path.cwd()
        logs = self.owner._log_dir
        project_path = project.path if project else None
        writer = self.owner._writer
        context = dict(logging=writer.health() if writer else None,
                       serial=dict(connected=self.owner._sender is not None, pending_tx=self.owner._tx_pending),
                       gdb=self.owner.stm32_page.gdb.status(), task_report=self.owner.automation_page.last_report)
        previous_build = self.owner.stm32_page.build.last_result
        linux = getattr(self.owner, 'linux_page', None)
        if linux and linux.session:
            context['ssh'] = linux.session.status()
        if previous_build:
            context['build'] = {k: previous_build[k] for k in ('status', 'outputs', 'elapsed_ms', 'diagnostics') if k in previous_build}
        self.output.clear()
        self.last_result = None
        self.start_task(lambda: execute(domain, operation, parameters, base, logs, project_path,
                                       self._cancel, logger=self.progress.emit, context=context))

    def on_result(self, result, error):
        self.state.show_result(result, error)
        elapsed = result.get('elapsed_ms') if isinstance(result, dict) else None
        self.elapsed.setVisible(isinstance(elapsed, (float, int)))
        if isinstance(elapsed, (float, int)):
            self.elapsed.show_value(f'{elapsed:.1f} ms', 'violet')
        if error:
            self.output.appendPlainText(error)
            return
        self.last_result = result
        self.output.appendPlainText(json.dumps(result, ensure_ascii=False, indent=2)[:200000])

    def export(self):
        if self._busy or self.last_result is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, '导出为新 JSON 文件', '', 'JSON (*.json)')
        if path:
            try:
                write_outputs({path: json.dumps(self.last_result, ensure_ascii=False, indent=2).encode('utf-8')})
            except (OSError, ValueError) as exc:
                self.output.appendPlainText(str(exc))


class BuildPanel(ToolPanel):
    def __init__(self, owner, handoff):
        super().__init__(owner, '调用本机编译工具；先预览计划再构建。构建会执行该工程已有的构建脚本，工具链不会自动安装。',
                         '编译设置', '构建输出', 'chip')
        self.handoff = handoff
        self.field('backend', '构建系统', 'cmake', ['cmake', 'make', 'ninja', 'platformio', 'cubeide', 'keil'])
        self.field('project_dir', '固件源码目录', '.', path='directory')
        self.field('build_dir', '产物目录', 'build', path='directory', placeholder='相对源码目录')
        self.field('executable', '工具路径', path='file', placeholder='留空自动查找')
        self.keil_row = self.form.rowCount()
        self.field('project_file', 'Keil 工程', path='file', placeholder='.uvproj 或 .uvprojx')
        self.field('target', '目标', placeholder='目标 / PIO 环境 / CubeIDE 工程配置')
        self.field('config', '构建配置', 'Debug')
        self.field('jobs', '并行数量', 4, maximum=64)
        self.field('timeout', '总超时 (s)', 600, maximum=7200)
        self.check('configure', '构建前配置 CMake')
        self.field('configure_args', '配置参数', '[]', placeholder='JSON 数组')
        self.values['backend'].currentTextChanged.connect(self._backend_changed)
        self._backend_changed()
        self.button('预览构建计划', lambda: self.run('inspect'))
        primary(self.button('开始构建', lambda: self.run('run')), 'play')
        self.artifacts = QComboBox()
        self.firmware_artifacts = QComboBox()
        for combo, title in ((self.artifacts, 'ELF / AXF'), (self.firmware_artifacts, 'BIN / HEX')):
            combo.setPlaceholderText(title + ' 产物')
            combo.setAccessibleName(title + ' 产物')
            combo.setMinimumContentsLength(8)
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.currentTextChanged.connect(combo.setToolTip)
        self.elf_button = QPushButton('ELF → 定位 / GDB')
        self.elf_button.clicked.connect(self.send_elf)
        row = QHBoxLayout()
        row.addWidget(self.artifacts, 1)
        row.addWidget(self.elf_button)
        self.results.body.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(self.firmware_artifacts, 1)
        self.flash_kind = QComboBox()
        self.flash_kind.addItems(['烧录器', '串口 Boot'])
        row.addWidget(self.flash_kind)
        self.stage_button = QPushButton('带入烧录')
        self.stage_button.clicked.connect(self.stage_firmware)
        row.addWidget(self.stage_button)
        self.results.body.addLayout(row)
        self.finish_controls()
        self.controls()

    def _backend_changed(self):
        backend = self.values['backend'].currentText()
        self.form.setRowVisible(self.keil_row, backend == 'keil')
        self.form.setRowVisible(self.values['config'], backend in ('cmake', 'cubeide'))
        for key in ('configure', 'configure_args'):
            self.form.setRowVisible(self.values[key], backend == 'cmake')

    def controls(self):
        super().controls()
        ready = not self._busy and (self.last_result or {}).get('status') == 'passed'
        self.elf_button.setEnabled(ready and bool(self.artifacts.currentText()))
        self.stage_button.setEnabled(ready and bool(self.firmware_artifacts.currentText()))

    def run(self, operation):
        try:
            if operation == 'run' and self.owner.stm32_page.gdb.active:
                raise ValueError('先断开 GDB，避免构建覆盖当前调试符号文件')
            p = self.settings()
            p['configure_args'] = json.loads(p['configure_args']) if p['backend'] == 'cmake' else []
            self.invoke('build', operation, p)
        except (ValueError, TypeError) as exc:
            self.output.setPlainText(str(exc))

    def on_result(self, result, error):
        super().on_result(result, error)
        self.artifacts.clear()
        self.firmware_artifacts.clear()
        if not error:
            for item in result.get('artifacts', []):
                if Path(item['path']).suffix.lower() in ('.elf', '.axf'):
                    self.artifacts.addItem(item['path'])
                elif Path(item['path']).suffix.lower() in ('.bin', '.hex'):
                    self.firmware_artifacts.addItem(item['path'])
        for combo in (self.artifacts, self.firmware_artifacts):
            if combo.count():
                combo.setCurrentIndex(0)
        self.controls()

    def send_elf(self):
        if not self.active and self.last_result and self.last_result.get('status') == 'passed' and self.artifacts.currentText():
            self.handoff(self.artifacts.currentText())

    def stage_firmware(self):
        if not self.active and self.last_result and self.last_result.get('status') == 'passed' and self.firmware_artifacts.currentText():
            self.owner._stage_firmware(self.firmware_artifacts.currentText(), 'boot' if self.flash_kind.currentIndex() else 'probe')


class CrashPanel(ToolPanel):
    def __init__(self, owner):
        super().__init__(owner, '离线定位：选择与运行固件匹配的 ELF/AXF。CFSR 等字段用 0x 前缀；仅基础帧支持 8 字。',
                         '符号与寄存器', '定位结果', 'alert')
        self.field('elf', 'ELF / AXF', path='file')
        self.field('addr2line', 'addr2line', path='file', placeholder='留空自动查找')
        self.field('addresses', '定位地址', '0x08000001', placeholder='空格或逗号分隔')
        self.field('core', '内核', 'cortex-m4', ['cortex-m0', 'cortex-m0+', 'cortex-m3', 'cortex-m4', 'cortex-m7', 'cortex-m23', 'cortex-m33'])
        registers = QGridLayout()
        for index, key in enumerate(('cfsr', 'hfsr', 'mmfar', 'bfar', 'pc', 'lr', 'xpsr')):
            widget = QLineEdit()
            widget.setPlaceholderText('0x…')
            widget.setAccessibleName(key.upper())
            self.values[key] = widget
            registers.addWidget(QLabel(key.upper()), index // 2, (index % 2) * 2)
            registers.addWidget(widget, index // 2, (index % 2) * 2 + 1)
        self.form.addRow(registers)
        self.field('stack', '基础帧', placeholder='r0 r1 r2 r3 r12 lr pc xpsr')
        self.check('with_symbols', '故障解码时同时定位 PC/LR')
        self.text = highlight(QPlainTextEdit())
        self.text.setMaximumHeight(70)
        self.text.setPlaceholderText('可粘贴 PC=0x... CFSR=0x... 等日志；日志不随工程保存')
        self.form.addRow('故障日志', self.text)
        self.button('查看 ELF', lambda: self.run('inspect'))
        self.button('地址 → 源码', lambda: self.run('symbolize'))
        primary(self.button('解释故障', lambda: self.run('fault')), 'activity')
        self.finish_controls()

    def run(self, operation):
        values = self.settings()
        if operation == 'inspect':
            p = dict(elf=values['elf'])
        elif operation == 'symbolize':
            p = dict(elf=values['elf'], addr2line=values['addr2line'], addresses=values['addresses'].replace(',', ' ').split())
        else:
            p = dict(core=values['core'], text=self.text.toPlainText(),
                     registers={k: values[k] for k in ('cfsr', 'hfsr', 'mmfar', 'bfar', 'pc', 'lr', 'xpsr') if values[k]})
            if values['stack'].strip():
                p['stack'] = values['stack'].replace(',', ' ').split()
            if values['with_symbols']:
                p.update(elf=values['elf'], addr2line=values['addr2line'])
        self.invoke('crash', operation, p, allow_active=True)


class SnapshotPanel(ToolPanel):
    def __init__(self, owner):
        super().__init__(owner, '只采集工程、实例、日志尾部、健康状态和所选文件哈希。导出前预览；已知字段脱敏不能覆盖任意设备业务文本。',
                         '快照范围', '快照预览', 'file', compact=True)
        self.field('files', '附带哈希的文件（分号分隔）')
        self.field('tail_lines', '每文件日志尾部行数', 100, maximum=500)
        self.check('include_settings', '包含工程配置（已知字段脱敏）')
        primary(self.button('收集当前调试快照', self.run), 'file')
        self.finish_controls()

    def run(self):
        p = self.settings()
        p['files'] = [v.strip() for v in p['files'].split(';') if v.strip()]
        self.invoke('context', 'collect', p, allow_active=True)


class NetworkPanel(ToolPanel):
    def __init__(self, owner):
        super().__init__(owner, '本机网卡/IPv4 路由、单主机 DNS、单端口 TCP 连通性。TCP 成功不等于 GDB/HTTP 等上层服务正常。',
                         '连接目标', '诊断结果', 'network', compact=True)
        self.field('host', '主机/IP', '127.0.0.1')
        self.field('port', '端口', 3333, maximum=65535)
        self.field('timeout', '超时（秒）', 5, maximum=30)
        self.button('本机接口 / 路由', lambda: self.run('inspect'))
        self.button('DNS 解析', lambda: self.run('dns'))
        primary(self.button('检查 TCP 端口', lambda: self.run('tcp')), 'network')
        self.finish_controls()

    def run(self, operation):
        self.invoke('network', operation, {} if operation == 'inspect' else self.settings(), allow_active=True)


class GdbPanel(ToolPanel):
    def __init__(self, owner):
        super().__init__(owner, '连接已经启动的 OpenOCD/ST-Link/J-Link/pyOCD GDB Server；本工具不自动启动服务器、复位或下载固件。连接可能按服务端行为暂停目标。',
                         'GDB 连接与参数', '调试输出', 'chip')
        self.session = None
        self.shared_link = None
        self._local_settings = None
        self._watch_operation = None
        # Keep the connection form visible while switching between output and Watch.
        panes = self.layout.itemAt(0).widget()
        self.debug_tabs = ToolPageTabs()
        panes.replaceWidget(1, self.debug_tabs)
        self.debug_tabs.addTab(self.results, '调试输出')
        self.watch = WatchPanel(self.status, lambda: self.session)
        self.watch.requested.connect(self.perform)
        self.debug_tabs.addTab(self.watch, 'Watch 变量')
        self.shared_banner = QLabel()
        self.shared_banner.setWordWrap(True)
        self.shared_banner.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.shared_banner.setTextFormat(Qt.PlainText)
        self.shared_banner.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.inputs.body.insertWidget(1, self.shared_banner)
        self.field('elf', '匹配的 ELF / AXF', path='file')
        self.field('gdb', 'GDB 路径', path='file', placeholder='留空自动查找')
        self.field('host', 'GDB Server 主机', '127.0.0.1')
        self.field('port', 'GDB Server 端口', 3333, maximum=65535)
        self.field('timeout', '命令超时（秒）', 5, maximum=30)
        self._local_rows = range(self.form.rowCount())
        self._connection_inputs = [*self.values.values(), *self.inputs.findChildren(QPushButton)]
        self.connect_button = primary(self.button('连接', self.connect_server), 'link')
        self.disconnect_button = self.button('断开', self.disconnect_server)
        self.detach_button = self.button('解除绑定', lambda: self.owner.shared_connections.detach('gdb'))
        self.field('location', '断点位置', 'main', placeholder='函数 / 文件:行 / *0x地址')
        self.field('number', '删除断点编号', '1')
        self.field('expression', '只读表达式', '$pc')
        self.field('address', '内存地址', '0x20000000')
        self.field('size', '读取字节数', 64, maximum=4096)
        self.field('core', 'SCB 故障采集模型', 'cortex-m4', ['cortex-m3', 'cortex-m4', 'cortex-m7', 'cortex-m33'])
        row = QGridLayout()
        self.operation_buttons = {}
        for index, (label, operation) in enumerate((('状态', 'status'), ('暂停', 'halt'), ('继续', 'continue'), ('单步', 'step'),
                                 ('步过', 'next'), ('调用栈', 'backtrace'), ('寄存器', 'registers'),
                                 ('添加断点', 'breakpoint_add'), ('删除断点', 'breakpoint_remove'),
                                 ('读取变量', 'evaluate'), ('读取内存', 'memory'), ('故障寄存器', 'fault'), ('事件', 'events'))):
            button = QPushButton(label)
            button.clicked.connect(lambda checked=False, op=operation: self.perform(op))
            row.addWidget(button, index // 4, index % 4)
            self.operation_buttons[operation] = button
        self.results.body.addLayout(row)
        watch_actions = QHBoxLayout()
        self.watch_execution = {}
        for action in ('halt', 'continue', 'step', 'next'):
            button = QPushButton(self.operation_buttons[action].text())
            button.clicked.connect(lambda checked=False, op=action: self.perform(op))
            watch_actions.addWidget(button)
            self.watch_execution[action] = button
        watch_actions.addStretch()
        watch_cancel = QPushButton('取消')
        watch_cancel.clicked.connect(self._cancel.set)
        watch_actions.addWidget(watch_cancel)
        self.watch.body.insertLayout(1, watch_actions)
        self.watch.updated.connect(self._watch_controls)
        self.watch_cancel = watch_cancel
        self.finish_controls()
        self.defaults = super().settings()
        self.values['number'].textChanged.connect(self._update_remove_button)
        self.controls()

    @property
    def active(self):
        return self._busy or self.session is not None

    @property
    def shared_busy(self):
        return self._busy or (self.session is not None and self.shared_link is None)

    def settings(self):
        # Expressions and breakpoint locations can also belong to a different project.
        if self._local_settings is not None:
            return self._local_settings.copy()
        return dict(super().settings(), watch_expressions=self.watch.expressions())

    def restore_settings(self, values):
        if self.shared_link is None:
            super().restore_settings(values)
            self.watch.restore(values.get('watch_expressions', []))

    def attach_shared(self, link):
        if link.kind != 'gdb':
            raise ValueError('请选择 GDB 共享连接')
        if self._closed or self.shared_busy:
            raise ValueError('请先等待操作完成并断开独立 GDB 会话')
        if self.shared_link is link:
            self.refresh_shared()
            return
        if self.shared_link is not None:
            raise ValueError('请先解除当前 GDB 共享连接，再选择其他会话')
        self._local_settings = self.settings()
        # Restore the factory defaults. A breakpoint ID belongs only to its original target.
        self.restore_settings({'number': ''})
        self.values['number'].setPlaceholderText('输入共享目标上的断点编号')
        self.session = self.shared_link = link
        self.activity_changed.emit()

    def _release_shared(self):
        self.session = self.shared_link = None
        self.restore_settings(self._local_settings)
        self.values['number'].setPlaceholderText('')
        self._local_settings = None

    def detach_shared(self):
        if self.shared_link is None:
            return
        if self._busy:
            raise ValueError('请等待当前 GDB 操作完成')
        self._release_shared()
        self.activity_changed.emit()

    def refresh_shared(self):
        if self.shared_link is not None and not self._closed:
            self.controls()

    def status(self):
        return self.session.status() if self.session is not None else dict(connected=False)

    def _update_remove_button(self):
        if self.shared_link is not None:
            self.operation_buttons['breakpoint_remove'].setEnabled(
                not self._busy and bool(self.status().get('connected') and self.values['number'].text().strip()))

    def controls(self):
        super().controls()
        link = self.shared_link
        shared = link is not None
        connected = self.session is not None
        info = self.status()
        self.shared_banner.setVisible(shared)
        if shared:
            connected = bool(info.get('connected'))
            state = ('共享 GDB · ' + str(info.get('target_state') or '已连接') if connected
                     else '共享 GDB 已失联 · ' + str(info.get('lost_reason') or '操作已停用，可解除绑定'))
            elf = str(info.get('elf') or '—')
            digest = str(info.get('elf_sha256') or '—')
            self.shared_banner.setToolTip(f"ELF {elf}\nSHA-256 {digest}")
            path = self.shared_banner.fontMetrics().elidedText(elf, Qt.ElideMiddle, max(240, self.width() - 260))
            self.shared_banner.setText(
                f"{state} · {info.get('host', '—')}:{info.get('port', '—')}\n"
                f"归属 CLI 会话 {link.session_id} · 连接 {link.connection_id}\n"
                f"ELF {path} · SHA-256 {digest[:12]}{'…' if len(digest) > 12 else ''}")
        else:
            self.shared_banner.clear()
            self.shared_banner.setToolTip('')
        for row in self._local_rows:
            self.form.setRowVisible(row, not shared)
        for widget in self._connection_inputs:
            widget.setEnabled(not self.active)
        self.connect_button.setVisible(not shared)
        self.connect_button.setEnabled(not self.active)
        self.disconnect_button.setText('断开共享连接…' if shared else '断开')
        self.disconnect_button.setEnabled(connected and not self._busy)
        self.detach_button.setVisible(shared)
        self.detach_button.setEnabled(shared and not self._busy)
        self.cancel_button.setVisible(not shared)
        self.cancel_button.setEnabled(not shared and self._busy)
        self.export_button.setEnabled(not self._busy and self.last_result is not None)
        for button in self.operation_buttons.values():
            button.setEnabled(connected and not self._busy)
        self.watch.sync(info, self._busy)
        self._update_remove_button()

    def _watch_controls(self):
        info = self.watch.info
        available = bool(info.get('connected')) and not self._busy
        target = info.get('target_state')
        self.watch_execution['halt'].setEnabled(available and target in ('running', 'connected'))
        for action in ('continue', 'step', 'next'):
            self.watch_execution[action].setEnabled(available and target == 'stopped')
        self.watch_cancel.setVisible(self.shared_link is None)
        self.watch_cancel.setEnabled(self._busy and self.shared_link is None)

    def connect_server(self):
        if self.active or self.owner._automation_active():
            self.output.setPlainText('已有调试会话/任务，请先结束')
            return
        from aibox.core.gdb_bridge import GdbSession
        values = self.settings()
        p = {k: values[k] for k in ('elf', 'gdb', 'host', 'port', 'timeout')}
        project = self.owner._project
        base = project.path.parent if project else Path.cwd()
        self.watch.reset_values()
        self.start_task(lambda: dict(resource=GdbSession(**p, base_dir=base, cancel=self._cancel)))

    def disconnect_server(self):
        if self.shared_link is not None:
            if not self._busy and self.status().get('connected'):
                self.owner.shared_connections.request_disconnect('gdb')
            return
        self._cancel.set()
        if self._busy:
            return
        session, self.session = self.session, None
        if session:
            self.watch.reset_values()
            self.start_task(lambda: (session.close(), dict(connected=False))[1])

    def perform(self, operation, parameters=None):
        if self._busy or self._closed:
            return
        session = self.session
        if session is None:
            self.output.setPlainText('先连接 GDB Server')
            return
        values = super().settings()
        is_watch = operation in ('watch_read', 'watch_write')
        if not is_watch:
            self.last_result = None
        params = parameters if parameters is not None else {
            'breakpoint_add': dict(location=values['location']), 'breakpoint_remove': dict(number=values['number']),
            'evaluate': dict(expression=values['expression']), 'memory': dict(address=values['address'], size=values['size']),
            'fault': dict(core=values['core']),
        }.get(operation, {})
        if self.shared_link is not None:
            if not session.status().get('connected'):
                self.refresh_shared()
                return
            if operation == 'breakpoint_remove' and not values['number'].strip():
                self.output.appendPlainText('请先输入共享目标上的断点编号')
                return
            action = lambda: session.call('gdb_operation', operation=operation, parameters=params)
        else:
            action = lambda: session.operation(operation, params)
        if is_watch:
            self._watch_operation = operation
        self.start_task(action)

    def on_result(self, result, error):
        if self._watch_operation is not None:
            operation, self._watch_operation = self._watch_operation, None
            self.watch.finished(operation, result, error)
            return
        if error and self.watch.isVisible():
            self.watch.feedback.setText(error)
        if self.shared_link is None and not error and isinstance(result, dict) and 'resource' in result:
            self.session = result['resource']
            result = self.session.status()
        super().on_result(result, error)

    def shutdown(self):
        super().shutdown()
        self.watch.timer.stop()
        if self.shared_link is not None:
            self._release_shared()
        elif self.session is not None:
            session, self.session = self.session, None
            threading.Thread(target=session.close, daemon=True).start()


class STM32ToolsPage(QWidget):
    def __init__(self, owner):
        super().__init__()
        layout = QVBoxLayout(self)
        self.tabs = ToolPageTabs()
        layout.addWidget(self.tabs)
        self.crash = CrashPanel(owner)
        self.gdb = GdbPanel(owner)
        self.snapshot = SnapshotPanel(owner)
        self.network = NetworkPanel(owner)
        self.build = BuildPanel(owner, self.select_elf)
        self.artifacts = ArtifactWatchPanel(owner, self.select_elf)
        self.panels = dict(build=self.build, crash=self.crash, snapshot=self.snapshot,
                           gdb=self.gdb, network=self.network, artifacts=self.artifacts)
        for panel in self.panels.values():
            panel.defaults = panel.settings()
        for key, title in (('build', '固件编译'), ('crash', '崩溃 / ELF 定位'), ('snapshot', '调试快照'),
                           ('gdb', 'GDB 调试'), ('network', '网络诊断'), ('artifacts', '外部产物跟踪')):
            self.tabs.addTab(self.panels[key], title)

    def select_elf(self, path):
        self.crash.values['elf'].setText(path)
        if self.gdb.shared_link is None:
            self.gdb.values['elf'].setText(path)
        self.snapshot.values['files'].setText(path)
        self.tabs.setCurrentWidget(self.crash)

    @property
    def active(self):
        return any(p.active for p in self.panels.values())

    def settings(self):
        return {key: panel.settings() for key, panel in self.panels.items()}

    def restore_settings(self, value):
        for key, panel in self.panels.items():
            panel.restore_settings(value.get(key, {}))
        self.crash.text.clear()

    def shutdown(self):
        for panel in self.panels.values():
            panel.shutdown()
