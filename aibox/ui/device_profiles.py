"""Explicit project-local profile operations; applying never connects devices."""
import json
import weakref
from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QInputDialog, QLineEdit, QPlainTextEdit, QPushButton,
    QVBoxLayout, QWidget,
)
from aibox.ui.panels import Badge, OutputPanel, Section, form, highlight, hint, primary, row, split
from aibox.ui.workbench_visuals import ToolPageTabs
from aibox.ui.task_page import TaskPage
from aibox.ui.board_profiles import BoardFields
from aibox.core.board_profiles import confirm_port, scan
from aibox.core.device_profiles import device_values


class DeviceProfilesPage(TaskPage):
    def __init__(self,owner):
        super().__init__();self.owner=weakref.proxy(owner);self._project_path=None
        layout = QVBoxLayout(self)
        self.context = hint('请先新建或打开工程')
        layout.addWidget(self.context)
        left = QWidget()
        stack = QVBoxLayout(left)
        stack.setContentsMargins(0, 0, 0, 0)
        self.count = Badge('0 份')
        profile = Section('工程档案', 'folder', 'violet', self.count)
        stack.addWidget(profile)
        self.selected = QComboBox()
        self.selected.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.selected.setPlaceholderText('选择工程内的设备档案')
        self.selected.currentIndexChanged.connect(self.load_selected)
        self.name = QLineEdit()
        self.board = QLineEdit()
        self.notes = QPlainTextEdit()
        self.notes.setMaximumHeight(58)
        fields = form()
        fields.addRow('档案', self.selected)
        fields.addRow('名称', self.name)
        fields.addRow('板卡 / 型号', self.board)
        fields.addRow('说明', self.notes)
        profile.body.addLayout(fields)

        def action(title, callback):
            button = QPushButton(title)
            button.clicked.connect(callback)
            return button

        save = primary(action('保存编辑', self.save), 'edit')
        remove = action('删除所选档案', self.remove)
        remove.setProperty('variant', 'danger')
        profile.body.addLayout(row(save, action('保存当前为新档案…', self.create)))
        profile.body.addLayout(row(action('应用并清空会话视图', self.apply), action('取消活动标记', self.deselect)))
        profile.body.addLayout(row(action('导入…', self.import_file), action('导出所选…', self.export_file), remove))
        self.output = QPlainTextEdit()
        self.output.setMaximumBlockCount(1000)
        results = OutputPanel('操作结果', self.output, '检查关联资源或扫描 USB 后，在这里核对结果。')
        self.status = Badge('待操作')
        results.head.insertWidget(3, self.status)
        stack.addWidget(results, 1)

        config = Section('设备配置', 'chip', 'accent', action('当前参数 → 编辑器', self.capture_current))
        self.editor = highlight(QPlainTextEdit(), '设备配置 JSON，路径以当前工程目录为准')
        self.tabs = ToolPageTabs()
        self.board_fields = BoardFields()
        self.tabs.addTab(self.editor, '设备参数')
        self.tabs.addTab(self.board_fields, '板卡识别与验证')
        config.body.addWidget(self.tabs, 1)
        self.workflow_button = action('生成编译烧录流程…', self.preview_workflow)
        config.body.addLayout(row(action('检查关联资源', self.check), action('载入关联任务', self.load_task),
                                  self.workflow_button))
        self.scan_button = action('扫描 USB', self.scan_usb)
        self.ports = QComboBox()
        self.ports.setPlaceholderText('已连接的串口')
        self.copy_usb = action('读入标识', self.capture_usb)
        self.matches = QComboBox()
        self.matches.setPlaceholderText('匹配的板卡与端口')
        for combo in (self.ports, self.matches):
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(8)
            combo.currentIndexChanged.connect(self._enable_match)
        self.apply_match = action('确认应用所选端口与档案', self.confirm)
        self.activity_changed.connect(self._enable_match)
        config.body.addLayout(row(self.scan_button, self.ports, self.copy_usb))
        config.body.addLayout(row(self.matches, self.apply_match))
        config.body.addWidget(hint('应用已保存的档案会清空会话视图，请先导出录制。连接、发送、烧录和执行任务需要另行操作。'))
        layout.addWidget(split(left, config, (2, 3)), 1)
        self._enable_match()

    def profile_id(self):
        value=self.selected.currentData()
        if not value:raise ValueError('请选择设备档案')
        return value

    def refresh(self,profile_id=None):
        previous=profile_id or self.selected.currentData();project=self.owner._project
        key=str(project.path) if project else None
        if key!=self._project_path:previous=None;self._project_path=key
        blocker=QSignalBlocker(self.selected);self.selected.clear()
        if project:
            catalog=self.owner._device_manager().list()
            for p in catalog['profiles']:self.selected.addItem(p['name']+' ['+p['id']+']',p['id'])
            active=catalog['active'];chosen=previous or active
            index=self.selected.findData(chosen);self.selected.setCurrentIndex(index if index>=0 else 0)
            active_name=next((p['name'] for p in catalog['profiles'] if p['id']==active),'未指定')
            self.context.setText('工程：'+project.name+' · 活动设备：'+active_name)
        else:self.context.setText('请先新建或打开工程')
        count = self.selected.count()
        self.count.show_value(f'{count} 份', 'violet' if count else 'muted')
        del blocker
        self.load_selected()

    def load_selected(self):
        self.output.clear()
        self.status.show_value('待操作', 'muted')
        self.matches.clear()
        self.ports.clear()
        self.board_fields.load({})
        try:
            p=self.owner._device_manager().get(self.profile_id());self.name.setText(p['name']);self.board.setText(p.get('board',''));self.notes.setPlainText(p.get('notes',''));self.board_fields.load(p.get('board_config', {}));self.editor.setPlainText(json.dumps(p['settings'],ensure_ascii=False,indent=2))
        except ValueError:self.name.clear();self.board.clear();self.notes.clear();self.editor.clear()

    def run_action(self,action):
        try:
            if self.active:raise ValueError('请等待资源检查完成')
            value=action()
            if value is not None:
                self.output.setPlainText(json.dumps(value, ensure_ascii=False, indent=2))
                self.status.show_value('已返回', 'accent')
        except (ValueError, TypeError, OSError, KeyError) as exc:
            self.status.show_value('失败', 'error')
            self.output.setPlainText(str(exc))

    def capture_current(self):
        self.run_action(lambda:self.editor.setPlainText(json.dumps(device_values(self.owner._workspace_snapshot()),ensure_ascii=False,indent=2)))

    def create(self):
        name,ok=QInputDialog.getText(self,'保存当前参数为新设备档案','名称')
        if ok:
            def action():
                p=self.owner.device_profile_save(name,board=self.board.text(),notes=self.notes.toPlainText(),board_config=self.board_fields.value());self.refresh(p['id']);return p
            self.run_action(action)

    def save(self):
        self.run_action(lambda:self.owner.device_profile_save(self.name.text(),json.loads(self.editor.toPlainText()),self.profile_id(),self.board.text(),self.notes.toPlainText(),self.board_fields.value()))

    def apply(self):self.run_action(lambda:self.owner.device_profile_apply(self.profile_id()))
    def deselect(self):self.run_action(lambda:self.owner.device_profile_apply(None))
    def remove(self):self.run_action(lambda:self.owner.device_profile_remove(self.profile_id()))
    def preview_workflow(self):
        from aibox.core.board_workflow import workflow
        def preview():
            profile = self.owner._device_manager().get(self.profile_id())
            self.owner.automation_page.preview_board(workflow(profile))
            self.owner.toolbox.open_related('automation')
        self.run_action(preview)

    def load_task(self):self.run_action(lambda:self.owner.device_profile_load_task(self.profile_id()))

    def import_file(self):
        path,_=QFileDialog.getOpenFileName(self,'导入设备档案','','设备档案 (*.device.json);;JSON (*.json)')
        if path:
            def action():
                p=self.owner.device_profile_import(path);self.refresh(p['id']);return p
            self.run_action(action)

    def export_file(self):
        path,_=QFileDialog.getSaveFileName(self,'导出为新档案文件','','设备档案 (*.device.json)')
        if path:self.run_action(lambda:self.owner._device_manager().export_file(self.profile_id(),path))

    def check(self):
        try:
            if self.active:return
            manager=self.owner._device_manager();profile_id=self.profile_id();self.start_task(lambda:manager.check(profile_id))
        except (ValueError, OSError) as exc:
            self.status.show_value('失败', 'error')
            self.output.setPlainText(str(exc))

    def _enable_match(self):
        if self.active:
            self.status.show_value('处理中', 'accent')
        self.apply_match.setEnabled(not self.active and self.matches.currentIndex() >= 0)
        self.scan_button.setEnabled(not self.active)
        self.copy_usb.setEnabled(not self.active and self.ports.currentIndex() >= 0)

    def scan_usb(self):
        if self.active:
            return
        self.matches.clear()
        self.ports.clear()
        profile_id = self.selected.currentData()
        profiles = self.owner._device_manager().catalog()['profiles'] if self.owner._project else []
        self.start_task(lambda: ('scan', profile_id, scan(profiles)))

    def capture_usb(self):
        try:
            self.board_fields.use_usb(self.ports.currentData())
            self.tabs.setCurrentWidget(self.board_fields)
            self.status.show_value('待保存', 'warn')
            self.output.setPlainText('已填入 USB 标识，请核对并保存档案。')
        except ValueError as exc:
            self.status.show_value('失败', 'error')
            self.output.setPlainText(str(exc))

    def confirm(self):
        previous = self.matches.currentData()
        if self.active or not previous:
            return
        current = self.selected.currentData()
        profile_id, device = previous
        profile = self.owner._device_manager().get(profile_id)
        self.start_task(lambda: ('confirm', current, (profile_id, confirm_port(profile, device['port'], device))))

    def on_result(self, result, error):
        if error:
            self.status.show_result(result, error)
            self.matches.clear()
            self.output.setPlainText(error)
            return
        if isinstance(result, dict):
            if 'ok' in result:
                self.status.show_value('正常' if result['ok'] else '需检查', 'ok' if result['ok'] else 'warn')
            else:
                self.status.show_result(result)
            self.output.setPlainText(json.dumps(result, ensure_ascii=False, indent=2))
            return
        operation, profile_id, data = result
        if profile_id != self.selected.currentData():
            self.status.show_value('已切换', 'warn')
            self.output.setPlainText('档案已切换，请重新扫描')
            return
        if operation == 'confirm':
            target, port = data
            try:
                self.owner.device_profile_apply(target, matched_port=port)
                self.refresh(target)
                self.status.show_value('已应用', 'ok')
                self.output.setPlainText(f'已将 {port} 应用于 {self.selected.currentText()}，串口仍关闭。')
            except (ValueError, TypeError, OSError, KeyError) as exc:
                self.status.show_value('失败', 'error')
                self.output.setPlainText(str(exc))
            return
        for device in data['devices']:
            label = device['port'] + ' · ' + (device['serial'] or '无序列号')
            self.ports.addItem(label, device)
            for row in data['matches']:
                if device['port'] in row['ports']:
                    option = f"{row['name']} [{row['profile_id']}] · {label}"
                    self.matches.addItem(option, (row['profile_id'], device))
        self.ports.setCurrentIndex(0 if self.ports.count() == 1 else -1)
        self.matches.setCurrentIndex(0 if self.matches.count() == 1 else -1)
        self._enable_match()
        state = 'missing' if any(m['state'] != 'unconfigured' for m in data['matches']) else 'unconfigured'
        if self.matches.count():
            state = 'matched' if self.matches.count() == 1 else 'ambiguous'
        tips = dict(unconfigured='请选择端口读入标识，保存档案后重新扫描。', missing='没有匹配工程档案的串口。',
                    matched='找到一个候选。核对后点击确认应用，原会话视图将清空。', ambiguous='找到多个候选，请手动选定板卡与端口。')
        self.status.show_value(f'{self.matches.count()} 匹配', 'ok' if state == 'matched' else 'warn')
        self.output.setPlainText(tips[state] + '\n' + json.dumps(data, ensure_ascii=False, indent=2))
