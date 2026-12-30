"""Read-only environment inventory and repeatable, bounded offline endurance checks."""
import importlib.metadata
import json
import platform
import struct
import tempfile
import threading
import time
from pathlib import Path
from aibox import __version__
from aibox.core.debug_tools import number


def environment():
    packages={}
    for name in ('pyserial','PySide6','pyocd','esptool','bleak','cantools','Pillow','freetype-py','pygdbmi','pyelftools','psutil','paramiko'):
        try:packages[name]=importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:packages[name]=None
    return dict(version=__version__,python=platform.python_version(),platform=platform.system(),architecture_bits=struct.calcsize('P')*8,packages=packages,threads=threading.active_count(),scope='Read-only metadata. No device scan, connection or credential/environment dump.')


def soak(seconds=30,cancel=None):
    seconds=number(seconds,.05,600,'离线检查秒数')
    from aibox.core.iot_codec import execute
    from aibox.core.protocol import Template,StreamParser
    from aibox.core.protocol_recording import Capture
    from aibox.core.plot_model import PlotModel
    from aibox.core.log_writer import LogWriter
    from aibox.core.timeline import EventRecorder
    started=time.monotonic();cycles=0;result=dict(status='running',scope='Offline simulated pipeline only; not physical-device endurance certification')
    plot=PlotModel();plot.set_pattern(r'v=(\d+)')
    template=Template({'version':1,'name':'soak','header':'aa','fixed_size':3,'fields':[{'name':'value','type':'u16','offset':1}]})
    parser=StreamParser(template);capture=Capture();capture.start();stop=cancel or threading.Event()
    with tempfile.TemporaryDirectory(prefix='aibox-soak-') as directory:
        writer=LogWriter(directory,queue_max=128,max_file_bytes=8192,max_total_bytes=65536)
        recorder=EventRecorder(directory,max_file_bytes=8192);recorder.update_limits(max_total_bytes=65536)
        writer.event_sink=recorder.from_log
        try:
            while time.monotonic()-started<seconds and not stop.is_set():
                value=cycles%65536
                encoded=execute('cbor','encode',parameters={'json':{'value':value}})
                if execute('cbor','decode',encoded['hex'])['json']['value']!=value:raise ValueError('CBOR 往返不一致')
                packet=b'\xaa'+value.to_bytes(2,'little')
                if parser.feed(packet[:1]):raise ValueError('半包不应生成帧')
                frames=parser.feed(packet[1:])
                if len(frames)!=1 or frames[0]['values']['value']!=value:raise ValueError('协议分包解析不一致')
                capture.add('serial','simulated','RX',packet);plot.feed_line('v='+str(value))
                if capture.status()['records']>=128:capture.stop();capture.start()
                writer.push('RX',packet);cycles+=1
                if cycles%256==0:writer.flush();recorder.flush()
                stop.wait(.005)
            writer.flush();recorder.flush()
            if writer.error or recorder.error:raise ValueError('日志或时间线写入失败')
            result.update(status='cancelled' if stop.is_set() else 'passed',cycles=cycles,plot_points=len(plot.channels.get('ch1',[])),capture_records=capture.status()['records'],writer=writer.health(),timeline_dropped=recorder.dropped)
        except Exception as exc:result.update(status='failed',error=str(exc),cycles=cycles)
        finally:writer.close();recorder.close();capture.stop()
        result['writers_stopped']=not writer.is_alive() and not recorder._thread.is_alive()
        if not result['writers_stopped']:result.update(status='failed',error='后台日志线程未退出')
    result['elapsed_s']=time.monotonic()-started
    return result


def execute(operation='environment',seconds=30,cancel=None):
    if operation=='environment':return environment()
    if operation=='soak':return soak(seconds,cancel)
    raise ValueError('diagnose operation=environment/soak')
