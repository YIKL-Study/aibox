import asyncio
import threading
from types import SimpleNamespace
import pytest
from aibox.core.ble import BLESession,DeviceLease,scan,run_task_step


class Services(list):
    def get_characteristic(self,key):return self[0].characteristics[0] if key=='char' or getattr(key,'uuid',None)=='char' else None


class Client:
    instances=[]
    def __init__(self,device,**kwargs):
        self.device=device;self.is_connected=False;self.writes=[];self.callbacks={};self.closed=False
        char=SimpleNamespace(uuid='char',handle=3,description='test',properties=['read','write','write-without-response','notify'],max_write_without_response_size=20,descriptors=[])
        self.services=Services([SimpleNamespace(uuid='service',description='test service',characteristics=[char])]);self.instances.append(self)
    async def connect(self):self.is_connected=True
    async def disconnect(self):self.closed=True;self.is_connected=False
    async def read_gatt_char(self,key):return b'v2.1'
    async def write_gatt_char(self,key,data,response):
        self.writes.append(bytes(data))
        for callback in self.callbacks.values():callback(None,b'OK')
    async def start_notify(self,key,callback):self.callbacks[key]=callback
    async def stop_notify(self,key):self.callbacks.pop(key,None)


@pytest.fixture
def session(tmp_path,monkeypatch):
    monkeypatch.setenv('APPDATA',str(tmp_path))
    value=BLESession('AA:BB',client_factory=Client)
    value.connect()
    yield value
    value.close()


def test_read_write_split_and_no_implicit_retries(session):
    assert session.read('char')['text']=='v2.1'
    with pytest.raises(ValueError,match='explicit chunk_size'):session.write('char',b'x'*21,response=False)
    assert not session.client.writes
    result=session.write('char',b'x'*41,response=False,chunk_size=20)
    assert result['chunks']==3 and [len(p) for p in session.client.writes]==[20,20,1]
    async def fail(*a,**kw):raise OSError('disconnected')
    session.client.write_gatt_char=fail
    with pytest.raises(OSError):session.write('char',b'Y')
    assert len(session.client.writes)==3


def test_notification_cursors_and_cross_process_lease(session):
    with pytest.raises(ValueError,match='already in use'):DeviceLease('aa:bb')
    session.subscribe('char')
    callback=session.client.callbacks['char']
    for i in range(1005):session._loop.call_soon_threadsafe(callback,None,str(i).encode())
    session._call(lambda:asyncio.sleep(0))
    result=session.events(limit=1000)
    assert result['lost']==5 and len(result['events'])==1000 and result['next_cursor']==1005
    assert not session.events(1005)['events']
    session.subscribe('char',False)
    session.close();lease=DeviceLease('AA:BB');lease.close()


def test_scan_advertisement_fields_and_filter():
    class Scanner:
        @staticmethod
        async def discover(**kwargs):
            dev=SimpleNamespace(address='ID',name='fallback')
            adv=SimpleNamespace(local_name='Board',rssi=-50,service_uuids=['service'],service_data={'service':b'12'},manufacturer_data={12:b'AB'},tx_power=-4)
            return {'ID':(dev,adv)}
    result=scan(name='boa',scanner=Scanner)
    assert result[0]['manufacturer_data']=={'12':'41 42'} and result[0]['rssi']==-50
    assert scan(name='absent',scanner=Scanner)==[]


def test_close_cancels_pending_io_and_releases_lease(session):
    entered=threading.Event();errors=[]
    async def slow(key):entered.set();await asyncio.sleep(30)
    session.client.read_gatt_char=slow
    def read():
        try:session.read('char')
        except Exception as exc:errors.append(exc)
    thread=threading.Thread(target=read);thread.start();assert entered.wait(2)
    session.close();thread.join(2)
    assert not thread.is_alive() and errors and session.client.closed
    assert not session._thread.is_alive()


def test_ble_task_subscribe_write_wait_assert_and_report(tmp_path,monkeypatch):
    import aibox.core.ble as module
    monkeypatch.setenv('APPDATA',str(tmp_path))
    real=module.BLESession
    monkeypatch.setattr(module,'BLESession',lambda *a,**kw:real(*a,**kw,client_factory=Client))
    from aibox.core.automation import TaskRunner
    result=TaskRunner(tmp_path).run(dict(version=1,name='BLE',steps=[dict(id='request',type='ble',params=dict(device='BOARD',action='notify',characteristic='char',text='AT',expect='OK',seconds=1)),dict(id='check',type='assert',params=dict(source='request.matched',op='eq',value=True))]))
    assert result['status']=='passed' and Client.instances[-1].closed


def test_ble_gui_scan_connect_notify_and_workspace_guard(qtbot,tmp_path,monkeypatch):
    monkeypatch.setenv('APPDATA',str(tmp_path))
    from aibox.ui.main_window import MainWindow
    window=MainWindow();qtbot.addWidget(window);page=window.ble_page
    page.scanner=lambda *a:[dict(device='BOARD',name='Test',rssi=-40)]
    page.session_factory=lambda *a,**kw:BLESession(*a,**kw,client_factory=Client)
    page.discover();qtbot.waitUntil(lambda:not page._busy)
    assert page.device.currentData()=='BOARD'
    page.connect_device();qtbot.waitUntil(lambda:not page._busy)
    assert page.session.connected and window._workspace_busy()
    page.characteristic.setText('char');page.operation('subscribe');qtbot.waitUntil(lambda:not page._busy)
    page.payload.setText('41 54');page.operation('write');qtbot.waitUntil(lambda:not page._busy)
    page.poll();assert 'OK' in page.output.toPlainText()
    page.disconnect_device();qtbot.waitUntil(lambda:not page.active)
    assert Client.instances[-1].closed
    window.close()


def test_device_lease_is_enforced_across_processes(tmp_path,monkeypatch):
    import subprocess
    import sys
    monkeypatch.setenv('APPDATA',str(tmp_path))
    lease=DeviceLease('BOARD')
    command=[sys.executable,'-c',"from aibox.core.ble import DeviceLease; lock=DeviceLease('BOARD'); lock.close()"]
    try:
        result=subprocess.run(command,capture_output=True,timeout=10)
        assert result.returncode!=0 and b'already in use' in result.stderr
    finally:lease.close()
    assert subprocess.run(command,capture_output=True,timeout=10).returncode==0


def test_editing_scanned_device_never_reuses_stale_identifier(qtbot):
    from aibox.ui.main_window import MainWindow
    window=MainWindow();qtbot.addWidget(window);page=window.ble_page
    page.device.addItem('OLD | Name | -40 dBm','OLD')
    assert page.device_id()=='OLD'
    page.device.setEditText('NEW')
    assert page.device_id()=='NEW' and page.settings()['device']=='NEW'
    window.close()
