"""Form for the portable portion of a board profile."""
from PySide6.QtWidgets import QComboBox, QGridLayout, QLabel, QLineEdit, QWidget

from aibox.core.board_profiles import validate_board
from aibox.flash import flasher_label
from aibox.flash.daplink import PROBE_SUPPORT


class BoardFields(QWidget):
    def __init__(self):
        super().__init__()
        grid = QGridLayout(self)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(5)
        self.fields = {}
        self._explicit_defaults = set()
        for index, (key, label, hint) in enumerate([
            ('vid', 'USB VID', '十六进制，如 1A86'),
            ('pid', 'USB PID', '如 7523'),
            ('serial', '序列号', '区分同型板卡'),
            ('board_id', '板卡编号', '记录烧录历史的唯一编号，可选'),
            ('firmware', '固件产物', '相对构建目录，如 app.bin'),
            ('backend', '烧录方式', ''),
            ('base', 'BIN 基址', '默认 0x08000000'),
            ('probe_id', '烧录器 ID', '填写 pyOCD 识别的烧录器 ID'),
            ('target', '目标芯片', '如 stm32f103c8'),
            ('frequency', 'SWD 频率', '可选，单位 Hz'),
            ('flash_timeout', '烧录超时', '默认 300 秒'),
            ('boot', '启动标志', '默认匹配完整行，不含行尾'),
            ('command', '版本查询', '单行命令，行尾单独选择'),
            ('expect', '版本标志', '默认匹配完整行，不含行尾'),
            ('timeout', '验证超时', '每次等待，默认 10 秒'),
            ('match', '标志匹配', ''),
            ('ending', '命令行尾', ''),
        ]):
            row, col = divmod(index, 2)
            if key in ('match', 'ending'):
                widget = QComboBox()
                choices = ([('整行（默认）', 'line'), ('包含', 'contains')] if key == 'match'
                           else [('CRLF（默认）', 'crlf'), ('LF', 'lf'), ('不加', 'none')])
                for title, mode in choices:
                    widget.addItem(title, mode)
            elif key == 'backend':
                widget = QComboBox()
                widget.addItem('未指定', '')
                for backend in ('daplink', 'xmodem', 'ymodem'):
                    widget.addItem(flasher_label(backend), backend)
                widget.setToolTip(PROBE_SUPPORT)
            else:
                widget = QLineEdit()
                widget.setPlaceholderText(hint)
                widget.setToolTip(hint)
            self.fields[key] = widget
            grid.addWidget(QLabel(label), row, col * 2)
            grid.addWidget(widget, row, col * 2 + 1)
            grid.setColumnStretch(col * 2 + 1, 1)
        note = QLabel('编译参数取自档案的 STM32 构建设置。保存后才参与识别，扫描不会打开串口。')
        note.setWordWrap(True)
        note.setProperty('muted', True)
        grid.addWidget(note, 9, 0, 1, 4)
        grid.setRowStretch(10, 1)

    def load(self, config):
        values = {**config.get('usb', {}), **config.get('flash', {})}
        if 'timeout' in values:
            values['flash_timeout'] = values.pop('timeout')
        values.update(config.get('verify', {}), firmware=config.get('firmware', ''))
        self._explicit_defaults = {'match', 'ending'} & values.keys()
        for key, widget in self.fields.items():
            if isinstance(widget, QComboBox):
                widget.setCurrentIndex(max(0, widget.findData(values.get(key, ''))))
            else:
                widget.setText(hex(values[key]) if key == 'base' and key in values else str(values.get(key, '')))

    def use_usb(self, info):
        if not info or not (info.get('serial') or info.get('vid') and info.get('pid')):
            raise ValueError('该端口没有可用 USB 标识')
        for key in ('vid', 'pid', 'serial'):
            self.fields[key].setText(info.get(key) or '')

    def value(self):
        values = {key: field.currentData() if isinstance(field, QComboBox) else field.text()
                  for key, field in self.fields.items()}
        for key in ('match', 'ending'):
            if self.fields[key].currentIndex() == 0 and key not in self._explicit_defaults:
                values[key] = ''
        for key in ('base', 'flash_timeout', 'timeout', 'frequency'):
            if values[key]:
                try:
                    values[key] = int(values[key], 0 if key == 'base' else 10)
                except ValueError:
                    raise ValueError('基址须为整数或 0x 十六进制，超时须为整数秒') from None

        def subset(*keys):
            return {key: values[key] for key in keys if values[key] != ''}

        config = subset('firmware')
        for section, keys in (
            ('usb', ('vid', 'pid', 'serial')),
            ('flash', ('backend', 'board_id', 'probe_id', 'target', 'base', 'flash_timeout', 'frequency')),
            ('verify', ('boot', 'command', 'expect', 'timeout', 'match', 'ending')),
        ):
            group = subset(*keys)
            if 'flash_timeout' in group:
                group['timeout'] = group.pop('flash_timeout')
            if group:
                config[section] = group
        return validate_board(config)
