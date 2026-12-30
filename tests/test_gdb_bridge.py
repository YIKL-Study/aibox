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
    elif command.startswith('-data-evaluate-expression'):
        if 'hang' in command: continue
        if 'spam' in command:
            for i in range(700): print('~"event-'+str(i)+'\\n"',flush=True)
        reply('value="7"')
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
