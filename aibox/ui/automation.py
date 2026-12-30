"""声明式调试任务编辑、运行、取消与报告入口。"""
import json
import threading
from pathlib import Path
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QCheckBox,QFileDialog,QHBoxLayout,QLabel,QLineEdit,QMessageBox,QPlainTextEdit,QPushButton,QVBoxLayout,QTabWidget,QSplitter)
from aibox.core.automation import TaskRunner,load_task,validate_task
from aibox.core.resources import write_outputs
from aibox.ui.task_page import TaskPage
from aibox.ui.data_highlight import DataHighlighter
from aibox.ui.panels import Badge, OutputPanel, Section
from aibox.ui.workbench_visuals import ActionButton, set_button_icon

EXAMPLE={'version':1,'name':'调试任务示例','steps':[{'id':'start','type':'mark','params':{'text':'开始调试'}},{'id':'pause','type':'wait','params':{'seconds':0.1}},{'id':'check','type':'assert','params':{'source':'pause.waited_s','op':'eq','value':0.1}}]}


def _device_steps(document):
    from aibox.core.task_flow import leaves
    for step in leaves(document['steps']):
        if step['type'] == 'production':
            yield from leaves(step['params']['document']['steps'])
        else:
            yield step


def _ssh_target(connection):
    # Display identity only, without command contents, key paths or credential names.
    host = str(connection['host'])
    if ':' in host:
        host = f'[{host}]'
    label = f"{connection['username']}@{host}:{connection.get('port', 22)}"
    return ''.join(c if c.isprintable() and c not in '<>' else f'\\u{ord(c):04x}' for c in label)


class AutomationPage(TaskPage):
    step_arrived=Signal(object)
    def __init__(self,owner):
        super().__init__();self.owner=owner;self.runner_factory=TaskRunner;self._runner=None;self._resume=None;self._ports=[];self.last_report=None
        box = QVBoxLayout(self)
        panes = QSplitter(Qt.Vertical)
        panes.setHandleWidth(8)
        panes.setChildrenCollapsible(False)
        box.addWidget(panes, 1)
        task = Section('任务编排', 'workflow', 'violet')
        panes.addWidget(task)
        layout = task.body
        self.description = QLabel('拖动步骤排序，双击参数值编辑。执行前核对设备与命令，失败后停止，不自动重试。')
        self.description.setWordWrap(True)
        self.description.setProperty('muted', True)
        box.addWidget(self.description)
        self.task_path=QLineEdit();self.task_path.setPlaceholderText('任务文件；相对路径按此文件目录解析，空白时按工程目录')
        choose=QPushButton('打开任务…');choose.clicked.connect(self.choose);save=QPushButton('另存任务…');save.clicked.connect(self.save)
        task.head.addWidget(self.task_path, 5);task.head.addWidget(choose);task.head.addWidget(save)
        set_button_icon(choose, 'folder')
        set_button_icon(save, 'file')
        self.editor=QPlainTextEdit(json.dumps(EXAMPLE,ensure_ascii=False,indent=2))
        self.editor_colors = DataHighlighter(self.editor, json=True)
        from aibox.ui.task_designer import TaskDesigner
        self.designer = TaskDesigner(self.editor)
        self.views = QTabWidget()
        self.views.addTab(self.designer, '步骤编排')
        self.views.addTab(self.editor, '任务 JSON')
        layout.addWidget(self.views, 3)
        self.report_path=QLineEdit();self.report_path.setPlaceholderText('可选新 JSON 报告路径，空白自动生成到当前日志 reports 目录');layout.addWidget(self.report_path)
        self.resume=QCheckBox('结束后恢复原始串口监听（不恢复定时发送/透传）');self.resume.setChecked(True)
        row=QHBoxLayout();self.run_button=ActionButton('运行任务', 'play');self.run_button.clicked.connect(self.run)
        self.check_button = QPushButton('预检任务')
        set_button_icon(self.check_button, 'activity')
        self.check_button.setToolTip('检查参数、引用和本地输入文件。不连接设备，也不执行任何步骤。')
        self.check_button.clicked.connect(self.preflight)
        row.addWidget(self.resume, 1)
        row.addWidget(self.check_button)
        self.cancel_button=QPushButton('取消任务');self.cancel_button.clicked.connect(self.cancel);row.addWidget(self.run_button);row.addWidget(self.cancel_button);layout.addLayout(row)
        self.output = QPlainTextEdit()
        self.output.setMaximumBlockCount(1000)
        results = OutputPanel('执行记录', self.output, '预检或运行任务后显示步骤、耗时和结果。')
        self.output_colors = self.output.highlighter
        self.state = Badge('待操作')
        results.head.insertWidget(3, self.state)
        panes.addWidget(results)
        panes.setSizes([338, 175])
        self._preview = False
        self.editor.textChanged.connect(self._invalidate_preview)
        self.step_arrived.connect(self.designer.show_event)
        self.step_arrived.connect(lambda event:self.output.appendPlainText(json.dumps(event,ensure_ascii=False)))
        self.activity_changed.connect(self._controls);self._controls()

    def _invalidate_preview(self):
        if not self.active:
            self.state.show_value('待操作', 'muted')
        if self._preview:
            self._preview = False
            self.output.setPlainText('任务已编辑，之前的预览已失效。运行前请核对最新参数。')

    def preview_board(self, document):
        if self.active:
            raise ValueError('请等待当前任务结束')
        validate_task(document, allow_bindings=False)
        self.task_path.clear()
        self.report_path.clear()
        self.last_report = None
        self.editor.setPlainText(json.dumps(document, ensure_ascii=False, indent=2))
        self.views.setCurrentIndex(0)
        self._preview = True
        build, flash, _, version = [s['params'] for s in document['steps']]
        from aibox.core.serial_params import framing
        fmt = framing(version.get('serial_params', {}))
        parity = f"{fmt['databits']}{fmt['parity']}{fmt['stopbits']}"
        mode = '整行' if version.get('match') == 'line' else '包含'
        ending = version.get('ending', 'crlf' if version.get('crlf') else 'none').upper()
        reset = '读回校验后复位并监听' if flash['startup']['reset'] else '传输完成后监听，未读回校验'
        self.output.setPlainText(
            f"预览 · 尚未执行。运行将调用工程构建脚本并写入目标板。\n"
            f"{build['parameters'].get('project_dir')} → {build['artifact']} · {flash['backend']} · {reset}\n"
            f"{version['port']} @ {version['baud']} {parity} · {mode}匹配 · 启动标志 {flash['startup']['expect']} · "
            f"发送 {version['text']} + {ending}，期望 {version['expect']}")

    def choose(self):
        if self.active:return
        path,_=QFileDialog.getOpenFileName(self,'打开调试任务','','JSON (*.json)')
        if path:
            try:document=load_task(path);self.editor.setPlainText(json.dumps(document,ensure_ascii=False,indent=2));self.task_path.setText(path)
            except (OSError,ValueError) as exc:self.output.setPlainText(str(exc))

    def save(self):
        if self.active:return
        path,_=QFileDialog.getSaveFileName(self,'保存为新任务文件','','JSON (*.json)')
        if path:
            try:
                self.designer.check_fields()
                document=json.loads(self.editor.toPlainText());validate_task(document)
                if not Path(path).suffix:path+='.json'
                write_outputs({Path(path):json.dumps(document,ensure_ascii=False,indent=2).encode()});self.task_path.setText(path)
            except (OSError,ValueError) as exc:self.output.setPlainText(str(exc))

    def _check_task_ownership(self, steps):
        owner = self.owner
        pages = (owner.production_page, owner.debug_page, owner.lora_page, owner.ble_page, owner.hid_page,
                 owner.modbus_page, owner.esp_page, owner.network_tools_page, owner.resources_page)
        if (self._closed or self.active or owner._workspace_switching or owner._flash_busy
                or owner._assist is not None or any(page.active for page in pages)):
            raise ValueError('请先停止其他设备连接或后台任务')
        if owner._bridge is not None and owner._bridge._lock.locked():
            raise ValueError('AI 命令桥正在处理请求')
        if owner.stm32_page.gdb.active and any(
                step['type'] in ('gdb', 'flash')
                or (step['type'] == 'build' and step.get('params', {}).get('operation') == 'run')
                for step in steps):
            raise ValueError('当前 GDB 调试尚未结束，不能同时启动其他调试、编译或烧录任务。')

    def _confirm_devices(self, document):
        steps = list(_device_steps(document))
        self._check_task_ownership(steps)
        link = self.owner.linux_page.shared_link
        if link is None:
            return True
        targets = dict.fromkeys(_ssh_target(step['params']['connection'])
                                for step in steps if step['type'] == 'linux')
        if not targets:
            return True
        names = list(targets)
        summary = '\n'.join(names[:6])
        if len(names) > 6:
            summary += f'\n另有 {len(names) - 6} 个目标，请在任务 JSON 中核对。'
        answer = QMessageBox.question(
            self, '核对任务的 SSH 目标',
            f'本窗口绑定的共享 SSH 为 {_ssh_target(link.status())}。\n'
            '任务将按配方另建 SSH 连接，不会复用共享连接。\n'
            f'{summary}\n\n确认使用配方中的连接配置运行任务吗？',
            QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
        if answer != QMessageBox.Yes or self.owner.linux_page.shared_link is not link:
            return False
        # The modal dialog pumps Qt events. A pending attachment can finish while it is open.
        self._check_task_ownership(steps)
        return True

    def _base_dir(self):
        if self.task_path.text().strip():
            return Path(self.task_path.text()).resolve().parent
        return self.owner._project.path.parent if self.owner._project else Path.cwd()

    def preflight(self):
        if self.active or self._closed:
            return
        try:
            self.designer.check_fields()
            document = json.loads(self.editor.toPlainText())
            base = self._base_dir()
        except (OSError, ValueError, TypeError) as exc:
            self.output.setPlainText(str(exc))
            return
        self._ports = []
        self._runner = self._resume = self.last_report = None
        self.output.setPlainText('正在检查任务和本地输入文件…')

        def work():
            from aibox.core.task_preflight import preflight
            preflight(document, base, self._cancel)
            from aibox.core.task_flow import max_steps
            return dict(preflight=max_steps(document['steps']))

        self.start_task(work)

    def run(self):
        if self.active:return
        try:
            self.designer.check_fields()
            document=json.loads(self.editor.toPlainText());validate_task(document, allow_bindings=False);owner=self.owner
            if not self._confirm_devices(document):
                self.output.setPlainText('已取消，未运行任务。')
                return
            self._resume=None
            linux_only=any(step['type']=='linux' for step in document['steps']) and all(step['type'] in ('linux','wait','mark','assert') for step in document['steps'])
            passive = any(s['type'] == 'monitor' for s in document['steps']) and all(
                s['type'] in ('monitor', 'mark', 'wait', 'assert', 'snapshot') for s in document['steps'])
            simulated = 'simulation' in document
            if getattr(owner, 'reconnect', None) and owner.reconnect.active and not (linux_only or passive or simulated):
                raise ValueError('请先取消串口重连')
            self._ports = [] if simulated else [str(step['params']['port']) for step in _device_steps(document)
                if step['type'] in ('serial', 'esp', 'modbus', 'flash') and step.get('params', {}).get('port')]
            for port in set(self._ports):
                conflict = owner.serial_conflict(port, allow_main=True)
                if conflict:
                    raise ValueError(conflict)
            if owner._reader is not None and not (linux_only or passive or simulated):
                if self.resume.isChecked():self._resume={key:widget.currentText() for key,widget in (('port',owner.port_box),('baud',owner.baud_box),('data',owner.databits_box),('stop',owner.stopbits_box),('parity',owner.parity_box))}
                owner.handle_close()
            base=self._base_dir()
            self._runner=self.runner_factory(owner._log_dir,base,recorder=owner._timeline,writer=owner._writer,cancel=self._cancel,on_step=self.step_arrived.emit)
            self._preview = False
            report=self.report_path.text().strip() or None;self.output.clear();self.last_report=None
            from aibox.core.collaboration import run_tracked, task_activity
            from uuid import uuid4
            self.activity_id = uuid4().hex
            project = owner._project.path if owner._project else None
            directory = owner._log_dir
            def work():
                if not simulated:
                    owner.wait_serial_release(self._cancel)
                activity = task_activity('gui', document, directory, job_id=self.activity_id, project=project)
                return run_tracked(self._runner, document, report, activity)
            self.start_task(work)
        except (OSError,ValueError,TypeError) as exc:self.output.setPlainText(str(exc))

    def cancel(self):
        self._cancel.set()
        if self._runner:threading.Thread(target=self._runner.cancel,daemon=True).start()

    def _controls(self):
        if self.active:
            self.state.show_value('运行中' if self._runner else '预检中', 'accent')
        self.check_button.setEnabled(not self.active)
        self.designer.setEnabled(not self.active)
        self.run_button.setEnabled(not self.active);self.cancel_button.setEnabled(self.active);self.editor.setEnabled(not self.active);self.task_path.setEnabled(not self.active);self.report_path.setEnabled(not self.active)
        self.owner._modbus_ownership_changed()
        from aibox.core.runtime_info import update_runtime_automation
        update_runtime_automation(dict(active=self.active,ports=self._ports))

    def on_result(self,result,error):
        self._controls()
        self.state.show_result(result, error)
        if error:self.output.appendPlainText(error)
        elif 'preflight' in result:
            if self._cancel.is_set():
                self.state.show_value('已取消', 'warn')
            else:
                self.state.show_value(f"预检通过 · {result['preflight']} 步", 'ok')
            self._preview = True
            self.output.setPlainText('已取消预检。' if self._cancel.is_set() else
                f"预检通过 · 最多执行 {result['preflight']} 个步骤。未连接设备或执行任务，动态产物将在运行时复核。")
        else:self.last_report=result['report'];self.output.appendPlainText(json.dumps(result,ensure_ascii=False,indent=2))
        if self._resume:
            for key,widget in (('port',self.owner.port_box),('baud',self.owner.baud_box),('data',self.owner.databits_box),('stop',self.owner.stopbits_box),('parity',self.owner.parity_box)):widget.setCurrentText(self._resume[key])
            self._resume=None;self.owner.handle_open()

    def settings(self):
        text=self.editor.toPlainText()
        try:
            from aibox.core.automation import task_settings
            text=json.dumps(task_settings(json.loads(text)),ensure_ascii=False,indent=2)
        except ValueError:pass
        return dict(task_path=self.task_path.text(),report_path=self.report_path.text(),document=text,resume=self.resume.isChecked())
    def restore_settings(self,settings):
        if self.active:return
        settings=settings if isinstance(settings,dict) else {};self.task_path.setText(str(settings.get('task_path','')));self.report_path.setText(str(settings.get('report_path','')))
        self.editor.setPlainText(str(settings.get('document',json.dumps(EXAMPLE,ensure_ascii=False,indent=2))));self.resume.setChecked(bool(settings.get('resume',True)));self.output.clear();self.last_report=None
    def shutdown(self):
        self.cancel();super().shutdown()
