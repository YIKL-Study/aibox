"""工程计算参数目录，供 GUI 和 CLI 共用单位、默认值和选项。"""
from aibox.core import calculators as calc

# 字段：参数名、中文标签、默认值、类型或选项列表。
CALCULATORS = {
    'uart': ('波特率 / USART', calc.uart, [
        ('model', '外设模型', 'STM32F1-USART', calc.UART_MODELS),
        ('clock_hz', 'USART 实际外设时钟（Hz）', '72000000', float),
        ('baud', '目标波特率（bps）', '115200', float),
        ('oversampling', '采样倍数', '16', ('16', '8')),
    ]),
    'timer': ('定时器 / PWM', calc.timer, [
        ('model', '定时器模型', 'STM32F1-TIM16', tuple(calc.TIMER_MODELS)),
        ('clock_hz', 'TIM 实际时钟（Hz，注意 APB 倍频）', '72000000', float),
        ('frequency_hz', '目标周期频率（Hz）', '1000', float),
        ('duty_percent', '目标占空比（%）', '50', float),
    ]),
    'adc': ('ADC 电压', calc.adc, [
        ('vref_v', '参考电压（V）', '3.3', float),
        ('bits', '分辨率（位）', '12', int),
        ('mode', '换算方向', 'code', ('code', 'voltage')),
        ('value', '码值或电压（V），对应所选方向', '2048', float),
    ]),
    'divider': ('电阻分压', calc.divider, [
        ('vin_v', '输入电压（V）', '12', float),
        ('rtop_ohm', '上臂电阻（Ω）', '10000', float),
        ('rbottom_ohm', '下臂电阻（Ω）', '2000', float),
        ('load_ohm', '负载电阻（Ω，可选，空白表示无负载）', '', float),
    ]),
    'led': ('LED 限流', calc.led, [
        ('supply_v', '供电电压（V）', '5', float),
        ('forward_v', '单颗 LED 正向压降（V）', '2', float),
        ('current_ma', '每支路目标电流（mA）', '10', float),
        ('series', '每支路串联颗数', '1', int),
        ('parallel', '并联支路数（各自限流）', '1', int),
    ]),
    'rc': ('RC 滤波 / 时间常数', calc.rc, [
        ('resistance_ohm', '电阻（Ω）', '1000', float),
        ('capacitance_nf', '电容（nF）', '100', float),
    ]),
    'battery': ('电池续航', calc.battery, [
        ('capacity_mah', '标称容量（mAh）', '2000', float),
        ('battery_v', '电池标称电压（V）', '3.7', float),
        ('load_v', '负载供电电压（V）', '3.3', float),
        ('active_ma', '活动电流（mA，负载侧）', '100', float),
        ('sleep_ma', '休眠电流（mA，负载侧）', '0.1', float),
        ('active_percent', '活动时间占比（%）', '10', float),
        ('usable_percent', '可用容量（%）', '80', float),
        ('efficiency_percent', '转换效率（%）', '90', float),
    ]),
}


def parse_parameters(key, raw):
    values = {}
    for name, label, default, kind in CALCULATORS[key][2]:
        value = str(raw.get(name, default)).strip()
        if name == 'load_ohm' and not value:
            values[name] = None
            continue
        try:
            if isinstance(kind, tuple):
                if value not in kind:
                    raise ValueError('选项无效')
                values[name] = int(value) if name == 'oversampling' else value
            else:
                values[name] = kind(value)
        except (ValueError, OverflowError) as exc:
            raise ValueError('%s：请输入有效数值或选项' % label) from exc
    return values

# V2.8 hardware estimates reuse the same GUI/CLI parameter catalog.
from aibox.core import hardware_calculators as hw
CALCULATORS.update({
 'pcb_trace':('PCB 走线 / IPC-2221 估算',hw.pcb_trace,[('current_a','电流（A）','1',float),('rise_c','允许温升（°C）','10',float),('copper_um','铜厚（μm）','35',float),('length_mm','长度（mm）','100',float),('layer','铜层','external',('external','internal')),('ambient_c','环境温度（°C）','25',float)]),
 'via':('过孔电阻 / 电流密度',hw.via,[('drill_mm','成品孔径（mm）','.3',float),('plating_um','孔铜厚（μm）','25',float),('length_mm','孔长（mm）','1.6',float),('current_a','电流（A）','1',float)]),
 'resistor':('电阻标识 / 色环',hw.resistor,[('code','标识（色环用英文空格分隔）','103',str),('encoding','编码','smd',('smd','eia96','colors'))]),
 'filter_response':('一阶 RC / RL 频率响应',hw.filter_response,[('topology','拓扑','rc-lowpass',('rc-lowpass','rc-highpass','rl-lowpass','rl-highpass')),('resistance_ohm','电阻（Ω）','1000',float),('capacitance_nf','电容（nF，仅 RC）','100',float),('inductance_mh','电感（mH，仅 RL）','10',float),('frequency_hz','分析频率（Hz）','1000',float)]),
 'ldo':('LDO 功耗 / 结温',hw.ldo,[('vin_v','输入（V）','5',float),('vout_v','输出（V）','3.3',float),('current_ma','负载（mA）','100',float),('iq_ua','静态电流（μA）','50',float),('ambient_c','环境温度（°C）','25',float),('theta_ja_cw','θJA（°C/W）','80',float)]),
 'units':('工程单位换算',hw.units,[('value','数值','1000',float),('from_unit','源单位','mA',tuple(hw.UNITS)),('to_unit','目标单位','A',tuple(hw.UNITS))])})
