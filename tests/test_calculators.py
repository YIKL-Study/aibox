import json
import math

import pytest
from aibox.core import calculators as c
from aibox.core.config import ConfigStore
from aibox.cli.__main__ import main
from aibox.ui.main_window import MainWindow


def test_uart_registers_and_quantization():
    result = c.uart(72000000, 115200)
    assert result['brr'] == 625
    assert result['actual_baud'] == 115200
    result = c.uart(42000000, 115200, model='STM32F4-USART', oversampling=8)
    assert result['brr'] & 8 == 0
    divisor = (result['brr'] >> 4) * 8 + (result['brr'] & 7)
    assert result['actual_baud'] == 42000000 / divisor
    with pytest.raises(ValueError):
        c.uart(72000000, 115200, oversampling=8)
    with pytest.raises(ValueError):
        c.uart(1000, 1000)


def test_timer_exact_and_integer_boundaries():
    result = c.timer(72000000, 1000, 25)
    assert (result['psc'], result['arr'], result['ccr']) == (1, 35999, 9000)
    assert result['actual_frequency_hz'] == 1000
    assert result['actual_duty_percent'] == 25
    full = c.timer(65536, 1, 100)
    assert full['arr'] == 65535
    assert full['ccr'] is None
    assert full['pwm_mode'] == 'forced_active'
    quantized_full = c.timer(65536, 1, 99.9999)
    assert quantized_full['ccr'] is None
    assert quantized_full['actual_duty_percent'] == 100
    zero = c.timer(72000000, 1000, 0)
    assert zero['ccr'] == 0 and zero['constant_output']
    wide = c.timer(84000000, 1, model='STM32F4-TIM2/5-32')
    assert wide['psc'] == 0 and wide['arr'] == 83999999
    with pytest.raises(ValueError):
        c.timer(72000000, 72000001)


def test_timer_result_is_optimal_for_small_clock():
    # 独立枚举有效乘积，比较实际频率误差，而不是重复分频搜索实现。
    result = c.timer(120, 17, 50)
    candidates = [120 / total for total in range(1, 25)]
    assert abs(result['actual_frequency_hz'] - 17) == min(abs(value - 17) for value in candidates)
    assert 0 <= result['psc'] <= 65535 and 0 <= result['arr'] <= 65535


def test_adc_endpoint_vs_lsb_and_invalid_codes():
    assert c.adc(3.3, 12, value=4095)['voltage_v'] == 3.3
    result = c.adc(3.3, 12, 'voltage', 1.65)
    assert result['code'] == 2048
    assert result['ideal_lsb_v'] == 3.3 / 4096
    assert result['endpoint_step_v'] == 3.3 / 4095
    for code in (-1, 4096, 0.5, math.inf, math.nan):
        with pytest.raises(ValueError):
            c.adc(3.3, 12, value=code)
    with pytest.raises(ValueError):
        c.adc(3.3, 12, 'voltage', 3.4)


def test_loaded_divider_and_power():
    assert c.divider(12, 10000, 2000)['vout_v'] == 2
    loaded = c.divider(12, 10000, 2000, 2000)
    assert loaded['vout_v'] == pytest.approx(12 / 11)
    assert loaded['rbottom_effective_ohm'] == 1000
    assert loaded['rtop_power_w'] == pytest.approx((12 / 11000) ** 2 * 10000)


def test_led_e24_and_parallel_branches():
    result = c.led(5, 2, 10, parallel=3)
    assert result['ideal_resistance_ohm'] == 300
    assert result['e24_resistance_ohm'] == 300
    assert result['total_current_ma'] == pytest.approx(30)
    assert result['resistor_power_w'] == pytest.approx(0.03)
    assert c.led(5, 2, 9)['e24_resistance_ohm'] == 360
    with pytest.raises(ValueError):
        c.led(3.3, 2, 10, series=2)


def test_rc_known_values_and_battery_energy_model():
    result = c.rc(1000, 100)
    assert result['time_constant_s'] == pytest.approx(0.0001)
    assert result['cutoff_hz'] == pytest.approx(1591.5494309189535)
    battery = c.battery(2000, 100, 0, 10, 100, 3.7, 3.7, 100)
    assert battery['average_load_current_ma'] == 10
    assert battery['estimated_hours'] == 200
    converted = c.battery(2000, 100, 0, 100, 80, 3.7, 3.3, 90)
    assert converted['estimated_hours'] == pytest.approx(2000 * 3.7 * 0.8 * 0.9 / (3.3 * 100))
    with pytest.raises(ValueError):
        c.battery(2000, 0, 0)


@pytest.mark.parametrize('function,args', [
    (c.uart, (math.nan, 9600)), (c.timer, (72000000, 1000, 101)),
    (c.divider, (5, 0, 1000)), (c.rc, (1000, -1)),
    (c.led, (5, 2, 0)), (c.battery, (1000, 10, 1, -1)),
])
def test_invalid_inputs(function, args):
    with pytest.raises(ValueError):
        function(*args)


def test_cli_all_calculators_and_errors(capsys):
    for key in ('uart', 'timer', 'adc', 'divider', 'led', 'rc', 'battery'):
        assert main(['calc', key]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload['calculator'] == key
        assert 'formula' in payload['result']
    assert main(['calc', 'rc', '--capacitance-nf', '-1']) == 1
    assert capsys.readouterr().err
    assert main(['calc', 'uart', '--clock-hz', 'nan']) == 1
    assert capsys.readouterr().err


def test_gui_async_copy_and_parameter_persistence(qtbot, tmp_path):
    cfg = ConfigStore(tmp_path / 'config.json')
    win = MainWindow(cfg=cfg)
    qtbot.addWidget(win)
    page = win.calculators_page
    win.toolbox.open_tool('calc')
    page.fields['uart']['clock_hz'].setText('36000000')
    page.calculate()
    qtbot.waitUntil(lambda: page.calculate_button.isEnabled())
    assert '实际波特率' in page.output.toPlainText()
    page.copy_button.click()
    from PySide6.QtWidgets import QApplication
    assert json.loads(QApplication.clipboard().text())['parameters']['clock_hz'] == 36000000
    page.fields['uart']['baud'].setText('9600')
    assert not page.copy_button.isEnabled()
    page.selector.setCurrentIndex(page.selector.findData('rc'))
    page.fields['rc']['capacitance_nf'].setText('220')
    page.calculate()
    qtbot.waitUntil(lambda: page.calculate_button.isEnabled())
    assert '截止频率' in page.output.toPlainText()
    win.close()
    restored = MainWindow(cfg=cfg)
    qtbot.addWidget(restored)
    assert restored.calculators_page.selector.currentData() == 'rc'
    assert restored.calculators_page.fields['rc']['capacitance_nf'].text() == '220'
    assert restored.calculators_page.fields['uart']['baud'].text() == '9600'
    restored.close()
