"""Only synthetic release responses. The normal test suite never needs GitHub."""
from io import BytesIO
import json
from pathlib import Path
import threading
from urllib.error import HTTPError, URLError

import pytest

from aibox import __version__
from aibox.cli.__main__ import main
from aibox.core import updates


def release(version='4.10.0', **changes):
    tag = 'v' + version
    filenames = [f'aibox-Setup-{version}-Windows-x64.exe', f'aibox-{version}-Windows.zip',
                 f'aibox-{version}-Linux.tar.gz', f'aibox-skill-{version}.zip']
    data = dict(tag_name=tag, draft=False, prerelease=False, body='新增串口工具\n• 功能',
                published_at='2026-12-25T15:45:27Z', html_url='https://example.invalid/',
                assets=[dict(state='uploaded', name=name, size=1024,
                             browser_download_url=f'{updates.RELEASES}/download/{tag}/{name}')
                        for name in filenames])
    return dict(data, **changes)


@pytest.mark.parametrize('tag,expected', [
    ('v4.10.0', 'available'), ('V5.0.0', 'available'), ('4.9.1', 'available'),
    ('4.9.0', 'current'), ('v4.8.99', 'ahead'), ('v3.45.3', 'ahead')])
def test_release_version_comparison_uses_numeric_components(tag, expected):
    result = updates.describe(release(tag_name=tag), '4.9.0')
    assert result['status'] == expected
    assert result['update_available'] == (expected == 'available')
    assert result['latest'] == tag.lstrip('vV')
    assert result['release_url'] == 'https://github.com/YIKL-Study/aibox/releases/tag/' + tag
    assert result['published_at'] == '2026-12-25T15:45:27Z'
    assert '新增串口工具' in result['notes']


@pytest.mark.parametrize('tag', [None, 123, 'v1.0', 'v4.10.0-rc1', 'v1.0.0?x', 'v01.2.3', 'v1.0.0/../',
                                 'v1.0.0\n', 'v５.0.0', '1' * 1000 + '.0.0'])
def test_malformed_tags_cannot_form_download_links(tag):
    with pytest.raises(updates.UpdateError):
        updates.describe(release(tag_name=tag), '4.9.0')


@pytest.mark.parametrize('bad', [{'draft':True}, {'prerelease':True}, {'draft':0}, {'prerelease':'false'},
                                 {'body':[]}, {'assets':'bad'}, {'published_at':'2026-02-30T11:00:00Z'},
                                 {'published_at':None}, {'published_at':'2026-01-04'}])
def test_only_published_stable_metadata_is_accepted(bad):
    with pytest.raises(updates.UpdateError):
        updates.describe(release(**bad), '4.9.0')


def test_release_notes_untrusted_links_and_asset_names():
    doc = release(body='\x1b[31m<img src="file:///example">\u202e\n' + 'A'*30000)
    result = updates.describe(doc, '4.9.0')
    assert result['notes_truncated'] and len(result['notes']) <= updates.MAX_NOTES
    assert '\x1b' not in result['notes'] and '\u202e' not in result['notes']
    assert len(result['downloads']) == 4
    assets = doc['assets']
    assets[0]['browser_download_url'] = 'https://example.invalid/unsafe'
    assets[1]['state'] = 'new'
    assets[2]['size'] = 0
    assets[3]['browser_download_url'] += '?token=demo'
    assets.extend([None, {}, dict(assets[0], name='extra.bin'), dict(assets[0], name=['unknown'])])
    result = updates.describe(doc, '4.9.0')
    assert not result['downloads'] and 'example.invalid' not in json.dumps(result)
    assert updates.describe(release(body=None), '4.9.0')['notes'] == ''


class Reply(BytesIO):
    status = 200
    def __init__(self, data):
        super().__init__(data)
        self.headers = {}

    def geturl(self):
        return updates.API


def mock_response(monkeypatch, reply):
    calls = []
    class Opener:
        def open(self, request, timeout):
            calls.append((request, timeout))
            if isinstance(reply, Exception):
                raise reply
            return reply

    def build(handler):
        assert handler.redirect_request(None, None, 302, '', {}, 'https://example.invalid/') is None
        return Opener()
    monkeypatch.setattr(updates, 'build_opener', build)
    return calls


def test_manual_request_is_anonymous_and_does_not_follow_redirects(monkeypatch):
    response = Reply(json.dumps(release()).encode())
    calls = mock_response(monkeypatch, response)
    assert updates.fetch()['tag_name'] == 'v4.10.0'
    assert len(calls) == 1 and response.closed
    request, timeout = calls[0]
    assert request.full_url == 'https://api.github.com/repos/YIKL-Study/aibox/releases/latest'
    assert request.get_method() == 'GET' and 0 < timeout <= 15 and not request.data
    assert not request.has_header('Authorization') and not request.has_header('Cookie')
    assert request.get_header('Accept') == 'application/vnd.github+json'


@pytest.mark.parametrize('status,code', [(404, None), (403, 'forbidden'), (429, 'limited'),
                                         (503, 'http'), (302, 'http')])
def test_http_errors_are_distinct_from_up_to_date(monkeypatch, status, code):
    error = HTTPError(updates.API, status, 'message', {}, BytesIO(b'private message'))
    calls = mock_response(monkeypatch, error)
    if code:
        with pytest.raises(updates.UpdateError) as info:
            updates.fetch()
        assert info.value.code == code and 'private message' not in str(info.value)
    else:
        result = updates.describe(updates.fetch(), '4.9.0')
        assert result['status'] == 'unpublished'
        assert result['latest'] is None and not result['update_available'] and not result['downloads']
    assert len(calls) == 1 and error.closed


@pytest.mark.parametrize('status,headers,details,fragment', [
    (403, {'x-ratelimit-remaining': '0', 'x-ratelimit-reset': '1798761600'},
     {'rate_limit_reset': 1798761600}, '2027-01-01 00:00:00 UTC'),
    (429, {'retry-after': '120'}, {'retry_after': 120}, '120 秒'),
    (403, {'retry-after': '60'}, {'retry_after': 60}, '60 秒'),
    (429, {'retry-after': 'private content'}, {}, '触发限流'),
])
def test_rate_limit_metadata_reaches_cli_without_retry(monkeypatch, capsys, status, headers, details, fragment):
    calls = mock_response(monkeypatch, HTTPError(updates.API, status, 'message', headers, BytesIO(b'raw error')))

    def runner(command, **kwargs):
        updates.worker(command[-1])
        return {'status': 'passed'}

    monkeypatch.setattr(updates, 'run_process', runner)
    assert main(['update', 'check']) == 1
    result = json.loads(capsys.readouterr().out)
    assert result['code'] == 'limited' and result['release_url'] == updates.RELEASES
    assert fragment in result['message'] and 'raw error' not in result['message']
    assert {key: result[key] for key in ('retry_after', 'rate_limit_reset') if key in result} == details
    assert len(calls) == 1


@pytest.mark.parametrize('payload,code', [(b'{', 'invalid'), (b'[]', 'invalid'), (b'null', 'invalid'),
                                         (b'\xff', 'invalid'), (b' ' * (512*1024 + 1), 'too_large'),
                                         (URLError(TimeoutError()), 'timeout'), (TimeoutError(), 'timeout'),
                                         (URLError('sensitive proxy detail'), 'network')])
def test_invalid_or_failed_request_is_bounded_and_sanitized(monkeypatch, payload, code):
    mock_response(monkeypatch, Reply(payload) if isinstance(payload, bytes) else payload)
    with pytest.raises(updates.UpdateError) as info:
        updates.fetch()
    assert info.value.code == code and 'sensitive' not in str(info.value)


def test_only_explicit_update_check_uses_network(monkeypatch, capsys):
    calls = []
    def runner(command, **kwargs):
        calls.append(command)
        assert kwargs['timeout'] == 9
        assert not Path(command[-1]).exists()
        assert updates.worker(command[-1]) == 0
        return dict(status='passed')
    monkeypatch.setattr(updates, 'run_process', runner)
    monkeypatch.setattr(updates, 'fetch', lambda: release('8.0.0'))
    with pytest.raises(SystemExit) as exit_info:
        main(['--version'])
    assert exit_info.value.code == 0 and __version__ in capsys.readouterr().out
    assert not calls
    assert main(['update', 'check', '--timeout', '9']) == 0
    data = json.loads(capsys.readouterr().out)
    assert data['current'] == __version__ and data['update_available']
    assert not Path(calls[-1][-1]).exists()
    assert len(calls) == 1 and data['latest'] == '8.0.0'


def test_cancel_timeout_and_network_error_do_not_retry(monkeypatch, capsys):
    stop = threading.Event()
    stop.set()
    calls = []
    def runner(*a, **k):
        calls.append(1)
        return {'status':'timeout'}
    monkeypatch.setattr(updates, 'run_process', runner)
    with pytest.raises(ValueError, match='取消'):
        updates.check(cancel=stop)
    for bad in [0, -1, 100000, True, '42']:
        with pytest.raises(ValueError):
            updates.check(timeout=bad)
    assert not calls
    assert main(['update','check']) == 1
    assert len(calls) == 1
    assert json.loads(capsys.readouterr().out)['code'] == 'timeout'


def test_about_is_offline_until_clicked_and_displays_plain_text(qtbot, monkeypatch):
    from PySide6.QtGui import QDesktopServices
    from aibox.ui.updates import AboutDialog
    calls, opened = [], []
    responses = [
        updates.describe(release(body='<a href="file:///example">Note</a>'), '4.9.0'),
        updates.describe(release('4.9.0'), '4.9.0'),
        updates.describe(None, '4.9.0'),
        updates.UpdateError('network'),
    ]

    def check(*, cancel):
        calls.append(cancel)
        reply = responses.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(updates, 'check', check)
    monkeypatch.setattr(QDesktopServices, 'openUrl', lambda url: opened.append(url.toString()) or True)
    dialog = AboutDialog()
    qtbot.addWidget(dialog)
    dialog.show()
    panel = dialog.panel
    assert not calls and not opened and not panel.open_page.isVisible()
    panel.button.click()
    qtbot.waitUntil(lambda: not panel.active)
    assert '4.10.0' in panel.status.text() and '2026-12-25' in panel.detail.text()
    assert '<a href=' in panel.notes.toPlainText()
    assert 'Windows' in panel.detail.text() and panel.open_page.isVisible() and not opened
    panel.open_page.click()
    assert opened == [updates.RELEASES + '/tag/v4.10.0']
    for expected in ('最新正式版', '未找到', '网络'):
        panel.button.click()
        qtbot.waitUntil(lambda: not panel.active)
        assert expected in panel.status.text()
    assert len(calls) == 4 and len(opened) == 1
    assert not panel.notes.isVisible() and panel.open_page.isVisible()
    panel.open_page.click()
    assert opened[-1] == updates.RELEASES
    dialog.close()


def test_about_cancel_and_close_discard_late_results(qtbot, monkeypatch):
    from aibox.ui.updates import AboutDialog
    calls = []
    def blocked(*, cancel):
        calls.append(cancel)
        cancel.wait(5)
        return updates.describe(release('9.0.0'), '4.9.0')

    monkeypatch.setattr(updates, 'check', blocked)
    dialog = AboutDialog()
    qtbot.addWidget(dialog)
    dialog.show()
    panel = dialog.panel
    panel.button.click()
    qtbot.waitUntil(lambda: len(calls) == 1)
    assert panel.active and not panel.button.isEnabled()
    panel.cancel_button.click()
    qtbot.waitUntil(lambda: not panel.active)
    assert '取消' in panel.status.text() and not panel.open_page.isVisible()
    panel.button.click()
    qtbot.waitUntil(lambda: len(calls) == 2)
    dialog.reject()
    assert calls[1].is_set()
    qtbot.waitUntil(lambda: not panel._thread.is_alive())
    assert not panel.open_page.isVisible()


def test_frozen_worker_returns_sanitized_errors_and_never_starts_gui(tmp_path, monkeypatch):
    from aibox.entrypoint import main as entry
    monkeypatch.setattr(updates, 'fetch', lambda: (_ for _ in ()).throw(updates.UpdateError('limited')))
    out = tmp_path / 'error.json'
    assert entry(['--aibox-update-worker', str(out)]) == 0
    assert json.loads(out.read_text('utf8')) == dict(error='limited')
    with pytest.raises(FileExistsError):
        entry(['--aibox-update-worker', str(out)])


def test_update_does_not_create_a_device_activity(monkeypatch, tmp_path, capsys):
    from aibox.cli import activity
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(activity, 'Activity', lambda *a, **k: pytest.fail('device activity created'))
    monkeypatch.setattr(updates, 'check', lambda **kw: updates.describe(None))
    assert main(['update', 'check']) == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'unpublished'
    assert not list(tmp_path.iterdir())


def test_cancelled_worker_discards_a_late_success(monkeypatch):
    cancel = threading.Event()
    outputs = []
    def runner(args, **kwargs):
        output = Path(args[-1])
        outputs.append(output)
        output.write_text(json.dumps({'release': release()}), encoding='utf8')
        kwargs['cancel'].set()
        return dict(status='passed')
    monkeypatch.setattr(updates, 'run_process', runner)
    with pytest.raises(ValueError, match='取消'):
        updates.check(cancel=cancel)
    assert len(outputs) == 1 and not outputs[0].parent.exists()


@pytest.mark.parametrize('contents,expected', [('null', 'worker'), ('invalid JSON', 'worker'), ('{}', 'worker'),
                                                ('{"error":"limited"}', 'limited'), ('{"release":{}}', 'invalid')])
def test_invalid_or_limited_worker_reply_cannot_look_current(monkeypatch, contents, expected):
    def runner(args, **kw):
        Path(args[-1]).write_text(contents, encoding='utf8')
        return dict(status='passed')
    monkeypatch.setattr(updates, 'run_process', runner)
    with pytest.raises(updates.UpdateError) as error:
        updates.check()
    assert error.value.code == expected


def test_rejection_on_unexpected_response_address(monkeypatch):
    response = Reply(json.dumps(release()).encode())
    response.geturl = lambda: 'https://example.invalid/releases/latest'
    mock_response(monkeypatch, response)
    with pytest.raises(updates.UpdateError) as error:
        updates.fetch()
    assert error.value.code == 'http' and response.closed


def test_sidebar_shows_version_separately_from_update_tooltip(qtbot, monkeypatch):
    from aibox.ui.main_window import MainWindow
    monkeypatch.setattr(updates, 'check', lambda **kwargs: pytest.fail('navigation must be offline'))
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    shell = win.toolbox
    button = shell.rail_buttons['about']
    for collapsed in (False, True, False):
        shell.set_collapsed(collapsed)
        assert '检查更新' in button.toolTip()
        assert __version__ in button.accessibleName()
        assert button.text() == ('' if collapsed else button.accessibleName())
    win.close()
