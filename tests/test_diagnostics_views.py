"""Desktop state transitions for saved comparisons and passive monitoring."""
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog, QTreeWidgetItem

from aibox.core.workspace import MemoryStore


@pytest.fixture
def window(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    from aibox.ui.main_window import MainWindow
    win = MainWindow(cfg=MemoryStore())
    win._log_dir = str(tmp_path)
    qtbot.addWidget(win)
    yield win
    win.close()


def test_external_report_after_tree_selection(window, tmp_path, monkeypatch):
    page = window.reports_page
    item = QTreeWidgetItem(page.tree, ['saved.html'])
    item.setData(0, Qt.UserRole, str(tmp_path / 'saved.html'))
    page.tree.setCurrentItem(item)
    page._pick(page.baseline)
    assert page.baseline.text() == str(tmp_path / 'saved.json')
    page._pick(page.current)
    page._comparison((page.baseline.text(), page.current.text()), {'steps': [], 'status': 'passed'})
    external = str(tmp_path / 'other.json')
    monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *args: (external, ''))
    for field in (page.current, page.baseline):
        browse = [action for action in field.actions() if '浏览' in action.toolTip()]
        assert browse
        browse[0].trigger()
        assert field.text() == external
    assert page.comparison is None and not page.save_button.isEnabled()
    assert page.views.currentIndex() == 0 and not page.output.toPlainText()


def test_finished_monitor_discards_late_progress_and_workspace_clears_result(window, tmp_path, qtbot):
    page = window.diagnostics_page
    log = tmp_path / 'sample.log'
    log.write_text('[00:00:00.000] [RX] OK\n', encoding='utf8')
    page._observe(str(log))
    qtbot.waitUntil(lambda: not page.active)
    assert page.last_result and page.live_stats
    summary = page.summary.text()
    page.observation.emit(dict(page.live_stats, status='running', rx_records=100))
    assert page.summary.text() == summary
    window._reset_workspace_views()
    assert page.live_stats is None and page.last_result is None
    assert not page.output.toPlainText() and page.meter.value() == 0
    assert not page.export_button.isEnabled() and not page.stop_button.isEnabled()


def test_blocked_soak_cannot_export_previous_result(window, monkeypatch):
    page = window.diagnostics_page
    page.environment()
    assert page.last_result
    monkeypatch.setattr(window, '_workspace_busy', lambda: True)
    page.soak()
    assert page.last_result is None and not page.export_button.isEnabled()


def test_stopped_monitor_keeps_cancelled_report(window, qtbot):
    page = window.diagnostics_page
    page.monitor_button.click()
    qtbot.waitUntil(lambda: page.live_stats is not None)
    assert page.stop_button.isEnabled() and not page.cancel_button.isEnabled()
    page.stop_button.click()
    assert not page.stop_button.isEnabled()
    qtbot.waitUntil(lambda: not page.active)
    assert page.last_result['status'] == 'cancelled'
    assert page.export_button.isEnabled() and Path(page.last_result['report']).is_file()


def test_previous_error_discarded_when_comparison_input_changes(window, qtbot, tmp_path):
    page = window.reports_page
    page.baseline.setText(str(tmp_path / 'missing.json'))
    page.current.setText(str(tmp_path / 'a.json'))
    page.compare_button.click()
    page.current.setText(str(tmp_path / 'b.json'))
    qtbot.waitUntil(lambda: not page.active)
    assert not page.output.toPlainText()
