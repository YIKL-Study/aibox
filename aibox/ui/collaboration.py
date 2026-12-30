"""Local CLI activity, explicitly targeted cancellation and opt-in context export."""
from datetime import datetime
import json
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QFileDialog, QGroupBox, QHBoxLayout, QHeaderView,
    QLabel, QMessageBox, QProgressBar, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from aibox.cli.session import list_sessions, request
from aibox.core.collaboration import ACTIVE, device_owners, export_context, history
from aibox.ui.task_page import TaskPage
from aibox.ui.workbench_visuals import set_button_icon
from aibox.ui.table_visuals import DataCellDelegate, TONE_ROLE, STATE_TONES

STATE = dict(running='运行中', passed='完成', cancelled='已取消', failed='失败',
             interrupted='进程已退出', cancelling='取消中')
SOURCE = dict(gui='本机窗口', cli='单次 CLI', session='CLI 会话')


def _cancel(session_id, job_id):
    result = request(session_id, dict(operation='job_cancel', params=dict(job_id=job_id)))
    if not result['ok']:
        raise ValueError(result['error'])
    return '取消请求已送达，等待任务结束'


class CollaborationPanel(QGroupBox):
    def __init__(self, owner):
        super().__init__('AI 协作 · 本机操作记录')
        self.owner = owner
        self.sessions, self.events, self.devices = [], [], []
        self.reader, self.action = TaskPage(self), TaskPage(self)
        for worker in (self.reader, self.action):
            worker.hide()
        self.reader.on_result = self._display
        self.action.on_result = self._feedback
        self.action.activity_changed.connect(self._selection)
        self.retry = QTimer(self, singleShot=True, interval=600)
        self.retry.timeout.connect(self.refresh)
        self._again = False
        layout = QVBoxLayout(self)
        header = QHBoxLayout()
        self.summary = QLabel('尚无活动会话')
        self.summary.setTextFormat(Qt.PlainText)
        self.connections_button = QPushButton('共享连接')
        self.connections_button.clicked.connect(lambda: owner.toolbox.open_tool('connections'))
        self.session_button = QPushButton('会话与设备归属')
        self.session_button.clicked.connect(lambda: self._detail(dict(sessions=self.sessions, devices=self.devices)))
        refresh = QPushButton('刷新')
        refresh.clicked.connect(self.refresh)
        header.addWidget(self.summary, 1)
        header.addWidget(self.connections_button)
        header.addWidget(self.session_button)
        header.addWidget(refresh)
        layout.addLayout(header)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(['时间', '来源 / 进程', '操作', '端口 / 步骤', '结果', '耗时'])
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.setItemDelegate(DataCellDelegate(self.table, badges=(4,)))
        self.table.setShowGrid(False)
        self.table.setFixedHeight(143)
        self.table.verticalHeader().setDefaultSectionSize(28)
        self.table.itemSelectionChanged.connect(self._selection)
        self.table.itemDoubleClicked.connect(lambda _: self._detail(self.selected()))
        layout.addWidget(self.table)
        footer = QHBoxLayout()
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.details = QPushButton('操作详情')
        self.details.clicked.connect(lambda: self._detail(self.selected()))
        self.cancel_button = QPushButton('取消所选任务')
        self.cancel_button.clicked.connect(self.cancel)
        self.logs = QCheckBox('附串口日志')
        self.logs.setToolTip('附最近最多 100 行，已知敏感字段会脱敏。分享前请检查原文。')
        self.export_button = QPushButton('导出本窗口上下文…')
        self.export_button.clicked.connect(self.choose)
        footer.addWidget(self.progress, 1)
        footer.addStretch()
        for widget in (self.details, self.cancel_button, self.logs, self.export_button):
            footer.addWidget(widget)
        layout.addLayout(footer)
        self.feedback = QLabel()
        self.feedback.setTextFormat(Qt.PlainText)
        self.feedback.setWordWrap(True)
        self.feedback.hide()
        layout.addWidget(self.feedback)
        self.summary.setWordWrap(True)
        set_button_icon(self.connections_button, 'network')
        set_button_icon(refresh, 'refresh')
        set_button_icon(self.export_button, 'file')
        self._selection()

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def refresh(self):
        self.retry.stop()
        if self.reader.active:
            self._again = True
        else:
            self.reader.start_task(lambda: (list_sessions(), history(), device_owners()))

    def _display(self, result, error):
        if error:
            self.summary.setText('读取记录失败，点击刷新重试')
            self.summary.setToolTip(error)
            self.sessions, self.events, self.devices = [], [], []
            self.session_button.setEnabled(False)
            self.table.setRowCount(0)
            self._selection()
            return
        selected = self.selected().get('id')
        self.sessions, self.events, self.devices = result
        live = sum(row['state'] in ACTIVE for row in self.events)
        self.summary.setText(f'{len(self.sessions)} 个活动会话    ·    {live} 项运行中    ·    最近 {len(self.events)} 条'
                             if self.events or self.sessions else '暂无本机操作记录')
        self.session_button.setEnabled(bool(self.sessions or self.devices))
        if self.devices:
            owners = '、'.join(f"{d['port']} → {d['pid']}" for d in self.devices[:2])
            self.summary.setText(self.summary.text() + '    ·    ' + owners)
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.events))
        focus = 0
        for index, row in enumerate(self.events):
            if row['id'] == selected:
                focus = index
            source = SOURCE[row['source']] + ' · ' + str(row['pid'])
            target = ' / '.join(filter(None, [row['port'], row['step']])) or '—'
            if row['gui_pid']:
                if row['source'] == 'session' and row['operation'].startswith(('connection_', 'ssh_', 'ble_', 'gdb_')):
                    target = '共享窗口 · ' + str(row['gui_pid'])
                else:
                    target += ' → ' + str(row['gui_pid'])
            for col, value in enumerate((datetime.fromtimestamp(row['started']).strftime('%H:%M:%S'),
                                         source, row['operation'], target, STATE[row['state']],
                                         '%.2f s' % (row['elapsed_ms'] / 1000))):
                item = self.table.item(index, col)
                if item is None:
                    item = QTableWidgetItem()
                    self.table.setItem(index, col, item)
                item.setText(value)
                if col == 4:
                    item.setData(TONE_ROLE, STATE_TONES.get(row['state'], 'muted'))
        if self.events and self.table.currentRow() != focus:
            self.table.selectRow(focus)
        self.table.blockSignals(False)
        self._selection()
        if self._again or live or self.isVisible():
            self.retry.start(50 if self._again else 1000)
        self._again = False

    def selected(self):
        index = self.table.currentRow()
        return self.events[index] if 0 <= index < len(self.events) else {}

    def _selection(self):
        event = self.selected()
        for widget in (self.table, self.progress, self.details, self.cancel_button):
            widget.setVisible(bool(self.events))
        total, count = event.get('total', 0), event.get('completed', 0)
        self.progress.setValue(int(count * 100 / total) if total else 0)
        self.progress.setFormat(f'{count} / {total} 步' if total else '选择任务查看进度')
        local = (event.get('source') == 'gui' and self.owner.automation_page.active and
                 event.get('job_id') == getattr(self.owner.automation_page, 'activity_id', None))
        remote = any(s['session_id'] == event.get('session_id') for s in self.sessions)
        self.cancel_button.setEnabled(bool(not self.action.active and event.get('job_id') and
                                           event.get('state') == 'running' and (local or remote)))
        self.export_button.setEnabled(not self.action.active)

    def _detail(self, value):
        if value:
            box = QMessageBox(self)
            box.setWindowTitle('协作详情')
            box.setTextFormat(Qt.PlainText)
            box.setText(json.dumps(value, ensure_ascii=False, indent=2))
            box.exec()

    def cancel(self):
        event = self.selected()
        if not self.cancel_button.isEnabled():
            return
        if event['source'] == 'gui':
            if event['job_id'] == getattr(self.owner.automation_page, 'activity_id', None):
                self.owner.automation_page.cancel()
        else:
            self.action.start_task(lambda: _cancel(event['session_id'], event['job_id']))

    def choose(self):
        path, _ = QFileDialog.getSaveFileName(self, '保存到新的 JSON 文件', '', 'JSON (*.json)')
        if path:
            self.export(path if Path(path).suffix else path + '.json', self.logs.isChecked())

    def export(self, path, include_logs=False):
        owner = self.owner
        root, project = owner._log_dir, owner._project
        baud = owner.baud_box.currentText()
        device = dict(port=owner.port_box.currentText(), baud=int(baud) if baud.isdecimal() else None,
                      connected=bool(owner._sender),
                      firmware=[Path(w.text()).name for w in (owner.boot_fw_input, owner.flash_input) if w.text()])
        self.action.start_task(lambda: '已保存到 ' + export_context(
            path, root, project=project, device=device, include_logs=include_logs))

    def _feedback(self, result, error):
        self.feedback.setText(error or result)
        self.feedback.show()
        self.refresh()

    def shutdown(self):
        self.retry.stop()
        self.reader.shutdown()
        self.action.shutdown()
