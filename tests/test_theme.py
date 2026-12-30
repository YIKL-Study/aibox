"""批10：应用图标与界面主题样式（视觉优化，不影响功能逻辑）"""
from pathlib import Path

from PySide6.QtGui import QColor, QPalette

from aibox.ui.main_window import APP_ICON_PATH, MainWindow
from aibox.ui.presentation import log_foreground


def test_app_icon_file_exists():
    """图标资源文件存在（由用户提供的头像图生成，多尺寸 .ico）"""
    assert APP_ICON_PATH.exists() and APP_ICON_PATH.stat().st_size > 0


def test_window_icon_loaded(qtbot):
    """主窗口窗口图标已设置（任务栏/标题栏显示自定义图标）"""
    win = MainWindow()
    qtbot.addWidget(win)
    icon = win.windowIcon()
    assert not icon.isNull()
    assert icon.availableSizes(), "图标应包含可用尺寸"
    win.shutdown()


def test_stylesheet_applied(qtbot):
    """主题样式表已应用（按钮/标签页/日志区等统一视觉风格）"""
    win = MainWindow()
    qtbot.addWidget(win)
    assert win.styleSheet().strip(), "窗口应加载 QSS 主题"
    win.ensurePolished()
    win.log_view.ensurePolished()
    assert win.palette().color(QPalette.ColorRole.Window) == QColor("#FFFFFF")
    assert win.log_view.palette().color(QPalette.ColorRole.Base) == QColor("#FFFFFF")
    assert not win.open_btn.icon().isNull()
    assert win.open_btn.graphicsEffect() is not None
    win.shutdown()


def test_light_serial_console_darkens_bright_log_colors():
    assert log_foreground("#1565C0") == QColor("#1565C0")
    assert log_foreground("#FFFFFF").value() <= 118  # 4.5:1 on white


def test_window_geometry_persisted(qtbot, tmp_path):
    """窗口尺寸在关闭时保存，新窗口恢复（布局不被打回默认）"""
    from aibox.core.config import ConfigStore

    cfg_path = tmp_path / "config.json"
    win1 = MainWindow(cfg=ConfigStore(cfg_path))
    qtbot.addWidget(win1)
    # Qt 会把恢复后的窗口限制在屏幕内；测试使用可容纳的非默认尺寸。
    screen = win1.screen().availableGeometry()
    target_width = min(1100, int(screen.width() * 0.8))
    target_height = min(720, int(screen.height() * 0.8))
    win1.resize(target_width, target_height)
    win1.close()
    assert cfg_path.exists(), "关闭时应保存窗口几何"

    win2 = MainWindow(cfg=ConfigStore(cfg_path))
    qtbot.addWidget(win2)
    assert abs(win2.width() - target_width) <= 20 and abs(win2.height() - target_height) <= 20
    win2.shutdown()
