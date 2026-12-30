"""Bounded TCP SCPI, RTT bridge capture, and page-0 ITM decoding. No VISA/SDK."""
import hashlib
import errno
import math
import os
import socket
import tempfile
import threading
import time
from pathlib import Path

MAX_BYTES = 1024 * 1024
OPERATIONS = ('scpi', 'rtt', 'itm')


def number(value, low, high, name):
    if type(value) not in (int,float) or not math.isfinite(value) or not low<=value<=high:
        raise ValueError(f'{name} 须为 {low}–{high} 的有限数')
    return value


def count(value, low, high, name):
    if type(value) is not int:raise ValueError(name+' 须为整数')
    return int(number(value,low,high,name))


class ResourceLease:
    """Cross-process advisory ownership; retain inode and never read a locked byte."""
    def __init__(self,key):
        from aibox.core.runtime_info import _runtime_dir
        root=_runtime_dir()/'resource-locks'
        name=hashlib.sha256(key.encode()).hexdigest()+'.lock'
        try:
            root.mkdir(parents=True,exist_ok=True)
            self.stream=(root/name).open('a+b')
        except OSError as exc:
            if exc.errno not in (errno.EACCES,errno.EPERM,errno.EROFS):raise
            root=Path(tempfile.gettempdir())/('aibox-resource-locks-'+str(getattr(os,'getuid',lambda:0)()))
            root.mkdir(parents=True,exist_ok=True)
            self.stream=(root/name).open('a+b')
        try:
            if os.name=='nt':
                import msvcrt
                self.stream.seek(0,2)
                if self.stream.tell()==0:self.stream.write(b'0');self.stream.flush()
                self.stream.seek(0);msvcrt.locking(self.stream.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(self.stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            self.stream.close();raise ValueError('资源正被其他工具箱操作占用') from None

    def close(self):self.stream.close()
    def __enter__(self):return self
    def __exit__(self,*args):self.close()


class TCPChannel:
    def __init__(self,host,port,timeout=5,cancel=None,logger=None,register=None):
        if not isinstance(host,str) or not host.strip() or len(host)>253 or any(c.isspace() or c in '/\\\x00' for c in host):raise ValueError('host 须为主机名或 IP，不含 URL/空白')
        self.host=host.strip();self.port=count(port,1,65535,'端口');self.timeout=number(timeout,.1,30,'超时秒')
        self.cancel=cancel;self.logger=logger;self.socket=None;self.lease=None;self.closed=False;self.lock=threading.Lock();self.buffer=bytearray()
        try:
            self.check();self.lease=ResourceLease(f'tcp:{self.host.casefold()}:{self.port}')
            sock=socket.create_connection((self.host,self.port),timeout=self.timeout)
            with self.lock:
                if self.closed:sock.close();raise ValueError('连接已取消')
                self.socket=sock
            self.socket.settimeout(.1)
            if register:register(self)
            self.check()
        except BaseException:self.close();raise

    def check(self):
        if self.closed or self.cancel is not None and self.cancel.is_set():raise ValueError('通信已取消；已发送数据不回滚')

    def send(self,raw):
        end=time.monotonic()+self.timeout;view=memoryview(raw);sent=0
        while sent<len(raw):
            self.check()
            if time.monotonic()>=end:raise TimeoutError('发送超时，结果可能不确定；未自动重试')
            try:n=self.socket.send(view[sent:])
            except socket.timeout:continue
            if not n:raise ConnectionError('发送时连接断开')
            sent+=n
        if self.logger:self.logger('TX',raw)

    def recv(self,deadline,size=4096):
        while True:
            self.check()
            if time.monotonic()>=deadline:raise TimeoutError('等待响应超时；未自动重试')
            try:raw=self.socket.recv(size)
            except socket.timeout:continue
            if not raw:raise ConnectionError('远端已断开连接')
            if self.logger:self.logger('RX',raw)
            return raw

    def read_exact(self,size,deadline):
        while len(self.buffer)<size:self.buffer.extend(self.recv(deadline,min(4096,size-len(self.buffer))))
        raw=bytes(self.buffer[:size]);del self.buffer[:size];return raw

    def close(self):
        with self.lock:
            self.closed=True;sock=self.socket;self.socket=None
        if sock:
            try:sock.shutdown(socket.SHUT_RDWR)
            except OSError:pass
            sock.close()
        if self.lease:self.lease.close();self.lease=None
    def __enter__(self):return self
    def __exit__(self,*args):self.close()


def validate_scpi(host,port=5025,command='*IDN?',action='query',response='line',timeout=5,max_bytes=65536):
    if not isinstance(host,str) or not host.strip() or len(host)>253 or any(c.isspace() or c in '/\\\x00' for c in host):
        raise ValueError('SCPI host 须为主机名或 IP')
    count(port,1,65535,'SCPI 端口')
    number(timeout,.1,30,'SCPI 超时秒')
    if action not in ('query','write') or response not in ('line','block'):raise ValueError('SCPI action=query/write，response=line/block')
    if not isinstance(command,str) or not 1<=len(command)<=4096 or any(c in command for c in '\r\n\x00'):raise ValueError('SCPI 命令须为单行 1–4096 字符')
    raw=command.encode('ascii',errors='strict')+b'\n'
    if action=='query' and '?' not in command:raise ValueError('query 命令须含 ?；写操作请显式选择 write')
    if action=='write' and '?' in command:raise ValueError('含 ? 的命令请选择 query 并读取响应')
    return raw, count(max_bytes,1,MAX_BYTES,'响应上限')


def scpi(host,port=5025,command='*IDN?',action='query',response='line',timeout=5,max_bytes=65536,cancel=None,logger=None,register=None):
    raw, maximum = validate_scpi(host, port, command, action, response, timeout, max_bytes)
    with TCPChannel(host,port,timeout,cancel,logger,register) as channel:
        channel.send(raw)
        if action=='write':return dict(action=action,sent=len(raw),acknowledged=False,note='仅确认 TCP 写入，不代表仪器已执行；未自动重试')
        deadline=time.monotonic()+channel.timeout
        if response=='block':
            if channel.read_exact(1,deadline)!=b'#':raise ValueError('响应不是 IEEE 488.2 二进制定长块')
            digit=channel.read_exact(1,deadline)
            if digit not in b'123456789':raise ValueError('仅支持 #1–#9 定长块，不支持 #0 不定长块')
            length=channel.read_exact(int(digit),deadline)
            if not length.isdigit():raise ValueError('二进制块长度非法')
            length=int(length)
            if length>maximum:raise ValueError('二进制响应超过配置上限')
            payload=channel.read_exact(length,deadline)
            return dict(action=action,response=response,size=length,hex=payload.hex(' '))
        while b'\n' not in channel.buffer:
            channel.buffer.extend(channel.recv(deadline,min(4096,maximum+2-len(channel.buffer))))
            if len(channel.buffer)>maximum+1:raise ValueError('SCPI 行响应超过配置上限')
        payload=bytes(channel.buffer).split(b'\n',1)[0].removesuffix(b'\r')
        if len(payload)>maximum:raise ValueError('SCPI 行响应超过配置上限')
        text=payload.decode('ascii',errors='strict');numeric=None
        try:
            numeric=float(text.strip())
            if not math.isfinite(numeric) or abs(numeric)>=9e36:numeric=None
        except ValueError:pass
        return dict(action=action,response=response,text=text,number=numeric,size=len(payload),hex=payload.hex(' '))


def rtt(host='127.0.0.1',port=19021,seconds=10,timeout=5,max_bytes=65536,send_hex='',cancel=None,logger=None,register=None):
    seconds=number(seconds,.01,3600,'采集秒数');maximum=count(max_bytes,1,MAX_BYTES,'采集字节上限')
    if not isinstance(send_hex,str) or len(send_hex)>12288:raise ValueError('RTT 下行 HEX 限制 4096 字节')
    outgoing=bytes.fromhex(send_hex)
    if len(outgoing)>4096:raise ValueError('RTT 下行限制 4096 字节')
    raw=bytearray();reason='duration';started=time.monotonic()
    with TCPChannel(host,port,timeout,cancel,logger,register) as channel:
        if outgoing:channel.send(outgoing)
        end=time.monotonic()+seconds
        while time.monotonic()<end:
            if cancel is not None and cancel.is_set():reason='cancelled';break
            try:chunk=channel.recv(min(end,time.monotonic()+.15),min(4096,maximum-len(raw)))
            except TimeoutError:continue
            except ConnectionError:reason='disconnected';break
            except ValueError:
                if cancel is None or not cancel.is_set():raise
                reason='cancelled';break
            raw.extend(chunk)
            if len(raw)>=maximum:reason='limit';break
    return dict(transport='rtt-tcp',size=len(raw),hex=raw.hex(' '),text=raw.decode('utf-8',errors='replace'),stop_reason=reason,elapsed_s=time.monotonic()-started,truncated=reason=='limit')


def itm(data='',path='',port=0,cancel=None,base_dir=None):
    """Parse complete raw ITM capture; do not interpret hardware/trace clock metadata."""
    port=count(port,0,31,'ITM stimulus 端口')
    if path:
        if data:raise ValueError('path 和 data 互斥')
        with (Path(base_dir or '.')/path).open('rb') as stream:raw=stream.read(MAX_BYTES+1)
    else:
        if not isinstance(data,str) or len(data)>MAX_BYTES*3:raise ValueError('ITM HEX 输入过大')
        raw=bytes.fromhex(data)
    if len(raw)>MAX_BYTES:raise ValueError('ITM 数据上限 1 MiB')
    events=[];payload=bytearray();offset=0;page=0;overflow=0;pending=''
    while offset<len(raw):
        if cancel is not None and cancel.is_set():raise ValueError('解析已取消')
        if len(events)>=20000:raise ValueError('ITM 事件数量上限 20000')
        start=offset;header=raw[offset];offset+=1;kind='protocol'
        if header&3:
            width=1<<((header&3)-1)
            if offset+width>len(raw):pending=raw[start:].hex(' ');break
            chunk=raw[offset:offset+width];offset+=width
            kind='hardware' if header&4 else 'stimulus'
            source=header>>3
            item=dict(kind=kind,offset=start,length=offset-start,port=source,page=page,hex=chunk.hex(' '))
            if kind=='stimulus' and page==0 and source==port:payload.extend(chunk)
        elif header==0:
            while offset<len(raw) and raw[offset]==0:offset+=1
            if offset==len(raw):pending=raw[start:].hex(' ');break
            if offset-start>=5 and raw[offset]==128:offset+=1;page=0;kind='sync'
            else:raise ValueError(f'字节 {start}：非法 ITM 同步序列')
            item=dict(kind=kind,offset=start,length=offset-start)
        elif header==0x70:
            overflow+=1;item=dict(kind='overflow',offset=start,length=1)
        else:
            if header&128:
                for _ in range(5):
                    if offset==len(raw):break
                    byte=raw[offset];offset+=1
                    if not byte&128:break
                else:raise ValueError(f'字节 {start}：协议扩展过长')
                if offset==len(raw) and raw[offset-1]&128:pending=raw[start:].hex(' ');break
            if header&8:page=None  # Nonzero stimulus page metadata is retained, never guessed as port 0.
            item=dict(kind=kind,offset=start,length=offset-start,hex=raw[start:offset].hex(' '))
        events.append(item)
    return dict(size=len(raw),events=events,overflow=overflow,pending_hex=pending,port=port,hex=payload.hex(' '),text=payload.decode('utf-8',errors='replace'),scope='ITM page-0 stimulus; protocol/hardware packets retained without semantic decoding')


def execute(operation,parameters=None,base_dir=None,cancel=None,logger=None,register=None):
    allowed={'scpi':{'host','port','command','action','response','timeout','max_bytes'},'rtt':{'host','port','seconds','timeout','max_bytes','send_hex'},'itm':{'data','path','port'}}
    p={} if parameters is None else parameters
    if operation not in allowed or not isinstance(p,dict) or set(p)-allowed[operation]:raise ValueError('未知调试操作或参数')
    if operation=='itm':return itm(**p,base_dir=base_dir,cancel=cancel)
    return (scpi if operation=='scpi' else rtt)(**p,cancel=cancel,logger=logger,register=register)

GUIDE=dict(operations=list(OPERATIONS),scpi={'host':'127.0.0.1','port':5025,'action':'query','command':'*IDN?','response':'line','timeout':5,'max_bytes':65536},rtt={'host':'127.0.0.1','port':19021,'seconds':10,'max_bytes':65536,'send_hex':''},itm={'data':'01 48 01 69','port':0},notes=['Explicit operations only, no auto reconnect/retry. query returns number only for finite single-number readings below instrument sentinel magnitude 9e36.','write reports TCP delivery only, not instrument acknowledgement. No automatic *RST, output enable, or setting changes.','TCP port must offer raw SCPI; VISA/USB/GPIB/VXI-11/HiSLIP unsupported. Definite IEEE488.2 binary block response=block; #0 unsupported.','RTT connects to an already configured J-Link/OpenOCD RTT TCP server. No direct probe reset/clock setup. Capture <=3600 seconds /1 MiB; stop_reason limit is explicit.','ITM input is raw SWO bytes, not text log/TPIU formatted trace. Only page-0 stimulus text is extracted; hardware/protocol events retained without timing semantics. Nonzero/unknown extension page is not guessed. pending_hex reports incomplete final packet.','Long operations: use task_start with type=debug params={operation,parameters} for job_status/job_cancel. Endpoint ownership is advisory across toolbox processes, not other applications or DNS aliases.'])
