"""Per-window Fusion palettes. Data colors have the same meaning on every page."""
from functools import lru_cache
from pathlib import Path
from string import Template

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication


# Each pair is (light, dark). Use semantic names in both QSS and painter widgets.
_SWATCHES = {
    'canvas': ('#F3F5F9', '#10141D'), 'panel': ('#FFFFFF', '#191F2B'),
    'field': ('#FFFFFF', '#111722'), 'rail': ('#FBFCFE', '#151B26'),
    'subtle': ('#F5F7FB', '#202837'), 'hover': ('#EFF3F9', '#283347'),
    'line': ('#DFE5EE', '#2D3748'), 'edge': ('#CDD6E2', '#3B465B'),
    'text': ('#19273C', '#E7ECF6'), 'secondary': ('#465670', '#BDCAE0'),
    'muted': ('#60708A', '#99ABC5'), 'disabled': ('#8996A9', '#78879F'),
    'accent': ('#245BD7', '#89B4FF'), 'selected': ('#E6EEFF', '#243C63'),
    'primary': ('#275FDB', '#3267DB'), 'over': ('#194DC2', '#2259C9'),
    'onPrimary': ('#FFFFFF', '#FFFFFF'),
    'down': ('#123D9A', '#1F49A6'), 'focus': ('#5686F2', '#73A4FF'),
    'rx': ('#007586', '#4DD7E2'), 'tx': ('#AB5305', '#FFAE67'),
    'ok': ('#087653', '#52D5A5'), 'error': ('#C32D4B', '#FF8498'),
    'violet': ('#7144C9', '#BE9EFF'), 'warn': ('#975D00', '#FACE64'),
    'rxSoft': ('#E0F6F7', '#15383F'), 'txSoft': ('#FFF0DF', '#412C1F'),
    'okSoft': ('#DDF6ED', '#15392F'), 'errorSoft': ('#FFE9EF', '#452431'),
    'violetSoft': ('#F0EAFF', '#32284F'), 'warnSoft': ('#FFF4D2', '#41341D'),
    'accentSoft': ('#E8F0FF', '#22385A'),
}
LIGHT, DARK = ({k: pair[i] for k, pair in _SWATCHES.items()} for i in (0, 1))
THEME_MODES = (('system', '跟随系统'), ('light', '浅色'), ('dark', '深色'))


def is_dark(mode):
    return mode == 'dark' or (mode == 'system' and
                              QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark)


def colors(widget):
    return DARK if widget.window().property('workbenchDark') else LIGHT


def set_tone(label, tone):
    """Qt does not automatically refresh selectors when a property changes."""
    if label.property('tone') != tone:
        label.setProperty('tone', tone)
        if label.testAttribute(Qt.WA_WState_Polished):
            label.style().unpolish(label)
            label.style().polish(label)
            label.update()


def _palette(c):
    palette = QPalette()
    roles = {
        'Window': 'panel', 'WindowText': 'text', 'Base': 'field', 'AlternateBase': 'subtle',
        'Text': 'text', 'PlaceholderText': 'muted', 'Button': 'panel', 'ButtonText': 'text',
        'Highlight': 'selected', 'HighlightedText': 'text', 'Link': 'accent', 'LinkVisited': 'violet',
        'Light': 'panel', 'Mid': 'line', 'Midlight': 'subtle', 'Dark': 'edge', 'Shadow': 'edge',
        'ToolTipBase': 'panel', 'ToolTipText': 'text', 'BrightText': 'error',
    }
    for role, token in roles.items():
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(c[token]))
    for role in (QPalette.Text, QPalette.WindowText, QPalette.ButtonText):
        palette.setColor(QPalette.Disabled, role, QColor(c['disabled']))
    return palette


def configure_workbench_application():
    app = QApplication.instance()
    if app.property('aiboxWorkbenchThemeReady'):
        return
    if app.style().objectName().lower() != 'fusion':
        app.setStyle('Fusion')
    app.setPalette(_palette(LIGHT))
    app.setProperty('aiboxWorkbenchThemeReady', True)


def apply_workbench_theme(window, mode='light'):
    dark = is_dark(mode)
    if window.property('workbenchDark') == dark:
        return False
    window.setProperty('workbenchDark', dark)
    window.setPalette(_palette(DARK if dark else LIGHT))
    window.setStyleSheet(_stylesheet(dark))
    return True


@lru_cache(maxsize=2)
def _stylesheet(dark):
    c = DARK if dark else LIGHT
    tones = []
    for key in ('accent', 'rx', 'tx', 'ok', 'error', 'violet', 'warn', 'muted'):
        bg = c.get(key + 'Soft', c['subtle'])
        tones.append(f'QLabel[tone="{key}"] {{ color: {c[key]}; }}')
        tones.append(f'QLabel[tone="{key}"][pill="true"], QLabel[tone="{key}"][iconBadge="true"]'
                     f' {{ background: {bg}; }}')
    controls = Path(__file__).with_name('controls').as_posix()
    return Template(_QSS).substitute(c, controls=controls) + '\n'.join(tones)


_QSS = """
QMainWindow, QDialog { background: $panel; }
QWidget { color: $text; }
QWidget#toolboxShell, QWidget#toolCanvas, QWidget#overview { background: $canvas; }
QLabel { background: transparent; }
QLabel[muted="true"] { color: $muted; }
QLabel[heading="true"], QLabel[panelTitle="true"] { font-size: 14px; font-weight: 600; }
QLabel[metric="true"] { font-size: 22px; font-weight: 700; }
QLabel[mono="true"], QLabel[telemetry="true"] { font-family: Consolas, 'DejaVu Sans Mono', monospace; }
QLabel[pill="true"] { border-radius: 5px; padding: 3px 8px; font-weight: 600; }
QLabel[iconBadge="true"] { background: $accentSoft; border-radius: 7px; }
QLabel#shellBrand { font-size: 22px; font-weight: 700; }
QLabel#shellTitle { font-size: 20px; font-weight: 700; }
QLabel#shellConnection { color: $secondary; }
QLabel#railCaption { color: $muted; padding: 4px 10px; font-size: 12px; }
QFrame#shellSidebar { background: $rail; border-right: 1px solid $line; }
QTreeWidget#shellNavigation { background: transparent; border: 0; outline: 0; }
QTreeWidget#shellNavigation::item {
    padding: 0 8px; height: 39px; border: 1px solid transparent; border-radius: 7px;
}
QTreeWidget#shellNavigation::item:hover { background: $hover; }
QTreeWidget#shellNavigation::item:selected { background: $selected; color: $accent; }
QTreeWidget#shellNavigation::item:selected:focus { border: 1px solid $focus; }
QTreeWidget#shellNavigation[compact="true"]::item { padding: 0 9px; }
QPushButton[rail="true"] {
    background: transparent; border-color: transparent; text-align: left; padding: 8px 9px;
}
QPushButton[rail="true"]:hover { background: $hover; }
QPushButton[rail="true"]:checked { background: $selected; color: $accent; }
QPushButton[rail="true"]:focus { border-color: $focus; }
QFrame[card="true"], QFrame[serialPanel="true"], QFrame#labPanel {
    background: $panel; border: 1px solid $line; border-radius: 10px;
}
QFrame[divider="true"] { background: $line; }
QSplitter::handle { background: transparent; }
QSplitter::handle:hover { background: $selected; }

QToolBar#workspaceToolbar {
    background: $panel; border-bottom: 1px solid $line; padding: 5px 10px; spacing: 5px;
}
QToolBar::separator { background: $line; width: 1px; margin: 6px 5px; }
QToolBar#workspaceToolbar QToolButton { border-color: transparent; background: transparent; padding: 5px 7px; }
QToolBar#workspaceToolbar QToolButton:hover { background: $hover; }
QToolBar#workspaceToolbar QToolButton:focus { border-color: $focus; }
QToolBar#workspaceToolbar QToolButton::menu-indicator { image: none; }
QLineEdit#toolSearch, QComboBox#themePicker { background: $subtle; border-color: $line; padding: 5px 7px; }
QLineEdit#toolSearch:focus, QComboBox#themePicker:focus { border-color: $focus; }
QTabWidget::pane { border: 0; }
QTabBar { background: transparent; }
QTabBar::tab {
    color: $secondary; background: transparent; padding: 7px 11px; margin-right: 3px;
    border-bottom: 2px solid transparent;
}
QTabBar[compactTabs="true"]::tab { padding: 7px 8px; margin-right: 1px; }
QTabBar::tab:selected { color: $accent; border-bottom-color: $accent; }
QTabBar::tab:hover:!selected { background: $hover; }
QTabBar::scroller { width: 44px; }
QTabBar QToolButton { padding: 1px; border: 0; background: $canvas; }
QTabBar QToolButton:hover { background: $selected; }
QTabBar QToolButton::left-arrow { image: url("$controls/left.svg"); width: 12px; height: 12px; }
QTabBar QToolButton::right-arrow { image: url("$controls/right.svg"); width: 12px; height: 12px; }
QGroupBox {
    background: $panel; border: 1px solid $line; border-radius: 9px;
    margin-top: 11px; padding: 10px 6px 6px; font-weight: 600;
}
QGroupBox::title { left: 10px; top: 1px; padding: 0 5px; color: $secondary; background: $panel; }
QScrollArea { border: none; background: transparent; }

QPushButton, QToolButton {
    color: $text; background: $panel; border: 1px solid $edge; border-radius: 6px; padding: 5px 9px;
}
QPushButton:hover, QToolButton:hover { background: $hover; border-color: $focus; }
QPushButton:pressed, QToolButton:pressed, QPushButton:checked, QToolButton:checked {
    background: $selected; color: $accent; border-color: $focus;
}
QPushButton:focus, QToolButton:focus { border-color: $focus; }
QPushButton:disabled, QToolButton:disabled { color: $disabled; background: $subtle; border-color: $line; }
QPushButton[variant="danger"]:enabled { color: $error; background: $errorSoft; border-color: $errorSoft; }
QPushButton[variant="danger"]:enabled:hover { border-color: $error; }
QPushButton[variant="primary"] { color: #FFFFFF; background: $primary; border-color: $primary; font-weight: 600; }
QPushButton[variant="primary"]:hover { background: $over; border-color: $over; }
QPushButton[variant="primary"]:pressed { background: $down; }
QPushButton[variant="primary"]:disabled { background: $hover; color: $disabled; border-color: $line; }
QPushButton[compactAction="true"] { background: transparent; border-color: transparent; padding: 3px 5px; }
QPushButton[compactAction="true"]:hover, QPushButton[compactAction="true"]:checked { background: $selected; }
QPushButton[compactAction="true"]:focus { border-color: $focus; }
QPushButton[variant="command"] { text-align: left; padding: 7px; background: $subtle; border-color: $line; }
QPushButton[variant="command"]:hover { background: $selected; border-color: $focus; }
QPushButton[variant="link"] { background: transparent; color: $accent; border-color: transparent; padding: 3px 5px; }
QPushButton[variant="link"]:hover { background: $selected; }
QPushButton[variant="favorite"] { background: $panel; border: 1px solid $line; border-radius: 9px; }
QPushButton[variant="favorite"]:hover, QPushButton[variant="favorite"]:focus { background: $rail; border-color: $focus; }
QPushButton[variant="favorite"]:pressed { background: $selected; }
QPushButton[bit="true"] { padding: 3px 0; }
QPushButton[bit="true"]:checked { color: $accent; background: $selected; border-color: $focus; }

QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit, QAbstractItemView {
    background: $field; color: $text; border: 1px solid $edge; border-radius: 6px;
    selection-background-color: $selected; selection-color: $text;
}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { padding: 4px 6px; }
QComboBox::drop-down { width: 18px; border: none; background: transparent; }
QComboBox::down-arrow { image: url("$controls/down.svg"); width: 11px; height: 11px; }
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button { width: 15px; border: none; background: transparent; }
QAbstractSpinBox::up-button:hover, QAbstractSpinBox::down-button:hover { background: $selected; }
QAbstractSpinBox::up-arrow { image: url("$controls/up.svg"); width: 9px; height: 9px; }
QAbstractSpinBox::down-arrow { image: url("$controls/down.svg"); width: 9px; height: 9px; }
QLineEdit:hover, QComboBox:hover, QAbstractSpinBox:hover { border-color: $muted; }
QLineEdit:focus, QComboBox:focus, QAbstractSpinBox:focus, QPlainTextEdit:focus, QTextEdit:focus {
    border-color: $focus;
}
QLineEdit:disabled, QComboBox:disabled, QAbstractSpinBox:disabled, QTextEdit:disabled, QPlainTextEdit:disabled {
    background: $subtle; color: $disabled; border-color: $line;
}
QPlainTextEdit { padding: 5px; font-family: Consolas, 'Cascadia Mono', 'DejaVu Sans Mono', monospace; }
QPlainTextEdit#serialConsole, QPlainTextEdit#simulationLog { border-color: $line; padding: 7px; }
QAbstractItemView { alternate-background-color: $subtle; outline: 0; }
QAbstractItemView::item:selected { background: $selected; color: $text; }
QAbstractItemView::item:hover:!selected { background: $hover; }
QListWidget[recent="true"] { background: $panel; border: 0; }
QListWidget[recent="true"]::item, QListWidget#searchResults::item { padding: 4px; }
QTableView { gridline-color: $line; border-color: $line; }
QHeaderView, QTableCornerButton::section { background: $subtle; border: 0; }
QHeaderView::section { background: $subtle; color: $secondary; border: 0; padding: 6px 7px; font-weight: 600; }
QCheckBox { spacing: 4px; }
QCheckBox::indicator { width: 12px; height: 12px; background: $field; border: 1px solid $muted; border-radius: 3px; }
QCheckBox::indicator:hover, QCheckBox::indicator:focus { border-color: $focus; }
QCheckBox::indicator:checked { background: $primary; border-color: $primary; image: url("$controls/tick.svg"); }
QCheckBox::indicator:indeterminate { background: $selected; border-color: $focus; }
QCheckBox::indicator:disabled { background: $subtle; border-color: $edge; }
QCheckBox::indicator:checked:disabled { background: $disabled; }
QCheckBox:disabled, QLabel:disabled { color: $disabled; }
QSlider:horizontal { min-height: 20px; }
QSlider::groove:horizontal { height: 5px; border-radius: 2px; background: $edge; }
QSlider::sub-page:horizontal { background: $accent; border-radius: 2px; }
QSlider::handle:horizontal { background: $panel; border: 2px solid $accent; width: 10px; margin: -5px 0; border-radius: 7px; }
QSlider::handle:horizontal:hover { background: $selected; }
QSlider::handle:horizontal:disabled { border-color: $disabled; background: $subtle; }
QProgressBar { background: $subtle; text-align: center; color: $text; border-radius: 5px; border: 1px solid $line; }
QProgressBar::chunk { background: $selected; border-radius: 4px; }
QScrollBar { background: transparent; border: none; }
QScrollBar:vertical { width: 10px; margin: 1px; }
QScrollBar:horizontal { height: 10px; margin: 1px; }
QScrollBar::handle { background: $edge; border-radius: 4px; min-height: 24px; min-width: 24px; }
QScrollBar::handle:hover { background: $muted; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QStatusBar { color: $secondary; background: $panel; border-top: 1px solid $line; padding: 2px 7px; }
QStatusBar::item { border: none; }
QStatusBar QLabel { color: $secondary; background: transparent; }
QMenu, QMenuBar { background: $panel; color: $text; }
QMenu { border: 1px solid $edge; padding: 3px; }
QMenu::item:selected, QMenuBar::item:selected { background: $selected; }
QMenu::item:disabled { color: $disabled; }
QToolTip { background: $panel; color: $text; border: 1px solid $edge; padding: 5px; }
"""
