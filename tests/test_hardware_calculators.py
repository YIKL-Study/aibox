import math
import pytest
from aibox.core.hardware_calculators import pcb_trace,via,resistor,filter_response,ldo,units
from aibox.core.calculator_catalog import CALCULATORS,parse_parameters


def test_trace_and_via_reference_geometry():
    trace=pcb_trace(1)
    assert .2<trace['width_mm']<.4
    internal=pcb_trace(1,layer='internal');assert internal['width_mm']>trace['width_mm']
    result=via(.3,25,1.6,1)
    assert result['cross_section_mm2']==pytest.approx(math.pi*(.35**2-.3**2)/4)
    assert result['resistance_ohm']==pytest.approx(1.724e-8*.0016/(result['cross_section_mm2']*1e-6))
    assert result['power_w']==result['resistance_ohm']


@pytest.mark.parametrize('code,encoding,expected', [('103','smd',10000),('1002','smd',10000),('4R7','smd',4.7),('R10','smd',.1),('000','smd',0),('01C','eia96',10000),('96A','eia96',976),('yellow violet red gold','colors',4700),('brown black black red brown','colors',10000)])
def test_resistor_standards(code,encoding,expected):assert resistor(code,encoding)['resistance_ohm']==pytest.approx(expected)


def test_filter_corner_ldo_energy_and_dimension_checked_units():
    for topology in ('rc-lowpass','rc-highpass','rl-lowpass','rl-highpass'):
        corner=filter_response(topology)['cutoff_hz'];result=filter_response(topology,frequency_hz=corner)
        assert result['gain_db']==pytest.approx(-3.0102999566)
        assert abs(result['phase_degrees'])==pytest.approx(45)
    result=ldo(5,3.3,100,0,25,80)
    assert result['power_loss_w']==pytest.approx(.17) and result['junction_temperature_c']==pytest.approx(38.6)
    assert units(100,'mil','mm')['value']==pytest.approx(2.54)
    assert units(32,'degF','degC')['value']==pytest.approx(0,abs=1e-10)
    assert units(1000,'mA','A')['value']==1
    with pytest.raises(ValueError):units(1,'mA','V')
    with pytest.raises(ValueError):units(-1,'K','degC')


@pytest.mark.parametrize('code,encoding',[('00A','eia96'),('97A','eia96'),('01Q','eia96'),('R','smd'),('12','smd'),('gold red black gold','colors')])
def test_resistor_bad_codes(code,encoding):
    with pytest.raises(ValueError):resistor(code,encoding)


def test_catalog_new_defaults_are_all_finite_and_serializable():
    import json
    for key in ('pcb_trace','via','resistor','filter_response','ldo','units'):
        result=CALCULATORS[key][1](**parse_parameters(key,{}));assert result['formula'] and result['assumptions'];json.dumps(result,allow_nan=False)
