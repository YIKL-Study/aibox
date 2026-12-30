"""LoRa timing, declarative payload fields and dispatch shared by GUI/CLI."""
import math
import os
import struct
from aibox.core.lorawan import binary, decode, encode, integer, flag

REGION_RATES = {
    'EU868': {'uplink':{**{i:(12-i,125000) for i in range(6)},6:(7,250000)},'downlink':{**{i:(12-i,125000) for i in range(6)},6:(7,250000)}},
    'CN470': {'uplink':{i:(12-i,125000) for i in range(6)},'downlink':{i:(12-i,125000) for i in range(6)}},
    'US915': {'uplink':{**{i:(10-i,125000) for i in range(4)},4:(8,500000)},'downlink':{i:(20-i,500000) for i in range(8,14)}},
    'AU915': {'uplink':{**{i:(12-i,125000) for i in range(6)},6:(8,500000)},'downlink':{i:(20-i,500000) for i in range(8,14)}},
    'AS923': {'uplink':{**{i:(12-i,125000) for i in range(6)},6:(7,250000)},'downlink':{**{i:(12-i,125000) for i in range(6)},6:(7,250000)}},
}


def airtime(payload_bytes, sf=None, bandwidth_hz=None, coding_rate=5, preamble=8,
            implicit_header=False, crc=True, low_data_rate='auto', region='custom', data_rate=None,
            direction='uplink', duty_cycle_percent=None):
    """Classic LoRa SF7–12 only. Payload is total radio payload, not application length."""
    integer(payload_bytes,0,255,'Radio payload length');integer(coding_rate,5,8,'Coding-rate denominator');integer(preamble,6,65535,'Preamble symbols')
    flag(implicit_header,'implicit_header');flag(crc,'crc')
    if direction not in ('uplink','downlink'): raise ValueError('Direction must be uplink/downlink')
    if region!='custom':
        if region not in REGION_RATES or data_rate not in REGION_RATES[region][direction] or type(data_rate) is not int: raise ValueError('Unsupported region/LoRa DR/direction combination')
        if sf is not None or bandwidth_hz is not None: raise ValueError('Choose region/DR OR custom SF/BW, not both')
        sf,bandwidth_hz=REGION_RATES[region][direction][data_rate]
    elif data_rate is not None: raise ValueError('data_rate requires an explicit regional preset')
    else: sf=7 if sf is None else sf;bandwidth_hz=125000 if bandwidth_hz is None else bandwidth_hz
    integer(sf,7,12,'Spreading factor')
    if type(bandwidth_hz) is not int or bandwidth_hz not in (125000,250000,500000): raise ValueError('Bandwidth must be 125000/250000/500000 Hz')
    symbol_s=(2**sf)/bandwidth_hz
    if low_data_rate=='auto': de=symbol_s>=.016384
    elif type(low_data_rate) is bool: de=low_data_rate
    else: raise ValueError('low_data_rate must be auto or boolean')
    numerator=8*payload_bytes-4*sf+28+16*int(crc)-20*int(implicit_header)
    payload_symbols=8+max(math.ceil(numerator/(4*(sf-2*int(de))))*coding_rate,0)
    preamble_symbols=preamble+4.25;total_s=(preamble_symbols+payload_symbols)*symbol_s
    result=dict(region=region,data_rate=data_rate,direction=direction,payload_bytes=payload_bytes,sf=sf,bandwidth_hz=bandwidth_hz,coding_rate='4/%s'%coding_rate,
                preamble=preamble,implicit_header=implicit_header,crc=crc,low_data_rate_optimization=de,symbol_ms=symbol_s*1000,
                preamble_ms=preamble_symbols*symbol_s*1000,payload_symbols=payload_symbols,payload_ms=payload_symbols*symbol_s*1000,airtime_ms=total_s*1000,
                effective_payload_bps=payload_bytes*8/total_s,notice='Timing estimate only; regional channel plans, maximum payload, dwell time and regulatory compliance are not validated')
    if duty_cycle_percent is not None:
        if type(duty_cycle_percent) not in (int,float) or not math.isfinite(duty_cycle_percent) or not 0<duty_cycle_percent<=100: raise ValueError('Duty-cycle percent must be >0 and <=100')
        period=total_s/(duty_cycle_percent/100)
        result.update(duty_cycle_percent=duty_cycle_percent,min_start_to_start_s=period,min_off_time_s=period-total_s)
    return result


FORMATS={'u8':'B','i8':'b','u16':'H','i16':'h','u32':'I','i32':'i','u64':'Q','i64':'q','f32':'f','f64':'d'}


def decode_payload(data,fields,encoding='hex'):
    raw=binary(data,encoding,maximum=4096)
    if not isinstance(fields,list) or not 1<=len(fields)<=128: raise ValueError('Payload template requires 1–128 fields')
    values={};details=[]
    for field in fields:
        if not isinstance(field,dict) or set(field)-{'name','offset','type','endian','scale','bias','length','bit_offset','bit_length'}: raise ValueError('Unknown payload field parameter')
        name=field.get('name');kind=field.get('type');offset=field.get('offset')
        if not isinstance(name,str) or not name or name in values: raise ValueError('Payload field names must be nonempty and unique')
        integer(offset,0,4095,'Field offset')
        if kind in ('bytes','text'): size=integer(field.get('length'),1,4096,'Field length')
        elif kind in FORMATS: size=struct.calcsize(FORMATS[kind])
        else: raise ValueError('Unknown payload field type')
        if offset+size>len(raw): raise ValueError('Field %s exceeds payload length'%name)
        part=raw[offset:offset+size];endian=field.get('endian','little')
        if endian not in ('little','big'): raise ValueError('Field endian must be little/big')
        if kind=='bytes': value=part.hex(' ')
        elif kind=='text': value=part.decode('utf-8',errors='strict')
        else: value=struct.unpack(('<' if endian=='little' else '>')+FORMATS[kind],part)[0]
        if 'bit_offset' in field or 'bit_length' in field:
            if kind not in ('u8','u16','u32','u64'): raise ValueError('Bit extraction requires an unsigned integer field')
            start=integer(field.get('bit_offset',0),0,size*8-1,'Bit offset');count=integer(field.get('bit_length'),1,size*8-start,'Bit length')
            value=(value>>start)&((1<<count)-1)
        if 'scale' in field or 'bias' in field:
            if kind not in FORMATS: raise ValueError('Scaling requires a numeric field')
            scale=field.get('scale',1);bias=field.get('bias',0)
            if any(type(v) not in (int,float) or not math.isfinite(v) for v in (scale,bias)): raise ValueError('Scale/bias must be finite numbers')
            value=value*scale+bias
        if isinstance(value,float) and not math.isfinite(value): raise ValueError('Non-finite payload value')
        values[name]=value;details.append(dict(name=name,offset=offset,bytes=size,raw_hex=part.hex(' '),value=value))
    return dict(bytes=len(raw),values=values,fields=details)


KEY_NAMES=('app_key','nwk_s_key','app_s_key')


def keys_from_env(mapping):
    if not isinstance(mapping,dict) or set(mapping)-set(KEY_NAMES): raise ValueError('keys_env accepts app_key/nwk_s_key/app_s_key environment variable names')
    keys={}
    for kind,name in mapping.items():
        if not isinstance(name,str) or not name or name not in os.environ: raise ValueError('LoRaWAN key environment variable is not configured: '+kind)
        keys[kind]=os.environ[name]
    return keys


def execute(operation,data='',parameters=None,keys_env=None):
    if parameters is not None and not isinstance(parameters,dict): raise ValueError('Operation parameters must be an object')
    p=dict(parameters or {})
    if set(p)&set(KEY_NAMES): raise ValueError('Inline keys are not accepted here; use keys_env or GUI memory-only key fields')
    keys=keys_from_env({} if keys_env is None else keys_env)
    if operation=='decode':return decode(data,**p,**keys)
    if operation=='encode':return encode(p,**keys)
    if keys: raise ValueError('Keys are only used for LoRaWAN decode/encode')
    if operation=='airtime':return airtime(**p)
    if operation=='payload':return decode_payload(data,**p)
    if operation=='mac':
        from aibox.core.lorawan import mac_commands
        return mac_commands(data,**p)
    raise ValueError('Unknown LoRa operation')
