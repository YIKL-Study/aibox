"""Advanced programmer fields shared by detection, checks and real writes."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QLineEdit, QPushButton, QWidget, QGridLayout, QLabel

from aibox.flash.preflight import validate_options


class ProgrammerFields(QWidget):
    def __init__(self):
        super().__init__()
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        self.probe = QComboBox()
        self.probe.setEditable(True)
        self.probe.setInsertPolicy(QComboBox.NoInsert)
        self.probe.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.probe.lineEdit().setPlaceholderText('留空时要求只连接一个烧录器')
        self.scan = QPushButton('枚举')
        self.scan.setToolTip('仅列出 USB 烧录器，不连接芯片')
        self.target = QLineEdit()
        self.target.setPlaceholderText('pyOCD 目标名')
        self.frequency = QLineEdit()
        self.frequency.setPlaceholderText('Hz，默认跟随 pyOCD')
        self.base = QLineEdit()
        self.base.setPlaceholderText('0x08000000')
        self.base.setToolTip('仅作用于 BIN。HEX 始终使用记录中的地址。')
        self.pack = QLineEdit()
        self.pack.setPlaceholderText('可选 .pack 路径')
        grid.addWidget(QLabel('烧录器 ID'), 0, 0)
        grid.addWidget(self.probe, 0, 1, 1, 2)
        grid.addWidget(self.scan, 0, 3)
        for col, row, name, widget in [(0, 1, '目标芯片', self.target), (2, 1, 'SWD 频率', self.frequency),
                                        (0, 2, 'BIN 基址', self.base), (2, 2, '设备包', self.pack)]:
            grid.addWidget(QLabel(name), row, col)
            grid.addWidget(widget, row, col + 1)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)

    def show_probes(self, devices):
        # Keep a requested ID even if it has just disappeared. Never silently
        # switch to a different board because of enumeration order.
        previous = self.probe.currentText().strip()
        self.probe.clear()
        for device in devices:
            self.probe.addItem(device['probe_id'])
            self.probe.setItemData(self.probe.count() - 1, device['name'], Qt.ToolTipRole)
        self.probe.setCurrentIndex(-1)
        self.probe.setEditText(previous)

    def restore(self, data):
        self.probe.setEditText(str(data.get('probe_id', '')))
        for key in ('target', 'frequency', 'base', 'pack'):
            value = data.get(key, '')
            if key == 'base' and type(value) is int:
                value = f'0x{value:08X}'
            getattr(self, key).setText(str(value))

    def settings(self):
        result = dict(probe_id=self.probe.currentText().strip(), target=self.target.text().strip(),
                      pack=self.pack.text().strip())
        for name in ('base', 'frequency'):
            text = getattr(self, name).text().strip()
            result[name] = text
            if text:
                try:
                    result[name] = int(text, 0 if name == 'base' else 10)
                except ValueError:
                    result[name] = text  # Preserve incomplete text until corrected.
        return result

    def options(self, *, detect=False):
        options = {k: v for k, v in self.settings().items() if v != ''}
        if detect:
            options.pop('base', None)
        validate_options(**options)
        return options


def format_check(result):
    if result['target_checked']:
        scope = f"已连接 {result['probe']} · {result['probe_id']}，地址在目标 Flash 范围内"
    else:
        scope = '离线检查通过，未连接芯片，未核对 Flash 范围'
    origin = 'HEX 记录' if result['address_source'] == 'hex' else 'BIN 基址'
    return (f"{scope}，未写入\n{origin} · 0x{result['start']:08X}–0x{result['end'] - 1:08X}"
            f" · {result['data_bytes']} 字节 · {result['segment_count']} 段\nSHA-256 {result['sha256']}")
