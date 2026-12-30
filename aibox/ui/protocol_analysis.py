"""Manual local protocol analysis with a separately verified, editable template."""
import json

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFileDialog, QFormLayout, QHeaderView, QLineEdit, QMessageBox,
    QPlainTextEdit, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout,
)
from aibox.core.protocol import read_text
from aibox.core.protocol_analysis import MAX_TEXT, inspect, samples, verify
from aibox.core.resources import write_outputs
from aibox.ui.panels import Badge, Section, hint, primary, row, split
from aibox.ui.table_visuals import DataCellDelegate
from aibox.ui.task_page import TaskPage
from aibox.ui.workbench_visuals import ToolPageTabs

DEMO = """0.000 | AA 55 03 12 00 FE 35 DC
0.125 | AA 55 04 12 00 FF 00 A8 47
0.250 | AA 55 05 12 01 00 00 01 B7 63
0.375 | AA 55 03 12 01 01 74 0C
0.500 | AA 55 04 12 01 02 00 B9 17
0.625 | AA 55 05 12 01 03 00 01 47 63
0.750 | AA 55 03 12 01 04 B4 0F
"""


def summary_text(result):
    counts = '，'.join(f'{size} 字节 × {n}' for size, n in list(result['sizes'].items())[:12])
    lines = [f"共 {result['count']} 帧 · {result['distinct']} 种内容",
             f"帧长分布    {counts}" + (' …' if len(result['sizes']) > 12 else ''),
             "共同前缀    " + (result['common_prefix'] or '无'),
             "共同后缀    " + (result['common_suffix'] or '无')]
    timing = result['intervals']
    if timing:
        lines.append(f"帧间隔    中位 {timing['median_ms']:g} ms，平均 {timing['mean_ms']:g} ms，"
                     f"范围 {timing['min_ms']:g}–{timing['max_ms']:g} ms")
    else:
        lines.append('帧间隔    未提供时间戳')
    labels = {'little': '小端', 'big': '大端'}
    lines += ['', '候选帧结构 · 偏移从 0 开始']
    if result['template']:
        doc = result['template']
        lines.append('草稿帧头    ' + (doc['header'].upper() or '无'))
    for length in result['length_candidates'][:5]:
        order = labels[length['endian']] if length['size'] > 1 else ''
        lines.append(f"帧长    偏移 {length['offset']}，取 {length['size']} 字节{order}，再加 {length['adjust']}")
    for check in result['checksum_candidates'][:6]:
        lines.append(f"校验    {check['algorithm']} · {labels[check['endian']]} · 从 {check['start']} 开始 · "
                     f"尾部保留 {check['footer_size']} 字节 · 匹配 {check['matches']}/{check['total']}")
    for h in result['endian'][:6]:
        delta = h['variation']
        lines.append(f"数值    偏移 {h['offset']} · {h['size']} 字节 · 可能为{labels[h['endian']]} "
                     f"{h['examples']} · 相邻差值总和（小端 {delta['little']} / 大端 {delta['big']}）")
    lines += ['', '需要确认'] + ['• ' + warning for warning in result['warnings']]
    return '\n'.join(lines)


class AnalysisPage(TaskPage):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.batch = None
        self.verified = False
        root = QVBoxLayout(self)
        left = Section('通信样本', 'file', 'violet')
        self.demo = QPushButton('载入示例')
        self.browse = QPushButton('导入文件…')
        self.capture = QPushButton('使用当前录制')
        left.body.addLayout(row(self.demo, self.browse, self.capture))
        self.source = QPlainTextEdit()
        self.source.setPlaceholderText('每行一帧 HEX，可选「秒数 | HEX」。\n也可导入通用协议录制的 JSONL。\n\n0.000 | AA 55 01 02\n0.125 | AA 55 01 03')
        self.source.setLineWrapMode(QPlainTextEdit.NoWrap)
        left.body.addWidget(self.source, 1)
        filters = QFormLayout()
        self.origin, self.channel = QLineEdit(), QLineEdit()
        self.origin.setPlaceholderText('来源，如 serial')
        self.channel.setPlaceholderText('通道')
        filters.addRow('录制筛选', row(self.origin, self.channel))
        self.direction = QComboBox()
        self.direction.addItems(['全部方向', 'RX', 'TX'])
        self.frame_size = QSpinBox()
        self.frame_size.setRange(0, 4096)
        self.frame_size.setMinimumHeight(27)
        self.frame_size.setSuffix(' 字节 / 帧')
        self.frame_size.setSpecialValueText('每条记录一帧')
        filters.addRow('录制拼帧', row(self.direction, self.frame_size))
        left.body.addLayout(filters)
        self.run = primary(QPushButton('分析样本'), 'activity')
        self.cancel = QPushButton('取消')
        left.body.addLayout(row(self.cancel, self.run))
        self.badge = Badge('等待样本')
        right = Section('本地分析', 'workflow', 'rx', self.badge)
        self.tabs = ToolPageTabs()
        self.summary = QPlainTextEdit()
        self.summary.setReadOnly(True)
        self.summary.setPlaceholderText('分析后查看帧结构、校验匹配、时间间隔及判断依据。')
        self.tabs.addTab(self.summary, '分析结果')
        self.columns = QTableWidget(0, 6)
        self.columns.setHorizontalHeaderLabels(['偏移', '首帧', '取值数', '变化次数', '最小', '最大'])
        self.columns.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.columns.verticalHeader().hide()
        self.columns.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.columns.setAlternatingRowColors(True)
        self.columns.setShowGrid(False)
        self.columns.setItemDelegate(DataCellDelegate(self.columns, mono=(0, 1, 4, 5), columns={0:'accent', 3:'violet'}))
        self.tabs.addTab(self.columns, '逐字节变化')
        self.draft = QPlainTextEdit()
        self.draft.setPlaceholderText('分析后可在这里编辑模板。修改后请点「验证全部样本」。')
        self.tabs.addTab(self.draft, '模板草稿')
        right.body.addWidget(self.tabs, 1)
        self.status = hint('至少两帧。建议提供三种以上内容，以及不同长度或跨字节进位的样本。')
        self.status.setTextFormat(Qt.PlainText)
        right.body.addWidget(self.status)
        self.check = QPushButton('验证全部样本')
        self.save = QPushButton('保存新模板…')
        self.apply = primary(QPushButton('带入通用协议'), 'workflow')
        right.body.addLayout(row(self.check, self.save, self.apply))
        root.addWidget(split(left, right, (9, 12)), 1)
        root.addWidget(hint('仅本地分析，不发送数据。通过样本解码只说明模板与这批数据相容，字段含义仍需结合设备说明确认。'))
        self.demo.clicked.connect(lambda: self.replace(DEMO))
        self.browse.clicked.connect(self.load_file)
        self.capture.clicked.connect(self.use_capture)
        self.source.textChanged.connect(self.invalidate)
        for field in (self.origin, self.channel):
            field.textChanged.connect(self.invalidate)
        self.direction.currentIndexChanged.connect(self.invalidate)
        self.frame_size.valueChanged.connect(self.invalidate)
        self.draft.textChanged.connect(self.edited)
        self.run.clicked.connect(self.analyze)
        self.cancel.clicked.connect(self._cancel.set)
        self.check.clicked.connect(self.recheck)
        self.save.clicked.connect(self.export)
        self.apply.clicked.connect(self.handoff)
        self.activity_changed.connect(self.controls)
        self.controls()

    def controls(self):
        idle = not self.active
        for field in (self.demo, self.browse, self.capture, self.source, self.origin, self.channel,
                      self.frame_size, self.direction, self.run, self.draft):
            field.setEnabled(idle)
        self.cancel.setEnabled(not idle)
        self.check.setEnabled(idle and self.batch is not None and not self.draft.document().isEmpty())
        self.save.setEnabled(idle and self.verified)
        self.apply.setEnabled(idle and self.verified)

    def invalidate(self):
        self.batch = None
        self.verified = False
        self.summary.clear()
        self.columns.setRowCount(0)
        self.badge.show_value('待分析', 'muted')
        self.status.setText('样本或筛选已更改。重新分析会更新草稿。')
        self.controls()

    def edited(self):
        self.verified = False
        self.badge.show_value('待验证', 'muted')
        self.status.setText('请验证编辑后的模板。')
        self.controls()

    def replace(self, text):
        self.origin.clear()
        self.channel.clear()
        self.direction.setCurrentIndex(0)
        self.frame_size.setValue(0)
        self.source.selectAll()
        self.source.insertPlainText(text)
        self.source.verticalScrollBar().setValue(0)
        self.tabs.setCurrentIndex(0)

    def load_file(self):
        filename, _ = QFileDialog.getOpenFileName(self, '导入通信样本', '', 'HEX / JSONL (*.txt *.hex *.jsonl);;所有文件 (*)')
        if filename:
            self.start_task(lambda: ('load', read_text(filename, MAX_TEXT)))

    def use_capture(self):
        from aibox.core.protocol_recording import dump_records
        page = self.owner.protocol_page
        if page.engaged:
            self.status.setText('请先停止录制或回放。')
            return
        records = page.capture.snapshot() if page.capture.status()['records'] else page._record_source or page.records
        if not records:
            self.status.setText('通用协议中还没有可用录制。')
            return
        self.start_task(lambda: ('load', dump_records(records)))

    def analyze(self):
        filters = {k:v for k, v in (('source', self.origin.text().strip()), ('channel', self.channel.text().strip()),
                   ('direction', self.direction.currentText() if self.direction.currentIndex() else '')) if v}
        text = self.source.toPlainText()
        size = self.frame_size.value() or None
        self.verified = False
        self.batch = None
        self.badge.show_value('分析中', 'accent')
        def work():
            batch = samples(text, filters=filters, frame_size=size, cancel=self._cancel)
            return 'analyze', (batch, inspect(batch, cancel=self._cancel))
        self.start_task(work)

    def recheck(self):
        if self.batch is None:
            return
        text = self.draft.toPlainText()
        batch = self.batch
        self.verified = False
        self.start_task(lambda: ('verify', verify(json.loads(text), batch, self._cancel)))

    def export(self):
        if not self.verified:
            return
        path, _ = QFileDialog.getSaveFileName(self, '导出已验证模板', '', 'JSON (*.json)')
        if path and self.verified:
            payload = (self.draft.toPlainText().strip() + '\n').encode('utf8')
            def work():
                write_outputs({path: payload}, cancel=self._cancel)
                return 'saved', path
            self.start_task(work)

    def handoff(self):
        target = self.owner.protocol_page
        if not self.verified or target.engaged:
            self.status.setText('请先通过样本验证，并结束通用协议任务或录制。')
            return
        if QMessageBox.question(self, '带入协议模板', '将替换通用协议编辑器内的模板。磁盘文件不受影响，是否继续？',
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        if not self.verified or target.engaged:
            return
        target.template_path.clear()
        target.template.selectAll()
        target.template.insertPlainText(self.draft.toPlainText())
        target.template.verticalScrollBar().setValue(0)
        target.last_result = None
        target.output.clear()
        target.tabs.setCurrentIndex(0)
        self.owner.toolbox.open_tool('protocol')
        target.validate()

    def show_verification(self, checked):
        self.verified = checked['passed']
        message = f"{checked['matched']}/{checked['total']} 帧通过"
        self.badge.show_value(message, 'ok' if self.verified else 'error')
        if checked['failures']:
            bad = checked['failures'][0]
            self.status.setText(f"样本 {bad['sample']} 未通过 · {bad['error']}")
        elif self.verified:
            self.status.setText('已用通用协议逐帧解码。可编辑草稿，修改后需重新验证。')
        else:
            self.status.setText('未得到通用模板。可按报文种类拆分样本，或手工填写草稿。')

    def on_result(self, result, error):
        if error:
            self.badge.show_value('操作未完成', 'error')
            self.status.setText(error[:220])
            return
        kind, value = result
        if kind == 'load':
            self.replace(value)
        elif kind == 'analyze':
            self.batch, report = value
            doc = report['template']
            self.draft.selectAll()
            self.draft.insertPlainText(json.dumps(doc, ensure_ascii=False, indent=2) if doc else '')
            self.draft.verticalScrollBar().setValue(0)
            self.columns.setRowCount(len(report['columns']))
            for r, info in enumerate(report['columns']):
                for c, key in enumerate(('offset', 'first', 'distinct', 'changes', 'minimum', 'maximum')):
                    text = f"{info[key]:02X}" if c in (1, 4, 5) else str(info[key])
                    self.columns.setItem(r, c, QTableWidgetItem(text))
            bad = report['verification']['failures']
            failures = [f"样本 {f['sample']} · {f['error']}" for f in bad]
            self.summary.setPlainText('\n'.join([summary_text(report), *failures]))
            self.tabs.setCurrentIndex(0)
            self.show_verification(report['verification'])
        elif kind == 'verify':
            self.show_verification(value)
        elif kind == 'saved':
            self.status.setText('已导出新模板 ' + value)
