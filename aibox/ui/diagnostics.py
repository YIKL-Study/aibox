import json
import weakref
from PySide6.QtCore import Signal, Qt
from PySide6.QtWidgets import (QDoubleSpinBox, QFileDialog, QGridLayout, QHBoxLayout,
                               QLabel, QLineEdit, QPlainTextEdit, QProgressBar, QPushButton, QVBoxLayout, QWidget)
from aibox.ui.panels import Badge, OutputPanel, Section, hint, primary, row, split
from aibox.core.diagnostics import execute
from aibox.core.resources import write_outputs
from aibox.ui.task_page import TaskPage


class DiagnosticsPage(TaskPage):
    observation = Signal(object)

    def __init__(self,owner):
        super().__init__();self.owner=weakref.proxy(owner);self.last_result=None
        layout = QVBoxLayout(self)
        controls = QWidget()
        stack = QVBoxLayout(controls)
        stack.setContentsMargins(0, 0, 0, 0)
        env = Section('环境与离线自检', 'system')
        self.seconds = QDoubleSpinBox()
        self.seconds.setRange(.05, 600)
        self.seconds.setValue(30)
        self.seconds.setSuffix(' 秒')
        self.environment_button = QPushButton('环境与日志健康')
        self.soak_button = QPushButton('运行离线检查')
        self.cancel_button = QPushButton('取消')
        self.export_button = QPushButton('导出报告…')
        for button, action in ((self.environment_button, self.environment), (self.soak_button, self.soak),
                               (self.cancel_button, self._stop), (self.export_button, self.export)):
            button.clicked.connect(action)
        primary(self.environment_button, 'activity')
        env.body.addLayout(row(self.environment_button, self.export_button))
        env.body.addLayout(row(self.seconds, self.soak_button, self.cancel_button))
        env.body.addWidget(hint('环境自检读取版本和日志状态。离线检查在临时目录模拟负载。'))
        stack.addWidget(env)
        group = Section('板卡长稳', 'clock', 'violet', Badge('只读监测', 'rx'))
        grid = QGridLayout()
        grid.setVerticalSpacing(6)
        group.body.addLayout(grid)
        self.duration, self.silence = QDoubleSpinBox(), QDoubleSpinBox()
        for spin, default in ((self.duration, 3600), (self.silence, 30)):
            spin.setRange(.05, 604800)
            spin.setValue(default)
            spin.setSuffix(' 秒')
        self.boot = QLineEdit('BOOT')
        self.faults = QLineEdit()
        self.faults.setPlaceholderText('留空使用默认关键词，多个以逗号分隔')
        self.ignore_faults = QLineEdit()
        self.ignore_faults.setPlaceholderText('可选，用逗号分隔完整短语，如 error cleared；同一行其他异常仍计入')
        grid.addWidget(QLabel('排除短语'), 3, 0)
        grid.addWidget(self.ignore_faults, 3, 1, 1, 3)
        self.request, self.reply = QLineEdit(), QLineEdit()
        self.request.setPlaceholderText('可选，匹配日志中的 TX')
        self.reply.setPlaceholderText('可选，匹配日志中的 RX')
        for i, (label, field) in enumerate((('监测时长', self.duration), ('静默阈值', self.silence),
                                           ('启动标志', self.boot), ('异常标志', self.faults),
                                           ('请求标志', self.request), ('响应标志', self.reply))):
            r, c = divmod(i, 2)
            grid.addWidget(QLabel(label), r, c * 2)
            grid.addWidget(field, r, c * 2 + 1)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        buttons = QHBoxLayout()
        self.monitor_button = primary(QPushButton('开始监测'), 'play')
        self.monitor_button.clicked.connect(self.monitor)
        self.replay_button = QPushButton('回放日志…')
        self.replay_button.clicked.connect(self.replay)
        self.stop_button = QPushButton('停止并保存')
        self.stop_button.clicked.connect(self._stop)
        for button in (self.monitor_button, self.replay_button, self.stop_button):
            buttons.addWidget(button)
        grid.addLayout(buttons, 4, 0, 1, 4)
        self.meter = QProgressBar()
        self.meter.setRange(0, 1000)
        self.meter.setValue(0)
        self._hint = '请先开启串口日志。监测不会打开端口或发送指令，结果自动保存到 reports。'
        self.summary = QLabel(self._hint)
        self.summary.setWordWrap(True)
        self.summary.setTextFormat(Qt.PlainText)
        grid.addWidget(self.meter, 5, 0, 1, 4)
        grid.addWidget(self.summary, 6, 0, 1, 4)
        group.body.addStretch()
        stack.addWidget(group, 1)
        self.output = QPlainTextEdit()
        results = OutputPanel('诊断报告', self.output, '运行自检或回放日志，在这里查看分项结果和原始数据。')
        self.state = Badge('待检查')
        results.head.insertWidget(3, self.state)
        self.metrics = [Badge('') for _ in range(4)]
        stats = QGridLayout()
        for index, badge in enumerate(self.metrics):
            stats.addWidget(badge, *divmod(index, 2))
            badge.hide()
        results.body.insertLayout(1, stats)
        layout.addWidget(split(controls, results, (6, 5)), 1)
        self.output.setMaximumBlockCount(3000)
        self.observation.connect(self._display)
        self.live_stats = None
        self.monitoring = False
        self.activity_changed.connect(self._controls)
        self._controls()

    def _metrics(self, *values):
        for index, badge in enumerate(self.metrics):
            if index < len(values):
                badge.show_value(*values[index])
                badge.show()
            else:
                badge.hide()

    def _controls(self):
        can_stop = self.active and not self._cancel.is_set()
        self.stop_button.setEnabled(can_stop and self.monitoring)
        self.cancel_button.setEnabled(can_stop and not self.monitoring)
        self.export_button.setEnabled(not self.active and self.last_result is not None)
        for control in (self.environment_button, self.soak_button, self.seconds,
                        self.monitor_button, self.replay_button, self.duration, self.silence,
                        self.boot, self.faults, self.ignore_faults, self.request, self.reply):
            control.setEnabled(not self.active)

    def _stop(self):
        self._cancel.set()
        if self.monitoring:
            self.summary.setText('正在停止并保存报告…')
        self._controls()

    def reset(self):
        self.monitoring = False
        self.last_result = self.live_stats = None
        self.output.clear()
        self._metrics()
        self.state.show_value('待检查', 'muted')
        self.summary.setText(self._hint)
        self.meter.setValue(0)
        self._controls()

    def monitor(self):
        self._observe(None)

    def replay(self):
        path, _ = QFileDialog.getOpenFileName(self, '回放串口日志', str(self.owner._log_dir), '串口日志 (*.log)')
        if path:
            self._observe(path)

    def _observe(self, path):
        from aibox.core.stability import monitor, replay, report_path
        if self.active or self._closed:
            return
        root, writer = self.owner._log_dir, self.owner._writer
        seconds = self.duration.value()
        options = dict(boot=self.boot.text(), silence=self.silence.value(),
                       ignore_faults=[s.strip() for s in self.ignore_faults.text().split(',') if s.strip()],
                       faults=[s.strip() for s in self.faults.text().split(',') if s.strip()] or None,
                       request=self.request.text() or None, reply=self.reply.text() or None,
                       output=report_path(root), cancel=self._cancel)
        self._metrics()
        self.state.show_value('回放中' if path else '监测中', 'accent')
        self.monitoring = True
        self.live_stats = self.last_result = None
        self.meter.setValue(0)
        self.summary.setText('正在回放…' if path else '正在定位最新日志…')
        self.output.clear()

        def work():
            if path:
                return replay(path, **options)
            return monitor(root, seconds=seconds, writer=writer, progress=self.observation.emit, **options)

        self.start_task(work)

    def _display(self, info):
        if self._closed or not self.monitoring or (self._cancel.is_set() and info['status'] == 'running'):
            return
        self.live_stats = info
        latency = info['response_ms']
        response = f"平均响应 {latency['mean']:.1f} ms（{latency['count']} 次）" if latency else '暂无响应样本'
        status = dict(running='监测中', cancelled='已取消', passed='通过', failed='发现异常', inconclusive='证据不足')
        self.state.show_value(status[info['status']], dict(
            running='accent', passed='ok', failed='error', cancelled='warn', inconclusive='warn')[info['status']])
        self._metrics((f"RX {info['rx_records']} 条", 'rx'),
                      (f"异常 {info['faults']}", 'error' if info['faults'] else 'muted'),
                      (f"重复启动 {info['reboots']}", 'warn' if info['reboots'] else 'muted'),
                      (f"掉线 {info['disconnects']}", 'error' if info['disconnects'] else 'muted'))
        self.summary.setText(f"{status[info['status']]} · {info['elapsed_ms']/1000:.1f} 秒 · "
                             f"静默 {info['silences']} · {response}")
        value = info['elapsed_ms'] / self.duration.value()
        self.meter.setValue(1000 if info.get('mode') == 'replay' and info['status'] != 'cancelled'
                            else min(1000, round(value)))


    def environment(self):
        if self.active:return
        self.reset()
        result=execute('environment');writer=self.owner._writer
        result['logging']=writer.health() if writer and hasattr(writer,'health') else None
        result['timeline']=dict(error=self.owner._timeline.error,dropped=self.owner._timeline.dropped) if self.owner._timeline else None
        result['serial']=dict(connected=self.owner._reader is not None,closing=self.owner._serial_closing is not None,pending_tx=self.owner._tx_pending)
        self.on_result(result,'')
    def soak(self):
        if self.active:return
        self.reset()
        if self.owner._workspace_busy():
            self.state.show_value('工作区忙', 'warn')
            self.output.setPlainText('请先停止连接和其他后台操作')
            return
        self.state.show_value('自检中', 'accent')
        seconds=self.seconds.value();self.last_result=None;self.output.setPlainText('离线检查运行中…')
        self.start_task(lambda:execute('soak',seconds,self._cancel))
    def on_result(self,result,error):
        if error:
            self.state.show_result(result, error)
            self._metrics()
        elif 'packages' in result:
            packages = result['packages']
            known = sum(bool(value) for value in packages.values())
            self.state.show_value('已读取', 'accent')
            self._metrics((f"Python {result['python']}", 'accent'),
                          (f"{result['architecture_bits']} 位", 'violet'),
                          (f"版本信息 {known}/{len(packages)}", 'rx' if known == len(packages) else 'warn'),
                          (f"线程 {result['threads']}", 'tx'))
        elif not self.monitoring:
            self.state.show_result(result)
            self._metrics((f"循环 {result.get('cycles', 0)} 次", 'accent'),
                          (f"{result.get('elapsed_s', 0):.2f} 秒", 'violet'),
                          (f"曲线点 {result.get('plot_points', '—')}", 'rx'),
                          (f"录制 {result.get('capture_records', '—')} 条", 'tx'))
        if self.monitoring:
            if error:
                self.live_stats = None
                self.meter.setValue(0)
                self.summary.setText(error)
            else:
                self._display(result)
            self.monitoring = False
        self.last_result=None if error else result
        prefix = ('已保存到 ' + result['report'] + '\n') if result and result.get('report') else ''
        if result and result.get('mode') == 'replay':
            for kind, title in (('faults', '异常'), ('reboots', '重复启动')):
                lines = [str(e['line']) for e in result['events'] if e['kind'] == kind and 'line' in e]
                if lines:
                    prefix += title + '所在日志行（最近 10 条）  ' + '、'.join(lines[-10:]) + '\n'
        self.output.setPlainText(error or prefix + json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False))
        self._controls()
    def export(self):
        if self.active or self.last_result is None:return
        path,_=QFileDialog.getSaveFileName(self,'导出新诊断报告','','JSON (*.json)')
        if path:
            try:write_outputs({path:json.dumps(self.last_result,ensure_ascii=False,indent=2,allow_nan=False).encode('utf-8')})
            except (OSError,ValueError) as exc:self.output.setPlainText(str(exc))
