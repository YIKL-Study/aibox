"""工程计算页：统一参数目录，后台计算，结果包含公式和适用条件。"""
import json
import threading

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFormLayout, QHBoxLayout, QLineEdit,
    QPlainTextEdit, QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)
from aibox.core.calculator_catalog import CALCULATORS, parse_parameters
from aibox.ui.panels import Badge, OutputPanel, Section, hint, primary, split

KEY_RESULTS = {
    'uart': (('actual_baud', '波特率', ''), ('error_percent', '误差', '%')),
    'timer': (('actual_frequency_hz', '频率', 'Hz'), ('actual_duty_percent', '占空比', '%')),
    'adc': (('code', 'ADC', ''), ('voltage_v', '电压', 'V'), ('reconstructed_voltage_v', '换算', 'V')),
    'divider': (('vout_v', '输出', 'V'), ('source_current_a', '电流', 'A')),
    'led': (('e24_resistance_ohm', 'E24', 'Ω'), ('actual_branch_current_ma', '支路', 'mA')),
    'rc': (('time_constant_s', '时间常数', 's'), ('cutoff_hz', '截止频率', 'Hz')),
    'battery': (('estimated_hours', '续航', 'h'), ('estimated_days', '折合', '天')),
}

# 将关键结果显示为中文且保留完整结果可复制。
RESULT_LABELS = {
    'model': '外设模型', 'clock_hz': '实际外设时钟（Hz）', 'target_baud': '目标波特率',
    'actual_baud': '实际波特率', 'oversampling': '采样倍数', 'brr': 'BRR（十进制）',
    'brr_hex': 'BRR（十六进制）', 'mantissa': '分频整数部分', 'fraction': '分频小数编码',
    'error_percent': '误差（%）', 'error_ppm': '误差（ppm）',
    'target_frequency_hz': '目标周期频率（Hz）', 'psc': 'PSC', 'arr': 'ARR', 'ccr': 'CCR',
    'pwm_mode': '输出模式', 'actual_frequency_hz': '实际周期频率（Hz）',
    'actual_period_us': '实际周期（μs）', 'frequency_error_percent': '频率误差（%）',
    'target_duty_percent': '目标占空比（%）', 'actual_duty_percent': '实际占空比（%）',
    'duty_error_percentage_points': '占空比误差（百分点）', 'constant_output': '是否为恒定电平',
    'resolution_counts': '每周期计数档位', 'code': 'ADC 码值', 'voltage_v': '电压（V）',
    'input_voltage_v': '输入电压（V）', 'reconstructed_voltage_v': '换算后电压（V）',
    'quantization_error_v': '量化误差（V）', 'bits': '分辨率（位）', 'vref_v': '参考电压（V）',
    'endpoint_step_v': '端点换算步长（V）', 'ideal_lsb_v': '理想 LSB（V）',
    'vout_v': '输出电压（V）', 'source_current_a': '输入电流（A）',
    'rbottom_effective_ohm': '下臂并联负载后的电阻（Ω）', 'rtop_power_w': '上臂耗散（W）',
    'rbottom_power_w': '下臂耗散（W）', 'load_current_a': '负载电流（A）',
    'ideal_resistance_ohm': '理想限流电阻（Ω）', 'e24_resistance_ohm': 'E24 标称电阻（Ω）',
    'actual_branch_current_ma': '每支路实际电流（mA）', 'total_current_ma': '总电流（mA）',
    'resistor_power_w': '每只电阻耗散（W）', 'reference_power_rating_w': '功率额定参考下限（W）',
    'series_count': '每支路串联颗数', 'parallel_branches': '并联支路数',
    'time_constant_s': '时间常数（s）', 'cutoff_hz': '截止频率（Hz）',
    'rise_10_90_s': '10–90% 上升时间（s）', 'settle_1percent_s': '稳定至误差 1% 时间（s）',
    'average_load_current_ma': '平均负载电流（mA）', 'estimated_battery_current_ma': '估算电池电流（mA）',
    'usable_energy_wh': '可用标称能量（Wh）', 'estimated_hours': '估算续航（小时）',
    'estimated_days': '估算续航（天）',
}


class CalculatorsPage(QWidget):
    finished = Signal(object, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._closed = False
        self._thread = None
        self._result = None
        self.fields = {}
        outer = QVBoxLayout(self)
        inputs = Section('计算参数', 'settings', 'violet')
        layout = inputs.body
        self.selector = QComboBox()
        for key, (label, _, _) in CALCULATORS.items():
            self.selector.addItem(label, key)
        layout.addWidget(self.selector)
        self.forms = QStackedWidget()
        for key, (_, _, fields) in CALCULATORS.items():
            page = QWidget()
            form = QFormLayout(page)
            self.fields[key] = {}
            for name, label, default, kind in fields:
                if isinstance(kind, tuple):
                    widget = QComboBox()
                    widget.addItems(kind)
                    widget.setCurrentText(default)
                    widget.currentTextChanged.connect(self._invalidate)
                else:
                    widget = QLineEdit(default)
                    widget.textChanged.connect(self._invalidate)
                self.fields[key][name] = widget
                form.addRow(label, widget)
            self.forms.addWidget(page)
        layout.addWidget(self.forms)
        self.selector.currentIndexChanged.connect(self._select)
        row = QHBoxLayout()
        self.calculate_button = primary(QPushButton('计算'), 'play')
        self.calculate_button.clicked.connect(self.calculate)
        row.addWidget(self.calculate_button)
        self.copy_button = QPushButton('复制参数和结果')
        self.copy_button.setEnabled(False)
        self.copy_button.clicked.connect(self._copy)
        row.addWidget(self.copy_button)
        layout.addWidget(hint('使用外设的实际时钟频率，单位 Hz。计算不会改变设备寄存器。'))
        layout.addLayout(row)
        self.output = QPlainTextEdit()
        results = OutputPanel('结果与公式', self.output, '填写参数后点击计算，查看数值、公式和适用条件。')
        metrics = QHBoxLayout()
        self.metrics = (Badge('—'), Badge('—'))
        for badge in self.metrics:
            metrics.addWidget(badge)
        metrics.addStretch()
        results.body.insertLayout(1, metrics)
        outer.addWidget(split(inputs, results, (9, 11)))
        self.finished.connect(self._finish)
        self._select(0)

    def _select(self, index):
        self.forms.setCurrentIndex(index)
        self._invalidate()

    def _invalidate(self):
        self._result = None
        if hasattr(self, 'copy_button'):
            self.copy_button.setEnabled(False)
        if hasattr(self, 'output'):
            self.output.clear()
            for badge in self.metrics:
                badge.hide()

    def raw_parameters(self, key):
        return {name: widget.currentText() if isinstance(widget, QComboBox) else widget.text() for name, widget in self.fields[key].items()}

    def calculate(self):
        if not self.calculate_button.isEnabled():
            return
        self._invalidate()
        key = self.selector.currentData()
        try:
            params = parse_parameters(key, self.raw_parameters(key))
        except ValueError as exc:
            self.output.setPlainText('输入错误：%s' % exc)
            return
        self.calculate_button.setEnabled(False)
        self.selector.setEnabled(False)
        self.forms.setEnabled(False)
        self.output.setPlainText('正在计算…')

        def work():
            try:
                result, error = dict(calculator=key, parameters=params, result=CALCULATORS[key][1](**params)), ''
                json.dumps(result, allow_nan=False)
            except (ValueError, OverflowError, ZeroDivisionError) as exc:
                result, error = None, str(exc)
            if not self._closed:
                try:
                    self.finished.emit(result, error)
                except RuntimeError:
                    pass
        self._thread = threading.Thread(target=work, daemon=True)
        self._thread.start()

    def _finish(self, result, error):
        if self._closed:
            return
        self.calculate_button.setEnabled(True)
        self.selector.setEnabled(True)
        self.forms.setEnabled(True)
        if error:
            self.output.setPlainText('计算失败：%s' % error)
            return
        self._result = result
        self.copy_button.setEnabled(True)
        values = result['result']
        metrics = [(label, values[key], unit) for key, label, unit in KEY_RESULTS[result['calculator']]
                   if isinstance(values.get(key), (float, int))]
        for badge, (label, value, unit), tone in zip(self.metrics, metrics, ('rx', 'violet')):
            badge.show_value(f'{label} {value:.6g} {unit}'.rstrip(), tone)
            badge.show()
        lines = [CALCULATORS[result['calculator']][0], '']
        for key, value in values.items():
            if key not in ('formula', 'assumptions'):
                text = format(value, '.12g') if isinstance(value, float) else str(value)
                if value is None and key == 'ccr':
                    text = '无需设置，使用强制有效模式'
                elif isinstance(value, bool):
                    text = '是' if value else '否'
                elif key == 'pwm_mode' and value == 'forced_active':
                    text = '强制有效'
                lines.append('%s：%s' % (RESULT_LABELS.get(key, key), text))
        lines.extend(['', '公式：' + values['formula'], '', '适用条件：' + values['assumptions']])
        self.output.setPlainText('\n'.join(lines))

    def _copy(self):
        if self._result is not None:
            QApplication.clipboard().setText(json.dumps(self._result, ensure_ascii=False, indent=2, allow_nan=False))

    def settings(self):
        return dict(selected=self.selector.currentData(), parameters={key: self.raw_parameters(key) for key in CALCULATORS})

    def restore_settings(self, settings):
        if not isinstance(settings, dict):
            return
        parameters = settings.get('parameters', {})
        if isinstance(parameters, dict):
            for key in CALCULATORS:
                values = parameters.get(key, {})
                if not isinstance(values, dict):
                    continue
                for name, widget in self.fields[key].items():
                    value = values.get(name)
                    if not isinstance(value, (str, int, float)):
                        continue
                    if isinstance(widget, QComboBox):
                        if widget.findText(str(value)) >= 0:
                            widget.setCurrentText(str(value))
                    else:
                        widget.setText(str(value))
        index = self.selector.findData(settings.get('selected'))
        if index >= 0:
            self.selector.setCurrentIndex(index)

    def shutdown(self):
        self._closed = True
