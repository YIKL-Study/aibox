"""Compile a per-user offline installer from a validated Windows release ZIP."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile

from aibox import __version__
from tools.package_bundle import USER_GUIDES

ROOT = Path(__file__).resolve().parents[1]


def find_compiler():
    candidates = [
        os.environ.get('ISCC'), shutil.which('ISCC.exe'),
        ROOT / 'build/installer-tools/compiler/tools/ISCC.exe',
        Path(os.environ.get('ProgramFiles(x86)', 'C:/Program Files (x86)')) / 'Inno Setup 6/ISCC.exe',
        Path(os.environ.get('LOCALAPPDATA', '.')) / 'Programs/Inno Setup 6/ISCC.exe',
    ]
    for path in candidates:
        if path and Path(path).is_file():
            return Path(path).resolve()
    raise FileNotFoundError('Install Inno Setup 6.7 or set ISCC to the full path of ISCC.exe')


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def check_user_material(payload):
    guides = {path.relative_to(payload).as_posix() for path in (payload / 'docs').rglob('*') if path.is_file()}
    skill_dirs = {path.name for path in (payload / '.agents' / 'skills').iterdir()}
    if guides != set(USER_GUIDES) or skill_dirs != {'aibox'} or (payload / '.trae').exists():
        raise ValueError('Expected only current user guides and the aibox Skill. Rebuild the portable archive.')


def build(archive, output, compiler=None):
    archive = Path(archive).resolve()
    if digest(archive) != Path(str(archive) + '.sha256').read_text(encoding='ascii').split()[0]:
        raise ValueError('Release ZIP checksum mismatch')
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    name = f'aibox-Setup-{__version__}-Windows-x64.exe'
    target = output / name
    checksum = Path(str(target) + '.sha256')
    if target.exists() or checksum.exists():
        raise FileExistsError('Choose a fresh output directory')
    with tempfile.TemporaryDirectory(prefix='aibox-setup-') as temp:
        payload = Path(temp) / 'aibox'
        with zipfile.ZipFile(archive) as z:
            z.extractall(temp)
        info = json.loads((payload / 'bundle-info.json').read_text(encoding='utf-8'))
        check = json.loads((payload / 'package-check.json').read_text(encoding='utf-8'))
        if (info['platform'] != 'Windows' or info['version'] != __version__
                or check.get('version') != __version__ or check.get('status') != 'passed'):
            raise ValueError('Expected a matching, verified Windows release bundle')
        for required in ('aibox.exe', 'aibox-cli.exe', '_internal', 'docs/AI使用指南.md',
                         '.agents/skills/aibox/SKILL.md', 'examples/tasks/smoke.json',
                         'examples/protocol/capture.jsonl'):
            if not (payload / required).exists():
                raise FileNotFoundError(required)
        if any((payload / f).exists() for f in ('logs', 'config.json', 'install.json', 'installed.flag')):
            raise ValueError('Unexpected local state in portable release')
        check_user_material(payload)
        (payload / 'installed.flag').write_text(__version__ + '\n', encoding='ascii')
        subprocess.run([compiler or find_compiler(), '/Q', '/DAppVersion=' + __version__,
                        '/DPayload=' + str(payload), '/DOutput=' + temp,
                        ROOT / 'tools/installer/aibox.iss'], check=True, timeout=900)
        shutil.copyfile(Path(temp) / name, target)
    checksum.write_text(digest(target) + '  ' + name + '\n', encoding='ascii')
    return target


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive')
    parser.add_argument('--output', default='artifacts')
    parser.add_argument('--compiler', type=Path)
    args = parser.parse_args()
    print(build(args.archive, args.output, args.compiler))
