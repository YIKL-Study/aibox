"""The About dialog never performs network I/O until the user asks."""
import platform
from pathlib import Path

from PySide6.QtCore import Qt, QUrl, QStandardPaths, Signal, qVersion
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QMessageBox, QPlainTextEdit,
                               QProgressBar, QPushButton, QVBoxLayout)

from aibox import __author__, __version__
from aibox.core import update_install, updates
from aibox.ui.dashboard import label
from aibox.ui.panels import Badge, Section, hint, primary, row
from aibox.ui.task_page import TaskPage


class UpdatePanel(TaskPage):
    download_progress = Signal(int, int)

    def __init__(self, parent):
        super().__init__(parent)
        self._url = ''
        self._operation = 'check'
        self._installer = None
        self._saved = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.badge = Badge('手动检查')
        panel = Section('软件更新', 'activity', 'rx', self.badge)
        layout.addWidget(panel)
        self.status = label('手动查询 GitHub。检测到新版后可下载安装包。')
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        self.detail = hint('')
        self.detail.setTextFormat(Qt.PlainText)
        panel.body.addWidget(self.status)
        panel.body.addWidget(self.detail)
        self.notes = QPlainTextEdit()
        self.notes.setAccessibleName('正式版更新说明')
        self.notes.setReadOnly(True)
        self.notes.setMinimumHeight(138)
        self.notes.setMaximumHeight(210)
        self.notes.setTabChangesFocus(True)
        panel.body.addWidget(self.notes, 1)
        self.transfer = QProgressBar()
        self.transfer.setRange(0, 100)
        self.transfer.setAccessibleName('安装包下载进度')
        panel.body.addWidget(self.transfer)
        self.button = primary(QPushButton('检查更新'))
        self.button.clicked.connect(self.check)
        self.cancel_button = QPushButton('取消')
        self.cancel_button.clicked.connect(self.cancel)
        self.download_button = primary(QPushButton('下载安装包'))
        self.download_button.clicked.connect(self.choose_download)
        self.install_button = primary(QPushButton('启动安装…'))
        self.install_button.clicked.connect(self.confirm_install)
        self.folder_button = QPushButton('打开所在文件夹')
        self.folder_button.clicked.connect(self.open_folder)
        self.open_page = QPushButton('前往 GitHub 下载页')
        self.open_page.clicked.connect(self.open_release)
        for button in (self.button, self.cancel_button, self.download_button,
                       self.install_button, self.folder_button, self.open_page):
            button.setAutoDefault(False)
        panel.body.addLayout(row(self.button, self.cancel_button, None, self.download_button, self.open_page))
        panel.body.addLayout(row(self.folder_button, None, self.install_button))
        self.download_progress.connect(self.show_download_progress)
        self.activity_changed.connect(self.controls)
        self.controls()

    def controls(self):
        self.button.setEnabled(not self.active)
        self.cancel_button.setVisible(self.active)
        self.cancel_button.setEnabled(self.active and not self._cancel.is_set())
        self.download_button.setVisible(self._installer is not None and self._saved is None and not self.active)
        self.install_button.setVisible(self._saved is not None and not self.active)
        self.folder_button.setVisible(self._saved is not None and not self.active)
        self.transfer.setVisible(self.active and self._operation == 'download')
        self.open_page.setVisible(bool(self._url) and not self.active)
        self.notes.setVisible(not self.notes.document().isEmpty())
        self.detail.setVisible(bool(self.detail.text()))

    def check(self):
        if self.active or self._closed:
            return
        self._url = ''
        self._operation = 'check'
        self._installer = self._saved = None
        self.detail.clear()
        self.notes.clear()
        self.badge.show_value('检查中', 'accent')
        self.status.setText('正在查询 YIKL-Study/aibox 的最新正式版…')
        self.start_task(lambda: updates.check(cancel=self._cancel))

    def cancel(self):
        self._cancel.set()
        self.status.setText('正在取消…')
        self.controls()

    def on_result(self, result, error):
        if self._cancel.is_set():
            self.badge.show_value('已取消', 'muted')
            self.status.setText({'check': '已取消检查。', 'download': '已取消下载。',
                                 'verify': '已取消启动安装。'}[self._operation])
            return
        if self._operation == 'download':
            self.download_finished(result, error)
            return
        if self._operation == 'verify':
            self.install_verified(result, error)
            return
        if error or result is None:
            self.badge.show_value('检查失败', 'error')
            self.status.setText(error or '更新检查未完成。')
            self._url = updates.RELEASES
            self.open_page.setToolTip(self._url)
            return
        self.status.setText(result['message'])
        self._installer = result.get('installer') if result['update_available'] and update_install.supported() else None
        label, tone = {'available': ('有更新', 'accent'), 'current': ('已是最新', 'ok'),
                       'ahead': ('本地较新', 'violet'), 'unpublished': ('暂无正式版', 'muted')}[result['status']]
        self.badge.show_value(label, tone)
        if result['latest']:
            packages = '、'.join(item['label'] for item in result['downloads'])
            listing = '可下载 ' + packages if packages else '未找到匹配的安装包，请在发布页核对。'
            self.detail.setText(f"正式版 v{result['latest']}   ·   发布于 {result['published_at'][:10]} UTC\n{listing}")
            text = result['notes'] or '此版本没有填写更新说明。'
            if result['notes_truncated']:
                text += '\n\n更新说明较长，请在发布页查看全文。'
            self.notes.setPlainText(text)
            self._url = result['release_url']
            self.open_page.setToolTip(self._url)

    def choose_download(self):
        if self.active or self._closed or self._installer is None or self._saved is not None:
            return
        installer = self._installer
        location = QStandardPaths.writableLocation(QStandardPaths.DownloadLocation)
        directory = QFileDialog.getExistingDirectory(self, '选择安装包保存文件夹', location)
        if not directory or self.active or self._closed or self._installer is not installer:
            return
        self._operation = 'download'
        self.transfer.setValue(0)
        self.transfer.setFormat('等待 GitHub 响应…')
        self.badge.show_value('下载中', 'accent')
        self.status.setText('正在下载 Windows x64 离线安装包…')
        self.start_task(lambda: update_install.download(installer, directory, cancel=self._cancel,
                                                        progress=self.download_progress.emit))

    def show_download_progress(self, received, total):
        if not self.active or self._operation != 'download' or self._cancel.is_set():
            return
        percentage = received * 100 // total
        self.transfer.setValue(percentage)
        self.transfer.setFormat(f'{received / 2**20:.1f} / {total / 2**20:.1f} MiB · %p%')
        if received == total:
            self.status.setText('已接收全部数据，正在核对 SHA-256…')

    def download_finished(self, result, error):
        if error or not result:
            self.badge.show_value('下载失败', 'error')
            self.status.setText(error or '安装包下载未完成。')
            return
        self._saved = result
        self.badge.show_value('已校验', 'ok')
        self.status.setText(result['name'] + ' 已下载，SHA-256 校验通过。')
        self.folder_button.setToolTip(str(Path(result['path']).parent))
        self.controls()
        self.confirm_install()

    def confirm_install(self):
        if self.active or self._closed or self._saved is None:
            return
        saved = self._saved
        answer = QMessageBox.question(
            self, '启动安装', '安装包已通过 SHA-256 校验。现在打开安装向导吗？\n\n'
            '请保存调试工作。在向导里开始安装前，请关闭 aibox 窗口并结束正在使用的 CLI 会话。',
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes or self._closed or self.active or self._saved is not saved:
            return
        self._operation = 'verify'
        self.badge.show_value('核对安装包', 'accent')
        self.status.setText('正在再次核对本地安装包的 SHA-256…')

        def ready():
            update_install.verify(saved, cancel=self._cancel)
            return saved['path']

        self.start_task(ready)

    def install_verified(self, path, error):
        if error or not path:
            self._saved = None
            self.badge.show_value('校验失败', 'error')
            self.status.setText(error or '无法核对安装包。')
            return
        try:
            update_install.launch(path)
        except (ValueError, OSError):
            self.badge.show_value('无法启动安装', 'error')
            self.status.setText('无法打开安装向导，可从下载文件夹手动运行安装包。')
            return
        self.badge.show_value('已打开安装向导', 'ok')
        self.status.setText('请关闭 aibox 窗口并结束 CLI 会话，再在向导里开始安装。')

    def open_folder(self):
        if self._saved is not None and not self.active:
            folder = str(Path(self._saved['path']).parent)
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(folder)):
                self.detail.setText(folder)
                self.detail.setTextInteractionFlags(Qt.TextSelectableByMouse)

    def open_release(self):
        if self._url and not self.active and not self._closed:
            if not QDesktopServices.openUrl(QUrl(self._url)):
                self.status.setText('无法打开浏览器，请复制发布页地址。')
                self.detail.setText(self._url)
                self.detail.setTextInteractionFlags(Qt.TextSelectableByMouse)


class AboutDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('关于 aibox')
        self.setMinimumWidth(540)
        layout = QVBoxLayout(self)
        about = Section('aibox', 'chip', 'accent', Badge('v' + __version__, 'accent'))
        about.body.addWidget(label(__author__, muted=True))
        about.body.addWidget(hint('串口调试、设备验证与固件工具。外部 AI 可通过 aibox-cli 使用同一套工具。'))
        runtime = [platform.system(), 'Python ' + platform.python_version(), 'Qt ' + qVersion()]
        about.body.addLayout(row(Badge(runtime[0], 'violet'), Badge(runtime[1], 'rx'), Badge(runtime[2], 'tx'), None))
        layout.addWidget(about)
        self.panel = UpdatePanel(self)
        layout.addWidget(self.panel, 1)
        copy = QPushButton('复制版本信息')
        version = 'aibox ' + __version__ + '\n' + ' · '.join(runtime)
        copy.clicked.connect(lambda: QApplication.clipboard().setText(version))
        close = QPushButton('关闭')
        close.setDefault(True)
        close.clicked.connect(self.accept)
        layout.addLayout(row(copy, None, close))
        self.finished.connect(self.panel.shutdown)
        self.panel.activity_changed.connect(self._fit_result)

    def _fit_result(self):
        if not self.panel.active and self.isVisible():
            center = self.frameGeometry().center()
            self.layout().activate()
            self.adjustSize()
            # Expanding the notes should not put the bottom buttons off screen.
            if self.screen() is not None:
                bounds = self.screen().availableGeometry()
                frame = self.frameGeometry()
                frame.moveCenter(center)
                x = max(bounds.left(), min(frame.left(), bounds.right() - frame.width() + 1))
                y = max(bounds.top(), min(frame.top(), bounds.bottom() - frame.height() + 1))
                self.move(x, y)
