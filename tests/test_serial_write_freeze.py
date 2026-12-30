"""Regression: Windows Bluetooth COM write()/cancel_write() may block in the driver."""
import threading
import time
import pytest
from PySide6.QtCore import QTimer
from aibox.core.sender import Sender
from aibox.core.serial_reader import SerialReader
from aibox.core.serial_tx import SerialWriteQueue
from aibox.core.log_writer import LogWriter
from aibox.ui.main_window import MainWindow
from tests.test_main_window import FastFakeSerial


class StalledBluetooth(FastFakeSerial):
    def __init__(self,stall_cancel=False):
        super().__init__();self.entered=threading.Event();self.release=threading.Event()
        self.cancel_allowed=threading.Event();self.cancel_entered=threading.Event();self.threads=[]
        if not stall_cancel:self.cancel_allowed.set()
    def write(self,data):
        self.written.append(bytes(data));self.threads.append(threading.get_ident());self.entered.set()
        self.release.wait(10)  # Deliberately ignores the native write timeout.
        return len(data)
    def cancel_write(self):
        self.cancel_entered.set();self.cancel_allowed.wait(10);self.release.set()
    def close(self):self.is_open=False;self.release.set()


def build(qtbot,tmp_path,fake):
    writer=LogWriter(tmp_path);win=MainWindow(open_port_fn=lambda *a,**kw:fake,writer=writer)
    qtbot.addWidget(win);win.handle_open();return win,writer


def test_stalled_write_and_stalled_cancel_do_not_block_gui(qtbot,tmp_path):
    fake=StalledBluetooth(stall_cancel=True);win,writer=build(qtbot,tmp_path,fake)
    ticks=[];timer=QTimer();timer.setInterval(10);timer.timeout.connect(lambda:ticks.append(1));timer.start()
    try:
        win.send_input.setText('A');before=time.monotonic();win.handle_send()
        assert time.monotonic()-before<.2
        qtbot.waitUntil(fake.entered.is_set)
        qtbot.waitUntil(lambda:len(ticks)>=5,timeout=1000)
        assert fake.threads==[win._tx_queue._thread.ident] and fake.threads[0]!=threading.get_ident()
        assert win._tx_bytes==0 and '[TX]' not in win.log_view.toPlainText()
        before=time.monotonic();win.handle_close();assert time.monotonic()-before<.2
        qtbot.waitUntil(fake.cancel_entered.is_set)
        count=len(ticks);qtbot.waitUntil(lambda:len(ticks)>=count+5,timeout=1000)
        win.handle_open();assert win._reader is None and win._serial_closing is not None
        assert '正在关闭' in win.statusBar().currentMessage()
        fake.cancel_allowed.set();qtbot.waitUntil(lambda:win._serial_closing is None)
        assert not fake.is_open and win._tx_bytes==0 and not win._history
    finally:
        fake.cancel_allowed.set();fake.release.set();timer.stop();win.shutdown();writer.close()


def test_watchdog_stops_timer_and_discards_queued_writes_without_retry(qtbot,tmp_path):
    fake=StalledBluetooth();win,writer=build(qtbot,tmp_path,fake);tx=win._tx_queue
    try:
        win.send_input.setText('A');win.handle_send();qtbot.waitUntil(fake.entered.is_set)
        win.send_input.setText('B');win.handle_send()
        win._timer_active=True;win._timer.start(500)
        qtbot.waitUntil(lambda:win._sender is None,timeout=4000)
        qtbot.waitUntil(lambda:win._serial_closing is None)
        qtbot.waitUntil(lambda:not tx._thread.is_alive())
        assert fake.written==[b'A'] and win._tx_bytes==0 and not win._timer_active and not win._timer.isActive()
        assert not win._history and '[TX]' not in win.log_view.toPlainText()
        assert '超时' in win.statusBar().currentMessage() and '未自动重试' in win.statusBar().currentMessage()
        writer.flush()
        assert '[TX]' not in ''.join(p.read_text(encoding='utf-8') for p in tmp_path.glob('serial_*.log'))
    finally:fake.release.set();win.shutdown();writer.close()


def test_manual_network_and_bridge_share_one_serial_writer(qtbot,tmp_path):
    fake=StalledBluetooth();win,writer=build(qtbot,tmp_path,fake);reply=[]
    try:
        win.send_input.setText('A');win.handle_send();qtbot.waitUntil(fake.entered.is_set)
        win._handle_net_data(b'B')
        bridge=threading.Thread(target=lambda:reply.append(win._bridge_handle({'cmd':'send','text':'C'})))
        bridge.start();qtbot.waitUntil(lambda:win._tx_queue.pending==3)
        fake.release.set();qtbot.waitUntil(lambda:not bridge.is_alive());bridge.join()
        qtbot.waitUntil(lambda:win._tx_bytes==3)
        assert fake.written==[b'A',b'B',b'C'] and len(set(fake.threads))==1
        assert reply[0]['ok'] and reply[0]['sent_bytes']==1
    finally:fake.release.set();win.shutdown();writer.close()


def test_partial_write_is_failure_without_success_log_or_retry():
    attempts=[];logs=[]
    class Port:
        def write(self,data):attempts.append(data);return 1
    class Writer:
        def push(self,direction,text):logs.append((direction,text))
    with pytest.raises(IOError,match='1/3'):Sender(Port(),Writer()).send_bytes(b'ABC')
    assert attempts==[b'ABC'] and all(direction!='TX' for direction,_ in logs)


def test_serial_open_sets_a_finite_native_write_timeout(monkeypatch):
    options=[]
    monkeypatch.setattr('aibox.core.runtime_info.serial_port_in_use',lambda port:False)
    monkeypatch.setattr('serial.Serial',lambda *a,**kw:options.append(kw) or object())
    SerialReader.open_port('COM_BLUETOOTH',115200)
    assert options[0]['write_timeout']==2.0 and options[0]['timeout']==.05


def test_bounded_queue_never_sends_rejected_or_cancelled_work():
    sender=Sender(FastFakeSerial());queue=SerialWriteQueue(sender,capacity=1,timeout=2)
    entered=threading.Event();release=threading.Event();calls=[]
    def first():entered.set();release.wait(3);return 1
    active=queue.submit(first);assert entered.wait(1)
    pending=queue.submit(lambda:calls.append('queued') or 1)
    with pytest.raises(RuntimeError,match='队列已满'):queue.submit(lambda:calls.append('rejected'))
    queue.close();release.set();queue._thread.join(2)
    assert active.done() and pending.done() and not calls
    assert active.exception() is not None and pending.exception() is not None


def test_stale_write_completion_and_disconnect_cannot_touch_new_connection(qtbot,tmp_path):
    fake=FastFakeSerial();win,writer=build(qtbot,tmp_path,fake);old=win._sender
    win.handle_close();qtbot.waitUntil(lambda:win._serial_closing is None)
    win.handle_open();new=win._sender
    win._on_tx_done(old,{'source':'manual','data':b'OLD','log':'OLD','text':'OLD'},3,'')
    win._on_serial_disconnected(old)
    assert win._sender is new and win._tx_bytes==0 and not win._history
    win.shutdown();writer.close()


def test_close_failure_is_not_reported_as_released(qtbot,tmp_path):
    class BadClose(FastFakeSerial):
        def close(self):raise OSError('driver did not release handle')
    fake=BadClose();win,writer=build(qtbot,tmp_path,fake)
    win.handle_close()
    qtbot.waitUntil(lambda:'驱动未确认释放' in win.statusBar().currentMessage())
    assert not win._serial_released.is_set() and win._serial_closing is not None
    win.handle_open();assert win._reader is None
    writer.close()


def test_other_instance_closing_port_is_still_reserved(monkeypatch):
    import os
    from aibox.core import runtime_info
    monkeypatch.setattr(runtime_info,'list_runtime',lambda:[dict(pid=os.getpid()+1,port='COM_BT',connected=False,closing=True)])
    assert runtime_info.serial_port_in_use('COM_BT')


def test_bridge_capture_starts_at_its_write_not_while_queued(qtbot,tmp_path):
    class EarlierReply(StalledBluetooth):
        def __init__(self):super().__init__();self.consume=threading.Event()
        def read(self,size=1):
            if not self.consume.is_set():time.sleep(.001);return b''
            return super().read(size)
        def write(self,data):
            if data==b'A':self._chunks.append(b'OK from earlier request')
            return super().write(data)
    fake=EarlierReply();win,writer=build(qtbot,tmp_path,fake);reply=[]
    try:
        win.send_input.setText('A');win.handle_send();qtbot.waitUntil(fake.entered.is_set)
        bridge=threading.Thread(target=lambda:reply.append(win._bridge_handle({'cmd':'send','text':'C','expect':'OK','timeout':.15})))
        bridge.start();qtbot.waitUntil(lambda:win._tx_queue.pending==2)
        fake.consume.set()
        qtbot.waitUntil(lambda:not fake._chunks)
        assert win._rx_capture is None
        fake.release.set();qtbot.waitUntil(lambda:not bridge.is_alive());bridge.join()
        assert reply[0]['ok'] and not reply[0]['expected_found']
    finally:fake.release.set();win.shutdown();writer.close()


def test_closing_connection_wakes_bridge_waiter_without_capturing_new_rx(qtbot,tmp_path):
    fake=FastFakeSerial();win,writer=build(qtbot,tmp_path,fake);reply=[]
    bridge=threading.Thread(target=lambda:reply.append(win._bridge_handle({'cmd':'send','text':'AT','expect':'OK','timeout':5})))
    try:
        bridge.start();qtbot.waitUntil(lambda:win._rx_capture is not None and win._tx_queue.pending==0)
        win.handle_close();qtbot.waitUntil(lambda:not bridge.is_alive(),timeout=1000);bridge.join()
        qtbot.waitUntil(lambda:win._serial_closing is None)
        win.handle_open();win._on_data(b'OK from new connection')
        assert not reply[0]['ok'] and not reply[0]['expected_found'] and '已关闭' in reply[0]['error']
        assert not reply[0]['reply_text'] and win._rx_capture is None
    finally:win.shutdown();writer.close()
