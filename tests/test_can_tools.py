import json
import subprocess
import sys
import threading
from pathlib import Path
import pytest
from aibox.core.can_tools import Database, execute, filter_frames, frame, inspect, parse_log, serialize_log

ROOT=Path(__file__).resolve().parents[1]
DBC=ROOT/'examples/can/vehicle.dbc'
LOG=ROOT/'examples/can/capture.log'
RAW='7d00fb1234010000'


def test_j1939_pdu1_pdu2_priority_and_pages():
    one=inspect(dict(id='0x18EA23AB',extended=True))['j1939']
    assert one==dict(priority=6,reserved=0,data_page=0,pdu_format=234,pdu_specific=35,pgn=59904,source=171,destination=35,pdu_type=1)
    two=inspect(dict(id='0x0DF11234',extended=True))['j1939']
    assert two['priority']==3 and two['data_page']==1 and two['pgn']==0x1f112 and two['destination'] is None
    assert 'j1939' not in inspect(dict(id='0x123'))


@pytest.mark.parametrize('value',[
    dict(id=0x800),dict(id=True),dict(id=0x20000000,extended=True),dict(id=1,extended=1),
    dict(id=1,fd=True,remote=True),dict(id=1,brs=True),dict(id=1,data='00',dlc=2),
    dict(id=1,fd=True,data='00'*9),dict(id=1,remote=True,data='00'),dict(id=1,fd=True,dlc=16),
    dict(id=1,timestamp=float('nan')),dict(id=1,timestamp=-1),dict(id=1,data='0'),dict(id=1,unknown=1)
])
def test_frame_rejects_ambiguous_invalid_fields(value):
    with pytest.raises(ValueError):frame(value)


def test_fd_wire_dlc_and_rtr():
    for dlc,size in [(9,12),(10,16),(11,20),(12,24),(13,32),(14,48),(15,64)]:
        f=frame(dict(id=0x123,fd=True,brs=True,data='ff'*size));assert f['dlc']==dlc
    assert frame(dict(id=1,remote=True,dlc=8))['data']==''


def test_dbc_known_signed_motorola_scaling_enum_and_encode():
    db=Database(DBC)
    result=db.decode(dict(id=0x123,data=RAW))
    assert result['signals']==dict(Speed=12.5,Temperature=-45,Pressure=2330,Mode=1)
    assert result['choices']==dict(Mode='Run')
    assert result['units']['Speed']=='km/h'
    encoded=db.encode('Vehicle',dict(Speed=12.5,Temperature=-45,Pressure=2330,Mode=1))
    assert encoded['data']==RAW
    with pytest.raises(ValueError,match='帧类型'):db.decode(dict(id=0x123,extended=True,data=RAW))
    with pytest.raises(ValueError,match='长度'):db.decode(dict(id=0x123,data='7d00'))
    with pytest.raises(ValueError):db.decode(dict(id=0x123,remote=True,dlc=8))


def test_dbc_multiplex_not_decoded_as_other_branch():
    db=Database(DBC)
    assert db.decode(dict(id=801,data='012a'))['signals']==dict(Selector=1,First=42)
    assert db.decode(dict(id=801,data='02ff'))['signals']==dict(Selector=2,Second=-1)


def test_dbc_strict_encode_rejects_overflow_and_missing_signals():
    db=Database(DBC)
    with pytest.raises(ValueError):db.encode('Vehicle',dict(Speed=7000,Temperature=0,Pressure=0,Mode=0))
    with pytest.raises(ValueError):db.encode('Vehicle',dict(Speed=1))
    with pytest.raises(ValueError):db.encode('Missing',{})


def test_candump_jsonl_roundtrip_and_filter_and_timestamp_order():
    text='(1.000) can0 123#1122\n(1.100) can1 00000123#R8\n(1.100) can0 123##3'+'00'*12+'\n'
    frames=parse_log(text);assert len(frames)==3
    assert frames[1]['extended'] and frames[1]['remote'] and frames[1]['dlc']==8
    assert frames[2]['brs'] and frames[2]['esi']
    for format in ('candump','jsonl'):assert parse_log(serialize_log(frames,format),format)==frames
    assert filter_frames(frames,dict(id='0x120',mask='0x7f0',extended=False))==[frames[0],frames[2]]
    assert filter_frames(frames,dict(channel='can1'))==[frames[1]]
    result=execute('log',text,dict(limit=1,offset=1));assert result['total']==3 and result['frames']==[frames[1]]


@pytest.mark.parametrize('text',[
    '(2.0) can0 123#00\n(1.0) can0 123#00', '(1) can0 20000000#00',
    '(1) can0 123##8'+'00'*12, '(1) can0 123#0', '(1) can0 123##1'+'00'*9,
    ' can0 123 [2] 11 22','(1) can0 00000800#R9'
])
def test_bad_log_line_diagnostic(text):
    with pytest.raises(ValueError,match='第 [12] 行'):parse_log(text)


def test_log_limits_cancellation_no_silent_truncation(monkeypatch):
    import aibox.core.can_tools as core
    monkeypatch.setattr(core,'MAX_FRAMES',2)
    with pytest.raises(ValueError,match='20000'):parse_log('(1) can0 123#\n'*3)
    cancel=threading.Event();cancel.set()
    with pytest.raises(ValueError,match='取消'):parse_log('(1) can0 123#',cancel=cancel)
    with pytest.raises(ValueError,match='互斥'):execute('log','(1) can0 123#',dict(path=str(LOG)))


def test_signal_time_axis_values_errors_and_relative_paths():
    result=execute('signals',parameters=dict(path='capture.log',dbc_path='vehicle.dbc',signal='Vehicle.Speed'),base_dir=LOG.parent)
    assert [p['time_s'] for p in result['points']]==pytest.approx([0,.2,.5,1])
    assert [p['value'] for p in result['points']]==[12.5,25,37.5,50]
    assert result['skipped']==2  # unknown J1939 frame and incompatible FD length, explicitly reported
    assert len(result['errors'])==2


def test_real_cli_and_task_reports(tmp_path):
    result=subprocess.run([sys.executable,'-m','aibox','can','decode','--parameters',json.dumps(dict(frame=dict(id='0x123',data=RAW),dbc_path=str(DBC)))],capture_output=True,text=True)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)['signals']['Speed']==12.5
    from aibox.core.automation import TaskRunner,load_task
    task=ROOT/'examples/tasks/can-offline.json'
    report=TaskRunner(tmp_path,task.parent).run(load_task(task))
    assert report['status']=='passed'
    assert Path(report['report']).is_file()


def test_gui_load_decode_replay_speed_pause_seek_project_isolation(qtbot):
    from aibox.ui.main_window import MainWindow
    win=MainWindow();qtbot.addWidget(win);page=win.can_page
    try:
        win.toolbox.open_tool('can');page.log_path.setText(str(LOG));page.dbc_path.setText(str(DBC));page.load()
        qtbot.waitUntil(lambda:not page.active)
        assert len(page.frames)==7 and page.table.rowCount()==7
        assert len(page.plot.points)==4
        clock=[100.];page.clock=lambda:clock[0];page.toggle_play()
        assert page.playing and win._workspace_busy()
        clock[0]+=.25;page.tick();assert page.position==pytest.approx(.25)
        page.speed.setValue(2);clock[0]+=.25;page.tick();assert page.position==pytest.approx(.75)
        page.toggle_play();assert not page.playing
        page.seek(5000);assert page.position==pytest.approx(page.times[-1]/2)
        page.toggle_play();clock[0]+=10;page.tick();assert not page.playing and page.position==page.times[-1]
        assert page.settings()['dbc_path']==str(DBC)
        page.restore_settings({});assert not page.frames and not page.plot.points and not page.playing
    finally:win.close()


def test_project_can_paths_move_with_embedded_tasks(tmp_path):
    from aibox.core.workspace import Project
    folder=tmp_path/'one';folder.mkdir()
    dbc=folder/'demo.dbc';dbc.write_text(DBC.read_text())
    task=dict(version=1,name='decode',steps=[dict(id='decode',type='can',params=dict(operation='decode',parameters=dict(dbc_path=str(dbc),frame=dict(id=291,data=RAW))))])
    project=Project.create(folder/'project.json','test',dict(can=dict(dbc_path=str(dbc),log_path=str(folder/'capture.log')),automation=dict(document=json.dumps(task))))
    saved=json.loads(project.path.read_text())['settings']
    assert saved['can']['dbc_path']=='demo.dbc'
    assert json.loads(saved['automation']['document'])['steps'][0]['params']['parameters']['dbc_path']=='demo.dbc'
    assert project.settings()['can']['dbc_path']==str(dbc)  # property resolves relative files


def test_database_catalog_and_invalid_database():
    catalog=execute('database',parameters={'dbc_path':str(DBC)})
    speed=catalog['messages'][0]['signals'][0]
    assert speed['name']=='Speed' and speed['scale']==.1 and speed['unit']=='km/h'
    assert catalog['messages'][1]['signals'][1]['multiplexer_ids']==[1]
    with pytest.raises(ValueError):Database(text='not a DBC')
    with pytest.raises(ValueError,match='没有信号'):execute('signals',parameters=dict(path=str(LOG),dbc_path=str(DBC),signal='Vehicle.Missing'))
    with pytest.raises(ValueError):Database(text=DBC.read_text()+ '\nBO_ 291 Duplicate: 1 Device\n SG_ X : 0|8@1+ (1,0) [0|255] "" Device\n')


def test_fd_dbc_encode_exact_wire_length():
    dbc='VERSION ""\nNS_ :\nBS_:\nBU_: Device\nBO_ 100 FD: 12 Device\n SG_ Count : 0|16@1+ (1,0) [0|65535] "" Device\n'
    db=Database(text=dbc)
    result=db.encode('FD',dict(Count=0x1234))
    assert result['fd'] and result['dlc']==9 and result['data']=='3412'+'00'*10
    assert db.decode(result)['signals']['Count']==0x1234
    with pytest.raises(ValueError):Database(text=dbc.replace(': 12 Device',': 9 Device')).encode('FD',dict(Count=1))


def test_gui_replay_pages_follow_large_log_without_send(qtbot,tmp_path):
    from aibox.ui.main_window import MainWindow
    path=tmp_path/'large.log';path.write_text(''.join(f'({n}.0) can0 123#\n' for n in range(1101)))
    def no_open(*args,**kwargs):raise AssertionError('Offline CAN must never open serial')
    win=MainWindow(open_port_fn=no_open);qtbot.addWidget(win);page=win.can_page
    try:
        page.log_path.setText(str(path));page.load();qtbot.waitUntil(lambda:not page.active)
        assert page.table.rowCount()==500
        page.seek(10000)
        assert page._table_offset==1000 and page.table.rowCount()==101
        assert page.table.item(100,0).text()=='1100.000000'
        assert json.loads(page.frame.toPlainText())['timestamp']==1100
        page.describe();qtbot.waitUntil(lambda:not page.active)
        assert page.output.toPlainText()  # missing DBC reports error; old replay remains usable
    finally:win.close()


def test_real_session_can_tool_project_paths_and_errors(tmp_path):
    from aibox.core.workspace import Project
    (tmp_path/'vehicle.dbc').write_text(DBC.read_text())
    project=Project.create(tmp_path/'project.json','CAN',{})
    from tests.session_client import SessionClient
    with SessionClient(tmp_path, project.path) as client:
        result = client.call('can_tool', dict(operation='decode', parameters=dict(dbc_path='vehicle.dbc', frame=dict(id='0x123', data=RAW))))
        assert result['ok'] and result['data']['signals']['Speed'] == 12.5
        bad = client.call('can_tool', dict(operation='decode', parameters=dict(dbc_path='vehicle.dbc', frame=dict(id='0x123', data='00'))))
        assert not bad['ok'] and bad['error']['code'] == 'INVALID_ARGUMENT'
        resources = client.guide('can')
        assert 'offline' in str(resources)
        catalog = client.call('can_tool', dict(operation='database', parameters=dict(dbc_path='vehicle.dbc')))
        assert catalog['data']['messages'][0]['name'] == 'Vehicle'


def test_export_refuses_source_overwrite(tmp_path):
    from aibox.ui.can_tools import CANPage
    source=tmp_path/'capture.log';original='(1) can0 123#1122\n';source.write_text(original)
    frames=parse_log(original)
    with pytest.raises(ValueError):CANPage.write_log(str(source),frames,'candump')
    assert source.read_text()==original
    dest=tmp_path/'new.jsonl';CANPage.write_log(str(dest),frames,'jsonl')
    assert parse_log(dest.read_text(),'jsonl')==frames


def test_gui_cancel_and_file_selection(qtbot,monkeypatch,tmp_path):
    from aibox.ui.main_window import MainWindow
    from aibox.ui.can_tools import FilePicker
    from PySide6.QtWidgets import QFileDialog,QPushButton
    win=MainWindow();qtbot.addWidget(win);page=win.can_page
    try:
        def work():
            page._cancel.wait(2)
            return dict(kind='operation',result=dict(cancelled=page._cancel.is_set()))
        page.start_task(work)
        page.cancel_button.click();qtbot.waitUntil(lambda:not page.active)
        assert page._cancel.is_set()
        monkeypatch.setattr(QFileDialog,'getOpenFileName',lambda *a:(str(tmp_path/'firmware.dbc'),'DBC (*.dbc)'))
        picker=next(p for p in page.findChildren(FilePicker) if p.editor is page.dbc_path)
        picker.findChild(QPushButton).click()
        assert page.dbc_path.text()==str(tmp_path/'firmware.dbc')
    finally:win.close()


def test_modern_canutils_fdf_flag_and_independent_reader(tmp_path):
    from can.io.canutils import CanutilsLogReader
    text='(1.0) can0 123##7000102030405060708090a0b\n'
    frames=parse_log(text)
    assert frames[0]['fd'] and frames[0]['brs'] and frames[0]['esi'] and frames[0]['dlc']==9
    path=tmp_path/'canutils.log';path.write_text(serialize_log(frames,'candump'))
    with CanutilsLogReader(path) as reader:messages=list(reader)
    assert len(messages)==1 and messages[0].is_fd and messages[0].bitrate_switch and messages[0].error_state_indicator
    assert bytes(messages[0].data)==bytes(range(12))
    assert parse_log('(1.0) can0 123##4')[0]['fd']  # empty FD frame, FDF flag only
