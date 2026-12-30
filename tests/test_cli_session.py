import asyncio
import json
import os
import sys
import time
from pathlib import Path
import pytest
from aibox.core.tool_service import ToolService


def wait_job(service,key):
    for _ in range(200):
        result=service.job_status(key)
        if result['state'] not in ('running','cancelling'):return result
        time.sleep(.01)
    raise AssertionError('Job did not finish')


def test_jobs_failure_stop_cancel_and_evidence(tmp_path):
    service=ToolService(tmp_path)
    try:
        key=service.start_task(dict(version=1,name='sample',steps=[dict(id='mark',type='mark',params=dict(text='EVIDENCE')),dict(id='check',type='assert',params=dict(source='mark.text',op='eq',value='wrong')),dict(id='never',type='mark',params=dict(text='NEVER'))]))['job_id']
        result=wait_job(service,key)
        assert result['state']=='failed' and len(result['result']['steps'])==2
        assert Path(result['result']['report']).is_file()
        assert 'EVIDENCE' in str(service.logs(key)) and 'NEVER' not in str(service.logs(key))
        assert service.timeline(key,source='task')
        assert not service.job_status(key,result['next_cursor'])['events']
        key=service.start_task(dict(version=1,name='wait',steps=[dict(id='pause',type='wait',params=dict(seconds=30))]))['job_id']
        with pytest.raises(ValueError,match='already active'):service.start_task(dict(version=1,name='second',steps=[dict(id='pause',type='wait',params=dict(seconds=0))]))
        service.cancel_job(key);assert wait_job(service,key)['state']=='cancelled'
    finally:service.close()
    assert all(not j['thread'].is_alive() for j in service._jobs.values())


def test_serial_task_uses_exact_gui_bridge_and_never_falls_back(tmp_path,monkeypatch):
    from aibox.core.ai_bridge import AIBridgeServer
    requests=[]
    def handler(req):requests.append(req);return dict(ok=False,error='GUI rejected request')
    bridge=AIBridgeServer(handler);port=bridge.start()
    monkeypatch.setattr('aibox.core.runtime_info.list_runtime',lambda:[dict(connected=True,port='COM9',bridge_port=port,bridge_protocol=2)])
    def no_open(*a,**kw):raise AssertionError('Should never fall back to direct serial after bridge failure')
    monkeypatch.setattr('aibox.core.serial_reader.SerialReader.open_port',no_open)
    service=ToolService(tmp_path)
    try:
        task=dict(version=1,name='serial',steps=[dict(id='send',type='serial',params=dict(port='COM9',text='AT'))])
        key=service.start_task(task)['job_id'];assert wait_job(service,key)['state']=='failed'
        assert len(requests)==1 and requests[0]['hex']=='4154'
        assert requests[0]['permit']['key']
    finally:service.close();bridge.stop()


def test_real_cli_session_tools_jobs_and_shutdown(tmp_path):
    from tests.session_client import SessionClient
    with SessionClient(tmp_path) as client:
        names = client.tools()
        assert {'devices_list', 'task_start', 'job_status', 'job_cancel', 'ble_scan', 'ble_connect', 'ble_write', 'ble_events'} <= names
        caps = client.call('capabilities', {})
        assert caps['ok'] and caps['data']['transport'] == 'cli'
        invalid = client.call('job_status', {'job_id': 'missing'})
        assert not invalid['ok'] and invalid['error']['code'] == 'INVALID_ARGUMENT'
        document = dict(version=1, name='CLI', steps=[dict(id='mark', type='mark', params={'text': 'hello CLI'})])
        started = client.call('task_start', {'document': document})
        assert started['ok']
        key = started['data']['job_id']
        for _ in range(100):
            status = client.call('job_status', {'job_id': key})['data']
            if status['state'] not in ('running', 'cancelling'):
                break
            time.sleep(0.02)
        assert status['state'] == 'passed' and Path(status['result']['report']).exists()
        logs = client.call('logs_read', {'job_id': key})
        assert 'hello CLI' in str(logs)
        assert client.call('ble_disconnect', {})['ok']


def test_job_terminal_state_waits_for_log_cleanup(tmp_path,monkeypatch):
    import threading
    from aibox.core.log_writer import LogWriter
    entered=threading.Event();release=threading.Event();original=LogWriter.close
    def close(writer):
        if Path(writer.log_dir).parent.name=='jobs':
            entered.set();release.wait(3)
        return original(writer)
    monkeypatch.setattr(LogWriter,'close',close)
    service=ToolService(tmp_path)
    try:
        key=service.start_task(dict(version=1,name='flush',steps=[dict(id='mark',type='mark',params={'text':'final evidence'})]))['job_id']
        assert entered.wait(2)
        assert service.job_status(key)['state']=='running'
        release.set();assert wait_job(service,key)['state']=='passed'
        assert 'final evidence' in str(service.logs(key))
    finally:release.set();service.close()
