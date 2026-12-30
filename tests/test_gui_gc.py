import gc
import subprocess
import sys
import threading
import weakref
from PySide6.QtWidgets import QWidget
from PySide6.QtCore import QMetaObject,Qt
from aibox.ui.gc_guard import install_gui_gc


def test_worker_allocation_pressure_collects_widget_cycle_on_gui_thread(qtbot):
    guard=install_gui_gc();guard.collect_all()
    assert install_gui_gc() is guard and not gc.isenabled()
    owner=threading.get_ident();freed=[];collections=[]
    class WatchedWidget(QWidget):
        def __init__(self):super().__init__();self.cycle=self
        def __del__(self):freed.append(threading.get_ident())
    widget=WatchedWidget();reference=weakref.ref(widget);del widget
    def callback(phase,info):
        if phase=='start':collections.append(threading.get_ident())
    def pressure():
        for _ in range(3000):
            value=[];value.append(value)
        # A wrapper can already belong to an older generation in a long suite.
        # Ask Qt to collect all generations, without collecting in this worker.
        QMetaObject.invokeMethod(guard,'collect_all',Qt.QueuedConnection)
    gc.callbacks.append(callback)
    worker=threading.Thread(target=pressure)
    try:
        worker.start();worker.join(2)
        qtbot.waitUntil(lambda:reference() is None,timeout=5000)
        assert freed==[owner]
        assert collections and set(collections)=={owner}
    finally:
        gc.callbacks.remove(callback);worker.join(2);guard.collect_all()


def test_worker_cannot_directly_run_gui_collector(qtbot):
    guard=install_gui_gc();errors=[]
    def work():
        try:guard.collect_all()
        except RuntimeError as exc:errors.append(str(exc))
    worker=threading.Thread(target=work);worker.start();worker.join(2)
    assert errors and 'main thread' in errors[0]


def test_headless_protocol_import_keeps_standard_automatic_gc():
    result=subprocess.run([sys.executable,'-c','import gc; import aibox.core.protocol; print(gc.isenabled())'],capture_output=True,text=True)
    assert result.returncode==0 and result.stdout.strip()=='True'
