"""跨通道 JSONL 时间线：独立队列写入、轮转、可检索与导出。"""
import json
import queue
import threading
import uuid
from datetime import timedelta
from collections import deque
from datetime import datetime
from pathlib import Path


def event_data(value):
    if isinstance(value, bytes):
        return dict(hex=value[:65536].hex(' '), text=value[:65536].decode('utf-8',errors='replace'), truncated=len(value)>65536)
    if isinstance(value, str):return value[:65536]
    try:
        text=json.dumps(value,ensure_ascii=False,allow_nan=False)
        return json.loads(text) if len(text)<=65536 else dict(preview=text[:65536],truncated=True)
    except (ValueError,TypeError):return str(value)[:65536]


class EventRecorder:
    def __init__(self, log_dir, project_path=None, max_file_bytes=5*1024**2):
        self.log_dir=Path(log_dir); self.project_path=str(project_path) if project_path else None
        self.session=uuid.uuid4().hex; self.max_file_bytes=max_file_bytes; self.error=None; self.dropped=0
        self._closed=False; self._queue=queue.Queue(maxsize=10000); self._sequence=0
        self.max_total_bytes=None; self.keep_days=None
        self._context=(None,None)
        self._thread=threading.Thread(target=self._run,daemon=True); self._thread.start()

    def record(self, source, direction='', data=None, task_id=None, step_id=None):
        if self._closed:return
        if task_id is None:task_id,step_id=self._context
        event=dict(source=source,direction=direction,data=event_data(data),task_id=task_id,step_id=step_id,
                   project_path=self.project_path,session_id=self.session,ts=datetime.now().astimezone().isoformat(timespec='milliseconds'))
        try:self._queue.put_nowait(event)
        except queue.Full:self.dropped+=1

    def set_context(self,task_id=None,step_id=None):self._context=(task_id,step_id)

    def from_log(self,direction,data):
        text=data if isinstance(data,str) else ''
        if text.startswith('[MODBUS '):source='modbus'
        elif direction in ('RX','TX','SESSION','MARK'):source='serial'
        else:source=direction.split('_')[0].lower()
        self.record(source,direction,data)

    def close(self):
        if self._closed:return
        self._closed=True; self._queue.put(None); self._thread.join(10)

    def flush(self):
        if self._closed:return
        done=threading.Event();self._queue.put(('flush',done))
        if not done.wait(10):raise RuntimeError('时间线刷新超时')

    def update_limits(self,max_total_bytes=None,keep_days=None):
        self.max_total_bytes=max_total_bytes;self.keep_days=keep_days

    def clear(self):
        if self._closed:return
        done=threading.Event();self._queue.put(('clear',done))
        if not done.wait(10):raise RuntimeError('时间线清理超时')

    def _cleanup(self,current):
        files=sorted(self.log_dir.glob('timeline_*.jsonl'))
        cutoff=(datetime.now()-timedelta(days=self.keep_days)).strftime('%Y%m%d') if self.keep_days else None
        total=sum(path.stat().st_size for path in files if path.exists())
        for path in files:
            if path==current:continue
            date=path.name.split('_')[1]
            if cutoff and date<cutoff or self.max_total_bytes and total>self.max_total_bytes:
                size=path.stat().st_size;path.unlink();total-=size

    def _run(self):
        stream=None; date=None; index=1; size=0
        try:
            while True:
                event=self._queue.get()
                if event is None:break
                if isinstance(event,tuple):
                    kind,done=event
                    try:
                        if stream:stream.flush()
                        if kind=='clear':
                            if stream:stream.close()
                            stream=None;date=None;index=1;size=0
                            for old in self.log_dir.glob('timeline_*.jsonl'):old.unlink()
                    except OSError as exc:self.error=str(exc)
                    done.set();continue
                self._sequence+=1; event['seq']=self._sequence
                line=(json.dumps(event,ensure_ascii=False,allow_nan=False)+'\n').encode('utf-8')
                today=event['ts'][:10].replace('-','')
                try:
                    maximum=min(self.max_file_bytes,self.max_total_bytes) if self.max_total_bytes else self.max_file_bytes
                    if date!=today or stream is None or size+len(line)>maximum:
                        if stream:stream.close()
                        if date!=today:date=today;index=1
                        else:index+=1
                        self.log_dir.mkdir(parents=True,exist_ok=True)
                        while True:
                            path=self.log_dir/('timeline_%s_%03d.jsonl'%(date,index))
                            current=path.stat().st_size if path.exists() else 0
                            if current+len(line)<=maximum or current==0:break
                            index+=1
                        stream=path.open('ab');size=current
                    stream.write(line);stream.flush();size+=len(line)
                    if self._sequence%100==0 or self.max_total_bytes and size>=maximum:self._cleanup(path)
                except OSError as exc:
                    self.error=str(exc)
                    if stream:
                        try:stream.close()
                        except OSError:pass
                    stream=None
        finally:
            if stream:stream.close()


def query_timeline(log_dir,source=None,grep=None,task_id=None,limit=500,cancel=None):
    if type(limit) is not int or not 1<=limit<=10000:raise ValueError('时间线条数须为 1–10000')
    results=[]
    files=sorted(Path(log_dir).glob('timeline_*.jsonl'),key=lambda path:(path.stem.split('_')[1],int(path.stem.split('_')[-1])))
    for path in reversed(files):
        matches=deque(maxlen=limit-len(results))
        with path.open(encoding='utf-8',errors='replace') as stream:
            for line in stream:
                if cancel is not None and cancel.is_set():raise ValueError('时间线读取已取消')
                try:event=json.loads(line)
                except ValueError:continue
                if not isinstance(event,dict):continue
                if source and event.get('source')!=source:continue
                if task_id and event.get('task_id')!=task_id:continue
                if grep and grep.casefold() not in line.casefold():continue
                matches.append(event)
        results=list(matches)+results
        if len(results)>=limit:break
    return results
