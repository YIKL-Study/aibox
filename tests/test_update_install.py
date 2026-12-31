import hashlib
from io import BytesIO
import json
from pathlib import Path
import os
import sys
import threading

import pytest

from aibox.core import updates
from tests.test_updates import release


VERSION = '5.1.0'
NAME = f'aibox-Setup-{VERSION}-Windows-x64.exe'
URL = f'{updates.RELEASES}/download/v{VERSION}/{NAME}'
CONTENT = b'MZ' + b'synthetic installer' * 20000
SHA256 = hashlib.sha256(CONTENT).hexdigest()


def metadata(*, digest=True, sidecar=False):
    doc = release(VERSION)
    asset = doc['assets'][0]
    asset['size'] = len(CONTENT)
    if digest:
        asset['digest'] = f'sha256:{SHA256}'
    if sidecar:
        doc['assets'].append(dict(name=NAME + '.sha256', size=64 + 2 + len(NAME) + 1,
                                  state='uploaded', browser_download_url=URL + '.sha256'))
    return doc


def test_latest_metadata_only_offers_a_verified_new_windows_installer():
    result = updates.describe(metadata())
    assert result['installer']['url'] == URL and result['installer']['sha256'] == SHA256
    assert updates.describe(metadata(), VERSION).get('installer') is None
    assert updates.describe(metadata(digest=False)).get('installer') is None
    doc = metadata(digest=False, sidecar=True)
    assert updates.describe(doc)['installer']['checksum_url'] == URL + '.sha256'
    doc['assets'][-1]['browser_download_url'] = 'https://example.invalid/' + NAME + '.sha256'
    assert updates.describe(doc).get('installer') is None
    doc = metadata()
    doc['assets'].append(doc['assets'][0].copy())
    assert updates.describe(doc).get('installer') is None


class Reply(BytesIO):
    status = 200

    def __init__(self, payload, url):
        super().__init__(payload)
        self.url = url
        self.headers = {'Content-Length': str(len(payload))}

    def geturl(self):
        return self.url


def mock_transport(monkeypatch, payloads):
    from aibox.core import update_install
    urls = []

    class Opener:
        def open(self, request, timeout):
            url = request.full_url
            urls.append(url)
            assert not request.has_header('Authorization') and not request.has_header('Cookie')
            return Reply(payloads[url], url)

    monkeypatch.setattr(update_install, 'build_opener', lambda *handlers: Opener())
    return urls


@pytest.mark.parametrize('with_digest', [True, False])
def test_download_checks_digest_reports_progress_and_publishes_once(monkeypatch, tmp_path, with_digest):
    from aibox.core import update_install
    installer = updates.describe(metadata(digest=with_digest, sidecar=not with_digest))['installer']
    sidecar = f'{SHA256}  {NAME}\n'.encode()
    urls = mock_transport(monkeypatch, {URL: CONTENT, URL + '.sha256': sidecar})
    progress = []

    def run(argv, **kwargs):
        kwargs['on_tick']()
        update_install.worker(*argv[-3:])
        kwargs['on_tick']()
        return {'status': 'passed'}

    monkeypatch.setattr(update_install, 'run_process', run)
    saved = update_install.download(installer, tmp_path, progress=lambda *args: progress.append(args))
    assert Path(saved['path']).read_bytes() == CONTENT
    assert saved['sha256'] == SHA256 and saved['name'] == NAME
    assert (len(CONTENT), len(CONTENT)) in progress
    assert urls == ([URL] if with_digest else [URL + '.sha256', URL])
    assert list(tmp_path.iterdir()) == [tmp_path / NAME]
    update_install.verify(saved)
    (tmp_path / NAME).write_bytes(CONTENT[:-1] + b'!')
    with pytest.raises(ValueError, match='SHA-256'):
        update_install.verify(saved)
    with pytest.raises(ValueError, match='已存在'):
        update_install.download(installer, tmp_path)
    assert (tmp_path / NAME).read_bytes().endswith(b'!')


@pytest.mark.parametrize('scenario', ['mismatch', 'short', 'cancel', 'checksum_name', 'publish_race'])
def test_failed_download_leaves_no_executable_or_staging_file(monkeypatch, tmp_path, scenario):
    from aibox.core import update_install
    installer = updates.describe(metadata(digest=scenario != 'checksum_name',
                                          sidecar=scenario == 'checksum_name'))['installer']
    payload = {'mismatch': CONTENT[:-1] + b'!', 'short': CONTENT[:-1]}.get(scenario, CONTENT)
    mock_transport(monkeypatch, {URL: payload, URL + '.sha256': f'{SHA256}  wrong.exe\n'.encode()})
    stop = threading.Event()

    def run(argv, **kwargs):
        if scenario == 'cancel':
            Path(argv[-2]).write_bytes(CONTENT[:12])
            stop.set()
            return {'status': 'cancelled'}
        update_install.worker(*argv[-3:])
        if scenario == 'publish_race':
            (tmp_path / NAME).write_bytes(b'keep this existing file')
        return {'status': 'passed'}

    monkeypatch.setattr(update_install, 'run_process', run)
    with pytest.raises(ValueError, match='校验|大小|取消|已存在'):
        update_install.download(installer, tmp_path, cancel=stop)
    if scenario == 'publish_race':
        assert (tmp_path / NAME).read_bytes() == b'keep this existing file'
        assert list(tmp_path.iterdir()) == [tmp_path / NAME]
    else:
        assert not list(tmp_path.iterdir())


def test_asset_redirects_are_restricted_to_github_download_cdn():
    from aibox.core import update_install
    from urllib.request import Request

    handler = update_install._AssetRedirect()
    request = Request(URL)
    good = 'https://release-assets.githubusercontent.com/github-production-release-asset/test?signature=x'
    redirected = handler.redirect_request(request, None, 302, '', {}, good)
    assert redirected.full_url == good
    for bad in ('http://release-assets.githubusercontent.com/abc', 'https://example.invalid/abc',
                'https://release-assets.githubusercontent.com.example.invalid/abc',
                'https://user@release-assets.githubusercontent.com/abc', 'https://github.com/login',
                'https://[invalid'):
        assert handler.redirect_request(request, None, 302, '', {}, bad) is None


def test_frozen_download_switch_dispatches_without_starting_the_gui(tmp_path):
    from aibox.entrypoint import main

    request, partial, output = (tmp_path / name for name in ('request.json', 'installer.part', 'result.json'))
    request.write_text('{}', encoding='utf-8')
    assert main(['--aibox-download-worker', str(request), str(partial), str(output)]) == 0
    assert '未找到可校验' in json.loads(output.read_text('utf-8'))['error']
    assert not partial.exists()


def test_process_progress_can_report_file_size_without_worker_stdout(tmp_path):
    from aibox.core.process_tools import run_process

    stage = tmp_path / 'installer.part'
    counts = []
    child = ('import sys,time; from pathlib import Path; '
             'Path(sys.argv[1]).write_bytes(b"x"*1024); time.sleep(.6)')
    result = run_process([sys.executable, '-c', child, str(stage)], timeout=10,
                         on_tick=lambda: counts.append(stage.stat().st_size) if stage.exists() else None)
    assert result['status'] == 'passed' and not result['output']
    assert 1024 in counts


@pytest.mark.skipif(os.name != 'nt', reason='Windows attachment zone metadata')
def test_verified_download_files_can_keep_the_windows_internet_zone(tmp_path):
    from aibox.core import update_install

    partial = tmp_path / 'installer.part'
    partial.touch()
    update_install._mark_internet(partial)
    final = partial.rename(tmp_path / NAME)
    zone = Path(str(final) + ':Zone.Identifier')
    if not zone.exists():
        pytest.skip('Test volume does not provide alternate data streams')
    assert 'ZoneId=3' in zone.read_text('ascii')


def test_verify_rejects_modified_file_without_running_installer(qtbot, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QMessageBox
    from aibox.core import update_install
    from aibox.ui.updates import UpdatePanel

    panel = UpdatePanel(None)
    qtbot.addWidget(panel)
    path = tmp_path / NAME
    path.write_bytes(CONTENT[:-1] + b'!')
    panel._saved = dict(path=str(path), name=NAME, bytes=len(CONTENT), sha256=SHA256)
    installed = []
    monkeypatch.setattr(update_install, 'launch', installed.append)
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.Yes)
    panel.confirm_install()
    qtbot.waitUntil(lambda: not panel.active)
    assert not installed
    assert 'SHA-256 校验失败' in panel.status.text()


def test_download_progress_and_cancel_do_not_prompt_for_install(qtbot, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    from aibox.core import update_install
    from aibox.ui.updates import UpdatePanel

    panel = UpdatePanel(None)
    qtbot.addWidget(panel)
    panel.show()
    installer = updates.describe(metadata())['installer']
    monkeypatch.setattr(update_install, 'supported', lambda: True)
    monkeypatch.setattr(updates, 'check', lambda **options: updates.describe(metadata()))
    monkeypatch.setattr(QFileDialog, 'getExistingDirectory', lambda *a: str(tmp_path))
    questions = []
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: questions.append(a))

    def download(item, directory, *, cancel, progress):
        assert item == installer
        progress(256, 1024)
        assert cancel.wait(5)
        raise ValueError('下载已取消')

    monkeypatch.setattr(update_install, 'download', download)
    panel.button.click()
    qtbot.waitUntil(lambda: not panel.active)
    panel.download_button.click()
    qtbot.waitUntil(lambda: panel.transfer.value() == 25)
    assert panel.transfer.isVisible()
    panel.cancel_button.click()
    qtbot.waitUntil(lambda: not panel.active)
    assert '已取消下载' in panel.status.text()
    assert not panel.transfer.isVisible() and not questions and not panel.install_button.isVisible()


def test_installer_prompt_requires_confirmation_and_rechecks_file(qtbot, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    from aibox.core import update_install
    from aibox.ui import updates as ui

    installed = []
    checked = []
    questions = []
    doc = updates.describe(metadata())
    saved = dict(path=str(tmp_path / NAME), name=NAME, bytes=len(CONTENT), sha256=SHA256)
    monkeypatch.setattr(update_install, 'supported', lambda: True)
    monkeypatch.setattr(updates, 'check', lambda **options: doc)
    monkeypatch.setattr(QFileDialog, 'getExistingDirectory', lambda *a: str(tmp_path))

    def download(installer, directory, *, cancel, progress):
        assert installer == doc['installer'] and directory == str(tmp_path)
        progress(len(CONTENT)//2, len(CONTENT))
        return saved

    monkeypatch.setattr(update_install, 'download', download)
    monkeypatch.setattr(update_install, 'verify', lambda item, **options: checked.append(item))
    monkeypatch.setattr(update_install, 'launch', installed.append)

    def question(*args):
        questions.append(args)
        return QMessageBox.No

    monkeypatch.setattr(QMessageBox, 'question', question)
    dialog = ui.AboutDialog()
    qtbot.addWidget(dialog)
    dialog.show()
    panel = dialog.panel
    assert not panel.download_button.isVisible()
    panel.button.click()
    qtbot.waitUntil(lambda: not panel.active)
    assert panel.download_button.isVisible()
    panel.download_button.click()
    qtbot.waitUntil(lambda: not panel.active and len(questions) == 1)
    assert not installed and not checked and panel.install_button.isVisible()
    assert 'SHA-256' in panel.status.text()
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.Yes)
    panel.install_button.click()
    qtbot.waitUntil(lambda: not panel.active and bool(installed))
    assert checked == [saved] and installed == [saved['path']]
    dialog.close()
