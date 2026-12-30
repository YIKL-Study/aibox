import json
import socket
import threading
import time
import pytest
from aibox.core.debug_tools import scpi,rtt,itm,ResourceLease


class Server:
    def __init__(self,handler):
        self.listener=socket.socket();self.listener.bind(('127.0.0.1',0));self.listener.listen();self.listener.settimeout(4);self.port=self.listener.getsockname()[1];self.error=None
        def work():
            try:
                connection,_=self.listener.accept()
                with connection:connection.settimeout(2);handler(connection)
            except Exception as exc:self.error=exc
            finally:self.listener.close()
        self.thread=threading.Thread(target=work,daemon=True);self.thread.start()
    def __enter__(self):return self
    def __exit__(self,*args):
        self.thread.join(5);self.listener.close()
        if args[0] is None and self.error:raise self.error


def test_scpi_split_line_measurement_and_definite_binary_block(monkeypatch,tmp_path):
    monkeypatch.setenv('APPDATA',str(tmp_path))
    sent=[]
    def instrument(s):
        sent.append(s.recv(4096));s.sendall(b'1.23');time.sleep(.02);s.sendall(b'4\r\n')
    with Server(instrument) as server:
        result=scpi('127.0.0.1',server.port,'MEAS:VOLT?');assert result['number']==1.234
    assert sent==[b'MEAS:VOLT?\n']
    def block(s):s.recv(100);s.sendall(b'#16\x00\n\xffabc\n')
    with Server(block) as server:
        result=scpi('127.0.0.1',server.port,'CURVE?',response='block');assert bytes.fromhex(result['hex'])==b'\x00\n\xffabc'


@pytest.mark.parametrize('reply',[b'#0abc',b'#x',b'#21x',b'#6100000'])
def test_scpi_rejects_invalid_or_excess_block_without_allocating(reply,tmp_path,monkeypatch):
    monkeypatch.setenv('APPDATA',str(tmp_path))
    def instrument(s):s.recv(100);s.sendall(reply)
    with Server(instrument) as server:
        with pytest.raises(ValueError):scpi('127.0.0.1',server.port,'WAVE?',response='block',max_bytes=100)


def test_scpi_write_query_guards_timeout_and_no_retry(tmp_path,monkeypatch):
    monkeypatch.setenv('APPDATA',str(tmp_path))
    with pytest.raises(ValueError):scpi('127.0.0.1',1,'*RST',action='query')
    with pytest.raises(ValueError):scpi('127.0.0.1',1,'*IDN?\n*RST')
    received=[]
    def instrument(s):received.append(s.recv(100));time.sleep(.25)
    with Server(instrument) as server:
        with pytest.raises(TimeoutError):scpi('127.0.0.1',server.port,'MEAS?',timeout=.1)
    assert received==[b'MEAS?\n']
    with Server(lambda s:received.append(s.recv(100))) as server:
        result=scpi('127.0.0.1',server.port,'OUTP OFF',action='write');assert not result['acknowledged']


def test_rtt_capture_limit_disconnect_cancel_and_lease(tmp_path,monkeypatch):
    monkeypatch.setenv('APPDATA',str(tmp_path));log=[]
    with Server(lambda s:s.sendall(b'hello\nworld')) as server:
        result=rtt(port=server.port,seconds=.5,max_bytes=5,logger=lambda d,b:log.append((d,b)))
        assert result['text']=='hello' and result['stop_reason']=='limit' and result['truncated']
    event=threading.Event()
    def stream(s):s.sendall(b'ready');time.sleep(.1);event.set();time.sleep(.15)
    with Server(stream) as server:
        result=rtt(port=server.port,seconds=2,cancel=event);assert result['stop_reason']=='cancelled'
    with ResourceLease('same'):
        with pytest.raises(ValueError):ResourceLease('same')
    ResourceLease('same').close()


def test_itm_packets_offsets_multibyte_overflow_sync_and_incomplete(tmp_path):
    # Ports 0/1; UTF8 character split over packets; 2/4-byte software packets.
    result=itm('01 e6 01 b0 01 b4 09 58 02 41 42 03 43 44 45 46 70 00 00 00 00 00 80 01 0a 03 01')
    assert result['text']=='水ABCDEF\n' and result['overflow']==1 and result['pending_hex']=='03 01'
    assert result['events'][3]['port']==1 and result['events'][3]['offset']==6
    path=tmp_path/'itm.bin';path.write_bytes(b'\x01A\x01B')
    assert itm(path=path.name,base_dir=tmp_path)['text']=='AB'
    assert itm('08 01 41')['text']==''  # unknown extension page must not become page 0
    with pytest.raises(ValueError):itm('00 01 41')


def test_task_scpi_and_gui_debug_restore_are_explicit(qtbot,tmp_path,monkeypatch):
    from aibox.core.automation import TaskRunner
    from aibox.ui.main_window import MainWindow
    monkeypatch.setenv('APPDATA',str(tmp_path))
    with Server(lambda s:(s.recv(100),s.sendall(b'3.3\n'))) as server:
        task=dict(version=1,name='meter',steps=[dict(id='measure',type='debug',params=dict(operation='scpi',parameters={'host':'127.0.0.1','port':server.port,'command':'READ?'})),dict(id='check',type='assert',params={'source':'measure.number','op':'eq','value':3.3})])
        assert TaskRunner(tmp_path/'logs').run(task)['status']=='passed'
    win=MainWindow();qtbot.addWidget(win);page=win.debug_page
    page.mode.setCurrentText('itm');page.sample();page.run();qtbot.waitUntil(lambda:not page.active)
    assert page.last_result['text']=='Hi\n'
    saved=page.settings();page.mode.setCurrentText('scpi');page.restore_settings(saved)
    assert page.current=='itm' and json.loads(page.parameters.toPlainText())['data']=='01 48 01 69 01 0a'
    assert page.last_result is None
    win.close()
