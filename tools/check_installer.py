"""Exercise offline setup, discovery and removal without shortcuts, PATH or the registry."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import zipfile

from aibox import __version__
from tools import check_bundle
from tools.build_installer import digest


def compare_payload(archive, app):
    """Check every installed file against the sibling release ZIP, including assets."""
    checksum = digest(archive)
    if checksum != Path(str(archive) + '.sha256').read_text(encoding='ascii').split()[0]:
        raise ValueError('Release ZIP checksum mismatch')
    with zipfile.ZipFile(archive) as source:
        expected = {name.removeprefix('aibox/'): name for name in source.namelist()
                    if name.startswith('aibox/') and not name.endswith('/')}
        files = {p.relative_to(app).as_posix() for p in app.rglob('*') if p.is_file()}
        assert expected and expected.keys() <= files, expected.keys() - files
        extras = files - expected.keys()
        assert extras <= {'installed.flag', 'unins000.dat', 'unins000.exe', 'unins000.msg'}, extras
        for name, member in expected.items():
            with source.open(member) as original, (app / name).open('rb') as installed:
                while chunk := original.read(1024 * 1024):
                    assert installed.read(len(chunk)) == chunk, name
                assert not installed.read(1), name
    return dict(zip_sha256=checksum, files_compared=len(expected), additional_files=sorted(extras))


def check(installer, output):
    installer = Path(installer).resolve()
    if digest(installer) != Path(str(installer) + '.sha256').read_text().split()[0]:
        raise ValueError('Installer checksum mismatch')
    flags = ['/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/SP-']
    with tempfile.TemporaryDirectory(prefix='aibox-install-') as directory:
        # Windows TEMP can contain an 8.3 alias. Match setup_record's resolved executable path.
        root = Path(directory).resolve(strict=True)
        app = root / '测试安装 folder'
        env = dict(os.environ, APPDATA=str(root / 'profile'), LOCALAPPDATA=str(root / 'local'))
        env['PATH'] = str(Path(os.environ['SystemRoot']) / 'System32')

        def execute(*args):
            return subprocess.run(args, cwd=root, env=env, timeout=300, check=True, capture_output=True,
                                  creationflags=subprocess.CREATE_NO_WINDOW).stdout.decode('utf-8')

        def setup(destination):
            execute(installer, *flags, '/NOICONS', '/TASKS=', '/AIBOXTEST=1', '/DIR=' + str(destination))

        def install():
            setup(app)
            # Check before running either program. No PATH entry or first GUI launch required.
            record = json.loads((root / 'profile/aibox/install.json').read_text(encoding='utf-8'))
            assert Path(record['exe_path']) == app / 'aibox.exe', (record['exe_path'], app)
            assert Path(record['cli_path']) == app / 'aibox-cli.exe', (record['cli_path'], app)
            assert Path(record['last_log_dir']) == root / 'local/aibox/logs'
            assert (app / 'installed.flag').read_text().strip() == __version__
            assert (app / '.agents/skills/aibox/SKILL.md').is_file()
            assert execute(app / 'aibox-cli.exe', '--version').strip() == 'aibox-cli ' + __version__

        portable = root / '旧便携版'
        portable.mkdir()
        previous = {'aibox.exe': b'portable', 'config.json': b'{"baud": 19200}'}
        for name, content in previous.items():
            (portable / name).write_bytes(content)
        try:
            setup(portable)
        except subprocess.CalledProcessError as exc:
            assert exc.returncode == 7, exc
        else:
            raise AssertionError('Installer overwrote an existing portable copy')
        assert {p.name: p.read_bytes() for p in portable.iterdir()} == previous

        install()
        archive = installer.with_name(f'aibox-{__version__}-Windows.zip')
        payload = compare_payload(archive, app) if archive.is_file() else None
        cfg = root / 'profile/aibox/config.json'
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text('{"baud": 38400}', encoding='utf-8')
        task = app / 'examples/tasks/smoke.json'
        value = json.loads(execute(app / 'aibox-cli.exe', 'task', 'run', task))
        report = Path(value['report'])
        assert value['status'] == 'passed' and report.is_file()
        assert report.is_relative_to(root / 'local/aibox/logs')
        assert not (app / 'logs').exists()
        install()
        assert cfg.read_text() == '{"baud": 38400}' and report.is_file()
        result = root / 'installed-check.json'
        assert check_bundle.run(app, result) == 0, result.read_text(encoding='utf-8')
        uninstaller, = app.glob('unins*.exe')
        execute(uninstaller, *flags)
        for _ in range(100):
            if not app.exists():
                break
            time.sleep(.1)
        assert not (app / 'aibox-cli.exe').exists() and not (app / '_internal').exists()
        assert not (app / 'aibox.exe').exists()
        assert not (root / 'profile/aibox/install.json').exists()
        assert cfg.read_text() == '{"baud": 38400}' and report.is_file()
        data = dict(status='passed', version=__version__, sha256=digest(installer),
                    checks=['protected existing portable copy', 'install', 'pre-launch discovery', 'same-version reinstall',
                            'uninstall', 'retained config and reports'],
                    payload=payload,
                    excluded=['PATH', 'shortcuts', 'uninstall registry entry'],
                    installed_bundle=json.loads(result.read_text(encoding='utf-8')))
        Path(output).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('installer')
    parser.add_argument('--output', default='installer-check.json')
    args = parser.parse_args()
    check(args.installer, args.output)
