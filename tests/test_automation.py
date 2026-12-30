import json
import os
import threading
import time
from pathlib import Path
import pytest
from aibox.core.automation import TaskRunner,validate_task
from aibox.core.timeline import EventRecorder,query_timeline
from aibox.core.log_writer import LogWriter


def document(steps,**kwargs):return dict(version=1,name='Integration <test>',steps=steps,**kwargs)
def step(key,kind,**params):return dict(id=key,type=kind,params=params)


def test_task_failure_stops_without_repeating_writes_and_reports(tmp_path):
    writes=[];recorder=EventRecorder(tmp_path);writer=LogWriter(tmp_path);writer.event_sink=recorder.from_log
    runner=TaskRunner(tmp_path,recorder=recorder,writer=writer,handlers={'serial':lambda params,ctx:(writes.append(params),{'value':42})[1]})
    task=document([step('write','serial',port='TEST',text='one'),step('check','assert',source='write.value',op='eq',value=0),step('next','serial',port='TEST',text='two')])
    try:result=runner.run(task)
    finally:writer.close();recorder.close()
    assert result['status']=='failed' and len(writes)==1 and len(result['steps'])==2
    assert Path(result['report']).exists() and Path(result['report']).with_suffix('.html').exists()
    assert '&lt;test&gt;' in Path(result['report']).with_suffix('.html').read_text()
    events=query_timeline(tmp_path,task_id=result['task_id'])
    assert {event['direction'] for event in events}>={'start','step_start','passed','failed'}


def test_cancel_and_timeout_generate_report(tmp_path):
    runner=TaskRunner(tmp_path);started=threading.Event();result=[]
    task=document([step('wait','wait',seconds=10)])
    def run():started.set();result.append(runner.run(task))
    thread=threading.Thread(target=run);thread.start();started.wait(1);runner.cancel();thread.join(3)
    assert not thread.is_alive() and result[0]['status']=='cancelled'
    assert Path(result[0]['report']).exists()
    result=TaskRunner(tmp_path).run(document([step('timeout','wait',seconds=3)],timeout_s=1))
    assert result['status']=='failed' and '总超时' in result['steps'][0]['error']


def test_rejects_scripts_unknown_keys_and_forward_assertions():
    for steps in ([dict(id='x',type='exec',params={'command':'anything'})],
                  [dict(id='x',type='mark',params={},retry=3)],
                  [step('x','assert',source='future.value',op='eq',value=1)]):
        with pytest.raises(ValueError):validate_task(document(steps))


def test_timeline_rotation_filter_and_truncated_last_line(tmp_path):
    recorder=EventRecorder(tmp_path,max_file_bytes=700)
    for i in range(10):recorder.record('http' if i%2 else 'serial','RX',{'i':i},task_id='job')
    recorder.close();files=list(tmp_path.glob('timeline_*.jsonl'));assert len(files)>1
    with sorted(files)[-1].open('a') as stream:stream.write('{incomplete')
    assert [value['data']['i'] for value in query_timeline(tmp_path,limit=3)]==[7,8,9]
    assert all(value['source']=='http' for value in query_timeline(tmp_path,source='http'))


def test_task_real_serial_modbus_http_and_context_logs(tmp_path):
    if os.name=='nt':pytest.skip('POSIX 伪终端集成')
    import pty
    from tests.test_modbus import tcp_slave
    from tests.test_network_tools import http_server
    master,slave=pty.openpty();path=os.ttyname(slave);received=[]
    def device():
        request=os.read(master,1024);received.append(request);os.write(master,b'VALUE=42\r\nOK\r\n')
    device_thread=threading.Thread(target=device,daemon=True);device_thread.start()
    writer=LogWriter(tmp_path);recorder=EventRecorder(tmp_path);writer.event_sink=recorder.from_log
    try:
        with tcp_slave() as (port,requests),http_server() as url:
            # The mocked ESP backend still supplies a real input for the task-wide preflight.
            image = tmp_path / 'mock-firmware.bin'
            image.write_bytes(b'\x01\x02\x03\x04')
            task=document([step('flash','esp',action='flash',port=path,files=[[0, str(image)]]),
                           step('serial','serial',port=path,text='READ',expect='OK',timeout=1),
                           step('registers','modbus',mode='tcp',tcp_port=port,unit=1,function=3,address=0,count=2),
                           step('web','http',method='GET',url=url),
                           step('check','assert',source='web.status',op='eq',value=200),
                           step('context','snapshot',seconds=60,limit=20)])
            runner=TaskRunner(tmp_path,recorder=recorder,writer=writer,handlers={'esp':lambda params,ctx:{'ok':True,'simulated_hardware':True}})
            result=runner.run(task)
            assert result['status']=='passed',result
            assert len(requests)==1 and received==[b'READ']
            assert result['steps'][1]['result']['expected_found']
            assert result['steps'][2]['result']['values']==[0,1]
            assert 'SECRET_RESPONSE' not in Path(result['report']).read_text()
        events=query_timeline(tmp_path,task_id=result['task_id'],limit=500)
        assert {'serial','modbus','http','task'}.issubset({event['source'] for event in events})
    finally:
        writer.close();recorder.close();os.close(master);os.close(slave);device_thread.join(2)


def test_automation_gui_runs_reports_and_blocks_other_owners(qtbot,tmp_path):
    from aibox.ui.main_window import MainWindow
    win=MainWindow();qtbot.addWidget(win);assert win.create_project(tmp_path/'board.json')
    page=win.automation_page;page.editor.setPlainText(json.dumps(document([step('wait','wait',seconds=0.3)])))
    page.run();assert page.active
    win.handle_open();assert win._reader is None
    assert not win._bridge_handle({'cmd':'send','text':'AT'})['ok']
    assert not win._close_project_action()
    qtbot.waitUntil(lambda:not page.active,timeout=5000)
    assert Path(page.last_report).exists()
    win.timeline_page.refresh();qtbot.waitUntil(lambda:not win.timeline_page.active)
    assert win.timeline_page.events
    win.close()


def test_task_cli_and_redacted_env_references(tmp_path,capsys):
    from aibox.cli.__main__ import main
    from aibox.core.automation import report_data
    task=tmp_path/'task.json';task.write_text(json.dumps(document([step('mark','mark',text='cli')])) )
    assert main(['task','validate',str(task)])==0;capsys.readouterr()
    assert main(['task','run',str(task),'--log-dir',str(tmp_path/'logs')])==0
    result=json.loads(capsys.readouterr().out);assert result['status']=='passed'
    assert report_data({'password_env':'MQTT_PASSWORD','headers_env':{'Authorization':'HTTP_AUTH'}})=={'password_env':'MQTT_PASSWORD','headers_env':{'Authorization':'HTTP_AUTH'}}


def test_timeline_full_queue_does_not_block_transport():
    import queue
    recorder=EventRecorder.__new__(EventRecorder)
    recorder._closed=False;recorder._context=(None,None);recorder._queue=queue.Queue(maxsize=1)
    recorder.project_path=None;recorder.session='test';recorder.dropped=0
    recorder.record('serial','RX',b'first')
    recorder.record('serial','RX',b'second')
    assert recorder.dropped==1 and recorder._queue.qsize()==1
