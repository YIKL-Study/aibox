"""Bounded LoRaWAN packet codec. Crypto: 1.0.4 only; 1.1 structure only.

Protocol references and independent test vectors are listed in the V2.2 documentation.
No keys are returned, no frame-counter inference, no radio transmission.
"""
import base64
import binascii
import hmac
import math
import struct
from aibox.core.data_tools import parse_hex

VERSIONS = ('1.0.4', '1.1')
MTYPES = ('JoinRequest', 'JoinAccept', 'UnconfirmedDataUp', 'UnconfirmedDataDown',
          'ConfirmedDataUp', 'ConfirmedDataDown', 'RejoinRequest', 'Proprietary')
# CID: (uplink name, payload length, downlink name, payload length), LoRaWAN 1.0.4.
MAC_COMMANDS = {
    0x02: ('LinkCheckReq',0,'LinkCheckAns',2), 0x03: ('LinkADRAns',1,'LinkADRReq',4),
    0x04: ('DutyCycleAns',0,'DutyCycleReq',1), 0x05: ('RXParamSetupAns',1,'RXParamSetupReq',4),
    0x06: ('DevStatusAns',2,'DevStatusReq',0), 0x07: ('NewChannelAns',1,'NewChannelReq',5),
    0x08: ('RXTimingSetupAns',0,'RXTimingSetupReq',1), 0x09: ('TxParamSetupAns',0,'TxParamSetupReq',1),
    0x0A: ('DlChannelAns',1,'DlChannelReq',4), 0x0D: ('DeviceTimeReq',0,'DeviceTimeAns',5),
    0x10: ('PingSlotInfoReq',1,'PingSlotInfoAns',0), 0x11: ('PingSlotChannelAns',1,'PingSlotChannelReq',4),
    0x12: ('BeaconTimingReq',0,'BeaconTimingAns',3), 0x13: ('BeaconFreqAns',1,'BeaconFreqReq',3),
}


def integer(value, low, high, name):
    if type(value) is not int or not low <= value <= high:
        raise ValueError('%s must be an integer within %s–%s' % (name,low,high))
    return value


def flag(value, name):
    if type(value) is not bool: raise ValueError(name+' must be boolean')
    return value


def binary(value, encoding='hex', maximum=255):
    if isinstance(value, bytes): raw=value
    elif isinstance(value,str):
        if len(value)>maximum*6+16: raise ValueError('Input is too large')
        if encoding=='hex': raw=parse_hex(value)
        elif encoding=='base64':
            try: raw=base64.b64decode(value.strip(),validate=True)
            except (binascii.Error,ValueError): raise ValueError('Invalid Base64') from None
        else: raise ValueError('Encoding must be hex or base64')
    else: raise ValueError('Packet must be HEX/Base64 text or bytes')
    if len(raw)>maximum: raise ValueError('Input exceeds %s bytes'%maximum)
    return raw


def fixed_hex(value,size,name):
    raw=binary(value,maximum=size)
    if len(raw)!=size: raise ValueError('%s must contain exactly %s bytes'%(name,size))
    return raw


def _aes(key, data, decrypt=False):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    cipher=Cipher(algorithms.AES(fixed_hex(key,16,'AES key')),modes.ECB())
    worker=cipher.decryptor() if decrypt else cipher.encryptor()
    return worker.update(data)+worker.finalize()


def _cmac(key,data):
    from cryptography.hazmat.primitives.cmac import CMAC
    from cryptography.hazmat.primitives.ciphers.algorithms import AES
    worker=CMAC(AES(fixed_hex(key,16,'AES key')));worker.update(data)
    return worker.finalize()[:4]


def _crypt_payload(key,payload,dev_addr,fcnt,direction):
    blocks=b''.join(b'\x01'+b'\x00'*4+bytes([direction])+dev_addr+fcnt.to_bytes(4,'little')+b'\x00'+bytes([i])
                    for i in range(1,math.ceil(len(payload)/16)+1))
    mask=_aes(key,blocks)
    return bytes(a^b for a,b in zip(payload,mask))


def _data_mic(key,message,addr,fcnt,direction):
    block=b'\x49'+b'\x00'*4+bytes([direction])+addr+fcnt.to_bytes(4,'little')+bytes([0,len(message)])
    return _cmac(key,block+message)


def mac_commands(data,direction):
    if direction not in ('uplink','downlink'): raise ValueError('Direction must be uplink/downlink')
    data=binary(data,maximum=255);commands=[];offset=0
    while offset<len(data):
        cid=data[offset];definition=MAC_COMMANDS.get(cid)
        if definition is None:
            return dict(commands=commands,complete=False,error='Unknown CID 0x%02X; stopped without guessing its length'%cid,remaining_hex=data[offset:].hex(' '))
        name,size=definition[:2] if direction=='uplink' else definition[2:]
        if offset+1+size>len(data):
            return dict(commands=commands,complete=False,error='Truncated '+name,remaining_hex=data[offset:].hex(' '))
        payload=data[offset+1:offset+1+size];fields={}
        if name=='LinkCheckAns': fields=dict(margin_db=payload[0],gateway_count=payload[1])
        elif name=='LinkADRReq': fields=dict(data_rate=payload[0]>>4,tx_power=payload[0]&15,channel_mask=int.from_bytes(payload[1:3],'little'),channel_mask_control=(payload[3]>>4)&7,nb_trans=payload[3]&15)
        elif name=='LinkADRAns': fields=dict(channel_mask_ack=bool(payload[0]&1),data_rate_ack=bool(payload[0]&2),power_ack=bool(payload[0]&4))
        elif name=='DutyCycleReq': fields=dict(max_duty_cycle=payload[0]&15,duty_cycle=1/(2**(payload[0]&15)))
        elif name=='DevStatusAns': fields=dict(battery=payload[0],margin_db=(payload[1]&63)-64 if payload[1]&32 else payload[1]&63)
        elif name in ('RXParamSetupReq','PingSlotChannelReq'): fields=dict(settings=payload[0] if name=='RXParamSetupReq' else payload[3],frequency_hz=int.from_bytes(payload[1:] if name=='RXParamSetupReq' else payload[:3],'little')*100)
        elif name=='NewChannelReq': fields=dict(channel=payload[0],frequency_hz=int.from_bytes(payload[1:4],'little')*100,min_dr=payload[4]&15,max_dr=payload[4]>>4)
        elif name=='DlChannelReq': fields=dict(channel=payload[0],frequency_hz=int.from_bytes(payload[1:4],'little')*100)
        elif name=='RXTimingSetupReq': fields=dict(delay_s=(payload[0]&15) or 1)
        elif name=='DeviceTimeAns': fields=dict(gps_epoch_seconds=int.from_bytes(payload[:4],'little'),fraction_s=payload[4]/256)
        commands.append(dict(cid='0x%02X'%cid,name=name,payload_hex=payload.hex(' '),fields=fields))
        offset+=1+size
    return dict(commands=commands,complete=True,remaining_hex='')


def decode(data,encoding='hex',version='1.0.4',fcnt=None,app_key=None,nwk_s_key=None,app_s_key=None):
    if version not in VERSIONS: raise ValueError('Supported versions: '+', '.join(VERSIONS))
    packet=binary(data,encoding)
    if not packet: raise ValueError('Empty PHYPayload')
    mhdr=packet[0];mtype=mhdr>>5
    if mhdr&31: raise ValueError('Unsupported Major or nonzero MHDR RFU bits')
    keys=(app_key,nwk_s_key,app_s_key)
    if version=='1.1' and any(k is not None for k in keys):
        raise ValueError('LoRaWAN 1.1 is structure-only; 1.0.4 keys/MIC rules cannot be used')
    result=dict(version=version,mtype=mtype,message_type=MTYPES[mtype],mhdr_hex='%02X'%mhdr,major=0,bytes=len(packet),
                hex=packet.hex(' '),base64=base64.b64encode(packet).decode(),warnings=[],mic_status='not_checked')
    if version=='1.1': result['warnings'].append('LoRaWAN 1.1 structure only; MIC, encrypted FOpts and payload are not authenticated/decrypted')
    if mtype==7:
        result.update(opaque_hex=packet[1:].hex(' '));return result
    if mtype==6:
        if version!='1.1': raise ValueError('MType 6 is not a supported LoRaWAN 1.0.4 frame')
        if len(packet)<2 or packet[1] not in (0,1,2): raise ValueError('Invalid RejoinRequest type')
        kind=packet[1];expected=24 if kind==1 else 19
        if len(packet)!=expected: raise ValueError('Invalid RejoinRequest length')
        result.update(rejoin_type=kind,mic=packet[-4:].hex())
        if kind==1: result.update(join_eui=packet[2:10][::-1].hex().upper(),dev_eui=packet[10:18][::-1].hex().upper(),rjcount=int.from_bytes(packet[18:20],'little'))
        else: result.update(net_id=packet[2:5][::-1].hex().upper(),dev_eui=packet[5:13][::-1].hex().upper(),rjcount=int.from_bytes(packet[13:15],'little'))
        return result
    if mtype==0:
        if len(packet)!=23: raise ValueError('JoinRequest must be exactly 23 bytes')
        result.update(join_eui=packet[1:9][::-1].hex().upper(),dev_eui=packet[9:17][::-1].hex().upper(),dev_nonce=int.from_bytes(packet[17:19],'little'),mic=packet[-4:].hex())
        if app_key is not None: result['mic_status']='valid' if hmac.compare_digest(_cmac(app_key,packet[:-4]),packet[-4:]) else 'invalid'
        return result
    if mtype==1:
        if len(packet) not in (17,33): raise ValueError('JoinAccept must be 17 or 33 bytes')
        result['encrypted_body']=packet[1:].hex(' ')
        if app_key is None:
            result['warnings'].append('JoinAccept body is encrypted; AppKey is required for 1.0.4 decoding');return result
        plain=_aes(app_key,packet[1:]);mic=plain[-4:];body=plain[:-4]
        result.update(mic=mic.hex(),mic_status='valid' if hmac.compare_digest(_cmac(app_key,packet[:1]+body),mic) else 'invalid')
        if result['mic_status']!='valid': return result
        if body[10]&128: raise ValueError('JoinAccept OptNeg set; not a supported 1.0.4 JoinAccept')
        result.update(join_nonce=body[:3][::-1].hex().upper(),net_id=body[3:6][::-1].hex().upper(),dev_addr=body[6:10][::-1].hex().upper(),
                      dl_settings=dict(rx1_dr_offset=(body[10]>>4)&7,rx2_data_rate=body[10]&15),rx_delay_s=(body[11]&15) or 1,cflist_hex=body[12:].hex(' '))
        if body[12:]:
            result['cflist_type']=body[-1]
            if body[-1]==0: result['cflist_frequencies_hz']=[int.from_bytes(body[12+i*3:15+i*3],'little')*100 for i in range(5)]
        return result
    if len(packet)<12: raise ValueError('Truncated data frame')
    direction=0 if mtype in (2,4) else 1;name='uplink' if direction==0 else 'downlink'
    addr=packet[1:5];control=packet[5];opts_len=control&15;header_end=8+opts_len
    if header_end>len(packet)-4: raise ValueError('FOptsLen exceeds frame boundary')
    remainder=packet[header_end:-4];fport=remainder[0] if remainder else None;payload=remainder[1:] if remainder else b''
    if remainder and not payload: raise ValueError('FPort present without FRMPayload')
    if fport is not None and fport>223: result['warnings'].append('FPort is reserved or application-package-specific')
    if fport==0 and opts_len: raise ValueError('FOpts and FPort 0 cannot both carry MAC commands')
    count16=int.from_bytes(packet[6:8],'little');opts=packet[8:header_end]
    result.update(direction=name,dev_addr=addr[::-1].hex().upper(),fcnt16=count16,fport=fport,fopts_hex=opts.hex(' '),payload_hex=payload.hex(' '),mic=packet[-4:].hex(),
                  fctrl=dict(adr=bool(control&128),ack=bool(control&32),fopts_len=opts_len,**({'adr_ack_req':bool(control&64),'class_b':bool(control&16)} if direction==0 else {'rfu':bool(control&64),'fpending':bool(control&16)})))
    if version=='1.0.4': result['fopts_commands']=mac_commands(opts,name)
    if fcnt is not None:
        integer(fcnt,0,0xFFFFFFFF,'Full FCnt')
        if fcnt&0xFFFF!=count16: raise ValueError('Full FCnt low 16 bits do not match the frame')
        result['fcnt']=fcnt
    if (nwk_s_key is not None or app_s_key is not None) and fcnt is None: raise ValueError('Crypto requires explicit full 32-bit FCnt; counter rollover is never guessed')
    if nwk_s_key is not None:
        result['mic_status']='valid' if hmac.compare_digest(_data_mic(nwk_s_key,packet[:-4],addr,fcnt,direction),packet[-4:]) else 'invalid'
    payload_key=nwk_s_key if fport==0 else app_s_key
    if payload and payload_key is not None and result['mic_status']!='invalid':
        plain=_crypt_payload(payload_key,payload,addr,fcnt,direction)
        result.update(decrypted_hex=plain.hex(' '),decrypted_text=plain.decode('utf-8',errors='replace'),authenticated=result['mic_status']=='valid')
        if result['mic_status']=='not_checked': result['warnings'].append('Payload decrypted but MIC was not verified')
        if fport==0: result['payload_commands']=mac_commands(plain,name)
    return result


def encode(parameters,app_key=None,nwk_s_key=None,app_s_key=None):
    """Build 1.0.4 frames; explicit keys or explicit existing MIC/ciphertext required."""
    if not isinstance(parameters,dict): raise ValueError('Build parameters must be an object')
    p=dict(parameters);version=p.pop('version','1.0.4')
    if version!='1.0.4': raise ValueError('Frame construction supports LoRaWAN 1.0.4 only')
    kind=p.pop('message_type',None)
    if kind not in MTYPES[:6]: raise ValueError('Choose JoinRequest, JoinAccept or a data message type')
    mtype=MTYPES.index(kind);mhdr=bytes([mtype<<5])
    required=('join_eui','dev_eui','dev_nonce') if mtype==0 else ('join_nonce','net_id','dev_addr') if mtype==1 else ('dev_addr','fcnt')
    missing=[name for name in required if name not in p]
    if missing:raise ValueError('Missing build fields: '+', '.join(missing))
    if mtype==0:
        allowed={'join_eui','dev_eui','dev_nonce','mic'}
        if set(p)-allowed: raise ValueError('Unknown JoinRequest parameter')
        msg=mhdr+fixed_hex(p['join_eui'],8,'JoinEUI')[::-1]+fixed_hex(p['dev_eui'],8,'DevEUI')[::-1]+integer(p['dev_nonce'],0,65535,'DevNonce').to_bytes(2,'little')
        mic=_cmac(app_key,msg) if app_key is not None else fixed_hex(p.get('mic',''),4,'Explicit MIC (or provide AppKey)')
        packet=msg+mic
    elif mtype==1:
        allowed={'join_nonce','net_id','dev_addr','rx1_dr_offset','rx2_data_rate','rx_delay','cflist_hex'}
        if set(p)-allowed: raise ValueError('Unknown JoinAccept parameter')
        if app_key is None: raise ValueError('JoinAccept construction requires AppKey')
        cf=binary(p.get('cflist_hex',''),maximum=16)
        if len(cf) not in (0,16): raise ValueError('CFList must be empty or exactly 16 bytes')
        settings=(integer(p.get('rx1_dr_offset',0),0,7,'RX1DROffset')<<4)|integer(p.get('rx2_data_rate',0),0,15,'RX2 DR')
        body=fixed_hex(p['join_nonce'],3,'JoinNonce')[::-1]+fixed_hex(p['net_id'],3,'NetID')[::-1]+fixed_hex(p['dev_addr'],4,'DevAddr')[::-1]+bytes([settings,integer(p.get('rx_delay',1),0,15,'RxDelay')])+cf
        packet=mhdr+_aes(app_key,body+_cmac(app_key,mhdr+body),decrypt=True)
    else:
        allowed={'dev_addr','fcnt','fport','payload_hex','payload_encrypted','fopts_hex','adr','ack','adr_ack_req','class_b','fpending','mic'}
        if set(p)-allowed: raise ValueError('Unknown data-frame parameter')
        direction=0 if mtype in (2,4) else 1;addr=fixed_hex(p['dev_addr'],4,'DevAddr')[::-1];fcnt=integer(p['fcnt'],0,0xFFFFFFFF,'Full FCnt')
        opts=binary(p.get('fopts_hex',''),maximum=15);payload=binary(p.get('payload_hex',''))
        fport=p.get('fport')
        if payload: integer(fport,0,255,'FPort')
        elif fport is not None: raise ValueError('Do not specify FPort for an empty FRMPayload')
        if fport==0 and opts: raise ValueError('FOpts and FPort 0 cannot be combined')
        if direction==0 and 'fpending' in p or direction==1 and ('adr_ack_req' in p or 'class_b' in p): raise ValueError('FCtrl flag does not apply to this direction')
        control=(128 if flag(p.get('adr',False),'ADR') else 0)|(32 if flag(p.get('ack',False),'ACK') else 0)|len(opts)
        control|=((64 if flag(p.get('adr_ack_req',False),'ADRACKReq') else 0)|(16 if flag(p.get('class_b',False),'ClassB') else 0)) if direction==0 else (16 if flag(p.get('fpending',False),'FPending') else 0)
        if payload and not flag(p.get('payload_encrypted',False),'payload_encrypted'):
            key=nwk_s_key if fport==0 else app_s_key
            if key is None: raise ValueError('Plain FRMPayload requires its session key; otherwise explicitly set payload_encrypted=true')
            payload=_crypt_payload(key,payload,addr,fcnt,direction)
        msg=mhdr+addr+bytes([control])+(fcnt&65535).to_bytes(2,'little')+opts+(bytes([fport])+payload if payload else b'')
        if len(msg)+4>255: raise ValueError('PHYPayload exceeds 255 bytes')
        mic=_data_mic(nwk_s_key,msg,addr,fcnt,direction) if nwk_s_key is not None else fixed_hex(p.get('mic',''),4,'Explicit MIC (or provide NwkSKey)')
        packet=msg+mic
    return dict(version=version,message_type=kind,hex=packet.hex(' '),base64=base64.b64encode(packet).decode(),bytes=len(packet),transmitted=False)
