"""Firmware release checklist and one explicitly started unit at a time."""
import json
import weakref
from pathlib import Path
from PySide6.QtWidgets import (QCheckBox,QFileDialog,QLineEdit,QPlainTextEdit,QPushButton,QVBoxLayout,QWidget)
from aibox.core.release_tools import execute,run_unit,read_json
from aibox.ui.task_page import TaskPage
from aibox.ui.panels import Badge, OutputPanel, Section, form, highlight, hint, primary, row, split

EXAMPLE={'version':1,'name':'逐台记录示例（离线，不烧录）','steps':[{'id':'unit','type':'mark','params':{'text':'@unit.serial'}},{'id':'version','type':'mark','params':{'text':'@release.version'}},{'id':'check','type':'assert','params':{'source':'unit.text','op':'eq','value':'@unit.serial'}}]}


class ProductionPage(TaskPage):
    def __init__(self,owner):
        super().__init__();self.owner=weakref.proxy(owner);self.last_result=None;self._ports=[]
        layout = QVBoxLayout(self)
        release = Section('固件清单', 'file', 'tx')
        self.name = QLineEdit('固件发布')
        self.version = QLineEdit('1.0.0')
        self.name.setPlaceholderText('发布名称')
        self.version.setPlaceholderText('固件版本')
        fields = form()
        fields.addRow('名称 / 版本', row(self.name, self.version))
        self.files = highlight(QPlainTextEdit('[]'), '文件 JSON 数组，包含 id、path 和 BIN 地址')
        self.files.setMaximumHeight(98)
        fields.addRow('文件 JSON', self.files)
        add = QPushButton('选择固件并追加…')
        add.clicked.connect(self.choose_files)
        build = QPushButton('生成新清单…')
        build.clicked.connect(self.build_manifest)
        fields.addRow(row(add, build))
        self.manifest = QLineEdit()
        self.manifest.setPlaceholderText('清单文件')
        choose = QPushButton('选择清单…')
        choose.clicked.connect(self.choose_manifest)
        verify = primary(QPushButton('校验清单'), 'activity')
        verify.clicked.connect(self.verify_manifest)
        fields.addRow(row(self.manifest, choose, verify))
        release.body.addLayout(fields)
        inputs = Section('逐台任务', 'workflow', 'violet')
        self.serial = QLineEdit()
        self.serial.setPlaceholderText('输入设备序列号，不自动递增或写入芯片')
        self.report_dir = QLineEdit()
        self.report_dir.setPlaceholderText('默认使用当前日志目录下的 production')
        directory = QPushButton('选择批次目录…')
        directory.clicked.connect(self.choose_directory)
        self.retest = QCheckBox('允许复测已有序列号（保留全部历史）')
        inputs.body.addWidget(self.serial)
        inputs.body.addLayout(row(self.report_dir, directory))
        inputs.body.addWidget(self.retest)
        self.task = highlight(QPlainTextEdit(json.dumps(EXAMPLE, ensure_ascii=False, indent=2)))
        inputs.body.addWidget(self.task, 1)
        load = QPushButton('读取任务…')
        load.clicked.connect(self.choose_task)
        run = primary(QPushButton('运行当前这一台'), 'play')
        run.clicked.connect(self.run)
        self.cancel_button = QPushButton('取消')
        self.cancel_button.clicked.connect(self._cancel.set)
        self.cancel_button.setEnabled(False)
        inputs.body.addLayout(row(load, run, self.cancel_button))
        self.output = QPlainTextEdit()
        self.output.setMaximumBlockCount(1000)
        results = OutputPanel('校验与测试结果', self.output, '清单校验与当前设备的执行结果会显示在这里。')
        self.state = Badge('待操作')
        results.head.insertWidget(3, self.state)
        left = QWidget()
        batch = QVBoxLayout(left)
        batch.setContentsMargins(0, 0, 0, 0)
        batch.addWidget(release)
        batch.addWidget(results, 1)
        layout.addWidget(split(left, inputs), 1)
        layout.addWidget(hint('先校验哈希并保存固件快照，再执行当前任务。默认仅生成离线记录，烧录或版本查询需要显式配置。复测必须勾选，所有尝试都保留报告。'))
        self._editors=[self.name,self.version,self.files,self.manifest,self.serial,self.report_dir,self.retest,self.task]
        for editor in self._editors:
            if isinstance(editor,QLineEdit):editor.textChanged.connect(self.invalidate)
            elif isinstance(editor,QPlainTextEdit):editor.textChanged.connect(self.invalidate)
        self.activity_changed.connect(self.controls)

    def invalidate(self):
        self.last_result = None
        self.state.show_value('待操作', 'muted')
    def base(self):return self.owner._project.path.parent if self.owner._project else Path.cwd()
    def controls(self):
        self.cancel_button.setEnabled(self.active)
        if self.active:
            self.state.show_value('执行中', 'accent')
        for editor in self._editors:editor.setEnabled(not self.active)
        self.owner._modbus_ownership_changed()
        from aibox.core.runtime_info import update_runtime_automation
        update_runtime_automation(dict(active=self.active,ports=self._ports if self.active else [],production=True))
    def choose_files(self):
        if self.active:return
        paths,_=QFileDialog.getOpenFileNames(self,'选择固件','','固件 (*.bin *.hex)')
        if not paths:return
        try:
            items=json.loads(self.files.toPlainText())
            if not isinstance(items,list):raise ValueError('文件 JSON 须为数组')
            existing={i.get('id') for i in items}
            for path in paths:
                number=len(items)+1
                while 'image'+str(number) in existing:number+=1
                ident='image'+str(number);item={'id':ident,'path':path};existing.add(ident)
                if Path(path).suffix.lower()=='.bin':item['address']='0x08000000'
                items.append(item)
            self.files.setPlainText(json.dumps(items,ensure_ascii=False,indent=2))
        except (ValueError,TypeError) as exc:self.output.setPlainText(str(exc))
    def choose_manifest(self):
        if self.active:return
        path,_=QFileDialog.getOpenFileName(self,'选择固件清单','','JSON (*.json)')
        if path:self.manifest.setText(path)
    def choose_directory(self):
        if self.active:return
        path=QFileDialog.getExistingDirectory(self,'选择批次报告目录',self.report_dir.text())
        if path:self.report_dir.setText(path)
    def choose_task(self):
        if self.active:return
        path,_=QFileDialog.getOpenFileName(self,'读取逐台任务','','JSON (*.json)')
        if path:
            try:
                from aibox.core.automation import validate_task
                from aibox.core.workspace import resolve_settings_paths
                doc=read_json(path);validate_task(doc)
                resolved=resolve_settings_paths({'automation':{'document':json.dumps(doc)}},Path(path).parent)
                self.task.setPlainText(resolved['automation']['document'])
            except (OSError,ValueError) as exc:self.output.setPlainText(str(exc))
    def build_manifest(self):
        if self.active:return
        path,_=QFileDialog.getSaveFileName(self,'生成新固件清单','','JSON (*.json)')
        if not path:return
        try:
            params=dict(name=self.name.text(),firmware_version=self.version.text(),files=json.loads(self.files.toPlainText()),output=path);base=self.base();self.manifest.setText(path)
            self.start_task(lambda:execute('build',params,base,self._cancel))
        except ValueError as exc:self.output.setPlainText(str(exc))
    def verify_manifest(self):
        if self.active:return
        path=self.manifest.text();base=self.base();self.start_task(lambda:execute('verify',{'path':path},base,self._cancel))
    def run(self):
        if self.active:return
        try:
            if self.owner._workspace_busy():raise ValueError('请先停止连接、录制、回放与其他后台任务')
            if len(self.task.toPlainText())>1024**2:raise ValueError('任务 JSON 上限 1 MiB')
            task=json.loads(self.task.toPlainText());manifest=self.manifest.text();serial=self.serial.text();directory=self.report_dir.text() or str(Path(self.owner._log_dir)/'production');base=self.base();retest=self.retest.isChecked();writer=self.owner._writer;recorder=self.owner._timeline
            from aibox.core.automation import validate_task
            validate_task(task);self._ports=[str(step.get('params',{}).get('port')) for step in task['steps'] if step['type'] in ('serial','esp','modbus','flash') and step.get('params',{}).get('port')]
            self.last_result=None
            self.start_task(lambda:run_unit(manifest,serial,task,directory,retest,base,self._cancel,writer,recorder))
        except (ValueError,TypeError) as exc:self.output.setPlainText(str(exc))
    def on_result(self,result,error):
        self.state.show_result(result, error)
        self.last_result=result if not error else None;self.output.setPlainText(error or json.dumps(result,ensure_ascii=False,indent=2)[:100000])
    def settings(self):
        from aibox.core.automation import task_settings
        text=self.task.toPlainText()
        try:text=json.dumps(task_settings(json.loads(text)),ensure_ascii=False,indent=2)
        except ValueError:pass
        return dict(name=self.name.text(),version=self.version.text(),files=self.files.toPlainText(),manifest=self.manifest.text(),report_dir=self.report_dir.text(),task=text)
    def restore_settings(self,value):
        for name,default in [('name','固件发布'),('version','1.0.0'),('manifest',''),('report_dir','')]:getattr(self,name).setText(value.get(name,default))
        self.files.setPlainText(value.get('files','[]'));self.task.setPlainText(value.get('task',json.dumps(EXAMPLE,ensure_ascii=False,indent=2)))
        self.serial.clear();self.retest.setChecked(False);self.output.clear();self.last_result=None
