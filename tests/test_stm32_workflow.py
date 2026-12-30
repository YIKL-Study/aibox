import json
import os
import sys
from pathlib import Path

import pytest
from aibox.core.automation import TaskRunner
from aibox.core.workspace import Project, _paths, resolve_settings_paths, validate_settings
from aibox.core.device_profiles import DeviceProfiles
from aibox.core.process_tools import run_process
from tests.test_stm32_tools import arm_elf, native_project


def test_offline_crash_assert_snapshot_task_and_report(tmp_path):
    document = json.loads(Path('examples/tasks/stm32-offline.json').read_text())
    result = TaskRunner(tmp_path / 'logs').run(document)
    assert result['status'] == 'passed'
    snapshot = result['steps'][-1]['result']
    assert snapshot['context']['previous_steps']['fault']['flags'][0]['name'] == 'PRECISERR'
    assert Path(result['report']).is_file() and Path(result['report']).with_suffix('.html').is_file()


def test_failed_build_task_keeps_logs_and_does_not_run_following_steps(native_project, tmp_path):
    root, params = native_project
    (root / 'main.c').write_text('this does not compile;\n')
    document = dict(version=1, name='build failure', steps=[
        dict(id='build', type='build', params=dict(operation='run', parameters=params)),
        dict(id='must_not_run', type='mark', params=dict(text='bad'))])
    result = TaskRunner(tmp_path / 'logs').run(document)
    assert result['status'] == 'failed' and len(result['steps']) == 1
    build = result['steps'][0]['result']
    assert build['status'] == 'failed' and build['diagnostics']
    assert Path(build['steps'][-1]['log_path']).is_file()


def test_completed_registered_process_handle_cannot_signal_recycled_pid(monkeypatch):
    handles = []
    result = run_process([sys.executable, '-c', 'print(123)'], register=handles.append)
    assert result['status'] == 'passed' and handles[0].closed
    if os.name != 'nt':
        monkeypatch.setattr(os, 'killpg', lambda *a: pytest.fail('Completed handle signalled a process group'))
    handles[0].close()


def test_service_shutdown_cleans_direct_native_call(tmp_path, monkeypatch):
    import threading
    from aibox.core.tool_service import ToolService
    import aibox.core.build_tools as module
    entered = threading.Event()
    def slow(operation, parameters, base_dir, log_dir, cancel, register, logger):
        def registered(resource):
            register(resource)
            entered.set()
        return run_process([sys.executable, '-c', 'import time; time.sleep(30)'], cancel=cancel, register=registered)
    monkeypatch.setattr(module, 'build', slow)
    service = ToolService(tmp_path / 'logs')
    results = []
    thread = threading.Thread(target=lambda: results.append(service.development('build', 'run')))
    thread.start()
    assert entered.wait(3)
    service.close()
    thread.join(3)
    assert not thread.is_alive() and results[0]['status'] == 'cancelled'
    assert not service._development_calls


def test_stm32_project_export_paths_device_check_and_task_bindings(tmp_path, arm_elf):
    root = tmp_path / 'original'
    source = root / 'firmware'
    source.mkdir(parents=True)
    elf = source / 'build' / 'app.elf'
    elf.parent.mkdir()
    elf.write_bytes(arm_elf.read_bytes())
    settings = dict(stm32=dict(build=dict(backend='cmake', project_dir='firmware', build_dir='build', executable='cmake'),
                               gdb=dict(elf='firmware/build/app.elf', gdb='arm-none-eabi-gdb', host='127.0.0.1', port=3333)),
                    automation=dict(document=json.dumps(dict(version=1, name='bound ELF', steps=[
                        dict(id='symbols', type='crash', params=dict(operation='inspect', parameters=dict(elf='@device.elf')))]))))
    resolved = resolve_settings_paths(settings, root)
    assert resolved['stm32']['build']['build_dir'] == str(elf.parent)
    assert resolved['stm32']['gdb']['gdb'] == 'arm-none-eabi-gdb'
    exported = _paths(resolved, tmp_path / 'export', True)
    restored = resolve_settings_paths(exported, tmp_path / 'export')
    assert restored['stm32']['gdb']['elf'] == str(elf)
    assert restored['stm32']['build']['project_dir'] == str(source)
    project = Project.create(root / 'board.aibox.json', 'Board', settings)
    profiles = DeviceProfiles(project)
    profiles.save('STM32 board', settings, profile_id='stm32')
    assert profiles.check('stm32')['ok']
    task = profiles.task('stm32')
    assert task['document']['steps'][0]['params']['parameters']['elf'] == str(elf)
    for invalid in ({'build': {'jobs': True}}, {'gdb': {'port': '3333'}}, {'unknown': {}}):
        with pytest.raises(ValueError):
            validate_settings({'stm32': invalid})


def test_gui_build_executes_outside_ui_thread_and_snapshot_stays_available(qtbot, tmp_path, monkeypatch):
    import threading
    import aibox.core.build_tools as core
    from PySide6.QtCore import QTimer
    from aibox.ui.main_window import MainWindow
    gui_thread = threading.get_ident()
    observed = []
    entered, responsive = threading.Event(), threading.Event()
    def slow(*args, **kwargs):
        observed.append(threading.get_ident())
        entered.set()
        if not responsive.wait(5):
            raise TimeoutError('GUI did not process timer events while the build was pending')
        return dict(status='passed', artifacts=[], outputs={})
    monkeypatch.setattr(core, 'build', slow)
    win = MainWindow()
    qtbot.addWidget(win)
    ticks = []
    timer = QTimer()
    timer.setInterval(10)
    def tick():
        if entered.is_set():
            ticks.append(1)
            if len(ticks) >= 3:
                responsive.set()
    timer.timeout.connect(tick)
    timer.start()
    try:
        win.stm32_page.build.run('run')
        assert win._workspace_busy()
        qtbot.waitUntil(lambda: not win.stm32_page.build.active)
        assert observed and observed[0] != gui_thread and len(ticks) >= 3
        win.stm32_page.snapshot.run()
        qtbot.waitUntil(lambda: not win.stm32_page.snapshot.active)
        assert win.stm32_page.snapshot.last_result['context']['build']['status'] == 'passed'
    finally:
        responsive.set()
        timer.stop()
        win.close()
