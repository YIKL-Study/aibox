"""Linux board workbench: SSH/SFTP/PTY, with native I/O confined to workers."""
import json
import threading
import weakref
from collections import deque

from PySide6.QtCore import QTimer, Signal, Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QGridLayout, QHeaderView, QHBoxLayout,
    QLabel, QLineEdit, QPlainTextEdit, QPushButton, QSpinBox, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget)

from aibox.core.process_tools import ToolScope
from aibox.core.ssh_session import SSHSession, probe_host
from aibox.ui.serial_terminal import TerminalWidget
from aibox.ui.workbench_visuals import ToolPageTabs
from aibox.ui.task_page import TaskPage
from aibox.ui.panels import Badge, OutputPanel, Section, form, hint, primary, row as panel_row, split
from aibox.ui.table_visuals import DataCellDelegate


class _SharedSSH:
    """Expose the SSHSession subset used by panels. Only workers call operation()."""

    def __init__(self, link):
        self.link = link

    def status(self):
        return self.link.status()

    def operation(self, operation, parameters=None, cancel=None):
        if cancel is not None and cancel.is_set():
            raise RuntimeError('操作已取消')
        if not self.status()['connected']:
            raise RuntimeError('共享 SSH 已失联，未重试')
        return self.link.call('ssh_operation', operation=operation, parameters=parameters or {})


class LinuxPanel(TaskPage):
    def __init__(self, workbench, note, title, *, side=False):
        super().__init__()
        self.workbench = weakref.proxy(workbench)
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.inputs = Section(title, 'terminal' if side else 'file', 'tx')
        self.form = form()
        self.inputs.body.addLayout(self.form, 1)
        self.actions = QHBoxLayout()
        self.inputs.body.addLayout(self.actions)
        self.output = QPlainTextEdit()
        self.output.setMaximumBlockCount(2000)
        self.results = OutputPanel('输出', self.output, '连接 SSH 后运行操作，这里会显示设备返回的数据。')
        self.state = Badge('等待操作')
        self.results.head.insertWidget(3, self.state)
        if side:
            self.layout.addWidget(split(self.inputs, self.results), 1)
        else:
            self.layout.addWidget(self.inputs)
            self.layout.addWidget(self.results, 1)
        self.layout.addWidget(hint(note))
        self.activity_changed.connect(workbench.controls)

    def reset(self):
        self.output.clear()
        self.state.show_value('等待操作', 'muted')

    def field(self, title, default='', picker=None):
        widget = QLineEdit(default)
        if picker:
            row = QHBoxLayout()
            row.addWidget(widget, 1)
            button = QPushButton('选择…')
            def select():
                value = (QFileDialog.getSaveFileName(self, title)[0] if picker == 'save'
                         else QFileDialog.getOpenFileName(self, title)[0])
                if value:
                    widget.setText(value)
            button.clicked.connect(select)
            row.addWidget(button)
            self.form.addRow(title, row)
        else:
            self.form.addRow(title, widget)
        return widget

    def button(self, text, handler):
        button = QPushButton(text)
        button.clicked.connect(handler)
        self.actions.addWidget(button)
        return button

    def invoke(self, operation, parameters=None):
        if self._busy or self._closed:
            return False
        session = self.workbench.session
        if session is None or not session.status()['connected']:
            self.state.show_value('未连接', 'warn')
            self.output.setPlainText('共享 SSH 已失联，未重试' if self.workbench.shared_link else '请先连接 SSH')
            return False
        # A following log keeps its last valid frame while a refresh is in flight.
        if operation != 'logs' or not self.following:
            self.state.show_value('执行中', 'accent')
            self.output.setPlainText('执行中…')
        self._operation = operation
        return self.start_task(lambda: session.operation(operation, parameters, self._cancel))

    def on_result(self, result, error):
        self.state.show_result(result, error)
        self.output.setPlainText(error if error else json.dumps(result, ensure_ascii=False, indent=2))


class CommandPanel(LinuxPanel):
    def __init__(self, workbench):
        super().__init__(workbench, '明确执行远端 Shell 命令；不会自动 sudo、重连或重发。超时/断开后远端进程可能仍在运行。', '远端 Shell', side=True)
        self.command = QPlainTextEdit()
        self.command.setMinimumHeight(90)
        self.command.setPlaceholderText('例如 uname -a；运行服务/部署指令前核对目标主机')
        self.form.addRow(self.command)
        self.timeout = QSpinBox()
        self.timeout.setRange(1, 3600)
        self.timeout.setValue(30)
        self.form.addRow('超时（秒）', self.timeout)
        self.run_button = primary(self.button('执行命令', self.run), 'play')
        self.cancel_button = self.button('取消当前命令', self._cancel.set)
        templates = QHBoxLayout()
        self.form.addRow(templates)
        for title, command in [('填入内核日志', 'dmesg | tail -n 100'),
                               ('填入服务日志', 'journalctl -n 100 --no-pager')]:
            template = QPushButton(title)
            template.clicked.connect(lambda checked=False, command=command: self.command.setPlainText(command))
            templates.addWidget(template)

    def run(self):
        self.invoke('exec', dict(command=self.command.toPlainText(), timeout=self.timeout.value()))

    def on_result(self, result, error):
        if error:
            self.state.show_result(result, error)
            self.output.setPlainText(error)
        else:
            code = result['exit_code']
            self.state.show_value(f'退出码 {code}' + (' · 截断' if result['truncated'] else ''),
                                  'error' if code != 0 else 'warn' if result['truncated'] else 'ok')
            self.output.setPlainText('状态：%s　退出码：%s　输出截断：%s\n\n标准输出：\n%s\n标准错误：\n%s' %
                (result['status'], result['exit_code'], result['truncated'], result['stdout'], result['stderr']))


class FilesPanel(LinuxPanel):
    def __init__(self, workbench):
        super().__init__(workbench, 'SFTP 文件传输：上传默认 SHA256 回读校验；覆盖需显式启用并要求服务器支持原子替换。下载只创建新文件。', 'SFTP 文件传输', side=True)
        self.remote_dir = self.field('远端目录', '/')
        self.remote = self.field('远端文件', '/tmp/app.bin')
        self.local = self.field('本地上传文件', picker='open')
        self.destination = self.field('本地下载新文件', picker='save')
        row = QHBoxLayout()
        self.overwrite = QCheckBox('允许覆盖远端普通文件')
        self.executable = QCheckBox('上传后设置 0755（可执行）')
        row.addWidget(self.overwrite)
        row.addWidget(self.executable)
        self.form.addRow(row)
        listing = primary(QPushButton('列出目录'), 'folder')
        listing.clicked.connect(lambda: self.invoke('list', dict(path=self.remote_dir.text())))
        self.inputs.head.addWidget(listing)
        self.button('上传', self.upload)
        self.button('下载', lambda: self.invoke('download', dict(remote=self.remote.text(), local=self.destination.text())))
        self.cancel_button = self.button('取消传输', self._cancel.set)
        self.tree = QTreeWidget()
        self.tree.setAlternatingRowColors(True)
        self.tree.setRootIsDecorated(False)
        self.tree.setItemDelegate(DataCellDelegate(self.tree, mono=(2, 3),
            columns={1: lambda kind: 'accent' if kind == 'directory' else 'rx', 2: 'violet', 3: 'tx'}))
        self.tree.setHeaderLabels(['名称', '类型', '字节', '权限'])
        self.tree.itemDoubleClicked.connect(self.choose_remote)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        for column in (1, 2, 3):
            self.tree.header().setSectionResizeMode(column, QHeaderView.ResizeToContents)
        self.results.title.setText('目录与传输')
        self.results.body.insertWidget(1, self.tree, 2)
        self.results.body.addWidget(hint('双击目录进入，双击文件填入远端文件路径。'))

    def upload(self):
        p = dict(local=self.local.text(), remote=self.remote.text(), overwrite=self.overwrite.isChecked(), verify=True)
        if self.executable.isChecked():
            p['mode'] = 0o755
        self.invoke('upload', p)

    def deployment_task(self):
        if self.workbench.shared_link is not None:
            self.output.setPlainText('共享 SSH 不生成部署任务，以免复用本地连接配置。')
            return
        from aibox.core.automation import validate_task
        workbench = self.workbench
        owner = workbench.owner
        if owner.automation_page.active:
            self.output.setPlainText('请先结束当前调试任务')
            return
        parameters = dict(local=self.local.text(), remote=self.remote.text(), overwrite=self.overwrite.isChecked(), verify=True)
        if self.executable.isChecked():
            parameters['mode'] = 0o755
        operations = [dict(operation='upload', parameters=parameters)]
        command = workbench.command.command.toPlainText().strip()
        if command:
            operations.append(dict(operation='exec', parameters=dict(command=command, timeout=workbench.command.timeout.value())))
        document = dict(version=1, name='Linux 文件部署', steps=[dict(id='deploy', type='linux',
                        params=dict(connection=workbench.connection(), operations=operations))])
        try:
            validate_task(document)
        except ValueError as exc:
            self.output.setPlainText(str(exc))
            return
        owner.automation_page.task_path.clear()
        owner.automation_page.editor.setPlainText(json.dumps(document, ensure_ascii=False, indent=2))
        self.output.setPlainText('已生成上传任务' + ('，包含远程命令' if command else '') + '；请到“调试任务”检查并明确运行。临时密码不会写入任务。')
        owner.toolbox.open_related('automation')

    def choose_remote(self, item, column):
        from pathlib import PurePosixPath
        path = str(PurePosixPath(self.remote_dir.text()) / item.text(0))
        if item.text(1) == 'directory':
            self.remote_dir.setText(path)
            self.invoke('list', dict(path=path))
        else:
            self.remote.setText(path)

    def on_result(self, result, error):
        super().on_result(result, error)
        if not error and self._operation == 'list':
            self.tree.clear()
            for item in result['entries']:
                node = QTreeWidgetItem(self.tree, [item['name'], item['kind'], str(item['size']), oct(item['mode'])])
                node.setToolTip(0, item['name'])
            truncated = result.get('truncated')
            self.state.show_value(f"{len(result['entries'])} 项" + (' · 截断' if truncated else ''), 'warn' if truncated else 'rx')


class LogsPanel(LinuxPanel):
    def __init__(self, workbench):
        super().__init__(workbench, '通过 SFTP 读取日志尾部，不执行日志正文中的命令。最多 64 KiB / 200 行；轮询每秒一次，替换显示最新尾部。', '日志来源')
        self.path = self.field('远端日志文件', '/var/log/messages')
        primary(self.button('读取日志尾部', self.read), 'file')
        self.follow_button = self.button('开始跟随', self.toggle)
        self.following = False
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.read)

    def read(self):
        if not self._busy:
            self.invoke('logs', dict(path=self.path.text(), max_bytes=65536, lines=200))

    def toggle(self):
        if not self.following and self.workbench.shared_link is not None and not self.workbench.session.status()['connected']:
            self.output.setPlainText('共享 SSH 已失联，无法跟随日志')
            return
        self.following = not self.following
        self.follow_button.setText('停止跟随' if self.following else '开始跟随')
        if self.following:
            self.timer.start()
            self.read()
        else:
            self.timer.stop()
            self._cancel.set()
        self.workbench.controls()

    def on_result(self, result, error):
        if error:
            self.state.show_result(result, error)
        else:
            count = len(result['text'].splitlines())
            self.state.show_value(f"{count} 行" + (' · 已截断' if result.get('truncated') else ''), 'warn' if result.get('truncated') else 'rx')
        text = error if error else result['text']
        if self.output.toPlainText() != text:
            self.output.setPlainText(text)
            if self.following:
                bar = self.output.verticalScrollBar()
                bar.setValue(bar.maximum())
        if error and self.following:
            self.toggle()

    def stop_follow(self):
        if self.following:
            self.toggle()

    def shutdown(self):
        self.timer.stop()
        self.following = False
        super().shutdown()


class SystemPanel(LinuxPanel):
    def __init__(self, workbench):
        super().__init__(workbench, '只读采集 /proc、系统信息和 df -Pk。缺少权限时显示对应错误，不自动提权。', '系统指标')
        self.cpu = Badge('CPU —')
        self.memory = Badge('可用内存 —')
        self.interfaces = Badge('网卡 —')
        self.issues = Badge('读取错误 —')
        for badge in (self.cpu, self.memory, self.interfaces, self.issues):
            self.inputs.head.addWidget(badge)
        primary(self.button('采集系统诊断', self.collect), 'activity')
        self.results.title.setText('系统诊断')

    def reset(self):
        super().reset()
        for badge, title in ((self.cpu, 'CPU'), (self.memory, '可用内存'), (self.interfaces, '网卡'), (self.issues, '读取错误')):
            badge.show_value(title + ' —', 'muted')

    def collect(self):
        if not self._busy:
            self.reset()
            self.invoke('diagnostics')

    def on_result(self, result, error):
        super().on_result(result, error)
        if error:
            return
        cpu = result.get('cpu_percent')
        if cpu is not None:
            self.cpu.show_value(f'CPU {cpu:g}%', 'violet')
        memory = result.get('memory_bytes', {}).get('MemAvailable')
        if memory is not None:
            self.memory.show_value(f'可用内存 {memory / 1048576:.1f} MiB', 'rx')
        if 'interfaces' in result:
            self.interfaces.show_value(f"网卡 {len(result['interfaces'])}", 'accent')
        issues = len(result.get('errors', {}))
        self.issues.show_value(f'读取错误 {issues}', 'warn' if issues else 'ok')


class TerminalPanel(TaskPage):
    def __init__(self, workbench):
        super().__init__()
        self.workbench = weakref.proxy(workbench)
        self.outgoing = deque()
        self.pending_bytes = 0
        self.size_pending = None
        self.shared_open = False
        self.close_pending = False
        self._read_due = False
        self._task_session = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.dimensions = Badge('—', 'rx')
        panel = Section('SSH 终端', 'terminal', 'ok', self.dimensions)
        outer.addWidget(panel)
        layout = panel.body
        row = panel.head
        self.open_button = primary(QPushButton('打开 SSH 终端'), 'play')
        self.open_button.clicked.connect(self.open_terminal)
        row.addWidget(self.open_button)
        self.close_button = QPushButton('关闭终端')
        self.close_button.clicked.connect(self.close_terminal)
        row.addWidget(self.close_button)
        self.encoding = QComboBox()
        self.encoding.addItems(['utf-8', 'gb18030', 'latin-1'])
        self.encoding.currentTextChanged.connect(lambda value: self.widget.reset(encoding=value))
        row.addWidget(QLabel('编码'))
        row.addWidget(self.encoding)
        self.font_size = QSpinBox()
        self.font_size.setRange(8, 28)
        self.font_size.setValue(12)
        self.font_size.valueChanged.connect(lambda value: self.widget.set_font_size(value))
        row.addWidget(QLabel('字号'))
        row.addWidget(self.font_size)
        self.widget = TerminalWidget()
        self.widget.send_requested.connect(self.send)
        self.widget.reply_requested.connect(self.send)
        self.widget.grid_changed.connect(lambda cols, rows: setattr(self, 'size_pending', (cols, rows)))
        self.widget.grid_changed.connect(lambda cols, rows: self.dimensions.setText(f'{cols} × {rows}'))
        layout.addWidget(self.widget, 1)
        self.status = QLabel('连接 SSH 后明确打开交互终端；支持 ANSI/VT、Tab、方向键、Ctrl+C。键盘输入不单独落盘。')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.timer = QTimer(self)
        self.timer.setInterval(20)
        self.timer.timeout.connect(self.tick)
        self.timer.start()
        self.activity_changed.connect(workbench.controls)

    def open_terminal(self):
        if self._busy or self._closed or self.shared_open:
            return
        self.outgoing.clear()
        self.pending_bytes = 0
        self.widget.reset()
        self.control('terminal_open', dict(columns=self.widget.model.screen.columns, lines=self.widget.model.screen.lines))

    def close_terminal(self):
        if self.shared_open and self._busy:
            # Let the one in-flight request finish. Do not lose a click during polling.
            self.close_pending = True
            self.timer.stop()
            self.workbench.controls()
        else:
            self.control('terminal_close')

    def control(self, operation, parameters=None):
        if self._busy or self._closed:
            return False
        session = self.workbench.session
        if self.workbench.shared_link is not None:
            if not session.status()['connected'] or (operation != 'terminal_open' and not self.shared_open):
                return False
        if operation == 'terminal_close':
            if self.shared_open:
                self.timer.stop()
            self.outgoing.clear()
            self.pending_bytes = 0
        if session is None:
            self.status.setText('请先连接 SSH')
            return False
        self._operation = operation
        self._task_session = session
        return self.start_task(lambda: session.operation(operation, parameters, self._cancel))

    def send(self, raw):
        if self.workbench.shared_link is not None and (not self.shared_open or not self.timer.isActive()):
            return
        if self.pending_bytes + len(raw) > 128 * 1024:
            self.status.setText('待发送缓冲已满，本次输入未发送')
            return
        if self.workbench.session is None or not self.workbench.session.status()['terminal_open']:
            self.status.setText('请先打开 SSH 终端')
            return
        self.outgoing.append(bytes(raw))
        self.pending_bytes += len(raw)
        if self.shared_open:
            self.workbench.controls()

    def tick(self):
        if self._closed:
            return
        session = self.workbench.session
        if session is None:
            return
        if self.workbench.shared_link is not None:
            if self._busy or not self.shared_open or not self.timer.isActive():
                return
            if not session.status()['connected']:
                self.workbench.refresh_shared()
                return
            if self._read_due:
                self._read_due = False
                self.control('terminal_read', dict(maximum=8192))
            elif self.outgoing:
                # Batch keystrokes within the 64 KiB terminal_send limit.
                raw = bytearray()
                while self.outgoing and len(raw) < 65536:
                    chunk = self.outgoing.popleft()
                    room = 65536 - len(raw)
                    raw.extend(chunk[:room])
                    if len(chunk) > room:
                        self.outgoing.appendleft(chunk[room:])
                self.pending_bytes -= len(raw)
                self._read_due = True
                self.control('terminal_send', dict(hex=raw.hex()))
            elif self.size_pending:
                columns, lines = self.size_pending
                self.size_pending = None
                self._read_due = True
                self.control('terminal_resize', dict(columns=columns, lines=lines))
            else:
                self.control('terminal_read', dict(maximum=8192))
            return
        # Only reads an in-memory inbox; all socket calls remain in workers.
        result = session.operation('terminal_read', dict(maximum=8192))
        self._display(result)
        if not self._busy and result['terminal_open']:
            if self.outgoing:
                raw = self.outgoing.popleft()
                self.pending_bytes -= len(raw)
                self.control('terminal_send', dict(hex=raw.hex()))
            elif self.size_pending:
                columns, lines = self.size_pending
                self.size_pending = None
                self.control('terminal_resize', dict(columns=columns, lines=lines))

    def _display(self, result):
        if result['error']:
            self.status.setText(result['error'])
        if result['bytes']:
            try:
                self.widget.feed(bytes.fromhex(result['hex']))
            except Exception as exc:
                self.status.setText('终端显示失败：' + str(exc))

    def on_result(self, result, error):
        session, self._task_session = self._task_session, None
        if session is not self.workbench.session:
            return
        if self.workbench.shared_link is not None:
            if not session.status()['connected']:
                self.workbench.refresh_shared()
                return
            if self.close_pending:
                self.close_pending = False
                self.control('terminal_close')
                return
            if error:
                self.timer.stop()
            elif self._operation == 'terminal_open':
                self.shared_open = True
                self.timer.start(100)
            elif self._operation == 'terminal_close':
                self.disconnected()
            elif self._operation == 'terminal_read':
                self._display(result)
                if not result['terminal_open'] or result['error']:
                    self.disconnected()
                    self.status.setText(result['error'] or '共享终端已关闭')
                return
        if error:
            self.outgoing.clear()
            self.pending_bytes = 0
            self.status.setText(error + '；未自动重试输入')
        elif self._operation in ('terminal_open', 'terminal_close'):
            self.status.setText('SSH 终端已打开' if self._operation == 'terminal_open' else 'SSH 终端已关闭')

    def disconnected(self):
        if self.workbench.shared_link is not None:
            self.timer.stop()
        self.shared_open = False
        self.close_pending = False
        self._read_due = False
        self.outgoing.clear()
        self.pending_bytes = 0
        self.size_pending = None
        self._cancel.set()
        self.status.setText('SSH 已断开，屏幕保留')

    def shutdown(self):
        self.timer.stop()
        self.disconnected()
        self._task_session = None
        self.widget.shutdown()
        super().shutdown()


class LinuxWorkbenchPage(TaskPage):
    close_finished = Signal()

    def __init__(self, owner):
        super().__init__()
        self.owner = weakref.proxy(owner)
        self.session = None
        self.shared_link = None
        self._local_settings = None
        self._scope = None
        self._closing = False
        self._defaults = None
        layout = QVBoxLayout(self)
        self.note = hint('')
        self.link_status = Badge('未连接')
        self.login = Section('SSH', 'link', 'ok', self.link_status)
        layout.addWidget(self.login)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        self.quick = QWidget()
        quick = QHBoxLayout(self.quick)
        quick.setContentsMargins(0, 0, 0, 0)
        self.login.head.addWidget(self.quick, 9)
        self.login.head.setStretch(2, 0)
        self.values = {}
        self.connection_pickers = []
        fields = [('host', '主机', ''), ('port', '端口', 22), ('username', '用户', 'root'),
                  ('host_fingerprint', '可信 SHA256 指纹', ''), ('known_hosts', 'known_hosts 文件', ''),
                  ('key_filename', '私钥文件', ''), ('password_env', '密码环境变量', ''), ('timeout', '连接超时（秒）', 10),
                  ('passphrase_env', '私钥口令环境变量', '')]
        for index, (key, label, default) in enumerate(fields):
            widget = QSpinBox() if key in ('port', 'timeout') else QLineEdit(str(default))
            if isinstance(widget, QSpinBox):
                widget.setRange(1, 65535 if key == 'port' else 30)
                widget.setValue(default)
            self.values[key] = widget
            widget.setAccessibleName(label)
            if key in ('host', 'port', 'username'):
                if key == 'host':
                    widget.setPlaceholderText('目标主机或 IP')
                else:
                    quick.addWidget(QLabel(label))
                if key == 'port':
                    widget.setMaximumWidth(86)
                quick.addWidget(widget, 2 if key == 'host' else 1)
                continue
            row, column = divmod(index - 3, 2)
            grid.addWidget(QLabel(label), row, column * 2)
            if key in ('known_hosts', 'key_filename'):
                box = QHBoxLayout()
                box.addWidget(widget)
                button = QPushButton('选择…')
                self.connection_pickers.append(button)
                def choose(checked=False, widget=widget, label=label):
                    value = QFileDialog.getOpenFileName(self, label)[0]
                    if value:
                        widget.setText(value)
                button.clicked.connect(choose)
                box.addWidget(button)
                grid.addLayout(box, row, column * 2 + 1)
            else:
                grid.addWidget(widget, row, column * 2 + 1)
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        self.password.setPlaceholderText('仅内存，连接时清空')
        self.passphrase = QLineEdit()
        self.passphrase.setEchoMode(QLineEdit.Password)
        grid.addWidget(QLabel('临时密码'), 3, 0)
        grid.addWidget(self.password, 3, 1)
        grid.addWidget(QLabel('私钥口令（不保存）'), 3, 2)
        grid.addWidget(self.passphrase, 3, 3)
        self.connection_details = QWidget()
        self.connection_details.setLayout(grid)
        self.login.body.addWidget(self.connection_details)
        row = self.login.head
        self.allow_agent = QCheckBox('允许本机 SSH Agent（不转发）')
        grid.addWidget(self.allow_agent, 4, 0, 1, 2)
        self.probe_button = QPushButton('读取未验证指纹')
        self.probe_button.clicked.connect(self.probe)
        grid.addWidget(self.probe_button, 4, 2, 1, 2)
        self.connect_button = primary(QPushButton('连接 SSH'), 'link')
        self.connect_button.clicked.connect(self.connect_ssh)
        row.addWidget(self.connect_button)
        self.disconnect_button = QPushButton('断开 / 取消连接')
        self.disconnect_button.clicked.connect(self.disconnect)
        row.addWidget(self.disconnect_button)
        self.detach_button = QPushButton('解除绑定')
        self.detach_button.clicked.connect(lambda: self.owner.shared_connections.detach('ssh'))
        self.detach_button.hide()
        row.addWidget(self.detach_button)
        self.details_button = QPushButton('连接设置')
        self.details_button.setCheckable(True)
        self.connection_details.hide()
        self.details_button.toggled.connect(self.connection_details.setVisible)
        row.addWidget(self.details_button)
        self.status = QLabel('')
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        self.login.body.addWidget(self.status)
        self.login.body.addWidget(self.note)
        self.tabs = ToolPageTabs()
        self.terminal = TerminalPanel(self)
        self.command = CommandPanel(self)
        self.files = FilesPanel(self)
        self.files.deploy_button = self.files.button('生成部署任务', self.files.deployment_task)
        self.logs = LogsPanel(self)
        self.diagnostics = SystemPanel(self)
        for title, panel in [('SSH 终端', self.terminal), ('远程命令', self.command), ('SFTP 文件', self.files),
                             ('远程日志', self.logs), ('系统诊断', self.diagnostics)]:
            self.tabs.addTab(panel, title)
        layout.addWidget(self.tabs, 1)
        self.summary = Section('连接与目标', 'network', 'accent')
        self.host_summary = Badge('待填写主机')
        self.trust_summary = Badge('待核对主机')
        self.auth_summary = Badge('待选择凭据')
        self.summary.body.addLayout(panel_row(self.host_summary, self.trust_summary, self.auth_summary, None))
        self.summary_note = hint('')
        self.summary.body.addWidget(self.summary_note)
        shortcuts = QHBoxLayout()
        for title, route in (('SSH 终端', 'linux_terminal'), ('文件传输', 'linux_files'),
                             ('部署与执行', 'linux_command'), ('系统诊断', 'linux_diagnostics')):
            button = QPushButton(title)
            button.clicked.connect(lambda checked=False, key=route: self.owner.toolbox.open_tool(key))
            shortcuts.addWidget(button)
        self.summary.body.addLayout(shortcuts)
        self.summary.body.addStretch()
        self.summary.hide()
        layout.addWidget(self.summary, 1)
        for field in self.values.values():
            field.textChanged.connect(self._summarize)
        self.allow_agent.toggled.connect(self._summarize)
        self.password.textChanged.connect(self._summarize)
        self.activity_changed.connect(self.controls)
        self.close_finished.connect(self.on_closed)
        self._defaults = self.settings()
        self.controls()

    @property
    def active(self):
        return self._busy or self._closing or self.session is not None or any(
            panel.active for panel in (self.terminal, self.command, self.files, self.logs, self.diagnostics)) or self.logs.following

    @property
    def shared_busy(self):
        if self.session is not None and self.shared_link is None:
            return True
        terminal = self.terminal
        pending = terminal.active and terminal._operation not in ('terminal_read', 'terminal_resize')
        return self._busy or self._closing or pending or terminal.close_pending or bool(terminal.outgoing) or any(
            panel.active for panel in (self.command, self.files, self.logs, self.diagnostics))

    def _clear_results(self):
        self.terminal.disconnected()
        self.terminal.widget.reset()
        self.files.tree.clear()
        for panel in (self.command, self.files, self.logs, self.diagnostics):
            panel.reset()

    def attach_shared(self, link):
        if link is self.shared_link and link is not None:
            self.refresh_shared()
            return
        if self._closed or self.session is not None or self.shared_busy or self.logs.following:
            raise ValueError('请先结束 Linux 工作台的连接和操作')
        if link.kind != 'ssh' or not link.status()['connected']:
            raise ValueError('请选择已连接的 SSH 会话')
        self._local_settings = self.settings()
        self._local_timeout = self.command.timeout.value()
        self._details_visible = self.details_button.isChecked()
        self.session = _SharedSSH(link)
        self.shared_link = link
        self.password.clear()
        self.passphrase.clear()
        self.details_button.setChecked(False)
        self._clear_results()
        self._restore_fields(self._defaults)
        self.command.timeout.setValue(30)
        self.terminal.status.setText('点击打开独立终端。不会读取或关闭 CLI 正在使用的终端。')
        self.refresh_shared()

    def refresh_shared(self):
        link = self.shared_link
        if link is None:
            return
        state = link.status()
        identity = f"{state['username']}@{state['host']}:{state['port']}　{state.get('fingerprint', '')}"
        if state['connected']:
            detail = '本地相对路径以会话目录为准：' + (getattr(link, 'base_dir', '') or '由 CLI 会话解析')
        else:
            self.logs.stop_follow()
            self.terminal.disconnected()
            detail = '已失联，未自动重试或切换连接。' + (state.get('lost_reason') or '')
        self.status.setText(f'共享 SSH · {identity}\n归属 CLI 会话 {link.session_id} · 连接 {link.connection_id}\n{detail}')
        self.controls()

    def detach_shared(self):
        if self.shared_link is None:
            return
        if self.shared_busy:
            raise ValueError('请等待当前 SSH 操作结束')
        self.logs.stop_follow()
        self._clear_results()
        self.shared_link = self.session = None
        self._restore_fields(self._local_settings)
        self.command.timeout.setValue(self._local_timeout)
        self._local_settings = None
        self.details_button.setChecked(self._details_visible)
        self.terminal.status.setText('连接 SSH 后明确打开交互终端')
        self.status.setText('已解除本窗口 SSH 绑定')
        self.controls()

    def controls(self):
        if not hasattr(self, 'disconnect_button'):
            return
        connected = self.session is not None and self.session.status()['connected']
        locked = self.session is not None or self._busy or self._closing
        for widget in self.values.values():
            widget.setEnabled(not locked)
        for widget in self.connection_pickers:
            widget.setEnabled(not locked)
        self.allow_agent.setEnabled(not locked)
        self.password.setEnabled(not locked)
        self.passphrase.setEnabled(not locked)
        self.connect_button.setEnabled(not locked)
        self.probe_button.setEnabled(not locked)
        shared = self.shared_link is not None
        self.details_button.setEnabled(not shared)
        self.detach_button.setVisible(shared)
        self.detach_button.setEnabled(shared and not self.shared_busy)
        self.quick.setVisible(not shared)
        self.status.setVisible(bool(self.status.text()))
        if connected:
            self.link_status.show_value('共享' if shared else '已连接', 'ok')
        elif self._closing:
            self.link_status.show_value('断开中', 'warn')
        elif self._busy:
            self.link_status.show_value('处理中', 'accent')
        else:
            self.link_status.show_value('已失联' if shared else '未连接', 'error' if shared else 'muted')
        self.note.setText('本窗口拥有独立终端。解除绑定会保留 CLI 连接，断开共享连接会关闭所有终端。'
                          if shared else '在连接设置中核对主机指纹、填写凭据。连接仅认证，不自动打开 Shell 或执行命令。')
        for widget in (self.allow_agent, self.probe_button, self.connect_button, self.details_button):
            widget.setVisible(not shared)
        self.disconnect_button.setText('断开共享连接…' if shared else '断开 / 取消连接')
        self.disconnect_button.setEnabled((connected and not self.shared_busy) if shared
                                          else self._scope is not None and not self._closing)
        self.files.deploy_button.setEnabled(not shared)
        for button in (self.command.cancel_button, self.files.cancel_button):
            button.setEnabled(not shared)
            button.setToolTip('共享会话不支持从本窗口取消已提交的操作' if shared else '')
        self.terminal.open_button.setEnabled(not shared or (connected and not self.terminal.active and not self.terminal.shared_open))
        closing = self.terminal.close_pending or (self.terminal.active and self.terminal._operation == 'terminal_close')
        self.terminal.close_button.setEnabled(not shared or (connected and not closing and self.terminal.shared_open))
        self._summarize()

    def base_dir(self):
        from pathlib import Path
        return self.owner._project.path.parent if self.owner._project else Path.cwd()

    def connection(self):
        value = {key: widget.value() if isinstance(widget, QSpinBox) else widget.text().strip()
                 for key, widget in self.values.items()}
        value['allow_agent'] = self.allow_agent.isChecked()
        return value

    def probe(self):
        if self._busy or self._closing or self.session is not None:
            return
        self._action = 'probe'
        self._scope = ToolScope()
        scope = self._scope
        c = self.connection()
        self.start_task(lambda: probe_host(c, scope.cancel, scope.register))

    def connect_ssh(self):
        if self._busy or self._closing or self.session is not None:
            return
        self._action = 'connect'
        self._scope = ToolScope()
        scope = self._scope
        c, base = self.connection(), self.base_dir()
        password, passphrase = self.password.text() or None, self.passphrase.text() or None
        self.password.clear()
        self.passphrase.clear()
        def connect():
            session = SSHSession(c, base, scope.cancel, scope.register, password=password, passphrase=passphrase)
            return dict(resource=session)
        self.start_task(connect)

    def on_result(self, result, error):
        if self._action == 'connect' and not error and self._scope and not self._scope.cancel.is_set():
            self.session = result['resource']
            self.terminal.timer.start(20)
            self.details_button.setChecked(False)
            self.status.setText('已连接：%s@%s:%s　%s' % (self.connection()['username'], self.connection()['host'],
                                  self.connection()['port'], self.session.host_fingerprint))
        else:
            self.details_button.setChecked(True)
            self.status.setText(error or ('未验证指纹：%s　请独立核对后手动填写可信指纹；本次未保存信任。' % result['fingerprint']
                                           if self._action == 'probe' else '连接已取消'))
            self.disconnect(keep_status=True)

    def select_panel(self, name):
        connection = name == 'connection'
        self.tabs.setVisible(not connection)
        self.summary.setVisible(connection)
        self.details_button.setChecked(connection and self.shared_link is None)
        if connection:
            self._summarize()
        else:
            self.tabs.setCurrentWidget(getattr(self, name or 'terminal'))

    def _summarize(self):
        if self.summary.isHidden():
            return
        if self.shared_link is not None:
            self.host_summary.show_value('CLI 共享目标', 'accent')
            self.trust_summary.show_value('沿用会话信任', 'violet')
            self.auth_summary.show_value('沿用会话认证', 'rx')
            self.summary_note.setText('共享连接由本机 CLI 会话持有。要使用其他目标，请先解除绑定。')
            return
        values = self.connection()
        host = values['host']
        self.host_summary.show_value(f"端口 {values['port']} · 超时 {values['timeout']} 秒" if host else '待填写主机',
                                     'accent' if host else 'muted')
        trust = '已填指纹' if values['host_fingerprint'] else '已选 known_hosts' if values['known_hosts'] else ''
        self.trust_summary.show_value(trust or '待核对主机', 'violet' if trust else 'warn')
        auth = [label for label, present in (('私钥', values['key_filename']), ('Agent', values['allow_agent']),
                ('密码变量', values['password_env']), ('临时密码', bool(self.password.text()))) if present]
        self.auth_summary.show_value(' + '.join(auth) or '未填凭据', 'rx' if auth else 'muted')
        self.summary_note.setText('这里显示已填写的选项。读取到的指纹需要独立核对，主机身份和凭据在连接时验证。'
                                  '下方按钮只切换工具，不会打开终端或发送命令。')

    def disconnect(self, keep_status=False):
        if self.shared_link is not None:
            self.owner.shared_connections.request_disconnect('ssh')
            return
        self.password.clear()
        self.passphrase.clear()
        self.logs.stop_follow()
        self.terminal.disconnected()
        for panel in (self.command, self.files, self.logs, self.diagnostics):
            panel._cancel.set()
        scope, self._scope = self._scope, None
        self.session = None
        self.details_button.setChecked(True)
        if not keep_status:
            self.status.setText('SSH 已断开；未自动重连或重放未完成命令')
        if scope is None:
            return
        scope.cancel.set()
        self._closing = True
        self.controls()
        def close():
            try:
                scope.close()
            finally:
                if not self._closed:
                    try:self.close_finished.emit()
                    except RuntimeError:pass
        threading.Thread(target=close, daemon=True).start()

    def on_closed(self):
        self._closing = False
        self.controls()

    def settings(self):
        if self._local_settings is not None:
            return dict(self._local_settings, connection=dict(self._local_settings['connection']))
        return dict(connection=self.connection(), command=self.command.command.toPlainText(),
                    local_file=self.files.local.text(), remote_file=self.files.remote.text(),
                    remote_dir=self.files.remote_dir.text(), local_dir=self.files.destination.text(), log_path=self.logs.path.text(),
                    overwrite=self.files.overwrite.isChecked(), executable=self.files.executable.isChecked(),
                    terminal_encoding=self.terminal.encoding.currentText(), terminal_font_size=self.terminal.font_size.value())

    def restore_settings(self, values):
        if self.active:
            raise ValueError('先断开 Linux 工作台连接/任务再恢复配置')
        defaults = dict(self._defaults, **values)
        c = dict(self._defaults['connection'], **values.get('connection', {}))
        for key, widget in self.values.items():
            widget.setValue(int(c[key])) if isinstance(widget, QSpinBox) else widget.setText(str(c[key]))
        self.allow_agent.setChecked(c.get('allow_agent', False))
        self._restore_fields(defaults)
        self.password.clear()
        self.passphrase.clear()

    def _restore_fields(self, defaults):
        self.command.command.setPlainText(defaults['command'])
        for widget, key in ((self.files.local, 'local_file'), (self.files.remote, 'remote_file'),
                            (self.files.remote_dir, 'remote_dir'), (self.files.destination, 'local_dir'), (self.logs.path, 'log_path')):
            widget.setText(defaults[key])
        self.files.overwrite.setChecked(defaults['overwrite'])
        self.files.executable.setChecked(defaults['executable'])
        self.terminal.encoding.setCurrentText(defaults['terminal_encoding'])
        self.terminal.font_size.setValue(defaults['terminal_font_size'])

    def shutdown(self):
        if self.shared_link is None:
            self.disconnect()
        else:
            self.shared_link = self.session = None
        for panel in (self.terminal, self.command, self.files, self.logs, self.diagnostics):
            panel.shutdown()
        super().shutdown()
