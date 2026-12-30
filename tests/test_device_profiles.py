import copy
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
import pytest
from aibox.core.workspace import Project
from aibox.core.device_profiles import DeviceProfiles,execute,validate_profile,validate_catalog,project_lock,FORMAT

ROOT=Path(__file__).resolve().parents[1]


def setup_project(tmp_path):
    path=tmp_path/'board';path.mkdir()
    (path/'sensor.json').write_text((ROOT/'examples/protocol/sensor.json').read_text(),encoding='utf-8')
    (path/'vehicle.dbc').write_text((ROOT/'examples/can/vehicle.dbc').read_text(),encoding='utf-8')
    (path/'firmware.bin').write_bytes(bytes(range(16)))
    task=dict(version=1,name='offline profile',steps=[dict(id='identity',type='mark',params=dict(text='@device.name')),dict(id='read',type='protocol',params=dict(operation='decode',data='aa550a012909033f0d0a',parameters=dict(template_path='@device.protocol_template'))),dict(id='check',type='assert',params=dict(source='read.values.temperature',op='eq',value=23.45))])
    (path/'test.json').write_text(json.dumps(task),encoding='utf-8')
    project=Project.create(path/'project.aibox.json','Board project',dict(port='GLOBAL',baud=115200,clean=dict(keep_days=1,total_mb=2)))
    return project


def settings(port='COM9'):
    return dict(port=port,baud=57600,serial_params=dict(databits='8',parity='Even',stopbits='1'),flash=dict(boot_firmware='firmware.bin',probe_firmware='firmware.bin',boot_protocol='ymodem'),ble=dict(device='ble-id',characteristic='1234',timeout=10),protocol=dict(template_path='sensor.json'),can=dict(dbc_path='vehicle.dbc'),automation=dict(task_path='test.json'),quick_buttons=['AT','PING'],send_history=['HELLO'])


def test_legacy_projects_and_profile_crud_resources_and_select(tmp_path):
    project=setup_project(tmp_path);manager=DeviceProfiles(project)
    assert manager.list()==dict(active=None,profiles=[])
    a=manager.save('Sensor A',settings(),profile_id='sensor_a',board='STM32',notes='test')
    assert Path(a['settings']['flash']['boot_firmware'])==project.path.parent/'firmware.bin'
    assert manager.check('sensor_a')['ok']
    b=manager.save('Sensor B',dict(port='COM10',baud=9600),profile_id='sensor_b')
    manager.select(a['id']);assert project.settings()['port']=='COM9'
    assert project.data['devices']['active']=='sensor_a'
    manager.select(b['id']);assert project.settings()['port']=='COM10'
    assert 'flash' not in project.settings() and project.settings()['clean']['keep_days']==1
    with pytest.raises(ValueError,match='活动'):manager.remove('sensor_b')
    manager.select(None);manager.remove('sensor_b')
    assert Project.open(project.path).data['devices']['profiles'][0]['id']=='sensor_a'


def test_profile_export_import_and_project_export_rebase_paths(tmp_path):
    project=setup_project(tmp_path);manager=DeviceProfiles(project);manager.save('A',settings(),profile_id='sensor_a')
    folder=tmp_path/'export';folder.mkdir();target=folder/'sensor.device.json'
    manager.export_file('sensor_a',target)
    exported=json.loads(target.read_text())
    assert exported['settings']['protocol']['template_path']=='../board/sensor.json'
    with pytest.raises(ValueError):manager.export_file('sensor_a',target)
    other=Project.create(tmp_path/'other.aibox.json','Other',{})
    imported=DeviceProfiles(other).import_file(target)
    assert imported['settings']['protocol']['template_path']==str(project.path.parent/'sensor.json')
    with pytest.raises(ValueError,match='已存在'):DeviceProfiles(other).import_file(target)
    clone=project.export(folder/'project.aibox.json')
    assert DeviceProfiles(clone).get('sensor_a')['settings']['can']['dbc_path']==str(project.path.parent/'vehicle.dbc')
    # Relative references survive moving the project and resources together.
    copied=tmp_path/'moved';shutil.copytree(project.path.parent,copied)
    moved=DeviceProfiles(Project.open(copied/'project.aibox.json')).get('sensor_a')
    assert moved['settings']['protocol']['template_path']==str(copied/'sensor.json')


def test_stale_file_lock_gui_ownership_and_snapshot_guard(tmp_path,monkeypatch):
    project=setup_project(tmp_path);stale=Project.open(project.path);manager=DeviceProfiles(project)
    manager.save('A',settings(),profile_id='sensor_a')
    with pytest.raises(ValueError,match='变化'):DeviceProfiles(stale).save('B',{},profile_id='sensor_b')
    with project_lock(project.path):
        with pytest.raises(ValueError,match='进程'):manager.save('B',{},profile_id='sensor_b')
    monkeypatch.setattr('aibox.core.runtime_info.list_runtime',lambda:[dict(pid=12345,project_path=str(project.path))])
    with pytest.raises(ValueError,match='GUI'):manager.save('B',{},profile_id='sensor_b')
    DeviceProfiles(project,owner_pid=12345).save('B',{},profile_id='sensor_b')
    assert len(manager.list()['profiles'])==2


def test_profile_task_binds_without_hardware_and_executes_existing_runner(tmp_path):
    from aibox.core.automation import TaskRunner
    project=setup_project(tmp_path);manager=DeviceProfiles(project);manager.save('Sensor',settings(),profile_id='sensor')
    value=manager.task('sensor');doc=value['document']
    assert doc['steps'][0]['params']['text']=='Sensor'
    assert doc['steps'][1]['params']['parameters']['template_path']==str(project.path.parent/'sensor.json')
    result=TaskRunner(tmp_path/'logs').run(doc);assert result['status']=='passed'
    assert result['name'].startswith('Sensor · ')
    profile=manager.get('sensor');profile['settings']['automation']['document']=json.dumps(dict(version=1,name='bindings',steps=[dict(id='send',type='serial',params=dict(port='@device.port',baud='@device.baud',text='AT'))]))
    manager.save('Sensor',profile['settings'],profile_id='sensor')
    params=manager.task('sensor')['document']['steps'][0]['params']
    assert params['port']=='COM9' and params['baud']==57600


@pytest.mark.parametrize('change',[
    dict(version=True),dict(id='../bad'),dict(name=''),dict(settings={'port':123}),dict(settings={'ui':{'font_size':9}}),dict(settings={'unknown':{}}),dict(settings={'ble':{'timeout':'10'}}),dict(settings={'protocol':{'template':[]}}),dict(settings={'can':{'speed':float('nan')}})
])
def test_bad_profiles_rejected(change):
    value=dict(format=FORMAT,version=1,id='board',name='Board',settings={});value.update(change)
    with pytest.raises((ValueError,TypeError)):validate_profile(value)


def test_duplicate_catalog_active_missing_and_resource_errors(tmp_path):
    profile=dict(format=FORMAT,version=1,id='board',name='Board',settings={})
    with pytest.raises(ValueError):validate_catalog(dict(version=1,active=None,profiles=[profile,profile]))
    with pytest.raises(ValueError):validate_catalog(dict(version=1,active='missing',profiles=[]))
    project=setup_project(tmp_path);manager=DeviceProfiles(project);manager.save('A',dict(flash=dict(boot_firmware='missing.bin'),protocol=dict(template_path='bad.json')),profile_id='sensor_a')
    (project.path.parent/'bad.json').write_text('{}')
    value=manager.check('sensor_a');assert not value['ok'] and value['resources'][1]['error']
    with pytest.raises(ValueError):manager.select('sensor_a')
    assert manager.list()['active'] is None


def test_known_credentials_and_transient_state_are_not_copied(tmp_path):
    project=setup_project(tmp_path);manager=DeviceProfiles(project)
    value=settings();value['ble']['password']='SECRET';value['lora']={'build':json.dumps({'app_key':'SECRET_LORA'})};value['can']['log_path']='old.log';value['protocol']['record_path']='old.jsonl';value['automation']['report_path']='old-report.json'
    saved=manager.save('A',value,profile_id='sensor_a')
    assert 'SECRET' not in json.dumps(saved)
    assert 'log_path' not in saved['settings']['can'] and 'record_path' not in saved['settings']['protocol'] and 'report_path' not in saved['settings']['automation']


def test_gui_switch_devices_without_connecting_and_clear_stale_state(qtbot,tmp_path,monkeypatch):
    from aibox.ui.main_window import MainWindow
    from aibox.core.workspace import MemoryStore
    from aibox.core.runtime_info import write_runtime,read_runtime
    monkeypatch.setenv('APPDATA',str(tmp_path/'appdata'))
    def no_open(*a,**kw):raise AssertionError('Applying a profile must not connect')
    win=MainWindow(cfg=MemoryStore(),open_port_fn=no_open);qtbot.addWidget(win)
    try:
        assert win.create_project(tmp_path/'gui.aibox.json')
        write_runtime(win._log_dir);win._publish_workspace_runtime()
        win.port_box.setCurrentText('PORT_A');win.baud_box.setCurrentText('57600');win.flash_input.setText(str(tmp_path/'a.bin'))
        win.ble_page.device.setEditText('BLE_A');win.can_page.dbc_path.setText(str(tmp_path/'a.dbc'))
        win.quick_btns[0].setProperty('preset','CMD_A');win._history=['A_HISTORY']
        a=win.device_profile_save('A',profile_id='board_a')
        b=win.device_profile_save('B',settings=dict(port='PORT_B',baud=9600),profile_id='board_b')
        win.log_view.setPlainText('OLD_DATA');win.send_input.setPlainText('OLD_COMMAND')
        win.device_profile_apply(b['id'])
        assert win.port_box.currentText()=='PORT_B' and win.baud_box.currentText()=='9600'
        assert win.flash_input.text()=='' and win.ble_page.device_id()=='' and win.can_page.dbc_path.text()=='' and win._history==[]
        assert win.log_view.toPlainText()=='' and win.send_input.toPlainText()=='' and win._sender is None
        win.device_profile_apply(a['id'])
        assert win.port_box.currentText()=='PORT_A' and win.flash_input.text()==str(tmp_path/'a.bin')
        assert win.ble_page.device_id()=='BLE_A' and win.can_page.dbc_path.text()==str(tmp_path/'a.dbc')
        assert win.quick_btns[0].property('preset')=='CMD_A' and win._history==['A_HISTORY']
        assert read_runtime()['device_id']=='board_a' and 'A' in win.workspace_label.text()
        assert win.create_project(tmp_path/'empty.aibox.json')
        assert win.devices_page.selected.count()==0
    finally:win.close()


def test_gui_busy_and_failed_apply_roll_back_before_disk_commit(qtbot,tmp_path,monkeypatch):
    from aibox.ui.main_window import MainWindow
    from aibox.core.workspace import MemoryStore
    win=MainWindow(cfg=MemoryStore());qtbot.addWidget(win)
    try:
        assert win.create_project(tmp_path/'gui.aibox.json')
        win.device_profile_save('A',dict(port='PORT_A',baud=115200),profile_id='board_a');win.device_profile_apply('board_a')
        win.device_profile_save('B',dict(port='PORT_B',baud=9600),profile_id='board_b')
        win.protocol_page.capture.start()
        with pytest.raises(ValueError,match='停止'):win.device_profile_apply('board_b')
        win.protocol_page.capture.stop()
        original=DeviceProfiles._commit
        def fail(self,catalog,settings=None):
            if catalog['active']=='board_b':raise OSError('disk full')
            return original(self,catalog,settings)
        monkeypatch.setattr(DeviceProfiles,'_commit',fail)
        with pytest.raises(OSError,match='disk full'):win.device_profile_apply('board_b')
        assert win.port_box.currentText()=='PORT_A' and win._project.data['devices']['active']=='board_a'
        assert not win._workspace_switching and not win._loading_settings
    finally:win.close()


def test_gui_associated_task_loads_but_does_not_run(qtbot,tmp_path):
    from aibox.ui.main_window import MainWindow
    from aibox.core.workspace import MemoryStore
    project=setup_project(tmp_path);manager=DeviceProfiles(project);manager.save('Sensor',settings(),profile_id='sensor')
    win=MainWindow(cfg=MemoryStore());qtbot.addWidget(win)
    try:
        assert win.open_project(project.path)
        win.device_profile_apply('sensor')
        assert '@device.' not in win.automation_page.editor.toPlainText()
        win.automation_page.run();qtbot.waitUntil(lambda:not win.automation_page.active)
        assert win.automation_page.last_report and json.loads(Path(win.automation_page.last_report).read_text())['status']=='passed'
        value=win.device_profile_load_task('sensor')
        assert json.loads(win.automation_page.editor.toPlainText())==value['document']
        assert not win.automation_page.active and win.toolbox.current_tool=='automation'
        win.devices_page.check();qtbot.waitUntil(lambda:not win.devices_page.active)
        assert json.loads(win.devices_page.output.toPlainText())['ok']
    finally:win.close()


def test_real_cli_and_session_profile_file_operations(tmp_path):
    project=setup_project(tmp_path)
    cli=subprocess.run([sys.executable,'-m','aibox','device','save','--project',str(project.path),'--id','sensor','--parameters',json.dumps(dict(name='Sensor',settings=settings()))],capture_output=True,text=True)
    assert cli.returncode==0,cli.stderr
    assert json.loads(cli.stdout)['id']=='sensor'
    from tests.session_client import SessionClient
    with SessionClient(tmp_path, project.path) as client:
        listing = client.call('device_profile_tool', dict(operation='list'))
        assert listing['ok'] and listing['data']['profiles'][0]['id'] == 'sensor'
        task = client.call('device_profile_tool', dict(operation='task', profile_id='sensor'))
        assert task['ok'] and task['data']['document']['steps'][0]['params']['text'] == 'Sensor'
        selected = client.call('device_profile_tool', dict(operation='select', profile_id='sensor'))
        assert selected['ok'] and selected['data']['active'] == 'sensor'
        assert 'sensor' in str(client.guide('device'))


def test_partial_sections_reset_to_defaults_without_dropping_project_extensions(tmp_path):
    project=setup_project(tmp_path)
    project.data['settings']['custom_extension']={'keep':True}
    from aibox.core.workspace import write_json
    write_json(project.path,project.data)
    manager=DeviceProfiles(project);manager.save('A',dict(flash={'boot_firmware':'firmware.bin'},ble={'device':'BLE_A'}),profile_id='sensor_a')
    prepared=manager.prepared('sensor_a',dict(port='OLD',flash={'probe_type':'OLD'},ble={'characteristic':'OLD'}),dict(port='',flash={'probe_type':'daplink','boot_protocol':'ymodem','probe_firmware':''},ble={'characteristic':''}))
    assert prepared['flash']['probe_type']=='daplink' and prepared['ble']['characteristic']==''
    manager.select('sensor_a',prepared=prepared)
    assert project.settings()['custom_extension']=={'keep':True}


def test_session_mutations_refuse_active_job_and_unknown_bindings_fail(tmp_path):
    from aibox.core.tool_service import ToolService
    from tests.test_cli_session import wait_job
    project=setup_project(tmp_path);service=ToolService(project=project.path)
    try:
        service.device_profile('save','sensor',dict(name='Sensor',settings=settings()))
        job=service.start_task(dict(version=1,name='hold',steps=[dict(id='wait',type='wait',params={'seconds':30})]))['job_id']
        with pytest.raises(ValueError,match='Stop active'):service.device_profile('select','sensor')
        service.cancel_job(job);wait_job(service,job)
        service.device_profile('select','sensor')
        bad=settings();bad['automation']['document']=json.dumps(dict(version=1,name='bad binding',steps=[dict(id='send',type='serial',params={'port':'@device.unknown','text':'AT'})]))
        service.device_profile('save','bad',dict(name='Bad',settings=bad))
        with pytest.raises(ValueError,match='绑定'):service.device_profile('task','bad')
    finally:service.close()


def test_applied_task_cache_remains_portable_after_project_move(tmp_path):
    from aibox.core.automation import TaskRunner
    project=setup_project(tmp_path);manager=DeviceProfiles(project);manager.save('Sensor',settings(),profile_id='sensor');manager.select('sensor')
    moved=tmp_path/'moved';shutil.copytree(project.path.parent,moved)
    reopened=Project.open(moved/'project.aibox.json')
    doc=json.loads(reopened.settings()['automation']['document'])
    assert doc['steps'][1]['params']['parameters']['template_path']==str(moved/'sensor.json')
    assert TaskRunner(tmp_path/'logs').run(doc)['status']=='passed'


def test_inline_task_resource_bindings_survive_path_normalization(tmp_path):
    project=setup_project(tmp_path);manager=DeviceProfiles(project);value=settings()
    value['automation']['document']=(project.path.parent/'test.json').read_text()
    manager.save('Sensor',value,profile_id='sensor')
    source=json.loads(manager.get('sensor')['settings']['automation']['document'])
    assert source['steps'][1]['params']['parameters']['template_path']=='@device.protocol_template'
    prepared=manager.task('sensor')['document']
    assert prepared['steps'][1]['params']['parameters']['template_path']==str(project.path.parent/'sensor.json')
