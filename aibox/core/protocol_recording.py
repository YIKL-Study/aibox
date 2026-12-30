"""Bounded in-memory capture and transport-independent replay, never device sends."""
import bisect
import json
import re
import threading
import time
from aibox.core.protocol import MAX_INPUT,MAX_RECORDS,StreamParser,integer,number,binary,object_keys


def record(value):
    object_keys(value,{'time_s','source','channel','direction','data','boundary'},'录制记录')
    stamp=number(value.get('time_s'),'time_s')
    if stamp<0:raise ValueError('time_s 须为非负秒数')
    source=value.get('source');channel=value.get('channel');direction=value.get('direction')
    if not isinstance(source,str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,31}',source):raise ValueError('source 须为小写来源标识符')
    if not isinstance(channel,str) or not 1<=len(channel)<=256:raise ValueError('channel 须为 1–256 字符文本')
    if direction not in ('RX','TX'):raise ValueError('direction 须为 RX/TX')
    boundary=value.get('boundary',False)
    if type(boundary) is not bool:raise ValueError('boundary 须为布尔值')
    raw=binary(value.get('data',''),65536)
    return dict(time_s=stamp,source=source,channel=channel,direction=direction,data=raw.hex(' '),boundary=boundary)


def load_records(text,cancel=None):
    if not isinstance(text,str) or len(text.encode('utf-8'))>8*MAX_INPUT:raise ValueError('录制日志限制 8 MiB')
    records=[];previous=0;total=0
    for index,line in enumerate(text.splitlines(),1):
        if cancel is not None and cancel.is_set():raise ValueError('录制读取已取消')
        if not line.strip():continue
        try:
            value=record(json.loads(line));total+=len(binary(value['data']))
            if value['time_s']<previous:raise ValueError('时间戳倒退')
            previous=value['time_s'];records.append(value)
            if len(records)>MAX_RECORDS or total>4*MAX_INPUT:raise ValueError('录制最多 20000 条 / 4 MiB 原始数据')
        except (ValueError,TypeError) as exc:raise ValueError(f'录制第 {index} 行：{exc}') from exc
    return records


def dump_records(records):
    # Validate both individual records and aggregate limits/order before export.
    text=''.join(json.dumps(record(r),ensure_ascii=False,allow_nan=False)+'\n' for r in records)
    load_records(text)
    return text


class Capture:
    def __init__(self,clock=time.monotonic):
        self.clock=clock;self.lock=threading.Lock();self.active=False;self.records=[];self.bytes=0;self.error=''

    def clear(self):
        with self.lock:self.active=False;self.records=[];self.bytes=0;self.error='';self._estimated=0

    def fail(self,message):
        with self.lock:self.error=message;self.active=False

    def start(self):
        with self.lock:
            self.records=[];self.bytes=0;self.error='';self.start_time=self.clock();self.active=True;self._estimated=0

    def stop(self):
        with self.lock:self.active=False;return list(self.records)

    def add(self,source,channel,direction,raw,boundary=False):
        with self.lock:
            if not self.active:return
            estimate=3*len(raw)+6*len(channel)+512
            if self._estimated+estimate>8*MAX_INPUT or len(self.records)>=MAX_RECORDS or self.bytes+len(raw)>4*MAX_INPUT or len(raw)>65536:
                self.error='录制达到 20000 条 / 4 MiB / 单块 64 KiB / 导出 8 MiB 限制，已停止';self.active=False;return
            stamp=max(self.records[-1]['time_s'] if self.records else 0,self.clock()-self.start_time)
            # Store bytes here. HEX/JSON conversion happens after recording stops.
            self.records.append(dict(time_s=stamp,source=source,channel=channel,direction=direction,raw=bytes(raw),boundary=boundary));self.bytes+=len(raw);self._estimated+=estimate

    def snapshot(self):
        with self.lock:
            if self.active:raise ValueError('请先停止录制再导出或回放')
            values=list(self.records)
        return [dict(time_s=r['time_s'],source=r['source'],channel=r['channel'],direction=r['direction'],data=r['raw'].hex(' '),boundary=r['boundary']) for r in values]

    def status(self):
        with self.lock:return dict(active=self.active,records=len(self.records),bytes=self.bytes,error=self.error)


def replay(template,records,filters=None,offset=0,limit=100,cancel=None,return_all=False):
    filters={} if filters is None else filters
    object_keys(filters,{'source','channel','direction'},'filters')
    if any(not isinstance(value,str) for value in filters.values()):raise ValueError('筛选值须为文本')
    if 'direction' in filters and filters['direction'] not in ('RX','TX'):raise ValueError('direction 须为 RX/TX')
    offset=integer(offset,'offset',0,MAX_RECORDS);limit=integer(limit,'limit',1,1000)
    parsers={};frames=[];boundary_residue=[];matched=0;boundary_pending_bytes=0
    for index,r in enumerate(records):
        if cancel is not None and cancel.is_set():raise ValueError('协议回放已取消')
        if any(r[key]!=value for key,value in filters.items()):continue
        matched+=1;flow=(r['source'],r['channel'],r['direction'])
        if flow not in parsers:
            if len(parsers)>=128:raise ValueError('单次回放最多 128 个独立数据流')
            parsers[flow]=StreamParser(template)
        parser=parsers[flow]
        if r['boundary']:
            if parser.buffer:
                boundary_pending_bytes+=len(parser.buffer)
                if len(boundary_residue)<20:boundary_residue.append(dict(record_index=index,pending_hex=parser.buffer.hex(' '),reason='message boundary before record'))
            parser.reset()
        decoded=parser.feed(binary(r['data'],65536),cancel)
        for fr in decoded:frames.append(dict(record_index=index,time_s=r['time_s'],source=flow[0],channel=flow[1],direction=flow[2],**fr))
        if len(frames)>MAX_RECORDS:raise ValueError('单次回放最多 20000 帧')
        if r['boundary']:
            boundary_pending_bytes+=len(parser.buffer)
            if parser.buffer and len(boundary_residue)<20:boundary_residue.append(dict(record_index=index,pending_hex=parser.buffer.hex(' ')))
            parser.reset()
    return dict(total=len(frames),frames=frames if return_all else frames[offset:offset+limit],offset=offset,matched_records=matched,
                flows=[dict(source=s,channel=c,direction=d,**p.status()) for (s,c,d),p in parsers.items()],boundary_residue=boundary_residue,boundary_pending_bytes=boundary_pending_bytes)


class ReplayClock:
    """A seekable software clock. Caller processes records locally, never sends."""
    def __init__(self,records,clock=time.monotonic):
        self.times=[r['time_s'] for r in records];self.clock=clock;self.position=0;self.speed=1;self.playing=False

    def play(self):
        if not self.times:return
        if self.position>=self.times[-1]:self.position=0
        self.origin=self.position;self.anchor=self.clock();self.playing=True

    def tick(self):
        if self.playing:
            self.position=min(self.times[-1],self.origin+(self.clock()-self.anchor)*self.speed)
            if self.position>=self.times[-1]:self.playing=False
        return bisect.bisect_right(self.times,self.position)

    def pause(self):self.tick();self.playing=False

    def seek(self,seconds):
        number(seconds,'seconds')
        self.position=min(max(seconds,0),self.times[-1] if self.times else 0);self.origin=self.position;self.anchor=self.clock()

    def rate(self,speed):
        if not .1<=number(speed,'speed')<=20:raise ValueError('speed 须为 0.1–20')
        self.tick();self.speed=speed;self.origin=self.position;self.anchor=self.clock()


def ble_logger(capture,token,writer):
    """Capture BLE's typed HEX events; truncated notifications stop recording."""
    def log(direction,text):
        if capture.status()['active'] and direction in ('BLE_RX','BLE_TX'):
            try:
                value=json.loads(text)
                if value.get('truncated'):capture.fail('BLE 通知已被上游截断，录制停止，未把残片当作完整数据')
                else:
                    raw=binary(value.get('hex',''),65536)
                    kind='write' if direction=='BLE_TX' else 'notify' if 'seq' in value else 'read'
                    channel=token+'/'+str(value.get('characteristic',''))+'/'+kind
                    capture.add('ble',channel,direction[-2:],raw,boundary=direction=='BLE_RX' and 'seq' not in value)
            except (ValueError,TypeError):capture.fail('BLE 录制事件无有效原始 HEX，已停止')
        if writer is not None:writer.push(direction,text)
    return log


def network_observer(capture,mode):
    source='udp' if mode=='udp' else 'tcp'
    def observe(direction,data,channel,boundary):capture.add(source,channel,direction,data,boundary)
    return observe
