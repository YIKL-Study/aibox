"""Offline CAN workbench and timestamp-based local replay."""
import bisect
import json
import math
import time
import weakref
from PySide6.QtCore import Qt, QTimer, QRectF
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QComboBox,QDoubleSpinBox,QFileDialog,QHBoxLayout,QHeaderView,QSplitter,QLineEdit,QPlainTextEdit,QPushButton,QSlider,QTableWidget,QTableWidgetItem,QVBoxLayout,QWidget)
from aibox.core.can_tools import Database, signal_series, execute, filter_frames, load_log, serialize_log
from aibox.core.resources import write_outputs
from aibox.ui.task_page import TaskPage
from aibox.ui.theme import colors
from aibox.ui.panels import Badge, OutputPanel, Section, form, highlight, primary, row, split
from aibox.ui.table_visuals import DataCellDelegate

SAMPLE = {'id':'0x18FEF100','extended':True,'data':'0001020304050607'}


class SignalPlot(QWidget):
    def __init__(self):
        super().__init__();self.points=[];self.cursor=0;self.duration=0;self.title='';self.setMinimumHeight(150)

    def paintEvent(self,event):
        c = colors(self)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), QColor(c['panel']))
        painter.setPen(QColor(c['muted']))
        if not self.points:
            painter.drawText(self.rect(),Qt.AlignCenter,'选择 DBC 信号后显示曲线（横轴：原始时间 / 秒）');return
        points = self.points
        sample_index = bisect.bisect_right(points, self.cursor, key=lambda p: p['time_s']) - 1
        sample = points[sample_index] if sample_index >= 0 else None
        label = f"最近采样 {sample['value']:.6g} {sample.get('unit') or ''}".rstrip() if sample else '尚无采样'
        caption_width = painter.fontMetrics().horizontalAdvance(label) + 12
        painter.drawText(68, 16, painter.fontMetrics().elidedText(
            self.title, Qt.ElideRight, max(0, self.width() - 74 - caption_width)))
        painter.setPen(QColor(c['rx']))
        painter.drawText(self.width() - caption_width, 16, label)
        painter.setPen(QColor(c['muted']))
        right = max(points[-1]['time_s'], self.duration, .001)
        low=min(p['value'] for p in points);high=max(p['value'] for p in points)
        pad=(high-low)*.08 or 1;low-=pad;high+=pad
        box=QRectF(65,22,max(1,self.width()-90),max(1,self.height()-52))
        painter.drawText(3,16,f"{high:.5g}");painter.drawText(3,int(box.bottom()),f"{low:.5g}")
        painter.drawText(int(box.left()),self.height()-5,'0 s')
        painter.drawText(int(box.right())-100,self.height()-5,f'{right:.6g} s')
        painter.setPen(QPen(QColor(c['line'])))
        painter.drawRect(box)
        for i in range(1, 4):
            y = round(box.top() + i * box.height() / 4)
            painter.drawLine(int(box.left()), y, int(box.right()), y)
        def xy(point):return (box.left()+point['time_s']/right*box.width(),box.bottom()-(point['value']-low)/(high-low)*box.height())
        painter.setPen(QPen(QColor(c['rx']),1.5))
        if sample is not None:
            x, y = xy(sample)
            painter.setBrush(QColor(c['rx']))
            painter.drawEllipse(QRectF(x - 3, y - 3, 6, 6))
        stride = max(1, math.ceil(len(points) / 2000))
        plotted = points[::stride]
        if plotted[-1] is not points[-1]:
            plotted.append(points[-1])
        if len(plotted) == 1:
            x, y = xy(plotted[0])
            painter.drawEllipse(QRectF(x - 2, y - 2, 4, 4))
        for a, b in zip(plotted, plotted[1:]):
            x, y = xy(a)
            xx, yy = xy(b)
            painter.drawLine(int(x), int(y), int(xx), int(yy))
        painter.setPen(QPen(QColor(c['error']),1));x=box.left()+self.cursor/right*box.width()
        painter.drawLine(int(x),int(box.top()),int(x),int(box.bottom()))


class FilePicker(QWidget):
    def __init__(self,editor,pattern):
        super().__init__();self.editor=editor;self.pattern=pattern
        row=QHBoxLayout(self);row.setContentsMargins(0,0,0,0);row.addWidget(editor)
        button=QPushButton('选择…');row.addWidget(button);button.clicked.connect(self.choose)

    def choose(self):
        path,_=QFileDialog.getOpenFileName(self,'选择文件',self.editor.text(),self.pattern)
        if path:self.editor.setText(path)


class CANPage(TaskPage):
    def __init__(self,owner):
        super().__init__();self.owner=weakref.proxy(owner);self.frames=[];self.last_result=None;self.position=0
        self.clock=time.monotonic;self._timer=QTimer(self);self._timer.setInterval(30);self._timer.timeout.connect(self.tick)
        layout = QVBoxLayout(self)
        left = Section('报文与信号', 'chip', 'violet', Badge('仅离线', 'muted'))
        self.inputs = QWidget()
        fields = QVBoxLayout(self.inputs)
        fields.setContentsMargins(0, 0, 0, 0)
        self.frame = highlight(QPlainTextEdit(json.dumps(SAMPLE, indent=2)), '输入 CAN 报文 JSON')
        self.frame.setAccessibleName('报文 JSON')
        self.frame_colors = self.frame.highlighter
        fields.addWidget(self.frame, 1)
        inspect = primary(QPushButton('解析报文 / J1939'), 'play')
        inspect.clicked.connect(self.inspect)
        describe = QPushButton('读取 DBC 信号')
        describe.clicked.connect(self.describe)
        fields.addLayout(row(inspect, describe))
        decoder = form()
        self.dbc_path = QLineEdit()
        decoder.addRow('DBC 文件', self.file_row(self.dbc_path, 'DBC (*.dbc)'))
        self.messages = QComboBox()
        self.messages.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.database = None
        decoder.addRow('DBC 消息', self.messages)
        fields.addLayout(decoder)
        decode = QPushButton('DBC 解码')
        decode.clicked.connect(self.decode)
        encode = QPushButton('DBC 编码…')
        encode.clicked.connect(self.encode)
        fields.addLayout(row(decode, encode))
        filters = form()
        self.log_path = QLineEdit()
        filters.addRow('日志文件', self.file_row(self.log_path, 'CAN 日志 (*.log *.jsonl *.txt);;所有文件 (*)'))
        self.format = QComboBox()
        self.format.addItems(['candump', 'jsonl'])
        filters.addRow('日志格式', self.format)
        self.signals = QComboBox()
        self.signals.setEditable(True)
        self.signals.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.signals.addItem('Vehicle.Speed')
        filters.addRow('曲线信号', self.signals)
        self.filter_id = QLineEdit()
        self.filter_id.setPlaceholderText('精确 ID，如 0x123，留空显示全部')
        filters.addRow('ID 筛选', self.filter_id)
        fields.addLayout(filters)
        left.body.addWidget(self.inputs, 1)
        self.load_button = QPushButton('加载日志')
        self.load_button.clicked.connect(self.load)
        self.cancel_button = QPushButton('取消')
        self.cancel_button.clicked.connect(self._cancel.set)
        self.export_button = QPushButton('导出筛选日志…')
        self.export_button.clicked.connect(self.export)
        left.body.addLayout(row(self.load_button, self.cancel_button, self.export_button))

        self.status = Badge('未加载日志')
        replay = Section('日志回放', 'clock', 'rx', self.status)
        self.play_button = QPushButton('播放')
        self.play_button.clicked.connect(self.toggle_play)
        self.speed = QDoubleSpinBox()
        self.speed.setRange(.1, 20)
        self.speed.setValue(1)
        self.speed.setSuffix(' 倍')
        self.speed.valueChanged.connect(self.change_speed)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 10000)
        self.slider.sliderMoved.connect(self.seek)
        replay.body.addLayout(row(self.play_button, self.speed, self.slider))
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(['相对秒', '通道', 'ID', '类型', '数据 HEX'])
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setToolTip('点击报文可暂停并定位到该帧。')
        self.table.cellClicked.connect(self._select_row)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setItemDelegate(DataCellDelegate(
            self.table, mono=(0, 2, 4), badges=(3,),
            columns={0:'muted', 2:'violet', 3:lambda kind: {'FD':'accent', 'RTR':'warn'}.get(kind, 'rx'), 4:'accent'}))
        replay.body.addWidget(self.table, 1)
        self.plot = SignalPlot()
        replay.body.addWidget(self.plot, 1)
        self.output = QPlainTextEdit()
        self.output.setMaximumBlockCount(500)
        results = OutputPanel('解析结果', self.output, '解析报文或载入日志后，查看结果与信号采样。')
        self.output_colors = self.output.highlighter
        details = QSplitter(Qt.Vertical)
        details.setChildrenCollapsible(False)
        details.setHandleWidth(7)
        details.addWidget(replay)
        details.addWidget(results)
        details.setSizes([400, 200])
        layout.addWidget(split(left, details, (2, 3)))
        self.activity_changed.connect(self.update_controls);self.update_controls()

    @property
    def playing(self):return self._timer.isActive()

    def file_row(self,editor,pattern):
        return FilePicker(editor,pattern)

    def update_controls(self):
        self.inputs.setEnabled(not self.active)
        self.speed.setEnabled(not self.active)
        self.load_button.setEnabled(not self.active);self.cancel_button.setEnabled(self.active)
        self.play_button.setEnabled(bool(self.frames) and not self.active)
        self.export_button.setEnabled(bool(self.frames) and not self.active)
        self.slider.setEnabled(bool(self.frames) and not self.active)

    def pause(self):
        self._timer.stop();self.play_button.setText('播放')

    def operation(self,name,parameters):
        if self.active:return
        self.pause()
        self.start_task(lambda:dict(kind='operation',result=execute(name,parameters=parameters)))

    def inspect(self):
        try:self.operation('inspect',{'frame':json.loads(self.frame.toPlainText())})
        except ValueError as exc:self.output.setPlainText(str(exc))

    def decode(self):
        try:self.operation('decode',{'frame':json.loads(self.frame.toPlainText()),'dbc_path':self.dbc_path.text()})
        except ValueError as exc:self.output.setPlainText(str(exc))

    def describe(self):
        self.operation('database',{'dbc_path':self.dbc_path.text()})

    def encode(self):
        if self.active:return
        if self.database is None:
            self.output.setPlainText('请先读取 DBC / 信号列表，再选择消息进行编码');return
        from PySide6.QtWidgets import QInputDialog
        message=next((m for m in (self.database or {}).get('messages',[]) if m['name']==self.messages.currentText()),None)
        if message:
            values={s['name']:s['minimum'] if s['minimum'] is not None and s['minimum']>0 else 0 for s in message['signals']}
            values={s['name']:values[s['name']] for s in message['signals'] if not s['multiplexer_ids'] or values.get(s['multiplexer_signal']) in s['multiplexer_ids']}
            sample={'message':message['name'],'signals':values}
        else:sample={'message':'Vehicle','signals':{'Speed':12.5}}
        text,ok=QInputDialog.getMultiLineText(self,'DBC 编码','JSON：message 与 signals（只填写当前复用分支）',json.dumps(sample,ensure_ascii=False,indent=2))
        if ok:
            try:self.operation('encode',dict(json.loads(text),dbc_path=self.dbc_path.text()))
            except (ValueError,TypeError) as exc:self.output.setPlainText(str(exc))

    def load(self):
        if self.active:return
        self.pause();path=self.log_path.text();format=self.format.currentText();dbc=self.dbc_path.text();signal=self.signals.currentText().strip()
        filters={'id':self.filter_id.text()} if self.filter_id.text().strip() else {}
        def action():
            frames=filter_frames(load_log(path=path,format=format,cancel=self._cancel),filters)
            signals=signal_series(frames,Database(path=dbc),signal,self._cancel) if dbc and signal else None
            return dict(kind='log',frames=frames,signals=signals)
        self.start_task(action)

    def on_result(self,value,error):
        if error:self.output.setPlainText(error);return
        if value['kind']=='log':
            self.frames=value['frames'];self.times=[f['timestamp']-self.frames[0]['timestamp'] for f in self.frames]
            self._table_offset = self._shown_index = -1
            self.position=0;self.plot.title=(value['signals'] or {}).get('signal','');self.plot.points=(value['signals'] or {}).get('points',[]);self.plot.cursor=0;self.plot.duration=self.times[-1] if self.times else 0
            if self.plot.points and self.plot.points[0]['unit']:self.plot.title+=' ('+self.plot.points[0]['unit']+')'
            self.plot.update()
            self.last_result=dict(frames=len(self.frames),table_page_size=500,signal=value['signals'])
            self.show_position()
        else:
            self.last_result=value['result']
            if 'messages' in self.last_result:
                self.database=self.last_result;self.messages.clear();self.signals.clear()
                for message in self.database['messages']:
                    self.messages.addItem(message['name'])
                    for signal in message['signals']:self.signals.addItem(message['name']+'.'+signal['name'])
        shown=self.last_result
        if 'signal' in shown and shown['signal']:
            shown=dict(shown,signal={**shown['signal'],'points':shown['signal']['points'][:10],'preview':True})
        self.output.setPlainText(json.dumps(shown,ensure_ascii=False,indent=2,allow_nan=False))
        if self.owner._writer:self.owner._writer.push('CAN',json.dumps(dict(operation=value['kind'],result=shown),ensure_ascii=False))

    def toggle_play(self):
        if self.playing:self.tick();self.pause();return
        if not self.frames or self.active:return
        if self.position>=self.times[-1]:self.position=0
        self._anchor=self.clock();self._origin=self.position;self._rate=self.speed.value()
        self._timer.start();self.play_button.setText('暂停')

    def tick(self):
        self.position=min(self.times[-1],self._origin+(self.clock()-self._anchor)*self._rate)
        self.show_position()
        if self.position>=self.times[-1]:self.pause()

    def change_speed(self):
        if self.playing:
            self.tick();self._origin=self.position;self._anchor=self.clock();self._rate=self.speed.value()

    def seek(self,value):
        if not self.frames:return
        self.position=self.times[-1]*value/10000
        self._origin=self.position;self._anchor=self.clock();self.show_position()

    def _select_row(self, row, column):
        if self.active or not self.frames:
            return
        self.pause()
        index = self._table_offset + row
        self.position = self.times[index]
        self._shown_index = -1
        # Distinct CAN frames may have an identical timestamp.
        self.show_position(index)

    def show_position(self, index=None):
        if not self.frames:
            self.status.show_value('0 帧', 'muted')
            self.slider.setValue(0)
            return
        if index is None:
            index = max(0, bisect.bisect_right(self.times, self.position) - 1)
        self.status.show_value(f'{index+1}/{len(self.frames)} 帧 · {self.position:.3f} s', 'rx')
        offset=index//500*500
        if self._table_offset!=offset:
            self._table_offset=offset
            window=self.frames[offset:offset+500];self.table.setRowCount(len(window))
            for row,f in enumerate(window):
                values=[f'{self.times[offset+row]:.6f}',f['channel'],f"{f['id']:08X}" if f['extended'] else f"{f['id']:03X}",'FD' if f['fd'] else 'RTR' if f['remote'] else 'CAN',f['data']]
                for col, text in enumerate(values):
                    item = QTableWidgetItem(text)
                    if col == 4:
                        item.setToolTip(text)
                    self.table.setItem(row, col, item)
        self.slider.setValue(round(self.position/self.times[-1]*10000) if self.times[-1] else 0)
        self.plot.cursor = self.position
        self.plot.update()
        if index != self._shown_index:
            self._shown_index = index
            self.table.selectRow(index - self._table_offset)
            self.frame.setPlainText(json.dumps(self.frames[index], ensure_ascii=False, indent=2))

    def export(self):
        if not self.frames or self.active:return
        path,selected=QFileDialog.getSaveFileName(self,'导出到新日志文件','','JSONL (*.jsonl);;candump (*.log)')
        if path:
            frames=list(self.frames);format='jsonl' if selected.startswith('JSONL') else 'candump'
            self.pause();self.start_task(lambda:dict(kind='operation',result=self.write_log(path,frames,format)))

    @staticmethod
    def write_log(path,frames,format):
        write_outputs({path:serialize_log(frames,format).encode('utf-8')});return dict(output=path,frames=len(frames))

    def settings(self):
        return dict(dbc_path=self.dbc_path.text(),log_path=self.log_path.text(),format=self.format.currentText(),signal=self.signals.currentText(),filter_id=self.filter_id.text(),frame=self.frame.toPlainText(),speed=self.speed.value())

    def restore_settings(self,value):
        self.last_result = None
        self.slider.setValue(0)
        self.pause();self.frames=[];self.database=None;self.messages.clear();self.signals.clear();self.table.setRowCount(0);self.plot.points=[];self.plot.update();self.output.clear();self.status.show_value('未加载日志', 'muted')
        for name,key,default in [('dbc_path','dbc_path',''),('log_path','log_path',''),('filter_id','filter_id','')]:getattr(self,name).setText(value.get(key,default))
        self.signals.setEditText(value.get('signal','Vehicle.Speed'))
        self.format.setCurrentText(value.get('format','candump'));self.frame.setPlainText(value.get('frame',json.dumps(SAMPLE,indent=2)));self.speed.setValue(value.get('speed',1));self.update_controls()

    def shutdown(self):
        self.pause();super().shutdown()
