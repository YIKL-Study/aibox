"""Archive the two-entry portable bundle, documentation and verified check report."""
import argparse
import hashlib
import json
from pathlib import Path
import posixpath
import re
import shutil
import sys
import tarfile
import tempfile
from urllib.parse import quote, unquote
import zipfile

from aibox import __version__

SOURCE = Path(__file__).resolve().parents[1]
USER_GUIDES = ('docs/AI使用指南.md', 'docs/quickstart.md', 'docs/功能说明.md', 'docs/虚拟串口设备.md')
SUPPORT_DIRS = ('examples', '.agents/skills/aibox')
SUFFIXES = {'.md', '.json', '.jsonl', '.dbc', '.log', '.c', '.h', '.cmake', '.txt'}
REPOSITORY = 'https://github.com/YIKL-Study/aibox'
MARKDOWN_LINK = re.compile(r'(?<=\]\()[^\s)]+(?=\))')


def copy_user_guide(source, root, relative, commit):
    """Keep offline links local and point repository-only references to their source."""
    path = source / relative
    if not path.is_file() or path.is_symlink():
        raise FileNotFoundError(path)

    def redirect_repository_link(match):
        destination = match[0]
        location, separator, fragment = destination.partition('#')
        if ':' in location or location.startswith('/'):
            return destination
        source_path = posixpath.normpath(posixpath.join(posixpath.dirname(relative), unquote(location)))
        if not (source_path in ('docs/开发记录', 'docs/工具箱版本规划.md')
                or source_path.startswith(('docs/开发记录/', '.trae/skills/'))):
            return destination
        view = 'tree' if location.endswith('/') else 'blob'
        return f'{REPOSITORY}/{view}/{commit or "main"}/{quote(source_path)}{separator}{fragment}'

    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding='utf-8')
    target.write_text(MARKDOWN_LINK.sub(redirect_repository_link, text), encoding='utf-8')


def build(bundle, output, check, *, platform=None, commit='', source=SOURCE):
    platform = platform or ('Windows' if sys.platform == 'win32' else 'Linux')
    if platform not in ('Windows', 'Linux'): raise ValueError('Supported bundle platforms: Windows/Linux')
    if commit and not re.fullmatch('[0-9a-f]{40}', commit): raise ValueError('Commit must be a full SHA')
    bundle, output, source, check = map(Path, (bundle, output, source, check))
    report = json.loads(check.read_text(encoding='utf-8'))
    if report.get('status') != 'passed': raise ValueError('A passing frozen bundle check is required')
    suffix = '.exe' if platform == 'Windows' else ''
    output.mkdir(parents=True, exist_ok=True)
    archive = output / ('aibox-' + __version__ + '-' + platform + ('.zip' if platform == 'Windows' else '.tar.gz'))
    if archive.exists() or Path(str(archive) + '.sha256').exists(): raise ValueError('Archive output already exists')
    with tempfile.TemporaryDirectory(prefix='aibox-package-') as temporary:
        root = Path(temporary) / 'aibox'
        root.mkdir()
        # Only runtime entries, never a developer/user config or log directory.
        for name in ('aibox' + suffix, 'aibox-cli' + suffix): shutil.copy2(bundle / name, root / name)
        shutil.copytree(bundle / '_internal', root / '_internal', symlinks=platform == 'Linux')
        for relative in ('README.md', *USER_GUIDES):
            copy_user_guide(source, root, relative, commit)
        shutil.copy2(check, root / 'package-check.json')
        (root / 'bundle-info.json').write_text(json.dumps(dict(version=__version__, platform=platform, commit=commit,
            gui='aibox' + suffix, cli='aibox-cli' + suffix, runtime='_internal'), indent=2), encoding='utf-8')
        for directory in SUPPORT_DIRS:
            for path in sorted((source / directory).rglob('*')):
                relative = path.relative_to(source)
                if path.is_file() and not path.is_symlink() and path.suffix in SUFFIXES and '__pycache__' not in path.parts:
                    target = root / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, target)
        if platform == 'Windows':
            with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as stream:
                for path in sorted(root.rglob('*')):
                    if path.is_file(): stream.write(path, path.relative_to(root.parent).as_posix())
        else:
            # tar preserves executable bits for GUI/CLI and the bundled Node runtime.
            with tarfile.open(archive, 'w:gz') as stream: stream.add(root, arcname='aibox')
    digest = hashlib.sha256()
    with archive.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''): digest.update(chunk)
    Path(str(archive) + '.sha256').write_text(digest.hexdigest() + '  ' + archive.name + '\n', encoding='utf-8')
    return archive


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle')
    parser.add_argument('--output', default='.')
    parser.add_argument('--check', default='package-check.json')
    parser.add_argument('--commit', default='')
    args = parser.parse_args()
    print(build(args.bundle, args.output, args.check, commit=args.commit))
