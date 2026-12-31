"""A manual, read-only check of the project's public GitHub release metadata."""
from datetime import datetime, timezone
from http.client import HTTPException
import json
from pathlib import Path
import re
import sys
import tempfile
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, HTTPRedirectHandler, Request

from aibox import __version__
from aibox.core.process_tools import cancelled, run_process


REPOSITORY = 'YIKL-Study/aibox'
API = f'https://api.github.com/repos/{REPOSITORY}/releases/latest'
RELEASES = f'https://github.com/{REPOSITORY}/releases'
MAX_RESPONSE = 512 * 1024
MAX_NOTES = 16384
MAX_INSTALLER = 1024 ** 3
MAX_CHECKSUM = 1024
SHA256 = re.compile(r'[0-9a-fA-F]{64}')
_VERSION = re.compile(r'[vV]?((?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2})')

_ERRORS = {
    'timeout': '检查更新超时，请检查网络后重试。',
    'limited': 'GitHub 更新查询触发限流，请稍后再试，或直接打开 Releases 页面。',
    'forbidden': '更新接口返回 HTTP 403，访问被拒绝。请检查网络或代理，也可以直接打开 Releases 页面。',
    'network': '无法连接 GitHub，请检查网络、代理或系统证书。',
    'http': 'GitHub 没有返回可用的更新信息，请稍后再试。',
    'invalid': '更新信息格式无效，无法确认最新正式版。',
    'too_large': '更新信息超过 512 KiB，已停止读取。',
    'worker': '更新检查进程未正常完成。',
}


class UpdateError(ValueError):
    def __init__(self, code, *, retry_after=None, rate_limit_reset=None):
        self.code = code if code in _ERRORS else 'worker'
        self.details = {}
        message = _ERRORS[self.code]
        if self.code == 'limited':
            if type(retry_after) is int and 0 < retry_after <= 86400:
                self.details['retry_after'] = retry_after
                message = f'GitHub 更新查询触发限流，请至少等待 {retry_after} 秒，或直接打开 Releases 页面。'
            elif type(rate_limit_reset) is int and 0 < rate_limit_reset <= 4102444800:
                self.details['rate_limit_reset'] = rate_limit_reset
                reset = datetime.fromtimestamp(rate_limit_reset, timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
                message = f'GitHub 更新查询额度已用完，请在 {reset} UTC 后再试，或直接打开 Releases 页面。'
        super().__init__(message)


def _header_seconds(value):
    return int(value) if isinstance(value, str) and re.fullmatch(r'[0-9]{1,10}', value) else None


def _http_error(status, headers):
    retry_after = _header_seconds(headers.get('retry-after'))
    exhausted = headers.get('x-ratelimit-remaining') == '0'
    if status == 429 or (status == 403 and (exhausted or retry_after)):
        reset = _header_seconds(headers.get('x-ratelimit-reset')) if exhausted else None
        return UpdateError('limited', retry_after=retry_after, rate_limit_reset=reset)
    return UpdateError('forbidden' if status == 403 else 'http')


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch():
    """Retrieve one bounded response. Never load user credentials or visit release URLs."""
    request = Request(API, headers={'Accept': 'application/vnd.github+json',
                                    'User-Agent': 'aibox-manual-check'})
    try:
        with build_opener(_NoRedirect()).open(request, timeout=10) as reply:
            if reply.status != 200 or reply.geturl() != API:
                raise UpdateError('http')
            data = reply.read(MAX_RESPONSE + 1)
    except HTTPError as exc:
        exc.close()
        if exc.code == 404:
            return None
        raise _http_error(exc.code, exc.headers or {}) from None
    except (URLError, OSError, HTTPException) as exc:
        timed_out = isinstance(getattr(exc, 'reason', exc), TimeoutError)
        raise UpdateError('timeout' if timed_out else 'network') from None
    if len(data) > MAX_RESPONSE:
        raise UpdateError('too_large')
    try:
        document = json.loads(data.decode('utf-8'))
    except (ValueError, RecursionError):
        raise UpdateError('invalid') from None
    if not isinstance(document, dict):
        raise UpdateError('invalid')
    return document


def _version(value):
    match = _VERSION.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise UpdateError('invalid')
    return match[1], tuple(int(n) for n in match[1].split('.'))


def _downloads(assets, tag, version):
    if not isinstance(assets, list):
        raise UpdateError('invalid')
    known = {
        f'aibox-Setup-{version}-Windows-x64.exe': 'Windows x64 安装包',
        f'aibox-{version}-Windows.zip': 'Windows 便携包',
        f'aibox-{version}-Linux.tar.gz': 'Linux 便携包',
        f'aibox-skill-{version}.zip': 'AI Skill',
    }
    found = {}
    for item in assets:
        if not isinstance(item, dict) or item.get('state') != 'uploaded':
            continue
        name, size = item.get('name'), item.get('size')
        if not isinstance(name, str) or name not in known or type(size) is not int or size <= 0:
            continue
        url = f'{RELEASES}/download/{tag}/{name}'
        if item.get('browser_download_url') == url:
            found[name] = dict(label=known[name], name=name, bytes=size, url=url)
    return [found[name] for name in known if name in found]


def _installer(assets, tag, version):
    name = f'aibox-Setup-{version}-Windows-x64.exe'
    url = f'{RELEASES}/download/{tag}/{name}'

    def matching(filename, limit):
        rows = [item for item in assets if isinstance(item, dict) and item.get('name') == filename]
        if len(rows) != 1:
            return None
        item = rows[0]
        if (item.get('state') == 'uploaded' and type(item.get('size')) is int
                and 0 < item['size'] <= limit
                and item.get('browser_download_url') == f'{RELEASES}/download/{tag}/{filename}'):
            return item
        return None

    binary = matching(name, MAX_INSTALLER)
    if binary is None:
        return None
    info = dict(tag=tag, name=name, url=url, bytes=binary['size'])
    digest = binary.get('digest')
    if isinstance(digest, str) and digest.startswith('sha256:') and SHA256.fullmatch(digest[7:]):
        return dict(info, sha256=digest[7:].lower())
    if matching(name + '.sha256', MAX_CHECKSUM):
        return dict(info, checksum_url=url + '.sha256')
    return None


def describe(doc, current=__version__):
    """Ignore remote HTML and generate the release page from a validated stable tag."""
    current, local = _version(current)
    if doc is None:
        return dict(status='unpublished', current=current, latest=None, update_available=False,
                    message='未找到公开的正式版。仓库可能尚未发布安装包。',
                    release_url=RELEASES, downloads=[], published_at=None, notes='', notes_truncated=False)
    if not isinstance(doc, dict) or doc.get('draft') is not False or doc.get('prerelease') is not False:
        raise UpdateError('invalid')
    tag = doc.get('tag_name')
    latest, remote = _version(tag)
    stamp = doc.get('published_at')
    body = doc.get('body')
    if body is None:
        body = ''
    if not isinstance(stamp, str) or not isinstance(body, str):
        raise UpdateError('invalid')
    try:
        if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z', stamp):
            raise ValueError
        datetime.strptime(stamp, '%Y-%m-%dT%H:%M:%SZ')
    except ValueError:
        raise UpdateError('invalid') from None
    if remote > local:
        status, message = 'available', f'发现新版本 {latest}'
    elif remote == local:
        status, message = 'current', '已是最新正式版'
    else:
        status, message = 'ahead', f'当前版本高于已发布的 {latest}，无需降级。'
    body = body.replace('\r\n', '\n').replace('\r', '\n')
    notes = ''.join(c for c in body[:MAX_NOTES] if c.isprintable() or c in '\n\t')
    assets = doc.get('assets', [])
    result = dict(status=status, current=current, latest=latest, tag=tag, update_available=remote > local,
                  message=message, release_url=f'{RELEASES}/tag/{tag}', published_at=stamp,
                  downloads=_downloads(assets, tag, latest), notes=notes, notes_truncated=len(body) > MAX_NOTES)
    if remote > local and (installer := _installer(assets, tag, latest)):
        result['installer'] = installer
    return result


def worker(output):
    """Keep DNS, proxy and TLS waits outside the GUI/CLI process."""
    try:
        data = dict(release=fetch())
    except UpdateError as exc:
        data = dict(error=exc.code, **exc.details)
    with Path(output).open('x', encoding='utf-8') as stream:
        json.dump(data, stream, separators=(',', ':'))
    return 0


def check(*, timeout=15, cancel=None):
    """Manual entry only. The deadline includes process startup and DNS lookup."""
    cancelled(cancel)
    if type(timeout) is not int or not 1 <= timeout <= 60:
        raise ValueError('更新检查超时须为 1–60 的整数秒')
    with tempfile.TemporaryDirectory(prefix='aibox-update-') as folder:
        output = Path(folder) / 'response.json'
        command = ([sys.executable, '--aibox-update-worker'] if getattr(sys, 'frozen', False)
                   else [sys.executable, '-m', 'aibox.core.updates'])
        execution = run_process(command + [str(output)], timeout=timeout, cancel=cancel,
                                max_output=4096, tail_bytes=4096)
        cancelled(cancel)
        if execution['status'] == 'timeout':
            raise UpdateError('timeout')
        if execution['status'] != 'passed' or not output.is_file() or output.stat().st_size > 4 * MAX_RESPONSE:
            raise UpdateError('worker')
        try:
            parsed = json.loads(output.read_text('utf-8'))
        except (ValueError, RecursionError):
            raise UpdateError('worker') from None
        if not isinstance(parsed, dict):
            raise UpdateError('worker')
        if isinstance(parsed.get('error'), str):
            raise UpdateError(parsed['error'], retry_after=parsed.get('retry_after'),
                              rate_limit_reset=parsed.get('rate_limit_reset'))
        if 'release' not in parsed:
            raise UpdateError('worker')
        return describe(parsed['release'])


if __name__ == '__main__':
    raise SystemExit(worker(sys.argv[1]))
