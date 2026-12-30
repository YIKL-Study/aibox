"""Engineering estimates with explicit models, SI units and limits."""
import math
import re
from aibox.core.calculators import positive


def pcb_trace(current_a, rise_c=10, copper_um=35, length_mm=100, layer='external', ambient_c=25):
    current=positive(current_a,'电流 A');rise=positive(rise_c,'允许温升 °C');thickness=positive(copper_um,'铜厚 μm');length=positive(length_mm,'长度 mm')
    if layer not in ('external','internal') or not -50<=float(ambient_c)<=150:raise ValueError('层类型或环境温度超范围')
    if not .01<=current<=100 or not 1<=rise<=100 or not 5<=thickness<=210:raise ValueError('估算范围：电流 .01–100 A，温升 1–100 °C，铜厚 5–210 μm')
    k=.048 if layer=='external' else .024
    area_mil2=(current/(k*rise**.44))**(1/.725)
    width_mm=area_mil2/(thickness/25.4)*.0254
    area_mm2=width_mm*thickness/1000
    rho=1.724e-8*(1+.00393*(float(ambient_c)+rise-20))
    resistance=rho*(length/1000)/(area_mm2*1e-6)
    return dict(width_mm=width_mm,width_mil=width_mm/.0254,cross_section_mm2=area_mm2,resistance_ohm=resistance,voltage_drop_v=current*resistance,power_w=current**2*resistance,
        formula='IPC-2221 经验式 I=k·ΔT^0.44·A^0.725；A: mil²；k 外层 .048/内层 .024；R=ρL/A',
        assumptions='旧版 IPC-2221 经验估算，非 IPC-2152 热仿真或设计认证。温升/铜厚/邻近铜面/散热与工艺需实际验证；电阻按环境温度+允许温升估计。')


def via(drill_mm=.3,plating_um=25,length_mm=1.6,current_a=1):
    diameter=positive(drill_mm,'成品孔径 mm');plating=positive(plating_um,'孔铜厚 μm')/1000;length=positive(length_mm,'孔长 mm');current=positive(current_a,'电流 A',True)
    area=math.pi*((diameter+2*plating)**2-diameter**2)/4
    resistance=.01724*length/(area*1000)
    return dict(cross_section_mm2=area,resistance_ohm=resistance,voltage_drop_v=current*resistance,power_w=current**2*resistance,current_density_a_mm2=current/area,
        formula='A=π((d+2t)²−d²)/4；R=ρL/A，铜 ρ=1.724×10^-8 Ωm（20°C）',
        assumptions='均匀圆筒孔铜模型，不含焊盘/接触电阻、温升、镀层不均匀和过孔填充；不据此宣称允许载流额定值。')


E96=(100,102,105,107,110,113,115,118,121,124,127,130,133,137,140,143,147,150,154,158,162,165,169,174,178,182,187,191,196,200,205,210,215,221,226,232,237,243,249,255,261,267,274,280,287,294,301,309,316,324,332,340,348,357,365,374,383,392,402,412,422,432,442,453,464,475,487,499,511,523,536,549,562,576,590,604,619,634,649,665,681,698,715,732,750,768,787,806,825,845,866,887,909,931,953,976)
COLORS={'black':0,'brown':1,'red':2,'orange':3,'yellow':4,'green':5,'blue':6,'violet':7,'gray':8,'white':9}
TOLERANCE={'brown':1,'red':2,'green':.5,'blue':.25,'violet':.1,'gray':.05,'gold':5,'silver':10}


def resistor(code='103',encoding='smd'):
    if not isinstance(code,str) or len(code)>100:raise ValueError('电阻标识须为短文本')
    code=code.strip();tolerance=None
    if encoding=='smd':
        value=code.upper()
        if re.fullmatch(r'\d*[R]\d*',value) and any(c.isdigit() for c in value):resistance=float(value.replace('R','.'))
        elif value in ('0','00','000','0000'):resistance=0
        elif re.fullmatch(r'\d{3,4}',value):resistance=int(value[:-1])*10**int(value[-1])
        else:raise ValueError('SMD 支持 3/4 位数字或 R 小数标识，例如 103、1002、4R7')
    elif encoding=='eia96':
        value=code.upper();multipliers={'Z':.001,'Y':.01,'R':.01,'X':.1,'S':.1,'A':1,'B':10,'H':10,'C':100,'D':1000,'E':10000,'F':100000}
        if not re.fullmatch(r'\d{2}[A-Z]',value) or not 1<=int(value[:2])<=96 or value[-1] not in multipliers:raise ValueError('EIA-96 需要 01–96 和合法倍率字母，例如 01C')
        resistance=E96[int(value[:2])-1]*multipliers[value[-1]];tolerance=1
    elif encoding=='colors':
        bands=code.lower().replace(',',' ').split()
        if len(bands) not in (4,5) or any(b not in COLORS for b in bands[:-2]) or bands[-1] not in TOLERANCE:raise ValueError('色环输入 4/5 个英文颜色（空格分隔），例如 yellow violet red gold')
        multipliers={**{k:10**v for k,v in COLORS.items()},'gold':.1,'silver':.01}
        if bands[-2] not in multipliers or bands[0]=='black':raise ValueError('色环有效数字或倍率非法')
        resistance=int(''.join(str(COLORS[b]) for b in bands[:-2]))*multipliers[bands[-2]];tolerance=TOLERANCE[bands[-1]]
    else:raise ValueError('encoding=smd/eia96/colors')
    return dict(resistance_ohm=resistance,tolerance_percent=tolerance,minimum_ohm=resistance*(1-tolerance/100) if tolerance is not None else None,maximum_ohm=resistance*(1+tolerance/100) if tolerance is not None else None,
        formula='数字标识：有效数字×10^末位；EIA-96：E96 索引×倍率；色环：有效数字×倍率与容差',assumptions='SMD 普通数字/R 标识不能可靠推断容差，返回 null。EIA-96 按常见 1% 系列；实际规格以元件数据表为准。')


def filter_response(topology='rc-lowpass',resistance_ohm=1000,capacitance_nf=100,inductance_mh=10,frequency_hz=1000):
    r=positive(resistance_ohm,'电阻 Ω');f=positive(frequency_hz,'频率 Hz')
    if topology not in ('rc-lowpass','rc-highpass','rl-lowpass','rl-highpass'):raise ValueError('仅支持一阶 RC/RL 高低通')
    tau=r*positive(capacitance_nf,'电容 nF')*1e-9 if topology.startswith('rc') else positive(inductance_mh,'电感 mH')*1e-3/r
    x=2*math.pi*f*tau;low=topology.endswith('lowpass');magnitude=1/math.hypot(1,x) if low else x/math.hypot(1,x)
    return dict(cutoff_hz=1/(2*math.pi*tau),magnitude=magnitude,gain_db=20*math.log10(magnitude),phase_degrees=-math.degrees(math.atan(x)) if low else 90-math.degrees(math.atan(x)),
        formula='τRC=RC，τRL=L/R；fc=1/(2πτ)；H低通=1/(1+jωτ)，H高通=jωτ/(1+jωτ)',
        assumptions='理想一阶无源滤波器，输出取对应的低通/高通支路；不含源阻抗、负载、寄生参数、元件容差和电感饱和。')


def ldo(vin_v=5,vout_v=3.3,current_ma=100,iq_ua=50,ambient_c=25,theta_ja_cw=80):
    vin=positive(vin_v,'输入 V');vout=positive(vout_v,'输出 V');current=positive(current_ma,'负载 mA',True)/1000;iq=positive(iq_ua,'静态 μA',True)/1e6;theta=positive(theta_ja_cw,'热阻 °C/W')
    if vin<vout or not math.isfinite(float(ambient_c)) or not -100<=float(ambient_c)<=200:raise ValueError('输入须不低于输出，环境温度须为 -100–200 °C')
    dissipated=(vin-vout)*current+vin*iq;input_power=vin*(current+iq)
    return dict(power_loss_w=dissipated,efficiency_percent=vout*current/input_power*100 if input_power else None,temperature_rise_c=dissipated*theta,junction_temperature_c=float(ambient_c)+dissipated*theta,
        formula='P损=(Vin−Vout)Iload+Vin·Iq；Tj=Ta+P损·θJA；η=Pout/Pin',
        assumptions='线性稳压器直流稳态估算。θJA 强依赖 PCB/封装/气流，未检查具体器件压差、限流、最大结温及热保护规格。')


UNITS={
 'A':('current',1,0),'mA':('current',1e-3,0),'uA':('current',1e-6,0),'nA':('current',1e-9,0),
 'V':('voltage',1,0),'mV':('voltage',1e-3,0),'uV':('voltage',1e-6,0),
 'ohm':('resistance',1,0),'kohm':('resistance',1e3,0),'Mohm':('resistance',1e6,0),
 'F':('capacitance',1,0),'uF':('capacitance',1e-6,0),'nF':('capacitance',1e-9,0),'pF':('capacitance',1e-12,0),
 's':('time',1,0),'ms':('time',1e-3,0),'us':('time',1e-6,0),'ns':('time',1e-9,0),
 'Hz':('frequency',1,0),'kHz':('frequency',1e3,0),'MHz':('frequency',1e6,0),
 'm':('length',1,0),'mm':('length',1e-3,0),'um':('length',1e-6,0),'mil':('length',.0000254,0),'inch':('length',.0254,0),
 'W':('power',1,0),'mW':('power',1e-3,0),'uW':('power',1e-6,0),
 'K':('temperature',1,0),'degC':('temperature',1,273.15),'degF':('temperature',5/9,255.3722222222222)}


def units(value=1000,from_unit='mA',to_unit='A'):
    if from_unit not in UNITS or to_unit not in UNITS or UNITS[from_unit][0]!=UNITS[to_unit][0]:raise ValueError('单位未知或物理维度不一致')
    if type(value) not in (int,float) or not math.isfinite(value) or abs(value)>1e15:raise ValueError('输入须为不超过 1e15 的有限数')
    a,b=UNITS[from_unit],UNITS[to_unit];si=value*a[1]+a[2]
    if a[0]=='temperature' and si<0:raise ValueError('绝对温度不能低于 0 K')
    return dict(value=(si-b[2])/b[1],unit=to_unit,dimension=a[0],formula='SI=value×源单位比例+源偏置；结果=(SI−目标偏置)/目标比例',assumptions='大小写敏感；温度按绝对温度换算，不用于温差。mil=0.001 inch，1 inch=25.4 mm。')
