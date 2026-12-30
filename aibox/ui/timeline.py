import json
from pathlib import Path
from PySide6.QtCore import QSignalBlocker, QTimer
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QHeaderView,
    QLineEdit, QPlainTextEdit, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout)
from aibox.ui.panels import Badge, OutputPanel, Section, hint, primary, split
from aibox.ui.table_visuals import DataCellDelegate, TONE_ROLE
from aibox.ui.theme import set_tone
from aibox.ui.task_page import TaskPage
from aibox.core.timeline import query_timeline
from aibox.core.resources import write_outputs


_EVENTS = {
    'START': ('开始', 'accent'), 'STEP_START': ('步骤', 'accent'),
    'PASSED': ('通过', 'ok'), 'FAILED': ('失败', 'error'),
    'CANCELLED': ('取消', 'warn'), 'ERROR': ('错误', 'error'),
    'MARK': ('标记', 'violet'), 'SESSION': ('会话', 'accent'),
    'RX': ('RX', 'rx'), 'TX': ('TX', 'tx'),
}


def _event_label(value):
    token = value.upper()
    if token.endswith(('_RX', '_TX')):
        token = token[-2:]
    return _EVENTS.get(token, (value, 'muted'))


def _event_key(event):
    return event.get('session_id'), event.get('seq'), event.get('ts')


def _summary(event):
    data = event.get('data')
    if isinstance(data, dict):
        if event.get('source') == 'task' and data.get('type'):
            fields = [str(data['type'])]
            if isinstance(data.get('elapsed_ms'), (float, int)):
                fields.append(f"{data['elapsed_ms']:.1f} ms")
            if data.get('error'):
                fields.append(str(data['error']))
            elif isinstance(data.get('result'), dict) and data['result'].get('text'):
                fields.append(str(data['result']['text']))
            data = ' · '.join(fields)
        elif isinstance(data.get('report'), str):
            data = '报告 · ' + Path(data['report']).name
        else:
            for key in ('text', 'message', 'name', 'status', 'preview', 'hex'):
                if data.get(key):
                    data = data[key]
                    break
            if isinstance(data, dict):
                data = json.dumps(data, ensure_ascii=False)
    step = event.get('step_id')
    prefix = f'{step} · ' if step else ''
    return prefix + ' '.join(str(data if data is not None else '')[:240].splitlines())


class TimelinePage(TaskPage):
    def __init__(self,owner):
        super().__init__();self.owner=owner;self.events=[];layout=QVBoxLayout(self);row=QHBoxLayout()
        self.source=QComboBox();self.source.addItems(['全部','serial','modbus','esp','http','mqtt','ble','lora','can','protocol','codec','scpi','rtt','itm','production','flash','device','task','mark','workspace'])
        self.search=QLineEdit();self.search.setPlaceholderText('搜索内容');self.task_id=QLineEdit();self.task_id.setPlaceholderText('可选任务 ID')
        self.auto=QCheckBox('每秒刷新');refresh=QPushButton('刷新');refresh.clicked.connect(self.refresh);export=QPushButton('导出当前结果…');export.clicked.connect(self.export)
        for field in (self.source,self.search,self.task_id,self.auto,refresh,export):row.addWidget(field)
        primary(refresh, 'refresh')
        self.search.returnPressed.connect(self.refresh)
        self.task_id.returnPressed.connect(self.refresh)
        layout.addLayout(row)
        self.count = Badge('0 条')
        self.health = hint('按来源、内容或任务 ID 筛选，最多显示最近 500 条事件。')
        events = Section('事件', 'clock', 'violet', self.count)
        self.tree = QTreeWidget()
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setHeaderLabels(['时间', '来源', '事件', '摘要'])
        for i, width in enumerate((110, 80, 78)):
            self.tree.setColumnWidth(i, width)
        self.tree.header().setSectionResizeMode(3, QHeaderView.Stretch)
        self.tree.setItemDelegate(DataCellDelegate(self.tree, mono=(0,), badges=(2,),
            columns={0:'muted', 1:'accent'}))
        self.tree.currentItemChanged.connect(self._inspect)
        events.body.addWidget(self.tree, 1)
        self.output = QPlainTextEdit()
        details = OutputPanel('事件详情', self.output, '刷新后选择一条事件，查看时间戳、任务 ID 与原始内容。')
        layout.addWidget(split(events, details, (3, 2)), 1)
        layout.addWidget(self.health)
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self.refresh)
        self.auto.toggled.connect(self._sync_refresh)

    def _sync_refresh(self):
        if self.auto.isChecked() and self.isVisible() and not self._closed:
            self._timer.start()
        else:
            self._timer.stop()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_refresh()

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def refresh(self):
        if self.active:return
        directory=self.owner._log_dir;source=None if self.source.currentText()=='全部' else self.source.currentText();grep=self.search.text() or None;task=self.task_id.text() or None
        self.start_task(lambda:query_timeline(directory,source,grep,task,500,self._cancel))

    def _inspect(self, *args):
        index = self.tree.indexOfTopLevelItem(self.tree.currentItem())
        if 0 <= index < len(self.events):
            self.output.setPlainText(json.dumps(self.events[index], ensure_ascii=False, indent=2))

    def on_result(self, result, error):
        if error:
            self.health.setText(error)
            set_tone(self.health, 'error')
            return
        recorder = self.owner._timeline
        dropped = getattr(recorder, 'dropped', 0)
        issue = getattr(recorder, 'error', None)
        self.health.setText(f"时间线丢弃 {dropped} 条 · 写盘 {issue or '正常'} · 最多显示最近 500 条，导出包含本次所有匹配项")
        set_tone(self.health, 'error' if issue else 'warn' if dropped else 'muted')
        if result == self.events:
            return
        selected = self.tree.indexOfTopLevelItem(self.tree.currentItem())
        key = _event_key(self.events[selected]) if 0 <= selected < len(self.events) else None
        follow = selected == len(self.events) - 1
        self.events = result
        self.count.show_value(f'{len(result)} 条', 'accent' if result else 'muted')
        with QSignalBlocker(self.tree):
            self.tree.clear()
            index = len(result) - 1
            for i, event in enumerate(result):
                ts = str(event.get('ts', ''))
                direction = str(event.get('direction') or '—')
                title, tone = _event_label(direction)
                item = QTreeWidgetItem(self.tree, [ts[11:23] or ts, str(event.get('source', '')),
                                                   title, _summary(event)])
                item.setData(2, TONE_ROLE, tone)
                item.setToolTip(2, direction)
                item.setToolTip(0, ts)
                if not follow and _event_key(event) == key:
                    index = i
        if result:
            self.tree.setCurrentItem(self.tree.topLevelItem(index))
        else:
            self.output.clear()

    def export(self):
        path,_=QFileDialog.getSaveFileName(self,'导出为新 JSON 文件','','JSON (*.json)')
        if path:
            try:write_outputs({path:json.dumps(self.events,ensure_ascii=False,indent=2).encode()})
            except (ValueError,OSError) as exc:self.output.appendPlainText(str(exc))

    def reset(self):
        self.events = []
        self.tree.clear()
        self.output.clear()
        self.count.show_value('0 条', 'muted')
        self.health.clear()
        self.auto.setChecked(False)
    def shutdown(self):self._timer.stop();super().shutdown()
