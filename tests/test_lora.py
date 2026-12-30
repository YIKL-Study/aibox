"""Independent protocol vectors: brocaar/lorawan phypayload_test.go; see V2.2 docs."""
import asyncio
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
import pytest
from aibox.core.lorawan import decode,encode,mac_commands
from aibox.core.lora import airtime,decode_payload,execute

APP='01'*16
NWK='02'*16
DATA='400403020180010001a694642615d6c3b582'
JOIN='AAQDAgEEAwIBBQQDAgUEAwItEGqZDhI='
ACCEPT='20493eeb51fba2116f810edb3742975142'
ROOT='00112233445566778899aabbccddeeff'


def test_independent_data_mic_ciphertext_and_full_counter():
    result=decode(DATA,fcnt=1,nwk_s_key=NWK,app_s_key=APP)
    assert result['mic_status']=='valid' and result['decrypted_text']=='hello' and result['authenticated']
    params=dict(message_type='UnconfirmedDataUp',dev_addr='01020304',fcnt=1,fport=1,payload_hex='68656c6c6f',adr=True)
    assert encode(params,nwk_s_key=NWK,app_s_key=APP)['hex'].replace(' ','')==DATA
    with pytest.raises(ValueError,match='full 32-bit'):decode(DATA,app_s_key=APP)
    with pytest.raises(ValueError,match='low 16 bits'):decode(DATA,fcnt=2,nwk_s_key=NWK)
    result=decode(DATA,fcnt=65537,nwk_s_key=NWK,app_s_key=APP)
    assert result['mic_status']=='invalid' and 'decrypted_text' not in result
    unauthenticated=decode(DATA,fcnt=1,app_s_key=APP)
    assert unauthenticated['decrypted_text']=='hello' and not unauthenticated['authenticated']


def test_independent_join_request_and_join_accept_vectors():
    request=decode(JOIN,encoding='base64',app_key=APP)
    assert request['join_eui']=='0102030401020304' and request['dev_eui']=='0203040502030405'
    assert request['dev_nonce']==4141 and request['mic_status']=='valid'
    built=encode(dict(message_type='JoinRequest',join_eui=request['join_eui'],dev_eui=request['dev_eui'],dev_nonce=4141),app_key=APP)
    assert built['base64']==JOIN
    accept=decode(ACCEPT,app_key=ROOT)
    assert accept['mic_status']=='valid' and accept['join_nonce']=='570BC7' and accept['net_id']=='221101' and accept['dev_addr']=='02031980'
    params=dict(message_type='JoinAccept',join_nonce='570BC7',net_id='221101',dev_addr='02031980',rx_delay=0)
    assert encode(params,app_key=ROOT)['hex'].replace(' ','')==ACCEPT
    assert 'dev_addr' not in decode(ACCEPT) and 'dev_addr' not in decode(ACCEPT,app_key=APP)


def test_independent_mac_payload_and_fopts_vectors():
    opts=decode('4004030201030000020305016a3798f5b64dc039',fcnt=0,nwk_s_key=APP,app_s_key=APP)
    assert opts['mic_status']=='valid' and opts['decrypted_hex']=='01 02 03 04'
    commands=opts['fopts_commands']['commands'];assert [c['name'] for c in commands]==['LinkCheckReq','LinkADRAns']
    assert commands[1]['fields']==dict(channel_mask_ack=True,data_rate_ack=False,power_ack=True)
    port0=decode('40040302010000000069369eee6aa508',fcnt=0,nwk_s_key=APP)
    assert port0['mic_status']=='valid' and [c['name'] for c in port0['payload_commands']['commands']]==['LinkCheckReq','LinkADRAns']
    assert not mac_commands('ff 01 02','uplink')['complete']
    assert not mac_commands('03 01','downlink')['complete']
    assert mac_commands('03 51 ff 00 32','downlink')['commands'][0]['fields']['nb_trans']==2


def test_strict_packet_boundaries_versions_and_no_fabricated_crypto():
    for packet in ('','0000','2049','40040302010f000001020304','410403020180010001a694642615d6c3b582'):
        with pytest.raises(ValueError):decode(packet)
    for length in range(1,12):
        with pytest.raises(ValueError):decode(bytes.fromhex(DATA)[:length])
    with pytest.raises(ValueError):decode('not base64!',encoding='base64')
    structural=decode(DATA,version='1.1')
    assert 'fopts_commands' not in structural and 'decrypted_hex' not in structural and structural['warnings']
    with pytest.raises(ValueError,match='structure-only'):decode(DATA,version='1.1',nwk_s_key=NWK)
    with pytest.raises(ValueError):encode(dict(version='1.1',message_type='JoinRequest'))
    rejoin=decode('c0000102030405060708090a0b0c0d0e0f1011',version='1.1')
    assert rejoin['rejoin_type']==0 and rejoin['mic_status']=='not_checked'
    assert decode('e00102')['opaque_hex']=='01 02'
    with pytest.raises(ValueError,match='FOpts and FPort 0'):decode('400403020101000002000100000000')


def test_build_downlink_counter_rollover_cflist_and_invalid_options():
    params=dict(message_type='ConfirmedDataDown',dev_addr='26011ABC',fcnt=65537,fport=3,payload_hex='4142',ack=True,fpending=True)
    packet=encode(params,nwk_s_key=NWK,app_s_key=APP)
    result=decode(packet['hex'],fcnt=65537,nwk_s_key=NWK,app_s_key=APP)
    assert result['mic_status']=='valid' and result['decrypted_text']=='AB' and result['fctrl']['fpending'] and result['fcnt16']==1
    with pytest.raises(ValueError):encode({**params,'class_b':False},nwk_s_key=NWK,app_s_key=APP)
    with pytest.raises(ValueError):encode({**params,'payload_hex':''},nwk_s_key=NWK)
    with pytest.raises(ValueError):encode({**params,'fcnt':-1},nwk_s_key=NWK)
    join=encode(dict(message_type='JoinAccept',join_nonce='000001',net_id='000002',dev_addr='00000003',cflist_hex='00'*16),app_key=ROOT)
    assert decode(join['hex'],app_key=ROOT)['cflist_frequencies_hz']==[0]*5
    with pytest.raises(ValueError):encode(dict(message_type='JoinAccept',join_nonce='000001',net_id='000002',dev_addr='00000003',cflist_hex='00'),app_key=ROOT)


@pytest.mark.parametrize('sf,expected',[(7,46.336),(10,288.768),(11,577.536),(12,1155.072)])
def test_classic_lora_airtime_reference_values(sf,expected):
    result=airtime(13,sf=sf)
    assert result['airtime_ms']==pytest.approx(expected)
    assert result['low_data_rate_optimization']==(sf>=11)


def test_regional_presets_duty_cycle_and_validation():
    assert airtime(13,region='EU868',data_rate=5)['airtime_ms']==pytest.approx(46.336)
    assert airtime(13,region='US915',data_rate=8,direction='downlink')['sf']==12
    duty=airtime(13,duty_cycle_percent=1)
    assert duty['min_start_to_start_s']==pytest.approx(4.6336) and duty['min_off_time_s']==pytest.approx(4.587264)
    for params in [dict(sf=6),dict(bandwidth_hz=100000),dict(payload_bytes=True),dict(low_data_rate=1),dict(region='US915',data_rate=8),dict(region='EU868',data_rate=5,sf=7),dict(duty_cycle_percent=0),dict(crc=1)]:
        with pytest.raises(ValueError):airtime(**{'payload_bytes':13,**params})


def test_payload_templates_scaling_bits_utf8_and_bounds():
    fields=[dict(name='temp',offset=0,type='i16',scale=.01),dict(name='battery',offset=2,type='u16'),dict(name='status',offset=4,type='u8',bit_offset=2,bit_length=3)]
    values=decode_payload('2909e40c1c',fields)['values']
    assert values==dict(temp=23.45,battery=3300,status=7)
    assert decode_payload('ffff',[dict(name='signed',offset=0,type='i16',endian='big')])['values']['signed']==-1
    for template in [[dict(name='x',offset=0,type='u32')],[dict(name='x',offset=0,type='u8',bit_length=9)],[dict(name='x',offset=0,type='u8',expression='anything')]]:
        with pytest.raises(ValueError):decode_payload('0102',template)


def test_env_keys_and_persistence_redaction(monkeypatch):
    from aibox.core.automation import report_data
    monkeypatch.setenv('LORA_SESSION_APP',APP);monkeypatch.setenv('LORA_SESSION_NWK',NWK)
    env=dict(app_s_key='LORA_SESSION_APP',nwk_s_key='LORA_SESSION_NWK')
    result=execute('decode',DATA,dict(fcnt=1),env)
    assert result['decrypted_text']=='hello' and APP not in json.dumps(result) and NWK not in json.dumps(result)
    settings=report_data(dict(app_key=APP,nwk_s_key=NWK,keys_env=env))
    assert settings['app_key']=='***' and settings['keys_env']==env
    with pytest.raises(ValueError):execute('decode',DATA,dict(app_s_key=APP))
    with pytest.raises(ValueError):execute('decode',DATA,keys_env={'app_key':'ABSENT_VARIABLE'})


def test_serial_reply_to_lora_template_task_and_failure_stop(tmp_path):
    from aibox.core.automation import TaskRunner,validate_task
    document=dict(version=1,name='module',steps=[dict(id='exchange',type='serial',params={'port':'TEST','text':'read'}),dict(id='fields',type='lora',params=dict(operation='payload',input_from='exchange.reply_hex',parameters={'fields':[dict(name='value',offset=0,type='u16')]})),dict(id='check',type='assert',params=dict(source='fields.values.value',op='eq',value=3300))])
    result=TaskRunner(tmp_path,handlers={'serial':lambda p,c:{'reply_hex':'e4 0c'}}).run(document)
    assert result['status']=='passed'
    document['steps'][1]['params']['parameters']['fields'][0]['type']='u32'
    result=TaskRunner(tmp_path,handlers={'serial':lambda p,c:{'reply_hex':'e4 0c'}}).run(document)
    assert result['status']=='failed' and len(result['steps'])==2
    document['steps'][1]['params']['input_from']='future.reply_hex'
    with pytest.raises(ValueError):validate_task(document)


def test_cli_and_gui_project_settings(qtbot,tmp_path,monkeypatch):
    from aibox.ui.main_window import MainWindow
    monkeypatch.setenv('APPDATA',str(tmp_path))
    window=MainWindow();qtbot.addWidget(window);page=window.lora_page
    page.keys['app_key'].setText(APP);page.decode_packet();qtbot.waitUntil(lambda:not page.active)
    assert page.last_result['mic_status']=='valid'
    settings=page.settings();assert APP not in json.dumps(settings)
    assert window.create_project(tmp_path/'lora.json')
    page.restore_settings(settings);assert not page.keys['app_key'].text()
    result=subprocess.run([sys.executable,'-m','aibox','lora','airtime','--parameters','{"payload_bytes":13}'],capture_output=True,text=True,encoding='utf-8',timeout=10)
    assert result.returncode==0 and json.loads(result.stdout)['airtime_ms']==pytest.approx(46.336)
    page.port.setCurrentText('TEST');page.command.setText('AT');captured=[]
    monkeypatch.setattr(window.automation_page,'run',lambda:captured.append(json.loads(window.automation_page.editor.toPlainText())))
    page.run_module();assert captured[0]['steps'][0]['params']['hex']=='41540d0a'
    window.close()


def test_session_lora_tool_and_resource(tmp_path):
    from tests.session_client import SessionClient
    with SessionClient(tmp_path) as client:
        result = client.call('lora_tool', {'operation': 'airtime', 'parameters': {'payload_bytes': 13}})
        body = result
        assert body['ok'] and body['data']['airtime_ms'] == pytest.approx(46.336)
        resource = client.guide('lora')
        assert 'structure only' in str(resource)


def test_real_serial_module_binary_reply_to_payload_report(tmp_path):
    if os.name=='nt':pytest.skip('POSIX pseudo-terminal required')
    import pty
    from aibox.core.automation import TaskRunner
    from aibox.core.log_writer import LogWriter
    from aibox.core.timeline import EventRecorder,query_timeline
    master,slave=pty.openpty();port=os.ttyname(slave);received=[]
    def device():
        received.append(os.read(master,1024));os.write(master,bytes.fromhex('e40c'))
    thread=threading.Thread(target=device,daemon=True);thread.start()
    writer=LogWriter(tmp_path);recorder=EventRecorder(tmp_path);writer.event_sink=recorder.from_log
    task=dict(version=1,name='module PTY',steps=[dict(id='exchange',type='serial',params=dict(port=port,text='READ',capture_s=.2,timeout=1)),dict(id='decode',type='lora',params=dict(operation='payload',input_from='exchange.reply_hex',parameters={'fields':[dict(name='battery_mv',offset=0,type='u16')]})),dict(id='check',type='assert',params=dict(source='decode.values.battery_mv',op='eq',value=3300))])
    try:result=TaskRunner(tmp_path,recorder=recorder,writer=writer).run(task)
    finally:writer.close();recorder.close();os.close(master);os.close(slave);thread.join(2)
    assert result['status']=='passed' and received==[b'READ']
    assert Path(result['report']).exists() and query_timeline(tmp_path,source='lora',task_id=result['task_id'])


def test_gui_airtime_presets_use_valid_direction_rates_and_restore(qtbot):
    from aibox.ui.main_window import MainWindow
    window=MainWindow();qtbot.addWidget(window);page=window.lora_page;c=page.air_controls
    c['region'].setCurrentText('US915');c['direction'].setCurrentText('downlink')
    parameters=json.loads(page.airtime.toPlainText())
    assert parameters['data_rate']==8 and 'sf' not in parameters and not c['sf'].isEnabled()
    assert c['sf'].currentText()=='12' and c['bandwidth_hz'].currentText()=='500000'
    saved=page.settings();page.restore_settings(saved)
    assert json.loads(page.airtime.toPlainText())==parameters
    page.restore_airtime(dict(payload_bytes=13,region='EU868',direction='uplink',data_rate=5))
    assert json.loads(page.airtime.toPlainText())['data_rate']==5
    page.restore_settings(saved)
    assert json.loads(page.airtime.toPlainText())==parameters
    c['region'].setCurrentText('custom');assert c['sf'].isEnabled() and 'sf' in json.loads(page.airtime.toPlainText())
    window.close()
