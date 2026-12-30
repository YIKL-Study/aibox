"""LoRa workbench; offline codec never transmits. Module commands use existing tasks."""
import json
from PySide6.QtWidgets import (QCheckBox,QComboBox,QDoubleSpinBox,QFileDialog,QFormLayout,QHBoxLayout,QLabel,QLineEdit,QPlainTextEdit,QPushButton,QSpinBox,QVBoxLayout,QWidget)
from aibox.ui.workbench_visuals import ToolPageTabs
from aibox.ui.task_page import TaskPage
from aibox.ui.panels import Badge, OutputPanel, Section, highlight, hint, primary, split
from aibox.core.lora import execute
from aibox.core.lorawan import decode,encode

DECODE_SAMPLE='00 04 03 02 01 04 03 02 01 05 04 03 02 05 04 03 02 2d 10 6a 99 0e 12'
BUILD_SAMPLE={'message_type':'JoinRequest','join_eui':'0102030401020304','dev_eui':'0203040502030405','dev_nonce':4141,'mic':'6a990e12'}
FIELD_SAMPLE=[{'name':'temperature_c','offset':0,'type':'i16','endian':'little','scale':0.01},{'name':'battery_mv','offset':2,'type':'u16','endian':'little'}]


class LoRaPage(TaskPage):
    def __init__(self,owner):
        super().__init__();self.owner=owner;self.last_result=None;self.fields={}
        layout = QVBoxLayout(self)
        inputs = Section('LoRa 参数', 'network', 'accent')
        self.tabs = ToolPageTabs()
        inputs.body.addWidget(self.tabs)
        packet=QWidget();form=QFormLayout(packet)
        self.version=QComboBox();self.version.addItems(['1.0.4','1.1']);form.addRow('协议版本',self.version)
        self.encoding=QComboBox();self.encoding.addItems(['hex','base64']);form.addRow('输入格式',self.encoding)
        self.packet=QPlainTextEdit(DECODE_SAMPLE);self.packet.setMaximumHeight(85);form.addRow('PHYPayload',self.packet)
        self.fcnt=QLineEdit();self.fcnt.setPlaceholderText('可选完整 32 位 FCnt；数据帧密钥操作必须填写');form.addRow('完整帧计数',self.fcnt)
        keys=QWidget();keyform=QFormLayout(keys);self.keys={}
        for name,label in [('app_key','AppKey'),('nwk_s_key','NwkSKey'),('app_s_key','AppSKey')]:
            field=QLineEdit();field.setEchoMode(QLineEdit.Password);field.setPlaceholderText('可选 16 字节 HEX，仅保留内存');self.keys[name]=field;keyform.addRow(label,field)
        form.addRow(keys)
        button=primary(QPushButton('解析 / 校验'), 'play');button.clicked.connect(self.decode_packet);form.addRow(button)
        self.tabs.addTab(packet,'解析')
        build=QWidget();form=QFormLayout(build);self.build=QPlainTextEdit(json.dumps(BUILD_SAMPLE,indent=2));form.addRow(QLabel('1.0.4 报文字段 JSON'))
        form.addRow(self.build)
        label=QLabel('密钥使用解析页的内存字段。无密钥时需显式提供已有 MIC；加密载荷需标记 payload_encrypted=true。');label.setWordWrap(True);form.addRow(label)
        button=primary(QPushButton('构建报文（不发送）'), 'edit');button.clicked.connect(self.build_packet);form.addRow(button);self.tabs.addTab(build,'构建')
        air=QWidget();form=QFormLayout(air);self.air_controls={};self._updating_air=False
        for key,label,choices,default in [('region','区域 DR 预设',['custom','EU868','CN470','US915','AU915','AS923'],'custom'),('direction','方向',['uplink','downlink'],'uplink'),('data_rate','区域 DR',[str(i) for i in range(16)],'0'),('sf','扩频因子 SF',[str(i) for i in range(7,13)],'7'),('bandwidth_hz','带宽（Hz）',['125000','250000','500000'],'125000'),('coding_rate','编码率（4 / 此值）',['5','6','7','8'],'5'),('low_data_rate','低速率优化',['auto','on','off'],'auto')]:
            widget=QComboBox();widget.addItems(choices);widget.setCurrentText(default);self.air_controls[key]=widget;form.addRow(label,widget)
        for key,label,low,high,default in [('payload_bytes','完整射频载荷（字节）',0,255,13),('preamble','前导码（符号）',6,65535,8)]:
            widget=QSpinBox();widget.setRange(low,high);widget.setValue(default);self.air_controls[key]=widget;form.addRow(label,widget)
        flags = QHBoxLayout()
        for key,label,default in [('crc','启用 CRC',True),('implicit_header','隐式头',False)]:
            widget=QCheckBox(label);widget.setChecked(default);self.air_controls[key]=widget
            flags.addWidget(widget)
        form.addRow(flags)
        self.air_duty=QDoubleSpinBox();self.air_duty.setRange(0,100);self.air_duty.setDecimals(3);self.air_duty.setSpecialValueText('不计算');self.air_duty.setSuffix(' %');form.addRow('占空比预算',self.air_duty)
        self.airtime=QPlainTextEdit();self.airtime.setReadOnly(True);self.airtime.setMaximumHeight(130)
        for widget in self.air_controls.values():
            if isinstance(widget,QComboBox):widget.currentTextChanged.connect(self.update_airtime)
            elif isinstance(widget,QCheckBox):widget.toggled.connect(self.update_airtime)
            else:widget.valueChanged.connect(self.update_airtime)
        self.air_duty.valueChanged.connect(self.update_airtime);self.update_airtime()
        air_note = hint('载荷包含 LoRaWAN 头和 MIC。区域预设只映射经典 LoRa DR，不检查法规、信道计划、最大载荷或驻留时间。')
        button=primary(QPushButton('计算空中时间'), 'clock');button.clicked.connect(lambda:self.compute('airtime','',self.airtime));form.addRow(button);self.tabs.addTab(air,'空中时间')
        payload=QWidget();form=QFormLayout(payload);self.payload=QLineEdit('29 09 e4 0c');form.addRow('应用负载 HEX',self.payload)
        self.template=QPlainTextEdit(json.dumps(FIELD_SAMPLE,ensure_ascii=False,indent=2));form.addRow(QLabel('字段模板 JSON'));form.addRow(self.template)
        button=primary(QPushButton('解析应用负载'), 'play');button.clicked.connect(self.decode_payload);form.addRow(button);self.tabs.addTab(payload,'负载')
        module=QWidget();form=QFormLayout(module)
        self.port=QComboBox();self.port.setEditable(True)
        from aibox.core.ports import list_ports
        self.port.addItems(list_ports());form.addRow('模块串口',self.port)
        self.baud=QSpinBox();self.baud.setRange(1,10000000);self.baud.setValue(9600);form.addRow('串口波特率',self.baud)
        self.command=QLineEdit('AT');form.addRow('手动 AT / 透明串口数据',self.command)
        self.ending=QComboBox();self.ending.addItems(['CRLF','LF','无']);form.addRow('行尾',self.ending)
        self.expect=QLineEdit('OK');form.addRow('期待回复（留空则采集 0.5 秒）',self.expect)
        self.module_decode=QCheckBox('用应用负载模板解析原始二进制回复');form.addRow(self.module_decode)
        note=QLabel('不猜测模块型号、AT 指令或射频参数。请按模块手册填写；执行复用调试任务的串口占用、释放/恢复、日志和报告。AT 文本回复不等于 LoRaWAN PHYPayload。');note.setWordWrap(True);form.addRow(note)
        button=QPushButton('执行一次模块命令');button.clicked.connect(self.run_module);form.addRow(button);self.tabs.addTab(module,'模块')
        self.output = QPlainTextEdit()
        self.output.setMaximumBlockCount(2000)
        results = OutputPanel('结果', self.output, '解析报文或计算空中时间后，在此查看字段和测量值。')
        self.measurement = Badge('待计算')
        results.head.insertWidget(3, self.measurement)
        air_params = QWidget()
        preview = QVBoxLayout(air_params)
        preview.setContentsMargins(0, 0, 0, 0)
        preview.addWidget(QLabel('当前参数 · JSON'))
        preview.addWidget(self.airtime)
        preview.addWidget(air_note)
        results.body.addWidget(air_params)
        air_params.hide()
        self.tabs.currentChanged.connect(lambda index: air_params.setVisible(self.tabs.widget(index) is air))
        self.export_button = QPushButton('导出当前结果…')
        self.export_button.clicked.connect(self.export)
        self.export_button.setEnabled(False)
        results.body.addWidget(self.export_button)
        layout.addWidget(split(inputs, results, (11, 9)), 1)
        layout.addWidget(hint('LoRaWAN 1.0.4 支持密钥校验与解密，1.1 仅解析结构。离线组帧不会发送，实时接收需外部模块或网关。'))
        for editor in (self.airtime, self.packet, self.build, self.template):
            highlight(editor)
        self.activity_changed.connect(self._controls)

    def _controls(self):
        self.tabs.setEnabled(not self.active)
        self.export_button.setEnabled(not self.active and self.last_result is not None)
        if self.active:
            self.measurement.show_value('处理中', 'accent')

    def update_airtime(self,*args):
        if self._updating_air:return
        from aibox.core.lora import REGION_RATES
        self._updating_air=True
        try:
            c=self.air_controls;region=c['region'].currentText();direction=c['direction'].currentText();custom=region=='custom'
            dr=c['data_rate'];previous=dr.currentText();valid=[str(i) for i in REGION_RATES[region][direction]] if not custom else [str(i) for i in range(16)]
            if [dr.itemText(i) for i in range(dr.count())]!=valid:
                dr.clear();dr.addItems(valid);dr.setCurrentText(previous if previous in valid else valid[0])
            dr.setEnabled(not custom);c['sf'].setEnabled(custom);c['bandwidth_hz'].setEnabled(custom)
            if not custom:
                sf,bw=REGION_RATES[region][direction][int(dr.currentText())];c['sf'].setCurrentText(str(sf));c['bandwidth_hz'].setCurrentText(str(bw))
            params={key:widget.value() for key,widget in c.items() if isinstance(widget,QSpinBox)}
            params.update(region=region,direction=direction,coding_rate=int(c['coding_rate'].currentText()),crc=c['crc'].isChecked(),implicit_header=c['implicit_header'].isChecked(),low_data_rate={'auto':'auto','on':True,'off':False}[c['low_data_rate'].currentText()])
            if custom:params.update(sf=int(c['sf'].currentText()),bandwidth_hz=int(c['bandwidth_hz'].currentText()))
            else:params['data_rate']=int(dr.currentText())
            if self.air_duty.value()>0:params['duty_cycle_percent']=self.air_duty.value()
            self.airtime.setPlainText(json.dumps(params,indent=2))
        finally:self._updating_air=False

    def restore_airtime(self,parameters):
        if not isinstance(parameters,dict):parameters={}
        self._updating_air=True
        try:
            # Restore the requested DR before restricting the list for its region/direction.
            self.air_controls['data_rate'].clear();self.air_controls['data_rate'].addItems([str(i) for i in range(16)])
            for key,widget in self.air_controls.items():
                value=parameters.get(key,{'region':'custom','direction':'uplink','data_rate':0,'sf':7,'bandwidth_hz':125000,'coding_rate':5,'low_data_rate':'auto','payload_bytes':13,'preamble':8,'crc':True,'implicit_header':False}[key])
                if key=='low_data_rate':value='on' if value is True else 'off' if value is False else 'auto'
                if isinstance(widget,QComboBox):widget.setCurrentText(str(value))
                elif isinstance(widget,QCheckBox):widget.setChecked(bool(value))
                else:widget.setValue(value)
            self.air_duty.setValue(parameters.get('duty_cycle_percent',0))
        finally:self._updating_air=False
        self.update_airtime()

    def memory_keys(self):return {name:field.text().strip() for name,field in self.keys.items() if field.text().strip()}

    def start(self,action):
        self.output.clear();self.last_result=None
        self.start_task(action)

    def decode_packet(self):
        if self.active:return
        try:
            data=self.packet.toPlainText();version=self.version.currentText();encoding=self.encoding.currentText();keys=self.memory_keys()
            text=self.fcnt.text().strip()
            try:fcnt=int(text,0) if text else None
            except ValueError:fcnt=int(text,10)
            self.start(lambda:decode(data,encoding,version,fcnt,**keys))
        except (ValueError,TypeError) as exc:self.output.setPlainText(str(exc))

    def build_packet(self):
        if self.active:return
        try:
            params=json.loads(self.build.toPlainText());keys=self.memory_keys()
            self.start(lambda:encode(params,**keys))
        except (ValueError,TypeError) as exc:self.output.setPlainText(str(exc))

    def compute(self,operation,data,editor):
        if self.active:return
        try:
            params=json.loads(editor.toPlainText());self.start(lambda:execute(operation,data,params))
        except (ValueError,TypeError) as exc:self.output.setPlainText(str(exc))

    def decode_payload(self):
        if self.active:return
        try:
            fields=json.loads(self.template.toPlainText());data=self.payload.text();self.start(lambda:execute('payload',data,dict(fields=fields)))
        except (ValueError,TypeError) as exc:self.output.setPlainText(str(exc))

    def run_module(self):
        try:
            if self.active or self.owner._automation_active():raise ValueError('请先停止当前任务')
            if not self.port.currentText().strip() or not self.command.text():raise ValueError('请填写模块串口和待发送数据')
            ending={'CRLF':'\r\n','LF':'\n','无':''}[self.ending.currentText()]
            params=dict(port=self.port.currentText().strip(),baud=self.baud.value(),hex=(self.command.text()+ending).encode().hex(),timeout=3)
            if self.expect.text():params['expect']=self.expect.text()
            else:params['capture_s']=0.5
            steps=[dict(id='exchange',type='serial',params=params)]
            if self.module_decode.isChecked():steps.append(dict(id='decode',type='lora',params=dict(operation='payload',input_from='exchange.reply_hex',parameters=dict(fields=json.loads(self.template.toPlainText())))))
            page=self.owner.automation_page
            page.task_path.clear();page.report_path.clear();page.editor.setPlainText(json.dumps(dict(version=1,name='LoRa 模块串口调试',steps=steps),ensure_ascii=False,indent=2))
            self.owner.tabs.setCurrentWidget(page);page.run()
        except (ValueError,TypeError) as exc:self.output.setPlainText(str(exc))

    def on_result(self,result,error):
        self.measurement.show_result(result, error)
        if error:self.output.setPlainText(error);return
        if 'airtime_ms' in result:
            self.measurement.show_value(f"空中时间 {result['airtime_ms']:.3f} ms", 'violet')
        elif 'bytes' in result:
            self.measurement.show_value(f"{result['bytes']} B", 'rx')
        self.last_result=result;self.output.setPlainText(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False))
        if self.owner._writer:self.owner._writer.push('LORA',json.dumps(result,ensure_ascii=False,allow_nan=False))

    def export(self):
        if self.last_result is None:return
        path,_=QFileDialog.getSaveFileName(self,'导出为新 JSON 文件','','JSON (*.json)')
        if path:
            try:
                from aibox.core.resources import write_outputs
                write_outputs({path:json.dumps(self.last_result,ensure_ascii=False,indent=2).encode()})
            except (ValueError,OSError) as exc:self.output.appendPlainText(str(exc))

    def settings(self):
        from aibox.core.automation import report_data
        def sanitized(editor):
            try:return json.dumps(report_data(json.loads(editor.toPlainText())),ensure_ascii=False,indent=2)
            except ValueError:return ''  # invalid drafts may contain pasted credentials
        return dict(version=self.version.currentText(),encoding=self.encoding.currentText(),packet=self.packet.toPlainText(),fcnt=self.fcnt.text(),build=sanitized(self.build),airtime=sanitized(self.airtime),template=sanitized(self.template),payload=self.payload.text(),port=self.port.currentText(),baud=self.baud.value(),command=self.command.text(),ending=self.ending.currentText(),expect=self.expect.text(),module_decode=self.module_decode.isChecked())

    def restore_settings(self,value):
        self.measurement.show_value('待计算', 'muted')
        self.last_result = None
        self.output.clear()
        self._controls()
        self.version.setCurrentText(value.get('version','1.0.4'));self.encoding.setCurrentText(value.get('encoding','hex'));self.packet.setPlainText(value.get('packet',DECODE_SAMPLE));self.fcnt.setText(value.get('fcnt',''))
        for name,default in [('build',json.dumps(BUILD_SAMPLE,indent=2)),('template',json.dumps(FIELD_SAMPLE,indent=2))]:getattr(self,name).setPlainText(value.get(name,default))
        try:self.restore_airtime(json.loads(value.get('airtime','{}')))
        except (ValueError,TypeError):self.restore_airtime({})
        self.payload.setText(value.get('payload','29 09 e4 0c'));self.port.setCurrentText(value.get('port',''));self.baud.setValue(value.get('baud',9600));self.command.setText(value.get('command','AT'));self.ending.setCurrentText(value.get('ending','CRLF'));self.expect.setText(value.get('expect','OK'));self.module_decode.setChecked(value.get('module_decode',False))
        for field in self.keys.values():field.clear()

    def shutdown(self):
        for field in self.keys.values():field.clear()
        super().shutdown()
