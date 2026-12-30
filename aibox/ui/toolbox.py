"""Workspace routes reuse original pages, connections and stable tool IDs."""
from PySide6.QtCore import Qt, QTimer, QSize
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QComboBox, QFrame, QGridLayout, QHeaderView, QHBoxLayout, QLabel,
    QDialog, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QScrollArea,
    QSizePolicy, QStackedWidget, QToolButton, QTabBar, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
from aibox import __author__, __version__
from aibox.ui.data_highlight import DataHighlighter
from aibox.ui.presentation import network_status
from aibox.ui.panels import Badge, Section, hint, primary, row
from aibox.ui.dashboard import ConnectionStrip, TrafficPanel, card, label, link, shortcut_button
from aibox.ui.theme import THEME_MODES, apply_workbench_theme, colors
from aibox.ui.workbench_visuals import ToolPageTabs, icon_badge, refresh_icons, set_button_icon, ui_icon
from aibox.ui.tool_catalog import CATALOG, ROUTES, SECTIONS, DEFAULT_FAVORITES, canonical_route, search, section_routes


_SECTION_GLYPHS = {
    'home': 'home', 'ai': 'chip', 'serial': 'serial', 'network': 'network',
    'tools': 'tools', 'automation': 'workflow', 'diagnostics': 'activity',
    'settings': 'settings', 'project': 'folder',
}
_TOOL_GLYPHS = {
    'terminal': 'terminal', 'linux': 'terminal', 'connections': 'network', 'plot': 'activity', 'panel': 'settings',
    'flash': 'commands', 'esp': 'commands', 'firmware': 'file', 'library': 'file',
    'forward': 'network', 'iot': 'network', 'devices': 'chip', 'stm32': 'chip',
    'reports': 'file', 'serial_options': 'settings', 'dual_serial': 'serial',
    'build': 'chip', 'stm32_build': 'chip', 'gdb': 'activity', 'stm32_gdb': 'activity',
    'rtt': 'terminal', 'stm32_rtt': 'terminal', 'itm': 'activity', 'fault': 'alert', 'stm32_fault': 'alert',
    'linux_files': 'folder', 'linux_logs': 'file', 'linux_diagnostics': 'activity', 'linux_connection': 'network',
    'stm32_serial': 'serial', 'stm32_flash': 'commands', 'stm32_target': 'chip',
    'can': 'activity', 'modbus': 'network', 'ble': 'network', 'hid': 'chip', 'lora': 'network', 'analysis': 'activity', 'protocol': 'workflow',
    'timeline': 'clock', 'resources': 'tools', 'data': 'file', 'codec': 'workflow', 'calc': 'settings',
    'artifacts': 'file', 'stm32_artifacts': 'file', 'simulator': 'simulator',
}


_TOOL_GROUPS = {
    '固件工具': 'tx', 'MCU 调试': 'violet', '设备与协议': 'rx',
    '数据解析与校验': 'accent', '工程计算': 'ok', '显示资源': 'error',
}
_SHORTCUT_HINTS = {
    'serial': '串口 · 文本与 HEX', 'forward': 'TCP / UDP 双向转发',
    'stm32': '编译、烧录与调试', 'linux': 'SSH 终端与文件传输',
    'flash': '固件下载与验证', 'automation': '任务编排与回归测试',
    'simulator': '离线试发与故障模拟', 'plot': '实时多通道波形', 'panel': '自定义设备控制面板',
}


def _route_tone(route):
    if route.section == 'tools':
        return _TOOL_GROUPS.get(route.group, 'accent')
    if route.section == 'ai':
        return {'STM32': 'violet', 'Linux': 'ok', '共享连接': 'rx'}.get(route.group, 'accent')
    return {'forward': 'rx', 'automation': 'error', 'simulator': 'violet'}.get(
        route.key, {'network': 'rx', 'automation': 'ok'}.get(route.section, 'accent'))


def _tool_glyph(route):
    return _TOOL_GLYPHS.get(route.key) or _TOOL_GLYPHS.get(route.root) or _SECTION_GLYPHS[route.section]


class RouteTabs(QTabBar):
    """Keep all STM32/Linux tools in reach when the window narrows."""
    def __init__(self):
        super().__init__()
        self._icons = []
        self._full_width = 0

    def update_icons(self, icons):
        self._icons = icons
        self._set_compact(False)
        # Measure the real font and style, including the tab icon and margins.
        self._full_width = sum(self.tabSizeHint(i).width() for i in range(self.count()))
        if self.width() < self._full_width:
            self._set_compact(True)

    def _set_compact(self, compact):
        if self.property('compactTabs') != compact:
            self.setProperty('compactTabs', compact)
            self.style().unpolish(self)
            self.style().polish(self)
        for i, icon in enumerate(self._icons):
            self.setTabIcon(i, QIcon() if compact else icon)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = event.size().width() < self._full_width
        if len(self._icons) == self.count() and compact != self.property('compactTabs'):
            self._set_compact(compact)


class ToolboxShell(QWidget):
    def __init__(self, tabs, pages, parent=None):
        super().__init__(parent)
        self.setObjectName('toolboxShell')
        self.setAttribute(Qt.WA_StyledBackground)
        self.owner, self.tabs = parent, tabs
        self._indices = {page[0]: i for i, page in enumerate(pages)}
        self._items, self.home_buttons = {}, {}
        self._routing, self._ready = False, False
        self._current_tool, self.current_route, self.section, self.target = 'home', 'home', 'home', 'STM32'
        self._section_last, self._sub_routes = {}, []
        prefs = parent._global_store.load().get('toolbox', {})
        if not isinstance(prefs, dict): prefs = {}
        favorites, recent = prefs.get('favorites', DEFAULT_FAVORITES), prefs.get('recent', [])
        if isinstance(favorites, list): favorites = [canonical_route(k) for k in favorites if isinstance(k, str)]
        if isinstance(recent, list): recent = [canonical_route(k) for k in recent if isinstance(k, str)]
        self.favorites = list(dict.fromkeys(k for k in favorites if isinstance(k, str) and k in CATALOG))[:6] if isinstance(favorites, list) else list(DEFAULT_FAVORITES)
        self.recent = [k for k in recent if isinstance(k, str) and k in CATALOG][:8] if isinstance(recent, list) else []
        self.theme_mode = prefs.get('theme', 'system')
        if self.theme_mode not in ('system', 'light', 'dark'):
            self.theme_mode = 'system'
        self.collapsed = prefs.get('sidebar_collapsed') is True
        parent.chk_color_data.setChecked(prefs.get('color_data') is not False)
        parent.chk_color_data.toggled.connect(self.persist)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.sidebar = QFrame()
        self.sidebar.setObjectName('shellSidebar')
        side = QVBoxLayout(self.sidebar)
        side.setContentsMargins(9, 12, 9, 9)
        side.setSpacing(4)
        self.rail_caption = QLabel('工作区')
        self.rail_caption.setObjectName('railCaption')
        side.addWidget(self.rail_caption)
        self.navigation = QTreeWidget()
        self.navigation.setHeaderHidden(True)
        self.navigation.header().setMinimumSectionSize(1)
        self.navigation.header().setStretchLastSection(False)
        self.navigation.header().setSectionResizeMode(QHeaderView.Stretch)
        self.navigation.setRootIsDecorated(False)
        self.navigation.setIndentation(14)
        self.navigation.setObjectName('shellNavigation')
        self.navigation.setIconSize(QSize(20, 20))
        self.navigation.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.navigation.setAccessibleName('工作区导航')
        for key in ('home', 'ai', 'serial', 'network', 'tools', 'automation'):
            self._items[key] = QTreeWidgetItem(self.navigation, [SECTIONS[key]])
        for key, name in (('stm32', 'STM32'), ('linux', 'Linux'), ('connections', '共享连接')):
            self._items[key] = QTreeWidgetItem(self._items['ai'], [name])
        for key, item in self._items.items():
            item.setData(0, Qt.UserRole, key)
            item.setData(0, Qt.AccessibleTextRole, item.text(0))
            item.setToolTip(0, item.text(0))
        self.navigation.currentItemChanged.connect(self._on_nav_item)
        side.addWidget(self.navigation, 1)
        self.rail_buttons = {}
        for key, title, glyph in (('diagnostics', '诊断与报告', 'activity'), ('settings', '设置', 'settings'),
                                  ('about', '关于  v' + __version__, 'info')):
            button = QPushButton(title)
            button.setToolTip(title)
            button.setAccessibleName(title)
            button.setProperty('rail', True)
            if key == 'about':
                button.clicked.connect(self._about)
            else:
                button.setCheckable(True)
                button.clicked.connect(lambda checked=False, key=key: self.open_tool(key))
            self.rail_buttons[key] = button
            set_button_icon(button, glyph, 19)
            side.addWidget(button)
        layout.addWidget(self.sidebar)

        # These stay in the project toolbar so the page header fits on one line.
        self.toggle_sidebar = QToolButton()
        self.toggle_sidebar.clicked.connect(lambda: self.set_collapsed(not self.collapsed))
        self.set_collapsed(self.collapsed)
        self.theme_box = QComboBox()
        self.theme_box.setObjectName('themePicker')
        self.theme_box.setAccessibleName('界面主题')
        self.theme_box.setToolTip('切换外观，跟随系统时自动切换深浅色')
        for key, title in THEME_MODES:
            self.theme_box.addItem(ui_icon(key), title, key)
        self.theme_box.setCurrentIndex(self.theme_box.findData(self.theme_mode))
        self.theme_box.currentIndexChanged.connect(self._theme_selected)
        QApplication.styleHints().colorSchemeChanged.connect(self._system_changed)
        self.search_edit = QLineEdit()
        self.search_edit.setObjectName('toolSearch')
        self.search_edit.setPlaceholderText('搜索工具     Ctrl+K')
        self.search_action = self.search_edit.addAction(ui_icon('search'), QLineEdit.ActionPosition.LeadingPosition)
        self.search_action.setProperty('glyph', 'search')
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setMinimumWidth(150)
        self.search_edit.setMaximumWidth(308)
        self.search_edit.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.search_edit.textChanged.connect(self._search)
        self.search_edit.returnPressed.connect(self._activate_first)
        shortcut = QShortcut(QKeySequence('Ctrl+K'), self)
        shortcut.activated.connect(lambda: (self.search_edit.setFocus(), self.search_edit.selectAll()))
        escape = QShortcut(QKeySequence('Escape'), self.search_edit)
        escape.activated.connect(self.search_edit.clear)

        content = QVBoxLayout()
        content.setContentsMargins(16, 9, 16, 11)
        content.setSpacing(8)
        layout.addLayout(content, 1)
        header = QHBoxLayout()
        header.setSpacing(10)
        self.page_title = QLabel('概览')
        self.page_title.setObjectName('shellTitle')
        self.page_title.setMinimumHeight(35)
        header.addWidget(self.page_title)
        self.ai_target = QComboBox()
        self.ai_target.addItems(['STM32', 'Linux'])
        self.ai_target.currentTextChanged.connect(lambda value: self.open_tool('stm32' if value == 'STM32' else 'linux'))
        header.addWidget(self.ai_target)
        self.connection_status = ConnectionStrip()
        header.addWidget(self.connection_status, 1)
        self.pin = QPushButton('☆ 常用')
        self.pin.clicked.connect(self.toggle_favorite)
        header.addWidget(self.pin)
        content.addLayout(header)
        self.search_results = QListWidget()
        self.search_results.setObjectName('searchResults')
        self.search_results.setMaximumHeight(200)
        self.search_results.itemActivated.connect(self._activate_result)
        self.search_results.itemClicked.connect(self._activate_result)
        self.search_results.hide()
        content.addWidget(self.search_results)
        self.subnav = RouteTabs()
        self.subnav.setDrawBase(False)
        self.subnav.setExpanding(False)
        self.subnav.setUsesScrollButtons(True)
        self.subnav.setIconSize(QSize(16, 16))
        self.subnav.currentChanged.connect(self._sub_selected)
        content.addWidget(self.subnav)
        self.stack = QStackedWidget(); content.addWidget(self.stack, 1)
        self.stack.addWidget(self._overview())
        self.tool_scroll = self._scroll(tabs); tabs.tabBar().hide(); self.stack.addWidget(self.tool_scroll)
        self.stack.addWidget(self._tools(pages)); self.stack.addWidget(self._ai_overview())
        tabs.currentChanged.connect(self._on_tab_changed)
        parent.stm32_page.tabs.currentChanged.connect(self._stm32_changed)
        parent.linux_page.tabs.currentChanged.connect(self._linux_changed)
        parent.network_tools_page.tabs.currentChanged.connect(self._network_changed)
        parent.debug_page.mode.currentTextChanged.connect(self._debug_changed)
        for widget in (parent.stm32_page.tabs, parent.linux_page.tabs, parent.network_tools_page.tabs): widget.tabBar().hide()
        self.open_tool('home')
        last = canonical_route(prefs.get('last_route', 'home'))
        if isinstance(last, str) and (last in CATALOG or last in ('home', 'ai', 'tools')): self.open_tool(last)
        self._ready = True
        self.timer = QTimer(self); self.timer.setInterval(1000); self.timer.timeout.connect(self.refresh_status); self.timer.start()

    def _about(self):
        import platform
        from PySide6.QtCore import qVersion

        dialog = QDialog(self)
        dialog.setWindowTitle('关于 aibox')
        dialog.setMinimumWidth(420)
        layout = QVBoxLayout(dialog)
        about = Section('aibox', 'chip', 'accent', Badge('v' + __version__, 'accent'))
        about.body.addWidget(label(__author__, muted=True))
        about.body.addWidget(hint('串口调试、设备验证与固件工具。外部 AI 可通过 aibox-cli 使用同一套工具。'))
        runtime = [platform.system(), 'Python ' + platform.python_version(), 'Qt ' + qVersion()]
        about.body.addLayout(row(Badge(runtime[0], 'violet'), Badge(runtime[1], 'rx'), Badge(runtime[2], 'tx'), None))
        layout.addWidget(about)
        copy = QPushButton('复制版本信息')
        version = 'aibox ' + __version__ + '\n' + ' · '.join(runtime)
        copy.clicked.connect(lambda: QApplication.clipboard().setText(version))
        close = primary(QPushButton('关闭'))
        close.clicked.connect(dialog.accept)
        layout.addLayout(row(copy, None, close))
        dialog.exec()
        dialog.deleteLater()

    def _on_nav_item(self, item, previous):
        if item and not self._routing:
            self._navigate(item.data(0, Qt.UserRole))

    def set_collapsed(self, collapse):
        self.collapsed = bool(collapse)
        self.sidebar.setFixedWidth(61 if collapse else 160)
        self.rail_caption.setVisible(not collapse)
        caption = '展开导航' if collapse else '折叠导航'
        self.toggle_sidebar.setToolTip(caption)
        self.toggle_sidebar.setAccessibleName(caption)
        set_button_icon(self.toggle_sidebar, 'expand' if collapse else 'collapse', 19)
        self.navigation.setProperty('compact', collapse)
        self.navigation.setIndentation(0 if collapse else 14)
        for item in self._items.values():
            item.setText(0, '' if collapse else item.toolTip(0))
        for button in self.rail_buttons.values():
            button.setText('' if collapse else button.toolTip())
        if self._ready:
            self.navigation.style().unpolish(self.navigation)
            self.navigation.style().polish(self.navigation)
            self.navigation.doItemsLayout()
            self.persist()

    def _system_changed(self, scheme):
        if self.theme_mode == 'system':
            self.apply_theme()

    def _theme_selected(self):
        self.theme_mode = self.theme_box.currentData()
        self.apply_theme()
        self.persist()

    def apply_theme(self):
        if apply_workbench_theme(self.owner, self.theme_mode):
            refresh_icons(self.owner)
            for highlighter in self.owner.findChildren(DataHighlighter):
                highlighter.update_colors(colors(self))
            self._nav_icons()
            for i, (key, _) in enumerate(THEME_MODES):
                self.theme_box.setItemIcon(i, ui_icon(key, colors(self)['secondary']))
            self.refresh_overview()
            self.owner.update()

    def _nav_icons(self):
        c = colors(self)
        for key, item in self._items.items():
            glyph = _SECTION_GLYPHS.get(key) or _TOOL_GLYPHS[key]
            tone = 'accent' if self.navigation.currentItem() is item else 'secondary'
            item.setIcon(0, ui_icon(glyph, c[tone]))
        self.subnav.update_icons([
            ui_icon(_tool_glyph(route), c['accent' if i == self.subnav.currentIndex() else 'secondary'])
            for i, route in enumerate(self._sub_routes)
        ])

    def _scroll(self, widget):
        if not widget.objectName():
            widget.setObjectName('toolCanvas')
        scroll = QScrollArea(); scroll.setWidgetResizable(True); scroll.setFrameShape(QFrame.NoFrame); scroll.setWidget(widget)
        return scroll

    def _overview(self):
        page = QWidget()
        page.setObjectName('overview')
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(11)

        top = QHBoxLayout()
        top.setSpacing(11)
        self.traffic = TrafficPanel()
        top.addWidget(self.traffic, 5)
        status, box = card()
        header = QHBoxLayout()
        header.addWidget(label('调试状态', heading=True), 1)
        header.addWidget(link('设备档案', lambda: self.open_tool('devices'), 'chip'))
        box.addLayout(header)
        counters = QHBoxLayout()
        self.task_count = label('0', tone='violet', metric=True)
        self.alarm_count = label('0', tone='error', metric=True)
        counters.addWidget(self.task_count)
        counters.addWidget(label('运行中', muted=True), 1)
        counters.addWidget(self.alarm_count)
        counters.addWidget(label('串口告警', muted=True), 1)
        box.addLayout(counters)
        self.activity = label('本窗口空闲', muted=True)
        self.activity.setWordWrap(True)
        box.addWidget(self.activity, 1)
        actions = QHBoxLayout()
        for title, key in (('查看任务', 'automation'), ('历史报告', 'reports')):
            button = QPushButton(title)
            set_button_icon(button, _tool_glyph(CATALOG[key]))
            button.clicked.connect(lambda checked=False, key=key: self.open_tool(key))
            actions.addWidget(button, 1)
        box.addLayout(actions)
        top.addWidget(status, 3)
        layout.addLayout(top, 3)

        heading = QHBoxLayout()
        heading.addWidget(label('常用工具', heading=True), 1)
        heading.addWidget(link('虚拟串口设备', lambda: self.open_tool('simulator'), 'simulator'))
        heading.addWidget(link('全部工具', lambda: self.open_tool('tools'), 'tools'))
        layout.addLayout(heading)
        self.favorite_widget = QWidget()
        self.favorite_grid = QGridLayout(self.favorite_widget)
        self.favorite_grid.setContentsMargins(0, 0, 0, 0)
        self.favorite_grid.setSpacing(9)
        for i in range(3):
            self.favorite_grid.setColumnStretch(i, 1)
        layout.addWidget(self.favorite_widget)
        self._refresh_favorites()

        recent = QHBoxLayout()
        recent.setSpacing(11)
        self.project_list, self.recent_list = QListWidget(), QListWidget()
        self.no_projects = label('打开或新建工程，集中管理设备和调试参数。', muted=True)
        self.no_tools = label('使用过的工具会显示在这里。', muted=True)
        for title, items, empty in (('最近工程', self.project_list, self.no_projects),
                                    ('最近使用', self.recent_list, self.no_tools)):
            group, box = card()
            line = QHBoxLayout()
            line.addWidget(label(title, heading=True), 1)
            if items is self.project_list:
                line.addWidget(link('新建', self.owner._new_project_dialog, 'plus'))
                line.addWidget(link('打开', self.owner._open_project_dialog, 'folder'))
            else:
                line.addWidget(link('统一时间线', lambda: self.open_tool('timeline'), 'clock'))
            box.addLayout(line)
            items.setProperty('recent', True)
            items.setIconSize(QSize(16, 16))
            items.setMinimumHeight(56)
            items.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
            items.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            items.setTextElideMode(Qt.ElideMiddle)
            empty.setAlignment(Qt.AlignCenter)
            empty.setWordWrap(True)
            empty.setMinimumHeight(46)
            box.addWidget(empty, 1)
            box.addWidget(items, 1)
            recent.addWidget(group, 1)
        self.project_list.itemActivated.connect(lambda item: self.owner.open_project(item.data(Qt.UserRole)))
        self.recent_list.itemActivated.connect(lambda item: self.open_tool(item.data(Qt.UserRole)))
        layout.addLayout(recent, 2)
        from aibox.ui.collaboration import CollaborationPanel
        self.collaboration = CollaborationPanel(self.owner)
        layout.addWidget(self.collaboration)
        return self._scroll(page)

    def _tools(self, pages):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        groups = {}
        for route in ROUTES:
            if route.section != 'tools' or route.key == 'debug':
                continue
            if route.group not in groups:
                group, box = card()
                box.setContentsMargins(12, 10, 12, 10)
                row = QHBoxLayout()
                tone = _TOOL_GROUPS.get(route.group, 'accent')
                row.addWidget(icon_badge(_tool_glyph(route), 32, tone))
                name = label(route.group, heading=True)
                name.setMinimumWidth(104)
                row.addWidget(name)
                grid = QGridLayout()
                grid.setSpacing(6)
                for col in range(3):
                    grid.setColumnStretch(col, 1)
                groups[route.group] = grid
                row.addLayout(grid, 1)
                box.addLayout(row)
                layout.addWidget(group)
            grid = groups[route.group]
            button = QPushButton(route.title)
            button.setMinimumHeight(32)
            button.setToolTip(route.keywords)
            button.setProperty('variant', 'command')
            set_button_icon(button, _tool_glyph(route), 17, _route_tone(route))
            button.clicked.connect(lambda checked=False, key=route.key: self.open_tool(key))
            index = grid.count()
            grid.addWidget(button, index // 3, index % 3)
            self.home_buttons[route.key] = button
        # Compatibility links do not fill the overview with another tool catalogue.
        for key, title, category, description, _ in pages:
            if key not in self.home_buttons:
                button = QPushButton(title, page)
                button.hide()
                button.clicked.connect(lambda checked=False, key=key: self.open_tool(key))
                self.home_buttons[key] = button
        layout.addStretch()
        return self._scroll(page)

    def _ai_overview(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        for title, hint, target, shortcuts in (
            ('STM32 工作台', '从目标板配置到固件验证和故障定位', 'stm32',
             ('stm32_target', 'stm32_build', 'stm32_flash', 'stm32_serial', 'stm32_gdb', 'stm32_fault')),
            ('Linux 工作台', '在同一个连接中调试、部署和查看日志', 'linux',
             ('linux_terminal', 'terminal', 'linux_files', 'linux_command', 'linux_logs', 'linux_diagnostics')),
            ('共享连接', '复用本机 CLI 会话中的蓝牙、SSH 和 GDB 连接', 'connections', ()),
        ):
            group, box = card()
            header = QHBoxLayout()
            header.addWidget(icon_badge(_tool_glyph(CATALOG[target]), 36, _route_tone(CATALOG[target])))
            names = QVBoxLayout()
            names.setSpacing(3)
            names.addWidget(label(title, heading=True))
            names.addWidget(label(hint, muted=True))
            header.addLayout(names, 1)
            header.addWidget(link('进入' + title, lambda checked=False, key=target: self.open_tool(key), 'right'))
            box.addLayout(header)
            if shortcuts:
                grid = QGridLayout()
                for i, key in enumerate(shortcuts):
                    route = CATALOG[key]
                    button = QPushButton(route.title)
                    button.setProperty('variant', 'command')
                    set_button_icon(button, _tool_glyph(route), tone=_route_tone(route))
                    button.clicked.connect(lambda checked=False, key=key: self.open_tool(key))
                    grid.addWidget(button, i // 3, i % 3)
                box.addLayout(grid)
            layout.addWidget(group)
        layout.addWidget(label('进入工作台只切换视图，连接设备或执行任务需单独操作。', muted=True))
        layout.addStretch()
        return self._scroll(page)

    @property
    def current_tool(self):
        # The serial terminal reply guard depends on this stable ID.
        return self._current_tool

    def settings(self):
        return dict(favorites=list(self.favorites), recent=list(self.recent), last_route=self.current_route,
                    theme=self.theme_mode, sidebar_collapsed=self.collapsed,
                    color_data=self.owner.chk_color_data.isChecked())

    def persist(self):
        if not self._ready: return
        try:
            store = self.owner._global_store; store.save(dict(store.load(), toolbox=self.settings()))
        except (OSError, ValueError, TypeError) as exc:
            self.owner.statusBar().showMessage('界面偏好未保存：' + str(exc))

    def toggle_favorite(self):
        key = self.current_route
        if key not in CATALOG: return
        if key in self.favorites: self.favorites.remove(key)
        elif len(self.favorites) < 6: self.favorites.append(key)
        else:
            self.owner.statusBar().showMessage('常用工具最多六个，请先取消一个常用项'); return
        self._refresh_favorites(); self._update_pin(); self.persist()

    def _refresh_favorites(self):
        while self.favorite_grid.count():
            item = self.favorite_grid.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        if not self.favorites:
            help_text = label('在工具页点击「☆ 常用」，可将工具添加到这里。', muted=True)
            self.favorite_grid.addWidget(help_text, 0, 0, 1, 3)
        for index, key in enumerate(self.favorites):
            route = CATALOG[key]
            hint = _SHORTCUT_HINTS.get(key, route.group or SECTIONS[route.section])
            tone = _route_tone(route)
            button = shortcut_button(route.title, hint, _tool_glyph(route), tone)
            button.clicked.connect(lambda checked=False, key=key: self.open_tool(key))
            self.favorite_grid.addWidget(button, index // 3, index % 3)
        if self._ready:
            refresh_icons(self.favorite_widget)

    def _update_pin(self):
        self.pin.setVisible(self.current_route in CATALOG)
        self.pin.setText('★ 已常用' if self.current_route in self.favorites else '☆ 常用')

    def _navigate(self, key):
        self.open_tool(key if key in ('home', 'ai', 'tools') else self._section_last.get(key, key))

    def open_tool(self, key):
        key = canonical_route(key)
        if key not in CATALOG and key not in ('home', 'ai', 'tools'): raise ValueError('未知工具：' + str(key))
        route = CATALOG.get(key)
        if route and route.root == 'debug' and route.panel and self.owner.debug_page.active and route.panel != self.owner.debug_page.mode.currentText():
            self.open_tool(self.current_route)
            self.owner.statusBar().showMessage('调试接口正在运行，请先取消后再切换 RTT / ITM / SCPI')
            return
        self._routing = True
        try:
            self.current_route = key
            self.owner._place_serial_options(key == 'serial_options')
            if key in ('home', 'ai', 'tools'):
                self.section = key; self._current_tool = key; self.page_title.setText(SECTIONS[key])
                self.stack.setCurrentIndex({'home': 0, 'tools': 2, 'ai': 3}[key]); self.subnav.hide(); self.ai_target.hide()
            else:
                route = CATALOG[key]; self.section = route.section; self._current_tool = route.root
                if route.section == 'ai': self.target = route.group
                section = SECTIONS[route.section]
                title = self.target if route.section == 'ai' else route.title
                self.page_title.setText(section if title == section else f'{section} / {title}')
                self.tabs.setCurrentIndex(self._indices[route.root]); self.stack.setCurrentIndex(1); self._select_panel(route)
                self.tabs.updateGeometry()
                self.ai_target.setVisible(route.section == 'ai' and key != 'connections'); self.ai_target.blockSignals(True); self.ai_target.setCurrentText(self.target); self.ai_target.blockSignals(False)
                self._sub_routes = section_routes(route.section, self.target, route.group)
                self.subnav.blockSignals(True)
                while self.subnav.count(): self.subnav.removeTab(0)
                for entry in self._sub_routes: self.subnav.addTab(ui_icon(_tool_glyph(entry)), entry.title)
                selected = next((i for i, r in enumerate(self._sub_routes) if r.key == key), next((i for i, r in enumerate(self._sub_routes) if (r.root, r.panel) == (route.root, route.panel)), 0))
                if key in ('iot', 'debug'):
                    panel = 'http' if key == 'iot' else self.owner.debug_page.mode.currentText()
                    selected = next((i for i, item in enumerate(self._sub_routes) if item.panel == panel), selected)
                self.subnav.setCurrentIndex(selected); self.subnav.blockSignals(False); self.subnav.setVisible(len(self._sub_routes) > 1)
                self._section_last[route.section] = key; self.recent = [key] + [r for r in self.recent if r != key][:7]
            navkey = self.section if self.section in self._items else None
            if self.section == 'ai':
                navkey = key if key in ('ai', 'connections') else ('stm32' if self.target == 'STM32' else 'linux')
                self._items['ai'].setExpanded(True)
            else: self._items['ai'].setExpanded(False)
            self.navigation.setCurrentItem(self._items.get(navkey))
            self._nav_icons()
            for rail_key, button in self.rail_buttons.items():
                button.setChecked(self.section == rail_key)
            self._update_pin()
        finally:
            self._routing = False
        if key == 'home': self.refresh_overview()
        if key == 'connections': self.owner.shared_connections.refresh()
        if key == 'reports' or key.endswith('_reports'): self.owner.reports_page.refresh()
        self.persist(); self.refresh_status()

    def _select_panel(self, route):
        owner = self.owner
        if route.root == 'stm32' and route.panel:
            owner.stm32_page.tabs.setCurrentWidget(owner.stm32_page.panels[route.panel])
        elif route.root == 'linux':
            owner.linux_page.select_panel(route.panel)
        elif route.root == 'iot': owner.network_tools_page.tabs.setCurrentIndex(1 if route.panel == 'mqtt' else 0)
        elif route.root == 'debug':
            owner.debug_page.mode.setVisible(not route.panel)
            if route.panel and not owner.debug_page.active: owner.debug_page.mode.setCurrentText(route.panel)

    def _sub_selected(self, index):
        if not self._routing and 0 <= index < len(self._sub_routes): self.open_tool(self._sub_routes[index].key)

    def open_related(self, key):
        match = next((r for r in section_routes('ai', self.target) if r.root == key), None) if self.section == 'ai' else None
        self.open_tool(match.key if match else key)

    def _on_tab_changed(self, index):
        if self._routing: return
        key = next((key for key, i in self._indices.items() if i == index), None)
        if not key: return
        if self.section == 'ai':
            match = next((r for r in section_routes('ai', self.target) if r.root == key), None)
            if match: key = match.key
        self.open_tool(key)

    def _stm32_changed(self, index):
        if self._routing or self._current_tool != 'stm32': return
        panel = next((key for key, value in self.owner.stm32_page.panels.items() if value is self.owner.stm32_page.tabs.widget(index)), None)
        if not panel: return
        mapping = {'build': 'stm32_build', 'artifacts': 'stm32_artifacts', 'crash': 'stm32_fault', 'gdb': 'stm32_gdb', 'snapshot': 'stm32_snapshot', 'network': 'netdiag'} if self.section == 'ai' else {'build': 'build', 'artifacts': 'artifacts', 'crash': 'fault', 'gdb': 'gdb', 'snapshot': 'snapshot', 'network': 'netdiag'}
        self.open_tool(mapping[panel])

    def _linux_changed(self, index):
        if not self._routing and self._current_tool == 'linux': self.open_tool(('linux', 'linux_command', 'linux_files', 'linux_logs', 'linux_diagnostics')[index])

    def _network_changed(self, index):
        if not self._routing and self._current_tool == 'iot': self.open_tool('mqtt' if index else 'http')

    def _debug_changed(self, value):
        if not self._routing and self._current_tool == 'debug': self.open_tool('stm32_rtt' if self.section == 'ai' and value == 'rtt' else value)

    def _search(self, text):
        self.search_results.clear()
        if not text.strip(): self.search_results.hide(); return
        for route in search(text)[:20]:
            item = QListWidgetItem(SECTIONS[route.section] + ' / ' + (route.group + ' / ' if route.group else '') + route.title)
            item.setIcon(ui_icon(_tool_glyph(route), colors(self)[_route_tone(route)]))
            item.setData(Qt.UserRole, route.key)
            self.search_results.addItem(item)
        if not self.search_results.count():
            item = QListWidgetItem('没有匹配工具'); item.setFlags(Qt.NoItemFlags); self.search_results.addItem(item)
        self.search_results.setCurrentRow(0); self.search_results.show()

    def _activate_first(self): self._activate_result(self.search_results.currentItem())

    def _activate_result(self, item):
        key = item.data(Qt.UserRole) if item else None
        if key: self.search_edit.clear(); self.open_tool(key)

    def refresh_overview(self):
        self.project_list.clear(); self.recent_list.clear(); paths = self.owner._global_store.load().get('recent_projects', [])
        if isinstance(paths, list):
            for path in paths[:6]:
                if isinstance(path, str):
                    item = QListWidgetItem(ui_icon('folder', colors(self)['tx']), path)
                    item.setData(Qt.UserRole, path)
                    self.project_list.addItem(item)
        for key in self.recent:
            route = CATALOG[key]
            item = QListWidgetItem(ui_icon(_tool_glyph(route), colors(self)[_route_tone(route)]), route.title)
            item.setData(Qt.UserRole, key)
            self.recent_list.addItem(item)
        for items, empty in ((self.project_list, self.no_projects), (self.recent_list, self.no_tools)):
            items.setVisible(items.count() > 0)
            empty.setVisible(items.count() == 0)

    def refresh_status(self):
        owner = self.owner
        if not hasattr(owner, 'linux_page'):
            return
        if owner._sender:
            port = owner._connected_port or owner.port_box.currentText()
            baud = owner._connected_baud or owner.baud_box.currentText()
            serial = (f'串口 {port} @ {baud}', 'ok')
        elif getattr(owner, 'reconnect', None) and owner.reconnect.active:
            serial = (f'串口 {owner.reconnect.port} 等待重连', 'warn')
        else:
            serial = ('串口未连接', '')
        forward = ('透传关闭', '')
        if owner._fwd:
            text, tone = network_status(owner._fwd)
            forward = ('透传 ' + text, tone)
        ssh = ('SSH 未连接', '')
        if owner.linux_page.session:
            state = owner.linux_page.session.status()
            ssh = (f"SSH {state['username']}@{state['host']}", 'ok') if state['connected'] else ('SSH 已断开', 'error')
        gdb = ('GDB 已连接', 'ok') if owner.stm32_page.gdb.session else ('GDB 未连接', '')
        states = dict(ssh=ssh, gdb=gdb)
        for kind, shared in owner.shared_connections.links.items():
            active = shared.status()['connected']
            status = '共享' if active else '共享已失联'
            states[kind] = (f'{kind.upper()} {status} · {shared.session_id[:8]}', 'ok' if active else 'error')
        self.connection_status.set_entries([serial, forward, *states.values()])
        jobs = ['烧录'] if owner._flash_busy else []
        pages = [('虚拟串口', owner.simulator_page), ('调试任务', owner.automation_page), ('逐台测试', owner.production_page), ('调试接口', owner.debug_page),
                 ('固件版本库', owner.library_page), ('固件文件', owner.firmware_page), ('显示资源', owner.resources_page), ('HTTP/MQTT', owner.network_tools_page),
                 ('Modbus', owner.modbus_page), ('ESP', owner.esp_page), ('蓝牙', owner.ble_page), ('USB HID', owner.hid_page), ('协议分析', owner.analysis_page), ('工具自检', owner.diagnostics_page)]
        pages += [('STM32/' + key, page) for key, page in owner.stm32_page.panels.items()]
        pages += [('Linux/' + key, getattr(owner.linux_page, key)) for key in ('command', 'files', 'logs', 'diagnostics')]
        for title, page in pages:
            if getattr(page, '_busy', False): jobs.append(title)
        self.task_count.setText(str(len(jobs)))
        self.alarm_count.setText(str(getattr(owner._alert, 'count', 0)))
        self.activity.setText('、'.join(jobs) if jobs else '本窗口暂无运行中的任务')
        self.activity.setToolTip(self.connection_status.toolTip())

    def shutdown(self):
        self.timer.stop(); self.collaboration.shutdown(); self.persist()
