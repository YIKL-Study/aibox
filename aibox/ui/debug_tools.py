"""Finite, cancellable RTT capture and explicit SCPI with shared settings."""
import json
import weakref
from pathlib import Path
from PySide6.QtWidgets import (QComboBox, QFileDialog, QPlainTextEdit, QPushButton, QVBoxLayout)
from aibox.core.debug_tools import execute
from aibox.core.resources import write_outputs
from aibox.ui.task_page import TaskPage
from aibox.ui.panels import Badge, OutputPanel, Section, highlight, hint, primary, row, split

DEFAULTS={
 'scpi':{'host':'127.0.0.1','port':5025,'command':'*IDN?','action':'query','response':'line','timeout':5,'max_bytes':65536},
 'rtt':{'host':'127.0.0.1','port':19021,'seconds':60,'timeout':5,'max_bytes':1048576,'send_hex':''},
 'itm':{'data':'01 48 01 69 01 0a','port':0}}


class DebugPage(TaskPage):
    def __init__(self,owner):
        super().__init__();self.owner=weakref.proxy(owner);self.last_result=None;self.values=dict(DEFAULTS);self.current='scpi'
        layout = QVBoxLayout(self)
        self.mode = QComboBox()
        self.mode.addItems(list(DEFAULTS))
        self.input_panel = Section('SCPI 参数', 'edit', 'violet', self.mode)
        self.parameters = highlight(QPlainTextEdit(json.dumps(DEFAULTS['scpi'], ensure_ascii=False, indent=2)))
        self.input_panel.body.addWidget(self.parameters, 1)
        self.sample_button = QPushButton('恢复本页示例')
        self.sample_button.clicked.connect(self.sample)
        self.choose_button = QPushButton('选择 ITM 二进制…')
        self.choose_button.clicked.connect(self.choose)
        self.execute_button = primary(QPushButton('执行当前操作'), 'play')
        self.execute_button.clicked.connect(self.run)
        self.input_panel.body.addLayout(row(self.sample_button, self.choose_button))
        self.input_panel.body.addWidget(self.execute_button)
        self.output = QPlainTextEdit()
        self.output.setMaximumBlockCount(2000)
        self.view = OutputPanel('仪器响应', self.output, '执行后显示收发记录和处理结果。')
        self.state = Badge('待运行')
        self.view.head.insertWidget(3, self.state)
        self.stop_button = QPushButton('停止 / 取消')
        self.stop_button.clicked.connect(self._cancel.set)
        self.export_button = QPushButton('导出结果…')
        self.export_button.clicked.connect(self.export)
        self.view.body.addLayout(row(self.stop_button, self.export_button))
        self.note = hint('')
        layout.addWidget(split(self.input_panel, self.view, (9, 11)), 1)
        layout.addWidget(self.note)
        self.parameters.textChanged.connect(self.invalidate)
        self.mode.currentTextChanged.connect(self.switch)
        self.progress.connect(self.output.appendPlainText)
        self.activity_changed.connect(self.controls)
        self._page_titles()
        self.controls()

    def _page_titles(self):
        result, note = {
            'scpi': ('仪器响应', '通过 TCP 发送 SCPI 仪器命令。只有明确执行时才发送写操作。'),
            'rtt': ('RTT 收发记录', '连接已启动的 J-Link / OpenOCD RTT TCP 服务。可在参数中指定采集时长和字节上限。'),
            'itm': ('ITM 解析结果', '导入原始 SWO 数据，解析 page 0 stimulus。探头采集配置由外部工具完成。'),
        }[self.current]
        self.input_panel.title.setText(self.current.upper() + ' 参数 · JSON')
        self.view.title.setText(result)
        self.note.setText(note)
        self.choose_button.setVisible(self.current == 'itm')
        self.state.show_value('待运行', 'muted')

    def controls(self):
        self.input_panel.setEnabled(not self.active)
        self.stop_button.setEnabled(self.active)
        self.export_button.setEnabled(not self.active and self.last_result is not None)
        if self.active:
            self.state.show_value('执行中', 'accent')

    def invalidate(self):
        self.last_result = None
        self.export_button.setEnabled(False)
        self.state.show_value('待运行', 'muted')

    def switch(self,mode):
        self.values[self.current]=self.parameters.toPlainText();self.current=mode
        self._page_titles()
        value=self.values.get(mode,DEFAULTS[mode]);self.parameters.setPlainText(value if isinstance(value,str) else json.dumps(value,ensure_ascii=False,indent=2));self.output.clear()
    def sample(self):
        if not self.active:self.parameters.setPlainText(json.dumps(DEFAULTS[self.current],ensure_ascii=False,indent=2))
    def choose(self):
        if self.active:return
        path,_=QFileDialog.getOpenFileName(self,'选择原始 ITM 二进制','','所有文件 (*)')
        if path:self.mode.setCurrentText('itm');self.parameters.setPlainText(json.dumps({'path':path,'port':0},ensure_ascii=False,indent=2))
    def run(self):
        if self.active:return
        if self.owner._automation_active():self.output.setPlainText('请先停止自动化或逐台任务');return
        mode=self.current;text=self.parameters.toPlainText();base=self.owner._project.path.parent if self.owner._project else Path.cwd();writer=self.owner._writer
        self.last_result=None;self.output.clear()
        def logger(direction,raw):
            if writer:writer.push(mode.upper()+'_'+direction,raw.hex(' '))
            self.progress.emit(direction+' '+raw[:256].decode('utf-8',errors='replace')+(' …' if len(raw)>256 else ''))
        def action():
            if len(text)>4*1024**2:raise ValueError('参数过大')
            return execute(mode,json.loads(text),base,self._cancel,logger)
        self.start_task(action)
    def on_result(self,result,error):
        self.state.show_result(result, error)
        if error:self.output.appendPlainText(error);return
        self.last_result=result;shown=dict(result)
        if 'events' in shown:shown['events']=shown['events'][:100];shown['preview_limit']=100
        self.output.appendPlainText(json.dumps(shown,ensure_ascii=False,indent=2)[:100000])
    def export(self):
        if self.active or self.last_result is None:return
        path,_=QFileDialog.getSaveFileName(self,'导出新 JSON 文件','','JSON (*.json)')
        if path:
            try:write_outputs({path:json.dumps(self.last_result,ensure_ascii=False,indent=2,allow_nan=False).encode('utf-8')})
            except (OSError,ValueError) as exc:self.output.appendPlainText(str(exc))
    def settings(self):
        self.values[self.current]=self.parameters.toPlainText()
        return dict(selected=self.current,parameters={k:v if isinstance(v,str) else json.dumps(v,ensure_ascii=False) for k,v in self.values.items()})
    def restore_settings(self,value):
        self.values=dict(DEFAULTS,**value.get('parameters',{}));mode=value.get('selected','scpi')
        if mode not in DEFAULTS:mode='scpi'
        self.current=mode;self.mode.blockSignals(True);self.mode.setCurrentText(mode);self.mode.blockSignals(False)
        self._page_titles()
        v=self.values[mode];self.parameters.setPlainText(v if isinstance(v,str) else json.dumps(v,ensure_ascii=False,indent=2));self.output.clear();self.last_result=None
