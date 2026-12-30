"""Bounded VT terminal model and raw input mapping, independent of Qt/serial I/O."""
import codecs
from collections import deque
import threading
import pyte

ENCODINGS=('utf-8','gb18030','latin-1')
MAX_PASTE=65536


class EscapeFilter:
    """Keep bounded ANSI sequences; consume OSC/DCS/APC without side effects."""
    def __init__(self,reply=None,screen=None):self.state='text';self.buffer='';self.escaped=False;self.reply=reply;self.screen=screen
    def sequence(self,value):
        if value=='\x1b[?4m':
            if self.reply:self.reply(b'\x1b[>4;0m')
            return ''
        if value=='\x1b[?u':
            if self.reply:self.reply(b'\x1b[?0u')
            return ''
        if value in ('\x1b[>c','\x1b[>0c'):
            if self.reply:self.reply(b'\x1b[>0;0;0c')
            return ''
        if value=='\x1b[18t':
            if self.reply and self.screen:
                screen=self.screen();self.reply(f'\x1b[8;{screen.lines};{screen.columns}t'.encode())
            return ''
        if value.startswith(('\x1b[>','\x1b[=')):return ''
        if value.startswith('\x1b[?') and value[-1] not in 'hlncJK':return ''
        return value
    def feed(self,text):
        result=[]
        for char in text:
            state=self.state
            if state=='string' or state=='osc':
                if char=='\x9c' or self.escaped and char=='\\' or state=='osc' and char=='\x07':
                    content=self.buffer.removesuffix('\x1b')
                    self.state='text';self.escaped=False;self.buffer=''
                    if result:yield ''.join(result);result=[]
                    if state=='osc' and self.reply and content in ('10;?','11;?'):
                        color='d9d9/e1e1/e9e9' if content=='10;?' else '1010/1515/1d1d'
                        self.reply(('\x1b]'+content[:2]+';rgb:'+color+'\x1b\\').encode())
                else:
                    self.escaped=char=='\x1b'
                    if state=='osc' and len(self.buffer)<128:self.buffer+=char
                continue
            if char=='\x1b':self.state='escape';self.buffer=char;continue
            if state=='text':
                if char=='\x9b':self.state='csi';self.buffer='\x1b['
                elif char=='\x9d':self.state='osc'
                elif char in ('\x90','\x98','\x9e','\x9f'):self.state='string'
                else:result.append(char)
            elif state=='escape':
                if char=='[':self.state='csi';self.buffer+=char
                elif char==']':self.state='osc';self.buffer='';self.escaped=False
                elif char in 'P_^X':self.state='string';self.buffer=''
                elif char in '()#%':self.state='extra';self.buffer+=char
                else:result.append(self.buffer+char);self.buffer='';self.state='text'
            elif state=='extra':result.append(self.buffer+char);self.buffer='';self.state='text'
            elif state=='csi':
                self.buffer+=char
                if len(self.buffer)>128:self.buffer='';self.state='discard_csi'
                elif '@'<=char<='~':
                    sequence=self.buffer;self.buffer='';self.state='text'
                    if result:yield ''.join(result);result=[]
                    sequence=self.sequence(sequence)
                    if sequence:yield sequence
                elif not ' '<=char<='?':self.buffer='';self.state='text'
            elif state=='discard_csi':
                if '@'<=char<='~':self.state='text'
        if result:yield ''.join(result)


class TerminalScreen(pyte.HistoryScreen):
    """Normal scrollback plus isolated DEC alternate screen (47/1047/1049)."""
    FIELDS=('buffer','cursor','margins','savepoints','tabstops','charset','g0_charset','g1_charset','saved_columns','mode','history','columns','lines')
    def __init__(self,columns,lines,reply=None,history=1000):
        self.reply=reply;self.alternate=False;self._primary=None
        super().__init__(columns,lines,history=history)
    def write_process_input(self,data):
        if self.reply:self.reply(data.encode('ascii'))
    def report_device_status(self,mode,**kwargs):
        if kwargs.get('private'):
            if mode==6:self.write_process_input(f'\x1b[?{self.cursor.y+1};{self.cursor.x+1}R')
        else:super().report_device_status(mode)
    def resize(self, lines=None, columns=None):
        lines, columns = lines or self.lines, columns or self.columns
        if lines < self.lines and not self.alternate:
            # A hidden terminal can receive its banner before Qt measures the
            # first visible grid. Trim unused bottom rows before scrolling.
            last = max((y for y, row in self.buffer.items() if y < self.lines and
                        any(cell.data.strip() or cell.bg != 'default' for cell in row.values())),
                       default=-1)
            shift = min(self.cursor.y, max(0, max(last, self.cursor.y) + 1 - lines))
            for y in range(shift):
                self.history.top.append(self.buffer[y])
            kept = {y - shift: row for y, row in self.buffer.items() if shift <= y < shift + lines}
            self.buffer.clear()
            self.buffer.update(kept)
            self.cursor.y -= shift
            self.lines = lines
            self.set_margins()
            self.dirty = set(range(lines))
        super().resize(lines=lines, columns=columns)
        self.cursor.y = min(self.cursor.y, lines - 1)
        self.cursor.x = min(self.cursor.x, columns)

    def _enter_alternate(self):
        if self.alternate:return
        self._primary={name:getattr(self,name) for name in self.FIELDS}
        clean=pyte.HistoryScreen(self.columns,self.lines,history=0)
        for name in self.FIELDS:setattr(self,name,getattr(clean,name))
        self.mode=self._primary['mode'].copy();self.alternate=True;self.dirty=set(range(self.lines))
    def _leave_alternate(self):
        if not self.alternate:return
        columns,lines=self.columns,self.lines
        for name,value in self._primary.items():setattr(self,name,value)
        self._primary=None;self.alternate=False
        self.resize(lines=lines,columns=columns);self.dirty=set(range(self.lines))
    def set_mode(self,*modes,**kwargs):
        if kwargs.get('private'):
            if any(m in (47,1047,1049) for m in modes):self._enter_alternate()
            if 1048 in modes:self.save_cursor()
        super().set_mode(*modes,**kwargs)
    def reset_mode(self,*modes,**kwargs):
        if kwargs.get('private'):
            if any(m in (47,1047,1049) for m in modes):self._leave_alternate()
            if 1048 in modes:self.restore_cursor()
        super().reset_mode(*modes,**kwargs)
    def reset(self):
        if self.alternate:self._leave_alternate()
        super().reset()


class TerminalModel:
    def __init__(self,columns=80,lines=24,encoding='utf-8',reply=None):
        self.reply=reply;self.encoding=encoding;self.reset(columns,lines,encoding)
    def reset(self,columns=None,lines=None,encoding=None):
        columns=columns if columns is not None else self.screen.columns
        lines=lines if lines is not None else self.screen.lines
        encoding=encoding or self.encoding
        if encoding not in ENCODINGS:raise ValueError('终端编码不受支持')
        if type(columns) is not int or type(lines) is not int or not 20<=columns<=240 or not 4<=lines<=100:raise ValueError('终端网格须为 20–240 列、4–100 行')
        self.encoding=encoding;self.decoder=codecs.getincrementaldecoder(encoding)(errors='replace');self.filter=EscapeFilter(self.reply,lambda:self.screen)
        self.screen=TerminalScreen(columns,lines,self.reply);self.stream=pyte.Stream(self.screen)
    def feed(self,raw):
        if len(raw)>65536:raise ValueError('单次终端显示输入限制 64 KiB')
        for part in self.filter.feed(self.decoder.decode(raw)):self.stream.feed(part)
    def resize(self,columns,lines):
        if type(columns) is not int or type(lines) is not int or not 20<=columns<=240 or not 4<=lines<=100:raise ValueError('终端网格尺寸超限')
        self.screen.resize(columns=columns,lines=lines)
    def rows(self):return list(self.screen.history.top)+[self.screen.buffer[y] for y in range(self.screen.lines)]
    def text(self,history=True):
        rows=self.rows() if history else [self.screen.buffer[y] for y in range(self.screen.lines)]
        return '\n'.join(''.join(row[x].data for x in range(self.screen.columns)).rstrip() for row in rows).rstrip()
    @property
    def application_cursor(self):return 1<<5 in self.screen.mode
    @property
    def bracketed_paste(self):return 2004<<5 in self.screen.mode
    def paste(self,text):
        if not isinstance(text,str) or len(text)>MAX_PASTE:raise ValueError('单次粘贴限制 64 KiB')
        # Clipboard data cannot terminate bracketed paste or inject control sequences.
        text=text.replace('\r\n','\n').replace('\r','\n')
        text=''.join(c for c in text if c in '\n\t' or ord(c)>=32 and not 127<=ord(c)<=159)
        raw=text.encode(self.encoding,errors='replace')
        if len(raw)>MAX_PASTE:raise ValueError('编码后的粘贴内容超过 64 KiB')
        return b'\x1b[200~'+raw+b'\x1b[201~' if self.bracketed_paste else raw.replace(b'\n',b'\r')


def key_bytes(key,text='',control=False,alt=False,shift=False,application=False,enter='CR',backspace='DEL',encoding='utf-8'):
    if enter not in ('CR','LF','CRLF') or backspace not in ('DEL','BS') or encoding not in ENCODINGS:raise ValueError('终端按键选项非法')
    if control:
        if len(key)==1 and 'A'<=key.upper()<='Z':raw=bytes([ord(key.upper())-64])
        elif key in ('Space','@','2'):raw=b'\x00'
        elif key in ('[','3'):raw=b'\x1b'
        elif key in ('\\','4'):raw=b'\x1c'
        elif key in (']','5'):raw=b'\x1d'
        elif key in ('^','6'):raw=b'\x1e'
        elif key in ('_','-','7'):raw=b'\x1f'
        else:raw=None
        if raw is not None:return (b'\x1b' if alt else b'')+raw
    modifier=1+int(shift)+2*int(alt)+4*int(control)
    arrows={'Up':'A','Down':'B','Right':'C','Left':'D','Home':'H','End':'F'}
    if key in arrows:
        suffix=arrows[key]
        if modifier>1:return f'\x1b[1;{modifier}{suffix}'.encode('ascii')
        return ('\x1bO' if application else '\x1b[').encode()+suffix.encode()
    if key in ('Insert','Delete','PageUp','PageDown'):
        code={'Insert':2,'Delete':3,'PageUp':5,'PageDown':6}[key]
        return (f'\x1b[{code}~' if modifier==1 else f'\x1b[{code};{modifier}~').encode()
    if key in ('F1','F2','F3','F4'):
        code=chr(ord('P')+int(key[1:])-1)
        return (f'\x1bO{code}' if modifier==1 else f'\x1b[1;{modifier}{code}').encode()
    if key in ('F5','F6','F7','F8','F9','F10','F11','F12'):
        code={'F5':15,'F6':17,'F7':18,'F8':19,'F9':20,'F10':21,'F11':23,'F12':24}[key]
        return (f'\x1b[{code}~' if modifier==1 else f'\x1b[{code};{modifier}~').encode()
    raw={'Enter':{'CR':b'\r','LF':b'\n','CRLF':b'\r\n'}[enter],'Backspace':b'\x7f' if backspace=='DEL' else b'\x08','Tab':b'\x1b[Z' if shift else b'\t','Escape':b'\x1b'}.get(key)
    if raw is None:raw=text.encode(encoding,errors='replace')
    return (b'\x1b' if alt else b'')+raw


class TerminalInbox:
    """Native RX callbacks only queue bytes; all screen mutations stay in Qt."""
    def __init__(self,capacity=256*1024):
        self.capacity=capacity;self.lock=threading.Lock();self.reset()
    def reset(self,session=None):
        with self.lock:self.session=session;self.chunks=deque();self.size=0;self.error=''
    def push(self,session,raw):
        with self.lock:
            if session is not self.session or self.session is None or self.error:return
            if self.size+len(raw)>self.capacity:
                self.chunks.clear();self.size=0;self.error='终端显示缓冲已满，显示已暂停；重置终端后恢复，原始串口日志继续独立处理';return
            self.chunks.append(bytes(raw));self.size+=len(raw)
    def take(self,maximum=16384):
        with self.lock:
            out=bytearray()
            while self.chunks and len(out)<maximum:
                raw=self.chunks.popleft();n=min(len(raw),maximum-len(out));out.extend(raw[:n]);self.size-=n
                if n<len(raw):self.chunks.appendleft(raw[n:])
            return bytes(out),self.error
