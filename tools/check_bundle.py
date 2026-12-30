"""Verify the actual portable GUI/CLI bundle without devices or public services."""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import traceback

from aibox import __version__


def binaries(bundle):
    suffix = '.exe' if sys.platform == 'win32' else ''
    return bundle / ('aibox' + suffix), bundle / ('aibox-cli' + suffix)


def check_session(command, root):
    def checked(*args):
        result = json.loads(command('session', *args))
        assert result['ok'], result
        return result['data']

    from aibox.cli.operations import registry
    operations, guides = registry()
    assert sorted(checked('tools')) == sorted(operations), 'Frozen CLI tools differ from the source registry'
    assert sorted(checked('guide')) == sorted(guides), 'Frozen CLI guides differ from the source registry'
    assert 'serial' in checked('guide', 'task')['parameters']
    info = checked('start', '--log-dir', root / '会话日志')
    key = info['session_id']
    try:
        def call(name, **params):
            return checked('call', key, name, '--args', json.dumps(params, ensure_ascii=False))

        assert info in checked('list')
        caps = call('capabilities')
        assert caps['version'] == __version__ and caps['transport'] == 'cli'
        assert not call('ssh_operation')['connected']
        assert not call('gdb_operation')['connected']
        assert not call('ble_disconnect')['connected']
        doc = dict(version=1, name='离线会话', steps=[
            dict(id='mark', type='mark', params=dict(text='会话证据')),
            dict(id='check', type='assert', params=dict(source='mark.text', op='eq', value='会话证据'))])
        assert call('task_validate', document=doc)['valid']

        def finish(job_id):
            end = time.monotonic() + 45
            while time.monotonic() < end:
                result = call('job_status', job_id=job_id)
                if result['state'] not in ('running', 'cancelling'):
                    return result
                time.sleep(.1)
            raise TimeoutError('Frozen CLI job did not finish')

        job = call('task_start', document=doc)['job_id']
        result = finish(job)
        assert result['state'] == result['result']['status'] == 'passed'
        assert Path(result['result']['report']).is_file()
        assert '会话证据' in str(call('logs_read', job_id=job))
        assert call('timeline_read', job_id=job)
        doc['steps'] = [dict(id='wait', type='wait', params=dict(seconds=60))]
        job = call('task_start', document=doc)['job_id']
        call('job_cancel', job_id=job)
        assert finish(job)['state'] == 'cancelled'
    finally:
        assert checked('stop', key)['stopped']
    assert not checked('list')


def run(bundle, output):
    result = dict(status='failed', version=__version__, checks=[])
    try:
        gui, cli = binaries(Path(bundle).resolve())
        assert gui.is_file() and cli.is_file() and (gui.parent / '_internal').is_dir()
        with tempfile.TemporaryDirectory(prefix='aibox-portable-check-') as directory:
            root = Path(directory)
            env = dict(os.environ, APPDATA=str(root / 'appdata'), LOCALAPPDATA=str(root / 'local'), PATH='', PYTHONIOENCODING='ascii')
            env.pop('PYTHONPATH', None)
            env.pop('PYTHONHOME', None)
            env.pop('DISPLAY', None)
            env.pop('WAYLAND_DISPLAY', None)
            # A mistakenly created QApplication must fail, even on CI desktops.
            env['QT_QPA_PLATFORM'] = 'aibox-no-gui-platform'
            def command(*args, code=0):
                value = subprocess.run([str(cli), *map(str, args)], cwd=root, env=env,
                                       capture_output=True, timeout=60)
                stdout, stderr = value.stdout.decode('utf-8'), value.stderr.decode('utf-8')
                assert value.returncode == code, (args, value.returncode, stdout[-2000:], stderr[-4000:])
                return stdout
            assert 'aibox-cli' in command('--help')
            assert command('--version').strip() == 'aibox-cli ' + __version__
            for action in ('ctrl', 'send'):
                assert '--pid' in command(action, '--help')
            assert json.loads(command('ctrl', 'status', '--pid', '0', code=1))['ok'] is False
            result['checks'].append('Serial CLI PID selection and missing-window rejection')
            command('invalid-command', code=2)
            assert json.loads(command('diagnose', 'environment'))['version'] == __version__
            assert json.loads(command('codec', 'cbor', 'decode', '--data', 'a1 62 6f 6b f5'))['json'] == {'ok': True}
            result['checks'].append('CLI UTF-8 help/version/JSON/errors without GUI, Python or Node on PATH')
            detect_help = command('detect', '--help')
            assert all(flag in detect_help for flag in ('--target', '--probe-id', '--pack'))
            result['checks'].append('CLI explicit pyOCD target, probe and pack options')
            for removed_command in ('wms', 'inventory', 'mcp'):
                command(removed_command, code=2)
            task = root / '任务.json'
            task.write_text(json.dumps(dict(version=1, name='便携离线任务', steps=[
                dict(id='mark', type='mark', params=dict(text='中文任务证据')),
                dict(id='check', type='assert', params=dict(source='mark.text', op='eq', value='中文任务证据'))]), ensure_ascii=False), encoding='utf-8')
            assert json.loads(command('task', 'validate', task))['valid']
            value = json.loads(command('task', 'run', task, '--log-dir', root / 'logs'))
            assert value['status'] == 'passed' and Path(value['report']).is_file()
            assert Path(value['report']).with_suffix('.html').is_file()
            result['checks'].append('CLI task execution and JSON/HTML reports in Unicode paths')
            scene = root / '串口场景.json'
            scene.write_text(json.dumps(dict(format='aibox-virtual-serial', version=1, name='AT',
                                             exchanges=[dict(tx='41 54', rx=[
                                                 dict(at_ms=0, data='4f'), dict(at_ms=5, data='4b 0d 0a')])])),
                             encoding='utf-8')
            virtual = json.loads(command('simulate', 'run', scene, '--log-dir', root / 'logs'))
            assert virtual['simulated'] and virtual['status'] == 'passed'
            assert virtual['steps'][0]['result']['chunks'] == 2
            command('simulate', 'send', scene, '--text', 'AX', code=1)
            result['checks'].append('Virtual serial split reply and mismatched request, offline')
            examples = cli.parent / 'examples' / 'tasks'
            if (cli.parent / 'bundle-info.json').is_file():
                for sample in ('smoke', 'codec-offline', 'can-offline', 'protocol-offline', 'stm32-offline', 'lora-offline'):
                    value = json.loads(command('task', 'run', examples / (sample + '.json'), '--log-dir', root / 'samples'))
                    assert value['status'] == 'passed' and Path(value['report']).is_file()
                result['checks'].append('All six standalone offline examples from the distributed bundle')
            dns = json.loads(command('net', 'dns', '--parameters', json.dumps(dict(host='localhost', timeout=10))))
            assert dns['addresses'] and all(ipaddress.ip_address(row['address'][0]).is_loopback for row in dns['addresses'])
            result['checks'].append('CLI frozen DNS subprocess')
            for binary in (gui, cli):
                request = root / (binary.stem + '-esp.json')
                log = request.with_suffix('.log')
                request.write_text(json.dumps(dict(commands=[['version']], log=str(log))), encoding='utf-8')
                subprocess.run([str(binary), '--aibox-esp-worker', str(request)], cwd=root, env=env, check=True, timeout=60, capture_output=True)
                assert '4.' in log.read_text(encoding='utf-8')
                request = root / (binary.stem + '-flash.json')
                response = request.with_suffix('.response.json')
                # Missing port is rejected before opening any physical device.
                request.write_text(json.dumps(dict(backend='xmodem', response=str(response))), encoding='utf-8')
                value = subprocess.run([str(binary), '--aibox-flash-worker', str(request)], cwd=root, env=env, timeout=60, capture_output=True)
                assert value.returncode == 1 and json.loads(response.read_text(encoding='utf-8'))['ok'] is False
            result['checks'].append('GUI/CLI ESP worker and rejected flash worker dispatch (no devices)')
            check_session(command, root)
            result['checks'].append('CLI sessions: discovery, guides, jobs, evidence, cancellation and shutdown')
            gui_report = root / 'gui-check.json'
            gui_env = dict(env, QT_QPA_PLATFORM='offscreen')
            subprocess.run([str(gui), '--self-check', str(gui_report)], cwd=root, env=gui_env, check=True, timeout=180, capture_output=True)
            result['gui'] = json.loads(gui_report.read_text(encoding='utf-8'))
            assert result['gui']['status'] == 'passed'
            result['checks'].append('Frozen GUI/dependencies/assets/SSH crypto self-check')
            process = subprocess.Popen([str(gui)], cwd=root, env=gui_env,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                end = time.monotonic() + 20
                instances = []
                last_probe = 'not started'
                while time.monotonic() < end and process.poll() is None:
                    probe = subprocess.run([str(cli), 'where'], cwd=root, env=env, capture_output=True, timeout=20)
                    last_probe = f'exit {probe.returncode}'
                    if probe.returncode == 0:
                        instances = json.loads(probe.stdout.decode('utf-8'))
                        if any(item['pid'] == process.pid and item.get('bridge_port') for item in instances): break
                    time.sleep(.1)
                observed = [(item['pid'], bool(item.get('bridge_port'))) for item in instances]
                assert (process.pid, True) in observed, (
                    f'Frozen GUI discovery failed, pid={process.pid}, exit={process.poll()}, '
                    f'last CLI probe={last_probe}, observed pid/bridge={observed}')
                registered = json.loads((root / 'appdata' / 'aibox' / 'install.json').read_text(encoding='utf-8'))
                assert Path(registered['cli_path']).resolve() == cli
                assert json.loads(command('launch'))['already_running'] is True
                assert json.loads(command('ctrl', 'status'))['ok'] is True
                selected = json.loads(command('ctrl', 'status', '--pid', process.pid))
                assert selected['ok'] and selected['pid'] == process.pid
                result['checks'].append('Frozen GUI registration/CLI discovery/launch reuse/bridge status (no serial open)')
            finally:
                if process.poll() is None:
                    process.terminate()
                    try: process.wait(timeout=10)
                    except subprocess.TimeoutExpired: process.kill();process.wait(timeout=10)
        result['status'] = 'passed'
    except Exception:
        result['error'] = traceback.format_exc()
    Path(output).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result['status'] == 'passed' else 1


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle')
    parser.add_argument('--output', default='package-check.json')
    args = parser.parse_args()
    sys.exit(run(args.bundle, args.output))
