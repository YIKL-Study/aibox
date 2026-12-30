"""Declarative binary protocols: no scripts, device access or implicit sends."""
import copy
import json
import math
import re
import struct
from pathlib import Path
from fractions import Fraction
from aibox.core.data_tools import calculate_check, CRC_PRESETS

MAX_FRAME = 4096
MAX_INPUT = 1024**2
MAX_RECORDS = 20000
FORMATS = {'u8':'B','i8':'b','u16':'H','i16':'h','u32':'I','i32':'i','u64':'Q','i64':'q','f32':'f','f64':'d'}
CHECKS = {**{k:v['width']//8 for k,v in CRC_PRESETS.items()}, 'SUM8':1,'XOR8':1,'LRC':1,'none':0}
OPERATIONS = ('validate','decode','encode','stream','test','replay','analyze')


def integer(value, name, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'{name} 须为 {low}–{high} 的整数')
    return value


def number(value, name):
    try:finite=type(value) in (int,float) and math.isfinite(value)
    except OverflowError:finite=False
    if not finite:raise ValueError(f'{name} 须为有限数值')
    return value


def binary(value, maximum=MAX_INPUT):
    if not isinstance(value,str) or len(value)>maximum*3:
        raise ValueError(f'HEX 输入最多 {maximum} 字节')
    try:raw=bytes.fromhex(value)
    except ValueError:raise ValueError('非法 HEX 输入') from None
    if len(raw)>maximum:raise ValueError(f'HEX 输入最多 {maximum} 字节')
    return raw


def object_keys(value, allowed, name):
    if not isinstance(value,dict) or set(value)-set(allowed):raise ValueError(name+' 包含未知字段或不是对象')


def read_text(path, maximum=MAX_INPUT):
    with Path(path).open('rb') as stream:raw=stream.read(maximum+1)
    if len(raw)>maximum:raise ValueError(f'文件最多 {maximum} 字节')
    return raw.decode('utf-8-sig')


class Template:
    def __init__(self, document):
        object_keys(document,{'version','name','header','footer','fixed_size','length','checksum','fields'},'模板')
        if type(document.get('version')) is not int or document['version']!=1:raise ValueError('模板 version 须为 1')
        if not isinstance(document.get('name'),str) or not 1<=len(document['name'])<=128:raise ValueError('请填写模板名称')
        self.document=copy.deepcopy(document)
        document=self.document
        self.header=binary(document.get('header',''),32);self.footer=binary(document.get('footer',''),32)
        self.fixed=document.get('fixed_size');self.length=document.get('length')
        if ('fixed_size' in document)==('length' in document):raise ValueError('fixed_size 与 length 必须且只能指定一个')
        if 'fixed_size' in document:integer(self.fixed,'fixed_size',1,MAX_FRAME)
        if 'length' in document:
            object_keys(self.length,{'offset','size','endian','adjust'},'length')
            if not self.header:raise ValueError('变长字节流需要非空 header 重同步')
            integer(self.length.get('offset'),'length.offset',len(self.header),MAX_FRAME-1)
            if type(self.length.get('size')) is not int or self.length['size'] not in (1,2,4):raise ValueError('长度宽度须为 1/2/4')
            if self.length.get('endian','little') not in ('little','big'):raise ValueError('长度 endian 须为 little/big')
            integer(self.length.get('adjust',0),'length.adjust',-MAX_FRAME,MAX_FRAME)
        self.check=document.get('checksum',{'algorithm':'none'})
        object_keys(self.check,{'algorithm','endian','start','end'},'checksum')
        self.algorithm=self.check.get('algorithm','none')
        if self.algorithm not in CHECKS:raise ValueError('未知校验算法')
        self.check_size=CHECKS[self.algorithm]
        if self.check.get('endian','little') not in ('little','big'):raise ValueError('校验 endian 须为 little/big')
        integer(self.check.get('start',0),'checksum.start',0,MAX_FRAME)
        if 'end' in self.check:integer(self.check['end'],'checksum.end',1,MAX_FRAME)
        fields=document.get('fields',[])
        if not isinstance(fields,list) or len(fields)>128:raise ValueError('fields 须为最多 128 个字段的数组')
        self.fields=[];names=set();occupied=set(range(len(self.header)*8));front=len(self.header)
        if self.length:
            off,size=self.length['offset'],self.length['size'];front=max(front,off+size)
            occupied.update(range(off*8,(off+size)*8))
        for f in fields:
            object_keys(f,{'name','offset','type','endian','length','scale','bias','bit_offset','bit_length','const','choices'},'字段')
            name=f.get('name');kind=f.get('type')
            if not isinstance(name,str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,63}',name) or name in names:raise ValueError('字段名称须为唯一标识符')
            names.add(name);offset=integer(f.get('offset'),'字段 offset',0,MAX_FRAME-1)
            if kind in FORMATS:size=struct.calcsize(FORMATS[kind])
            elif kind in ('bytes','text'):size=integer(f.get('length'),'字段 length',1,MAX_FRAME)
            else:raise ValueError('未知字段类型')
            if kind in FORMATS and 'length' in f:raise ValueError('数值字段宽度由 type 决定')
            endian=f.get('endian','little')
            if endian not in ('little','big'):raise ValueError('字段 endian 须为 little/big')
            bits=size*8;start=0
            if 'bit_offset' in f or 'bit_length' in f:
                if kind not in ('u8','u16','u32','u64'):raise ValueError('位域仅支持无符号整数字段')
                start=integer(f.get('bit_offset',0),'bit_offset',0,bits-1)
                bits=integer(f.get('bit_length'),'bit_length',1,size*8-start)
            scale=number(f.get('scale',1),'scale');bias=number(f.get('bias',0),'bias')
            if scale==0:raise ValueError('scale 不能为 0')
            if kind not in FORMATS and (set(f)&{'scale','bias','choices'}):raise ValueError('字节/文本字段不支持缩放或枚举')
            choices=f.get('choices',{})
            if not isinstance(choices,dict) or len(choices)>256 or any(not isinstance(k,str) or not re.fullmatch(r'-?\d+',k) or not isinstance(v,str) for k,v in choices.items()):raise ValueError('choices 须为原始整数文本到标签的对象')
            if choices and (kind.startswith('f') or len(set(choices.values()))!=len(choices) or len({int(k) for k in choices})!=len(choices)):raise ValueError('枚举需要整数类型和唯一标签')
            if choices:f['choices']={str(int(k)):v for k,v in choices.items()}
            bits_used={(offset+(bit//8 if endian=='little' else size-1-bit//8))*8+bit%8 for bit in range(start,start+bits)}
            if occupied&bits_used:raise ValueError('字段与帧头/长度/其他字段重叠：'+name)
            occupied.update(bits_used);front=max(front,offset+size)
            self.fields.append(dict(spec=f,name=name,kind=kind,offset=offset,size=size,endian=endian,start=start,bits=bits,scale=scale,bias=bias))
        self.minimum=max(1,front+self.check_size+len(self.footer))
        if not 1<=self.minimum<=MAX_FRAME or self.fixed is not None and self.fixed<self.minimum:raise ValueError('帧长度不足或超过 4096 字节')
        self._check_range(self.fixed if self.fixed is not None else self.minimum)
        if self.fixed is None and self.check_size and self.check.get('end',0)>self.minimum-self.check_size-len(self.footer):raise ValueError('checksum.end 超过最小帧校验位置')
        # Constants use the same strict encoder rules as supplied values.
        for f in self.fields:
            if 'const' in f['spec']:self._pack_value(f,f['spec']['const'])

    def _check_range(self,total):
        position=total-len(self.footer)-self.check_size
        start=self.check.get('start',0);end=self.check.get('end',position)
        if self.check_size and not 0<=start<end<=position:raise ValueError('校验范围须在校验字段之前，且非空')
        return position,start,end

    def total(self,raw):
        if self.fixed is not None:return self.fixed
        p=self.length;end=p['offset']+p['size']
        if len(raw)<end:return None
        total=int.from_bytes(raw[p['offset']:end],p.get('endian','little'))+p.get('adjust',0)
        if not self.minimum<=total<=MAX_FRAME:raise ValueError('长度字段超出模板范围')
        return total

    def decode(self,raw):
        if not isinstance(raw,bytes) or not 1<=len(raw)<=MAX_FRAME:raise ValueError('帧须为 1–4096 字节')
        if len(raw)!=self.total(raw):raise ValueError('实际帧长与模板/长度字段不一致')
        if not raw.startswith(self.header) or self.footer and not raw.endswith(self.footer):raise ValueError('帧头/帧尾不匹配')
        position,start,end=self._check_range(len(raw))
        if self.check_size:
            expected=calculate_check(raw[start:end],self.algorithm)['value']
            if int.from_bytes(raw[position:position+self.check_size],self.check.get('endian','little'))!=expected:raise ValueError('帧校验失败')
        values={};labels={};details=[]
        for f in self.fields:
            part=raw[f['offset']:f['offset']+f['size']];kind=f['kind']
            if kind=='bytes':value=part.hex(' ');original=value
            elif kind=='text':value=part.decode('utf-8',errors='strict');original=value
            else:
                original=struct.unpack(('<' if f['endian']=='little' else '>')+FORMATS[kind],part)[0]
                if 'bit_length' in f['spec']:original=(original>>f['start'])&((1<<f['bits'])-1)
                value=number(original*f['scale']+f['bias'],f['name'])
                label=f['spec'].get('choices',{}).get(str(original))
                if label is not None:labels[f['name']]=label
            if 'const' in f['spec']:
                packed=self._pack_value(f,f['spec']['const'])
                if kind in FORMATS:
                    if kind.startswith('f'):
                        matches=part==struct.pack(('<' if f['endian']=='little' else '>')+FORMATS[kind],packed)
                    else:matches=original==packed
                    if not matches:raise ValueError('固定字段不匹配：'+f['name'])
                elif part!=packed:raise ValueError('固定字段不匹配：'+f['name'])
            values[f['name']]=value
            details.append(dict(name=f['name'],offset=f['offset'],bytes=f['size'],raw_hex=part.hex(' '),value=value))
        return dict(hex=raw.hex(' '),bytes=len(raw),values=values,labels=labels,fields=details,checksum_ok=True)

    def _pack_value(self,f,value):
        kind=f['kind']
        if kind in ('bytes','text'):
            if not isinstance(value,str):raise ValueError('字段需要文本/HEX：'+f['name'])
            raw=binary(value,MAX_FRAME) if kind=='bytes' else value.encode('utf-8')
            if len(raw)!=f['size']:raise ValueError('字段字节长度不符：'+f['name'])
            return raw
        if isinstance(value,str):
            matches=[int(k) for k,v in f['spec'].get('choices',{}).items() if v==value]
            if not matches:raise ValueError('未知枚举值：'+f['name'])
            original=matches[0]
        else:
            number(value,f['name'])
            if kind.startswith('f'):original=(value-f['bias'])/f['scale']
            else:
                exact=(Fraction(str(value))-Fraction(str(f['bias'])))/Fraction(str(f['scale']))
                original=round(exact)
                if abs(exact-original)>Fraction(1,10**8):raise ValueError('物理量无法精确量化：'+f['name'])
        if kind.startswith('f'):
            try:struct.pack(('<' if f['endian']=='little' else '>')+FORMATS[kind],original)
            except (OverflowError,struct.error) as exc:raise ValueError('浮点数超出范围：'+f['name']) from exc
            return original
        if not isinstance(original,int):
            nearest=round(original)
            if not math.isclose(original,nearest,rel_tol=0,abs_tol=1e-8):raise ValueError('物理量无法精确量化：'+f['name'])
            original=nearest
        low=-(1<<(f['bits']-1)) if kind.startswith('i') else 0
        high=(1<<(f['bits']-int(kind.startswith('i'))))-1
        integer(original,f['name'],low,high)
        return original

    def encode(self,values,size=None,fill=0):
        if not isinstance(values,dict) or set(values)-{f['name'] for f in self.fields}:raise ValueError('values 包含未知字段或不是对象')
        total=self.fixed if self.fixed is not None else self.minimum if size is None else size
        integer(total,'帧长度',self.minimum,MAX_FRAME);integer(fill,'fill',0,255)
        if self.fixed is not None and size is not None and size!=self.fixed:raise ValueError('不能更改 fixed_size')
        raw=bytearray([fill])*total;raw[:len(self.header)]=self.header
        if self.footer:raw[-len(self.footer):]=self.footer
        if self.length:
            p=self.length;length=integer(total-p.get('adjust',0),'长度字段',0,(1<<(p['size']*8))-1)
            raw[p['offset']:p['offset']+p['size']]=length.to_bytes(p['size'],p.get('endian','little'))
        for f in self.fields:
            if f['name'] not in values and 'const' not in f['spec']:raise ValueError('缺少字段：'+f['name'])
            value=values.get(f['name'],f['spec'].get('const'))
            original=self._pack_value(f,value)
            if 'const' in f['spec'] and original!=self._pack_value(f,f['spec']['const']):raise ValueError('固定字段不能更改：'+f['name'])
            off=f['offset'];end=off+f['size']
            if f['kind'] not in FORMATS:raw[off:end]=original
            elif 'bit_length' in f['spec']:
                mask=((1<<f['bits'])-1)<<f['start'];container=int.from_bytes(raw[off:end],f['endian'])
                raw[off:end]=((container&~mask)|(original<<f['start'])).to_bytes(f['size'],f['endian'])
            else:raw[off:end]=struct.pack(('<' if f['endian']=='little' else '>')+FORMATS[f['kind']],original)
        position,start,end=self._check_range(total)
        if self.check_size:raw[position:position+self.check_size]=calculate_check(raw[start:end],self.algorithm)['value'].to_bytes(self.check_size,self.check.get('endian','little'))
        return self.decode(bytes(raw))


class StreamParser:
    def __init__(self,template):
        self.template=template;self.buffer=bytearray();self.offset=0;self.noise=0;self.invalid=0;self.errors=[]

    def reset(self):
        self.offset+=len(self.buffer);self.buffer.clear()

    def feed(self,data,cancel=None):
        if not isinstance(data,bytes) or len(data)>MAX_INPUT:raise ValueError('分块须为最多 1 MiB bytes')
        frames=[]
        for start in range(0,len(data),MAX_FRAME):
            if cancel is not None and cancel.is_set():raise ValueError('协议解析已取消')
            self.buffer.extend(data[start:start+MAX_FRAME])
            while self.buffer:
                header=self.template.header
                if header:
                    index=self.buffer.find(header)
                    drop=index if index>=0 else max(0,len(self.buffer)-len(header)+1)
                    if drop:self.offset+=drop;self.noise+=drop;del self.buffer[:drop]
                    if index<0:break
                try:total=self.template.total(self.buffer)
                except ValueError as exc:
                    self._bad(exc);continue
                if total is None or len(self.buffer)<total:break
                try:result=self.template.decode(bytes(self.buffer[:total]))
                except ValueError as exc:
                    self._bad(exc);continue
                result['offset']=self.offset;frames.append(result)
                if len(frames)>MAX_RECORDS:raise ValueError('单次解析超过 20000 帧')
                del self.buffer[:total];self.offset+=total
        return frames

    def _bad(self,exc):
        self.invalid+=1
        if len(self.errors)<20:self.errors.append(dict(offset=self.offset,error=str(exc)))
        del self.buffer[:1];self.offset+=1

    def status(self):
        return dict(pending_hex=self.buffer.hex(' '),pending_bytes=len(self.buffer),noise_bytes=self.noise,invalid_candidates=self.invalid,errors=list(self.errors))


def execute(operation,data='',parameters=None,base_dir=None,cancel=None):
    if parameters is not None and not isinstance(parameters,dict):raise ValueError('parameters 须为对象')
    p=dict(parameters or {})
    if operation == 'analyze':
        from aibox.core.protocol_analysis import inspect, prepare
        batch, name = prepare(data, p, base_dir, cancel)
        return inspect(batch, name, cancel)
    object_keys(p,{'template','template_path','values','size','fill','chunks','cases','path','filters','offset','limit'},'parameters')
    allowed={'validate':set(),'decode':set(),'encode':{'values','size','fill'},'stream':{'chunks','offset','limit'},'test':{'cases'},'replay':{'path','filters','offset','limit'}}
    if operation not in OPERATIONS or set(p)-{'template','template_path'}-allowed.get(operation,set()):raise ValueError('未知协议操作或参数')
    if ('template' in p)==('template_path' in p):raise ValueError('请提供 template 或 template_path 其中一个')
    root=Path(base_dir or '.')
    document=p['template'] if 'template' in p else json.loads(read_text(root/p['template_path']))
    template=Template(document)
    if operation=='validate':return dict(valid=True,minimum_size=template.minimum,checksum_bytes=template.check_size,template=template.document)
    if operation=='decode':return template.decode(binary(data,MAX_FRAME))
    if operation=='encode':return template.encode(p.get('values',{}),p.get('size'),p.get('fill',0))
    if operation=='stream':
        if data and 'chunks' in p:raise ValueError('data 与 chunks 互斥')
        chunks=p.get('chunks',[data])
        if not isinstance(chunks,list) or len(chunks)>20000:raise ValueError('chunks 须为最多 20000 个 HEX 字符串')
        parser=StreamParser(template);frames=[];total=0
        for chunk in chunks:
            if cancel is not None and cancel.is_set():raise ValueError('协议解析已取消')
            raw=binary(chunk);total+=len(raw)
            if total>MAX_INPUT:raise ValueError('分块总输入超过 1 MiB')
            frames.extend(parser.feed(raw,cancel))
            if len(frames)>MAX_RECORDS:raise ValueError('单次解析超过 20000 帧')
        offset=integer(p.get('offset',0),'offset',0,MAX_RECORDS);limit=integer(p.get('limit',100),'limit',1,1000)
        return dict(total=len(frames),frames=frames[offset:offset+limit],offset=offset,**parser.status())
    if operation=='test':return run_cases(template,p.get('cases',[]),cancel)
    from aibox.core.protocol_recording import replay,load_records
    if data and p.get('path'):raise ValueError('data 与 path 互斥')
    records=load_records(read_text(root/p['path'],8*MAX_INPUT) if p.get('path') else data,cancel)
    return replay(template,records,p.get('filters'),p.get('offset',0),p.get('limit',100),cancel)


def run_cases(template,cases,cancel=None):
    if not isinstance(cases,list) or not 1<=len(cases)<=200:raise ValueError('cases 须为 1–200 个样例')
    results=[]
    for index,case in enumerate(cases):
        if cancel is not None and cancel.is_set():raise ValueError('样例测试已取消')
        object_keys(case,{'name','data','values','expect_error'},'样例')
        if type(case.get('expect_error',False)) is not bool:raise ValueError('expect_error 须为布尔值')
        if not case.get('expect_error') and not isinstance(case.get('values'),dict):raise ValueError('正常样例需要 values 期望值（可只检查部分字段）')
        try:
            result=template.decode(binary(case.get('data',''),MAX_FRAME));error=None
        except ValueError as exc:result=None;error=str(exc)
        passed=bool(error) if case.get('expect_error') else error is None and all(result['values'].get(k)==v and k in result['values'] for k,v in case['values'].items())
        results.append(dict(index=index,name=case.get('name',str(index+1)),passed=passed,result=result,error=error))
    return dict(passed=all(r['passed'] for r in results),cases=results)
