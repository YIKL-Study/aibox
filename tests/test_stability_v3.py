import asyncio
import json
import os
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
import pytest
from aibox import __version__
from aibox.core.diagnostics import environment,soak
from aibox.core.log_writer import LogWriter


def test_log_disk_failure_is_visible_and_never_waits_for_dead_queue(tmp_path,monkeypatch):
    writer=LogWriter(tmp_path,queue_max=1)
    def broken(*args):raise OSError('simulated disk full')
    monkeypatch.setattr(writer,'_write_line',broken)
    writer.push('RX','one');writer._thread.join(2)
    assert 'disk full' in writer.health()['error']
    start=time.monotonic()
    with pytest.raises(RuntimeError,match='失败'):writer.push('RX','two')
    with pytest.raises(RuntimeError,match='失败'):writer.flush()
    writer.close();assert time.monotonic()-start<1 and not writer.is_alive()


def test_log_stalled_disk_has_bounded_backpressure_and_eventual_close(tmp_path,monkeypatch):
    writer=LogWriter(tmp_path,queue_max=1);entered=threading.Event();release=threading.Event()
    original=writer._write_line
    def blocked(*args):entered.set();release.wait(5);original(*args)
    monkeypatch.setattr(writer,'_write_line',blocked)
    try:
        writer.push('RX','first');assert entered.wait(2);writer.push('RX','second')
        start=time.monotonic()
        with pytest.raises(RuntimeError,match='队列已满'):writer.push('RX','third')
        assert time.monotonic()-start<.8 and writer.health()['rejected']==1
        start=time.monotonic();writer.close();assert time.monotonic()-start<.8
    finally:release.set();writer._thread.join(3)
    assert not writer.is_alive()


def test_offline_soak_is_bounded_cancelled_and_cleans_threads():
    result=soak(.1);assert result['status']=='passed' and result['cycles']>0 and result['writers_stopped']
    assert result['plot_points']<=500 and result['capture_records']<128 and result['writer']['queued']==0
    event=threading.Event();event.set();assert soak(.1,event)['status']=='cancelled'
    info=environment();assert info['version']==__version__ and info['architecture_bits'] in (32,64)
    assert 'packages' in info and not set(info)&{'environ','credentials','hostname'}


def test_native_probe_worker_public_pyocd_api_and_readback(tmp_path,monkeypatch):
    from aibox.core.flash_job import worker
    from pyocd.probe.aggregator import DebugProbeAggregator
    from pyocd.core import session as pyocd_session
    from pyocd.flash.file_programmer import FileProgrammer
    monkeypatch.setenv('APPDATA',str(tmp_path));wire=tmp_path/'app.bin';wire.write_bytes(b'ABCD');response=tmp_path/'response.json'
    calls=[];probe=SimpleNamespace(unique_id='probe1')
    class Session:
        target=SimpleNamespace(memory_map=[SimpleNamespace(start=0x08000000, length=4, is_flash=True)],
                               read_memory_block8=lambda addr,size:b'ABCD'[:size])
        def __init__(self,selected,*,auto_open,target_override,auto_unlock):
            assert selected is probe and auto_open is True
            assert auto_unlock is False
            assert target_override=='stm32f103c8'
        def __enter__(self):return self
        def __exit__(self,*args):calls.append('closed')
    monkeypatch.setattr(DebugProbeAggregator,'get_all_connected_probes',lambda **kw:[probe])
    monkeypatch.setattr(pyocd_session,'Session',Session)
    monkeypatch.setattr(FileProgrammer,'__init__',lambda self,session:None)
    monkeypatch.setattr(FileProgrammer,'program',lambda self,path,**kw:calls.append((path,kw)))
    request=tmp_path/'request.json';payload=dict(backend='daplink',firmware_path=str(wire),port='',baud=115200,base=0x08000000,probe_id='probe1',target='stm32f103c8',response=str(response));request.write_text(json.dumps(payload))
    assert worker(request)==0 and json.loads(response.read_text(encoding='utf-8'))['verified']
    assert calls[0][1]['base_address']==0x08000000 and calls[-1]=='closed'
    monkeypatch.setattr(DebugProbeAggregator,'get_all_connected_probes',lambda **kw:[probe,probe])
    assert worker(request)==1 and 'probe_id' in json.loads(response.read_text(encoding='utf-8'))['error']


def test_legacy_gui_flasher_uses_public_programmer_for_real_target_api(tmp_path,monkeypatch):
    import aibox.flash.daplink as dl
    from pyocd.flash.file_programmer import FileProgrammer
    wire=tmp_path/'app.bin';wire.write_bytes(b'ABCD');calls=[]
    target=SimpleNamespace(memory_map=[SimpleNamespace(start=0x08000000, length=4, is_flash=True)],
                               read_memory_block8=lambda addr,size:b'ABCD'[:size])
    session=SimpleNamespace(target=target,close=lambda:calls.append('closed'))
    monkeypatch.setattr(dl,'_open_session',lambda:session)
    monkeypatch.setattr(FileProgrammer,'__init__',lambda self,session,**kwargs:None)
    monkeypatch.setattr(FileProgrammer,'program',lambda self,path,**kwargs:calls.append('program'))
    assert dl.DaplinkFlasher().flash(str(wire)) and calls==['program','closed']


def test_real_session_v3_tools_manifests_units_diagnostics_and_calculators(tmp_path):
    from tests.session_client import SessionClient
    wire=tmp_path/'app.bin';wire.write_bytes(b'firmware')
    manifest=tmp_path/'release.json'
    with SessionClient(tmp_path) as client:
        names = client.tools()
        assert {'debug_tool', 'firmware_manifest', 'production_start', 'diagnostics'} <= names
        result = client.call('debug_tool', {'operation': 'itm', 'parameters': {'data': '01 41'}})
        assert result['ok'] and result['data']['text'] == 'A'
        result = client.call('calculator', {'name': 'resistor', 'parameters': {'code': '01C', 'encoding': 'eia96'}})
        assert result['data']['result']['resistance_ohm'] == 10000
        result = client.call('diagnostics', {})
        assert result['ok'] and result['data']['version'] == __version__
        result = client.call('firmware_manifest', {'operation': 'build', 'parameters': {'name': 'board', 'firmware_version': '1', 'files': [{'id': 'app', 'path': str(wire), 'address': 134217728}], 'output': str(manifest)}})
        assert result['ok']
        task = {'version': 1, 'name': 'offline', 'steps': [{'id': 'unit', 'type': 'mark', 'params': {'text': '@unit.serial'}}]}
        result = client.call('production_start', {'manifest': str(manifest), 'serial': 'CLI01', 'document': task, 'report_dir': str(tmp_path / 'batch')})
        assert result['ok']
        job = result['data']['job_id']
        for _ in range(200):
            result = client.call('job_status', {'job_id': job})['data']
            if result['state'] not in ('running', 'cancelling'):
                break
            time.sleep(0.01)
        assert result['state'] == 'passed'
        assert (tmp_path / 'batch' / 'units.jsonl').is_file()
        for uri in ('debug', 'production'):
            assert client.guide(uri)


def test_task_deadline_interrupts_inflight_operation_without_cancelling_parent(tmp_path):
    from aibox.core.automation import TaskRunner
    parent=threading.Event();started=time.monotonic()
    task={'version':1,'name':'deadline','timeout_s':1,'steps':[{'id':'soak','type':'diagnose','params':{'operation':'soak','seconds':10}}]}
    result=TaskRunner(tmp_path,cancel=parent).run(task)
    assert result['status']=='failed' and '总超时' in result['steps'][0]['error']
    assert time.monotonic()-started<5 and not parent.is_set()


def test_resource_lock_readonly_home_falls_back_to_writable_runtime(tmp_path,monkeypatch):
    import errno
    import aibox.core.runtime_info as runtime
    from aibox.core.debug_tools import ResourceLease
    primary=tmp_path/'readonly'
    original=Path.mkdir
    def mkdir(path,*args,**kwargs):
        if path==primary/'resource-locks':raise OSError(errno.EROFS,'readonly')
        return original(path,*args,**kwargs)
    monkeypatch.setattr(runtime,'_runtime_dir',lambda:primary)
    monkeypatch.setattr(Path,'mkdir',mkdir)
    with ResourceLease('test-readonly-home'):
        with pytest.raises(ValueError):ResourceLease('test-readonly-home')
