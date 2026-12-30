"""sscom 批 4 测试：打开日志目录⑮（保存日志按钮已移除：日志自动落盘）"""
from aibox.ui.main_window import MainWindow


def _win(qtbot, tmp_path=None):
    win = MainWindow()
    qtbot.addWidget(win)
    if tmp_path is not None:
        win._log_dir = str(tmp_path)  # 测试注入日志目录
    return win


def test_save_log_removed_and_open_dir_present(qtbot):
    """保存日志按钮已移除（自动落盘替代），打开日志目录按钮保留（⑮）"""
    win = _win(qtbot)
    assert not hasattr(win, "btn_save_log")
    assert not hasattr(win, "handle_save_log")
    assert win.btn_open_dir is not None


def test_open_dir_spawns_explorer(tmp_path, qtbot, monkeypatch):
    """点打开日志目录 → 以 explorer 打开目录（⑮；目录不存在则先创建）"""
    calls = []
    win = _win(qtbot, tmp_path)
    monkeypatch.setattr("subprocess.Popen", lambda *a, **k: calls.append(a) or None)
    win.handle_open_dir()
    assert len(calls) == 1
    assert str(tmp_path) in calls[0][0][1] or str(tmp_path) in str(calls[0])
    assert tmp_path.exists()  # 目录已确保存在
