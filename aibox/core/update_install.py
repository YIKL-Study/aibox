"""Explicit download and verification of the official Windows offline installer."""
import errno
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import platform
import re
import sys
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request

from aibox.core import updates
from aibox.core.process_tools import cancelled, run_process


_CDN_HOSTS = {'release-assets.githubusercontent.com', 'objects.githubusercontent.com',
              'github-releases.githubusercontent.com'}
_CHUNK = 128 * 1024
_MOTW = '[ZoneTransfer]\r\nZoneId=3\r\n'


def supported():
    if sys.platform != 'win32':
        return False
    arch = (os.environ.get('PROCESSOR_ARCHITEW6432') or platform.machine()).casefold()
    return arch in ('amd64', 'x86_64') or (arch == 'arm64' and sys.getwindowsversion().build >= 22000)


def _cdn_url(url):
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == 'https' and parts.netloc in _CDN_HOSTS


class _AssetRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if _cdn_url(newurl):
            return super().redirect_request(req, fp, code, msg, headers, newurl)
        return None


def _validated(installer):
    try:
        if not isinstance(installer, dict):
            raise ValueError
        tag = installer.get('tag')
        version, candidate = updates._version(tag)
        _, current = updates._version(updates.__version__)
        name = f'aibox-Setup-{version}-Windows-x64.exe'
        url = f'{updates.RELEASES}/download/{tag}/{name}'
        size = installer.get('bytes')
        if (candidate <= current or installer.get('name') != name or installer.get('url') != url
                or type(size) is not int or not 0 < size <= updates.MAX_INSTALLER):
            raise ValueError
        digest = installer.get('sha256')
        if not isinstance(digest, str) or not updates.SHA256.fullmatch(digest):
            if installer.get('checksum_url') != url + '.sha256':
                raise ValueError
            digest = None
        return name, url, size, digest.lower() if digest else None
    except ValueError:
        raise ValueError('未找到可校验的 Windows 新版安装包，请在 Releases 页面核对。') from None


def _open_asset(url):
    request = Request(url, headers={'User-Agent': 'aibox-installer-download', 'Accept-Encoding': 'identity'})
    response = build_opener(_AssetRedirect()).open(request, timeout=15)
    final = response.geturl()
    if response.status != 200 or (final != url and not _cdn_url(final)):
        response.close()
        raise ValueError('GitHub 返回了无效的安装包下载响应。')
    return response


def _expected_hash(url, name):
    with _open_asset(url + '.sha256') as response:
        raw = response.read(updates.MAX_CHECKSUM + 1)
    if len(raw) <= updates.MAX_CHECKSUM:
        match = re.fullmatch(rb'([0-9a-fA-F]{64})[ \t]+[*]?' + re.escape(name.encode('ascii')) + rb'\r?\n?', raw)
        if match:
            return match[1].decode('ascii').lower()
    raise ValueError('SHA-256 校验文件格式无效，或文件名与安装包不一致。')


def _transfer(installer, destination):
    name, url, size, expected = _validated(installer)
    if expected is None:
        expected = _expected_hash(url, name)
    received = 0
    digest = hashlib.sha256()
    with _open_asset(url) as response, Path(destination).open('xb') as stream:
        header = response.headers.get('Content-Length')
        if header is not None and header != str(size):
            raise ValueError('安装包大小与发布记录不符。')
        read = getattr(response, 'read1', response.read)
        while received < size:
            chunk = read(min(_CHUNK, size - received))
            if not chunk:
                break
            stream.write(chunk)
            digest.update(chunk)
            received += len(chunk)
        if received != size or response.read(1):
            raise ValueError('安装包大小与发布记录不符。')
    if digest.hexdigest() != expected:
        raise ValueError('安装包 SHA-256 校验失败。')
    return expected


def worker(request, partial, output):
    try:
        installer = json.loads(Path(request).read_text(encoding='utf-8'))
        result = dict(sha256=_transfer(installer, partial))
    except HTTPError as exc:
        exc.close()
        result = dict(error=f'下载请求返回 HTTP {exc.code}，可稍后重试或使用 Releases 页面。')
    except (URLError, HTTPException, TimeoutError):
        result = dict(error='下载连接中断或超时，请检查网络后重试。')
    except OSError:
        result = dict(error='无法保存安装包，请检查文件夹权限和磁盘空间。')
    except ValueError as exc:
        result = dict(error=str(exc))
    Path(output).write_text(json.dumps(result), encoding='utf-8')
    return 0


def _mark_internet(path):
    """Preserve Windows attachment warnings for files saved on streams-capable volumes."""
    if os.name == 'nt':
        try:
            Path(str(path) + ':Zone.Identifier').write_bytes(_MOTW.encode('ascii'))
        except OSError as exc:
            # FAT/exFAT cannot store alternate streams.
            if (getattr(exc, 'winerror', None) not in (1, 50, 123)
                    and exc.errno not in (errno.ENOENT, errno.EINVAL, errno.ENOTSUP)):
                raise


def download(installer, directory, *, cancel=None, progress=None):
    name, _, size, expected = _validated(installer)
    destination = Path(directory).resolve() / name
    cancelled(cancel)
    if destination.exists() or destination.is_symlink():
        raise ValueError('安装包已存在，请选择其他文件夹或移走已有文件。')
    with tempfile.TemporaryDirectory(prefix='.aibox-download-', dir=destination.parent) as staging:
        request, partial, output = [Path(staging) / filename for filename in ('request.json', 'installer.part', 'result.json')]
        request.write_text(json.dumps(installer), encoding='utf-8')
        command = ([sys.executable, '--aibox-download-worker'] if getattr(sys, 'frozen', False)
                   else [sys.executable, '-m', 'aibox.core.update_install'])

        last_report = 0

        def report():
            nonlocal last_report
            if partial.is_file():
                received = min(partial.stat().st_size, size)
                if received != last_report:
                    last_report = received
                    progress(received, size)

        execution = run_process(command + [str(path) for path in (request, partial, output)],
                                timeout=1800, cancel=cancel, on_tick=report if progress else None,
                                max_output=4096, tail_bytes=1024)
        cancelled(cancel)
        if execution['status'] == 'timeout':
            raise ValueError('安装包下载超时，请重试。')
        if execution['status'] != 'passed' or not output.is_file() or output.stat().st_size > 4096:
            raise ValueError('下载进程未正常完成。')
        result = json.loads(output.read_text(encoding='utf-8'))
        if not isinstance(result, dict):
            raise ValueError('下载进程返回无效结果。')
        if 'error' in result:
            raise ValueError(result['error'])
        digest = result.get('sha256', '')
        if (not isinstance(digest, str) or not updates.SHA256.fullmatch(digest)
                or expected is not None and digest != expected
                or not partial.is_file() or partial.stat().st_size != size):
            raise ValueError('安装包未完成 SHA-256 校验。')
        _mark_internet(partial)
        cancelled(cancel)
        try:
            if os.name == 'nt':
                partial.rename(destination)
            else:
                os.link(partial, destination)
        except FileExistsError:
            raise ValueError('安装包已存在，请选择其他文件夹或移走已有文件。') from None
    if progress and last_report != size:
        progress(size, size)
    return dict(path=str(destination), name=name, bytes=size, sha256=digest)


def verify(saved, cancel=None):
    """Recheck the saved file before launching it, including after choosing Later."""
    path = Path(saved['path'])
    if path.is_symlink() or path.name != saved['name'] or not path.is_file():
        raise ValueError('安装包已移动或无效，请重新下载。')
    with path.open('rb') as stream:
        digest = hashlib.sha256()
        remaining = saved['bytes']
        while remaining > 0:
            cancelled(cancel)
            chunk = stream.read(min(_CHUNK, remaining))
            if not chunk:
                break
            digest.update(chunk)
            remaining -= len(chunk)
        if remaining or stream.read(1) or digest.hexdigest() != saved['sha256']:
            raise ValueError('安装包 SHA-256 校验失败，请重新下载。')


def launch(path):
    if not supported():
        raise ValueError('此系统无法运行 Windows x64 安装包。')
    package = Path(path)
    os.startfile(str(package), 'open', cwd=str(package.parent))


if __name__ == '__main__':
    raise SystemExit(worker(*sys.argv[1:]))
