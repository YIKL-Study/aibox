import json
import sys
from pathlib import Path

import pytest

from aibox.cli.operations import describe, invoke, registry
from aibox.cli.session import _record
from aibox.core.app_paths import default_config, default_logs
from tests.session_client import SessionClient
from tests.test_gdb_bridge import fake_mi
from tests.test_stm32_tools import arm_elf


def test_all_session_operations_and_guides_available_without_running_a_worker():
    commands, guides = registry()
    expected = """capabilities connections connection_attach connection_detach project_inspect devices_list gui_control task_validate task_start
        job_status job_cancel logs_read timeline_read ble_scan ble_connect ble_services ble_read
        ble_write ble_subscribe ble_events ble_disconnect lora_tool can_tool device_profile_tool
        protocol_tool codec_tool debug_tool firmware_manifest production_start diagnostics
        build_tool crash_tool debug_snapshot network_diagnostics gdb_connect linux_tool
        ssh_connect ssh_operation ssh_disconnect gdb_operation gdb_disconnect resource_convert calculator"""
    assert set(commands) == set(expected.split())
    assert set(guides) == set('task device linux stm32 production debug codec protocol can lora'.split())
    for guide in guides.values():
        assert json.loads(guide())
    for name, fn in commands.items():
        assert describe(fn)['name'] == name and describe(fn)['description']


@pytest.mark.parametrize('name,params', [
    ('gui_control', {'pid': True, 'action': 'close'}),
    ('gui_control', {'pid': 21, 'action': 'send'}),
    ('ble_write', {'characteristic': 'x', 'hex_data': 'ff', 'response': 'false'}),
    ('ble_connect', {}), ('task_start', {'document': []}), ('unknown', {}),
    ('resource_convert', {'kind': 'font', 'parameters': {'converter': 'other'}})
])
def test_session_rejects_bad_arguments_before_execution(name, params):
    result = invoke(registry()[0], name, params)
    assert not result['ok'] and result['error']['code'] == 'INVALID_ARGUMENT'


def test_cli_session_lists_and_removes_private_state_and_cancels(tmp_path):
    with pytest.raises(ValueError):
        _record('../other')
    with SessionClient(tmp_path) as client:
        assert 'auth' not in client.info
        assert client.command('list')['data'] == [client.info]
        params = tmp_path / '参数.json'
        task = dict(version=1, name='取消测试', steps=[dict(id='wait', type='wait', params=dict(seconds=60))])
        params.write_text(json.dumps(dict(document=task)), encoding='utf-8-sig')
        job = client.command('call', client.key, 'task_start', '--file', str(params))['data']
        assert client.call('job_cancel', dict(job_id=job['job_id']))['ok']
        for _ in range(10):
            state = client.call('job_status', dict(job_id=job['job_id']))['data']
            if state['state'] == 'cancelled':
                break
        assert state['state'] == 'cancelled'
        assert Path(state['result']['report']).is_file()
    assert client.command('list')['data'] == []
    assert not client.call('capabilities', {})['ok']


def test_installed_paths_are_not_cwd_or_the_program_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, 'executable', str(tmp_path / 'aibox-cli.exe'))
    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    assert default_logs() == 'logs' and default_config() == 'config.json'
    (tmp_path / 'installed.flag').touch()
    assert Path(default_logs()) == tmp_path / 'local' / 'aibox' / 'logs'
    assert Path(default_config()) == tmp_path / 'roaming' / 'aibox' / 'config.json'


@pytest.fixture
def session_command(tmp_path):
    from aibox.core.tool_service import ToolService
    service = ToolService(tmp_path / 'logs')
    commands, _ = registry(service)

    def invoke_checked(name, **params):
        result = invoke(commands, name, params)
        assert result['ok'], result
        return result['data']

    try:
        yield invoke_checked
    finally:
        service.close()


def test_session_ble_notification_state_survives_multiple_commands(session_command, monkeypatch, tmp_path):
    from aibox.core import ble
    from tests.test_ble import Client
    monkeypatch.setenv('APPDATA', str(tmp_path))
    real = ble.BLESession
    monkeypatch.setattr(ble, 'BLESession', lambda *a, **kw: real(*a, **kw, client_factory=Client))
    call = session_command
    call('ble_connect', device='SIMULATED')
    assert call('ble_services')[0]['uuid'] == 'service'
    assert call('ble_read', characteristic='char')['text'] == 'v2.1'
    call('ble_subscribe', characteristic='char')
    assert call('ble_write', characteristic='char', hex_data='41 54')['bytes'] == 2
    result = call('ble_events')
    assert result['events'][0]['text'] == 'OK' and not result['lost']
    assert call('ble_events', after=result['next_cursor'])['events'] == []
    assert not call('ble_disconnect')['connected']
    assert Client.instances[-1].closed


def test_session_gdb_commands_share_one_client(session_command, fake_mi, arm_elf):
    call = session_command
    assert call('gdb_connect', elf=str(arm_elf), gdb=sys.executable)['connected']
    assert call('gdb_operation', operation='registers')['registers'][1]['name'] == 'pc'
    value = call('gdb_operation', operation='evaluate', parameters={'expression': 'counter'})
    assert value['value'] == '7'
    assert not call('gdb_disconnect')['connected']
    assert not call('gdb_operation')['connected']
