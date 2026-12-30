"""Run Python's cyclic collector in Qt's GUI thread while the GUI is alive.

Automatic GC runs in whichever Python thread crosses an allocation threshold.
A cycle may contain PySide widget wrappers whose C++ destructors require the GUI
thread. Refcount cleanup remains unchanged; a Qt timer replaces automatic cyclic
collection, including periodic full collections. Headless CLI never installs
this guard.
"""
import gc
import threading
from PySide6.QtCore import QObject,QThread,QTimer,Slot
from PySide6.QtWidgets import QApplication


class GuiGarbageCollector(QObject):
    def __init__(self,app):
        super().__init__(app)
        self._owner=threading.get_ident();self._ticks=0
        self.enabled=gc.isenabled()
        self.timer=QTimer(self);self.timer.setInterval(500);self.timer.timeout.connect(self.check)
        if self.enabled:
            gc.disable()
            self.timer.start()
            app.aboutToQuit.connect(self.collect_all)

    def _assert_owner(self):
        if threading.get_ident()!=self._owner:raise RuntimeError('GUI garbage collection must run on the Qt main thread')

    @Slot()
    def check(self):
        self._assert_owner()
        if not self.enabled:return
        self._ticks+=1
        counts=gc.get_count();thresholds=gc.get_threshold()
        if self._ticks%60==0 or thresholds[2]>0 and counts[2]>=thresholds[2]:generation=2
        elif thresholds[1]>0 and counts[1]>=thresholds[1]:generation=1
        elif thresholds[0]>0 and counts[0]>=thresholds[0]:generation=0
        else:return
        gc.collect(generation)

    @Slot()
    def collect_all(self):
        self._assert_owner()
        if self.enabled:gc.collect(2)


def install_gui_gc():
    app=QApplication.instance()
    if app is None or QThread.currentThread()!=app.thread():raise RuntimeError('Create the GUI in the QApplication main thread')
    guard=getattr(app,'_aibox_gc_guard',None)
    if guard is None:
        guard=GuiGarbageCollector(app)
        # Keep a Python root for the guard for the complete QApplication lifetime.
        # Automatic GC stays disabled through shutdown; Python's final collector
        # runs in the interpreter's main thread after GUI event processing ends.
        app._aibox_gc_guard=guard
    return guard
