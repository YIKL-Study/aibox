"""Reference wire vectors, malformed inputs and real public entry points."""
import asyncio
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import pytest
from aibox.core.iot_codec import execute, MAX_BYTES, MAX_NODES, MAX_DEPTH


def encode(fmt, *nodes, **parameters):
    return execute(fmt,'encode',parameters=dict(document={'format':fmt,'version':1,'items':list(nodes)},**parameters))


def roundtrip(fmt, data, **p):
    result=execute(fmt,'decode',data,p)
    rebuilt=execute(fmt,'encode',parameters=dict(document=result['document'],**p))
    assert bytes.fromhex(rebuilt['hex'])==bytes.fromhex(data)
    return result


# RFC 8949 Appendix A, including negative uint64 range and indefinite items.
@pytest.mark.parametrize('wire,value',[
    ('00',0),('17',23),('1818',24),('1903e8',1000),('1a000f4240',1000000),
    ('1bffffffffffffffff',2**64-1),('20',-1),('29',-10),('3903e7',-1000),('3bffffffffffffffff',-2**64),
    ('f4',False),('f5',True),('f6',None),('60',''),('6449455446','IETF'),('62c3bc','ü'),('63e6b0b4','水'),
    ('80',[]),('83010203',[1,2,3]),('9f018202039f0405ffff',[1,[2,3],[4,5]]),
    ('a26161016162820203',{'a':1,'b':[2,3]}),('bf61610161629f0203ffff',{'a':1,'b':[2,3]}),
    ('7f657374726561646d696e67ff','streaming'),('f90000',0.0),('f98000',-0.0),('f93c00',1.0),
    ('fa47c35000',100000.0),('fb3ff199999999999a',1.1)
])
def test_rfc8949_vectors_roundtrip_and_plain_json(wire,value):
    result=roundtrip('cbor',wire)
    assert result['json']==value
    json.dumps(result,allow_nan=False)


@pytest.mark.parametrize('wire,kind',[
    ('4401020304','bytes'),('5f42010243030405ff','bytes'),('c074323031332d30332d32315432303a30343a30305a','tag'),
    ('c249010000000000000000','tag'),('f7','undefined'),('f0','simple'),('f818','invalid'),
    ('f820','simple'),('f8ff','simple'),('a2016161016162','map'),('a1810102','map'),
    ('f97c00','float'),('f9fc00','float'),('f97e00','float')
])
def test_cbor_typed_non_json_values_preserve_information(wire,kind):
    if kind=='invalid':
        with pytest.raises(ValueError):execute('cbor','decode',wire)
        return
    result=roundtrip('cbor',wire)
    assert result['document']['items'][0]['type']==kind and 'json_unavailable' in result
    json.dumps(result,allow_nan=False)


def test_cbor_sequence_and_spans_are_absolute_not_hex_character_indices():
    result=roundtrip('cbor','a1 61 61 82 01 19 01 00')
    node=result['document']['items'][0]['entries'][0]['value']['items'][1]
    assert node['span']==dict(offset=5,length=3,value_offset=6,value_length=2)
    with pytest.raises(ValueError,match='多余'):execute('cbor','decode','01 02')
    result=roundtrip('cbor','01 02',sequence=True)
    assert result['json']==[1,2]
    assert result['document']['items'][1]['span']['offset']==1


@pytest.mark.parametrize('wire',[
    '', '18','19ff','5a00040001','63ffffff','ff','1c','1d','1e','1f','3f','df','fc',
    '9f01','bf0102','bf01ff','5f6161ff','5f5f40ffff','7f62c328ff',
    'a101', 'c0', 'f818','f81f','fa0000', '8201', '1bffffffffffffff'
])
def test_cbor_malformed_truncated_reserved_and_bad_utf8(wire):
    with pytest.raises(ValueError):execute('cbor','decode',wire)


# Matter TLV control values and little-endian tags/types from connectedhomeip TLVTypes/TLVTags.
@pytest.mark.parametrize('wire,kind,value',[
    ('00ff','int',-1),('010080','int',-32768),('0200000080','int',-2**31),('030000000000000080','int',-2**63),
    ('04ff','uint',255),('05ffff','uint',65535),('06ffffffff','uint',2**32-1),('07ffffffffffffffff','uint',2**64-1),
    ('08','bool',False),('09','bool',True),('0a0000803f','float',1.0),('0b000000000000f03f','float',1.0),
    ('0c03e6b0b4','text','水'),('0d0300616263','text','abc'),('0e0100000041','text','A'),('0f0000000000000000','text',''),
    ('1003010203','bytes','01 02 03'),('110100ff','bytes','ff'),('1200000000','bytes',''),('130000000000000000','bytes',''),
    ('14','null',None),('0a0000807f','float','Infinity')
])
def test_matter_all_scalar_types_and_widths(wire,kind,value):
    result=roundtrip('matter',wire);node=result['document']['items'][0]
    assert node['type']==kind and node['value']==value
    json.dumps(result,allow_nan=False)


@pytest.mark.parametrize('wire,tag',[
    ('4401002a',{'kind':'common','number':1,'width':2}),
    ('64010000002a',{'kind':'common','number':1,'width':4}),
    ('8401002a',{'kind':'implicit','number':1,'width':2}),
    ('a4010000002a',{'kind':'implicit','number':1,'width':4}),
    ('c434127856bc9a2a',{'kind':'qualified','vendor':0x1234,'profile':0x5678,'number':0x9abc,'width':2}),
    ('e434127856efcdab902a',{'kind':'qualified','vendor':0x1234,'profile':0x5678,'number':0x90abcdef,'width':4})
])
def test_matter_profile_tag_forms_and_endian(wire,tag):
    result=roundtrip('matter',wire)
    assert result['document']['items'][0]['tag']==tag


def test_matter_nested_structure_list_array_context_and_byte_spans():
    wire='15 24 00 2a 2c 01 03 4c 45 44 36 02 09 08 18 37 03 14 24 04 07 18 18'
    result=roundtrip('matter',wire)
    root=result['document']['items'][0];assert root['span']['length']==23
    text=root['items'][1];assert text['value']=='LED'
    assert text['span']==dict(offset=4,length=6,value_offset=7,value_length=3)
    assert root['items'][2]['items'][1]['value'] is False
    # span is an annotation, not an input authority.
    doc=copy.deepcopy(result['document']);doc['items'][0]['span']={'offset':999,'length':0}
    assert execute('matter','encode',parameters={'document':doc})['hex']==result['hex']


@pytest.mark.parametrize('wire',[
    '', '18', '38', '19','1f', '24 00 01', '15 04 01 18', '16 24 00 01 18',
    '15 24 00 01', '15 38', '15 58 00 00', '0c 03 c3 28 ff', '10 ff 00',
    '44 01', 'c4 01 00 00', '0b 0000', '0f ffffffffffffffff'
])
def test_matter_malformed_invalid_container_tags_or_utf8(wire):
    with pytest.raises(ValueError):execute('matter','decode',wire)


@pytest.mark.parametrize('fmt,node',[
    ('cbor',{'type':'uint','value':True}),('cbor',{'type':'negative','value':0}),
    ('cbor',{'type':'uint','value':2**64}),('cbor',{'type':'negative','value':-2**64-1}),
    ('cbor',{'type':'uint','value':24,'width':0}),('cbor',{'type':'uint','value':256,'width':1}),
    ('cbor',{'type':'float','value':1,'width':0}),('cbor',{'type':'simple','value':24}),
    ('cbor',{'type':'bytes','value':'0g'}),('cbor',{'type':'bytes','value':'00','chunks':[]}),
    ('cbor',{'type':'bytes','indefinite':True,'value':'','chunks':[]}),
    ('cbor',{'type':'bool','value':1}),('cbor',{'type':'null','value':0}),
    ('cbor',{'type':'array','items':[],'indefinite':True,'width':1}),
    ('cbor',{'type':'map','entries':[{'key':{'type':'uint','value':1}}]}),
    ('matter',{'type':'int','value':128,'width':1}),('matter',{'type':'uint','value':-1}),
    ('matter',{'type':'int','value':-2**63-1}),('matter',{'type':'float','width':2,'value':1}),
    ('matter',{'type':'uint','value':1,'tag':{'kind':'context','number':256}}),
    ('matter',{'type':'uint','value':1,'tag':{'kind':'qualified','number':1,'vendor':-1,'profile':1}}),
    ('matter',{'type':'null','tag':{'kind':'anonymous','number':1}}),
    ('matter',{'type':'array','items':[{'type':'uint','tag':{'kind':'common','number':1},'value':1}]}),
    ('matter',{'type':'text','value':'x','indefinite':True}),
    ('matter',{'type':'uint','value':1,'unknown':42})
])
def test_encoder_rejects_bad_types_tags_overflow_and_conflicting_fields(fmt,node):
    with pytest.raises(ValueError):encode(fmt,node)


def test_cbor_plain_json_encode_and_64bit_matter_signed_width_choice():
    value={'name':'灯','count':2**64-1,'low':-2**64,'items':[True,False,None,-1,1.25]}
    assert execute('cbor','encode',parameters={'json':value})['json']==value
    with pytest.raises(ValueError):execute('cbor','encode',parameters={'json':float('nan')})
    assert encode('matter',dict(type='int',value=-129))['hex']=='01 7f ff'
    assert encode('matter',dict(type='int',value=2**63-1))['document']['items'][0]['width']==8


def test_limits_cancellation_and_bounded_file_input(tmp_path):
    for fmt,data in [('cbor','81'*(MAX_DEPTH+2)+'00'),('matter','16'*(MAX_DEPTH+2)+'14'+'18'*(MAX_DEPTH+2))]:
        with pytest.raises(ValueError,match='深度'):execute(fmt,'decode',data)
    with pytest.raises(ValueError,match='节点'):execute('cbor','decode','9f'+'00'*MAX_NODES+'ff')
    with pytest.raises(ValueError,match='节点'):encode('cbor',dict(type='array',items=[dict(type='null')]*MAX_NODES))
    with pytest.raises(ValueError,match='256'):execute('matter','decode','14'*(MAX_BYTES+1))
    path=tmp_path/'large.bin';path.write_bytes(b'\x14'*(MAX_BYTES+1))
    with pytest.raises(ValueError,match='256'):execute('matter','decode',parameters={'path':str(path)})
    event=threading.Event();event.set()
    with pytest.raises(ValueError,match='取消'):execute('cbor','encode',parameters={'json':[1]},cancel=event)
    with pytest.raises(ValueError,match='取消'):execute('cbor','decode','00',cancel=event)
    path=tmp_path/'温度.bin';path.write_bytes(bytes.fromhex('a1616101'))
    assert execute('cbor','decode',parameters={'path':path.name},base_dir=tmp_path)['json']=={'a':1}
    with pytest.raises(ValueError):execute('cbor','decode','01',{'path':str(path)})
    with pytest.raises(ValueError):execute('cbor','decode','0')
    with pytest.raises(ValueError):execute('cbor','decode','0x01')


@pytest.mark.parametrize('output_encoding',[None,'ascii'])
def test_real_cli_roundtrip_and_error(output_encoding):
    env=dict(os.environ)
    if output_encoding:env['PYTHONIOENCODING']=output_encoding
    result=subprocess.run([sys.executable,'-m','aibox','codec','cbor','encode','--parameters',json.dumps({'json':{'灯🙂':True}})],text=True,capture_output=True,timeout=30,env=env)
    assert result.returncode==0 and json.loads(result.stdout)['json']=={'灯🙂':True}
    result=subprocess.run([sys.executable,'-m','aibox','codec','matter','decode','--data','15'],text=True,capture_output=True,timeout=30,env=env)
    assert result.returncode==1 and result.stderr and not result.stdout


def test_automation_codec_results_bindings_assertions_and_relative_binary(tmp_path):
    from aibox.core.automation import TaskRunner,validate_task
    task=dict(version=1,name='codec',steps=[
        dict(id='build',type='codec',params={'format':'cbor','operation':'encode','parameters':{'json':{'ok':True}}}),
        dict(id='read',type='codec',params={'format':'cbor','operation':'decode','input_from':'build.hex'}),
        dict(id='check',type='assert',params={'source':'read.json.ok','op':'eq','value':True})])
    report=TaskRunner(tmp_path).run(task)
    assert report['status']=='passed'
    invalid=copy.deepcopy(task);invalid['steps'][1]['params']['input_from']='future.hex'
    with pytest.raises(ValueError):validate_task(invalid)
    wire=tmp_path/'payload.bin';wire.write_bytes(b'\xf5')
    task['steps'][1]['params']={'format':'cbor','operation':'decode','parameters':{'path':wire.name}}
    task['steps'][2]['params']['source']='read.json'
    assert TaskRunner(tmp_path,base_dir=tmp_path).run(task)['status']=='passed'


def test_gui_tree_byte_selection_staging_no_auto_send_stale_output_and_restore(qtbot):
    from aibox.ui.main_window import MainWindow
    win=MainWindow();qtbot.addWidget(win);page=win.codec_page
    page.sample();qtbot.waitUntil(lambda:not page.active,timeout=5000)
    assert page.last_result and page.last_result['format']=='matter'
    node=page.tree.topLevelItem(0).child(1);page.tree.setCurrentItem(node)
    assert page.bytes_view.textCursor().selectedText()=='2c 01 03 4c 45 44'
    win.crlf_box.setCurrentText('\\r\\n');win.checksum_box.setCurrentText('累加和8')
    page.handoff();assert win._reader is None and win.send_mode_box.currentText()=='HEX'
    assert win.crlf_box.currentText()=='不加' and win.checksum_box.currentText()=='无'
    saved=page.settings();page.packet.setPlainText('15');assert page.last_result is None
    page.handoff();assert win.send_input.toPlainText()==saved['data']
    page.restore_settings(saved);assert page.last_result is None and page.document.toPlainText()==saved['document']
    page.decode();qtbot.waitUntil(lambda:not page.active,timeout=5000)
    page.format.setCurrentText('cbor');page.sample();qtbot.waitUntil(lambda:not page.active,timeout=5000)
    assert page.last_result['json']['ok'] is True
    page.use_plain_json();assert page.plain.isChecked() and page.last_result is None
    page.encode();qtbot.waitUntil(lambda:not page.active,timeout=5000)
    assert page.last_result['json']['ok'] is True
    page.packet.setPlainText('ff');page.decode();qtbot.waitUntil(lambda:not page.active,timeout=5000)
    assert page.last_result is None and page.tree.topLevelItemCount()==0
    win.close()


def test_real_session_codec_tool_and_resource(tmp_path):
    from tests.session_client import SessionClient
    with SessionClient(tmp_path) as client:
        assert 'codec_tool' in client.tools()
        result = client.call('codec_tool', {'format': 'matter', 'operation': 'decode', 'data': '15 24 00 2a 18'})
        assert result['ok'] and result['data']['document']['items'][0]['items'][0]['value'] == 42
        result = client.call('codec_tool', {'format': 'cbor', 'operation': 'encode', 'parameters': {'json': {'ok': True}}})
        assert result['ok'] and result['data']['json'] == {'ok': True}
        result = client.call('codec_tool', {'format': 'cbor', 'operation': 'decode', 'data': 'ff'})
        assert not result['ok'] and result['error']['code'] == 'INVALID_ARGUMENT'
        resource = client.guide('codec')
        assert resource['transport'] == 'offline'


def test_project_codec_settings_and_task_paths_survive_export_and_move(tmp_path):
    from aibox.core.workspace import Project, validate_settings
    source=tmp_path/'source';source.mkdir();(source/'payload.bin').write_bytes(b'\xf5')
    task={'version':1,'name':'file','steps':[{'id':'read','type':'codec','params':{'format':'cbor','operation':'decode','parameters':{'path':str(source/'payload.bin')}}}]}
    project=Project.create(source/'board.json','Board',{'codec':{'format':'cbor','sequence':False,'plain':True,'data':'f5','document':'true'},'automation':{'document':json.dumps(task)}})
    assert project.settings()['codec']['data']=='f5'
    output=project.export(tmp_path/'exported'/'board.json')
    cached=json.loads(output.settings()['automation']['document'])
    assert Path(cached['steps'][0]['params']['parameters']['path'])==source/'payload.bin'
    for settings in ({'codec':{'sequence':'false'}},{'codec':{'document':{}}},{'codec':{'format':'unknown'}}):
        with pytest.raises(ValueError):validate_settings(settings)


def test_gui_projects_reset_codec_and_refuse_switch_during_background_work(qtbot,tmp_path):
    from aibox.core.workspace import Project, MemoryStore
    from aibox.ui.main_window import MainWindow
    first=Project.create(tmp_path/'a.json','A',{'codec':{'format':'cbor','data':'f5','document':''}})
    second=Project.create(tmp_path/'b.json','B',{})
    win=MainWindow(cfg=MemoryStore());qtbot.addWidget(win);assert win.open_project(first.path)
    page=win.codec_page;page.decode();qtbot.waitUntil(lambda:not page.active,timeout=5000)
    assert page.last_result['json'] is True
    started=threading.Event();release=threading.Event()
    def work():
        started.set();release.wait(5)
        return execute('cbor','decode','f5')
    page.start_task(work)
    assert started.wait(2) and win._workspace_busy()
    assert not win.open_project(second.path)
    release.set();qtbot.waitUntil(lambda:not page.active,timeout=5000)
    assert win.open_project(second.path)
    assert page.last_result is None and not page.document.toPlainText()
    assert win.open_project(first.path)
    assert page.format.currentText()=='cbor' and page.packet.toPlainText()=='f5'
    win.close()
