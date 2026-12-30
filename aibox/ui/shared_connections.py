"""Bind each workbench explicitly to an already-open CLI device."""
import threading
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox, QGridLayout, QHBoxLayout, QLabel, QMessageBox, QPushButton,
    QSizePolicy, QVBoxLayout, QWidget,
)

from aibox.cli.session import list_sessions
from aibox.cli.shared import SharedConnection, inspect_connections
from aibox.core.shared_devices import KINDS
from aibox.ui.task_page import TaskPage
from aibox.ui.panels import Badge, Section, primary
from aibox.ui.theme import set_tone

LABEL = dict(ble='蓝牙 BLE', ssh='SSH / SFTP', gdb='GDB 调试')
ROUTE = dict(ble='ble', ssh='linux_terminal', gdb='stm32_gdb')
HINT = dict(ble='读写特征值、订阅通知', ssh='独立终端、文件和命令', gdb='寄存器、断点和执行控制')


def target(kind, state):
    if kind == 'ble':
        text = str(state.get('device', ''))
    else:
        host = str(state.get('host', ''))
        if ':' in host:
            host = '[' + host + ']'
        address = f"{host}:{state.get('port', '')}"
        text = (str(state.get('username', '')) + '@' + address if kind == 'ssh'
                else address + '  ·  ' + Path(state.get('elf') or '').name)
    # Keep control characters and markup out of the disconnect confirmation.
    return ''.join(c if c.isprintable() and c not in '<>' else f'\\u{ord(c):04x}' for c in text)


def device_details(kind, state):
    lines = [target(kind, state), f"连接 {state['connection_id']}"]
    if kind == 'ssh' and state.get('fingerprint'):
        lines.append('指纹 ' + state['fingerprint'])
    if kind == 'gdb' and state.get('elf'):
        lines.append('ELF ' + state['elf'])
        if state.get('elf_sha256'):
            lines.append('SHA-256 ' + state['elf_sha256'])
    return '\n'.join(lines)


def plain(text=''):
    label = QLabel(text)
    label.setTextFormat(Qt.PlainText)
    label.setTextInteractionFlags(Qt.TextSelectableByMouse)
    label.setWordWrap(True)
    label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    return label


def brief(label, text, width=350, detail=''):
    label.setText(label.fontMetrics().elidedText(text, Qt.ElideMiddle, width))
    label.setToolTip(detail or text)


def discard(link):
    # The CLI also checks the owning PID in case the GUI exits before this finishes.
    def release():
        try:
            link.close()
        except Exception:
            pass
    threading.Thread(target=release, daemon=True).start()


class SharedConnectionsPage(QWidget):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.panels = dict(ble=owner.ble_page, ssh=owner.linux_page, gdb=owner.stm32_page.gdb)
        self.links = {}
        self._reported_lost = set()
        self._clients = {}
        self._states = {}
        self._closing = False
        self._claim = None
        self._claim_lock = threading.Lock()
        self._pending = None
        self.reader = self._worker(self._loaded)
        self.action = self._worker(self._finished)
        self.polls = {k: self._worker(lambda value, error, k=k: self._polled(k, value, error)) for k in KINDS}

        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        self.session_count = Badge('待刷新')
        box = Section('本机 CLI 会话', 'terminal', 'accent', self.session_count)
        head = box.body
        selector = QHBoxLayout()
        self.sessions = QComboBox()
        self.sessions.setMinimumContentsLength(20)
        self.sessions.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.sessions.addItem('选择一个正在运行的会话…', None)
        self.sessions.currentIndexChanged.connect(self.refresh)
        self.reload_button = primary(QPushButton('刷新会话'), 'refresh')
        self.reload_button.clicked.connect(self.refresh)
        selector.addWidget(self.sessions, 1)
        selector.addWidget(self.reload_button)
        head.addLayout(selector)
        self.details = plain()
        head.addWidget(self.details)
        layout.addWidget(box)

        self.targets, self.bound = {}, {}
        self.bind_buttons, self.open_buttons, self.detach_buttons = {}, {}, {}
        self.bound_count = Badge('已绑定 0')
        group = Section('共享设备', 'link', 'rx', self.bound_count)
        grid = QGridLayout()
        group.body.addLayout(grid)
        grid.setVerticalSpacing(14)
        grid.setHorizontalSpacing(13)
        for col, heading in enumerate(('类型', '所选会话中的设备', '', '本窗口正在使用', '', '')):
            if heading:
                grid.addWidget(QLabel(heading), 0, col)
        grid.setColumnStretch(1, 5)
        grid.setColumnStretch(3, 5)
        for row, kind in enumerate(KINDS, 1):
            name = Badge(LABEL[kind], dict(ble='accent', ssh='rx', gdb='violet')[kind])
            name.setToolTip(HINT[kind])
            grid.addWidget(name, row, 0)
            self.targets[kind] = plain()
            grid.addWidget(self.targets[kind], row, 1)
            self.bound[kind] = plain()
            grid.addWidget(self.bound[kind], row, 3)
            bind = self.bind_buttons[kind] = QPushButton('绑定')
            bind.setToolTip('复用所选会话中的现有连接')
            bind.clicked.connect(lambda checked=False, k=kind: self.bind(k))
            open_tool = self.open_buttons[kind] = QPushButton('打开')
            open_tool.setToolTip(HINT[kind])
            open_tool.clicked.connect(lambda checked=False, k=kind: owner.toolbox.open_tool(ROUTE[k]))
            detach = self.detach_buttons[kind] = QPushButton('解除绑定')
            detach.setToolTip('只解除本窗口的绑定，设备仍由 CLI 持有')
            detach.clicked.connect(lambda checked=False, k=kind: self.detach(k))
            for col, button in ((2, bind), (4, open_tool), (5, detach)):
                grid.addWidget(button, row, col)
            grid.setRowMinimumHeight(row, 58)
        layout.addWidget(group)
        self.feedback = plain()
        layout.addWidget(self.feedback)
        note = plain('切换会话只改变左侧设备列表。更换目标前，请先解除对应绑定。'
                     '关闭窗口会保留后台连接。需要让所有使用者断开时，请到对应工具页选择断开。')
        set_tone(note, 'muted')
        layout.addWidget(note)
        layout.addStretch()
        self.action.activity_changed.connect(self._render)
        self.reader.activity_changed.connect(self._render)
        self.timer = QTimer(self, interval=2000)
        self.timer.timeout.connect(self.check_links)
        self._render()

    def _worker(self, on_result):
        worker = TaskPage(self)
        worker.hide()
        worker.on_result = on_result
        return worker

    def reset(self):
        if self.links or self.action.active:
            return
        self.sessions.blockSignals(True)
        self.sessions.setCurrentIndex(0)
        self.sessions.blockSignals(False)
        self._states.clear()
        self.feedback.clear()
        self._render()

    def refresh(self):
        if self.reader.active or self._closing:
            return
        selected = self.sessions.currentData()
        self._states = {}
        def load():
            sessions = list_sessions()
            states, error = {}, ''
            if selected:
                if not any(item['session_id'] == selected for item in sessions):
                    error = '所选会话已结束，请重新选择。'
                else:
                    try:
                        states = inspect_connections(selected)
                    except Exception as exc:
                        error = str(exc)
            return selected, sessions, states, error
        self.reader.start_task(load)

    def _loaded(self, value, error):
        if self._closing:
            return
        if error:
            self.feedback.setText('读取会话失败。' + error)
            return
        selected, items, states, problem = value
        if selected != self.sessions.currentData():
            self.refresh()
            return
        self.sessions.blockSignals(True)
        self.sessions.clear()
        self.sessions.addItem('请选择本机 CLI 会话' if items else '未发现本机 CLI 会话', None)
        self._clients = {}
        for item in items:
            key = item['session_id']
            self._clients[key] = item
            project = Path(item.get('project') or item.get('log_dir') or '').name
            self.sessions.addItem(f"{key[:12]}    ·    PID {item['pid']}    ·    v{item['version']}    ·    {project}", key)
        self.sessions.setCurrentIndex(max(0, self.sessions.findData(selected)) if selected else 0)
        self.sessions.blockSignals(False)
        self._states = states
        self.session_count.show_value(f'{len(items)} 个会话', 'accent' if items else 'muted')
        if problem:
            self.feedback.setText(problem)
        elif selected:
            self.feedback.clear()
        self._render()

    def _render(self):
        if self._closing:
            return
        key = self.sessions.currentData()
        item = self._clients.get(key)
        busy = self.reader.active or self.action.active
        self.sessions.setEnabled(not busy)
        self.reload_button.setEnabled(not busy)
        self.bound_count.show_value(f'已绑定 {len(self.links)}', 'rx' if self.links else 'muted')
        if self.reader.active:
            self.details.setText('正在读取会话…')
        elif item:
            location = item.get('project') or item['log_dir']
            brief(self.details, f"{key}    ·    {location}", 700)
        else:
            self.details.setText('在终端运行 aibox-cli session start，连接设备后刷新列表。打开本页不会启动会话或连接设备。'
                                 if not self._clients else '请选择会话并核对目标。绑定只在本窗口有效。')
        for kind, panel in self.panels.items():
            link = self.links.get(kind)
            state = self._states.get(kind, {})
            available = bool(state.get('connected') and state.get('connection_id'))
            set_tone(self.targets[kind], 'ok' if available else 'warn' if state.get('connecting') else 'muted')
            if available:
                label = target(kind, state)
                count = state.get('views', 0)
                self.targets[kind].setText((label if len(label) <= 36 else label[:18] + '…' + label[-16:])
                                           + f'\n已连接  ·  {count} 个窗口')
                self.targets[kind].setToolTip(device_details(kind, state))
            else:
                text = '正在连接…' if state.get('connecting') else '未连接' if state else '—'
                self.targets[kind].setText(text)
                self.targets[kind].setToolTip('')
            if link:
                status = link.status()
                name = target(kind, status)
                detail = '共享' if status['connected'] else '失联'
                set_tone(self.bound[kind], 'rx' if status['connected'] else 'error')
                self.bound[kind].setText((name if len(name) <= 36 else name[:18] + '…' + name[-16:])
                                         + '\n' + detail + '  ·  ' + link.session_id[:12])
                self.bound[kind].setToolTip(device_details(kind, status)
                                            + f"\n会话 {link.session_id}\n{status.get('lost_reason', '')}".rstrip())
            else:
                set_tone(self.bound[kind], 'accent' if panel.shared_busy else 'muted')
                self.bound[kind].setText('本窗口独立连接中' if panel.shared_busy else '未绑定 · 独立模式')
                self.bound[kind].setToolTip('请先结束独立连接或当前操作' if panel.shared_busy else '')
            self.bind_buttons[kind].setEnabled(available and not busy and not link and not panel.shared_busy)
            self.detach_buttons[kind].setEnabled(bool(link and not self.action.active and not panel.shared_busy))
            self.open_buttons[kind].setEnabled(bool(link and not self.action.active))

    def _blocked(self, kind):
        return (self.owner._workspace_switching or self.owner._workbench_task_active()
                or (kind == 'gdb' and (self.owner._flash_busy or self.owner.stm32_page.build.active)))

    def bind(self, kind):
        if self._closing or self.action.active or self.reader.active or kind in self.links:
            return
        info = self._clients.get(self.sessions.currentData())
        state = self._states.get(kind, {})
        if not info or not state.get('connected') or not state.get('connection_id') or self.panels[kind].shared_busy:
            self.feedback.setText('请核对所选连接，先结束独立连接或等待操作完成。')
            return
        if self._blocked(kind):
            self.feedback.setText('请等待工程切换或当前任务结束。')
            return
        connection_id = state['connection_id']
        self._pending = 'attach', kind, None
        self.feedback.setText('正在核对设备归属…')
        def work():
            link = SharedConnection.attach(info, kind, connection_id)
            with self._claim_lock:
                closed = self._closing
                if not closed:
                    self._claim = link
            if closed:
                link.close()
            return link
        self.action.start_task(work)

    def _finished(self, result, error):
        action, kind, link = self._pending
        self._pending = None
        panel = self.panels[kind]
        if action == 'disconnect':
            panel.setEnabled(True)
        if action == 'attach':
            with self._claim_lock:
                self._claim = None
            if not error:
                try:
                    if self._blocked(kind):
                        raise ValueError('工作区状态已变化，请重新核对')
                    panel.attach_shared(result)
                except Exception as exc:
                    discard(result)
                    error = str(exc)
                else:
                    self.links[kind] = result
                    self.timer.start()
                    self._states[kind] = result.status()
                    self.feedback.setText(f'{LABEL[kind]} 已绑定。点击“打开”使用该连接。')
        elif action == 'disconnect' and not error and self.links.get(kind) is link:
            if self._selected(link):
                self._states.pop(kind, None)
            if not panel.shared_busy:
                panel.detach_shared()
                self.links.pop(kind, None)
                self._reported_lost.discard(kind)
            else:
                panel.refresh_shared()
            self.feedback.setText(f'已断开共享 {LABEL[kind]}，CLI 会话仍在运行。')
        elif action == 'detach' and not error:
            self.feedback.setText(f'已解除 {LABEL[kind]} 绑定，未请求断开设备。')
        if error:
            self.feedback.setText(error)
            if link:
                panel.refresh_shared()
        if not self.links:
            self.timer.stop()
        self.owner.toolbox.refresh_status()
        self._render()

    def detach(self, kind):
        link = self.links.get(kind)
        if self._closing or not link or self.action.active:
            return
        panel = self.panels[kind]
        if panel.shared_busy:
            self.feedback.setText('请先等待当前操作完成。')
            return
        panel.detach_shared()
        self.links.pop(kind)
        self._reported_lost.discard(kind)
        state = self._states.get(kind)
        if self._selected(link):
            state['views'] = max(0, state.get('views', 0) - 1)
        self._pending = 'detach', kind, link
        self.feedback.setText('正在释放本窗口资源…')
        self.action.start_task(link.close)

    def request_disconnect(self, kind):
        link = self.links.get(kind)
        panel = self.panels[kind]
        if self._closing or not link or self.action.active or panel.shared_busy or not link.status()['connected']:
            return
        device = target(kind, link.status())
        answer = QMessageBox.question(self, '断开共享设备',
            f'确认断开 {LABEL[kind]} 设备 {device}？\n所属会话 {link.session_id}\n'
            '该连接的所有使用者都会断开。仅离开本窗口请点“解除绑定”。',
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if (answer != QMessageBox.Yes or self._closing or self.links.get(kind) is not link
                or self.action.active or panel.shared_busy or not link.status()['connected']):
            return
        panel.setEnabled(False)
        self._pending = 'disconnect', kind, link
        self.feedback.setText('正在请求断开共享设备…')
        self.action.start_task(link.disconnect)

    def _selected(self, link):
        state = self._states.get(link.kind, {})
        return (link.session_id == self.sessions.currentData()
                and state.get('connection_id') == link.connection_id)

    def _sync_link(self, link, error=''):
        kind = link.kind
        state = link.status()
        if not state['connected']:
            if kind in self._reported_lost:
                return
            self._reported_lost.add(kind)
            self.feedback.setText(f"{LABEL[kind]} 失联。{error or state.get('lost_reason', '')}")
        # A user might already be inspecting another session or a replacement.
        if self._selected(link):
            self._states[kind] = state
        self.panels[kind].refresh_shared()
        self.owner.toolbox.refresh_status()

    def check_links(self):
        if self._closing:
            return
        for kind, link in list(self.links.items()):
            if self._pending == ('disconnect', kind, link):
                continue
            poll = self.polls[kind]
            if not link.status()['connected']:
                self._sync_link(link)
            elif not poll.active:
                poll.link = link
                poll.start_task(link.refresh)
        self._render()

    def _polled(self, kind, state, error):
        poll = self.polls[kind]
        link, poll.link = poll.link, None
        if self._closing or self.links.get(kind) is not link or self._pending == ('disconnect', kind, link):
            return
        self._sync_link(link, error)
        self._render()

    def shutdown(self):
        with self._claim_lock:
            if self._closing:
                return
            self._closing = True
            links = list(self.links.values())
            if self._claim:
                links.append(self._claim)
                self._claim = None
        self.timer.stop()
        self.reader.shutdown()
        self.action.shutdown()
        for poll in self.polls.values():
            poll.shutdown()
        self.links.clear()
        for link in links:
            discard(link)
