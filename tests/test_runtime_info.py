"""批20/批21：运行时发现 —— %APPDATA%/aibox/ 下按 pid 分片，多实例安全自动定位"""

import json
import os

from aibox.cli.__main__ import main as cli_main
from aibox.core import runtime_info


def _fake_appdata(tmp_path, monkeypatch):
    """把发现点指到临时目录，返回 aibox 子目录"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    return tmp_path / "aibox"


def _write_other_instance(d, pid, log_dir, connected=True):
    """手工伪造另一实例的分片文件（模拟并行运行的第二个 GUI）"""
    d.mkdir(parents=True, exist_ok=True)
    data = {
        "pid": pid, "version": "1.0.0",
        "install_dir": str(d.parent), "log_dir": str(log_dir),
        "port": "COM9", "baud": 115200, "connected": connected,
        "updated_at": "2026-10-19 12:00:00",
    }
    path = d / f"runtime_{pid}.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def test_write_and_read_roundtrip(tmp_path, monkeypatch):
    """写入后读回：log_dir 绝对路径化、pid/版本齐全"""
    d = _fake_appdata(tmp_path, monkeypatch)
    runtime_info.write_runtime(tmp_path / "logs", install_dir=tmp_path,
                               port="COM9", baud=115200, connected=True)
    info = runtime_info.read_runtime()
    assert info["log_dir"] == str(tmp_path / "logs")
    assert info["port"] == "COM9" and info["connected"] is True
    assert info["pid"] == os.getpid() and info["version"]


def test_list_empty_returns_empty(tmp_path, monkeypatch):
    """无实例 → 空数组；CLI where 报错非 0"""
    _fake_appdata(tmp_path, monkeypatch)
    assert runtime_info.list_runtime() == []
    assert cli_main(["where"]) != 0


def test_list_contains_self_and_other(tmp_path, monkeypatch):
    """多实例共存：list 含本实例与伪造的他实例，各自 log_dir 独立可读"""
    d = _fake_appdata(tmp_path, monkeypatch)
    monkeypatch.setattr(runtime_info, "_pid_alive", lambda pid: True)  # 桩：伪造 pid 视为存活
    runtime_info.write_runtime(tmp_path / "logs_a")
    _write_other_instance(d, 999999, tmp_path / "logs_b")
    infos = runtime_info.list_runtime()
    log_dirs = {i["log_dir"] for i in infos}
    assert str(tmp_path / "logs_a") in log_dirs
    assert str(tmp_path / "logs_b") in log_dirs
    # 分片互不干扰：read_runtime 按 pid 分别取
    assert runtime_info.read_runtime(999999)["log_dir"].endswith("logs_b")


def test_dead_pid_file_cleaned_by_list(tmp_path, monkeypatch):
    """死进程残留分片被 list 顺手清理且不进结果（异常退出自愈）"""
    d = _fake_appdata(tmp_path, monkeypatch)
    path = _write_other_instance(d, 999999, tmp_path / "logs_b")
    monkeypatch.setattr(runtime_info, "_pid_alive", lambda pid: False)  # 强判死
    assert runtime_info.list_runtime() == []
    assert not path.exists()


def test_update_connection_only_touches_own_file(tmp_path, monkeypatch):
    """update 只改本实例分片，他实例的连接状态不被覆盖"""
    d = _fake_appdata(tmp_path, monkeypatch)
    other = _write_other_instance(d, 999999, tmp_path / "logs_b", connected=True)
    runtime_info.write_runtime(tmp_path / "logs_a")
    runtime_info.update_runtime_connection("COM3", 9600, True)
    # 本实例已改
    assert runtime_info.read_runtime()["port"] == "COM3"
    # 他实例原样保留
    other_data = json.loads(other.read_text(encoding="utf-8"))
    assert other_data["port"] == "COM9" and other_data["connected"] is True


def test_clear_runtime_only_own_file(tmp_path, monkeypatch):
    """clear 只删自己的分片，他实例文件保留"""
    d = _fake_appdata(tmp_path, monkeypatch)
    other = _write_other_instance(d, 999999, tmp_path / "logs_b")
    own = runtime_info.write_runtime(tmp_path / "logs_a")
    runtime_info.clear_runtime()
    assert not own.exists()
    assert other.exists()


def test_where_cli_outputs_json_array(tmp_path, monkeypatch, capsys):
    """aibox where 输出 JSON 数组且退出 0（多实例时含全部存活实例）"""
    d = _fake_appdata(tmp_path, monkeypatch)
    monkeypatch.setattr(runtime_info, "_pid_alive", lambda pid: True)  # 桩：伪造 pid 视为存活
    runtime_info.write_runtime(tmp_path / "logs", install_dir=tmp_path,
                               port="COM9", baud=115200, connected=True)
    _write_other_instance(d, 999999, tmp_path / "logs_b")
    code = cli_main(["where"])
    assert code == 0
    infos = json.loads(capsys.readouterr().out)
    assert isinstance(infos, list) and len(infos) == 2
    assert any(i["log_dir"].endswith("logs") for i in infos)
    assert any(i["log_dir"].endswith("logs_b") for i in infos)


def test_corrupted_file_treated_as_missing(tmp_path, monkeypatch):
    """损坏文件按缺失处理且被清理（AI 引导用户重开软件即自愈）"""
    d = _fake_appdata(tmp_path, monkeypatch)
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"runtime_{os.getpid()}.json"
    path.write_text("{broken", encoding="utf-8")
    assert runtime_info.read_runtime() is None
    assert runtime_info.list_runtime() == []
    assert not path.exists()


def test_legacy_single_file_cleaned(tmp_path, monkeypatch):
    """批20 旧版单文件 runtime.json 被视为残留并清理"""
    d = _fake_appdata(tmp_path, monkeypatch)
    d.mkdir(parents=True, exist_ok=True)
    legacy = d / "runtime.json"
    legacy.write_text("{}", encoding="utf-8")
    assert runtime_info.list_runtime() == []
    assert not legacy.exists()


def test_malformed_records_cannot_hide_a_valid_window(tmp_path, monkeypatch):
    d = _fake_appdata(tmp_path, monkeypatch)
    runtime_info.write_runtime(tmp_path, port='COM9', connected=True, bridge_port=12345)
    for suffix, text in [('123', '[]'), ('456', '{"pid":"456"}'),
                         ('999999999999', '{"pid":999999999999}')]:
        (d / f'runtime_{suffix}.json').write_text(text, encoding='utf-8')
    assert runtime_info.select_gui_bridge('send', 'COM9')['pid'] == os.getpid()
    assert list(d.glob('runtime_*.json')) == [d / f'runtime_{os.getpid()}.json']
