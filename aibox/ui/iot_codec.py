"""Offline IoT codec tree with byte range selection, and explicit staging only."""
import json
import weakref
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (QCheckBox,QComboBox,QFileDialog,QHBoxLayout,QLabel,
    QPlainTextEdit,QPushButton,QHeaderView,QTreeWidget,QTreeWidgetItem,QVBoxLayout)
from aibox.core.iot_codec import MAX_JSON, execute
from aibox.core.resources import write_outputs
from aibox.ui.task_page import TaskPage
from aibox.ui.panels import Badge, Section, highlight, primary, split
from aibox.ui.table_visuals import DataCellDelegate
from aibox.ui.theme import set_tone

SAMPLES = {'matter':'15 24 00 2a 2c 01 03 4c 45 44 36 02 09 08 18 18',
           'cbor':'a2 64 74 65 6d 70 fb 40 37 73 33 33 33 33 33 62 6f 6b f5'}


class CodecPage(TaskPage):
    def __init__(self,owner):
        super().__init__();self.owner=weakref.proxy(owner);self.last_result=None;self._result_format=None
        layout=QVBoxLayout(self)
        note=QLabel('Matter TLV / CBOR 离线工具：支持类型 JSON、标签和字节定位。仅解析已取得的明文负载；不执行配网、解密或设备操作。');note.setWordWrap(True);layout.addWidget(note)
        row=QHBoxLayout();self.format=QComboBox();self.format.addItems(['matter','cbor']);row.addWidget(QLabel('格式'));row.addWidget(self.format)
        self.sequence=QCheckBox('CBOR 序列（多个根项）');row.addWidget(self.sequence)
        for title,action in [('载入示例',self.sample),('读取二进制…',self.import_binary),('读取类型 JSON…',self.import_document)]:
            button=QPushButton(title);button.clicked.connect(action);row.addWidget(button)
        layout.addLayout(row)
        self.packet=QPlainTextEdit(SAMPLES['matter']);self.packet.setMaximumHeight(75);self.packet.setPlaceholderText('输入 HEX，或读取二进制文件');layout.addWidget(self.packet)
        self.document=QPlainTextEdit();self.document.setPlaceholderText('解码后显示带类型 JSON；编辑后点击编码。CBOR 也可勾选普通 JSON 输入。')
        self.plain=QCheckBox('编码输入为普通 JSON（仅 CBOR）')
        row=QHBoxLayout();self.decode_button=primary(QPushButton('HEX → 结构 / JSON'), 'play');self.decode_button.clicked.connect(self.decode);row.addWidget(self.decode_button)
        self.encode_button=QPushButton('JSON → HEX');self.encode_button.clicked.connect(self.encode);row.addWidget(self.encode_button);row.addWidget(self.plain)
        self.cancel_button=QPushButton('取消');self.cancel_button.clicked.connect(self._cancel.set);row.addWidget(self.cancel_button);layout.addLayout(row)
        self.tree=QTreeWidget();self.tree.setHeaderLabels(['字段 / 标签','类型','值 / 数量','偏移','长度']);self.tree.currentItemChanged.connect(self.select_bytes)
        document = Section('类型 JSON', 'edit', 'violet')
        document.body.addWidget(self.document)
        self.range_status = Badge('未选择')
        tree = Section('字段与字节范围', 'workflow', 'rx', self.range_status)
        self.tree.setAlternatingRowColors(True)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        for column in (1, 2, 3, 4):
            self.tree.header().setSectionResizeMode(column, QHeaderView.ResizeToContents)
        self.tree.header().setMaximumSectionSize(155)
        self.tree.setItemDelegate(DataCellDelegate(self.tree, mono=(2, 3, 4),
            columns={1:'accent', 2:'violet', 3:'tx', 4:'rx'}))
        tree.body.addWidget(self.tree)
        layout.addWidget(split(document, tree, (2, 3)), 1)
        self.bytes_view=QPlainTextEdit();self.bytes_view.setReadOnly(True);self.bytes_view.setMaximumHeight(100);self.bytes_view.setPlaceholderText('成功结果的原始 HEX；选中树节点可定位字节');layout.addWidget(self.bytes_view)
        row=QHBoxLayout()
        for title,action in [('导出类型 JSON…',self.export_document),('导出二进制…',self.export_binary),('普通 JSON → 编辑区',self.use_plain_json),('带到串口发送区',self.handoff)]:
            button=QPushButton(title);button.clicked.connect(action);row.addWidget(button)
        layout.addLayout(row);self.status=QLabel('上限 256 KiB / 4096 节点 / 32 层；偏移从 0 开始。');self.status.setWordWrap(True);layout.addWidget(self.status)
        for editor in (self.packet, self.document, self.bytes_view):
            highlight(editor)
        self._editors=[self.format,self.sequence,self.packet,self.document,self.plain,self.decode_button,self.encode_button]
        self.activity_changed.connect(self.controls);self.format.currentTextChanged.connect(self.invalidate);self.sequence.toggled.connect(self.invalidate)
        self.packet.textChanged.connect(self.invalidate);self.document.textChanged.connect(self.invalidate);self.plain.toggled.connect(self.invalidate)
        self.controls()

    def controls(self):
        for editor in self._editors:editor.setEnabled(not self.active)
        self.cancel_button.setEnabled(self.active)

    def invalidate(self,*args):
        self.last_result=None;self.tree.clear();self.bytes_view.clear()
        self.range_status.show_value('未选择', 'muted')
        self.status.setText('上限 256 KiB / 4096 节点 / 32 层，偏移从 0 开始。')
        set_tone(self.status, 'muted')

    def sample(self):
        if self.active:return
        self.plain.setChecked(False);self.sequence.setChecked(False);self.packet.setPlainText(SAMPLES[self.format.currentText()]);self.decode()

    def decode(self):
        if self.active:return
        fmt=self.format.currentText();data=self.packet.toPlainText();sequence=self.sequence.isChecked();self.invalidate()
        self.start_task(lambda:execute(fmt,'decode',data,{'sequence':sequence},cancel=self._cancel))

    def encode(self):
        if self.active:return
        fmt=self.format.currentText();text=self.document.toPlainText();sequence=self.sequence.isChecked();plain=self.plain.isChecked();self.invalidate()
        def action():
            if len(text)>MAX_JSON:raise ValueError('JSON 输入限制 4 MiB 字符')
            value=json.loads(text)
            return execute(fmt,'encode',parameters={('json' if plain else 'document'):value,'sequence':sequence},cancel=self._cancel)
        self.start_task(action)

    def on_result(self,result,error):
        if error:
            self.invalidate()
            self.status.setText(error)
            set_tone(self.status, 'error')
            return
        # Set editors before publishing the result: their change signals invalidate stale data.
        self.format.setCurrentText(result['format'])
        self.packet.setPlainText(result['hex']);self.plain.setChecked(False)
        self.document.setPlainText(json.dumps(result['document'],ensure_ascii=False,indent=2,allow_nan=False))
        self.last_result=result;self._result_format=result['format'];self.bytes_view.setPlainText(result['hex']);self.tree.clear()
        for index,node in enumerate(result['document']['items']):self.add_node(self.tree,node,f'root[{index}]')
        self.tree.expandToDepth(1)
        self.range_status.show_value(f"{result['nodes']} 节点", 'rx')
        set_tone(self.status, 'ok')
        self.status.setText(f"{result['format']} · {result['size']} 字节 · {result['nodes']} 节点。选择节点定位 [偏移, 偏移+长度)。")
        if self.owner._writer:self.owner._writer.push('CODEC',json.dumps(dict(format=result['format'],size=result['size'],nodes=result['nodes']),ensure_ascii=False))

    def add_node(self,parent,node,label):
        tag=node.get('tag')
        if tag:label+=' · '+tag['kind']+(':'+str(tag['number']) if 'number' in tag else '')
        value=node.get('value','')
        for key in ('items','entries','chunks'):
            if key in node:value=f"{len(node[key])} 项"
        span=node['span'];preview=str(value);item=QTreeWidgetItem(parent,[label,node['type'],preview[:150],str(span['offset']),str(span['length'])]);item.setData(0,Qt.UserRole,span)
        for col in (0, 1, 2):
            item.setToolTip(col, item.text(col))
        for key in ('items','chunks'):
            for i,child in enumerate(node.get(key,[])):self.add_node(item,child,f'{key}[{i}]')
        for i,pair in enumerate(node.get('entries',[])):
            self.add_node(item,pair['key'],f'key[{i}]');self.add_node(item,pair['value'],f'value[{i}]')
        if 'item' in node:self.add_node(item,node['item'],'tagged')

    def select_bytes(self,item,previous=None):
        if item is None:return
        span=item.data(0,Qt.UserRole);cursor=self.bytes_view.textCursor();cursor.setPosition(span['offset']*3)
        cursor.setPosition((span['offset']+span['length'])*3-1,QTextCursor.KeepAnchor);self.bytes_view.setTextCursor(cursor);self.bytes_view.ensureCursorVisible()
        self.range_status.show_value(f"{span['length']} B", 'violet')
        self.status.setText(f"字节 [{span['offset']}, {span['offset']+span['length']}) · {span['length']} 字节")

    def import_binary(self):
        if self.active:return
        path,_=QFileDialog.getOpenFileName(self,'读取二进制负载','','所有文件 (*)')
        if not path:return
        fmt=self.format.currentText();sequence=self.sequence.isChecked();self.invalidate()
        self.start_task(lambda:execute(fmt,'decode',parameters={'path':path,'sequence':sequence},cancel=self._cancel))

    def import_document(self):
        if self.active:return
        path,_=QFileDialog.getOpenFileName(self,'读取类型 JSON','','JSON (*.json)')
        if not path:return
        sequence=self.sequence.isChecked()
        def action():
            with Path(path).open('rb') as stream:raw=stream.read(MAX_JSON+1)
            if len(raw)>MAX_JSON:raise ValueError('JSON 文件限制 4 MiB')
            doc=json.loads(raw);fmt=doc.get('format') if isinstance(doc,dict) else None
            return execute(fmt,'encode',parameters={'document':doc,'sequence':sequence},cancel=self._cancel)
        self.invalidate();self.start_task(action)

    def export(self,binary):
        if self.active or self.last_result is None:return
        path,_=QFileDialog.getSaveFileName(self,'导出到新文件','','BIN (*.bin)' if binary else 'JSON (*.json)')
        if not path:return
        value=self.last_result
        raw=bytes.fromhex(value['hex']) if binary else json.dumps(value['document'],ensure_ascii=False,indent=2,allow_nan=False).encode('utf-8')
        try:write_outputs({path:raw});self.status.setText('已导出：'+path)
        except (OSError,ValueError) as exc:self.status.setText(str(exc))

    def export_document(self):self.export(False)
    def export_binary(self):self.export(True)

    def use_plain_json(self):
        if self.active or self.last_result is None:return
        result=self.last_result
        if 'json' not in result:
            self.status.setText(result.get('json_unavailable','Matter 请使用带标签和类型的 JSON'));return
        # A sequence's list is not a single CBOR array; keep sequence editing typed.
        if self.sequence.isChecked():self.status.setText('CBOR 序列请使用带类型的 JSON；普通 JSON 编码为单个根项。');return
        text=json.dumps(result['json'],ensure_ascii=False,indent=2,allow_nan=False)
        self.document.setPlainText(text);self.plain.setChecked(True)

    def handoff(self):
        if self.active or self.last_result is None:return
        self.owner.crlf_box.setCurrentText('不加')
        self.owner.checksum_box.setCurrentText('无')
        self.owner._stage_data_for_send(self.last_result['hex'])

    def settings(self):
        return dict(format=self.format.currentText(),sequence=self.sequence.isChecked(),plain=self.plain.isChecked(),data=self.packet.toPlainText(),document=self.document.toPlainText())

    def restore_settings(self,value):
        self.format.setCurrentText(value.get('format','matter'));self.sequence.setChecked(value.get('sequence',False));self.plain.setChecked(value.get('plain',False));self.packet.setPlainText(value.get('data',SAMPLES['matter']));self.document.setPlainText(value.get('document',''));self.invalidate();self.status.setText('已恢复编辑内容；点击编解码更新结果。')
