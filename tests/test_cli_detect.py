"""detect CLI 子命令测试 —— T5-3（AC-024）"""
import json

from aibox.cli.__main__ import main


def test_cli_detect_json_output(capsys, monkeypatch):
    """detect --json → 输出含 probe/chip/flash_size 字段、退出码 0（T5-3，AC-024）"""
    import aibox.flash.daplink as dl

    class FakeSession:
        class Probe:
            description = "DAPLink CMSIS-DAP"

        probe = Probe()

        class Target:
            target_name = "stm32f103c8"
            memory_map = []

            @staticmethod
            def read32(addr):
                return 0x411FC231 if addr == 0xE000ED00 else 0x410

        target = Target()

        @staticmethod
        def close():
            pass

    def open_for_detection(*, for_detection):
        assert for_detection is True
        return FakeSession()

    monkeypatch.setattr(dl, "_open_session", open_for_detection)
    code = main(["detect"])
    out = capsys.readouterr().out
    data = json.loads(out)
    assert code == 0
    assert "probe" in data and "chip" in data and "flash_size" in data
    assert data["chip"] == "STM32F103C8"


def test_cli_detect_failure_exit_code(capsys, monkeypatch):
    """detect 失败（无探头）→ 退出码非 0、错误到 stderr 提示（T5-3，AC-021 CLI 侧）"""
    from pyocd.probe.aggregator import DebugProbeAggregator

    monkeypatch.setattr(DebugProbeAggregator, "get_all_connected_probes", lambda: [])
    code = main(["detect"])
    err = capsys.readouterr().err
    assert code != 0
    assert "未检测到烧录器" in err and "DAPLink" not in err


def test_cli_detect_forwards_pyocd_connection_options(capsys, monkeypatch):
    from aibox.flash import daplink

    def detect(self, *, target, probe_id, pack):
        return {"chip": target, "probe_id": probe_id, "pack": pack}

    monkeypatch.setattr(daplink.DaplinkFlasher, "detect", detect)
    code = main(["detect", "--target", "stm32g030f6px", "--probe-id", "STLINK-001",
                 "--pack", "STM32G0xx_DFP.pack"])
    assert code == 0
    assert json.loads(capsys.readouterr().out) == {
        "chip": "stm32g030f6px", "probe_id": "STLINK-001", "pack": "STM32G0xx_DFP.pack"
    }


def test_cli_detect_rejects_pyocd_options_for_serial_flashers(capsys):
    assert main(["detect", "--flasher", "ymodem", "--target", "stm32g030f6px"]) == 1
    assert "仅适用于 pyOCD 烧录器" in capsys.readouterr().err
