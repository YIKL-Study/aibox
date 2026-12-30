"""Portable archives keep one runtime, checks and executable permissions."""
import hashlib
import json
import os
from pathlib import Path
import tarfile
import zipfile

import pytest

from tools import build_installer
from tools.package_bundle import build


GUIDES = ('AI使用指南.md', 'quickstart.md', '功能说明.md', '虚拟串口设备.md')


def write_fixture(root, name, text):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


def files(tmp_path, platform):
    bundle, source = tmp_path / 'bundle', tmp_path / 'source'
    bundle.mkdir();source.mkdir()
    suffix = '.exe' if platform == 'Windows' else ''
    for name in ('aibox' + suffix, 'aibox-cli' + suffix):
        path = bundle / name;path.write_bytes(b'entry');path.chmod(0o755)
    node = bundle / '_internal' / 'tools' / 'lvgl' / 'node'
    node.parent.mkdir(parents=True);node.write_bytes(b'shared runtime');node.chmod(0o755)
    (bundle / 'config.json').write_text('user configuration must not ship')
    write_fixture(source, 'README.md', '[入门](docs/quickstart.md) · [开发记录](docs/开发记录/)')
    for guide in GUIDES:
        write_fixture(source, 'docs/' + guide, '[旧说明](开发记录/修复说明.md) · [新版 Skill](../.agents/skills/aibox/SKILL.md)')
    write_fixture(source, 'docs/开发记录/修复说明.md', 'development only')
    write_fixture(source, 'docs/bug-fix.md', 'development only')
    write_fixture(source, 'docs/工具箱版本规划.md', 'development only')
    write_fixture(source, '.agents/skills/aibox/SKILL.md', 'use aibox-cli')
    write_fixture(source, '.agents/skills/aibox/references/interfaces.md', '4.0 CLI')
    write_fixture(source, '.agents/skills/retired/SKILL.md', 'retired instructions')
    write_fixture(source, '.trae/skills/aibox-serial-debug/AIbox-serial-debug.md', 'migration entry')
    write_fixture(source, 'examples/protocol/capture.jsonl', '{}')
    write_fixture(source, 'examples/tasks/smoke.json', '{}')
    check = write_fixture(tmp_path, 'package-check.json', json.dumps({'status': 'passed', 'version': build_installer.__version__}))
    return bundle, source, check


@pytest.mark.parametrize('platform', ['Windows', 'Linux'])
def test_archives_keep_both_entries_shared_runtime_and_no_user_configuration(tmp_path, platform):
    bundle, source, check = files(tmp_path, platform)
    archive = build(bundle, tmp_path / 'out', check, platform=platform, source=source, commit='a' * 40)
    if platform == 'Windows':
        with zipfile.ZipFile(archive) as stream:
            names = stream.namelist()
            assert {'aibox/aibox.exe', 'aibox/aibox-cli.exe'} <= set(names)
            info = json.loads(stream.read('aibox/bundle-info.json'))
            readme = stream.read('aibox/README.md').decode('utf-8')
            guide = stream.read('aibox/docs/quickstart.md').decode('utf-8')
    else:
        with tarfile.open(archive) as stream:
            names = stream.getnames()
            for name in ('aibox/aibox', 'aibox/aibox-cli', 'aibox/_internal/tools/lvgl/node'):
                assert name in names
                if os.name != 'nt':
                    assert stream.getmember(name).mode & 0o111
            info = json.loads(stream.extractfile('aibox/bundle-info.json').read())
            readme = stream.extractfile('aibox/README.md').read().decode('utf-8')
            guide = stream.extractfile('aibox/docs/quickstart.md').read().decode('utf-8')
    assert info['commit'] == 'a' * 40 and info['runtime'] == '_internal'
    assert names.count('aibox/_internal/tools/lvgl/node') == 1
    assert 'aibox/.agents/skills/aibox/SKILL.md' in names and 'aibox/package-check.json' in names
    assert 'aibox/.agents/skills/aibox/references/interfaces.md' in names
    assert {name for name in names if name.startswith('aibox/docs/')} == {'aibox/docs/' + name for name in GUIDES}
    assert not any(name.startswith(('aibox/.trae', 'aibox/.agents/skills/retired')) for name in names)
    assert '[入门](docs/quickstart.md)' in readme
    assert '[新版 Skill](../.agents/skills/aibox/SKILL.md)' in guide
    assert '/tree/' + 'a' * 40 + '/docs/%E5%BC%80%E5%8F%91%E8%AE%B0%E5%BD%95' in readme
    assert '/blob/' + 'a' * 40 + '/docs/%E5%BC%80%E5%8F%91%E8%AE%B0%E5%BD%95/' in guide
    assert '[旧说明](开发记录/修复说明.md)' in (source / 'docs/quickstart.md').read_text(encoding='utf-8')
    assert (source / 'docs/开发记录/修复说明.md').is_file()
    assert (source / '.trae/skills/aibox-serial-debug/AIbox-serial-debug.md').is_file()
    assert 'aibox/config.json' not in names
    assert 'aibox/examples/protocol/capture.jsonl' in names
    checksum = Path(str(archive) + '.sha256').read_text().split()[0]
    assert checksum == hashlib.sha256(archive.read_bytes()).hexdigest()


def test_packaging_requires_passing_frozen_verification(tmp_path):
    bundle, source, check = files(tmp_path, 'Linux')
    check.write_text('{"status":"failed"}')
    with pytest.raises(ValueError, match='passing'):
        build(bundle, tmp_path / 'out', check, platform='Linux', source=source)
    assert not (tmp_path / 'out').exists()


@pytest.mark.parametrize('extra', ['docs/开发记录/bug-fix.md', '.trae/skills/old/SKILL.md', '.agents/skills/old/SKILL.md'])
def test_installer_refuses_release_zip_with_development_material(tmp_path, extra):
    bundle, source, check = files(tmp_path, 'Windows')
    archive = build(bundle, tmp_path / 'out', check, platform='Windows', source=source)
    with zipfile.ZipFile(archive, 'a') as stream:
        if 'aibox/' + extra not in stream.namelist():
            stream.writestr('aibox/' + extra, 'do not install')
    Path(str(archive) + '.sha256').write_text(build_installer.digest(archive), encoding='ascii')

    with pytest.raises(ValueError, match='Rebuild the portable archive'):
        build_installer.build(archive, tmp_path / 'installer', compiler='must-not-run')

    assert not list((tmp_path / 'installer').glob('*.exe'))


def test_installer_passes_only_current_guides_and_skill_to_compiler(tmp_path, monkeypatch):
    bundle, source, check = files(tmp_path, 'Windows')
    archive = build(bundle, tmp_path / 'out', check, platform='Windows', source=source)

    def compile_setup(args, *, check, timeout):
        payload = Path(next(arg.removeprefix('/DPayload=') for arg in args if arg.startswith('/DPayload=')))
        output = Path(next(arg.removeprefix('/DOutput=') for arg in args if arg.startswith('/DOutput=')))
        assert {path.name for path in (payload / 'docs').iterdir()} == set(GUIDES)
        assert (payload / 'examples/tasks/smoke.json').exists()
        assert (payload / '.agents/skills/aibox/references/interfaces.md').exists()
        assert not (payload / '.trae').exists()
        assert (payload / 'installed.flag').exists()
        (output / f'aibox-Setup-{build_installer.__version__}-Windows-x64.exe').write_bytes(b'test installer')

    monkeypatch.setattr(build_installer.subprocess, 'run', compile_setup)
    installer = build_installer.build(archive, tmp_path / 'installer', compiler='test compiler')
    assert installer.read_bytes() == b'test installer'
