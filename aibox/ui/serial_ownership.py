"""Live serial occupancy, shared by the desktop controls and command bridge."""
import os

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QHeaderView, QHBoxLayout, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from aibox.core import runtime_info
from aibox.core.runtime_info import SERIAL_OWNER_NAMES, SERIAL_STATE_NAMES, same_serial_port
from aibox.ui.workbench_visuals import set_button_icon


class SerialOwnershipMixin:
    def _serial_snapshot(self):
        return dict(port=self._connected_port or self._closing_port,
                    baud=self._connected_baud or self._closing_baud,
                    connected=self._sender is not None, closing=self._serial_closing is not None,
                    close_failed=self._serial_close_failed,
                    serial_boot=self._flash_busy and self._flash_serial_boot,
                    serial_reconnect=self.reconnect.snapshot(),
                    serial_lanes=self.dual_serial_page.snapshot())

    def _publish_serial_state(self):
        runtime_info.update_runtime_connection(**self._serial_snapshot())

    def _serial_owners(self, *, all_windows=False):
        modbus = self.modbus_page
        task = self.production_page if self.production_page.active else self.automation_page
        local = dict(self._serial_snapshot(), pid=os.getpid(),
                     modbus=dict(mode='rtu', reserved=modbus.owns_serial,
                                 connected=modbus.owns_serial and modbus._client is not None,
                                 port=modbus.value('port'), baud=modbus.value('baud')),
                     esp=dict(active=self.esp_page.active, port=self.esp_page.port.currentText()),
                     automation=dict(active=task.active, ports=task._ports, production=task is self.production_page))
        rows = runtime_info.serial_owners(local)
        if all_windows:
            for instance in runtime_info.list_runtime(cleanup=False):
                if instance['pid'] != os.getpid():
                    rows.extend(runtime_info.serial_owners(instance))
        return rows

    def serial_conflict(self, port, *, allow_main=False):
        for row in self._serial_owners(all_windows=True):
            if allow_main and row['pid'] == os.getpid() and row['owner'] == 'main' and row['state'] == 'connected':
                continue
            if same_serial_port(row['port'], port):
                return runtime_info.serial_conflict(row)
        return ''

    def show_serial_owners(self):
        if getattr(self, 'serial_owners_dialog', None) is None:
            self.serial_owners_dialog = SerialOwnersDialog(self)
        self.serial_owners_dialog.refresh()
        self.serial_owners_dialog.show()
        self.serial_owners_dialog.raise_()


class SerialOwnersDialog(QDialog):
    """A view of aibox reservations. Never probe, open or forcibly release a device."""

    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self.setWindowTitle('串口占用')
        self.resize(720, 320)
        layout = QVBoxLayout(self)
        description = QLabel('显示本机 aibox 窗口的连接和预留。选择本窗口的一行，可前往对应页面操作。')
        description.setWordWrap(True)
        layout.addWidget(description)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(['端口', '使用位置', '状态', '波特率', '只读共享', '进程 PID'])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.verticalHeader().hide()
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.itemSelectionChanged.connect(self._selection)
        self.table.itemDoubleClicked.connect(self._locate)
        layout.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.summary = QLabel()
        row.addWidget(self.summary, 1)
        refresh = QPushButton('刷新')
        set_button_icon(refresh, 'refresh')
        refresh.clicked.connect(self.refresh)
        row.addWidget(refresh)
        self.locate = QPushButton('前往页面')
        self.locate.clicked.connect(self._locate)
        row.addWidget(self.locate)
        layout.addLayout(row)
        self.rows = []
        self.timer = QTimer(self, interval=1000)
        self.timer.timeout.connect(self.refresh)

    def showEvent(self, event):
        super().showEvent(event)
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def refresh(self):
        rows = self.owner._serial_owners(all_windows=True)
        self.summary.setText(f'共 {len(rows)} 项占用' if rows else '当前无 aibox 串口占用')
        if rows != self.rows:
            selected = self._current()
            self.rows = rows
            self.table.setRowCount(len(rows))
            for index, item in enumerate(rows):
                observers = '、'.join(SERIAL_OWNER_NAMES[k] for k in item['observers'])
                values = (item['port'], SERIAL_OWNER_NAMES[item['owner']], SERIAL_STATE_NAMES[item['state']],
                          item['baud'] or '—', observers or '—', str(item['pid']))
                for col, value in enumerate(values):
                    cell = QTableWidgetItem(str(value))
                    cell.setToolTip(str(value))
                    self.table.setItem(index, col, cell)
            self.table.clearSelection()
            if selected in rows:
                self.table.selectRow(rows.index(selected))
        self._selection()

    def _current(self):
        index = self.table.currentRow()
        if self.table.selectedItems() and 0 <= index < len(self.rows):
            return self.rows[index]

    def _selection(self):
        row = self._current()
        self.locate.setEnabled(bool(row and row['pid'] == os.getpid()))

    def _locate(self):
        row = self._current()
        if row and row['pid'] == os.getpid():
            routes = dict(main='serial', boot='flash', dual_a='dual_serial', dual_b='dual_serial')
            self.close()
            self.owner.toolbox.open_tool(routes.get(row['owner'], row['owner']))
