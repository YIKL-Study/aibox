import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from aibox.core.gdb_bridge import GdbSession
from aibox.core.process_tools import process_options
from tests.test_stm32_tools import arm_elf, native_project


@pytest.fixture
def fake_mi(tmp_path, monkeypatch):
    import aibox.core.gdb_bridge as bridge
    monkeypatch.setenv('APPDATA', str(tmp_path / 'runtime'))
    script = tmp_path / 'fake_mi.py'
    script.write_text(r'''
import json,re,sys
values={'counter':'7','state.speed':'15','buf[2]':'3','locked':'17','const_counter':'9','gone':'<optimized out>'}
types={'byte':'volatile uint8_t','signed_byte':'signed char','speed':'uint16_t','flag':'_Bool',
       'gain':'float','untyped':'mystery_t','address':'int *','bits':'unsigned int','wide':'unsigned long'}
values.update({name:'0' for name in types})
objects={}
sequence=0
for line in sys.stdin:
    match=re.match(r'(\d+)(.*)',line.strip())
    if not match: continue
    token,command=match.groups()
    def reply(payload='',message='done'):
        print(token+'^'+message+(','+payload if payload else ''),flush=True)
    if command.startswith('-target-select'):
        if '"' in command:
            reply('msg="Remote endpoint must not contain literal quotes"',message='error')
        else:
            reply(message='connected');print('*stopped,reason="signal-received",frame={addr="0x08000000",func="main"}',flush=True)
    elif command.startswith('-data-list-register-names'):
        reply('register-names=["r0","pc"]')
    elif command.startswith('-data-list-register-values'):
        reply('register-values=[{number="0",value="0x1"},{number="1",value="0x08000001"}]')
    elif command.startswith('-var-create'):
        expression=json.loads(command.split(maxsplit=3)[3])
        if expression not in values:
            reply('msg="No symbol in current context"',message='error')
        else:
            sequence+=1
            name='var'+str(sequence)
            objects[name]=expression
            kind='const int' if expression=='const_counter' else types.get(expression,'int')
            reply(f'name="{name}",value="{values[expression]}",type="{kind}"')
    elif command.startswith('-var-show-attributes'):
        expression=objects[command.split()[1]]
        attr='noneditable' if expression=='locked' else 'editable'
        reply(f'attr="{attr}"')
    elif command.startswith('-var-assign'):
        _,name,literal=command.split()
        expression=objects[name]
        if expression=='gain':
            values[expression]=str(float(literal))
        elif expression=='bits':
            values[expression]=str(int(literal,0) & 3)
        else:
            values[expression]=str(int(literal,0))
        reply(f'value="{values[expression]}"')
    elif command.startswith('-var-delete'):
        objects.pop(command.split()[1])
        reply('ndeleted="1"')
    elif command.startswith('-data-evaluate-expression'):
        if 'hang' in command: continue
        if 'spam' in command:
            for i in range(700): print('~"event-'+str(i)+'\\n"',flush=True)
        expression=json.loads(command.split(maxsplit=1)[1])
        if expression.startswith('sizeof('):
            size={'sizeof(signed_byte)':'1','sizeof(wide)':'8'}.get(expression,'4')
            reply(f'value="{size}"')
            continue
        reply(f'value="{values.get(expression, "7")}"')
    elif command.startswith('-data-read-memory-bytes'):
        address=int(command.split()[1],16);size=int(command.split()[2])
        value={0xe000ed28:0x8200,0xe000ed2c:0x40000000,0xe000ed34:0,0xe000ed38:0x20010000}.get(address,0x12345678)
        raw=(value.to_bytes(4,'little')*((size+3)//4))[:size]
        reply('memory=[{begin="0x20000000",offset="0x0",end="0x20000004",contents="'+raw.hex()+'"}]')
    elif command.startswith('-stack-list-frames'):
        reply('stack=[frame={level="0",addr="0x08000001",func="main",file="main.c",line="3"}]')
    elif command.startswith('-break-insert'):
        reply('bkpt={number="1",addr="0x08000001"}')
    elif command.startswith(('-exec-continue','-exec-next','-exec-step','-exec-finish')):
        reply(message='running');print('*running,thread-id="all"',flush=True)
        print('*stopped,reason="breakpoint-hit",frame={addr="0x08000001",func="main"}',flush=True)
    elif command.startswith('-exec-interrupt'):
        reply();print('*stopped,reason="signal-received"',flush=True)
    else: reply()
''', encoding='utf-8')
    def launch(tool):
        return subprocess.Popen([sys.executable, str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, **process_options())
    monkeypatch.setattr(bridge, 'launch_gdb', launch)


def test_persistent_mi_registers_breakpoints_memory_events_and_fault(fake_mi, arm_elf):
    session = GdbSession(str(arm_elf), gdb=sys.executable)
    try:
        assert session.status()['connected']
        assert session.operation('registers')['registers'][1]['name'] == 'pc'
        assert session.operation('evaluate', {'expression': 'counter'})['value'] == '7'
        assert session.operation('backtrace')['stack'][0]['func'] == 'main'
        assert session.operation('breakpoint_add', {'location': 'main'})['bkpt']['number'] == '1'
        session.operation('continue')
        assert session.operation('wait_stop')['target_state'] == 'stopped'
        assert session.operation('memory', {'address': '0x20000000', 'size': 4})['memory'][0]['contents'] == '78563412'
        fault = session.operation('fault', {'core': 'cortex-m4'})
        assert fault['bfar'] == 0x20010000 and fault['hardfault'] == ['FORCED']
        events = session.events()
        assert events['next_cursor'] > 0 and events['lost'] == 0
        session.operation('evaluate', {'expression': 'spam'})
        assert len(session.history) == 500 and session.events()['lost'] > 0
    finally:
        session.close()
    assert not session.status()['connected'] and session.process.poll() is not None
    assert not session.reader.is_alive()


@pytest.mark.parametrize('operation,params', [
    ('shell', {'command': 'echo bad'}), ('evaluate', {'expression': 'foo()'}),
    ('evaluate', {'expression': 'x=1'}), ('evaluate', {'expression': 'x++'}),
    ('breakpoint_add', {'location': 'main\n-exec-continue'}),
    ('memory', {'address': -1}), ('memory', {'address': 0, 'size': 100000}),
])
def test_gdb_rejects_raw_commands_side_effect_expressions_and_limits(fake_mi, arm_elf, operation, params):
    session = GdbSession(str(arm_elf), gdb=sys.executable)
    try:
        with pytest.raises(ValueError):
            session.operation(operation, params)
    finally:
        session.close()


def test_gdb_timeout_closes_client_and_releases_ownership(fake_mi, arm_elf):
    # The 200 ms budget exercises a stalled MI command, not interpreter startup.
    session = GdbSession(str(arm_elf), gdb=sys.executable)
    session.timeout = .2
    with pytest.raises(TimeoutError):
        session.operation('evaluate', {'expression': 'hang'})
    assert not session.status()['connected'] and session.process.poll() is not None
    other = GdbSession(str(arm_elf), gdb=sys.executable)
    other.close()


def test_watch_reads_multiple_values_writes_once_and_rejects_stale_or_readonly(fake_mi, arm_elf):
    session = GdbSession(str(arm_elf), gdb=sys.executable)
    try:
        session.operation('wait_stop')
        names = ['counter', 'state.speed', 'buf[2]', 'missing', 'locked', 'const_counter', 'gone']
        result = session.operation('watch_read', {'expressions': names})
        assert [row['expression'] for row in result['variables']] == names
        counter, speed, element, missing, locked, const, gone = result['variables']
        assert counter == dict(expression='counter', type='int', value='7', writable=True)
        assert speed['value'] == '15' and element['value'] == '3'
        assert 'error' in missing and 'error' in gone
        assert not locked['writable'] and not const['writable']
        stop_id = result['status']['stop_id']
        write = session.operation('watch_write', dict(expression='counter', value='0x2a', stop_id=stop_id))
        assert write['confirmed'] and write['value'] == '42'
        assert session.operation('evaluate', {'expression': 'counter'})['value'] == '42'
        for symbol in ('locked', 'const_counter', 'gone'):
            with pytest.raises(ValueError, match='不可写|无法读取'):
                session.operation('watch_write', dict(expression=symbol, value='1', stop_id=stop_id))
        session.operation('next')
        with session.condition:
            assert session.condition.wait_for(lambda: session.stop_id > stop_id, timeout=5)
        with pytest.raises(ValueError, match='暂停位置'):
            session.operation('watch_write', dict(expression='counter', value='1', stop_id=stop_id))
        changed = session.operation('watch_read', {'expressions': ['counter']})
        assert changed['variables'][0]['value'] == '42'
        replies = [row.get('payload') for row in session.events(limit=500)['events'] if row['type'] == 'result']
        assert sum(isinstance(row, dict) and 'ndeleted' in row for row in replies) == 11
        with session.condition:
            session.target_state = 'running'
        with pytest.raises(ValueError, match='先暂停'):
            session.operation('watch_read', {'expressions': ['counter']})
        with pytest.raises(ValueError, match='先暂停'):
            session.operation('watch_write', dict(expression='counter', value='1', stop_id=changed['status']['stop_id']))
        with session.condition:
            session.target_state = 'stopped'
        arm_elf.write_bytes(arm_elf.read_bytes() + b'changed')
        with pytest.raises(ValueError, match='ELF'):
            session.operation('watch_write', dict(expression='counter', value='1', stop_id=changed['status']['stop_id']))
    finally:
        session.close()


@pytest.mark.parametrize('expression,value', [
    ('counter = 3', '1'), ('counter()', '1'), ('$pc', '1'),
    ('state.speed', '1\n-exec-continue'), ('buf[1]', 'counter'),
    ('counter', '1+2'), ('counter', '0x1;quit'), ('counter', True),
])
def test_watch_input_rejected_before_sending_mi(fake_mi, arm_elf, expression, value):
    session = GdbSession(str(arm_elf), gdb=sys.executable)
    try:
        stop_id = session.operation('wait_stop')['stop_id']
        before = session.token
        with pytest.raises(ValueError):
            session.operation('watch_write', dict(expression=expression, value=value, stop_id=stop_id))
        assert session.token == before
    finally:
        session.close()


@pytest.fixture
def paused_watch(fake_mi, arm_elf):
    session = GdbSession(str(arm_elf), gdb=sys.executable)
    try:
        session.operation('wait_stop')
        yield session
    finally:
        session.close()


def test_watch_rejects_out_of_range_before_assignment(paused_watch, monkeypatch):
    session = paused_watch
    variables = ['byte', 'signed_byte', 'speed', 'counter', 'gain', 'flag', 'wide']
    stop = session.operation('watch_read', {'expressions': variables})['status']['stop_id']
    sent = []
    command = session.command

    def observed(command_text, **options):
        sent.append(command_text)
        return command(command_text, **options)

    monkeypatch.setattr(session, 'command', observed)
    for expr, value in [('byte', '300'), ('byte', '-1'), ('byte', '0x100'), ('byte', '2.5'),
                        ('signed_byte', '-129'), ('signed_byte', '128'), ('speed', '65536'),
                        ('counter', '2147483648'), ('flag', '2'), ('gain', '1e60'), ('gain', '1e-80'),
                        ('wide', '18446744073709551616')]:
        with pytest.raises(ValueError, match='范围|整数'):
            session.operation('watch_write', dict(expression=expr, value=value, stop_id=stop))
    assert not any(line.startswith('-var-assign') for line in sent)
    assert session.operation('evaluate', {'expression': 'byte'})['value'] == '0'


def test_watch_accepts_boundaries_and_checks_the_requested_value(paused_watch):
    session = paused_watch
    stop = session.status()['stop_id']
    for expr, value, expected in [
        ('byte', '0xFF', '255'), ('signed_byte', '-128', '-128'), ('speed', '65535', '65535'),
        ('byte', '0010', '10'), ('byte', '0b10000000', '128'), ('flag', 'true', '1'),
        ('flag', 'false', '0'), ('gain', '1.25', '1.25'), ('wide', '4294967296', '4294967296'),
    ]:
        result = session.operation('watch_write', dict(expression=expr, value=value, stop_id=stop))
        assert result['value'] == expected and result['confirmed'], result
    # A narrower target field can convert the assigned value even though GDB and the reread agree.
    result = session.operation('watch_write', dict(expression='bits', value='7', stop_id=stop))
    assert result['value'] == '3' and not result['confirmed']


def test_watch_prevents_stale_edits_even_at_the_same_stop(paused_watch):
    session = paused_watch
    read = session.operation('watch_read', {'expressions': ['counter']})
    original = read['variables'][0]['value']
    stop = read['status']['stop_id']
    session.operation('watch_write', dict(expression='counter', value='1', stop_id=stop))
    with pytest.raises(ValueError, match='值已变化'):
        session.operation('watch_write', dict(expression='counter', value='2', stop_id=stop,
                                              expected_value=original))
    assert session.operation('evaluate', {'expression': 'counter'})['value'] == '1'
    changed = session.operation('watch_write', dict(expression='counter', value='0', stop_id=stop,
                                                     expected_value='1'))
    assert changed['confirmed'] and changed['value'] == '0'


def test_watch_pointer_and_unknown_type_are_read_only(paused_watch):
    names = ['address', 'untyped']
    read = paused_watch.operation('watch_read', {'expressions': names})
    assert not any(row['writable'] for row in read['variables'])
    for expr in names:
        with pytest.raises(ValueError, match='不可写'):
            paused_watch.operation('watch_write', dict(expression=expr, value='1', stop_id=read['status']['stop_id']))


def test_watch_stop_id_cannot_be_reused_after_reconnecting(fake_mi, arm_elf):
    first = GdbSession(str(arm_elf), gdb=sys.executable)
    try:
        old_stop = first.operation('wait_stop')['stop_id']
    finally:
        first.close()
    second = GdbSession(str(arm_elf), gdb=sys.executable)
    try:
        new_stop = second.operation('wait_stop')['stop_id']
        assert new_stop != old_stop
        with pytest.raises(ValueError, match='暂停位置'):
            second.operation('watch_write', dict(expression='counter', value='12', stop_id=old_stop))
        assert second.operation('evaluate', {'expression': 'counter'})['value'] == '7'
    finally:
        second.close()


def test_gdb_rejects_pipe_endpoint_and_detects_changed_symbols(fake_mi, arm_elf):
    with pytest.raises(ValueError):
        GdbSession(str(arm_elf), host='|some-command', gdb=sys.executable)
    session = GdbSession(str(arm_elf), gdb=sys.executable)
    try:
        arm_elf.write_bytes(arm_elf.read_bytes() + b'changed')
        with pytest.raises(ValueError, match='ELF'):
            session.operation('evaluate', {'expression': 'counter'})
        assert session.status()['elf_source_changed']
        assert session.operation('registers')['registers']
    finally:
        session.close()


def test_gdb_service_persists_session_and_disconnect_cancels_inflight(fake_mi, arm_elf, tmp_path):
    from aibox.core.tool_service import ToolService
    service = ToolService(tmp_path / 'logs')
    service.gdb_connect(elf=str(arm_elf), gdb=sys.executable)
    assert service.gdb_operation('evaluate', {'expression': 'counter'})['value'] == '7'
    failed = []
    def blocked():
        try:
            service.gdb_operation('evaluate', {'expression': 'hang'})
        except (TimeoutError, ValueError):
            failed.append(True)
    thread = threading.Thread(target=blocked)
    thread.start()
    time.sleep(.1)
    service.gdb_disconnect()
    thread.join(3)
    assert not thread.is_alive() and failed
    service.close()


def test_real_gdbserver_breakpoint_source_registers_and_variable(native_project, tmp_path, monkeypatch):
    import socket
    from aibox.core.build_tools import build
    gdb, server_tool = shutil.which('gdb'), shutil.which('gdbserver')
    if os.name == 'nt' or not gdb or not server_tool:
        pytest.skip('Native GDB/gdbserver integration runs on Linux CI')
    monkeypatch.setenv('APPDATA', str(tmp_path / 'runtime'))
    root, p = native_project
    result = build('run', p, log_dir=tmp_path / 'logs')
    elf = result['outputs']['elf'][0]
    with socket.socket() as reserved:
        reserved.bind(('127.0.0.1', 0))
        port = reserved.getsockname()[1]
    server = subprocess.Popen([server_tool, '--once', f'127.0.0.1:{port}', elf], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    session = None
    try:
        # Wait on the server's ready line, without consuming its one allowed client.
        import queue
        lines = queue.Queue()
        def drain():
            for line in iter(server.stdout.readline, b''):
                lines.put(line)
        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        deadline = time.monotonic() + 10
        ready = False
        while time.monotonic() < deadline:
            try:
                line = lines.get(timeout=.1)
            except queue.Empty:
                if server.poll() is not None:
                    break
                continue
            if b'Listening on port' in line:
                ready = True
                break
        assert ready, 'gdbserver did not start (ptrace capability required)'
        session = GdbSession(elf, port=port, gdb=gdb)
        session.operation('breakpoint_add', {'location': 'main'})
        session.operation('continue')
        session.operation('wait_stop', {'timeout': 5})
        assert session.operation('evaluate', {'expression': 'counter'})['value'] == '7'
        watched = session.operation('watch_read', {'expressions': ['counter']})
        assert watched['variables'][0]['writable'] and watched['variables'][0]['value'] == '7'
        changed = session.operation('watch_write', dict(expression='counter', value='0x2a',
                                                        stop_id=watched['status']['stop_id']))
        assert changed['confirmed'] and changed['value'] == '42'
        assert session.operation('evaluate', {'expression': 'counter'})['value'] == '42'
        assert session.operation('registers')['registers']
        frames = session.operation('backtrace')['stack']
        assert any(frame.get('func') == 'main' for frame in frames)
    finally:
        if session:
            session.close()
        if server.poll() is None:
            server.terminate()
        server.wait(timeout=5)
        if server.stdout:
            server.stdout.close()
