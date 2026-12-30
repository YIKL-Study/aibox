"""Protocol templates, explicit serial handoff and local capture/replay."""
import json
import weakref
from PySide6.QtCore import Qt,QTimer
from PySide6.QtWidgets import (QComboBox,QDoubleSpinBox,QFileDialog,QFormLayout,QHBoxLayout,QHeaderView,QLabel,QLineEdit,QPlainTextEdit,QPushButton,QSlider,QTableWidget,QTableWidgetItem,QVBoxLayout,QWidget)
from aibox.core.protocol import Template,execute,read_text
from aibox.core.protocol_recording import Capture,ReplayClock,dump_records,load_records,replay
from aibox.core.resources import write_outputs
from aibox.ui.task_page import TaskPage
from aibox.ui.panels import Badge, OutputPanel, Section, highlight, hint, primary, split
from aibox.ui.table_visuals import DataCellDelegate
from aibox.ui.theme import set_tone
from aibox.ui.workbench_visuals import ToolPageTabs

SAMPLE={'version':1,'name':'AA55 传感器帧','header':'aa55','footer':'0d0a','length':{'offset':2,'size':1,'endian':'little','adjust':0},'checksum':{'algorithm':'SUM8','start':0},'fields':[{'name':'command','offset':3,'type':'u8','const':1},{'name':'temperature','offset':4,'type':'i16','scale':.01},{'name':'enabled','offset':6,'type':'u8','bit_offset':0,'bit_length':1},{'name':'mode','offset':6,'type':'u8','bit_offset':1,'bit_length':2,'choices':{'0':'idle','1':'run','2':'sleep'}}]}
VALUES={'temperature':23.45,'enabled':1,'mode':'run'}
# Sum: AA+55+0A+01+29+09+03 = 0x13F -> 0x3F.
PACKET='aa 55 0a 01 29 09 03 3f 0d 0a'
CASES=[{'name':'已知传感器帧','data':PACKET,'values':{'temperature':23.45,'enabled':1,'mode':1}}, {'name':'损坏校验','data':PACKET.replace('3f','00'),'expect_error':True}]


class ProtocolPage(TaskPage):
    def __init__(self,owner):
        super().__init__();self.owner=weakref.proxy(owner);self.capture=Capture();self.records=[];self._record_source=[];self.replay_clock=ReplayClock([]);self.decoded=[];self.last_result=None;self._page=-1
        layout = QVBoxLayout(self)
        inputs = Section('协议与报文', 'workflow', 'violet')
        self.tabs = ToolPageTabs()
        inputs.body.addWidget(self.tabs)
        template_page=QWidget();form=QFormLayout(template_page)
        self.template_path=QLineEdit();row=QHBoxLayout();row.addWidget(self.template_path);button=QPushButton('读取模板…');button.clicked.connect(self.import_template);row.addWidget(button);form.addRow('模板文件',row)
        self.template=QPlainTextEdit(json.dumps(SAMPLE,ensure_ascii=False,indent=2));form.addRow(self.template)
        row=QHBoxLayout();button=primary(QPushButton('验证模板'), 'play');button.clicked.connect(self.validate);row.addWidget(button);button=QPushButton('导出为新模板…');button.clicked.connect(self.export_template);row.addWidget(button);form.addRow(row)
        self.tabs.addTab(template_page,'帧模板')
        codec=QWidget();form=QFormLayout(codec);self.packet=QPlainTextEdit(PACKET);self.packet.setMaximumHeight(90);form.addRow('报文 HEX',self.packet)
        self.values=QPlainTextEdit(json.dumps(VALUES,ensure_ascii=False,indent=2));form.addRow('字段 JSON',self.values)
        row=QHBoxLayout()
        for title,callback in [('解码完整帧',self.decode),('解析字节流',self.stream),('按字段组帧',self.encode),('带到串口发送区',self.handoff)]:
            button=QPushButton(title);button.clicked.connect(callback);row.addWidget(button)
            if callback == self.stream:
                form.addRow(row)
                row = QHBoxLayout()
        form.addRow(row);self.tabs.addTab(codec,'编解码 / 组帧')
        cases=QWidget();form=QFormLayout(cases);self.cases=QPlainTextEdit(json.dumps(CASES,ensure_ascii=False,indent=2));form.addRow(self.cases);button=primary(QPushButton('运行全部样例'), 'play');button.clicked.connect(self.test_cases);form.addRow(button);self.tabs.addTab(cases,'样例测试')
        recording=QWidget();form=QFormLayout(recording)
        self.record_path=QLineEdit();row=QHBoxLayout();row.addWidget(self.record_path);button=QPushButton('导入录制…');button.clicked.connect(self.import_recording);row.addWidget(button);form.addRow('录制 JSONL',row)
        self.record_button=QPushButton('开始新录制（替换内存）');self.record_button.clicked.connect(self.toggle_capture)
        self.parse_button=QPushButton('按当前模板解析录制');self.parse_button.clicked.connect(self.parse_recording)
        self.export_button=QPushButton('导出录制为新文件…');self.export_button.clicked.connect(self.export_recording)
        form.addRow(self.record_button)
        row=QHBoxLayout();row.addWidget(self.parse_button);row.addWidget(self.export_button);form.addRow(row)
        label=QLabel('录制当前串口、网络助手/透传、BLE 的原始收发；软件采集时间用于复现间隔，未确认/失败的发送不记为成功 TX。录制保存在内存，请停止后导出。');label.setWordWrap(True);form.addRow(label)
        self.capture_status=QLabel();form.addRow(self.capture_status)
        self.source=QComboBox();self.source.addItems(['全部','serial','tcp','udp','ble','can'])
        self.direction=QComboBox();self.direction.addItems(['全部','RX','TX']);row=QHBoxLayout();row.addWidget(QLabel('回放来源'));row.addWidget(self.source);row.addWidget(QLabel('方向'));row.addWidget(self.direction);form.addRow(row)
        row=QHBoxLayout();self.play_button=QPushButton('播放');self.play_button.clicked.connect(self.toggle_play);row.addWidget(self.play_button)
        self.speed=QDoubleSpinBox();self.speed.setRange(.1,20);self.speed.setValue(1);self.speed.setSuffix(' 倍');self.speed.valueChanged.connect(self.change_speed);row.addWidget(self.speed)
        self.slider=QSlider(Qt.Horizontal);self.slider.setRange(0,10000);self.slider.sliderMoved.connect(self.seek);row.addWidget(self.slider,1)
        self.position_label=QLabel('未加载');row.addWidget(self.position_label);form.addRow(row)
        self.table=QTableWidget(0,5);self.table.setHorizontalHeaderLabels(['相对秒','来源 / 通道','方向','原始 HEX','解码帧']);self.table.setEditTriggers(QTableWidget.NoEditTriggers);self.table.cellClicked.connect(self.show_selected);self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents);self.table.horizontalHeader().setSectionResizeMode(4,QHeaderView.Stretch);form.addRow(self.table)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Interactive)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.horizontalHeader().setMinimumSectionSize(60)
        self.table.verticalHeader().hide()
        self.table.setAlternatingRowColors(True)
        self.table.setItemDelegate(DataCellDelegate(self.table, badges=(2,), mono=(0, 3),
            columns={0:'muted', 2:lambda value:'rx' if value=='RX' else 'tx', 3:'violet', 4:'rx'}))
        self.tabs.addTab(recording, '录制 / 本地回放')
        self.cancel_button = QPushButton('取消后台处理')
        self.cancel_button.clicked.connect(self._cancel.set)
        self.output = QPlainTextEdit()
        self.output.setMaximumBlockCount(1000)
        results = OutputPanel('解析与验证', self.output, '验证模板、解码报文或运行样例后查看结果。选择录制记录可查看完整数据。')
        self.state = Badge('待操作')
        results.head.insertWidget(3, self.state)
        results.body.addWidget(self.cancel_button)
        for editor in (self.template, self.packet, self.values, self.cases):
            highlight(editor)
        layout.addWidget(split(inputs, results, (11, 9)), 1)
        layout.addWidget(hint('回放只更新本地视图。组帧后可以带到串口发送区，实际发送需单独操作。'))
        self.timer = QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self.tick)
        self._displayed_capture = None
        self._displayed_controls = None
        self.activity_changed.connect(self.controls)
        self.controls()

    @property
    def engaged(self):return self.active or self.capture.status()['active'] or self.replay_clock.playing

    def controls(self):
        status = self.capture.status()
        capturing, playing = status['active'], self.replay_clock.playing
        if not self._closed and (capturing or playing):
            if not self.timer.isActive():
                self.timer.start()
        else:
            self.timer.stop()
        if self._displayed_capture != status:
            self._displayed_capture = status
            detail = status['error'] or ('进行中' if capturing else '已停止')
            self.capture_status.setText(f"录制：{status['records']} 块 / {status['bytes']} 字节 · {detail}")
            set_tone(self.capture_status, 'error' if status['error'] else 'ok' if capturing else 'muted')
        state = (self.active, capturing, playing, bool(self.records))
        if self._displayed_controls == state:
            return
        self._displayed_controls = state
        self.play_button.setText('暂停' if playing else '播放')
        locked = self.active or capturing or playing
        for editor in (self.template,self.template_path,self.packet,self.values,self.cases,self.record_path,self.source,self.direction):editor.setEnabled(not locked)
        self.cancel_button.setEnabled(self.active)
        self.record_button.setEnabled(not self.active and not self.replay_clock.playing)
        self.parse_button.setEnabled(not locked);self.export_button.setEnabled(not locked)
        self.play_button.setEnabled(bool(self.records) and not self.active and not capturing)
        self.slider.setEnabled(bool(self.records) and not self.active and not capturing)
        self.record_button.setText('停止录制' if capturing else '开始新录制（替换内存）')

    def start_operation(self,name,data='',parameters=None):
        if self.engaged:return
        try:parameters=dict(parameters or {},template=json.loads(self.template.toPlainText()))
        except (ValueError,TypeError) as exc:self.output.setPlainText(str(exc));return
        self.last_result=None
        self.start_task(lambda:dict(kind='operation',operation=name,result=execute(name,data,parameters,cancel=self._cancel)))

    def validate(self):self.start_operation('validate')
    def decode(self):self.start_operation('decode',self.packet.toPlainText())
    def stream(self):self.start_operation('stream',self.packet.toPlainText())
    def encode(self):
        try:self.start_operation('encode',parameters={'values':json.loads(self.values.toPlainText())})
        except ValueError as exc:self.output.setPlainText(str(exc))
    def test_cases(self):
        try:self.start_operation('test',parameters={'cases':json.loads(self.cases.toPlainText())})
        except ValueError as exc:self.output.setPlainText(str(exc))

    def on_result(self,result,error):
        self.state.show_result(result.get('result') if result else None, error)
        if error:self.last_result=None;self.output.setPlainText(error);return
        if result['kind']=='template':self.template.setPlainText(json.dumps(result['document'],ensure_ascii=False,indent=2));return
        if result['kind']=='replay':
            if result.get('from_file'):
                self.capture.clear();self._record_source=list(result['records'])
            self.records=result['records'];self.decoded=result['result']['frames'];self.replay_clock=ReplayClock(self.records);self.replay_clock.rate(self.speed.value());self._page=-1
            self.by_record={}
            for fr in self.decoded:self.by_record.setdefault(fr['record_index'],[]).append(fr)
            self.show_position();shown={k:v for k,v in result['result'].items() if k!='frames'}
        else:shown=result['result']
        if 'passed' in shown:
            passed = sum(bool(case['passed']) for case in shown['cases'])
            self.state.show_value(f"{passed}/{len(shown['cases'])} 通过", 'ok' if shown['passed'] else 'error')
        elif shown.get('valid'):
            self.state.show_value('模板有效', 'ok')
        elif 'bytes' in shown:
            self.state.show_value(f"{shown['bytes']} B", 'rx')
        self.last_result=shown;self.output.setPlainText(json.dumps(shown,ensure_ascii=False,indent=2,allow_nan=False)[:100000])
        if self.owner._writer:self.owner._writer.push('PROTOCOL',json.dumps(dict(operation=result.get('operation',result['kind']),summary={k:v for k,v in shown.items() if k not in ('frames','fields','cases','template')}),ensure_ascii=False))

    def import_template(self):
        if self.engaged:return
        path,_=QFileDialog.getOpenFileName(self,'读取协议模板',self.template_path.text(),'JSON (*.json)')
        if path:
            self.template_path.setText(path)
            def action():
                document=json.loads(read_text(path));Template(document);return dict(kind='template',document=document)
            self.start_task(action)

    def export_template(self):
        if self.engaged:return
        try:
            document=json.loads(self.template.toPlainText());Template(document)
            path,_=QFileDialog.getSaveFileName(self,'导出为新协议模板','','JSON (*.json)')
            if path:write_outputs({path:json.dumps(document,ensure_ascii=False,indent=2).encode('utf-8')})
        except (ValueError,OSError) as exc:self.output.setPlainText(str(exc))

    def handoff(self):
        if self.engaged:return
        if not isinstance(self.last_result,dict) or 'hex' not in self.last_result:
            self.output.setPlainText('请先成功组帧或解码完整帧');return
        owner=self.owner;owner.send_mode_box.setCurrentText('HEX');owner.crlf_box.setCurrentText('不加');owner.checksum_box.setCurrentText('无');owner.send_input.setPlainText(self.last_result['hex']);owner.toolbox.open_tool('serial')
        owner.statusBar().showMessage('协议帧已带入发送区；已关闭额外行尾和校验，请确认后发送')

    def toggle_capture(self):
        if self.active or self.replay_clock.playing:return
        if self.capture.status()['active']:
            self.capture.stop();self.controls();self.parse_recording();return
        self.records=[];self._record_source=[];self.decoded=[];self.table.setRowCount(0);self.replay_clock=ReplayClock([]);self.capture.start();self.controls()

    def parse_recording(self):
        if self.engaged:return
        try:
            document=json.loads(self.template.toPlainText());records=self.capture.snapshot() if self.capture.status()['records'] else list(self._record_source or self.records)
            filters={}
            if self.source.currentText()!='全部':filters['source']=self.source.currentText()
            if self.direction.currentText()!='全部':filters['direction']=self.direction.currentText()
            selected=[r for r in records if all(r[k]==v for k,v in filters.items())]
            def action():return dict(kind='replay',records=selected,result=replay(Template(document),selected,cancel=self._cancel,return_all=True))
            self.start_task(action)
        except ValueError as exc:self.output.setPlainText(str(exc))

    def import_recording(self):
        if self.engaged:return
        path,_=QFileDialog.getOpenFileName(self,'导入协议录制',self.record_path.text(),'JSONL (*.jsonl);;所有文件 (*)')
        if path:
            self.record_path.setText(path)
            try:document=json.loads(self.template.toPlainText())
            except ValueError as exc:self.output.setPlainText(str(exc));return
            def action():
                records=load_records(read_text(path,8*1024**2),self._cancel)
                return dict(kind='replay',from_file=True,records=records,result=replay(Template(document),records,cancel=self._cancel,return_all=True))
            self.start_task(action)

    def export_recording(self):
        if self.engaged:return
        records=self.capture.snapshot() if self.capture.status()['records'] else list(self._record_source or self.records)
        path,_=QFileDialog.getSaveFileName(self,'导出录制为新文件','','JSONL (*.jsonl)')
        if path:
            def action():write_outputs({path:dump_records(records).encode('utf-8')});return dict(kind='operation',result={'output':path,'records':len(records)})
            self.start_task(action)

    def toggle_play(self):
        if self.active or self.capture.status()['active']:return
        if self.replay_clock.playing:self.replay_clock.pause()
        else:self.replay_clock.play()
        self.controls()

    def change_speed(self):self.replay_clock.rate(self.speed.value())
    def seek(self,value):
        if self.records:self.replay_clock.seek(self.records[-1]['time_s']*value/10000);self.show_position()

    def show_position(self):
        count=self.replay_clock.tick();total=len(self.records);index=count-1
        self.position_label.setText(f'{count}/{total} · {self.replay_clock.position:.3f} s')
        self.play_button.setText('暂停' if self.replay_clock.playing else '播放')
        if not total:return
        duration=self.records[-1]['time_s'];self.slider.setValue(round(self.replay_clock.position/duration*10000) if duration else 0)
        page=max(0,index)//250
        if page!=self._page:
            self._page=page;rows=self.records[page*250:page*250+250];self.table.setRowCount(len(rows))
            for row,r in enumerate(rows):
                summaries=self.by_record.get(page*250+row,[]);text=json.dumps([f['values'] for f in summaries],ensure_ascii=False) if summaries else ''
                values=[f"{r['time_s']:.6f}",r['source']+' / '+r['channel'],r['direction'],r['data'][:100],text[:300]]
                for col,value in enumerate(values):
                    cell = QTableWidgetItem(value)
                    cell.setToolTip(value)
                    self.table.setItem(row,col,cell)
        if index>=0:self.table.selectRow(index%250)
        else:self.table.clearSelection()

    def show_selected(self):
        index=self._page*250+self.table.currentRow()
        if self.table.currentRow()<0 or not 0<=index<len(self.records):return
        frames=self.by_record.get(index,[])
        self.output.setPlainText(json.dumps(dict(record=self.records[index],decoded_total=len(frames),decoded_preview=frames[:20]),ensure_ascii=False,indent=2))

    def tick(self):
        if self._closed:return
        if self.replay_clock.playing:self.show_position()
        self.controls()

    def settings(self):return dict(template_path=self.template_path.text(),record_path=self.record_path.text(),template=self.template.toPlainText(),values=self.values.toPlainText(),cases=self.cases.toPlainText(),packet=self.packet.toPlainText(),speed=self.speed.value())

    def restore_settings(self,value):
        self.state.show_value('待操作', 'muted')
        self.capture.clear();self.records=[];self._record_source=[];self.decoded=[];self.replay_clock=ReplayClock([]);self.table.setRowCount(0);self.output.clear();self.last_result=None
        self.template_path.setText(value.get('template_path',''));self.record_path.setText(value.get('record_path',''))
        for name,default in [('template',json.dumps(SAMPLE,ensure_ascii=False,indent=2)),('values',json.dumps(VALUES,indent=2)),('cases',json.dumps(CASES,ensure_ascii=False,indent=2)),('packet',PACKET)]:getattr(self,name).setPlainText(value.get(name,default))
        self.speed.setValue(value.get('speed',1));self.controls()

    def shutdown(self):self.capture.stop();self.replay_clock.pause();self.timer.stop();super().shutdown()
