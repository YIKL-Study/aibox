"""固件文件工作台：后台操作、分页预览和新文件输出。"""
import json
import threading
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QHeaderView, QHBoxLayout, QLineEdit,
    QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)
from aibox.core.firmware import load_image, merge_images, write_image, preview, compare_images, validate_operation_range
from aibox.core.data_tools import hash_file
from aibox.ui.panels import Badge, OutputPanel, Section, form, hint, primary, split
from aibox.ui.table_visuals import DataCellDelegate


def address(text):
    return int(text.strip(), 0)


class FirmwarePage(QWidget):
    finished = Signal(object, str)
    flash_requested = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cancel = threading.Event()
        self._closed = False
        self._thread = None
        self._image = None
        self._last_output = None
        box = QVBoxLayout(self)
        inputs = Section('源固件与操作', 'file', 'tx')
        layout = inputs.body
        self.result = QPlainTextEdit()
        self.result.setLineWrapMode(QPlainTextEdit.NoWrap)
        output = OutputPanel('镜像与预览', self.result, '查看或生成固件后，可按地址翻页。每页 256 字节，空洞显示 FF。')
        self.summary = Badge('待处理')
        output.head.insertWidget(3, self.summary)
        box.addWidget(split(inputs, output, (9, 11)), 1)
        box.addWidget(hint('BIN 基址逐文件配置，HEX 使用文件中的地址。范围包含起始地址，不含结束地址。使用烧录器写入 BIN 时基址固定为 0x08000000，其他基址请导出 HEX。'))
        self.sources = QTableWidget(0, 2)
        self.sources.setHorizontalHeaderLabels(['源固件路径', 'BIN 基地址（HEX 忽略）'])
        self.sources.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.sources.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.sources.setAlternatingRowColors(True)
        self.sources.setItemDelegate(DataCellDelegate(self.sources, mono=(1,), columns={1:'violet'}))
        layout.addWidget(self.sources, 1)
        row = QHBoxLayout()
        add = QPushButton('添加固件…')
        add.clicked.connect(self._choose_sources)
        remove = QPushButton('移除选中')
        remove.clicked.connect(self._remove_selected)
        row.addWidget(add)
        row.addWidget(remove)
        row.addStretch()
        layout.addLayout(row)
        fields = form()
        self.operation = QComboBox()
        self.operation.addItems(['查看 / 校验', '格式转换', '合并', '裁剪', '填充', '差异比较'])
        fields.addRow('操作', self.operation)
        self.format_box = QComboBox()
        self.format_box.addItems(['bin', 'hex'])
        fields.addRow('输出格式', self.format_box)
        self.start_input, self.end_input = QLineEdit(), QLineEdit()
        self.start_input.setPlaceholderText('例如 0x08000000；BIN 输出的首地址')
        self.end_input.setPlaceholderText('不含此地址，例如 0x08010000')
        self.fill_input = QLineEdit('0xFF')
        fields.addRow('起始地址', self.start_input)
        fields.addRow('结束地址', self.end_input)
        fields.addRow('空洞 / 扩展区填充值', self.fill_input)
        outrow = QHBoxLayout()
        self.output_path = QLineEdit()
        self.output_path.setPlaceholderText('选择新文件；不覆盖已有文件或源文件')
        outrow.addWidget(self.output_path, 1)
        choose = QPushButton('输出位置…')
        choose.clicked.connect(self._choose_output)
        outrow.addWidget(choose)
        fields.addRow('输出文件', outrow)
        layout.addLayout(fields)
        def operation_changed():
            writes = self.operation.currentText() not in ('查看 / 校验', '差异比较')
            for index in range(1, fields.rowCount()):
                fields.setRowVisible(index, writes)
        self.operation.currentTextChanged.connect(operation_changed)
        operation_changed()
        controls = QHBoxLayout()
        self.run_button = primary(QPushButton('执行'), 'play')
        self.run_button.clicked.connect(self.run)
        self.cancel_button = QPushButton('取消')
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self._cancel.set)
        controls.addWidget(self.run_button)
        controls.addWidget(self.cancel_button)
        layout.addLayout(controls)
        handoff = QHBoxLayout()
        self.boot_button, self.probe_button = QPushButton('结果 → 串口 Boot 烧录'), QPushButton('结果 → 烧录器')
        for button, target in ((self.boot_button, 'boot'), (self.probe_button, 'probe')):
            button.setEnabled(False)
            button.clicked.connect(lambda checked=False, kind=target: self.flash_requested.emit(self._last_output, kind))
            handoff.addWidget(button)
        output.body.addLayout(handoff)
        paging = QHBoxLayout()
        self.preview_address = QLineEdit()
        self.preview_address.setPlaceholderText('预览地址，默认首地址')
        paging.addWidget(self.preview_address, 1)
        show = QPushButton('显示此页')
        show.clicked.connect(lambda: self.show_page())
        previous, following = QPushButton('上一页'), QPushButton('下一页')
        previous.clicked.connect(lambda: self.show_page(-256))
        following.clicked.connect(lambda: self.show_page(256))
        for button in (show, previous, following):
            paging.addWidget(button)
        output.body.insertLayout(1, paging)
        self.finished.connect(self._finish)

    def add_source(self, path, base='0x08000000'):
        row = self.sources.rowCount()
        self.sources.insertRow(row)
        self.sources.setItem(row, 0, QTableWidgetItem(str(path)))
        self.sources.setItem(row, 1, QTableWidgetItem(str(base)))

    def _choose_sources(self):
        paths, _ = QFileDialog.getOpenFileNames(self, '添加固件', '', '固件 (*.bin *.hex *.BIN *.HEX);;所有文件 (*)')
        for path in paths:
            self.add_source(path)

    def _remove_selected(self):
        for row in sorted({item.row() for item in self.sources.selectedItems()}, reverse=True):
            self.sources.removeRow(row)

    def _choose_output(self):
        path, _ = QFileDialog.getSaveFileName(self, '选择新的输出文件', self.output_path.text(),
                                             '固件 (*.%s)' % self.format_box.currentText())
        if path:
            if not Path(path).suffix:
                path += '.' + self.format_box.currentText()
            self.output_path.setText(path)

    def _start(self, action):
        if self._thread is not None and self._thread.is_alive():
            return
        self._cancel.clear()
        self.run_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.summary.show_value('处理中', 'accent')
        self.result.setPlainText('处理中…')

        def work():
            try:
                result, error = action(), ''
            except Exception as exc:
                result, error = None, str(exc)
            if not self._closed:
                try:
                    self.finished.emit(result, error)
                except RuntimeError:
                    pass
        self._thread = threading.Thread(target=work, daemon=True)
        self._thread.start()

    def run(self):
        if not self.run_button.isEnabled():
            return
        self._last_output = None
        self._image = None
        self.boot_button.setEnabled(False)
        self.probe_button.setEnabled(False)
        try:
            items = []
            for row in range(self.sources.rowCount()):
                path = self.sources.item(row, 0).text().strip()
                base = address(self.sources.item(row, 1).text()) if Path(path).suffix.lower() == '.bin' else 0
                items.append((path, base))
            operation = self.operation.currentText()
            required = 2 if operation == '差异比较' else 1
            if len(items) < required or (operation != '合并' and len(items) != required):
                raise ValueError('此操作需要%s个源文件；合并支持多个源文件' % required)
            writes = operation not in ('查看 / 校验', '差异比较')
            start = address(self.start_input.text()) if writes and self.start_input.text().strip() else None
            end = address(self.end_input.text()) if writes and self.end_input.text().strip() else None
            fill = address(self.fill_input.text()) if writes else 0xff
            output, format = self.output_path.text().strip(), self.format_box.currentText()
            if operation in ('裁剪', '填充') and (start is None or end is None):
                raise ValueError('裁剪 / 填充必须填写明确的起始和结束地址')
            if operation not in ('查看 / 校验', '差异比较') and not output:
                raise ValueError('请选择新的输出文件')
        except (ValueError, AttributeError) as exc:
            self.summary.show_value('输入错误', 'error')
            self.result.setPlainText('输入错误：%s' % exc)
            return

        def action():
            images = [load_image(path, base, self._cancel) for path, base in items]
            if operation == '差异比较':
                return dict(summary=compare_images(images[0], images[1], self._cancel))
            image = merge_images(images) if operation == '合并' else images[0]
            if operation == '查看 / 校验':
                summary = image.info()
                summary['sha256'] = hash_file(items[0][0], cancel=self._cancel)['digest']
                return dict(image=image, summary=summary, preview=preview(image))
            validate_operation_range(image, {'裁剪': 'crop', '填充': 'fill'}.get(operation), start, end)
            exported = write_image(image, output, format, start, end, fill, operation == '填充', self._cancel)
            produced = load_image(exported['path'], exported['start'], self._cancel)
            exported['sha256'] = hash_file(exported['path'], cancel=self._cancel)['digest']
            return dict(image=produced, summary=exported, preview=preview(produced), output=exported['path'])
        self._start(action)

    def _finish(self, result, error):
        if self._closed:
            return
        self.run_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        if error:
            self.summary.show_result(result, error)
            self.result.setPlainText('操作失败：%s' % error)
            return
        if 'image' in result:
            self._image = result['image']
        self._last_output = result.get('output')
        self.boot_button.setEnabled(bool(self._last_output))
        probe_compatible = self._last_output and (Path(self._last_output).suffix.lower() == '.hex' or self._image.start == 0x08000000)
        self.probe_button.setEnabled(bool(probe_compatible))
        summary = result['summary']
        if 'equal' in summary:
            self.summary.show_value('一致' if summary['equal'] else '存在差异', 'ok' if summary['equal'] else 'warn')
        elif 'data_bytes' in summary:
            self.summary.show_value(f"{summary['data_bytes']} B", 'rx')
        else:
            self.summary.show_result(result)
        text = json.dumps(result['summary'], ensure_ascii=False, indent=2)
        if 'preview' in result:
            self.preview_address.setText(hex(result['preview']['address']))
            text += '\n\n' + result['preview']['text']
        self.result.setPlainText(text)

    def show_page(self, delta=0):
        if not self.run_button.isEnabled():
            return
        if self._image is None:
            self.result.setPlainText('请先查看或生成固件')
            return
        try:
            position = address(self.preview_address.text()) if self.preview_address.text().strip() else self._image.start
            position += delta
            image = self._image
            self._start(lambda: dict(image=image, summary=image.info(), preview=preview(image, position), output=self._last_output))
        except ValueError as exc:
            self.result.setPlainText(str(exc))

    def settings(self):
        return dict(sources=[[self.sources.item(r, c).text() if self.sources.item(r, c) else '' for c in range(2)] for r in range(self.sources.rowCount())],
                    operation=self.operation.currentText(), format=self.format_box.currentText(),
                    start=self.start_input.text(), end=self.end_input.text(), fill=self.fill_input.text(), output=self.output_path.text())

    def restore_settings(self, settings):
        if not isinstance(settings, dict):
            return
        self.sources.setRowCount(0)
        self.result.clear()
        self._image = self._last_output = None
        self.preview_address.clear()
        self.summary.show_value('待处理', 'muted')
        self.boot_button.setEnabled(False)
        self.probe_button.setEnabled(False)
        sources = settings.get('sources', [])
        if not isinstance(sources, list):
            sources = []
        for pair in sources:
            if isinstance(pair, list) and len(pair) == 2 and all(isinstance(value, str) for value in pair):
                self.add_source(*pair)
        for box, key in ((self.operation, 'operation'), (self.format_box, 'format')):
            index = box.findText(str(settings.get(key, '')))
            if index >= 0:
                box.setCurrentIndex(index)
        for field, key in ((self.start_input, 'start'), (self.end_input, 'end'), (self.fill_input, 'fill'), (self.output_path, 'output')):
            if isinstance(settings.get(key), str):
                field.setText(settings[key])

    def shutdown(self):
        self._closed = True
        self._cancel.set()
