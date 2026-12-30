"""Bounded offline Matter TLV and RFC 8949 CBOR codecs, independent of Qt.

The typed JSON document preserves map pairs, tags, widths and indefinite chunks.
Offsets are absolute byte ranges [offset, offset+length); encoder ignores spans.
No schema lookup, decompression, semantic CBOR tag execution or device I/O.
"""
import json
import math
import re
import struct
from pathlib import Path

FORMATS = ('matter', 'cbor')
OPERATIONS = ('decode', 'encode')
MAX_BYTES = 256 * 1024
MAX_NODES = 4096
MAX_DEPTH = 32
MAX_JSON = 4 * 1024 * 1024
SIZES = (1, 2, 4, 8)


def integer(value, low=0, high=2**64-1, name='整数'):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'{name}须为 {low}–{high} 的整数')
    return value


def hex_bytes(value):
    if not isinstance(value, str) or len(value) > MAX_BYTES * 3:
        raise ValueError('HEX 输入过大或不是文本（上限 256 KiB）')
    if re.search(r'[^0-9a-fA-F\s]', value):
        raise ValueError('HEX 只接受十六进制数字和空白')
    try:
        result = bytes.fromhex(value)
    except ValueError as exc:
        raise ValueError('HEX 必须由完整字节组成') from exc
    if len(result) > MAX_BYTES:
        raise ValueError('二进制输入限制 256 KiB')
    return result


def floating(value):
    if isinstance(value, str) and value in ('NaN', 'Infinity', '-Infinity'):
        return {'NaN': math.nan, 'Infinity': math.inf, '-Infinity': -math.inf}[value]
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError('浮点值须为有限数，或字符串 NaN/Infinity/-Infinity')
    return value


def json_float(value):
    if math.isnan(value): return 'NaN'
    if math.isinf(value): return 'Infinity' if value > 0 else '-Infinity'
    return value


class Budget:
    def __init__(self, cancel=None):
        self.count = 0
        self.cancel = cancel

    def visit(self, depth):
        if self.cancel is not None and self.cancel.is_set(): raise ValueError('编解码已取消')
        self.count += 1
        if depth > MAX_DEPTH: raise ValueError('嵌套深度限制 32')
        if self.count > MAX_NODES: raise ValueError('节点数量限制 4096')


class Reader(Budget):
    def __init__(self, raw, cancel=None):
        super().__init__(cancel)
        if len(raw) > MAX_BYTES: raise ValueError('二进制输入限制 256 KiB')
        self.raw = raw
        self.pos = 0

    def take(self, size):
        if size > len(self.raw) - self.pos:
            raise ValueError(f'字节 {self.pos}：数据截断，需要 {size} 字节')
        start = self.pos
        self.pos += size
        return self.raw[start:self.pos]

    def number(self, width, endian='big'):
        return int.from_bytes(self.take(width), endian)

    def span(self, node, start, value_start):
        node['span'] = dict(offset=start, length=self.pos-start, value_offset=value_start, value_length=self.pos-value_start)
        return node

    def cbor(self, depth=0, chunk_type=None):
        self.visit(depth)
        start = self.pos
        head = self.number(1)
        major, ai = head >> 5, head & 31
        if ai in (28, 29, 30): raise ValueError(f'字节 {start}：保留的 CBOR 附加信息')
        indefinite = ai == 31
        width = 0 if ai < 24 else 1 << (ai-24) if ai < 28 else None
        if indefinite:
            if major not in (2, 3, 4, 5): raise ValueError(f'字节 {start}：非法 break/不定长类型')
            arg = None
        else:
            arg = ai if ai < 24 else self.number(width)
        value_start = start+1 if major in (0,1,6,7) else self.pos
        if chunk_type is not None and (major != chunk_type or indefinite):
            raise ValueError('不定长字符串必须由同类型的定长块组成')
        names = ('uint', 'negative', 'bytes', 'text', 'array', 'map', 'tag', 'simple')
        node = dict(type=names[major])
        if indefinite: node['indefinite'] = True
        elif major != 7 or ai < 25: node['width'] = width
        if major in (0, 1): node['value'] = arg if major == 0 else -1-arg
        elif major in (2, 3):
            if indefinite:
                chunks = []
                while self.pos < len(self.raw) and self.raw[self.pos] != 255:
                    chunks.append(self.cbor(depth+1, major))
                self._break()
                node['chunks'] = chunks
            else:
                data = self.take(arg)
                node['value'] = data.hex(' ') if major == 2 else data.decode('utf-8', errors='strict')
        elif major in (4, 5):
            if arg is not None and arg * (2 if major == 5 else 1) > MAX_NODES-self.count:
                raise ValueError('容器节点数量超过限制 4096')
            values = []
            while (indefinite and self.pos < len(self.raw) and self.raw[self.pos] != 255) or (not indefinite and len(values) < arg):
                child = self.cbor(depth+1)
                if major == 5: child = dict(key=child, value=self.cbor(depth+1))
                values.append(child)
            if indefinite: self._break()
            node['items' if major == 4 else 'entries'] = values
        elif major == 6:
            node['value'] = arg
            node['item'] = self.cbor(depth+1)
        elif ai in (20, 21): node.update(type='bool', value=ai == 21)
        elif ai == 22: node.update(type='null', value=None)
        elif ai == 23: node.update(type='undefined')
        elif ai in (25, 26, 27):
            size = {25: 2, 26: 4, 27: 8}[ai]
            node.update(type='float', width=size, value=json_float(struct.unpack('>'+{2:'e',4:'f',8:'d'}[size], arg.to_bytes(size,'big'))[0]))
        else:
            if ai == 24 and arg < 32: raise ValueError('CBOR simple 两字节形式的值必须 >=32')
            node['value'] = arg
        return self.span(node, start, value_start)

    def _break(self):
        if self.take(1) != b'\xff': raise ValueError('不定长容器缺少 break')

    def matter(self, depth=0, parent=None):
        self.visit(depth)
        start = self.pos
        control = self.number(1)
        kind, tag_control = control & 31, control >> 5
        if kind >= 24: raise ValueError(f'字节 {start}：非法 Matter 类型或意外容器结束符')
        tag = {'kind': ('anonymous','context','common','common','implicit','implicit','qualified','qualified')[tag_control]}
        if tag_control == 1: tag['number'] = self.number(1)
        elif tag_control >= 2:
            width = 2 if tag_control in (2,4,6) else 4
            if tag_control >= 6: tag.update(vendor=self.number(2,'little'), profile=self.number(2,'little'))
            tag.update(number=self.number(width,'little'), width=width)
        if parent == 'array' and tag_control != 0: raise ValueError('Matter array 元素必须使用匿名标签')
        if parent == 'structure' and tag_control == 0: raise ValueError('Matter structure 字段不能使用匿名标签')
        if tag_control == 1 and parent not in ('structure','list'): raise ValueError('context 标签只能出现在 structure/list 中')
        value_start = self.pos
        node = dict(tag=tag)
        if kind <= 7:
            width = 1 << (kind & 3)
            node.update(type='int' if kind < 4 else 'uint', width=width, value=int.from_bytes(self.take(width),'little',signed=kind<4))
        elif kind in (8,9): node.update(type='bool',value=kind==9)
        elif kind in (10,11):
            width = 4 if kind == 10 else 8
            node.update(type='float',width=width,value=json_float(struct.unpack('<f' if width==4 else '<d',self.take(width))[0]))
        elif kind <= 19:
            width = 1 << (kind & 3)
            size = self.number(width,'little')
            value_start = self.pos
            data = self.take(size)
            node.update(type='text' if kind<16 else 'bytes',width=width,value=data.decode('utf-8',errors='strict') if kind<16 else data.hex(' '))
        elif kind == 20: node.update(type='null',value=None)
        else:
            name = {21:'structure',22:'array',23:'list'}[kind]
            items = []
            while self.pos < len(self.raw) and self.raw[self.pos] != 24:
                items.append(self.matter(depth+1,name))
            if self.take(1) != b'\x18': raise ValueError('Matter 容器缺少匿名结束符')
            node.update(type=name,items=items)
        return self.span(node,start,value_start)


class Writer(Budget):
    def __init__(self,cancel=None):
        super().__init__(cancel)
        self.raw = bytearray()

    def put(self,raw):
        if len(self.raw)+len(raw) > MAX_BYTES: raise ValueError('编码结果限制 256 KiB')
        self.raw.extend(raw)

    def cbor_head(self,major,value,width=None,indefinite=False):
        if indefinite:
            self.put(bytes([(major<<5)|31]));return
        integer(value)
        if width is None: width = 0 if value<24 else next(w for w in SIZES if value < 1<<(8*w))
        if type(width) is not int or width not in (0,1,2,4,8): raise ValueError('CBOR width 须为 0/1/2/4/8')
        if width == 0:
            if value >= 24: raise ValueError('内联值必须小于 24')
            self.put(bytes([(major<<5)|value]));return
        if value >= 1<<(8*width): raise ValueError('CBOR 数值不适合指定 width')
        self.put(bytes([(major<<5)|{1:24,2:25,4:26,8:27}[width]])+value.to_bytes(width,'big'))

    def node(self,node,depth=0,format='cbor'):
        self.visit(depth)
        if not isinstance(node,dict) or not isinstance(node.get('type'),str): raise ValueError('节点必须包含 type')
        kind = node['type']
        fields = {'uint':{'value','width'}, 'negative':{'value','width'}, 'int':{'value','width'},
                  'float':{'value','width'}, 'simple':{'value','width'}, 'bool':{'value','width'},
                  'null':{'value','width'}, 'undefined':{'width'},
                  'bytes':{'value','width','indefinite','chunks'}, 'text':{'value','width','indefinite','chunks'},
                  'array':{'items','width','indefinite'}, 'map':{'entries','width','indefinite'},
                  'tag':{'value','width','item'}, 'structure':{'items'}, 'list':{'items'}}
        allowed = fields.get(kind,set()) | {'type','span'} | ({'tag'} if format=='matter' else set())
        if set(node)-allowed: raise ValueError('节点包含不适用的字段')
        if format=='matter': return self.matter(node,depth)
        indefinite = node.get('indefinite',False)
        if type(indefinite) is not bool: raise ValueError('indefinite 必须为布尔值')
        if indefinite and kind not in ('bytes','text','array','map'): raise ValueError('该类型不支持不定长')
        width = node.get('width')
        value = node.get('value')
        if kind in ('bool','null','undefined') and width not in (None,0): raise ValueError('固定控制类型的 width 只能为 0')
        if indefinite and 'width' in node: raise ValueError('不定长类型不能指定 width')
        if 'chunks' in node and not indefinite: raise ValueError('定长字符串不接受 chunks')
        if kind in ('uint','negative'):
            integer(value,0 if kind=='uint' else -2**64,2**64-1 if kind=='uint' else -1)
            self.cbor_head(0 if kind=='uint' else 1,value if kind=='uint' else -1-value,width)
        elif kind in ('bytes','text'):
            major = 2 if kind=='bytes' else 3
            if indefinite:
                if 'value' in node: raise ValueError('不定长字符串请编辑 chunks，不允许同时提供 value')
                self.cbor_head(major,0,indefinite=True)
                for chunk in self.children(node,'chunks'):
                    if not isinstance(chunk,dict) or chunk.get('type')!=kind or chunk.get('indefinite',False): raise ValueError('字符串块必须同类型且为定长')
                    self.node(chunk,depth+1)
                self.put(b'\xff')
            else:
                raw = hex_bytes(value) if kind=='bytes' else self.text(value)
                self.cbor_head(major,len(raw),width);self.put(raw)
        elif kind in ('array','map'):
            items = self.children(node,'items' if kind=='array' else 'entries')
            self.cbor_head(4 if kind=='array' else 5,len(items),width,indefinite)
            for child in items:
                if kind=='array': self.node(child,depth+1)
                else:
                    if not isinstance(child,dict) or set(child)!={'key','value'}: raise ValueError('map entries 须为 key/value 节点对')
                    self.node(child['key'],depth+1);self.node(child['value'],depth+1)
            if indefinite: self.put(b'\xff')
        elif kind=='tag':
            self.cbor_head(6,value,width);self.node(node.get('item'),depth+1)
        elif kind=='bool':
            if type(value) is not bool: raise ValueError('bool value 必须为布尔值')
            self.put(b'\xf5' if value else b'\xf4')
        elif kind=='null':
            if value is not None: raise ValueError('null value 必须为 null')
            self.put(b'\xf6')
        elif kind=='undefined': self.put(b'\xf7')
        elif kind=='simple':
            integer(value,0,255)
            if 20<=value<=31: raise ValueError('simple 20–31 使用命名类型或为保留值')
            self.cbor_head(7,value,width)
        elif kind=='float': self.float(value,8 if width is None else width,'>')
        else: raise ValueError('未知 CBOR 节点类型：'+kind)

    @staticmethod
    def children(node,key):
        items = node.get(key)
        if not isinstance(items,list) or len(items)>MAX_NODES: raise ValueError(key+' 须为不超过 4096 项的数组')
        return items

    @staticmethod
    def text(value):
        if not isinstance(value,str) or len(value)>MAX_BYTES: raise ValueError('text value 须为 UTF-8 文本，上限 256 KiB')
        raw = value.encode('utf-8',errors='strict')
        if len(raw)>MAX_BYTES: raise ValueError('UTF-8 数据限制 256 KiB')
        return raw

    def float(self,value,width,endian):
        sizes = (4,8) if endian=='<' else (2,4,8)
        if type(width) is not int or width not in sizes: raise ValueError('浮点 width 不合法')
        raw = struct.pack(endian+{2:'e',4:'f',8:'d'}[width],floating(value))
        if endian=='>': self.put(bytes([{2:249,4:250,8:251}[width]]))
        self.put(raw)

    def matter(self,node,depth):
        tag = node.get('tag',{'kind':'anonymous'})
        if not isinstance(tag,dict): raise ValueError('tag 须为对象')
        name = tag.get('kind')
        if name not in ('anonymous','context','common','implicit','qualified'): raise ValueError('未知 Matter tag kind')
        expected={'kind'} if name=='anonymous' else {'kind','number'} if name=='context' else {'kind','number','width','vendor','profile'} if name=='qualified' else {'kind','number','width'}
        if set(tag)-expected: raise ValueError('标签包含未知字段')
        tag_bytes=b'';control=0
        if name=='context': control=1;tag_bytes=integer(tag.get('number'),0,255).to_bytes(1,'little')
        elif name!='anonymous':
            number=integer(tag.get('number'),0,2**32-1)
            width=tag.get('width',2 if number<65536 else 4)
            if type(width) is not int or width not in (2,4): raise ValueError('profile tag width 须为 2/4')
            control={'common':2,'implicit':4,'qualified':6}[name]+(width==4)
            if name=='qualified': tag_bytes=integer(tag.get('vendor'),0,65535).to_bytes(2,'little')+integer(tag.get('profile'),0,65535).to_bytes(2,'little')
            tag_bytes+=integer(number,0,2**(width*8)-1).to_bytes(width,'little')
        kind=node['type'];value=node.get('value');width=node.get('width');raw=b''
        if set(node)&{'chunks','indefinite'}: raise ValueError('Matter 不支持 CBOR 的 chunks/indefinite')
        if kind in ('bool','null','array') and 'width' in node: raise ValueError('该 Matter 类型不接受 width')
        if kind in ('int','uint'):
            integer(value,-2**63 if kind=='int' else 0,2**63-1 if kind=='int' else 2**64-1)
            if width is None:
                width=next(w for w in SIZES if -(1<<(8*w-1))<=value<(1<<(8*w-1))) if kind=='int' else next(w for w in SIZES if value<1<<(8*w))
            if type(width) is not int or width not in SIZES: raise ValueError('整数 width 须为 1/2/4/8')
            integer(value,-(1<<(width*8-1)) if kind=='int' else 0,(1<<(width*8-(kind=='int')))-1)
            code=(0 if kind=='int' else 4)+SIZES.index(width);raw=value.to_bytes(width,'little',signed=kind=='int')
        elif kind=='bool':
            if type(value) is not bool: raise ValueError('bool value 必须为布尔值')
            code=9 if value else 8
        elif kind=='float':
            width=8 if width is None else width
            if type(width) is not int or width not in (4,8): raise ValueError('Matter 浮点 width 须为 4/8')
            code=10 if width==4 else 11
            raw=struct.pack('<f' if width==4 else '<d',floating(value))
        elif kind in ('text','bytes'):
            data=self.text(value) if kind=='text' else hex_bytes(value)
            if width is None: width=next(w for w in SIZES if len(data)<1<<(w*8))
            if type(width) is not int or width not in SIZES: raise ValueError('长度 width 须为 1/2/4/8')
            integer(len(data),0,(1<<(width*8))-1)
            code=(12 if kind=='text' else 16)+SIZES.index(width);raw=len(data).to_bytes(width,'little')+data
        elif kind=='null':
            if value is not None: raise ValueError('null value 必须为 null')
            code=20
        elif kind in ('structure','array','list'): code={'structure':21,'array':22,'list':23}[kind]
        else: raise ValueError('未知 Matter 节点类型：'+kind)
        self.put(bytes([(control<<5)|code])+tag_bytes+raw)
        if kind in ('structure','array','list'):
            for child in self.children(node,'items'): self.node(child,depth+1,'matter')
            self.put(b'\x18')


def from_json(value, budget=None, depth=0):
    budget=budget or Budget();budget.visit(depth)
    if value is None: return dict(type='null')
    if type(value) is bool: return dict(type='bool',value=value)
    if type(value) is int: return dict(type='uint' if value>=0 else 'negative',value=value)
    if type(value) is float:
        if not math.isfinite(value): raise ValueError('普通 JSON 不接受非有限浮点；请使用类型 JSON')
        return dict(type='float',value=value,width=8)
    if isinstance(value,str): return dict(type='text',value=value)
    if isinstance(value,list): return dict(type='array',items=[from_json(v,budget,depth+1) for v in value])
    if isinstance(value,dict):
        if not all(isinstance(k,str) for k in value): raise ValueError('普通 JSON 对象键必须为文本')
        return dict(type='map',entries=[dict(key=from_json(k,budget,depth+1),value=from_json(v,budget,depth+1)) for k,v in value.items()])
    raise ValueError('不支持的普通 JSON 值')


def plain_json(node):
    kind=node['type']
    if kind in ('uint','negative','text','bool','null'):
        if 'chunks' in node: return ''.join(plain_json(c) for c in node['chunks'])
        return node.get('value')
    if kind=='float' and type(node['value']) in (int,float): return node['value']
    if kind=='array': return [plain_json(v) for v in node['items']]
    if kind=='map':
        result={}
        for pair in node['entries']:
            key=plain_json(pair['key'])
            if not isinstance(key,str) or key in result: raise ValueError('含非文本键或重复键，请使用带类型的 document')
            result[key]=plain_json(pair['value'])
        return result
    raise ValueError('含字节串、标签、simple、undefined 或非有限浮点，请使用带类型的 document')


def decode(format,raw,sequence=False,cancel=None):
    if format not in FORMATS: raise ValueError('未知编解码格式')
    reader=Reader(raw,cancel);items=[]
    while reader.pos<len(raw):
        if format=='cbor' and items and not sequence: raise ValueError(f'字节 {reader.pos}：CBOR 项后存在多余数据；序列须显式启用 sequence')
        items.append(reader.matter() if format=='matter' else reader.cbor())
    if not items: raise ValueError('输入不能为空')
    document=dict(format=format,version=1,items=items)
    result=dict(format=format,size=len(raw),hex=raw.hex(' '),nodes=reader.count,document=document)
    if format=='cbor':
        try: result['json']=[plain_json(n) for n in items] if sequence else plain_json(items[0])
        except ValueError as exc: result['json_unavailable']=str(exc)
    return result


def execute(format,operation,data='',parameters=None,base_dir=None,cancel=None):
    if format not in FORMATS or operation not in OPERATIONS: raise ValueError('未知编解码格式或操作')
    p={} if parameters is None else parameters
    if not isinstance(p,dict) or set(p)-{'document','json','path','sequence'}: raise ValueError('参数只允许 document/json/path/sequence')
    sequence=p.get('sequence',False)
    if type(sequence) is not bool: raise ValueError('sequence 必须为布尔值')
    if operation=='decode':
        if 'document' in p or 'json' in p: raise ValueError('decode 不接受 document/json')
        if 'path' in p:
            if data: raise ValueError('path 和 data 互斥')
            if not isinstance(p['path'],str) or not p['path']: raise ValueError('path 须为文件路径')
            path=Path(p['path']);path=(Path(base_dir or '.')/path).resolve()
            with path.open('rb') as stream: raw=stream.read(MAX_BYTES+1)
        else: raw=hex_bytes(data)
        return decode(format,raw,sequence,cancel)
    if data or 'path' in p or ('document' in p)==('json' in p): raise ValueError('encode 需要 document 或 json，且不接受 data/path')
    if 'json' in p:
        if format!='cbor': raise ValueError('Matter 编码需要带标签和类型的 document')
        items=[from_json(p['json'],Budget(cancel))]
    else:
        document=p['document']
        if not isinstance(document,dict) or set(document)-{'format','version','items'} or document.get('format')!=format or type(document.get('version')) is not int or document['version']!=1:
            raise ValueError('document 需要 format、version:1、items')
        items=Writer.children(document,'items')
    if not items or format=='cbor' and not sequence and len(items)!=1: raise ValueError('CBOR 默认恰好一项；多项须启用 sequence')
    writer=Writer(cancel)
    try:
        for node in items: writer.node(node,format=format)
        return decode(format,bytes(writer.raw),sequence,cancel)
    except (OverflowError,struct.error,UnicodeError) as exc:
        raise ValueError('数值超出位宽或 UTF-8 编码无效：'+str(exc)) from exc


def guide():
    return dict(formats=list(FORMATS),operations=list(OPERATIONS),transport='offline',
        limits=dict(bytes=MAX_BYTES,nodes=MAX_NODES,depth=MAX_DEPTH),
        document={'format':'matter','version':1,'items':[{'type':'structure','items':[{'type':'uint','tag':{'kind':'context','number':0},'width':1,'value':42}]}]},
        matter_types=['int','uint','bool','float','text','bytes','null','structure','array','list'],
        matter_tags=['anonymous','context','common','implicit','qualified'],
        cbor_types=['uint','negative','bytes','text','array','map','tag','bool','null','undefined','simple','float'],
        notes=['Decode data=HEX OR parameters.path=binary file, relative to project/server directory. No HEX text-file auto-detection.',
          'Encode parameters.document={format,version:1,items:[typed nodes]} OR parameters.json=plain JSON (CBOR only).',
          'span offsets are zero-based bytes, length includes header/tag and container terminator. Encoder recomputes/ignores span annotations.',
          'CBOR defaults to exactly one root item. Explicit sequence=true allows multiple items. Matter accepts multiple root elements.',
          'CBOR array.items holds nodes; map.entries holds {key:node,value:node}, preserving order, duplicate keys and complex keys.',
          'CBOR tag uses value=tag number and item=node; it is opaque, no semantic expansion. bignums remain tag+bytes.',
          'CBOR indefinite=true: strings require chunks of definite same-type nodes; arrays/maps use items/entries. Break and missing map values are checked.',
          'CBOR width 0 means inline (<24); otherwise 1/2/4/8 argument bytes. Float width 2/4/8. Matter integers/lengths use 1/2/4/8; floats 4/8, little endian.',
          'Matter tag={kind,number,width:2|4}; qualified also has vendor/profile (uint16). Context number is uint8, no width. Anonymous has no number.',
          'Matter context tags require structure/list; structure children must be tagged; array children must be anonymous. No cluster schema, mandatory field or array element type validation.',
          'UTF-8 is strict. bytes.value is HEX. Nonfinite float.value uses strings NaN/Infinity/-Infinity; NaN payload/sign bits are normalized on encode.',
          'CBOR json is returned only for values representable in plain JSON without key/value loss; otherwise json_unavailable explains why. Use document to retain typed information.',
          'Output is not deterministic/canonical CBOR certification. Widths, chunk boundaries and map order are retained; absent widths choose shortest integers/lengths and float64.',
          'Automation codec step supports format/operation/data/parameters and decode input_from=earlier.reply_hex. Encoding returns hex for an explicit serial hex_from step.',
          'No Matter transport framing, encryption/decryption, certificates, commissioning or device I/O.'],
        examples=[dict(format='matter',operation='decode',data='15 24 00 2a 18'),dict(format='cbor',operation='encode',parameters={'json':{'temperature':23.45,'enabled':True}})])
