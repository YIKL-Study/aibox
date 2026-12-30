"""Qt painted VT console sharing the ordinary serial connection and async writer."""
import math
import weakref
from collections import deque
from PySide6.QtCore import Qt,QRect,QRectF,QTimer,Signal,QEvent
from PySide6.QtGui import QColor,QFont,QFontDatabase,QFontMetricsF,QPainter
from PySide6.QtWidgets import (QAbstractScrollArea,QApplication,QCheckBox,QComboBox,QHBoxLayout,QLabel,QMenu,QPushButton,QSpinBox,QVBoxLayout,QWidget)
from wcwidth import wcswidth
from aibox.ui.panels import Badge, ByteTotals, Section, hint, primary
from aibox.core.terminal import TerminalModel,TerminalInbox,ENCODINGS,key_bytes

PALETTE={'black':'#10151d','red':'#cc5555','green':'#55bb66','brown':'#c4a000','blue':'#5577dd','magenta':'#bb66bb','cyan':'#55bbbb','white':'#d9e1e9','brightblack':'#777777','brightred':'#ff7777','brightgreen':'#88ee88','brightbrown':'#eeee77','brightblue':'#88aaff','brightmagenta':'#ff99ff','brightcyan':'#88eeee','brightwhite':'#ffffff'}


class TerminalWidget(QAbstractScrollArea):
    send_requested=Signal(bytes)
    reply_requested=Signal(bytes)
    grid_changed=Signal(int,int)
    error=Signal(str)
    def __init__(self,parent=None):
        from aibox.ui.gc_guard import install_gui_gc
        install_gui_gc()
        super().__init__(parent);self.model=TerminalModel(reply=self.reply_requested.emit);self.selection=None;self.preedit='';self.auto_size=True;self.enter='CR';self.backspace='DEL';self._blink=True
        self.setFocusPolicy(Qt.StrongFocus);self.setAttribute(Qt.WA_InputMethodEnabled,True);self.viewport().setFocusProxy(self);self.setMinimumSize(320,180)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff);self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn);self.verticalScrollBar().valueChanged.connect(self.viewport().update)
        self._font=QFontDatabase.systemFont(QFontDatabase.FixedFont);self.set_font_size(12)
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.blink)
        self._blink_enabled = True
        self.sync()

    def showEvent(self, event):
        super().showEvent(event)
        if self._blink_enabled:
            self._blink = True
            self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def set_font_size(self,size):
        self._font.setPointSize(size);self._font.setStyleHint(QFont.TypeWriter);self._font.setFixedPitch(True)
        metrics=QFontMetricsF(self._font);self.cell_w=max(1,math.ceil(metrics.horizontalAdvance('M')));self.cell_h=max(1,math.ceil(metrics.height()));self.ascent=metrics.ascent();self.fonts={};self.fit_grid();self.viewport().update()
    def resizeEvent(self,event):super().resizeEvent(event);self.fit_grid()
    def fit_grid(self):
        if not hasattr(self,'cell_w'):return
        if self.auto_size:
            columns=max(20,min(240,(self.viewport().width()-8)//self.cell_w));lines=max(4,min(100,(self.viewport().height()-8)//self.cell_h))
            self.set_grid(columns,lines)
    def set_grid(self,columns,lines):
        if (columns,lines)!=(self.model.screen.columns,self.model.screen.lines):
            self.model.resize(columns,lines);self.selection=None;self.sync();self.grid_changed.emit(columns,lines)
    def reset(self,encoding=None):
        self.model.reset(encoding=encoding);self.selection=None;self.preedit='';self.sync();self.viewport().update()
    def feed(self,raw):
        follow=self.verticalScrollBar().value()==self.verticalScrollBar().maximum()
        self.model.feed(raw);self.sync(follow);self.viewport().update()
    def sync(self,follow=True):
        bar=self.verticalScrollBar();position=bar.value();bar.setRange(0,len(self.model.screen.history.top));bar.setPageStep(self.model.screen.lines)
        bar.setValue(bar.maximum() if follow else min(position,bar.maximum()))
    def blink(self):self._blink=not self._blink;self.viewport().update()
    def color(self,value,default):
        if value=='default':return QColor(default)
        if value in PALETTE:return QColor(PALETTE[value])
        if len(value)==6 and all(c in '0123456789abcdefABCDEF' for c in value):return QColor('#'+value)
        return QColor(default)
    def selected(self,row,column):
        if not self.selection:return False
        start,end=sorted(self.selection)
        return start<=(row,column)<end
    def paintEvent(self,event):
        painter=QPainter(self.viewport());painter.fillRect(self.viewport().rect(),QColor('#10151d'))
        rows=self.model.rows();top=self.verticalScrollBar().value();columns=self.model.screen.columns
        visible=min(self.model.screen.lines,(self.viewport().height()-4)//self.cell_h)
        for y in range(visible):
            if top+y>=len(rows):break
            line=rows[top+y]
            for x in range(columns):
                char=line[x];text=char.data
                if not text:continue
                width=max(1,wcswidth(text));rect=QRectF(4+x*self.cell_w,4+y*self.cell_h,width*self.cell_w,self.cell_h)
                fg=self.color(char.fg,'#d9e1e9');bg=self.color(char.bg,'#10151d')
                if char.reverse:fg,bg=bg,fg
                if self.selected(top+y,x):fg=QColor('#ffffff');bg=QColor('#315a85')
                if bg!=QColor('#10151d'):painter.fillRect(rect,bg)
                if text!=' ' or char.underscore or char.strikethrough:
                    key=(char.bold,char.italics,char.underscore,char.strikethrough)
                    if key not in self.fonts:
                        font=QFont(self._font);font.setBold(char.bold);font.setItalic(char.italics);font.setUnderline(char.underscore);font.setStrikeOut(char.strikethrough);self.fonts[key]=font
                    painter.setFont(self.fonts[key]);painter.setPen(fg);painter.save();painter.setClipRect(rect);painter.drawText(rect.left(),rect.top()+self.ascent,text);painter.restore()
        cursor=self.model.screen.cursor;cy=len(self.model.screen.history.top)+cursor.y-top
        if not cursor.hidden and 0<=cy<visible and (self._blink or not self.hasFocus()):
            rect=QRectF(4+min(cursor.x,columns-1)*self.cell_w,4+cy*self.cell_h,self.cell_w,self.cell_h)
            painter.setPen(QColor('#d9e1e9'));painter.drawRect(rect.adjusted(0,0,-1,-1))
            if self.preedit:painter.setFont(self._font);painter.drawText(rect.left(),rect.top()+self.ascent,self.preedit)
    def cell(self,pos):
        rows=self.model.rows();row=max(0,min(len(rows)-1,self.verticalScrollBar().value()+int((pos.y()-4)//self.cell_h)));column=max(0,min(self.model.screen.columns,int((pos.x()-4)//self.cell_w)))
        return row,column
    def mousePressEvent(self,event):
        if event.button()==Qt.LeftButton:
            self.setFocus();cell=self.cell(event.position());self.selection=(cell,cell);self.viewport().update();event.accept()
        else:super().mousePressEvent(event)
    def mouseMoveEvent(self,event):
        if event.buttons()&Qt.LeftButton and self.selection:self.selection=(self.selection[0],self.cell(event.position()));self.viewport().update()
        else:super().mouseMoveEvent(event)
    def selected_text(self):
        if not self.selection:return ''
        start,end=sorted(self.selection);rows=self.model.rows();result=[]
        for y in range(start[0],min(end[0]+1,len(rows))):
            low=start[1] if y==start[0] else 0;high=end[1] if y==end[0] else self.model.screen.columns
            result.append(''.join(rows[y][x].data for x in range(low,high)).rstrip())
        return '\n'.join(result)
    def copy(self):
        text=self.selected_text()
        if text:QApplication.clipboard().setText(text)
    def paste(self):
        try:
            raw=self.model.paste(QApplication.clipboard().text())
            if raw:self.send_requested.emit(raw)
        except ValueError as exc:self.error.emit(str(exc))
    def contextMenuEvent(self,event):
        menu=QMenu(self);copy=menu.addAction('复制选区（Ctrl+Shift+C）');copy.setEnabled(bool(self.selected_text()));copy.triggered.connect(self.copy)
        menu.addAction('粘贴到开发板（Ctrl+Shift+V）',self.paste);menu.exec(event.globalPos())
    def keyPressEvent(self,event):
        modifiers=event.modifiers();control=bool(modifiers&Qt.ControlModifier);shift=bool(modifiers&Qt.ShiftModifier);alt=bool(modifiers&Qt.AltModifier);key=event.key()
        if control and shift and key==Qt.Key_C or control and key==Qt.Key_Insert:self.copy();event.accept();return
        if control and shift and key==Qt.Key_V or shift and key==Qt.Key_Insert:self.paste();event.accept();return
        if (modifiers&Qt.GroupSwitchModifier or control and alt) and event.text() and event.text().isprintable():
            self.send_requested.emit(event.text().encode(self.model.encoding,errors='replace'));event.accept();return
        if shift and key in (Qt.Key_PageUp,Qt.Key_PageDown):
            bar=self.verticalScrollBar();bar.setValue(bar.value()+(-1 if key==Qt.Key_PageUp else 1)*max(1,self.model.screen.lines//2));event.accept();return
        names={Qt.Key_Return:'Enter',Qt.Key_Enter:'Enter',Qt.Key_Backspace:'Backspace',Qt.Key_Tab:'Tab',Qt.Key_Backtab:'Tab',Qt.Key_Escape:'Escape',Qt.Key_Up:'Up',Qt.Key_Down:'Down',Qt.Key_Left:'Left',Qt.Key_Right:'Right',Qt.Key_Home:'Home',Qt.Key_End:'End',Qt.Key_Insert:'Insert',Qt.Key_Delete:'Delete',Qt.Key_PageUp:'PageUp',Qt.Key_PageDown:'PageDown',Qt.Key_Space:'Space'}
        for n in range(1,13):names[getattr(Qt,'Key_F'+str(n))]='F'+str(n)
        name=names.get(key,chr(key) if 32<=key<=126 else '')
        try:raw=key_bytes(name,event.text(),control,alt,shift,self.model.application_cursor,self.enter,self.backspace,self.model.encoding)
        except ValueError as exc:self.error.emit(str(exc));return
        if raw:
            self.selection=None;self.verticalScrollBar().setValue(self.verticalScrollBar().maximum());self.send_requested.emit(raw)
        event.accept()  # Tab/Space must go to the board instead of moving Qt focus.
    def focusNextPrevChild(self,next):return False
    def event(self,event):
        if event.type()==QEvent.ShortcutOverride:
            event.accept();return True
        return super().event(event)
    def inputMethodEvent(self,event):
        self.preedit=event.preeditString()
        if event.commitString():
            self.selection=None;self.verticalScrollBar().setValue(self.verticalScrollBar().maximum());self.send_requested.emit(event.commitString().encode(self.model.encoding,errors='replace'))
        self.viewport().update();event.accept()
    def inputMethodQuery(self,query):
        if query==Qt.ImEnabled:return True
        if query==Qt.ImCursorRectangle:
            c=self.model.screen.cursor;return QRect(4+c.x*self.cell_w,4+c.y*self.cell_h,self.cell_w,self.cell_h)
        if query==Qt.ImSurroundingText:return ''
        if query in (Qt.ImCursorPosition,Qt.ImAnchorPosition):return 0
        return super().inputMethodQuery(query)
    def shutdown(self):
        self._blink_enabled = False
        self.timer.stop()


class SerialTerminalPage(QWidget):
    def __init__(self,owner):
        super().__init__();self.owner=weakref.proxy(owner);self.inbox=TerminalInbox();self._closed=False;self._session=None;self.outgoing=deque();self.outgoing_bytes=0;self._sending=False
        layout = QVBoxLayout(self)
        self.totals = ByteTotals()
        self.dimensions = Badge('', 'violet')
        self.state = Badge('未连接')
        panel = Section('串口终端', 'terminal', 'rx', self.totals, self.dimensions, self.state)
        panel.setToolTip('与串口页共用连接和累计字节数。按键原样发送，不附加普通发送页的行尾或校验。')
        layout.addWidget(panel, 1)
        layout = panel.body
        row=QHBoxLayout();self.parameters=[]
        for name,title,main in [('port','串口',owner.port_box),('baud','波特率',owner.baud_box),('databits','数据位',owner.databits_box),('stopbits','停止位',owner.stopbits_box),('parity','校验',owner.parity_box)]:
            combo=QComboBox();combo.addItems([main.itemText(i) for i in range(main.count())]);combo.setEditable(main.isEditable());combo.setCurrentText(main.currentText());setattr(self,name,combo)
            main.currentTextChanged.connect(combo.setCurrentText);combo.currentTextChanged.connect(main.setCurrentText);self.parameters.append(combo);row.addWidget(QLabel(title));row.addWidget(combo)
        refresh=QPushButton('刷新');refresh.clicked.connect(self.refresh_ports);row.addWidget(refresh);self.connect_button=primary(QPushButton('连接'), 'link');self.connect_button.clicked.connect(self.toggle_connection);row.addWidget(self.connect_button);layout.addLayout(row)
        row=QHBoxLayout();self.encoding=QComboBox();self.encoding.addItems(ENCODINGS);row.addWidget(QLabel('编码'));row.addWidget(self.encoding)
        self.enter=QComboBox();self.enter.addItems(['CR','LF','CRLF']);row.addWidget(QLabel('Enter'));row.addWidget(self.enter)
        self.backspace=QComboBox();self.backspace.addItems(['DEL','BS']);row.addWidget(QLabel('退格'));row.addWidget(self.backspace)
        self.font_size=QSpinBox();self.font_size.setRange(8,28);self.font_size.setValue(12);row.addWidget(QLabel('字号'));row.addWidget(self.font_size)
        self.local_echo=QCheckBox('本地回显');row.addWidget(self.local_echo);self.auto_size=QCheckBox('网格随窗口');self.auto_size.setChecked(True);row.addWidget(self.auto_size);layout.addLayout(row)
        self.terminal=TerminalWidget();layout.addWidget(self.terminal,1)
        row=QHBoxLayout()
        for title,action in [('复制选区',self.terminal.copy),('粘贴到开发板',self.terminal.paste),('复制板端尺寸命令',self.copy_size_command),('重置终端显示',self.reset_display)]:
            button=QPushButton(title);button.clicked.connect(action);row.addWidget(button)
        layout.addLayout(row)
        self.status = hint('与串口页共用连接和收发统计。终端支持 ANSI / VT，按键原样发送，键盘输入不会单独写入 TX 内容日志。')
        layout.addWidget(self.status)
        self._control_state = None
        self.terminal.send_requested.connect(self.send);self.terminal.reply_requested.connect(lambda raw:self.send(raw,reply=True));self.terminal.error.connect(self.status.setText);self.terminal.grid_changed.connect(self.grid_changed)
        self.encoding.currentTextChanged.connect(self.change_encoding);self.font_size.valueChanged.connect(self.terminal.set_font_size)
        self.enter.currentTextChanged.connect(lambda value:setattr(self.terminal,'enter',value));self.backspace.currentTextChanged.connect(lambda value:setattr(self.terminal,'backspace',value))
        self.auto_size.toggled.connect(self.change_auto_size)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.grid_changed(self.terminal.model.screen.columns, self.terminal.model.screen.lines)

    def _schedule(self):
        # Connected terminals must still consume bytes when another tool is shown.
        if self._closed or (self._session is None and not self.isVisible()):
            self.timer.stop()
            return
        interval = 20 if self._session is not None else 200
        if not self.timer.isActive() or self.timer.interval() != interval:
            self.timer.start(interval)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._closed:
            self.controls()
            self._schedule()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._schedule()

    def refresh_ports(self):
        self.owner.handle_refresh_ports();current=self.owner.port_box.currentText();self.port.blockSignals(True);self.port.clear();self.port.addItems([self.owner.port_box.itemText(i) for i in range(self.owner.port_box.count())]);self.port.setCurrentText(current);self.port.blockSignals(False)
    def toggle_connection(self):
        self.owner.handle_open()
        if self.owner._sender is None:self.status.setText(self.owner.statusBar().currentMessage())
        else:self.terminal.setFocus()
        self.controls()
    def controls(self):
        connected=self.owner._sender is not None;closing=self.owner._serial_closing is not None;locked=self.owner._automation_active() or self.owner._flash_busy or self.owner.modbus_page.owns_serial or self.owner.esp_page.active
        if self.isVisible():
            self.totals.update_counts(self.owner._rx_bytes, self.owner._tx_bytes)
        recovery = self.owner.reconnect
        state = (connected, closing, locked, recovery.active, recovery.locked)
        if self._control_state == state:
            return
        self._control_state = state
        if recovery.active:
            self.state.show_value('等待释放' if recovery.locked else '等待重连', 'warn')
            self.connect_button.setText('取消重连')
            self.connect_button.setEnabled(not recovery.locked)
            for editor in self.parameters:
                editor.setEnabled(False)
            return
        if closing:
            self.state.show_value('关闭中', 'warn')
        elif locked:
            self.state.show_value('设备占用', 'warn')
        else:
            self.state.show_value('已连接' if connected else '未连接', 'ok' if connected else 'muted')
        self.connect_button.setText('断开' if connected else '关闭中…' if closing else '连接');self.connect_button.setEnabled(not closing and not locked)
        for editor in self.parameters:editor.setEnabled(not connected and not closing and not locked)
    def session_started(self,sender,channel):
        self.outgoing.clear();self.outgoing_bytes=0;self._sending=False
        self._session=sender;self.inbox.reset(sender);self._schedule();self.terminal.reset();self.status.setText('已连接 '+channel.rsplit('/',1)[0]+'；Ctrl+C 发送中断，Ctrl+Shift+C/V 复制/粘贴。')
    def session_stopped(self):
        self._session=None;self.inbox.reset()
        self._schedule()
        self.outgoing.clear();self.outgoing_bytes=0;self._sending=False
        if not self._closed:self.status.setText('串口已断开，终端屏幕保留。')
    def accept(self,sender,raw):self.inbox.push(sender,raw)
    def tick(self):
        if self._closed:return
        self.controls();raw,error=self.inbox.take()
        if error:self.status.setText(error)
        if raw:
            try:self.terminal.feed(raw)
            except Exception as exc:self.inbox.reset();self.status.setText('终端解析失败，显示暂停：'+str(exc))
        self.pump()
    def send(self,raw,reply=False):
        if not raw:return
        owner=self.owner;sender=owner._sender
        # Passive rendering must never turn arbitrary binary RX into device writes.
        if reply and owner.toolbox.current_tool!='terminal':return
        if sender is None or owner._serial_closing is not None:self.status.setText('串口未连接');return
        if owner._modbus_blocks_serial() or owner._flash_busy:self.status.setText('设备正被烧录/任务占用，未发送');return
        if owner._timer_active or owner._fwd is not None or owner._rx_capture is not None:self.status.setText('请先停止定时发送/透传或等待 AI 命令请求完成，避免混入终端按键');return
        if self.outgoing_bytes+len(raw)>128*1024:self.status.setText('终端待发送缓冲已满，本次输入未发送');return
        self.outgoing.append((bytes(raw),not reply));self.outgoing_bytes+=len(raw);self.pump()
    def pump(self):
        if self._closed or self._sending or not self.outgoing:return
        owner=self.owner;sender=owner._sender
        if sender is None or sender is not self._session or owner._automation_active() or owner._flash_busy or owner._timer_active or owner._fwd is not None or owner._rx_capture is not None:
            self.outgoing.clear();self.outgoing_bytes=0;self.status.setText('连接或占用状态变化，尚未发送的终端输入已清空');return
        if owner._tx_pending:return
        raw,echo=self.outgoing.popleft();chunk=raw[:1024]
        if len(raw)>len(chunk):self.outgoing.appendleft((raw[len(chunk):],echo))
        self.outgoing_bytes-=len(chunk);self._sending=True
        future=owner._submit_tx(lambda:sender.send_bytes(chunk,log=False),dict(source='terminal',data=chunk,log=f'[TERMINAL] {len(chunk)} bytes',echo=echo))
        if future is None:
            self._sending=False;self.outgoing.clear();self.outgoing_bytes=0;self.status.setText(owner.statusBar().currentMessage())
    def sent(self,raw,echo=True):
        self._sending=False
        if raw and echo and self.local_echo.isChecked():self.terminal.feed(raw)
        QTimer.singleShot(0,self.pump)
    def reset_display(self):
        self.inbox.reset(self._session);self.terminal.reset();self.status.setText('已重置本地显示；未向开发板发送清屏或复位命令。')
    def copy_size_command(self):
        screen=self.terminal.model.screen;QApplication.clipboard().setText(f'stty rows {screen.lines} cols {screen.columns}; export TERM=xterm-256color')
        self.status.setText('尺寸命令已复制，请在板端 Shell 中自行粘贴执行；串口无法自动通知远端窗口尺寸。')
    def grid_changed(self,columns,lines):self.dimensions.setText(f'{columns} × {lines}')
    def change_encoding(self,value):self.inbox.reset(self._session);self.terminal.reset(encoding=value)
    def change_auto_size(self,value):self.terminal.auto_size=value;self.terminal.fit_grid()
    def settings(self):return dict(encoding=self.encoding.currentText(),enter=self.enter.currentText(),backspace=self.backspace.currentText(),font_size=self.font_size.value(),local_echo=self.local_echo.isChecked(),auto_size=self.auto_size.isChecked())
    def restore_settings(self,value):
        self.encoding.setCurrentText(value.get('encoding','utf-8'));self.enter.setCurrentText(value.get('enter','CR'));self.backspace.setCurrentText(value.get('backspace','DEL'));self.font_size.setValue(value.get('font_size',12));self.local_echo.setChecked(value.get('local_echo',False));self.auto_size.setChecked(value.get('auto_size',True));self.reset_display()
    def shutdown(self):self._closed=True;self.timer.stop();self.inbox.reset();self.outgoing.clear();self.outgoing_bytes=0;self.terminal.shutdown()
