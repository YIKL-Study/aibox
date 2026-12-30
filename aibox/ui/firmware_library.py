"""Local firmware archive. Preparing a version never starts a device command."""
from datetime import datetime

from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFileDialog, QHeaderView, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from aibox.core.firmware_library import Library
from aibox.ui.panels import Section, hint, primary, row
from aibox.ui.table_visuals import DataCellDelegate
from aibox.ui.task_page import TaskPage

PREFIX = 'aibox:version:'
STATES = {'verified': '读回通过', 'transferred': '仅已传输', 'unverified': '未经校验',
          'pending': '结果待确认', 'failed': '失败', 'cancelled': '已取消', 'boot_failed': '启动未通过'}
SOURCES = {'esp': 'ESP 分段', 'manual': '手动保存', 'flash': '烧录', 'build': '构建', 'external': '外部产物'}
PAGE = 100


def _date(value):
    return datetime.fromisoformat(value).astimezone().strftime('%Y-%m-%d %H:%M:%S')


def _base(item):
    return f"0x{item['base']:08X}" if item['filename'].lower().endswith('.bin') else 'HEX 记录地址'


def _diff(result):
    lines = [f"{result['left']['label']} → {result['right']['label']}    "
             f"内容差异 {result['different_bytes']} 字节    文件大小变化 {result['size_delta']:+} 字节",
             '入口地址相同' if result['entry_points_equal'] else '入口地址不同']
    for change in result['samples']:
        data = ['--' if change[k] is None else f'{change[k]:02X}' for k in ('left', 'right')]
        lines.append(f"0x{change['address']:08X}     {data[0]} → {data[1]}")
    if result['truncated']:
        lines.append('仅显示前 64 处差异')
    return '\n'.join(lines)


class LibraryPage(TaskPage):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.library = Library()
        self.items = []
        self.offset = 0
        self.has_next = False
        box = QVBoxLayout(self)
        versions = Section('固件版本与烧录历史', 'file', 'violet')
        box.addWidget(versions, 3)
        self.mode = QComboBox()
        self.mode.addItems(['固件版本', '烧录记录', '最后读回通过'])
        self.board = QLineEdit()
        self.board.setPlaceholderText('板卡编号 · 查询记录或带入烧录器')
        self.reload = QPushButton('刷新')
        self.prev = QPushButton('上一页')
        self.next = QPushButton('下一页')
        self.page = QLabel('第 1 页')
        versions.body.addLayout(row(self.mode, self.board, self.reload, self.prev, self.page, self.next))
        self.table = QTableWidget(0, 6)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setItemDelegate(DataCellDelegate(self.table, mono=(3, 5), columns={0:'accent', 5:'rx'}))
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        versions.body.addWidget(self.table, 1)
        self.name = QLineEdit()
        self.name.setPlaceholderText('导入版本名 · 默认文件名')
        self.base = QLineEdit()
        self.base.setPlaceholderText('BIN 基址 0x08000000')
        self.add = QPushButton('导入固件…')
        self.compare = QPushButton('对比两个版本')
        self.stage = primary(QPushButton('带入烧录器'), 'commands')
        versions.body.addLayout(row(self.name, self.base, self.add, self.compare, self.stage))
        footer = Section('详情与差异', 'activity', 'rx')
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setPlaceholderText('选择记录查看完整版本 ID、文件摘要和烧录结果。')
        footer.body.addWidget(self.detail)
        box.addWidget(footer, 2)
        box.addWidget(hint('按住 Ctrl 选两行比较。带入后请在烧录页预检并确认。串口 Boot 只记录传输结果。'))
        self.reload.clicked.connect(self.refresh)
        self.mode.currentIndexChanged.connect(lambda _: self.refresh())
        self.board.returnPressed.connect(self.refresh)
        self.board.textEdited.connect(self.clear_filter_results)
        self.prev.clicked.connect(lambda: self.load_page(self.offset - PAGE))
        self.next.clicked.connect(lambda: self.load_page(self.offset + PAGE))
        self.table.itemSelectionChanged.connect(self.selection)
        self.add.clicked.connect(self.import_file)
        self.compare.clicked.connect(self.compare_selected)
        self.stage.clicked.connect(self.stage_selected)
        self.activity_changed.connect(self.controls)
        self.controls()

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def refresh(self):
        self.load_page(0)

    def clear_filter_results(self):
        if self.mode.currentIndex():
            self.offset = 0
            self.populate([])
            self.detail.setPlainText('编号已更改，按回车或点刷新查询记录。')

    def load_page(self, offset):
        if self.active:
            return
        board = self.board.text().strip()
        mode = self.mode.currentIndex()
        self.offset = max(0, offset)
        def query():
            if mode == 0:
                values = self.library.versions(PAGE + 1, self.offset)
            elif mode == 1:
                values = self.library.history(board, PAGE + 1, self.offset)
            else:
                last = self.library.last(board)
                values = [last] if last else []
            return 'list', values
        if self.start_task(query):
            self.detail.setPlainText('查询中…')

    def selected(self):
        return [self.items[r.row()] for r in self.table.selectionModel().selectedRows()
                if r.row() < len(self.items)]

    def controls(self):
        idle = not self.active
        for widget in (self.table, self.mode, self.board, self.reload, self.name, self.base, self.add):
            widget.setEnabled(idle)
        self.prev.setEnabled(idle and self.offset > 0)
        self.next.setEnabled(idle and self.has_next)
        items = self.selected()
        single = items[0] if len(items) == 1 else {}
        self.stage.setText('带入 ESP 烧录' if single.get('backend') == 'esp' else '带入烧录器')
        self.stage.setEnabled(idle and bool(single) and single.get('origin') != 'esp')
        self.compare.setEnabled(idle and len(items) == 2 and all(len(i.get('parts', [])) <= 1 for i in items))

    def selection(self):
        self.controls()
        lines = []
        for item in self.selected()[:2]:
            if 'state' in item:
                lines.append(f"记录 #{item['record_id']}    {item['board_id'] or '未指定板卡'} · {STATES[item['state']]} · "
                             f"{item['probe_id'] or item['port'] or '未指定接口'}  {item['detail'] or ''}")
            else:
                if item['origin'] == 'esp':
                    lines.append('要重烧 ESP 整组固件，请在烧录记录中选择相应条目。')
                lines.append(f"文件时间 {_date(item['built_at'])}    入库 {_date(item['saved_at'])}")
            if item.get('parts'):
                for part in item['parts']:
                    lines.extend([f"{_base(part)}  {part['filename']}  {part['size']} 字节  ·  {part['id']}",
                                  'SHA-256  ' + part['sha256']])
                continue
            lines += [f"{item['label']}  ·  {item['filename']}  ·  {_base(item)}  ·  {item['size']} 字节",
                      '版本 ID  ' + (item.get('version_id') or item['id']),
                      'SHA-256  ' + item['sha256'], 'Git  ' + (item['git_commit'] or '未记录')]
        self.detail.setPlainText('\n'.join(lines))

    def import_file(self):
        path, _ = QFileDialog.getOpenFileName(self, '保存版本', '', '固件 (*.bin *.hex)')
        if path:
            self.save_file(path)

    def save_file(self, path, expected=None):
        name = self.name.text().strip()
        try:
            base = int(self.base.text().strip() or '0x08000000', 0)
        except ValueError:
            self.detail.setPlainText('请输入有效的 BIN 基址')
            return
        origin = 'external' if expected else 'manual'
        self.start_task(lambda: ('added', self.library.add(path, name, base, origin=origin,
                                                          expected=expected, cancel=self._cancel)))

    def compare_selected(self):
        items = sorted(self.selected(), key=lambda i: i.get('started_at') or i.get('saved_at'))
        if len(items) == 2:
            a, b = [i.get('version_id') or i['id'] for i in items]
            self.start_task(lambda: ('diff', self.library.diff(a, b, self._cancel)))

    def stage_selected(self):
        item, = self.selected()
        version = item.get('version_id') or item['id']
        board = self.board.text().strip() or item.get('board_id', '')
        if item.get('backend') == 'esp':
            if self.owner.esp_page.active:
                self.detail.setPlainText('请等待 ESP 任务完成')
                return
            self.owner.esp_page.stage_record(item, board)
            self.owner.toolbox.open_tool('esp')
            return
        def check():
            with self.library.checked(version) as (_, saved):
                return 'stage', (saved, board)
        self.start_task(check)

    def on_result(self, result, error):
        if error:
            if self.mode.currentIndex() == 2 and not self.board.text().strip():
                self.populate([])
            self.detail.setPlainText(error)
            return
        action, value = result
        if action == 'list':
            self.populate(value)
        elif action == 'added':
            self.name.clear()
            if self.mode.currentIndex():
                self.mode.setCurrentIndex(0)
            else:
                self.refresh()
        elif action == 'diff':
            self.detail.setPlainText(_diff(value))
        elif action == 'stage':
            item, board = value
            if self.owner._flash_blocked():
                self.detail.setPlainText('设备正在使用，请稍后再带入历史固件。')
                return
            self.owner.flash_board.setText(board)
            self.owner.programmer.base.setText(f"0x{item['base']:08X}")
            self.owner._stage_firmware(PREFIX + item['id'], 'probe')
            self.owner.flash_log.appendPlainText(f"历史版本 {item['label']} · {_base(item)} · {item['sha256']}")

    def populate(self, data):
        self.table.clearSelection()
        self.items = data[:PAGE]
        self.has_next = len(data) > PAGE
        self.page.setText(f'第 {self.offset // PAGE + 1} 页')
        history = bool(self.mode.currentIndex())
        headings = (['开始时间', '板卡编号', '版本', '端口 / 烧录器', '方式', '结果'] if history else
                    ['版本名', '文件时间', '文件', '大小（字节）', '来源', 'Git 提交'])
        self.table.setHorizontalHeaderLabels(headings)
        self.table.setRowCount(len(self.items))
        for r, item in enumerate(self.items):
            if history:
                cells = (_date(item['started_at']), item['board_id'] or '未指定',
                         f"ESP · {len(item['parts'])} 个文件" if item['parts'] else item['label'],
                         item['probe_id'] or item['port'] or '—',
                         'pyOCD' if item['backend'] == 'daplink' else item['backend'].upper(), STATES[item['state']])
            else:
                cells = (item['label'], _date(item['built_at']), item['filename'], str(item['size']),
                         SOURCES[item['origin']], (item['git_commit'] or '—')[:12])
            for c, value in enumerate(cells):
                cell = QTableWidgetItem(value)
                cell.setToolTip(value)
                self.table.setItem(r, c, cell)
        if self.items:
            self.table.selectRow(0)
        else:
            self.detail.setPlainText('暂无匹配记录。可导入 BIN / HEX，或在工具箱中构建固件。')
        self.controls()
