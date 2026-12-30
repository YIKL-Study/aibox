"""A step list and property grid backed by the original version-1 task document."""
from copy import deepcopy
import json

from PySide6.QtCore import Qt, QSignalBlocker, QModelIndex, QSize
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QPlainTextEdit, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QListWidget, QPushButton, QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from aibox.core.automation import PARAMS, validate_task
from aibox.ui.table_visuals import DataCellDelegate, TONE_ROLE, STATE_TONES
from aibox.ui.theme import set_tone

DEFAULTS = {
    'mark': dict(text='调试标记'), 'wait': dict(seconds=1),
    'serial': dict(port='', baud=115200, expect='', timeout=3),
    'hid': dict(action='preview', report_id=0, length=2, hex='01 02'),
    'flash': dict(backend='daplink', firmware_path=''),
    'build': dict(operation='inspect', parameters={}),
    'assert': dict(source='', op='eq', value=True),
    'snapshot': dict(seconds=10, limit=100), 'context': dict(parameters={}),
    'diagnose': dict(operation='environment'), 'monitor': dict(seconds=60, silence=30),
}
LABELS = dict(protocol='通用协议', hid='USB HID', mark='标记', wait='等待', serial='串口', build='编译', flash='烧录',
              snapshot='日志快照', context='上下文', diagnose='自检', monitor='板卡监测', **{'assert': '断言'})
LABELS.update({'parallel': '并行设备', 'repeat': '定次循环', 'branch': '条件分支', 'try': '异常记录', 'fail': '停止并报错'})
JSON_KEYS = {'branches', 'then', 'else', 'steps', 'on_error', 'parameters', 'startup', 'serial_params', 'usb', 'document', 'files', 'headers', 'headers_env',
             'connection', 'operations', 'keys_env', 'commands', 'values', 'value', 'faults', 'ignore_faults'}
NUMBER_KEYS = {'report_id', 'input_id', 'input_length', 'interface', 'length', 'timeout_ms', 'seconds', 'baud', 'timeout', 'capture_s', 'limit', 'base', 'unit', 'address',
               'count', 'tcp_port', 'silence', 'chunk_size', 'interval_ms', 'max_bytes'}
BOOL_KEYS = {'pad', 'crlf', 'verify', 'allow_retest', 'response', 'tls'}


def parse_value(key, text, previous):
    if text.startswith('@device.'):
        return text
    if key == 'value':
        try:
            return json.loads(text)
        except ValueError:
            return text
    if key in JSON_KEYS or isinstance(previous, (list, dict)):
        return json.loads(text)
    if key in BOOL_KEYS or isinstance(previous, bool):
        if text.lower() not in ('true', 'false'):
            raise ValueError('请填写 true 或 false')
        return text.lower() == 'true'
    if key in NUMBER_KEYS or type(previous) in (float, int):
        if key in ('base', 'address', 'report_id', 'input_id') and text.lower().startswith('0x'):
            return int(text, 16)
        value = json.loads(text)
        if type(value) not in (float, int):
            raise ValueError('请填写数字')
        return value
    return text


class TaskDesigner(QWidget):
    def __init__(self, editor):
        super().__init__()
        self.editor = editor
        self.doc = None
        self.errors = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 6, 4, 4)
        bar = QHBoxLayout()
        self.name = QLineEdit()
        self.name.setPlaceholderText('任务名称')
        self.name.textChanged.connect(self._rename_task)
        self.add_kind = QComboBox()
        self.add_kind.addItems(list(PARAMS))
        self.add_kind.setToolTip('parallel 并行 · branch 分支 · repeat 循环 · try 异常记录 · fail 停止')
        for key, name in LABELS.items():
            self.add_kind.setItemData(self.add_kind.findText(key), name, Qt.ToolTipRole)
        self.add_button = QPushButton('添加步骤')
        self.add_button.clicked.connect(self._add)
        self.up, self.down, self.remove_button = QPushButton('上移'), QPushButton('下移'), QPushButton('删除')
        self.up.clicked.connect(lambda: self._move(-1))
        self.down.clicked.connect(lambda: self._move(1))
        self.remove_button.clicked.connect(self._remove)
        bar.addWidget(self.name, 1)
        for widget in (self.add_kind, self.add_button, self.up, self.down, self.remove_button):
            bar.addWidget(widget)
        layout.addLayout(bar)
        split = QSplitter(Qt.Horizontal)
        self.steps = QListWidget()
        self.steps.setItemDelegate(DataCellDelegate(self.steps))
        self.steps.setDragDropMode(QAbstractItemView.InternalMove)
        self.steps.setDefaultDropAction(Qt.MoveAction)
        self.steps.setToolTip('拖动步骤排序，引用的步骤必须位于前面。')
        self.steps.currentRowChanged.connect(self._select)
        self.steps.model().rowsMoved.connect(self._moved)
        split.addWidget(self.steps)
        right = QWidget()
        fields = QVBoxLayout(right)
        fields.setContentsMargins(6, 0, 0, 0)
        self.step_id = QLineEdit()
        self.step_id.setPlaceholderText('步骤 ID')
        self.step_id.textChanged.connect(self._rename_step)
        title = QHBoxLayout()
        title.addWidget(QLabel('步骤 ID'))
        title.addWidget(self.step_id, 1)
        self.flow_button = QPushButton('编辑子步骤…')
        self.flow_button.clicked.connect(self._edit_flow)
        title.addWidget(self.flow_button)
        fields.addLayout(title)
        self.params = QTableWidget(0, 2)
        self.params.setHorizontalHeaderLabels(['参数', '值 · 双击编辑，留空移除'])
        self.params.verticalHeader().hide()
        self.params.setAlternatingRowColors(True)
        self.params.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.params.horizontalHeader().setStretchLastSection(True)
        self.params.itemChanged.connect(self._param_changed)
        fields.addWidget(self.params)
        split.addWidget(right)
        split.setSizes([260, 530])
        layout.addWidget(split, 1)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.editor.textChanged.connect(self._load)
        self._writing = False
        self._load()

    def _load(self):
        if self._writing:
            return
        self.errors.clear()
        try:
            doc = json.loads(self.editor.toPlainText())
            if (not isinstance(doc, dict) or not isinstance(doc.get('steps'), list)
                    or len(doc['steps']) > 200 or not isinstance(doc.get('name', ''), str)
                    or not all(isinstance(s, dict) and isinstance(s.get('id'), str)
                               and isinstance(s.get('type'), str) and isinstance(s.get('params', {}), dict)
                               for s in doc['steps'])):
                raise ValueError('请在 JSON 页面修正任务结构')
            self.doc = doc
        except (ValueError, TypeError, RecursionError) as exc:
            self.doc = None
            set_tone(self.status, 'error')
            self.status.setText('JSON 无法载入 · ' + str(exc))
        with QSignalBlocker(self.name):
            self.name.setText(self.doc.get('name', '') if self.doc else '')
        self.name.setEnabled(self.doc is not None)
        self._refresh(0)
        self._validate()

    @staticmethod
    def _title(index, step):
        kind = step['type']
        return f"{index + 1:02d}   {LABELS.get(kind, kind)}   ·   {step['id']}"

    def _refresh(self, index):
        with QSignalBlocker(self.steps):
            self.steps.clear()
            if self.doc:
                for i, step in enumerate(self.doc['steps']):
                    self.steps.addItem(self._title(i, step))
                    self.steps.item(i).setSizeHint(QSize(0, 32))
                self.steps.setCurrentRow(min(index, self.steps.count() - 1))
        self._select(self.steps.currentRow())

    def _clear_results(self):
        if not self.doc:
            return
        for i, step in enumerate(self.doc['steps']):
            self.steps.item(i).setText(self._title(i, step))
            self.steps.item(i).setData(TONE_ROLE, None)

    def show_event(self, event):
        if not self.doc:
            return
        if event.get('state') == 'start':
            self._clear_results()
            return
        phase = {'step_start': '执行中', 'monitoring': '监测中', 'passed': '通过', 'failed': '失败', 'cancelled': '已取消'}
        for i, step in enumerate(self.doc['steps']):
            if event.get('step_id') == step['id']:
                item = self.steps.item(i)
                item.setText(self._title(i, step) + '     ' + phase.get(event['state'], ''))
                item.setData(TONE_ROLE, STATE_TONES.get(event['state'], 'accent'))
                self.steps.scrollToItem(item)
                break

    def _buttons(self, index):
        self.add_button.setEnabled(self.doc is not None and self.steps.count() < 200)
        self.up.setEnabled(index > 0)
        self.down.setEnabled(0 <= index < self.steps.count() - 1)
        self.remove_button.setEnabled(index >= 0)
        self.step_id.setEnabled(index >= 0)

    def _select(self, index):
        self._buttons(index)
        step = self.doc['steps'][index] if self.doc and 0 <= index < len(self.doc['steps']) else None
        self.flow_button.setVisible(bool(step and step['type'] in ('parallel', 'branch', 'repeat', 'try')))
        with QSignalBlocker(self.step_id):
            self.step_id.setText(step['id'] if step else '')
        with QSignalBlocker(self.params):
            self.params.setRowCount(0)
            if not step:
                return
            params = step.get('params', {})
            keys = list(params) + sorted(set(PARAMS.get(step['type'], ())) - set(params))
            self.params.setRowCount(len(keys))
            for row, key in enumerate(keys):
                left = QTableWidgetItem(key)
                left.setFlags(left.flags() & ~Qt.ItemIsEditable)
                self.params.setItem(row, 0, left)
                value = params.get(key, '')
                text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                right = QTableWidgetItem(text)
                right.setToolTip(text or ('输入 JSON' if key in JSON_KEYS else '双击设置此参数'))
                self.params.setItem(row, 1, right)

    def _edit_flow(self):
        index = self.steps.currentRow()
        if not self.doc or index < 0:
            return
        step = self.doc['steps'][index]
        dialog = QDialog(self)
        dialog.setWindowTitle('编辑子步骤 · ' + step['id'])
        dialog.resize(720, 530)
        layout = QVBoxLayout(dialog)
        description = {
            'parallel': 'branches 中每个列表独立执行。不同分支不能使用同一设备。',
            'branch': '按 source、op、value 选择 then 或 else。只能引用此前已完成的步骤。',
            'repeat': 'count 指定次数，steps 按顺序执行。失败立即停止。',
            'try': 'steps 失败后进入 on_error，只能标记或保存日志快照。取消或超时不执行。',
        }
        layout.addWidget(QLabel(description[step['type']]))
        editor = QPlainTextEdit(json.dumps(step.get('params', {}), ensure_ascii=False, indent=2))
        layout.addWidget(editor)
        status = QLabel()
        status.setTextFormat(Qt.PlainText)
        status.setWordWrap(True)
        layout.addWidget(status)
        buttons = QDialogButtonBox(QDialogButtonBox.Apply | QDialogButtonBox.Cancel)
        def apply():
            try:
                draft = deepcopy(self.doc)
                draft['steps'][index]['params'] = json.loads(editor.toPlainText())
                validate_task(draft)
            except (ValueError, TypeError, RecursionError) as exc:
                status.setText(str(exc))
                return
            step['params'] = draft['steps'][index]['params']
            self.errors = {token: error for token, error in self.errors.items() if token[0] != id(step)}
            self._refresh(index)
            self._write()
            dialog.accept()
        buttons.button(QDialogButtonBox.Apply).setText('检查并应用')
        buttons.button(QDialogButtonBox.Apply).clicked.connect(apply)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()
        dialog.deleteLater()

    def _validate(self):
        if self.doc is None:
            return
        try:
            self.check_fields()
            validate_task(self.doc)
            set_tone(self.status, 'ok')
            self.status.setText(f"共 {len(self.doc['steps'])} 步 · 结构校验通过。拖动可排序，复杂参数可切换到 JSON 编辑。")
        except (ValueError, TypeError, KeyError) as exc:
            set_tone(self.status, 'warn')
            self.status.setText('待修正 · ' + str(exc))

    def check_fields(self):
        if self.errors:
            raise ValueError(next(iter(self.errors.values())))

    def _write(self):
        self._clear_results()
        self._writing = True
        try:
            self.editor.setPlainText(json.dumps(self.doc, ensure_ascii=False, indent=2))
        finally:
            self._writing = False
        self._validate()

    def _rename_task(self, name):
        if self.doc is not None:
            self.doc['name'] = name
            self._write()

    def _rename_step(self, value):
        i = self.steps.currentRow()
        if self.doc and i >= 0:
            step = self.doc['steps'][i]
            step['id'] = value
            self.steps.item(i).setText(self._title(i, step))
            self.steps.item(i).setData(TONE_ROLE, None)
            self._write()

    def _param_changed(self, item):
        i = self.steps.currentRow()
        if i < 0 or item.column() != 1:
            return
        step = self.doc['steps'][i]
        key = self.params.item(item.row(), 0).text()
        params = step.setdefault('params', {})
        token = (id(step), key)
        self.errors.pop(token, None)
        if not item.text():
            params.pop(key, None)
        else:
            try:
                params[key] = parse_value(key, item.text(), params.get(key))
            except (TypeError, ValueError) as exc:
                self.errors[token] = f"{step['id']}.{key} · {exc}"
                params[key] = item.text()
        self._write()

    def _add(self):
        kind = self.add_kind.currentText()
        rows = self.doc['steps']
        ids = {step['id'] for step in rows}
        key = next(f'{kind}_{i}' for i in range(1, 202) if f'{kind}_{i}' not in ids)
        def mark(suffix):
            return dict(id=key + '_' + suffix, type='mark', params={'text': suffix})
        examples = {
            'parallel': dict(branches=[[mark('a')], [mark('b')]]),
            'repeat': dict(count=2, steps=[mark('item')]),
            'try': dict(steps=[mark('work')], on_error=[dict(id=key + '_log', type='snapshot', params={'limit': 50})]),
            'branch': {'source': (rows[-1]['id'] + '.text') if rows else '', 'op': 'eq', 'value': 'OK',
                       'then': [mark('yes')], 'else': [mark('no')]},
            'fail': dict(message='设备状态未达预期'),
        }
        rows.append(dict(id=key, type=kind, params=deepcopy(examples.get(kind, DEFAULTS.get(kind, {})))))
        self._refresh(len(rows) - 1)
        self._write()

    def _remove(self):
        i = self.steps.currentRow()
        if i >= 0:
            removed = self.doc['steps'].pop(i)
            self.errors = {k: v for k, v in self.errors.items() if k[0] != id(removed)}
            self._refresh(i)
            self._write()

    def _move(self, direction):
        i = self.steps.currentRow()
        if 0 <= i + direction < self.steps.count():
            self.steps.model().moveRow(QModelIndex(), i, QModelIndex(), i - 1 if direction < 0 else i + 2)

    def _moved(self, parent, start, end, target, destination):
        rows = self.doc['steps']
        index = destination - 1 if destination > start else destination
        rows.insert(index, rows.pop(start))
        for i, step in enumerate(rows):
            self.steps.item(i).setText(self._title(i, step))
            self.steps.item(i).setData(TONE_ROLE, None)
        self.steps.setCurrentRow(index)
        self._select(index)
        self._write()
