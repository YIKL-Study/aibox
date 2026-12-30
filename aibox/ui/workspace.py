"""工程工作区操作。切换前拒绝活动设备/任务，保留全局配置与日志。"""
import copy
import json
import shutil
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QFileDialog, QLabel, QMenu, QSizePolicy, QToolBar, QToolButton, QWidget

from aibox import __author__, __version__
from aibox.core.alert import AlertEngine
from aibox.core.log_writer import LogWriter
from aibox.core.workspace import MemoryStore, Project, ProjectStore, resolve_settings_paths
from aibox.ui.presentation import APP_ICON_PATH
from aibox.ui.workbench_visuals import set_button_icon, ui_icon, refresh_icons


class WorkspaceMixin:
    def _prepare_workspace(self, cfg, writer):
        if isinstance(writer, LogWriter):
            writer.reserve_window()
        self._project = None
        self._global_store = cfg or MemoryStore()
        self._global_writer = writer
        self._global_log_dir = Path(writer.log_dir if writer is not None else 'logs').resolve()
        self._workspace_switching = False
        self._loading_settings = False
        self._project_writer = None
        self._timeline = None
        self._global_timeline = None

    def _setup_workspace_actions(self):
        self._global_timeline = self._make_timeline(self._global_writer, None)
        self._timeline = self._global_timeline
        if isinstance(self._global_store, MemoryStore):
            self._global_store.save(self._workspace_snapshot())
        toolbar = QToolBar('工程工作区', self)
        toolbar.setObjectName('workspaceToolbar')
        toolbar.setMovable(False)
        toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        toolbar.setIconSize(QSize(17, 17))
        toolbar.addWidget(self.toolbox.toggle_sidebar)
        badge = QLabel()
        badge.setPixmap(QIcon(str(APP_ICON_PATH)).pixmap(QSize(26, 26)))
        toolbar.addWidget(badge)
        brand = QLabel('aibox')
        brand.setObjectName('shellBrand')
        brand.setMinimumWidth(70)
        toolbar.addWidget(brand)
        toolbar.addSeparator()
        project_button = QToolButton()
        project_button.setText('工程')
        project_button.setToolTip('新建、打开、导入、导出或关闭工程')
        project_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        set_button_icon(project_button, 'folder')
        project_menu = QMenu(project_button)
        project_button.setMenu(project_menu)
        project_button.setPopupMode(QToolButton.InstantPopup)
        toolbar.addWidget(project_button)
        for title, handler in (
            ('新建工程…', self._new_project_dialog), ('打开工程…', self._open_project_dialog),
            ('保存工程', self._save_project_action), ('关闭工程', self._close_project_action),
            ('导入旧配置…', self._import_legacy_dialog), ('导出工程…', self._export_project_dialog),
        ):
            action = QAction(title, self)
            action.triggered.connect(handler)
            if title == '保存工程':
                action.setProperty('glyph', 'file')
                action.setIcon(ui_icon('file'))
                toolbar.addAction(action)
            else:
                project_menu.addAction(action)
        self.recent_project_menu = QMenu(self)
        self.recent_project_menu.setTitle('最近工程')
        project_menu.addMenu(self.recent_project_menu)
        device_action = QAction(ui_icon('chip'), '设备档案', self)
        device_action.setProperty('glyph', 'chip')
        device_action.triggered.connect(lambda:self.toolbox.open_tool('devices'))
        toolbar.addAction(device_action)
        toolbar.addSeparator()
        self.workspace_label = QLabel()
        self.workspace_label.setTextFormat(Qt.PlainText)
        self.workspace_label.setProperty('muted', True)
        self.workspace_label.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        self.workspace_label.setMinimumWidth(70)
        self.workspace_label.setMaximumWidth(360)
        toolbar.addWidget(self.workspace_label)
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        toolbar.addWidget(spacer)
        toolbar.addWidget(self.toolbox.search_edit)
        toolbar.addWidget(self.toolbox.theme_box)
        self.addToolBar(toolbar)
        refresh_icons(self)
        self._refresh_workspace_label()

    def _workspace_snapshot(self):
        settings = self._collect_settings()
        settings['quick_buttons'] = [button.property('preset') if button.property('preset') is not None else ('AT+GMR' if i == 0 else 'AT+RST' if i == 1 else '') for i, button in enumerate(self.quick_btns)]
        settings['send_history'] = list(self._history)
        return settings

    def _workspace_busy(self):
        if self.fault_panel.active:
            return True
        if self.reconnect.active:
            return True
        if self.shared_connections.links or self.shared_connections.action.active:
            return True
        if self.reports_page.active or self.dual_serial_page.active or self.simulator_page.active:return True
        if self.linux_page.active:
            return True
        if self.stm32_page.active or self.diagnostics_page.active or self.production_page.active or self.debug_page.active or self.codec_page.active or self.devices_page.active or self.protocol_page.engaged or self.analysis_page.active or self.can_page.active or self.can_page.playing or self._serial_closing is not None or self.lora_page.active or self.ble_page.active or self.hid_page.active or self.library_page.active or self.modbus_page.active or self.esp_page.active or self.network_tools_page.active or self.resources_page.active or self._automation_active() or self.timeline_page.active:
            return True
        if self._reader is not None or self._sender is not None or self._flash_busy or self._timer_active:
            return True
        if self._rx_capture is not None or (self._bridge is not None and self._bridge._lock.locked()):
            return True
        if any(task is not None and task.is_alive() for task in (
            self._task_thread, self.data_page._hash_thread, self.firmware_page._thread, self.calculators_page._thread,
        )):
            return True
        if self._assist is not None or self._fwd is not None:
            return True
        if not self.data_page.hash_button.isEnabled() or not self.firmware_page.run_button.isEnabled() or not self.calculators_page.calculate_button.isEnabled():
            return True
        dialog = getattr(self, 'quick_dialog', None)
        return dialog is not None and dialog.isVisible()

    def _refresh_workspace_label(self):
        label = self._project.name if self._project else '未打开工程'
        active=(self._project.data.get('devices',{}).get('active') if self._project else None)
        device=next((p['name'] for p in self._project.data.get('devices',{}).get('profiles',[]) if p['id']==active),'') if self._project else ''
        if device:label+=' / '+device
        self.devices_page.refresh()
        self.workspace_label.setText(label + '  ')
        self.workspace_label.setToolTip('%s\n日志：%s' % (self._project.path if self._project else '全局工作区', self._log_dir))
        self.setWindowTitle('%s — aibox V%s by %s' % (label, __version__, __author__))
        self.recent_project_menu.clear()
        paths = self._global_store.load().get('recent_projects', [])
        if not isinstance(paths, list):
            paths = []
        for path in paths[:10]:
            if isinstance(path, str):
                action = self.recent_project_menu.addAction(path)
                action.triggered.connect(lambda checked=False, target=path: self.open_project(target))
        if not self.recent_project_menu.actions():
            self.recent_project_menu.addAction('暂无工程').setEnabled(False)
        if self.toolbox.current_tool == 'home':
            self.toolbox.refresh_overview()

    def _remember_project(self, path):
        data = self._global_store.load()
        old = data.get('recent_projects', [])
        old = old if isinstance(old, list) else []
        data['recent_projects'] = [str(path)] + [value for value in old if isinstance(value, str) and value != str(path)][:9]
        self._global_store.save(data)

    def _apply_workspace(self, project):
        if self._workspace_switching:
            return False
        self._workspace_switching = True
        candidate_writer = None
        old_store, old_project, old_writer, old_alert = self._cfg, self._project, self._writer, self._alert
        old_timeline = self._timeline
        candidate_timeline = None
        try:
            if self._workspace_busy():
                raise ValueError('请先关闭串口/网络连接、停止定时发送及快捷设置，并等待后台任务完成后切换工程')
            if old_store is None:
                self._global_store.save(self._workspace_snapshot())
            config_path = getattr(self._global_store, 'path', None)
            if project and config_path is not None:
                config_path = Path(config_path)
                backup = config_path.with_suffix(config_path.suffix + '.bak')
                if config_path.exists() and not backup.exists():
                    shutil.copy2(config_path, backup)
            self._save_settings()
            store = ProjectStore(project, self._global_store, self._workspace_defaults) if project else self._global_store
            settings = store.load()
            log_dir = project.log_dir if project else self._global_log_dir
            if project and (log_dir == self._global_log_dir or (old_project and project.path != old_project.path and log_dir == old_project.log_dir)):
                raise ValueError('目标工程日志目录与当前工作区相同，请在工程文件中指定独立 log_dir')
            if project:
                log_dir.mkdir(parents=True, exist_ok=True)
                candidate_writer = LogWriter(log_dir)
                candidate_writer.reserve_window()
                log_dir = candidate_writer.log_dir
            else:
                candidate_writer = self._global_writer
            self._cfg, self._project, self._writer = store, project, candidate_writer
            self._log_dir = str(log_dir)
            candidate_timeline = self._make_timeline(candidate_writer, project) if project else self._global_timeline
            self._timeline = candidate_timeline
            self._alert = AlertEngine(settings.get('alert_rules', []))
            self._reset_workspace_views()
            self._load_settings()
            self._load_quick_presets()
            self._load_history()
            if project:
                self._remember_project(project.path)
            self._project_writer = candidate_writer if project else None
            if old_writer is not None and old_writer is not self._global_writer and old_writer is not candidate_writer:
                old_writer.close()
            if old_timeline is not None and old_timeline is not self._global_timeline and old_timeline is not candidate_timeline:
                old_timeline.close()
            self._refresh_workspace_label()
            self._publish_workspace_runtime()
            if self._timeline is not None:self._timeline.record('workspace', 'open', {'project':project.name if project else None})
            self.statusBar().showMessage('已切换到 %s；连接保持关闭' % (project.name if project else '全局工作区'))
            return True
        except (OSError, ValueError, TypeError, KeyError) as exc:
            if candidate_writer is not None and candidate_writer is not self._global_writer and candidate_writer is not old_writer:
                candidate_writer.close()
            self._cfg, self._project, self._writer, self._alert = old_store, old_project, old_writer, old_alert
            self._timeline = old_timeline
            if candidate_timeline is not None and candidate_timeline is not self._global_timeline and candidate_timeline is not old_timeline:
                candidate_timeline.close()
            self._log_dir = str(old_writer.log_dir if old_writer is not None else self._global_log_dir)
            # 如果尚未改动控件，无需重载；切换失败后尽量恢复原配置。
            if candidate_writer is not None:
                try:
                    self._load_settings()
                    self._load_quick_presets()
                    self._load_history()
                except (OSError, ValueError, TypeError, KeyError):
                    pass
            self.statusBar().showMessage('工程切换失败：%s' % exc)
            return False
        finally:
            self._workspace_switching = False

    def _reset_workspace_views(self):
        self.handle_clear_view()
        self._plot_running = False
        self._plot_options_enabled(True)
        self.plot_edge.setCurrentIndex(0)
        self.plot_level.clear()
        self.plot_channel.clear()
        self.plot_post.setValue(50)
        self.btn_plot_example.setChecked(False)
        self.btn_plot_example.setEnabled(True)
        self.btn_plot_toggle.setText('启动')
        self.handle_plot_clear()
        self._pending_frames.clear()
        self.chk_frame.setChecked(False)
        self._clear_assist()
        self.assist_status_label.show_value('未连接', 'muted')
        self.flash_state.show_value('待操作', 'muted')
        self.flash_log.clear()
        self.flash_progress.reset()
        self.flash_progress.hide()
        self.label_chip_info.clear()
        self.label_chip_info.hide()
        self.frame_state.show_value('已关闭', 'muted')
        if getattr(self, 'quick_dialog', None):
            self.quick_dialog.reject()
        self.send_input.clear()
        self.data_page.byte_input.clear()
        self.firmware_page._image = None
        self.firmware_page._last_output = None
        self.firmware_page.boot_button.setEnabled(False)
        self.firmware_page.probe_button.setEnabled(False)
        self.firmware_page.result.clear()
        self.firmware_page.summary.show_value('待处理', 'muted')
        self.firmware_page.preview_address.clear()
        self._popup_last.clear()
        self._last_rx = self._last_tx = 0
        self.timeline_page.reset()
        self.reports_page.reset()
        self.diagnostics_page.reset()
        self.shared_connections.reset()
        self.terminal_page.reset_display()

    def _publish_workspace_runtime(self):
        from aibox.core.runtime_info import update_runtime_workspace
        catalog=self._project.data.get('devices',{}) if self._project else {}
        active=catalog.get('active');name=next((p['name'] for p in catalog.get('profiles',[]) if p['id']==active),None)
        update_runtime_workspace(self._log_dir,self._project.path if self._project else None,self._project.name if self._project else None,active,name)

    def open_project(self, path):
        try:
            project = Project.open(path)
            if self._project is not None and project.path == self._project.path:
                self.statusBar().showMessage('该工程已打开')
                return True
            return self._apply_workspace(project)
        except (OSError, ValueError, TypeError) as exc:
            self.statusBar().showMessage('打开工程失败：%s' % exc)
            return False

    def create_project(self, path, settings=None):
        if self._workspace_busy():
            self.statusBar().showMessage('请先关闭连接并等待后台任务完成')
            return False
        try:
            snapshot = settings if settings is not None else self._workspace_snapshot()
            root = self._project.path.parent if self._project else Path.cwd()
            snapshot = resolve_settings_paths(snapshot, root)
            name = Path(path).name.removesuffix('.aibox.json').removesuffix('.json')
            project = Project.create(path, name, snapshot)
            return self._apply_workspace(project)
        except (OSError, ValueError, TypeError) as exc:
            self.statusBar().showMessage('新建工程失败：%s' % exc)
            return False

    def _save_project_action(self):
        try:
            self._save_settings()
            self.statusBar().showMessage('工程已保存' if self._project else '全局配置已保存')
        except (OSError, ValueError) as exc:
            self.statusBar().showMessage('保存失败：%s' % exc)

    def _close_project_action(self):
        if self._project is not None:
            return self._apply_workspace(None)
        return True

    def _open_project_dialog(self):
        path, _ = QFileDialog.getOpenFileName(self, '打开工程', '', '工具箱工程 (*.aibox.json);;JSON (*.json)')
        if path:
            self.open_project(path)

    def _new_project_dialog(self):
        path, _ = QFileDialog.getSaveFileName(self, '新建工程（不覆盖已有文件）', '', '工具箱工程 (*.aibox.json)')
        if path:
            if not path.lower().endswith('.json'):
                path += '.aibox.json'
            self.create_project(path)

    def _import_legacy_dialog(self):
        source, _ = QFileDialog.getOpenFileName(self, '导入旧 config.json（保留原文件）', '', 'JSON (*.json)')
        if not source:
            return
        try:
            with open(source, encoding='utf-8') as stream:
                settings = json.load(stream)
            if not isinstance(settings, dict) or 'format' in settings:
                raise ValueError('请选择旧版配置文件；工程文件请使用“打开工程”')
            settings = resolve_settings_paths(settings, Path(source).resolve().parent)
            target, _ = QFileDialog.getSaveFileName(self, '导入为新工程', '', '工具箱工程 (*.aibox.json)')
            if target:
                if not target.lower().endswith('.json'):
                    target += '.aibox.json'
                self.create_project(target, settings)
        except (OSError, ValueError, TypeError) as exc:
            self.statusBar().showMessage('导入失败：%s' % exc)

    def _export_project_dialog(self):
        if self._workspace_busy():
            self.statusBar().showMessage('请先关闭连接并等待后台任务完成')
            return
        path, _ = QFileDialog.getSaveFileName(self, '导出工程配置（不复制固件或日志）', '', '工具箱工程 (*.aibox.json)')
        if not path:
            return
        if not path.lower().endswith('.json'):
            path += '.aibox.json'
        try:
            if self._project:
                self._project.export(path, self._workspace_snapshot())
            else:
                Project.create(path, Path(path).stem, self._workspace_snapshot())
            self.statusBar().showMessage('工程配置已导出；固件和日志未复制')
        except (OSError, ValueError, TypeError) as exc:
            self.statusBar().showMessage('导出失败：%s' % exc)

    def close_workspace_resources(self):
        if self._project_writer is not None:
            self._project_writer.close()
            self._project_writer = None
        if self._timeline is not None and self._timeline is not self._global_timeline:self._timeline.close()
        if self._global_timeline is not None:self._global_timeline.close()

    def _make_timeline(self, writer, project):
        if writer is None or not hasattr(writer, 'event_sink'):return None
        from aibox.core.timeline import EventRecorder
        recorder=EventRecorder(writer.log_dir, project.path if project else None)
        recorder.update_limits(getattr(writer,'_max_total_bytes',None),getattr(writer,'_keep_days',None))
        writer.event_sink=recorder.from_log
        return recorder

    def _device_manager(self):
        if self._project is None:raise ValueError('请先新建或打开工程，再管理设备档案')
        import os
        from aibox.core.device_profiles import DeviceProfiles
        return DeviceProfiles(self._project,owner_pid=os.getpid())

    def _device_idle(self):
        if self._workspace_switching or self._workspace_busy():raise ValueError('请先关闭设备连接，停止录制/播放并等待后台任务完成')

    def device_profile_save(self,name,settings=None,profile_id='',board='',notes='',board_config=None):
        self._device_idle();self._save_settings()
        manager=self._device_manager();profile=manager.save(name,self._workspace_snapshot() if settings is None else settings,profile_id,board,notes,board_config)
        self._device_changed('save',profile['id']);return profile

    def _device_changed(self,action,profile_id=None):
        self._refresh_workspace_label();self._publish_workspace_runtime()
        data=dict(action=action,profile_id=profile_id)
        if self._writer:self._writer.push('DEVICE',json.dumps(data,ensure_ascii=False))
        elif self._timeline:self._timeline.record('device',action,data)

    def device_profile_apply(self,profile_id,matched_port=None):
        from aibox.core.workspace import MemoryStore
        self._device_idle();self._save_settings();manager=self._device_manager()
        snapshot=self._workspace_snapshot();candidate=manager.prepared(profile_id,snapshot,self._workspace_defaults,matched_port) if profile_id else snapshot
        old_store=self._cfg;self._workspace_switching=True
        try:
            self._cfg=MemoryStore(candidate);self._loading_settings=True;self._reset_workspace_views();self._load_settings();self._load_quick_presets();self._load_history()
            applied=self._workspace_snapshot()
            manager.select(profile_id,prepared=applied,matched_port=matched_port)
        except (OSError,ValueError,TypeError,KeyError):
            self._cfg=MemoryStore(snapshot)
            try:self._load_settings();self._load_quick_presets();self._load_history()
            finally:self._cfg=old_store
            raise
        finally:self._cfg=old_store;self._workspace_switching=False;self._loading_settings=False
        self._device_changed('select',profile_id)
        self.statusBar().showMessage('设备配置已恢复，请在对应页面明确连接或运行任务')
        return True

    def device_profile_import(self,path):
        self._device_idle();self._save_settings();value=self._device_manager().import_file(path);self._device_changed('import',value['id']);return value

    def device_profile_remove(self,profile_id):
        self._device_idle();self._save_settings();value=self._device_manager().remove(profile_id);self._device_changed('remove',profile_id);return value

    def device_profile_load_task(self,profile_id):
        self._device_idle();value=self._device_manager().task(profile_id)
        page=self.automation_page;page.task_path.clear();page.report_path.clear();page.editor.setPlainText(json.dumps(value['document'],ensure_ascii=False,indent=2))
        self.toolbox.open_related('automation')
        self.statusBar().showMessage('已载入 '+value['name']+' 的任务，请检查后明确运行')
        return value
