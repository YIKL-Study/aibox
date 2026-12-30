import asyncio
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from aibox.core.build_tools import build
from aibox.core.cortex_debug import crash, decode_fault, elf_info, symbolize, u32
from aibox.core.debug_snapshot import collect_snapshot
from aibox.core.network_diagnostics import diagnose_network, resolve
from aibox.core.process_tools import run_process


@pytest.fixture
def arm_elf(tmp_path):
    path = tmp_path / 'firmware symbols.elf'
    # Independent minimal ELF32/ARM header, no sections or debug information.
    header = b'\x7fELF\x01\x01\x01' + b'\x00' * 9
    header += struct.pack('<HHIIIIIHHHHHH', 2, 40, 1, 0x08000001, 0, 0, 0x05000000, 52, 0, 0, 0, 0, 0)
    path.write_bytes(header)
    return path


@pytest.fixture
def native_project(tmp_path):
    cmake = shutil.which('cmake') or str(Path(sys.executable).parent / ('cmake.exe' if os.name == 'nt' else 'cmake'))
    ninja = shutil.which('ninja') or str(Path(sys.executable).parent / ('ninja.exe' if os.name == 'nt' else 'ninja'))
    cc = shutil.which('gcc') or shutil.which('clang')
    if not Path(cmake).is_file() or not Path(ninja).is_file() or not cc:
        pytest.skip('Native CMake/compiler required')
    root = tmp_path / 'C project with spaces'
    root.mkdir()
    (root / 'main.c').write_text('volatile int counter = 7;\nint add(int x) { return x + counter; }\nint main(void) { return add(4) == 11 ? 0 : 1; }\n')
    (root / 'CMakeLists.txt').write_text('''cmake_minimum_required(VERSION 3.20)
project(aibox_native_check C)
add_executable(app main.c)
set_target_properties(app PROPERTIES SUFFIX ".elf")
target_compile_options(app PRIVATE -g -O0)
if(UNIX)
  target_compile_options(app PRIVATE -fno-pie)
  target_link_options(app PRIVATE -no-pie)
endif()
''')
    return root, dict(backend='cmake', executable=cmake, project_dir=str(root), configure=True,
                      configure_args=['-G', 'Ninja', '-DCMAKE_MAKE_PROGRAM=' + ninja, '-DCMAKE_C_COMPILER=' + cc], timeout=60)


def test_real_native_build_hashes_artifact_and_symbolizes_source(native_project, tmp_path):
    root, params = native_project
    plan = build('inspect', params)
    assert plan['available'] and not (root / 'build').exists()
    result = build('run', params, log_dir=tmp_path / 'logs')
    assert result['status'] == 'passed', result
    elf = Path(result['outputs']['elf'][0])
    assert elf.is_file() and len(result['artifacts'][0]['sha256']) == 64
    assert all(Path(step['log_path']).exists() for step in result['steps'])
    if os.name == 'nt' or not shutil.which('nm') or not shutil.which('addr2line'):
        return
    symbols = subprocess.check_output(['nm', '-n', str(elf)], text=True)
    address = next(int(line.split()[0], 16) for line in symbols.splitlines() if line.endswith(' main'))
    resolved = symbolize(str(elf), [address], addr2line=shutil.which('addr2line'))
    assert resolved['elf']['has_debug_info']
    frames = resolved['addresses'][0]['frames']
    assert any(frame['function'] == 'main' and frame['file'].endswith('main.c') and frame['line'] == 3 for frame in frames)


def test_build_failure_preserves_diagnostics_and_never_returns_stale_outputs(native_project, tmp_path):
    root, params = native_project
    (root / 'main.c').write_text('int main(void) { this is invalid C; }\n')
    result = build('run', params, log_dir=tmp_path / 'logs')
    assert result['status'] == 'failed' and not result['artifacts']
    assert any(item['severity'] == 'error' and item['file'].endswith('main.c') for item in result['diagnostics'])


@pytest.mark.parametrize('backend', ['cmake', 'make', 'ninja', 'platformio', 'cubeide', 'keil'])
def test_build_recipes_are_argument_arrays_and_inspection_never_executes(tmp_path, backend):
    project = tmp_path / 'demo.uvprojx'
    project.write_text('<Project/>')
    result = build('inspect', dict(backend=backend, executable=sys.executable, project_dir=str(tmp_path),
                                    project_file=str(project), target='target with spaces'))
    assert result['commands'][-1][0] == str(Path(sys.executable).resolve())
    assert all(isinstance(arg, str) for cmd in result['commands'] for arg in cmd)
    assert not (tmp_path / 'build').exists()


def test_build_missing_tool_plan_and_input_limits(tmp_path):
    result = build('inspect', dict(executable='missing-aibox-tool-12345', project_dir=str(tmp_path)))
    assert not result['available'] and result['missing']
    with pytest.raises(ValueError):
        build('run', dict(executable='missing-aibox-tool-12345', project_dir=str(tmp_path)))
    for params in ({'jobs': True}, {'configure_args': '-G Ninja'}, {'artifact_patterns': ['../*.elf']}, {'backend': 'shell'}):
        with pytest.raises(ValueError):
            build('inspect', params, base_dir=tmp_path)


def test_build_zero_exit_with_compiler_error_cannot_pass(tmp_path, monkeypatch):
    import aibox.core.build_tools as module
    def run(*args, **kwargs):
        return dict(status='passed', returncode=0, output='main.c(12): error: #65: syntax error\n',
                    log_path=str(tmp_path / 'build.log'))
    monkeypatch.setattr(module, 'run_process', run)
    result = build('run', dict(project_dir=str(tmp_path), executable=sys.executable), log_dir=tmp_path / 'logs')
    assert result['status'] == 'failed' and not result['artifacts']
    assert result['diagnostics'][0]['line'] == 12


def test_process_bounded_output_and_timeout_cancel_cleanup(tmp_path):
    log = tmp_path / 'build.log'
    result = run_process([sys.executable, '-c', 'print("x"*200000)'], log_path=log, max_output=2048, tail_bytes=1024)
    assert result['status'] == 'passed' and result['truncated'] and result['log_truncated']
    assert log.stat().st_size == 2048 and len(result['output']) <= 1024
    result = run_process([sys.executable, '-c', 'import time;time.sleep(30)'], timeout=.15)
    assert result['status'] == 'timeout' and result['elapsed_ms'] < 6000
    cancel = threading.Event()
    timer = threading.Timer(.2, cancel.set)
    timer.start()
    try:
        result = run_process([sys.executable, '-c', 'import time;time.sleep(30)'], timeout=20, cancel=cancel)
        assert result['status'] == 'cancelled' and result['elapsed_ms'] < 6000
    finally:
        timer.cancel()


def test_fault_flags_validity_stack_and_exception_return():
    result = decode_fault(dict(cfsr='0x8200', hfsr='0x40000000', bfar='0x20010000', lr='0xfffffffd'),
                          stack=[0, 1, 2, 3, 12, 0x08000101, 0x08000201, 0x01000000])
    assert {v['name'] for v in result['flags']} == {'PRECISERR', 'BFARVALID'}
    assert result['hardfault'] == ['FORCED'] and result['bfar'] == 0x20010000
    assert result['basic_frame']['pc'] == 0x08000201
    assert result['exception_return'] == dict(stack='PSP', mode='thread', extended_fp_frame=False)
    assert decode_fault({'bfar': 123})['bfar'] is None
    assert decode_fault(text='CFSR=0x02000000 PC:0x08000111')['flags'][0]['name'] == 'DIVBYZERO'
    assert decode_fault(core='cortex-m0')['fault_status_available'] is False
    with pytest.raises(ValueError):
        decode_fault({'cfsr': 1}, core='cortex-m0')
    with pytest.raises(ValueError):
        decode_fault(stack=[1, 2])


@pytest.mark.parametrize('value', [True, -1, 0x100000000, 'FFFFFFFD', '0xGG', '1+2'])
def test_fault_addresses_reject_ambiguous_or_out_of_range_values(value):
    with pytest.raises(ValueError):
        u32(value)


def test_arm_elf_thumb_mapping_and_inline_frames(arm_elf, monkeypatch):
    info = elf_info(arm_elf)
    assert info['machine'] == 'EM_ARM' and info['entry'] == 0x08000001 and not info['has_debug_info']
    import aibox.core.cortex_debug as cortex
    commands = []
    monkeypatch.setattr(cortex, 'executable', lambda *args, **kwargs: 'addr2line')
    def run(argv, **kwargs):
        commands.append(argv)
        return dict(status='passed', truncated=False, output='0x08000000\ninner\nsrc/inner.c:12\nouter\nsrc/main.c:42\n')
    monkeypatch.setattr(cortex, 'run_process', run)
    result = symbolize(str(arm_elf), ['0x08000001'])
    assert commands[0][-1] == '0x8000000'
    assert result['addresses'][0]['thumb_bit_cleared']
    assert [v['line'] for v in result['addresses'][0]['frames']] == [12, 42]


def test_elf_change_between_hash_and_parsing_is_rejected(arm_elf, monkeypatch):
    import elftools.elf.elffile as module
    original = module.ELFFile
    def changed(stream):
        image = original(stream)
        with arm_elf.open('ab') as output:
            output.write(b'changed')
        return image
    monkeypatch.setattr(module, 'ELFFile', changed)
    with pytest.raises(ValueError, match='变化'):
        elf_info(arm_elf)


def test_snapshot_bounds_redaction_exact_instance_and_new_output(tmp_path, monkeypatch):
    import aibox.core.runtime_info as runtime
    logs = tmp_path / 'selected'
    logs.mkdir()
    (logs / 'serial_20261104.log').write_text('password=hunter2\nAuthorization: Bearer abc.def\n' + 'ok\n' * 200 + 'token=last-secret\n')
    artifact = tmp_path / 'app.bin'
    artifact.write_bytes(b'firmware')
    monkeypatch.setattr(runtime, 'list_runtime', lambda **kw: [dict(pid=123, log_dir=str(logs), connected=True, port='COM9')])
    target = tmp_path / 'context.json'
    result = collect_snapshot(log_dir=tmp_path / 'wrong', pid=123, files=[str(artifact)], tail_lines=10, output=str(target))
    text = json.dumps(result)
    assert result['log_dir'] == str(logs) and len(result['logs'][0]['tail']) == 10
    assert 'last-secret' not in text and 'hunter2' not in text and 'abc.def' not in text
    assert len(result['artifacts'][0]['sha256']) == 64 and target.exists()
    with pytest.raises(ValueError):
        collect_snapshot(log_dir=logs, output=str(target))
    with pytest.raises(ValueError):
        collect_snapshot(pid=999)


def test_network_numeric_tcp_handshake_sends_no_application_data():
    with socket.socket() as server:
        server.bind(('127.0.0.1', 0))
        server.listen()
        received = []
        def receive():
            connection, _ = server.accept()
            with connection:
                received.append(connection.recv(1))
        thread = threading.Thread(target=receive, daemon=True)
        thread.start()
        result = diagnose_network('tcp', dict(host='127.0.0.1', port=server.getsockname()[1], timeout=2))
        thread.join(3)
        assert result['connected'] and result['application_bytes_sent'] == 0 and received == [b'']
    with socket.socket() as bound:
        bound.bind(('127.0.0.1', 0))
        result = diagnose_network('tcp', dict(host='127.0.0.1', port=bound.getsockname()[1], timeout=1))
        assert result['connected'] is False and result['attempts'][0]['error_code']


def test_network_dns_worker_and_validation():
    result = diagnose_network('dns', dict(host='localhost', timeout=5))
    assert result['addresses'] and result['host'] == 'localhost'
    assert diagnose_network('inspect')['interfaces']
    for p in ({'host': 'http://localhost'}, {'host': 'localhost', 'timeout': 0}, {'host': 'localhost', 'port': True}):
        with pytest.raises(ValueError):
            resolve(**p)
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(ValueError):
        resolve('localhost', cancel=cancel)


def test_real_session_stm32_discovery_fault_snapshot_and_network(tmp_path):
    from tests.session_client import SessionClient
    with SessionClient(tmp_path) as client:
        names = client.tools()
        assert {'build_tool', 'crash_tool', 'debug_snapshot', 'network_diagnostics', 'gdb_connect', 'gdb_operation', 'gdb_disconnect'} <= names
        result = client.call('crash_tool', {'parameters': {'registers': {'cfsr': '0x8200'}}})
        assert result['ok'] and result['data']['flags'][0]['name'] == 'PRECISERR'
        result = client.call('debug_snapshot', {'parameters': {'tail_lines': 0}})
        assert result['data']['format'] == 'aibox-debug-snapshot'
        result = client.call('network_diagnostics', {'operation': 'dns', 'parameters': {'host': 'localhost'}})
        assert result['ok'] and result['data']['addresses'], result
        result = client.call('gdb_operation', {})
        assert result['ok'] and result['data']['connected'] is False
        result = client.call('gdb_operation', {'operation': 'shell', 'parameters': {}})
        assert result['ok'] is False


def test_gui_workbench_fault_restore_and_project_busy(qtbot, tmp_path, monkeypatch):
    from aibox.core.config import ConfigStore
    from aibox.ui.main_window import MainWindow
    store = ConfigStore(tmp_path / 'config.json')
    win = MainWindow(cfg=store)
    qtbot.addWidget(win)
    panel = win.stm32_page
    assert panel.tabs.count() == 6
    assert panel.tabs.indexOf(panel.artifacts) == 5
    panel.crash.values['cfsr'].setText('0x8200')
    panel.crash.run('fault')
    qtbot.waitUntil(lambda: not panel.crash.active)
    assert panel.crash.last_result['flags'][0]['name'] == 'PRECISERR'
    panel.build.values['project_dir'].setText(str(tmp_path))
    panel.build.values['executable'].setText('missing-aibox-tool-12345')
    panel.build.run('inspect')
    qtbot.waitUntil(lambda: not panel.build.active)
    assert not panel.build.last_result['available']
    panel.select_elf(str(tmp_path / 'app.elf'))
    assert panel.gdb.values['elf'].text().endswith('app.elf')
    settings = panel.settings()
    panel.restore_settings({})
    assert panel.gdb.values['elf'].text() == '' and panel.build.values['project_dir'].text() == '.'
    panel.restore_settings(settings)
    win.close()
    assert store.load()['stm32']['gdb']['elf'].endswith('app.elf')
