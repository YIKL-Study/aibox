"""数据转换与校验中心：计算逻辑复用于 CLI，文件哈希在后台执行。"""
import json
import threading

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QHBoxLayout,
    QLabel, QLineEdit, QPlainTextEdit, QPushButton, QSpinBox,
    QVBoxLayout, QWidget,
)
from aibox.ui.panels import Badge, OutputPanel, Section, form, highlight, primary, split
from aibox.ui.workbench_visuals import ToolPageTabs
from aibox.core.data_tools import (
    CRC_PRESETS, HASH_ALGORITHMS, calculate_check, convert_bytes, convert_integer,
    hash_data, hash_file, parse_hex,
)


class DataToolsPage(QWidget):
    send_requested = Signal(str)
    hash_finished = Signal(object, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._hash_thread = None
        self._cancel = threading.Event()
        self._closed = False
        self._result_hex = None
        self._bits_value = 0
        root = QVBoxLayout(self)
        self.tabs = ToolPageTabs()
        root.addWidget(self.tabs)
        self._build_integer()
        self._build_bytes()
        self._build_checks()
        self._build_hash()
        self.hash_finished.connect(self._finish_hash)

    @staticmethod
    def _combo(values):
        box = QComboBox()
        box.addItems(values)
        return box

    def _page(self, title):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 6, 0, 0)
        inputs = Section(title, 'edit', 'violet')
        fields = form()
        inputs.body.addLayout(fields)
        output = QPlainTextEdit()
        results = OutputPanel('结果', output, '填写左侧参数后运行计算或转换。')
        output.summary = Badge('待计算')
        results.head.insertWidget(3, output.summary)
        layout.addWidget(split(inputs, results, (11, 9)))
        self.tabs.addTab(page, title)
        return inputs.body, fields, output

    @staticmethod
    def _summary(output, result):
        if not result:
            output.summary.show_value('输入错误', 'error')
        elif 'width' in result and 'binary' in result:
            output.summary.show_value(f"{result['width']} 位 · 0x{result['hex']}", 'accent')
        elif 'algorithm' in result and 'hex' in result:
            output.summary.show_value('0x' + result['hex'], 'violet')
        elif 'size' in result:
            output.summary.show_value(f"{result['size']} B", 'rx')
        else:
            output.summary.show_value('已计算', 'accent')

    @staticmethod
    def _display(output, action):
        try:
            result = action()
            DataToolsPage._summary(output, result)
            output.setPlainText(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
            return result
        except (ValueError, LookupError, OSError, TypeError) as exc:
            DataToolsPage._summary(output, None)
            output.setPlainText('输入错误：%s' % exc)
            return None

    def _build_integer(self):
        layout, form, self.integer_output = self._page('进制与位域')
        self.integer_input = QLineEdit('255')
        self.base_box = self._combo(['10', '16', '2', '8'])
        self.width_box = self._combo(['8', '16', '32', '64'])
        self.signed_box = QCheckBox('有符号（输入按数学整数范围校验，输出补码）')
        form.addRow('输入数值', self.integer_input)
        form.addRow('输入进制', self.base_box)
        form.addRow('位宽', self.width_box)
        form.addRow(self.signed_box)
        button = primary(QPushButton('转换'), 'play')
        button.clicked.connect(self.convert_integer)
        layout.addWidget(button)
        bitrow = QHBoxLayout()
        self.bit_buttons = []
        self._bit_rows = []
        for bit in reversed(range(64)):
            btn = QPushButton(str(bit))
            btn.setCheckable(True)
            btn.setFixedWidth(22)
            btn.setProperty('bit', True)
            btn.setToolTip('bit %d：点击切换 0/1' % bit)
            btn.clicked.connect(lambda checked, index=bit: self._toggle_bit(index))
            self.bit_buttons.append((bit, btn))
        # 每行 16 位，避免 64 位位域撑大整个窗口。
        for start in range(0, 64, 16):
            row_widget = QWidget()
            row = QHBoxLayout(row_widget)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(2)
            for _, btn in self.bit_buttons[start:start + 16]:
                row.addWidget(btn)
            row.addStretch()
            layout.addWidget(row_widget)
            self._bit_rows.append((start, row_widget))
        self.bit_start = QSpinBox()
        self.bit_start.setRange(0, 63)
        self.bit_count = QSpinBox()
        self.bit_count.setRange(1, 64)
        self.bit_count.setValue(8)
        bitrow.addWidget(QLabel('起始位 (LSB=0)'))
        bitrow.addWidget(self.bit_start)
        bitrow.addWidget(QLabel('位数'))
        bitrow.addWidget(self.bit_count)
        extract = QPushButton('提取')
        extract.clicked.connect(self.extract_field)
        bitrow.addWidget(extract)
        layout.addLayout(bitrow)
        layout.addStretch()
        self.convert_integer()
        self.integer_input.textChanged.connect(self.convert_integer)
        self.base_box.currentTextChanged.connect(self.convert_integer)
        self.width_box.currentTextChanged.connect(self.convert_integer)
        self.signed_box.toggled.connect(self.convert_integer)

    def convert_integer(self):
        width = int(self.width_box.currentText())
        result = self._display(self.integer_output, lambda: convert_integer(
            self.integer_input.text(), int(self.base_box.currentText()),
            width, self.signed_box.isChecked()))
        for start, row in self._bit_rows:
            row.setVisible(63 - start - 15 < width)
        for bit, button in self.bit_buttons:
            button.setVisible(bit < width)
            button.setEnabled(result is not None and bit < result['width'])
            button.setChecked(result is not None and bit < result['width'] and bool(int(result['hex'], 16) & (1 << bit)))
            button.setToolTip('bit %d = %d：点击切换' % (bit, int(button.isChecked())))
        self._bits_value = int(result['hex'], 16) if result else None

    def _toggle_bit(self, bit):
        if self._bits_value is None:
            return
        width = int(self.width_box.currentText())
        value = self._bits_value ^ (1 << bit)
        if self.signed_box.isChecked() and value & (1 << (width - 1)):
            value -= 1 << width
        self.base_box.setCurrentText('10')
        self.integer_input.setText(str(value))
        self.convert_integer()

    def extract_field(self):
        self.convert_integer()
        if self._bits_value is None:
            return
        start, count = self.bit_start.value(), self.bit_count.value()
        if start + count > int(self.width_box.currentText()):
            self.integer_output.appendPlainText('位域超出所选位宽')
            return
        value = (self._bits_value >> start) & ((1 << count) - 1)
        self.integer_output.appendPlainText('bit[%d:%d] = %d (0x%X)' % (start + count - 1, start, value, value))

    def _build_bytes(self):
        layout, form, self.byte_output = self._page('文本 / HEX / 数值')
        self.input_mode = self._combo(['text', 'hex', 'number'])
        self.encoding_box = self._combo(['utf-8', 'ascii', 'gbk', 'utf-16le', 'utf-16be'])
        self.type_box = self._combo(['u32', 'i32', 'u8', 'i8', 'u16', 'i16', 'u64', 'i64', 'f32', 'f64'])
        self.endian_box = self._combo(['little', 'big'])
        form.addRow('输入类型', self.input_mode)
        form.addRow('字符编码', self.encoding_box)
        form.addRow('数值类型', self.type_box)
        form.addRow('字节序', self.endian_box)
        self.byte_input = highlight(QPlainTextEdit())
        self.byte_input.setPlaceholderText('text：原文；hex：AA 55 / 0xAA 0x55；number：整数或浮点数')
        layout.addWidget(self.byte_input)
        row = QHBoxLayout()
        convert = primary(QPushButton('转换'), 'play')
        convert.clicked.connect(self.convert_bytes)
        row.addWidget(convert)
        self.send_button = QPushButton('带回串口发送区')
        self.send_button.setEnabled(False)
        self.send_button.clicked.connect(lambda: self.send_requested.emit(self._result_hex))
        row.addWidget(self.send_button)
        layout.addLayout(row)
        for box in (self.input_mode, self.encoding_box, self.type_box, self.endian_box):
            box.currentTextChanged.connect(self._invalidate_bytes)
        self.byte_input.textChanged.connect(self._invalidate_bytes)

    def _invalidate_bytes(self):
        self._result_hex = None
        self.send_button.setEnabled(False)
        self.byte_output.clear()
        self.byte_output.summary.show_value('待转换', 'muted')

    def convert_bytes(self):
        result = self._display(self.byte_output, lambda: convert_bytes(
            self.byte_input.toPlainText(), self.input_mode.currentText(), self.encoding_box.currentText(),
            self.type_box.currentText(), self.endian_box.currentText()))
        self._result_hex = result['hex'] if result else None
        self.send_button.setEnabled(bool(self._result_hex))

    def import_serial_text(self, text):
        self.tabs.setCurrentIndex(1)
        self.input_mode.setCurrentText('text')
        self.byte_input.setPlainText(text)

    def _build_checks(self):
        layout, form, self.check_output = self._page('CRC / 校验')
        self.check_mode = self._combo(['hex', 'text'])
        self.algorithm_box = self._combo(list(CRC_PRESETS) + ['SUM8', 'XOR8', 'LRC', 'custom'])
        self.crc_width = self._combo(['8', '16', '32'])
        self.poly_input, self.init_input, self.xor_input = QLineEdit('0x07'), QLineEdit('0'), QLineEdit('0')
        self.refin, self.refout = QCheckBox('输入反射'), QCheckBox('输出反射')
        form.addRow('输入类型（文本使用 UTF-8）', self.check_mode)
        form.addRow('算法', self.algorithm_box)
        form.addRow('自定义位宽', self.crc_width)
        form.addRow('多项式（正常形式，不含最高项）', self.poly_input)
        form.addRow('初始值', self.init_input)
        form.addRow('输出异或', self.xor_input)
        form.addRow(self.refin, self.refout)
        self.algorithm_box.currentTextChanged.connect(self._check_preset)
        self.check_input = highlight(QPlainTextEdit('31 32 33 34 35 36 37 38 39'))
        layout.addWidget(self.check_input)
        calc = primary(QPushButton('计算校验'), 'play')
        calc.clicked.connect(self.calculate_check)
        layout.addWidget(calc)
        self._check_preset()
        for field in (self.check_input, self.poly_input, self.init_input, self.xor_input):
            field.textChanged.connect(self._invalidate_check)
        for box in (self.algorithm_box, self.check_mode, self.crc_width):
            box.currentTextChanged.connect(self._invalidate_check)
        for flag in (self.refin, self.refout):
            flag.toggled.connect(self._invalidate_check)

    def _invalidate_check(self):
        self.check_output.clear()
        self.check_output.summary.show_value('待计算', 'muted')

    def _check_preset(self):
        name = self.algorithm_box.currentText()
        params = CRC_PRESETS.get(name)
        if params:
            self.crc_width.setCurrentText(str(params['width']))
            for edit, key in ((self.poly_input, 'poly'), (self.init_input, 'init'), (self.xor_input, 'xorout')):
                edit.setText(hex(params[key]))
            self.refin.setChecked(params['refin'])
            self.refout.setChecked(params['refout'])
        for widget in (self.crc_width, self.poly_input, self.init_input, self.xor_input, self.refin, self.refout):
            widget.setEnabled(name == 'custom')

    def calculate_check(self):
        def action():
            data = parse_hex(self.check_input.toPlainText()) if self.check_mode.currentText() == 'hex' else self.check_input.toPlainText().encode('utf-8')
            custom = {}
            if self.algorithm_box.currentText() == 'custom':
                custom = dict(width=int(self.crc_width.currentText()), poly=int(self.poly_input.text(), 0),
                              init=int(self.init_input.text(), 0), xorout=int(self.xor_input.text(), 0),
                              refin=self.refin.isChecked(), refout=self.refout.isChecked())
            return calculate_check(data, self.algorithm_box.currentText(), **custom)
        self._display(self.check_output, action)

    def _build_hash(self):
        layout, form, self.hash_output = self._page('文本 / 文件哈希')
        self.hash_algorithm = self._combo(list(HASH_ALGORITHMS))
        self.hash_algorithm.setCurrentText('sha256')
        form.addRow('算法', self.hash_algorithm)
        self.hash_text = QPlainTextEdit()
        self.hash_text.setPlaceholderText('输入待计算的文本（UTF-8）')
        layout.addWidget(self.hash_text)
        text_button = primary(QPushButton('计算文本哈希'), 'file')
        text_button.clicked.connect(lambda: self._display(self.hash_output, lambda: hash_data(
            self.hash_text.toPlainText().encode('utf-8'), self.hash_algorithm.currentText())))
        layout.addWidget(text_button)
        row = QHBoxLayout()
        self.hash_path = QLineEdit()
        self.hash_path.setPlaceholderText('文件路径')
        row.addWidget(self.hash_path, 1)
        choose = QPushButton('选择文件')
        choose.clicked.connect(self._choose_file)
        row.addWidget(choose)
        self.hash_button = QPushButton('计算文件哈希')
        self.hash_button.clicked.connect(self.start_hash)
        row.addWidget(self.hash_button)
        self.cancel_button = QPushButton('取消')
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self._cancel.set)
        row.addWidget(self.cancel_button)
        layout.addLayout(row)

    def _choose_file(self):
        path, _ = QFileDialog.getOpenFileName(self, '选择文件')
        if path:
            self.hash_path.setText(path)

    def start_hash(self):
        if self._hash_thread is not None and self._hash_thread.is_alive():
            return
        path, algorithm = self.hash_path.text(), self.hash_algorithm.currentText()
        self._cancel.clear()
        self.hash_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.hash_output.summary.show_value('处理中', 'accent')
        self.hash_output.setPlainText('正在计算文件哈希…')

        def work():
            try:
                result, error = hash_file(path, algorithm, self._cancel), ''
            except (OSError, ValueError) as exc:
                result, error = None, str(exc)
            if not self._closed:
                try:
                    self.hash_finished.emit(result, error)
                except RuntimeError:
                    pass  # 窗口已销毁，后台不访问控件。
        self._hash_thread = threading.Thread(target=work, daemon=True)
        self._hash_thread.start()

    def _finish_hash(self, result, error):
        if self._closed:
            return
        self.hash_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        self._summary(self.hash_output, result)
        self.hash_output.setPlainText(error if error else json.dumps(result, ensure_ascii=False, indent=2))

    def shutdown(self):
        self._closed = True
        self._cancel.set()
