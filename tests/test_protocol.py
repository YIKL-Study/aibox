import copy
import json
import struct
import subprocess
import sys
import threading
from pathlib import Path
import pytest
from aibox.core.protocol import Template,StreamParser,execute
from aibox.core.protocol_recording import Capture,ReplayClock,load_records,dump_records,replay,ble_logger

ROOT=Path(__file__).resolve().parents[1]
DOC=json.loads((ROOT/'examples/protocol/sensor.json').read_text())
HEX='aa550a012909033f0d0a'
RAW=bytes.fromhex(HEX)
VALUES=dict(temperature=23.45,enabled=1,mode='run')


def test_known_packet_fields_enum_bits_sum_and_encode():
    template=Template(DOC);value=template.decode(RAW)
    assert value['values']==dict(command=1,temperature=23.45,enabled=1,mode=1)
    assert value['labels']==dict(mode='run')
    assert template.encode(VALUES)['hex'].replace(' ','')==HEX
    assert value['fields'][1]['offset']==4 and value['fields'][1]['raw_hex']=='29 09'
    changed=copy.deepcopy(DOC);compiled=Template(changed);changed['fields'][0]['const']=99
    assert compiled.decode(RAW)['values']['command']==1


@pytest.mark.parametrize('values',[
    dict(temperature=23.451,enabled=1,mode='run'),dict(temperature=400,enabled=1,mode='run'),
    dict(temperature=1,enabled=2,mode='run'),dict(temperature=1,enabled=1,mode='invalid'),
    dict(temperature=1,enabled=1),dict(VALUES,unknown=1),dict(VALUES,command=2),dict(VALUES,temperature=float('nan'))
])
def test_encoder_rejects_unrepresentable_missing_invalid_values(values):
    with pytest.raises(ValueError):Template(DOC).encode(values)


@pytest.mark.parametrize('change',[
    {'version':True},{'fixed_size':10},{'length':None},{'header':''},{'checksum':{'algorithm':'eval'}},
    {'checksum':{'algorithm':'SUM8','start':100}}, {'fields':[{'name':'x','offset':0,'type':'u8'}]},
    {'fields':[{'name':'x','offset':3,'type':'u8'},{'name':'x','offset':4,'type':'u8'}]},
    {'fields':[{'name':'x','offset':3,'type':'u16'},{'name':'y','offset':4,'type':'u8'}]},
    {'fields':[{'name':'x','offset':3,'type':'u8','scale':0}]},
    {'fields':[{'name':'x','offset':3,'type':'u8','bit_offset':0}]},
    {'fields':[{'name':'x','offset':4095,'type':'f64'}]},
    {'fields':[{'name':'x','offset':3,'type':'text','length':2,'scale':1}]}
])
def test_invalid_templates_rejected_before_data(change):
    document=copy.deepcopy(DOC);document.update(change)
    with pytest.raises(ValueError):Template(document)


@pytest.mark.parametrize('kind,value,size', [('u64',2**64-1,8),('i64',-2**63,8),('i16',-12345,2)])
def test_exact_integer_bounds_and_big_endian(kind,value,size):
    template=Template(dict(version=1,name='int',fixed_size=size,fields=[dict(name='value',offset=0,type=kind,endian='big')]))
    result=template.encode({'value':value})
    assert bytes.fromhex(result['hex'])==value.to_bytes(size,'big',signed=kind.startswith('i'))
    assert result['values']['value']==value


def test_big_endian_disjoint_bit_fields_use_physical_bit_positions():
    template=Template(dict(version=1,name='bits',header='aa55',fixed_size=5,checksum=dict(algorithm='SUM8'),fields=[dict(name='high',offset=2,type='u16',endian='big',bit_offset=8,bit_length=8),dict(name='low',offset=3,type='u8')]))
    result=template.encode(dict(high=0x12,low=0xab))
    assert result['hex']=='aa 55 12 ab bc' and result['values']==dict(high=18,low=171)


@pytest.mark.parametrize('algorithm,expected', [('CRC-8/SMBUS','f4'),('CRC-16/MODBUS','374b'),('CRC-16/CCITT-FALSE','b129'),('CRC-32/ISO-HDLC','2639f4cb')])
def test_standard_checksum_check_vectors(algorithm,expected):
    template=Template(dict(version=1,name='check',fixed_size=9+len(expected)//2,checksum=dict(algorithm=algorithm),fields=[dict(name='data',offset=0,type='bytes',length=9)]))
    encoded=template.encode({'data':b'123456789'.hex()})
    assert encoded['hex'].replace(' ','')==b'123456789'.hex()+expected
    wrong=bytearray.fromhex(encoded['hex']);wrong[-1]^=1
    with pytest.raises(ValueError,match='校验'):template.decode(bytes(wrong))


def test_fixed_utf8_float_and_const_float_and_nonfinite_decode():
    template=Template(dict(version=1,name='types',fixed_size=8,fields=[dict(name='word',offset=0,type='text',length=4),dict(name='float',offset=4,type='f32',const=.1)]))
    result=template.encode({'word':'温A'})
    assert result['values']['word']=='温A' and result['values']['float']==pytest.approx(.1)
    f=Template(dict(version=1,name='float',fixed_size=4,fields=[dict(name='x',offset=0,type='f32')]))
    with pytest.raises(ValueError):f.decode(struct.pack('<f',float('inf')))


def test_length_adjust_big_endian_and_explicit_filler():
    template=Template(dict(version=1,name='length',header='aa55',length=dict(offset=2,size=2,endian='big',adjust=4),fields=[dict(name='v',offset=4,type='u8')]))
    result=template.encode({'v':7},size=9,fill=0xff)
    assert result['hex']=='aa 55 00 05 07 ff ff ff ff'
    assert template.decode(bytes.fromhex(result['hex']))['values']['v']==7
    with pytest.raises(ValueError):template.decode(bytes.fromhex('aa55000107ff'))


def test_split_coalesced_noise_bad_checksum_invalid_length_and_pending():
    parser=StreamParser(Template(DOC));bad=bytearray(RAW);bad[7]^=1
    assert not parser.feed(b'noise'+RAW[:4])
    frames=parser.feed(RAW[4:]+bytes(bad)+b'\xaa\x55\x01'+RAW+RAW[:5])
    assert len(frames)==2 and frames[0]['offset']==5
    assert frames[1]['values']['temperature']==23.45
    assert parser.status()['pending_hex']==RAW[:5].hex(' ')
    assert parser.noise>=5 and parser.invalid>=2
    assert len(parser.buffer)<=4096
    result=execute('stream',parameters=dict(template=DOC,chunks=[RAW[:3].hex(),RAW[3:].hex()]))
    assert result['total']==1 and result['pending_bytes']==0


def test_cases_fail_explicitly_and_negative_case_validates_error():
    result=execute('test',parameters=dict(template=DOC,cases=[dict(data=HEX,values={'temperature':23.45}),dict(data=HEX[:-2],expect_error=True)]))
    assert result['passed']
    assert not execute('test',parameters=dict(template=DOC,cases=[dict(data=HEX,values={'temperature':0})]))['passed']
    with pytest.raises(ValueError):execute('encode',parameters=dict(template=DOC,template_path='both'))


def rec(data,time_s=0,source='serial',channel='COM9/session1',direction='RX',boundary=False):
    return dict(time_s=time_s,source=source,channel=channel,direction=direction,data=data,boundary=boundary)


def test_recording_flows_isolate_connection_direction_and_message_boundaries():
    records=[rec(RAW[:5].hex()),rec(RAW[5:].hex(),.1,channel='COM9/session2'),rec(RAW[5:].hex(),.2,direction='TX'),rec(RAW[5:].hex(),.3),rec(RAW[:5].hex(),.4,source='udp',channel='peer',boundary=True),rec(RAW[5:].hex(),.5,source='udp',channel='peer',boundary=True)]
    result=replay(Template(DOC),load_records(dump_records(records)))
    assert result['total']==1 and result['frames'][0]['record_index']==3
    assert result['frames'][0]['time_s']==.3
    assert result['boundary_residue']
    filtered=replay(Template(DOC),records,dict(direction='TX'))
    assert filtered['total']==0


@pytest.mark.parametrize('records',[
    [rec('0')],[rec(HEX,time_s=-1)],[rec(HEX,time_s=True)],[rec(HEX),rec(HEX,time_s=-.1)],
    [rec(HEX,source='Bad')],[rec(HEX,channel='')],[rec(HEX,direction='unknown')]
])
def test_bad_recording_metadata_rejected(records):
    with pytest.raises(ValueError):load_records('\n'.join(json.dumps(r) for r in records))


def test_capture_limits_do_not_block_or_silently_drop_and_cannot_export_while_active(monkeypatch):
    import aibox.core.protocol_recording as module
    capture=Capture();capture.start();capture.add('serial','COM9','RX',RAW)
    with pytest.raises(ValueError):capture.snapshot()
    monkeypatch.setattr(module,'MAX_RECORDS',1);capture.add('serial','COM9','RX',RAW)
    assert not capture.status()['active'] and capture.status()['error']
    assert capture.snapshot()[0]['data']==RAW.hex(' ')
    assert len(capture.snapshot())==1


def test_ble_typed_capture_and_truncation_stops_recording():
    capture=Capture();capture.start();logger=ble_logger(capture,'session',None)
    logger('BLE_RX',json.dumps(dict(characteristic='c1',hex=RAW[:5].hex(),seq=1)))
    logger('BLE_RX',json.dumps(dict(characteristic='c1',hex=RAW[5:].hex(),seq=2)))
    capture.stop();assert replay(Template(DOC),capture.snapshot())['total']==1
    capture.start();logger('BLE_RX',json.dumps(dict(characteristic='c1',hex=HEX,truncated=True)))
    assert not capture.status()['active'] and not capture.snapshot() and capture.status()['error']


def test_replay_clock_uses_source_intervals_and_preserves_speed_pause_seek():
    clock=[100.];model=ReplayClock([rec(HEX,0),rec(HEX,1),rec(HEX,2)],lambda:clock[0])
    model.play();clock[0]+=.5;assert model.tick()==1 and model.position==.5
    model.rate(2);clock[0]+=.5;assert model.tick()==2 and model.position==1.5
    model.pause();clock[0]+=10;assert model.tick()==2
    model.seek(.25);model.play();clock[0]+=1;assert model.tick()==3 and not model.playing


def test_task_generated_hex_then_decode_and_failed_cases_stop(tmp_path,monkeypatch):
    from aibox.core.automation import TaskRunner
    received=[]
    def serial(self,p):received.append(p['hex']);return {'reply_hex':p['hex']}
    monkeypatch.setattr(TaskRunner,'_serial',serial)
    task=dict(version=1,name='protocol',steps=[dict(id='build',type='protocol',params=dict(operation='encode',parameters=dict(template=DOC,values=VALUES))),dict(id='send',type='serial',params=dict(port='FAKE',hex_from='build.hex')),dict(id='decode',type='protocol',params=dict(operation='decode',input_from='send.reply_hex',parameters=dict(template=DOC))),dict(id='check',type='assert',params=dict(source='decode.values.temperature',op='eq',value=23.45))])
    result=TaskRunner(tmp_path).run(task);assert result['status']=='passed'
    assert received==[RAW.hex(' ')] and Path(result['report']).is_file()
    task['steps']=[dict(id='test',type='protocol',params=dict(operation='test',parameters=dict(template=DOC,cases=[dict(data=HEX,values={'temperature':0})]))),dict(id='never',type='mark',params=dict(text='NEVER'))]
    result=TaskRunner(tmp_path).run(task);assert result['status']=='failed' and len(result['steps'])==1


def test_real_cli_decode_and_failed_cases_exit_nonzero():
    result=subprocess.run([sys.executable,'-m','aibox','protocol','decode','--data',HEX,'--parameters',json.dumps(dict(template_path=str(ROOT/'examples/protocol/sensor.json')))],capture_output=True,text=True)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)['values']['temperature']==23.45
    result=subprocess.run([sys.executable,'-m','aibox','protocol','test','--parameters',json.dumps(dict(template=DOC,cases=[dict(data=HEX,values={'temperature':0})]))],capture_output=True,text=True)
    assert result.returncode==1 and not json.loads(result.stdout)['passed']


def test_gui_codec_handoff_does_not_send_and_capture_reconnects(qtbot):
    from aibox.ui.main_window import MainWindow
    from tests.test_main_window import FastFakeSerial
    port=FastFakeSerial();win=MainWindow(open_port_fn=lambda *a,**k:port);qtbot.addWidget(win);page=win.protocol_page
    try:
        page.encode();qtbot.waitUntil(lambda:not page.active)
        assert page.last_result['hex'].replace(' ','')==HEX
        page.handoff();assert win.send_input.toPlainText().replace(' ','')==HEX and not port.written
        assert win.crlf_box.currentText()=='不加' and win.checksum_box.currentText()=='无'
        win.handle_open();page.toggle_capture();sender=win._sender
        win._on_serial_data(sender,win._protocol_serial_channel,RAW)
        win.send_mode_box.setCurrentText('HEX');win.handle_send();qtbot.waitUntil(lambda:win._tx_pending==0)
        assert page.capture.status()['records']==2 and win._workspace_busy()
        page.toggle_capture();qtbot.waitUntil(lambda:not page.active)
        assert len(page.records)==2 and len(page.decoded)==2
        assert {r['direction'] for r in page.records}=={'RX','TX'}
        page.toggle_play();assert page.replay_clock.playing
        page.toggle_play();original=page.capture;page.restore_settings({});assert page.capture is original and not page.records
    finally:win.close()


def wait_for(predicate):
    import time
    deadline=time.monotonic()+3
    while time.monotonic()<deadline:
        if predicate():return
        time.sleep(.01)
    raise AssertionError('Expected event did not arrive')


def test_real_tcp_clients_have_independent_recording_channels():
    import socket
    from aibox.core.network_forward import NetworkForwarder
    from aibox.core.protocol_recording import network_observer
    capture=Capture();capture.start();server=NetworkForwarder('tcp_server','127.0.0.1:0',on_event=network_observer(capture,'tcp_server'));server.start()
    clients=[]
    try:
        address=server._sock.getsockname()
        clients=[socket.create_connection(address,timeout=2) for _ in range(2)]
        wait_for(lambda:server.status()['clients']==2)
        clients[0].sendall(RAW[:5]);clients[1].sendall(RAW[5:]);clients[0].sendall(RAW[5:]);clients[1].sendall(RAW)
        server.send_to_net(RAW)
        for client in clients:assert client.recv(100)==RAW
        wait_for(lambda:capture.status()['bytes']>=len(RAW)*4+len(RAW[5:]))
        capture.stop();records=capture.snapshot();result=replay(Template(DOC),records)
        assert result['total']==4
        assert len({r['channel'] for r in records})==2
        assert {r['direction'] for r in records}=={'RX','TX'}
    finally:
        for client in clients:client.close()
        server.stop()


def test_udp_capture_keeps_datagram_boundaries_and_full_large_datagram():
    import socket
    from aibox.core.network_forward import NetworkForwarder
    from aibox.core.protocol_recording import network_observer
    peer=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);peer.bind(('127.0.0.1',0))
    capture=Capture();capture.start();server=NetworkForwarder('udp',f'127.0.0.1:{peer.getsockname()[1]}',on_event=network_observer(capture,'udp'));server.start()
    try:
        address=('127.0.0.1',server.local_port)
        for data in (RAW[:5],RAW[5:],RAW,b'x'*5000):peer.sendto(data,address)
        wait_for(lambda:capture.status()['records']==4)
        capture.stop();records=capture.snapshot();result=replay(Template(DOC),records)
        assert result['total']==1 and result['boundary_pending_bytes']>=5
        assert len(bytes.fromhex(records[-1]['data']))==5000 and all(r['boundary'] for r in records)
    finally:peer.close();server.stop()


def test_real_session_protocol_and_project_relative_templates(tmp_path):
    from aibox.core.workspace import Project
    (tmp_path/'sensor.json').write_text(json.dumps(DOC))
    project=Project.create(tmp_path/'project.json','protocol',{})
    from tests.session_client import SessionClient
    with SessionClient(tmp_path, project.path) as client:
        result = client.call('protocol_tool', dict(operation='encode', parameters=dict(template_path='sensor.json', values=VALUES)))
        assert result['ok'] and result['data']['hex'].replace(' ', '') == HEX
        bad = client.call('protocol_tool', dict(operation='decode', data='aa55', parameters=dict(template_path='sensor.json')))
        assert not bad['ok'] and bad['error']['code'] == 'INVALID_ARGUMENT'
        assert 'length value + adjust' in str(client.guide('protocol'))


def test_project_paths_and_roundtrip_reset_capture(tmp_path,qtbot):
    from aibox.core.workspace import Project
    from aibox.ui.main_window import MainWindow
    path=tmp_path/'sensor.json';path.write_text(json.dumps(DOC))
    task=dict(version=1,name='decode',steps=[dict(id='decode',type='protocol',params=dict(operation='decode',data=HEX,parameters=dict(template_path=str(path))))])
    project=Project.create(tmp_path/'project.json','protocol',dict(protocol=dict(template_path=str(path),record_path=str(tmp_path/'capture.jsonl')),automation=dict(document=json.dumps(task))))
    assert project.data['settings']['protocol']['template_path']=='sensor.json'
    assert json.loads(project.data['settings']['automation']['document'])['steps'][0]['params']['parameters']['template_path']=='sensor.json'
    assert project.settings()['protocol']['template_path']==str(path)
    win=MainWindow();qtbot.addWidget(win)
    try:
        page=win.protocol_page;page.capture.start();page.capture.add('serial','COM9','RX',RAW)
        assert win._workspace_busy()
        page.capture.stop();page.restore_settings({});assert not page.capture.snapshot()
    finally:win.close()


def test_gui_import_filter_restore_and_invalid_import_preserves_data(qtbot,tmp_path,monkeypatch):
    from aibox.ui.main_window import MainWindow
    from PySide6.QtWidgets import QFileDialog
    path=tmp_path/'record.jsonl';records=[rec(HEX),rec(HEX,.5,direction='TX')];path.write_text(dump_records(records))
    win=MainWindow();qtbot.addWidget(win);page=win.protocol_page
    try:
        capture=page.capture;monkeypatch.setattr(QFileDialog,'getOpenFileName',lambda *a:(str(path),''))
        page.import_recording();qtbot.waitUntil(lambda:not page.active)
        assert len(page.records)==2 and page.capture is capture
        page.direction.setCurrentText('RX');page.parse_recording();qtbot.waitUntil(lambda:not page.active);assert len(page.records)==1
        page.direction.setCurrentText('全部');page.parse_recording();qtbot.waitUntil(lambda:not page.active);assert len(page.records)==2
        path.write_text('invalid')
        page.import_recording();qtbot.waitUntil(lambda:not page.active);assert len(page.records)==2
    finally:win.close()


@pytest.mark.skipif(sys.platform=='win32',reason='POSIX PTY unavailable on Windows; CLI and GUI run on both platforms')
def test_real_serial_protocol_build_reply_decode_task_with_pty(tmp_path,monkeypatch):
    import os,pty
    from aibox.core.automation import TaskRunner
    master,slave=pty.openpty();port=os.ttyname(slave);received=[]
    def board():
        request=os.read(master,100);received.append(request);os.write(master,request)
    thread=threading.Thread(target=board,daemon=True);thread.start()
    # Force the explicit direct-port path, independent of unrelated GUI runtime records.
    monkeypatch.setattr('aibox.core.runtime_info.list_runtime',lambda:[])
    task=dict(version=1,name='PTY protocol',steps=[dict(id='build',type='protocol',params=dict(operation='encode',parameters=dict(template=DOC,values=VALUES))),dict(id='send',type='serial',params=dict(port=port,hex_from='build.hex',expect='U',timeout=2)),dict(id='decode',type='protocol',params=dict(operation='decode',input_from='send.reply_hex',parameters=dict(template=DOC))),dict(id='check',type='assert',params=dict(source='decode.values.temperature',op='eq',value=23.45))])
    try:
        result=TaskRunner(tmp_path).run(task)
        assert result['status']=='passed',result
        assert received==[RAW]
    finally:os.close(master);os.close(slave);thread.join(2)


def test_scaled_float_output_can_be_encoded_again_without_losing_integer_precision():
    template=Template(dict(version=1,name='scaled',fixed_size=1,fields=[dict(name='x',offset=0,type='u8',scale=.1)]))
    decoded=template.decode(b'\x03')
    assert template.encode(decoded['values'])['hex']=='03'


def test_example_offline_task_and_recording_pagination(tmp_path):
    from aibox.core.automation import TaskRunner,load_task
    path=ROOT/'examples/tasks/protocol-offline.json'
    result=TaskRunner(tmp_path,path.parent).run(load_task(path));assert result['status']=='passed'
    value=execute('replay',parameters=dict(template=DOC,path=str(ROOT/'examples/protocol/capture.jsonl'),offset=1,limit=1))
    assert value['total']==3 and len(value['frames'])==1 and value['frames'][0]['direction']=='TX'


def test_session_task_generated_hex_uses_exact_gui_bridge_without_fallback(tmp_path,monkeypatch):
    from aibox.core.ai_bridge import AIBridgeServer
    from aibox.core.tool_service import ToolService
    from aibox.core.automation import TaskRunner
    from tests.test_cli_session import wait_job
    requests=[]
    def handler(req):requests.append(req);return dict(ok=True,reply_hex=req['hex'])
    bridge=AIBridgeServer(handler);port=bridge.start()
    monkeypatch.setattr('aibox.core.runtime_info.list_runtime',lambda:[dict(connected=True,port='COM9',bridge_port=port,bridge_protocol=2)])
    def no_direct(*a,**k):raise AssertionError('Must not bypass GUI serial ownership')
    monkeypatch.setattr(TaskRunner,'_serial',no_direct)
    service=ToolService(tmp_path)
    task=dict(version=1,name='CLI build/send',steps=[dict(id='build',type='protocol',params=dict(operation='encode',parameters=dict(template=DOC,values=VALUES))),dict(id='send',type='serial',params=dict(port='COM9',hex_from='build.hex')),dict(id='decode',type='protocol',params=dict(operation='decode',input_from='send.reply_hex',parameters=dict(template=DOC)))])
    try:
        job=service.start_task(task)['job_id'];result=wait_job(service,job)
        assert result['state']=='passed',result
        assert len(requests)==1 and requests[0]['hex']==HEX
        assert requests[0]['permit']['key']
        assert result['result']['steps'][2]['result']['values']['temperature']==23.45
    finally:service.close();bridge.stop()


def test_stream_and_recording_cancel_are_observable():
    cancel=threading.Event();cancel.set()
    with pytest.raises(ValueError,match='取消'):StreamParser(Template(DOC)).feed(RAW,cancel)
    with pytest.raises(ValueError,match='取消'):load_records(json.dumps(rec(HEX)),cancel)


def test_ble_explicit_read_does_not_discard_pending_notification_bytes():
    capture=Capture();capture.start();logger=ble_logger(capture,'session',None)
    logger('BLE_RX',json.dumps(dict(characteristic='c1',hex=RAW[:5].hex(),seq=1)))
    logger('BLE_RX',json.dumps(dict(characteristic='c1',hex=HEX)))
    logger('BLE_RX',json.dumps(dict(characteristic='c1',hex=RAW[5:].hex(),seq=2)))
    capture.stop();result=replay(Template(DOC),capture.snapshot())
    assert result['total']==2
    assert len({r['channel'] for r in capture.snapshot()})==2
    assert result['boundary_pending_bytes']==0
