import json
import os
import select
import subprocess
import sys
import threading
import time
from pathlib import Path
import pytest
from aibox.core.terminal import TerminalModel,TerminalInbox,key_bytes,MAX_PASTE


def test_vt_color_cursor_erase_carriage_return_unicode_and_split_sequences():
    model=TerminalModel(40,6)
    for raw in [b'loading 1%',b'\rloading 100%\x1b[K\r\n',b'\x1b[3',b'1mRED\x1b[0m ', '开'.encode()[:2],'开'.encode()[2:]]:model.feed(raw)
    assert model.screen.display[0].strip()=='loading 100%'
    assert model.screen.display[1].startswith('RED 开')
    assert model.screen.buffer[1][0].fg=='red' and model.screen.buffer[1][4].data=='开' and model.screen.buffer[1][5].data==''
    model.feed(b'\x1b[2;1HX\x1b[2K');assert not model.screen.display[1].strip()
    model.feed(b'\x1b[2J\x1b[Hhome');assert model.text(False)=='home'


def test_alternate_screen_restores_primary_scrollback_and_resizes():
    model=TerminalModel(40,6);model.feed(b'login prompt\r\n')
    for i in range(20):model.feed(f'line{i}\r\n'.encode())
    before=model.text();count=len(model.screen.history.top)
    model.feed(b'\x1b[?1049h\x1b[H\x1b[32mFULLSCREEN')
    for _ in range(20):model.feed(b'\r\n')
    assert model.screen.alternate and not model.screen.history.top
    model.feed(b'\x1b[?1049l');assert model.text()==before and len(model.screen.history.top)==count
    model.feed(b'\x1b[?1049hother');model.resize(50,8);model.feed(b'\x1b[?1049l')
    assert model.screen.columns==50 and model.screen.lines==8 and not model.screen.alternate
    assert 'line19' in model.text()


def test_remote_control_replies_modes_and_osc_side_effects_are_bounded():
    replies=[];model=TerminalModel(reply=replies.append);model.feed(b'abc\x1b[6n\x1b[5n\x1b[c')
    assert replies[:2]==[b'\x1b[1;4R',b'\x1b[0n']
    model.feed(b'\x1b[?1h\x1b[?2004h');assert model.application_cursor and model.bracketed_paste
    for _ in range(50):model.feed(b'\x1b]52;c;'+b'A'*4096)
    assert len(model.filter.buffer)<130
    model.feed(b'\x07safe\x1bPignored\x1b\\done')
    assert model.text(False).startswith('abcsafedone')
    model.feed(b'\x1b['+b'1'*200+b'Jsuffix');assert 'suffix' in model.text(False)
    model.feed(b'\x1b[?1l\x1b[?2004l');assert not model.application_cursor and not model.bracketed_paste


@pytest.mark.parametrize('key,kwargs,expected',[
    ('Up',{},b'\x1b[A'),('Up',{'application':True},b'\x1bOA'),('Left',{'control':True},b'\x1b[1;5D'),
    ('C',{'control':True},b'\x03'),('D',{'control':True},b'\x04'),('L',{'control':True},b'\x0c'),
    ('Space',{'control':True},b'\0'),('Tab',{},b'\t'),('Tab',{'shift':True},b'\x1b[Z'),
    ('Enter',{},b'\r'),('Enter',{'enter':'CRLF'},b'\r\n'),('Backspace',{},b'\x7f'),('Backspace',{'backspace':'BS'},b'\x08'),
    ('Delete',{},b'\x1b[3~'),('F1',{},b'\x1bOP'),('F12',{},b'\x1b[24~'),('x',{'text':'x','alt':True},b'\x1bx')
])
def test_keyboard_wire_sequences(key,kwargs,expected):assert key_bytes(key,**kwargs)==expected


def test_bracketed_paste_newlines_controls_encoding_and_limits():
    model=TerminalModel();assert model.paste('one\r\ntwo\n')==b'one\rtwo\r'
    model.feed(b'\x1b[?2004h')
    assert model.paste('你好\n\x1b[201~')==b'\x1b[200~'+'你好\n[201~'.encode()+b'\x1b[201~'
    with pytest.raises(ValueError):model.paste('a'*(MAX_PASTE+1))
    model.reset(encoding='gb18030');model.feed('中文'.encode('gb18030'));assert model.text()=='中文'
    for _ in range(1200):model.feed(b'line\r\n')
    assert len(model.screen.history.top)<=1000


def test_inbox_session_fence_split_take_overflow_and_reset():
    inbox=TerminalInbox(10);first=object();second=object();inbox.reset(first)
    inbox.push(first,b'abcdef');assert inbox.take(3)==(b'abc','');inbox.reset(second);inbox.push(first,b'OLD');inbox.push(second,b'new');assert inbox.take()==(b'new','')
    inbox.push(second,b'x'*11);assert inbox.error and inbox.take()[0]==b''
    inbox.push(second,b'ignored');assert inbox.size==0
    inbox.reset(second);inbox.push(second,b'OK');assert inbox.take()==(b'OK','')


def test_widget_tab_ctrl_keys_clipboard_selection_and_ime(qtbot):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QInputMethodEvent,QKeyEvent
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication
    from aibox.ui.serial_terminal import TerminalWidget
    widget=TerminalWidget();qtbot.addWidget(widget);widget.resize(800,400);widget.show();widget.activateWindow();widget.setFocus();qtbot.waitUntil(widget.hasFocus);output=[];widget.send_requested.connect(output.append)
    qtbot.keyClick(widget,Qt.Key_Tab);qtbot.keyClick(widget,Qt.Key_C,Qt.ControlModifier);qtbot.keyClick(widget,Qt.Key_Up)
    assert output==[b'\t',b'\x03',b'\x1b[A']
    widget.feed(b'copy this');widget.selection=((0,0),(0,4));qtbot.keyClick(widget,Qt.Key_C,Qt.ControlModifier|Qt.ShiftModifier)
    assert QApplication.clipboard().text()=='copy' and output[-1]==b'\x1b[A'
    QApplication.clipboard().setText('echo hi\n');qtbot.keyClick(widget,Qt.Key_V,Qt.ControlModifier|Qt.ShiftModifier);assert output[-1]==b'echo hi\r'
    event=QInputMethodEvent();event.setCommitString('中文');QApplication.sendEvent(widget,event);assert output[-1]=='中文'.encode()
    QApplication.sendEvent(widget,QKeyEvent(QEvent.KeyPress,Qt.Key_Q,Qt.ControlModifier|Qt.AltModifier,'@'));assert output[-1]==b'@'
    assert widget.hasFocus();widget.shutdown()


def test_terminal_shares_port_raw_byte_writes_no_crlf_checksum_history_or_password_log(qtbot,tmp_path):
    from PySide6.QtCore import Qt
    from aibox.core.log_writer import LogWriter
    from aibox.ui.main_window import MainWindow
    from tests.test_main_window import FastFakeSerial
    port=FastFakeSerial();opened=[];writer=LogWriter(tmp_path)
    def open_port(*args,**kwargs):opened.append(args);return port
    win=MainWindow(open_port_fn=open_port,writer=writer);qtbot.addWidget(win);win.show();win.toolbox.open_tool('terminal');page=win.terminal_page
    page.toggle_connection();assert len(opened)==1 and win._reader is not None
    win.crlf_box.setCurrentText('\\r\\n');win.checksum_box.setCurrentText('累加和8')
    for key,modifiers in [(Qt.Key_Tab,Qt.NoModifier),(Qt.Key_Up,Qt.NoModifier),(Qt.Key_C,Qt.ControlModifier),(Qt.Key_Return,Qt.NoModifier)]:qtbot.keyClick(page.terminal,key,modifiers)
    page.send(b'secret-password')
    qtbot.waitUntil(lambda:win._tx_pending==0 and not page._sending and not page.outgoing)
    assert b''.join(port.written)==b'\t\x1b[A\x03\rsecret-password'
    assert not win._history and not win._tx_entries
    sender=win._sender;win._on_serial_data(sender,'test',b'\x1b[32mBOARD$\x1b[0m ')
    qtbot.waitUntil(lambda:'BOARD$' in page.terminal.model.text())
    assert page.terminal.model.screen.buffer[0][0].fg=='green'
    # Viewing the same connection on the raw page must not re-open the port.
    win.toolbox.open_tool('serial');win.toolbox.open_tool('terminal');assert len(opened)==1
    page.toggle_connection();qtbot.waitUntil(lambda:win._serial_closing is None)
    writer.close();body=''.join(p.read_text(encoding='utf-8') for p in tmp_path.glob('serial_*.log'))
    assert 'secret-password' not in body and '73 65 63 72 65 74' not in body
    win.close()


def test_terminal_settings_project_profiles_restore_without_connect(qtbot,tmp_path):
    from aibox.core.workspace import Project,MemoryStore,validate_settings
    from aibox.core.device_profiles import DeviceProfiles
    from aibox.ui.main_window import MainWindow
    settings={'terminal':{'encoding':'gb18030','enter':'LF','backspace':'BS','font_size':14,'local_echo':True,'auto_size':False}}
    project=Project.create(tmp_path/'board.json','board',settings)
    profiles=DeviceProfiles(project);profiles.save('console',settings,profile_id='console')
    assert profiles.get('console')['settings']['terminal']==settings['terminal']
    win=MainWindow(cfg=MemoryStore());qtbot.addWidget(win);assert win.open_project(project.path)
    page=win.terminal_page;assert page.settings()==settings['terminal'] and win._sender is None
    page.terminal.feed(b'old board data');assert win._close_project_action();assert not page.terminal.model.text() and win._sender is None
    for invalid in ({'encoding':'invalid'},{'font_size':True},{'local_echo':'yes'}):
        with pytest.raises(ValueError):validate_settings({'terminal':invalid})
    win.close()


@pytest.mark.skipif(os.name=='nt',reason='POSIX PTY required')
def test_real_bash_readline_completion_history_ctrl_c_and_fullscreen(qtbot,tmp_path):
    import pty,fcntl,termios,struct
    from aibox.ui.main_window import MainWindow
    master,slave=pty.openpty();fcntl.ioctl(master,termios.TIOCSWINSZ,struct.pack('HHHH',24,80,0,0))
    script="import os,fcntl,termios; os.setsid(); fcntl.ioctl(0,termios.TIOCSCTTY,0); os.execv('/bin/bash',['bash','--noprofile','--norc','-i'])"
    process=subprocess.Popen([sys.executable,'-c',script],stdin=slave,stdout=slave,stderr=slave,env={**os.environ,'TERM':'xterm-256color','PS1':'BOARD$ ','HISTFILE':'/dev/null','LC_ALL':'C.UTF-8'},close_fds=True)
    os.close(slave)
    class FDPort:
        is_open=True
        def read(self,size):
            if not self.is_open:return b''
            ready,_,_=select.select([master],[],[],.02)
            return os.read(master,size) if ready else b''
        def write(self,raw):return os.write(master,raw)
        def close(self):self.is_open=False
    win=MainWindow(open_port_fn=lambda *a,**k:FDPort());qtbot.addWidget(win);page=win.terminal_page
    win.toolbox.open_tool('terminal')
    page.terminal.auto_size=False;page.terminal.set_grid(80,24)
    try:
        page.toggle_connection();qtbot.waitUntil(lambda:'BOARD$' in page.terminal.model.text(),timeout=10000)
        page.send(b'printf "RESULT_OK\\n"\r');qtbot.waitUntil(lambda:page.terminal.model.text().count('RESULT_OK')>=2,timeout=5000)
        page.send(b'\x1b[A\r');qtbot.waitUntil(lambda:page.terminal.model.text().count('RESULT_OK')>=4,timeout=5000)
        # Bash Readline completion, executed on the board, receives the real Tab byte.
        page.send(b'printf\t');qtbot.waitUntil(lambda:'printf ' in page.terminal.model.screen.display[page.terminal.model.screen.cursor.y],timeout=5000)
        page.send(b'\x03');qtbot.waitUntil(lambda:page.terminal.model.screen.display[page.terminal.model.screen.cursor.y].startswith('BOARD$'),timeout=5000)
        page.send(b'sleep 10\r');qtbot.wait(150);page.send(b'\x03');qtbot.waitUntil(lambda:page.terminal.model.screen.display[page.terminal.model.screen.cursor.y].startswith('BOARD$'),timeout=5000)
        page.send(b"printf '\\033[?1049h\\033[H\\033[31mFULLSCREEN'; sleep .5; printf '\\033[?1049l'\r")
        qtbot.waitUntil(lambda:page.terminal.model.screen.alternate,timeout=5000)
        qtbot.waitUntil(lambda:not page.terminal.model.screen.alternate,timeout=5000)
        assert 'RESULT_OK' in page.terminal.model.text()
        import shutil,shlex
        editor=shutil.which('vi')
        if os.environ.get('CI'):assert editor, 'Linux CI installs vim-tiny for real editor coverage'
        if editor:
            path=tmp_path/'serial-edit.txt'
            command=f'{shlex.quote(editor)} -u NONE -i NONE -n -N {shlex.quote(str(path))}\r'
            page.send(command.encode())
            qtbot.waitUntil(lambda:page.terminal.model.screen.alternate,timeout=10000)
            qtbot.waitUntil(lambda:'serial-edit.txt' in page.terminal.model.text(False),timeout=10000)
            page.send(b'ihello from serial terminal\x1b:wq\r')
            try:qtbot.waitUntil(lambda:not page.terminal.model.screen.alternate,timeout=10000)
            except Exception:raise AssertionError(page.status.text()+'\n'+win.statusBar().currentMessage()+'\n'+page.terminal.model.text(False)) from None
            assert path.read_text(encoding='utf-8')=='hello from serial terminal\n'
        monitor=shutil.which('top')
        if monitor:
            page.send(b'top -d 1\r')
            qtbot.waitUntil(lambda:any('Tasks:' in line for line in page.terminal.model.screen.display),timeout=10000)
            page.send(b'q')
            qtbot.waitUntil(lambda:page.terminal.model.screen.display[page.terminal.model.screen.cursor.y].startswith('BOARD$'),timeout=5000)
    finally:
        win.handle_close();process.terminate()
        try:process.wait(timeout=3)
        except subprocess.TimeoutExpired:process.kill();process.wait(timeout=3)
        os.close(master);win.close()


def test_terminal_stalled_bluetooth_writer_stays_responsive_and_never_retries(qtbot,tmp_path):
    from PySide6.QtCore import QTimer
    from aibox.core.log_writer import LogWriter
    from aibox.ui.main_window import MainWindow
    from tests.test_serial_write_freeze import StalledBluetooth
    port=StalledBluetooth();writer=LogWriter(tmp_path);win=MainWindow(open_port_fn=lambda *a,**k:port,writer=writer);qtbot.addWidget(win);win.handle_open();page=win.terminal_page
    ticks=[];timer=QTimer();timer.setInterval(10);timer.timeout.connect(lambda:ticks.append(1));timer.start()
    try:
        start=time.monotonic();page.send(b'X');assert time.monotonic()-start<.2
        qtbot.waitUntil(port.entered.is_set);qtbot.waitUntil(lambda:len(ticks)>=5,timeout=1500)
        page.send(b'Y');qtbot.waitUntil(lambda:win._sender is None,timeout=4500)
        qtbot.waitUntil(lambda:win._serial_closing is None)
        assert port.written==[b'X'] and '超时' in page.status.text() and win._tx_bytes==0
        from tests.test_main_window import FastFakeSerial
        new_port=FastFakeSerial();win._open_port_fn=lambda *a,**k:new_port;win.handle_open();page.send(b'NEW')
        qtbot.waitUntil(lambda:not page.outgoing and not page._sending and win._tx_pending==0)
        assert new_port.written==[b'NEW'] and port.written==[b'X']
    finally:port.release.set();timer.stop();win.shutdown();writer.close();win.close()


def test_terminal_query_order_and_editor_extensions_do_not_corrupt_screen():
    responses=[];model=TerminalModel(reply=responses.append)
    model.feed(b'abc\x1b[6n\x1b[>c\x1b[?6n\x1b[?4m\x1b]11;?\x07\x1b[18tOK')
    assert responses==[b'\x1b[1;4R',b'\x1b[>0;0;0c',b'\x1b[?1;4R',b'\x1b[>4;0m',b'\x1b]11;rgb:1010/1515/1d1d\x1b\\',b'\x1b[8;24;80t']
    assert model.text()=='abcOK'


def test_large_terminal_paste_is_paced_into_bounded_fifo_frames(qtbot):
    from aibox.ui.main_window import MainWindow
    from tests.test_main_window import FastFakeSerial
    class SlowPort(FastFakeSerial):
        def write(self,raw):time.sleep(.001);return super().write(raw)
    port=SlowPort();win=MainWindow(open_port_fn=lambda *a,**k:port);qtbot.addWidget(win);win.handle_open();page=win.terminal_page
    try:
        raw=b'abcdef'*10000;page.send(raw);page.send(b'END')
        qtbot.waitUntil(lambda:not page.outgoing and not page._sending and win._tx_pending==0,timeout=10000)
        assert b''.join(port.written)==raw+b'END' and max(map(len,port.written))<=1024
        assert win._tx_bytes==len(raw)+3 and not win._history
    finally:win.close()


def test_local_echo_does_not_echo_terminal_query_replies(qtbot):
    from aibox.ui.main_window import MainWindow
    from tests.test_main_window import FastFakeSerial
    port=FastFakeSerial();win=MainWindow(open_port_fn=lambda *a,**k:port);qtbot.addWidget(win);win.toolbox.open_tool('terminal');win.handle_open();page=win.terminal_page;page.local_echo.setChecked(True)
    try:
        page.terminal.feed(b'A\x1b[6n')
        qtbot.waitUntil(lambda:not page.outgoing and not page._sending and win._tx_pending==0)
        assert port.written==[b'\x1b[1;2R'] and page.terminal.model.text()=='A'
        page.send(b'X');qtbot.waitUntil(lambda:page.terminal.model.text()=='AX')
        assert b''.join(port.written)==b'\x1b[1;2RX'
    finally:win.close()


def test_passive_terminal_never_responds_to_queries_in_ordinary_serial_rx(qtbot):
    from aibox.ui.main_window import MainWindow
    from tests.test_main_window import FastFakeSerial
    port=FastFakeSerial();win=MainWindow(open_port_fn=lambda *a,**k:port);qtbot.addWidget(win);win.toolbox.open_tool('serial');win.handle_open();page=win.terminal_page
    query=b'\x1b[6n\x1b[c\x1b[>c\x1b]11;?\x07'
    try:
        win._on_serial_data(win._sender,'serial',query)
        qtbot.waitUntil(lambda:page.inbox.size==0)
        assert not port.written and not page.outgoing and win._tx_bytes==0
        win.toolbox.open_tool('terminal');win._on_serial_data(win._sender,'serial',query)
        qtbot.waitUntil(lambda:len(port.written)>=4 and not page.outgoing and not page._sending)
        assert port.written[0]==b'\x1b[1;1R'
    finally:win.close()


def test_shrink_unused_rows_preserves_cursor_and_initial_banner():
    model = TerminalModel(80, 24)
    model.feed(b'\x1b[32mBOOT\x1b[0m\r\nboard> ')
    assert model.text(False) == 'BOOT\nboard>'
    model.resize(40, 6)
    assert model.text(False) == 'BOOT\nboard>'
    assert model.screen.buffer[0][0].fg == 'green'
    assert not model.screen.history.top
    assert (model.screen.cursor.x, model.screen.cursor.y) == (7, 1)
    model.feed(b'info')
    assert model.text() == 'BOOT\nboard> info'


def test_shrink_overflow_goes_to_scrollback_and_alternate_does_not_mix():
    model = TerminalModel(60, 8)
    model.feed(b'0\r\n1\r\n2\r\n3\r\n4\r\n5')
    model.resize(60, 5)
    assert model.text() == '0\n1\n2\n3\n4\n5'
    assert model.text(False) == '1\n2\n3\n4\n5'
    assert model.screen.cursor.y == 4
    model.feed(b'\x1b[?1049hSECRET')
    model.resize(60, 4)
    model.feed(b'\x1b[?1049l')
    assert model.text() == '0\n1\n2\n3\n4\n5'
    assert model.text(False) == '2\n3\n4\n5'
    assert model.screen.cursor.y == 3
    model.resize(60, 10)
    model.feed(b'!')
    assert model.text() == '0\n1\n2\n3\n4\n5!'
