"""嵌入式工程计算，使用明确的单位和外设模型，不自动推断芯片时钟。"""
import math

UART_MODELS = ('STM32F1-USART', 'STM32F4-USART')
TIMER_MODELS = {'STM32F1-TIM16': 16, 'STM32F4-TIM16': 16, 'STM32F4-TIM2/5-32': 32}
E24 = (10, 11, 12, 13, 15, 16, 18, 20, 22, 24, 27, 30, 33, 36, 39, 43, 47, 51, 56, 62, 68, 75, 82, 91)


def positive(value, name, allow_zero=False):
    value = float(value)
    if not math.isfinite(value) or (value < 0 if allow_zero else value <= 0) or value > 1e15:
        raise ValueError('%s 须为%s有限数，且不超过 1e15' % (name, '非负' if allow_zero else '正'))
    return value


def fraction(value, name):
    value = positive(value, name, True)
    if value > 1:
        raise ValueError('%s 须在 0–1 范围内' % name)
    return value


def nearest(value):
    return math.floor(value + 0.5)


def uart(clock_hz, baud, model='STM32F1-USART', oversampling=16):
    clock_hz, baud = positive(clock_hz, 'USART 外设时钟 Hz'), positive(baud, '目标波特率')
    if model not in UART_MODELS or oversampling not in (8, 16) or (model == 'STM32F1-USART' and oversampling != 16):
        raise ValueError('F1 USART 仅支持 16 倍；F4 USART 模型支持 8/16 倍采样')
    max_divisor = 65535 if oversampling == 16 else 32767
    ideal = clock_hz / baud
    if not oversampling <= ideal <= max_divisor:
        raise ValueError('目标波特率超出所选分频模型范围')
    candidates = {max(oversampling, min(max_divisor, math.floor(ideal))), max(oversampling, min(max_divisor, math.ceil(ideal)))}
    divisor = min(candidates, key=lambda d: (abs(clock_hz / d - baud), d))
    mantissa, part = divmod(divisor, oversampling)
    brr = (mantissa << 4) | part
    actual = clock_hz / divisor
    return dict(model=model, clock_hz=clock_hz, target_baud=baud, oversampling=oversampling,
                brr=brr, brr_hex='0x%04X' % brr, mantissa=mantissa, fraction=part,
                actual_baud=actual, error_percent=(actual / baud - 1) * 100,
                error_ppm=(actual / baud - 1) * 1e6,
                formula='baud = USART_clock / (oversampling × mantissa + fraction)',
                assumptions='输入 USART 实际外设时钟；F4 OVER8=1 时 BRR bit3=0。未包含晶振误差、对端误差或芯片额定范围检查。')


def timer(clock_hz, frequency_hz, duty_percent=50, model='STM32F1-TIM16'):
    clock_hz, frequency_hz = positive(clock_hz, '定时器时钟 Hz'), positive(frequency_hz, '目标频率 Hz')
    duty = fraction(float(duty_percent) / 100, '占空比')
    if model not in TIMER_MODELS:
        raise ValueError('未知定时器模型')
    max_counts = 1 << TIMER_MODELS[model]
    if not clock_hz / (65536 * max_counts) <= frequency_hz <= clock_hz:
        raise ValueError('目标频率超出所选 PSC/ARR 范围')
    ratio, best = clock_hz / frequency_hz, None
    for prescaler in range(1, 65537):
        ideal = ratio / prescaler
        for counts in {max(1, min(max_counts, math.floor(ideal))), max(1, min(max_counts, math.ceil(ideal)))}:
            actual = clock_hz / (prescaler * counts)
            key = (abs(actual / frequency_hz - 1), -counts, prescaler)
            if best is None or key < best[0]:
                best = (key, prescaler, counts, actual)
    _, prescaler, counts, actual = best
    compare = min(counts, nearest(duty * counts))
    forced = duty == 1 or compare == max_counts
    ccr = None if forced else compare
    actual_duty = 1.0 if forced else compare / counts
    return dict(model=model, clock_hz=clock_hz, target_frequency_hz=frequency_hz,
                psc=prescaler - 1, arr=counts - 1, ccr=ccr,
                pwm_mode='forced_active' if forced else 'PWM1',
                actual_frequency_hz=actual, actual_period_us=1e6 / actual,
                frequency_error_percent=(actual / frequency_hz - 1) * 100,
                target_duty_percent=duty * 100, actual_duty_percent=actual_duty * 100,
                duty_error_percentage_points=(actual_duty - duty) * 100,
                constant_output=actual_duty in (0, 1), resolution_counts=counts,
                formula='f = TIM_clock / ((PSC+1) × (ARR+1)); PWM1 duty = CCR / (ARR+1)',
                assumptions='向上计数、边沿对齐、PSC 16 位、RCR=0、有效高电平，无死区。输入实际 TIM 时钟（APB 分频可能使 TIM 时钟倍频）。100% 使用强制有效模式；0/100% 为恒定电平。')


def adc(vref_v, bits=12, mode='code', value=0):
    vref_v = positive(vref_v, '参考电压 V')
    if isinstance(bits, bool) or int(bits) != bits or not 1 <= bits <= 32:
        raise ValueError('ADC 位数须为 1–32 的整数')
    maximum = (1 << int(bits)) - 1
    if mode == 'code':
        numeric = float(value)
        if isinstance(value, bool) or not math.isfinite(numeric) or not numeric.is_integer() or not 0 <= numeric <= maximum:
            raise ValueError('ADC 码值须为 0–%d 的整数' % maximum)
        code = int(numeric)
        voltage = code * vref_v / maximum
        result = dict(code=code, voltage_v=voltage)
    elif mode == 'voltage':
        voltage = positive(value, '输入电压 V', True)
        if voltage > vref_v:
            raise ValueError('电压须在 0–Vref 范围内')
        code = nearest(voltage / vref_v * maximum)
        result = dict(input_voltage_v=voltage, code=code, reconstructed_voltage_v=code * vref_v / maximum,
                      quantization_error_v=code * vref_v / maximum - voltage)
    else:
        raise ValueError('模式须为 code / voltage')
    result.update(bits=int(bits), vref_v=vref_v, endpoint_step_v=vref_v / maximum,
                  ideal_lsb_v=vref_v / (1 << int(bits)),
                  formula='端点线性换算：V = code × Vref / (2^N−1)',
                  assumptions='通用无符号 ADC 端点映射，非具体芯片转换阈值模型；理想 LSB=Vref/2^N。未考虑偏置、增益、INL 和输入分压。')
    return result


def divider(vin_v, rtop_ohm, rbottom_ohm, load_ohm=None):
    vin = positive(vin_v, '输入电压 V', True)
    top, bottom = positive(rtop_ohm, '上臂电阻 Ω'), positive(rbottom_ohm, '下臂电阻 Ω')
    load = positive(load_ohm, '负载 Ω') if load_ohm is not None else None
    effective = 1 / (1 / bottom + 1 / load) if load is not None else bottom
    voltage = vin * effective / (top + effective)
    current = vin / (top + effective)
    return dict(vout_v=voltage, source_current_a=current, rbottom_effective_ohm=effective,
                rtop_power_w=current * current * top, rbottom_power_w=voltage * voltage / bottom,
                load_current_a=voltage / load if load is not None else 0,
                formula='Vout = Vin × (Rbottom || Rload) / (Rtop + Rbottom || Rload)',
                assumptions='直流理想电阻模型；负载留空表示无穷大输入阻抗，不包含电阻容差或 ADC 采样瞬态。')


def e24_ceiling(resistance):
    exponent = math.floor(math.log10(resistance)) - 1
    values = sorted(value * 10 ** power for power in range(exponent - 1, exponent + 3) for value in E24)
    return next(value for value in values if value >= resistance * (1 - 1e-12))


def led(supply_v, forward_v, current_ma, series=1, parallel=1):
    supply, forward, current = positive(supply_v, '供电电压 V'), positive(forward_v, '单颗 LED 压降 V'), positive(current_ma, '每支路电流 mA') / 1000
    if any(isinstance(v, bool) or int(v) != v or not 1 <= v <= 1000 for v in (series, parallel)):
        raise ValueError('串联颗数与并联支路数须为 1–1000 的整数')
    drop = supply - forward * series
    if drop <= 0:
        raise ValueError('供电电压须大于串联 LED 总压降')
    exact = drop / current
    standard = e24_ceiling(exact)
    actual = drop / standard
    return dict(ideal_resistance_ohm=exact, e24_resistance_ohm=standard,
                actual_branch_current_ma=actual * 1000, total_current_ma=actual * parallel * 1000,
                resistor_power_w=actual * actual * standard, reference_power_rating_w=actual * actual * standard * 2,
                series_count=int(series), parallel_branches=int(parallel),
                formula='每支路 R = (Vsupply − Nseries × Vf) / Ibranch；向上选择 E24 标称值',
                assumptions='每个并联支路独立串联一只限流电阻；Vf 固定且不含温漂/容差。功率额定参考值为计算耗散的两倍，需结合实际散热选型。')


def rc(resistance_ohm, capacitance_nf):
    resistance = positive(resistance_ohm, '电阻 Ω')
    capacitance = positive(capacitance_nf, '电容 nF') * 1e-9
    tau = resistance * capacitance
    return dict(time_constant_s=tau, cutoff_hz=1 / (2 * math.pi * tau),
                rise_10_90_s=math.log(9) * tau, settle_1percent_s=math.log(100) * tau,
                formula='τ = R × C；fc = 1/(2πRC)；t10–90 = ln(9) × τ；t1% = ln(100) × τ',
                assumptions='一阶理想无源 RC，截止频率适用于高/低通；上升和稳定时间按低通零初值阶跃计算。忽略信号源内阻、负载和元件容差。')


def battery(capacity_mah, active_ma, sleep_ma=0, active_percent=100, usable_percent=80, battery_v=3.7, load_v=3.3, efficiency_percent=90):
    capacity = positive(capacity_mah, '电池容量 mAh')
    active, sleep = positive(active_ma, '活动电流 mA', True), positive(sleep_ma, '休眠电流 mA', True)
    duty = fraction(float(active_percent) / 100, '活动时间占比')
    usable = fraction(float(usable_percent) / 100, '可用容量比例')
    efficiency = fraction(float(efficiency_percent) / 100, '转换效率')
    if usable == 0 or efficiency == 0:
        raise ValueError('可用容量和转换效率必须大于 0')
    battery_v, load_v = positive(battery_v, '电池标称电压 V'), positive(load_v, '负载电压 V')
    average = active * duty + sleep * (1 - duty)
    if average == 0:
        raise ValueError('平均负载电流为 0，无法估算有限续航')
    input_current = load_v * average / (battery_v * efficiency)
    hours = capacity * usable / input_current
    return dict(average_load_current_ma=average, estimated_battery_current_ma=input_current,
                usable_energy_wh=capacity / 1000 * battery_v * usable,
                estimated_hours=hours, estimated_days=hours / 24,
                formula='Iavg = Iactive×duty + Isleep×(1−duty)；t = (mAh×Vbat×usable×efficiency)/(Vload×Iavg)',
                assumptions='输入电流为负载侧电流，按标称电压和恒定效率估算。未考虑自放电、转换器静态电流、温度、老化和电池放电曲线。')
