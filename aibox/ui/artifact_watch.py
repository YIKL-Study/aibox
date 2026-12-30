"""Watch an external compiler's output directory and stage a selected artifact."""
from datetime import datetime
from pathlib import Path

from PySide6.QtWidgets import (
    QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QAbstractItemView,
)
from PySide6.QtCore import QTimer

from aibox.core.artifact_watch import ArtifactTracker
from aibox.ui.task_page import TaskPage
from aibox.ui.panels import Badge, Section, primary
from aibox.ui.table_visuals import DataCellDelegate


class ArtifactWatchPanel(TaskPage):
    def __init__(self, owner, open_elf):
        super().__init__()
        self.owner = owner
        self.open_elf = open_elf
        self.tracker = None
        self.items = []
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        self.count = Badge('0 个文件')
        self.tracking = Badge('未跟踪')
        panel = Section('外部产物', 'folder', 'tx', self.tracking, self.count)
        box.addWidget(panel)
        layout = panel.body
        top = QHBoxLayout()
        self.directory = QLineEdit()
        self.directory.setPlaceholderText('Keil / CubeIDE 等编译输出目录')
        self.browse = QPushButton('选择目录')
        self.browse.clicked.connect(self.choose_directory)
        self.watch = primary(QPushButton('开始跟踪'), 'activity')
        self.watch.clicked.connect(self.toggle_watch)
        top.addWidget(self.directory, 1)
        top.addWidget(self.browse)
        top.addWidget(self.watch)
        layout.addLayout(top)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(['产物', '更新时间', '大小（字节）', 'SHA256'])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setItemDelegate(DataCellDelegate(self.table, mono=(2, 3), columns={0:'accent', 2:'violet', 3:'rx'}))
        self.table.itemSelectionChanged.connect(self.controls)
        layout.addWidget(self.table)
        actions = QHBoxLayout()
        self.probe = QPushButton('带入烧录器')
        self.boot = QPushButton('带入串口 Boot')
        self.symbols = QPushButton('带入 ELF 调试')
        for button, kind in ((self.probe, 'probe'), (self.boot, 'boot'), (self.symbols, 'elf')):
            button.clicked.connect(lambda checked=False, value=kind: self.stage(value))
            actions.addWidget(button)
        self.save_version = QPushButton('保存为固件版本')
        self.save_version.clicked.connect(lambda: self.stage('library'))
        actions.addWidget(self.save_version)
        actions.addStretch()
        layout.addLayout(actions)

        self.status = QLabel('请选择产物目录。')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.scan)
        self.activity_changed.connect(self.controls)
        self.controls()

    def choose_directory(self):
        path = QFileDialog.getExistingDirectory(self, '选择编译产物目录', self.directory.text())
        if path:
            self.directory.setText(path)

    def settings(self):
        return {'directory': self.directory.text()}

    def restore_settings(self, values):
        self.stop_watch()
        self.directory.setText(values.get('directory', ''))
        self.set_items([])
        self.controls()

    def toggle_watch(self):
        if self.tracker is not None:
            self.stop_watch()
        elif not self.active:
            path = self.directory.text().strip()
            if not path:
                self.status.setText('请选择编译产物目录。')
                return
            try:
                self.tracker = ArtifactTracker(path)
            except (OSError, ValueError, RuntimeError) as exc:
                self.status.setText(str(exc))
                return
            self.set_items([])
            self.status.setText('正在扫描目录…')
            self.timer.start()
            self.scan()
        self.controls()

    def stop_watch(self):
        self.timer.stop()
        self.tracker = None
        self._cancel.set()
        self.status.setText('已停止跟踪。')
        self.controls()

    def scan(self):
        tracker = self.tracker
        if tracker is not None:
            self.start_task(lambda: tracker.scan(self._cancel))

    def on_result(self, result, error):
        if self.tracker is None:
            return
        if error:
            self.set_items([])
            self.status.setText(error)
            return
        self.set_items(result['items'])
        status = '可用 %d 个，等待文件稳定或计算哈希 %d 个' % (len(self.items), result['waiting'])
        if result['unavailable']:
            status += '，不可读 %d 个' % result['unavailable']
        if result['truncated']:
            status += '。已到扫描上限，可以选更具体的输出目录。'
        self.status.setText(status)

    def selected(self):
        row = self.table.currentRow()
        return self.items[row] if 0 <= row < len(self.items) else None

    def set_items(self, items):
        if items == self.items:
            return
        selected = self.selected()
        old_path = selected['path'] if selected else None
        self.items = items
        self.count.show_value(f'{len(items)} 个文件', 'rx' if items else 'muted')
        self.table.setRowCount(len(items))
        next_row = 0
        for row, item in enumerate(items):
            path = Path(item['path'])
            if item['path'] == old_path:
                next_row = row
            name = str(path.relative_to(self.tracker.directory))
            modified = datetime.fromtimestamp(item['mtime_ns'] / 1e9).isoformat(sep=' ', timespec='seconds')
            for col, value in enumerate((name, modified, str(item['size']), item['sha256'])):
                cell = QTableWidgetItem(value)
                cell.setToolTip(item['path'] if col == 0 else value)
                self.table.setItem(row, col, cell)
        if items:
            self.table.selectRow(next_row)
        self.controls()

    def controls(self):
        watching = self.tracker is not None
        self.tracking.show_value('跟踪中' if watching else '未跟踪', 'ok' if watching else 'muted')
        self.directory.setEnabled(not watching)
        self.browse.setEnabled(not watching)
        self.watch.setEnabled(watching or not self.active)
        self.watch.setText('停止跟踪' if watching else '开始跟踪')
        item = self.selected()
        kind = item['kind'] if item and watching else None
        self.probe.setEnabled(kind in ('hex', 'bin'))
        self.boot.setEnabled(kind in ('hex', 'bin'))
        self.save_version.setEnabled(kind in ('hex', 'bin'))
        self.symbols.setEnabled(kind in ('elf', 'axf'))

    def stage(self, kind):
        item = self.selected()
        if self.tracker is None or item is None:
            return
        try:
            path = self.tracker.current_path(item)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        if kind == 'library' and item['kind'] in ('hex', 'bin'):
            page = self.owner.library_page
            if page.active:
                self.status.setText('版本库正在处理其他任务，请稍后再试。')
                return
            page.save_file(path, dict(item))
            self.owner.toolbox.open_tool('library')
        elif kind == 'elf' and item['kind'] in ('elf', 'axf'):
            self.open_elf(path)
        elif kind in ('probe', 'boot') and item['kind'] in ('hex', 'bin'):
            self.owner._stage_firmware(path, kind)

    def shutdown(self):
        self.stop_watch()
        super().shutdown()
