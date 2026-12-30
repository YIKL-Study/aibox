"""flash CLI 子命令测试 —— T6-2（AC-024 烧录侧）"""
import json

from aibox.cli.__main__ import main


def test_cli_flash_success(capsys, monkeypatch, tmp_path):
    """flash --firmware 成功 → 退出码 0、输出 JSON 含进度记录（T6-2，AC-024）"""
    fw = tmp_path / "fw.bin"
    fw.write_bytes(b"\x00" * 16)

    import aibox.flash.daplink as dl

    monkeypatch.setattr(dl, "_open_session", lambda: type("S", (), {
        "close": lambda s: None,
        "target": type("T", (), {
            "memory_map": [type("R", (), {"is_flash": True, "length": 65536})()],
            "flash_erase": lambda s, a, l: None,
            "flash_program": lambda s, a, d: None,
        })(),
    })())
    code = main(["flash", "--firmware", str(fw)])
    out = capsys.readouterr().out
    data = json.loads(out)
    assert code == 0
    assert data["ok"] is True
    assert data["progress"] == [0, 100]  # 进度 0→100 记录


def test_cli_flash_rejects_oversize(capsys, monkeypatch, tmp_path):
    """超容量固件 → 退出码 1、错误到 stderr 含容量提示（T6-2，AC-022 CLI 侧）"""
    fw = tmp_path / "big.bin"
    fw.write_bytes(b"\x00" * 300)

    import aibox.flash.daplink as dl

    monkeypatch.setattr(dl, "_open_session", lambda: type("S", (), {
        "close": lambda s: None,
        "target": type("T", (), {
            "memory_map": [type("R", (), {"is_flash": True, "length": 100})()],
            "flash_erase": lambda s, a, l: None,
            "flash_program": lambda s, a, d: None,
        })(),
    })())
    code = main(["flash", "--firmware", str(fw)])
    err = capsys.readouterr().err
    assert code == 1
    assert "超出" in err or "容量" in err


def test_cli_flash_no_probe(capsys, monkeypatch, tmp_path):
    """无探头 → 退出码 1、错误含'未发现 DAPLink'（T6-2，AC-021 CLI 侧）"""
    fw = tmp_path / "fw.bin"
    fw.write_bytes(b"\x00" * 4)

    import aibox.flash.daplink as dl

    monkeypatch.setattr(
        dl, "_open_session",
        lambda: (_ for _ in ()).throw(RuntimeError("未检测到任何调试探头")),
    )
    code = main(["flash", "--firmware", str(fw)])
    err = capsys.readouterr().err
    assert code == 1
    assert "未发现 DAPLink" in err
