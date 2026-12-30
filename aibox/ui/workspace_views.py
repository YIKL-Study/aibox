"""Small workspace views using existing serial state and saved local reports."""
import os
from collections import deque
from pathlib import Path
from PySide6.QtCore import QTimer, QUrl, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QTabWidget,
    QStyle, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
from aibox.ui.task_page import TaskPage
from aibox.ui.panels import Badge, Section, highlight, hint, primary, row, split
from aibox.ui.data_highlight import DirectionTotals
from aibox.ui.theme import set_tone
from aibox.ui.presentation import network_status
from aibox.ui.table_visuals import DataCellDelegate, TONE_ROLE


class SerialForwardPage(QWidget):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        layout = QVBoxLayout(self)
        self.serial_status = Badge('未连接')
        serial = Section('本机串口', 'serial', 'accent', self.serial_status)
        self.connection = hint('')
        self.toggle = primary(QPushButton('打开串口'), 'link')
        self.toggle.clicked.connect(owner.handle_open)
        settings = QPushButton('串口连接设置')
        settings.clicked.connect(self.configure)
        serial.body.addLayout(row(self.connection, None, settings, self.toggle))
        serial.body.addWidget(hint('串口收发、终端、曲线和透传共用同一条连接。切换页面时保持接收和记录。'))
        layout.addWidget(serial)
        self.forward_status = Badge('未启动')
        owner.forward_group.head.addWidget(self.forward_status)
        layout.addWidget(owner.forward_group)
        owner.forward_group.body.addWidget(hint(
            '透传双向转发原始字节，保留原有行尾。让虚拟机连接本机时，请选择 TCP 服务器并指定本机监听地址。'))
        self.counts = DirectionTotals()
        self.counts.setProperty('telemetry', True)
        activity = Section('串口累计字节', 'activity', 'rx', self.counts)
        self.state = hint('转发未启动')
        activity.body.addWidget(self.state)
        activity.body.addWidget(hint('统计与串口页同步，包含所有串口收发。清空串口显示时归零。'))
        layout.addWidget(activity)
        layout.addStretch()
        self.timer = QTimer(self, interval=1000)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.refresh()

    def configure(self):
        self.owner.toolbox.open_tool('serial')
        self.owner.serial_advanced_button.setChecked(True)

    def refresh(self):
        owner=self.owner
        recovery = getattr(owner, 'reconnect', None)
        port = owner._connected_port or owner._closing_port or owner.port_box.currentText()
        baud = owner._connected_baud or owner._closing_baud or owner.baud_box.currentText()
        self.connection.setText(f"{port or '未选择端口'}  ·  {baud} baud")
        if recovery and recovery.active:
            self.serial_status.show_value('等待释放' if recovery.locked else '等待重连', 'warn')
            self.toggle.setText('取消重连')
        else:
            self.serial_status.show_value('已连接' if owner._sender else '未连接', 'ok' if owner._sender else 'muted')
            self.toggle.setText('关闭串口' if owner._sender else '打开串口')
        self.toggle.setEnabled(owner.open_btn.isEnabled())
        forward=owner._fwd
        if forward:
            text, tone = network_status(forward)
            self.state.setText(text)
            self.forward_status.show_value('对端已断开' if tone == 'error' else '转发中', tone)
        else:
            self.state.setText('转发未启动')
            self.forward_status.show_value('未启动', 'muted')
            tone = 'muted'
        set_tone(self.state, tone)
        self.counts.setText(owner.stats_label.text())

    def shutdown(self):self.timer.stop()


def report_files(directory, extra=(), cancel=None):
    """Bounded scan in report namespaces; never follow symlink directories."""
    root=Path(directory);pending=deque((root/name,0) for name in ('reports','jobs','production'))
    files={};visited=0;truncated=False
    def add(path):
        if path.suffix.lower() not in ('.json','.html') or path.is_symlink():return
        stat=path.stat();files[str(path.resolve())]=dict(path=str(path.resolve()),size=stat.st_size,mtime=stat.st_mtime)
    for path in extra:
        try:add(Path(path))
        except OSError:pass
    while pending and visited<3000:
        if cancel is not None and cancel.is_set():raise ValueError('报告扫描已取消')
        parent,depth=pending.popleft()
        if parent.is_symlink():continue
        try:
            with os.scandir(parent) as entries:
                for entry in entries:
                    visited+=1
                    if visited>=3000:truncated=True;break
                    if entry.is_dir(follow_symlinks=False):
                        if depth<5:pending.append((Path(entry.path),depth+1))
                        else:truncated=True
                    elif entry.is_file(follow_symlinks=False):
                        try:add(Path(entry.path))
                        except OSError:pass
        except (OSError,ValueError):continue
    values=sorted(files.values(),key=lambda item:item['mtime'],reverse=True)
    return dict(files=values[:100],truncated=truncated or bool(pending) or len(values)>100)


class ReportsPage(TaskPage):
    def __init__(self, owner):
        super().__init__();self.owner=owner;self._operation='scan'
        body = QVBoxLayout(self)
        self.file_count = Badge('0 份')
        files = Section('本地报告', 'folder', 'accent', self.file_count)
        layout = files.body
        self.directory = QLabel()
        self.directory.setWordWrap(True)
        self.directory.setTextFormat(Qt.PlainText)
        self.directory.setTextInteractionFlags(Qt.TextSelectableByMouse)
        row = QHBoxLayout()
        for title, action in (('刷新报告',self.refresh),('打开所在目录',self.open_directory)):
            button = QPushButton(title)
            button.clicked.connect(action)
            row.addWidget(button)
        layout.addLayout(row)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(['报告文件','字节','时间'])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.tree.header().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.tree.setTextElideMode(Qt.ElideMiddle)
        self.tree.setItemDelegate(DataCellDelegate(self.tree, columns={1:'violet', 2:'muted'}))
        self.tree.itemActivated.connect(self.preview)
        layout.addWidget(self.tree, 1)
        layout.addWidget(self.directory)
        self.baseline, self.current = QLineEdit(), QLineEdit()
        self.comparison = None
        self._showing_comparison = False
        for title, field in (('基线', self.baseline), ('本次', self.current)):
            row = QHBoxLayout()
            button = QPushButton('选为' + title)
            button.clicked.connect(lambda checked=False, field=field: self._pick(field))
            field.setPlaceholderText(title + '报告 JSON')
            field.setClearButtonEnabled(True)
            browse = field.addAction(self.style().standardIcon(QStyle.SP_DirOpenIcon), QLineEdit.TrailingPosition)
            browse.setToolTip('浏览外部' + title + '报告')
            browse.triggered.connect(lambda checked=False, field=field: self._browse(field))
            field.textChanged.connect(self._invalidate)
            row.addWidget(button)
            row.addWidget(field, 1)
            layout.addLayout(row)
        row = QHBoxLayout()
        self.compare_button = primary(QPushButton('对比报告'), 'activity')
        self.compare_button.clicked.connect(self.compare)
        self.save_button = QPushButton('导出对比…')
        self.save_button.setEnabled(False)
        self.save_button.clicked.connect(self.save_comparison)
        row.addWidget(self.compare_button)
        row.addWidget(self.save_button)
        layout.addLayout(row)
        self.views = QTabWidget()
        self.output=QPlainTextEdit();self.output.setReadOnly(True);self.output.setMaximumBlockCount(3000)
        highlight(self.output, '双击左侧报告预览原文，或选择两份任务 JSON 进行对比。')
        self.views.addTab(self.output, '报告预览')
        self.differences = QTreeWidget()
        self.differences.setHeaderLabels(['步骤', '变化', '基线', '本次', '耗时差 (ms)', '测量值变化'])
        self.differences.setAlternatingRowColors(True)
        self.views.addTab(self.differences, '回归对比')
        self.differences.setRootIsDecorated(False)
        self.differences.setItemDelegate(DataCellDelegate(self.differences, badges=(1,), mono=(4,)))
        for column, width in enumerate((90, 100, 62, 62, 93)):
            self.differences.setColumnWidth(column, width)
        self.verdict = Badge('待选择')
        detail = Section('预览与对比', 'activity', 'rx', self.verdict)
        detail.body.addWidget(self.views, 1)
        body.addWidget(split(files, detail, (2, 3)), 1)
        note = QLabel('双击预览原文，对比时选择两份任务 JSON。最多扫描 3000 项，列出最近 100 份报告。')
        note.setProperty('muted', True)
        note.setWordWrap(True)
        body.addWidget(note)

    def _invalidate(self):
        if self.active and self._operation == 'compare':
            self._operation = None
        if self._showing_comparison:
            self.output.clear()
            self._showing_comparison = False
        self.views.setCurrentIndex(0)
        self.comparison = None
        self.differences.clear()
        self.verdict.show_value('待选择', 'muted')
        self.views.setTabText(1, '回归对比')
        self.save_button.setEnabled(False)

    def _pick(self, field):
        item = self.tree.currentItem()
        if item:
            path = Path(item.data(0, Qt.UserRole))
            if path.suffix.lower() == '.html':
                path = path.with_suffix('.json')
            field.setText(str(path))
        else:
            self._browse(field)

    def _browse(self, field):
        path, _ = QFileDialog.getOpenFileName(self, '选择任务报告', str(self.owner._log_dir), 'JSON (*.json)')
        if path:
            field.setText(path)

    def compare(self):
        from aibox.core.regression import compare
        if self.active:
            return
        self._invalidate()
        paths = self.baseline.text().strip(), self.current.text().strip()
        self._operation = 'compare'
        self.start_task(lambda: (paths, compare(*paths)))

    def _comparison(self, paths, data):
        import json
        if paths != (self.baseline.text().strip(), self.current.text().strip()):
            return
        self.comparison = data
        changes = dict(added='新增', missing='缺失', type_changed='类型变化', regressed='新增失败',
                       recovered='已恢复', still_failed='仍失败', incomplete='证据不足', unchanged='仍通过')
        states = dict(passed='通过', failed='失败', cancelled='取消', regression='出现回归', inconclusive='证据不足')
        for row in data['steps']:
            metrics = '，'.join(
                f"{k} {v['before'] if v['before'] is not None else '—'} → "
                f"{v['after'] if v['after'] is not None else '—'}" for k, v in row['metrics'].items())
            elapsed = row['elapsed_delta_ms']
            item = QTreeWidgetItem(self.differences, [
                row['id'], changes[row['change']], states.get(row['before'], '—'), states.get(row['after'], '—'),
                f'{elapsed:+.2f}' if elapsed is not None else '—', metrics or '—'])
            tone = {'regressed':'error', 'recovered':'ok', 'still_failed':'error',
                    'incomplete':'warn', 'missing':'warn', 'unchanged':'ok'}.get(row['change'], 'accent')
            item.setData(1, TONE_ROLE, tone)
            for index, key in ((2, 'before'), (3, 'after')):
                status = {'passed':'ok', 'failed':'error', 'cancelled':'warn'}.get(row[key], 'muted')
                item.setData(index, TONE_ROLE, status)
            item.setData(4, TONE_ROLE, 'violet' if elapsed is not None else 'muted')
            item.setToolTip(5, metrics)
            item.setToolTip(0, f"{row['before_type'] or '—'} → {row['after_type'] or '—'}")
        self.verdict.show_value(states[data['status']], {'passed':'ok', 'regression':'error', 'failed':'error'}.get(data['status'], 'warn'))
        self.views.setTabText(1, '回归对比 · ' + states[data['status']])
        self.views.setCurrentIndex(1)
        self.output.setPlainText(json.dumps(data, ensure_ascii=False, indent=2))
        self._showing_comparison = True
        self.save_button.setEnabled(True)

    def save_comparison(self):
        from aibox.core.regression import save_report
        if self.comparison is None or self.active:
            return
        path, _ = QFileDialog.getSaveFileName(self, '另存对比报告', '', 'JSON (*.json)')
        if path:
            try:
                target = save_report(path, self.comparison)
                self.owner.statusBar().showMessage('对比报告已保存到 ' + target)
            except (ValueError, OSError) as exc:
                self.owner.statusBar().showMessage(str(exc))

    def refresh(self):
        if self.active or self._closed:return
        self._operation='scan';directory=self.owner._log_dir
        self.directory.setText('报告来源  ' + Path(directory).name)
        self.directory.setToolTip(str(directory))
        self.directory.setAccessibleDescription(str(directory))
        last=self.owner.automation_page.last_report
        extra=[last] if last and Path(last).resolve().is_relative_to(Path(directory).resolve()) else []
        self.start_task(lambda:report_files(directory,extra,self._cancel))

    def preview(self,item,column=0):
        if self.active:return
        path=Path(item.data(0,Qt.UserRole));self._operation='preview'
        def read():
            with path.open('rb') as stream:raw=stream.read(512*1024+1)
            return dict(path=str(path),text=raw[:512*1024].decode('utf-8',errors='replace'),truncated=len(raw)>512*1024)
        self.start_task(read)

    def on_result(self,result,error):
        if self._operation is None:
            return
        self._showing_comparison = self._operation == 'compare'
        self.views.setCurrentIndex(0)
        if error:
            self.verdict.show_value('读取失败', 'error')
            self.output.setPlainText(error)
            return
        if self._operation == 'compare':
            self._comparison(*result)
            return
        if self._operation=='scan':
            from datetime import datetime
            self.tree.clear()
            self.file_count.show_value(f"{len(result['files'])} 份", 'warn' if result['truncated'] else 'rx')
            self.verdict.show_value('待选择', 'muted')
            for value in result['files']:
                path = Path(value['path'])
                short = path.relative_to(self.owner._log_dir) if path.is_relative_to(self.owner._log_dir) else path.name
                item = QTreeWidgetItem(self.tree, [str(short), str(value['size']),
                                                   datetime.fromtimestamp(value['mtime']).strftime('%m-%d %H:%M')])
                item.setData(0,Qt.UserRole,value['path'])
                item.setToolTip(0, value['path'])
            self.output.setPlainText('共 %d 个报告%s；双击以纯文本预览。'%(len(result['files']),'（扫描或显示已达上限）' if result['truncated'] else ''))
        else:
            self.verdict.show_value('已截断' if result['truncated'] else '原文', 'warn' if result['truncated'] else 'accent')
            self.output.setPlainText(result['path']+'\n'+('预览截断至 512 KiB\n' if result['truncated'] else '')+result['text'])

    def open_directory(self):
        item=self.tree.currentItem()
        path=Path(item.data(0,Qt.UserRole)).parent if item else Path(self.owner._log_dir)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def reset(self):
        self._operation = None
        self.file_count.show_value('0 份', 'muted')
        self.tree.clear();self.output.clear();self.directory.clear()
        self.directory.setToolTip('')
        self.directory.setAccessibleDescription('')
        self.baseline.clear()
        self.current.clear()
        self._invalidate()
