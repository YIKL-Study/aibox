"""Bounded, offline CAN tools. Replay consumers never open a CAN bus."""
import json
import math
import re
from pathlib import Path
from functools import wraps

FD_LENGTHS = tuple(range(9)) + (12, 16, 20, 24, 32, 48, 64)
MAX_FILE_BYTES = 8 * 1024**2
MAX_FRAMES = 20000
OPERATIONS = ('inspect', 'database', 'decode', 'encode', 'log', 'signals')


def integer(value, name, low, high):
    if isinstance(value, str):
        try:
            value = int(value, 16) if value.lower().startswith('0x') else int(value, 10)
        except ValueError:
            raise ValueError(f'{name} 须为整数（十六进制加 0x）') from None
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'{name} 须在 {low}–{high}')
    return value


def flag(value, name):
    if type(value) is not bool:
        raise ValueError(f'{name} 须为布尔值')
    return value


def hex_bytes(value):
    if not isinstance(value, str) or len(value) > 192:
        raise ValueError('data 须为最多 64 字节 HEX')
    try:
        return bytes.fromhex(value)
    except ValueError:
        raise ValueError('data 含非法 HEX') from None


def frame(value):
    if not isinstance(value, dict) or set(value) - {'id','extended','fd','brs','esi','remote','dlc','data','timestamp','channel'}:
        raise ValueError('报文字段只允许 id/extended/fd/brs/esi/remote/dlc/data/timestamp/channel')
    ext = flag(value.get('extended', False), 'extended')
    ident = integer(value.get('id'), 'id', 0, 0x1fffffff if ext else 0x7ff)
    fd = flag(value.get('fd', False), 'fd')
    brs = flag(value.get('brs', False), 'brs')
    esi = flag(value.get('esi', False), 'esi')
    remote = flag(value.get('remote', False), 'remote')
    payload = hex_bytes(value.get('data', ''))
    if not fd and (brs or esi) or fd and remote:
        raise ValueError('BRS/ESI 仅用于 FD；FD 不支持远程帧')
    lengths = FD_LENGTHS if fd else tuple(range(9))
    if remote and payload or len(payload) not in lengths:
        raise ValueError('载荷长度非法；FD 线缆长度须为 0–8/12/16/20/24/32/48/64；远程帧无载荷')
    dlc = integer(value.get('dlc', lengths.index(len(payload))), 'dlc', 0, 15 if fd else 8)
    if not remote and lengths[dlc] != len(payload):
        raise ValueError('DLC 编码与实际字节数不一致（DLC 9 = 12 字节）')
    timestamp = value.get('timestamp', 0)
    if type(timestamp) not in (int, float) or not math.isfinite(timestamp) or timestamp < 0:
        raise ValueError('timestamp 须为非负有限秒数')
    channel = value.get('channel', '')
    if not isinstance(channel, str) or len(channel) > 128:
        raise ValueError('channel 须为最多 128 字符文本')
    return dict(id=ident, extended=ext, fd=fd, brs=brs, esi=esi, remote=remote,
                dlc=dlc, data=payload.hex(), timestamp=timestamp, channel=channel)


def inspect(value):
    result = frame(value)
    ident = result['id']
    result['id_hex'] = f'{ident:08X}' if result['extended'] else f'{ident:03X}'
    result['length'] = len(bytes.fromhex(result['data']))
    if result['extended']:
        pf, ps = (ident >> 16) & 255, (ident >> 8) & 255
        result['j1939'] = dict(priority=(ident >> 26) & 7, reserved=(ident >> 25) & 1,
                               data_page=(ident >> 24) & 1, pdu_format=pf, pdu_specific=ps,
                               pgn=((ident >> 8) & 0x3ffff) & (0x3ff00 if pf < 240 else 0x3ffff),
                               source=ident & 255, destination=ps if pf < 240 else None,
                               pdu_type=1 if pf < 240 else 2)
    return result


def read_text(path, encoding='utf-8-sig'):
    with Path(path).open('rb') as stream:
        raw = stream.read(MAX_FILE_BYTES + 1)
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError('输入文件限制 8 MiB')
    return raw.decode(encoding)


def dbc_errors(method):
    @wraps(method)
    def checked(*args, **kwargs):
        from cantools.errors import Error
        try:
            return method(*args, **kwargs)
        except (Error, KeyError, OverflowError) as exc:
            raise ValueError('DBC：' + str(exc)) from exc
    return checked


class Database:
    @dbc_errors
    def __init__(self, path='', text=''):
        import cantools
        if bool(path) == bool(text):
            raise ValueError('请提供 dbc_path 或 dbc_text 其中一个')
        text = read_text(path, 'cp1252') if path else text
        if not isinstance(text, str) or len(text.encode('utf-8')) > MAX_FILE_BYTES:
            raise ValueError('DBC 限制 8 MiB')
        self.db = cantools.database.load_string(text, database_format='dbc', strict=True)
        # cantools warns on duplicate IDs; reject instead of silently selecting one.
        identities = [(m.frame_id, m.is_extended_frame) for m in self.db.messages]
        if len(identities) != len(set(identities)) or len({m.name for m in self.db.messages}) != len(self.db.messages):
            raise ValueError('DBC 有重复帧 ID/类型或消息名')
        self._messages = {(m.frame_id,m.is_extended_frame):m for m in self.db.messages}

    def describe(self):
        return dict(messages=[dict(name=m.name,id=m.frame_id,extended=m.is_extended_frame,length=m.length,fd=m.is_fd or m.length>8,
            signals=[dict(name=s.name,unit=s.unit,minimum=s.minimum,maximum=s.maximum,scale=s.scale,offset=s.offset,
                          signed=s.is_signed,byte_order=s.byte_order,start=s.start,bits=s.length,
                          is_multiplexer=s.is_multiplexer,multiplexer_ids=s.multiplexer_ids,multiplexer_signal=s.multiplexer_signal,
                          choices={str(k):str(v) for k,v in (s.choices or {}).items()}) for s in m.signals]) for m in self.db.messages])

    def message(self, value):
        m = self._messages.get((value['id'],value['extended']))
        if m is None:
            raise ValueError('DBC 无此 ID/标准或扩展帧类型')
        if value['remote']:
            raise ValueError('远程帧没有可解码的数据')
        if m.length != len(bytes.fromhex(value['data'])):
            raise ValueError('载荷长度与 DBC 消息长度不一致')
        return m

    @dbc_errors
    def decode(self, value):
        value = frame(value)
        m = self.message(value)
        raw = bytes.fromhex(value['data'])
        values = m.decode(raw, decode_choices=False, allow_truncated=False, allow_excess=False)
        choices = m.decode(raw, decode_choices=True, allow_truncated=False, allow_excess=False)
        if any(type(v) not in (int, float) or not math.isfinite(v) for v in values.values()):
            raise ValueError('DBC 解码得到非有限数值')
        return dict(frame=value, message=m.name, signals=values,
                    choices={k:str(v) for k,v in choices.items() if not isinstance(v,(int,float))},
                    units={s.name:s.unit for s in m.signals if s.name in values})

    @dbc_errors
    def encode(self, name, signals):
        if not isinstance(name, str) or not isinstance(signals, dict):
            raise ValueError('encode 需要 message 名称与 signals 对象')
        m = self.db.get_message_by_name(name)
        payload = m.encode(signals, strict=True)
        # Padding is explicit in the DBC length. Never silently pad non-wire FD lengths.
        return frame(dict(id=m.frame_id, extended=m.is_extended_frame, fd=m.is_fd or m.length > 8, data=payload.hex()))


DUMP = re.compile(r'^\((\d+(?:\.\d+)?)\)\s+(\S+)\s+([0-9A-Fa-f]{3}|[0-9A-Fa-f]{8})(##[0-9A-Fa-f][0-9A-Fa-f]*|#[0-9A-Fa-f]*|#[Rr][0-8]?)$')


def parse_log(text, format='candump', cancel=None):
    if not isinstance(text, str) or len(text.encode('utf-8')) > MAX_FILE_BYTES:
        raise ValueError('日志限制 8 MiB')
    if format not in ('candump', 'jsonl'):
        raise ValueError('日志格式须为 candump（-L）或 jsonl')
    frames = []
    previous = 0
    for number, line in enumerate(text.splitlines(), 1):
        if cancel is not None and cancel.is_set():raise ValueError('CAN 日志读取已取消')
        line = line.strip()
        if not line or line.startswith(';'):continue
        if len(frames) >= MAX_FRAMES:raise ValueError('单次日志限制 20000 帧，请先拆分文件')
        try:
            if format == 'jsonl':
                item = frame(json.loads(line))
            else:
                match = DUMP.fullmatch(line)
                if match is None:raise ValueError('须为 candump -L 格式；错误帧/终端表格格式暂不支持')
                stamp, channel, ident, tail = match.groups()
                value = dict(id=int(ident,16), extended=len(ident)==8, timestamp=float(stamp), channel=channel)
                if tail.startswith('##'):
                    flags = int(tail[2],16)
                    # Linux CANFD_FDF (4) is redundant with the ## discriminator.
                    if flags & ~7:raise ValueError('未知 CAN FD flags')
                    value.update(fd=True,brs=bool(flags&1),esi=bool(flags&2),data=tail[3:])
                elif tail[1:2].lower() == 'r':
                    value.update(remote=True,dlc=int(tail[2:] or 0))
                else:value['data']=tail[1:]
                item = frame(value)
            if item['timestamp'] < previous:raise ValueError('时间戳倒退；请先整理日志顺序')
            previous = item['timestamp']
            frames.append(item)
        except (ValueError, TypeError, KeyError, OverflowError) as exc:
            raise ValueError(f'日志第 {number} 行：{exc}') from exc
    return frames


def load_log(path='', data='', format='candump', cancel=None):
    if path and data:raise ValueError('path 与 data 互斥')
    return parse_log(read_text(path) if path else data, format, cancel)


def filter_frames(frames, filters=None):
    filters = filters or {}
    if not isinstance(filters, dict) or set(filters) - {'id','mask','extended','channel'}:
        raise ValueError('筛选只支持 id/mask/extended/channel')
    ident = integer(filters.get('id',0), 'filter id',0,0x1fffffff)
    mask = integer(filters.get('mask',0x1fffffff), 'mask',0,0x1fffffff)
    if 'mask' in filters and 'id' not in filters:raise ValueError('mask 需要 id')
    if 'extended' in filters:flag(filters['extended'],'extended')
    return [f for f in frames if ('id' not in filters or f['id'] & mask == ident & mask)
            and ('extended' not in filters or f['extended'] == filters['extended'])
            and ('channel' not in filters or f['channel'] == filters['channel'])]


def serialize_log(frames, format):
    lines=[]
    for value in frames:
        f=frame(value)
        if format == 'jsonl':lines.append(json.dumps(f,ensure_ascii=False,allow_nan=False))
        elif format == 'candump':
            if not f['channel'] or re.search(r'\s',f['channel']):raise ValueError('candump 导出需要无空白的 channel 名称')
            ident=f"{f['id']:08X}" if f['extended'] else f"{f['id']:03X}"
            tail=('##'+str(int(f['brs'])+2*int(f['esi']))+f['data']) if f['fd'] else '#R'+str(f['dlc']) if f['remote'] else '#'+f['data']
            lines.append(f"({f['timestamp']:.9f}) {f['channel']} {ident}{tail}")
        else:raise ValueError('未知导出格式')
    return '\n'.join(lines)+ ('\n' if lines else '')


def execute(operation, data='', parameters=None, base_dir=None, cancel=None):
    p = dict(parameters or {})
    allowed = {'inspect':{'frame'},'database':{'dbc_path','dbc_text'},'decode':{'frame','dbc_path','dbc_text'},'encode':{'message','signals','dbc_path','dbc_text'},
               'log':{'path','format','filters','offset','limit'},'signals':{'path','format','filters','dbc_path','dbc_text','signal'}}
    if operation not in allowed or set(p)-allowed.get(operation,set()):raise ValueError('未知 CAN 操作或参数')
    for key in ('path','dbc_path'):
        if p.get(key):p[key]=str((Path(base_dir or '.')/p[key]).resolve())
    if operation == 'inspect':return inspect(p.get('frame',{}))
    if operation in ('database','decode','encode','signals'):
        db=Database(p.pop('dbc_path',''),p.pop('dbc_text',''))
        if operation=='database':return db.describe()
        if operation=='decode':return db.decode(p.get('frame',{}))
        if operation=='encode':return db.encode(p.get('message'),p.get('signals'))
    frames=filter_frames(load_log(p.get('path',''),data,p.get('format','candump'),cancel),p.get('filters'))
    if operation=='log':
        offset=integer(p.get('offset',0),'offset',0,MAX_FRAMES)
        limit=integer(p.get('limit',100),'limit',1,1000)
        return dict(total=len(frames),offset=offset,frames=frames[offset:offset+limit],
                    duration_s=frames[-1]['timestamp']-frames[0]['timestamp'] if frames else 0)
    return signal_series(frames,db,p.get('signal'),cancel)

def signal_series(frames, db, signal, cancel=None):
    if not isinstance(signal,str) or not signal:raise ValueError('signals 需要 signal（消息名.信号名）')
    if not any(m.name+'.'+s.name == signal for m in db.db.messages for s in m.signals):
        raise ValueError('DBC 中没有信号：'+signal)
    points=[];errors=[];skipped=0
    start=frames[0]['timestamp'] if frames else 0
    for index,f in enumerate(frames):
        if cancel is not None and cancel.is_set():raise ValueError('CAN 信号解析已取消')
        try:
            decoded=db.decode(f)
            for name,value in decoded['signals'].items():
                if decoded['message']+'.'+name==signal:points.append(dict(time_s=f['timestamp']-start,value=value,unit=decoded['units'][name]))
        except ValueError as exc:
            skipped+=1
            if len(errors)<20:errors.append(dict(index=index,error=str(exc)))
    return dict(signal=signal,points=points,skipped=skipped,errors=errors,time_origin=start)
