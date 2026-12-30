import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import pytest
from aibox.core.release_tools import build,verify,run_unit,bind_task


def release(tmp_path):
    wire=tmp_path/'app.bin';wire.write_bytes(bytes(range(64)))
    manifest=tmp_path/'release.json'
    result=build('Board','1.2.3',[{'id':'app','path':str(wire),'address':'0x08000000'}],str(manifest))
    return wire,manifest,result


def offline_task():
    return {'version':1,'name':'offline','steps':[{'id':'unit','type':'mark','params':{'text':'@unit.serial'}},{'id':'version','type':'mark','params':{'text':'@release.version'}},{'id':'assert','type':'assert','params':{'source':'version.text','op':'eq','value':'1.2.3'}}]}


def test_manifest_relative_paths_integrity_and_overlap(tmp_path):
    wire,manifest,result=release(tmp_path)
    assert result['document']['files'][0]['path']=='app.bin'
    assert verify(manifest)['files'][0]['sha256']==hashlib.sha256(wire.read_bytes()).hexdigest()
    with pytest.raises(ValueError):build('x','1',[{'id':'a','path':str(wire),'address':0},{'id':'b','path':str(wire),'address':32}])
    wire.write_bytes(b'changed')
    with pytest.raises(ValueError,match='哈希'):verify(manifest)
    with pytest.raises(ValueError):build('x','1',[{'id':'a','path':str(wire)}])
    with pytest.raises(ValueError):build('x','1',[{'id':'a','path':str(wire),'address':True}])


def test_per_unit_snapshots_reports_uniqueness_retest_failure_and_cancel(tmp_path,monkeypatch):
    monkeypatch.setenv('APPDATA',str(tmp_path));wire,manifest,_=release(tmp_path)
    root=tmp_path/'batch';task=offline_task()
    result=run_unit(str(manifest),'SN001',task,str(root))
    assert result['status']=='passed' and result['firmware_version']=='1.2.3'
    snapshot=Path(result['files'][0]['path']);assert snapshot.read_bytes()==wire.read_bytes()
    assert Path(result['report']).is_file() and Path(result['report']).with_suffix('.html').is_file()
    assert json.loads(Path(result['task_report']).read_text(encoding='utf-8'))['steps'][0]['result']['text']=='SN001'
    with pytest.raises(ValueError,match='序列号'):run_unit(str(manifest),'SN001',task,str(root))
    second=run_unit(str(manifest),'SN001',task,str(root),allow_retest=True)
    assert second['status']=='passed' and second['attempt_id']!=result['attempt_id']
    assert len((root/'units.jsonl').read_text(encoding='utf-8').splitlines())==2
    wire.write_bytes(b'corrupt')
    failed=run_unit(str(manifest),'SN002',task,str(root));assert failed['status']=='failed' and '哈希' in failed['error']
    event=threading.Event();event.set()
    cancelled=run_unit(str(manifest),'SN003',task,str(root),cancel=event);assert cancelled['status']=='cancelled'
    assert snapshot.read_bytes()==bytes(range(64))


def test_snapshot_binds_explicit_flash_and_rejects_unmanifested_images(tmp_path,monkeypatch):
    monkeypatch.setenv('APPDATA',str(tmp_path));wire,manifest,_=release(tmp_path);calls=[]
    def flash(**params):
        calls.append(params);assert Path(params['firmware_path']).read_bytes()==bytes(range(64));assert params['base']==0x08000000
        wire.write_bytes(b'changed original after snapshot');return {'ok':True,'verified':True}
    monkeypatch.setattr('aibox.core.flash_job.run_flash',flash)
    task={'version':1,'name':'explicit flash','steps':[{'id':'write','type':'flash','params':{'backend':'daplink','firmware_path':'@image.app'}}]}
    report=run_unit(str(manifest),'SN1',task,str(tmp_path/'batch'))
    assert report['status']=='passed' and len(calls)==1
    # Rebuild hashes to allow a fresh preflight, but refuse arbitrary literal paths in flash steps.
    manifest.unlink();build('Board','1.2.3',[{'id':'app','path':str(wire),'address':0x08000000}],str(manifest))
    task['steps'][0]['params']['firmware_path']=str(wire)
    failed=run_unit(str(manifest),'SN2',task,str(tmp_path/'batch'))
    assert failed['status']=='failed' and len(calls)==1


def test_production_task_and_project_paths_and_placeholders(tmp_path,monkeypatch):
    monkeypatch.setenv('APPDATA',str(tmp_path));wire,manifest,_=release(tmp_path)
    from aibox.core.automation import TaskRunner,validate_task
    from aibox.core.workspace import Project
    task={'version':1,'name':'unit','steps':[{'id':'unit','type':'production','params':{'manifest':str(manifest),'serial':'A','document':offline_task(),'report_dir':str(tmp_path/'batch')}}]}
    assert TaskRunner(tmp_path/'logs').run(task)['status']=='passed'
    bad=copy.deepcopy(task);bad['steps'][0]['params']['document']=task
    with pytest.raises(ValueError):validate_task(bad)
    production={'files':json.dumps([{'id':'app','path':str(wire),'address':0x08000000}]),'manifest':str(manifest),'task':json.dumps({'version':1,'name':'x','steps':[{'id':'flash','type':'flash','params':{'backend':'daplink','firmware_path':'@image.app'}}]})}
    project=Project.create(tmp_path/'project.json','Board',{'production':production})
    exported=project.export(tmp_path/'elsewhere'/'project.json').settings()['production']
    assert exported['manifest']==str(manifest)
    assert json.loads(exported['task'])['steps'][0]['params']['firmware_path']=='@image.app'


def test_real_cli_manifest_and_unit_and_native_worker_failure_without_hardware(tmp_path,monkeypatch):
    wire,manifest,_=release(tmp_path);env={**os.environ,'APPDATA':str(tmp_path),'PYTHONIOENCODING':'ascii'}
    result=subprocess.run([sys.executable,'-m','aibox','production','verify','--parameters',json.dumps({'path':str(manifest)})],capture_output=True,text=True,env=env,timeout=30)
    assert result.returncode==0 and json.loads(result.stdout)['valid']
    result=subprocess.run([sys.executable,'-m','aibox','production','run','--parameters',json.dumps({'manifest':str(manifest),'serial':'CLI01','document':offline_task(),'report_dir':str(tmp_path/'batch')})],capture_output=True,text=True,env=env,timeout=30)
    assert result.returncode==0 and json.loads(result.stdout)['status']=='passed'
    from aibox.core.flash_job import run_flash
    # Invalid backend rejects before any probe or subprocess is opened.
    with pytest.raises(ValueError):run_flash('shell',wire)
    event=threading.Event();event.set()
    with pytest.raises(ValueError,match='取消'):run_flash('daplink',wire,cancel=event)


def test_gui_production_preserves_settings_but_never_reuses_serial_or_autoruns(qtbot,tmp_path,monkeypatch):
    monkeypatch.setenv('APPDATA',str(tmp_path));_,manifest,_=release(tmp_path)
    from aibox.ui.main_window import MainWindow
    win=MainWindow();qtbot.addWidget(win);page=win.production_page
    page.manifest.setText(str(manifest));page.serial.setText('GUI01');page.report_dir.setText(str(tmp_path/'batch'));page.task.setPlainText(json.dumps(offline_task()));page.run()
    qtbot.waitUntil(lambda:not page.active,timeout=10000)
    assert page.last_result and page.last_result['status']=='passed'
    saved=page.settings();page.retest.setChecked(True);page.restore_settings(saved)
    assert not page.serial.text() and not page.retest.isChecked() and page.last_result is None
    assert win._reader is None
    win.close()
