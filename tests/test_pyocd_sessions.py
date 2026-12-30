"""Exercise real pyOCD Session construction/context entry without attached hardware."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from pyocd.core.helpers import ConnectHelper
from pyocd.core.session import Session
from pyocd.flash.file_programmer import FileProgrammer
from pyocd.probe.aggregator import DebugProbeAggregator

from aibox.core import flash_job, runtime_info
from aibox.core.debug_tools import ResourceLease
from aibox.flash import daplink


@pytest.fixture
def sdk(monkeypatch, tmp_path):
    # Keep the actual Session constructor and context manager: these are the API boundary.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYOCD_PROJECT_DIR", str(tmp_path))
    monkeypatch.setattr(runtime_info, "_runtime_dir", lambda: tmp_path / "runtime")
    state = SimpleNamespace(sessions=[], enumerations=[], programs=[], reads=[],
                            open_error=False, program_error=False, mismatch=False,
                            lock_status=False, register_reads=[])

    def opened(session):
        state.sessions.append(session)
        session.test_open = True
        if state.open_error:
            raise state.open_error

    def closed(session):
        session.test_open = False
        session.test_closed = True

    monkeypatch.setattr(Session, "open", opened)
    monkeypatch.setattr(Session, "close", closed)

    class Target:
        target_name = "stm32f103c8"
        memory_map = [SimpleNamespace(is_flash=True, start=0x08000000, length=128 * 1024)]

        def ready(self):
            assert state.probe.session.test_open, "target accessed before session.open()"

        def is_locked(self):
            self.ready()
            if isinstance(state.lock_status, Exception):
                raise state.lock_status
            return state.lock_status

        def read32(self, address):
            self.ready()
            state.register_reads.append(address)
            if board.target_type == "stm32g030f6px":
                assert address == 0xE000ED00, "Explicit targets only need the ARM CPUID"
                return 0x410CC601
            return {0xE000ED00: 0x411FC231, 0xE0042000: 0x410}[address]

        def read_memory_block8(self, address, size):
            self.ready()
            state.reads.append((address, size))
            offset = address - state.base
            data = state.data[offset:offset + size]
            return bytes(size) if state.mismatch else data

    board = SimpleNamespace(target=Target(), target_type="stm32f103c8")
    state.probe = SimpleNamespace(unique_id="STLINK-TEST-001", description="ST-Link",
                                  create_associated_board=lambda: board)
    state.probes = [state.probe]
    state.board = board

    def enumerate_probes(**kwargs):
        state.enumerations.append(kwargs)
        return state.probes

    monkeypatch.setattr(DebugProbeAggregator, "get_all_connected_probes", enumerate_probes)

    def forbidden_selection(*args, **kwargs):
        pytest.fail("An already selected probe must not go through interactive selection")

    monkeypatch.setattr(ConnectHelper, "session_with_chosen_probe", forbidden_selection)

    def program(programmer, path, **kwargs):
        programmer.session.target.ready()
        state.programs.append((Path(path).read_bytes(), kwargs))
        if state.program_error:
            raise RuntimeError("write failed")

    def programmer_init(programmer, session, **kwargs):
        programmer.session = session

    monkeypatch.setattr(FileProgrammer, "__init__", programmer_init)
    monkeypatch.setattr(FileProgrammer, "program", program)
    state.base = 0x08002000
    state.data = bytes(range(256)) * 257  # Verify both sides of the 64 KiB readback boundary.
    state.firmware = tmp_path / "test.bin"
    state.firmware.write_bytes(state.data)
    return state


def run_worker(tmp_path, sdk, target="stm32f103c8"):
    response = tmp_path / "response.json"
    request = tmp_path / "request.json"
    request.write_text(json.dumps(dict(
        backend="daplink", firmware_path=str(sdk.firmware), base=sdk.base,
        probe_id=sdk.probe.unique_id, target=target, response=str(response)
    )), encoding="utf-8")
    code = flash_job.worker(str(request))
    return code, json.loads(response.read_text(encoding="utf-8"))


def assert_released(sdk):
    assert all(s.test_closed and not s.test_open for s in sdk.sessions)
    # Reacquiring the real OS lease detects locks leaked by exception paths.
    with ResourceLease("debug-probes"):
        pass


@pytest.mark.parametrize("target", ["stm32f103c8", ""])
def test_worker_uses_selected_probe_and_opens_before_programming(tmp_path, sdk, target):
    code, result = run_worker(tmp_path, sdk, target)
    assert code == 0 and result["ok"] and result["verified"]
    assert result["probe_id"] == sdk.probe.unique_id
    assert sdk.enumerations == [{"unique_id": sdk.probe.unique_id}]
    session, = sdk.sessions
    assert session.probe is sdk.probe
    assert session.options.get("target_override") == (target or None)
    assert session.options.get("auto_unlock") is False
    assert session.options.get("connect_mode") == "halt"
    assert session.options.get("resume_on_disconnect") is True
    assert sdk.programs == [(sdk.data, {"base_address": sdk.base})]
    assert sdk.reads == [(sdk.base, 65536), (sdk.base + 65536, 256)]
    assert_released(sdk)


@pytest.mark.parametrize("failure,message", [
    ("open_error", "SWD open failed"),
    ("program_error", "write failed"),
    ("mismatch", "读回校验失败"),
])
def test_worker_failure_closes_session_without_claiming_verified(tmp_path, sdk, failure, message):
    setattr(sdk, failure, RuntimeError(message) if failure == "open_error" else True)
    code, result = run_worker(tmp_path, sdk)
    assert code == 1 and result["ok"] is False
    assert message in result["error"]
    assert "verified" not in result
    if failure == "open_error":
        assert not sdk.programs
        assert "已检测到烧录器" in result["error"] and "ST-Link" in result["error"]
    else:
        assert "连接目标芯片" not in result["error"]
    assert_released(sdk)


@pytest.mark.parametrize("count", [0, 2])
def test_worker_refuses_ambiguous_probe_selection(tmp_path, sdk, count):
    sdk.probes = [sdk.probe] * count
    code, result = run_worker(tmp_path, sdk)
    assert code == 1 and not result["ok"]
    assert ("未找到" if count == 0 else "多个烧录器") in result["error"]
    assert not sdk.sessions and not sdk.programs
    assert_released(sdk)


def test_detection_opens_selected_stlink_and_releases_it(sdk):
    info = daplink.DaplinkFlasher().detect()
    assert info["probe"] == "ST-Link"
    assert info["chip"] == "STM32F103C8"
    assert sdk.enumerations == [{}]
    session, = sdk.sessions
    assert session.probe is sdk.probe
    assert session.options.get("connect_mode") == "attach"
    assert session.options.get("resume_on_disconnect") is False
    assert session.options.get("auto_unlock") is False
    assert_released(sdk)


def test_detection_protects_connection_settings_before_open(tmp_path, sdk):
    # Use actual SDK options, including both per-probe and global configuration.
    (tmp_path / "pyocd.yaml").write_text(
        "auto_unlock: true\nresume_on_disconnect: true\nfrequency: 400000\n"
        "probes:\n  STLINK-TEST-001:\n    connect_mode: under-reset\n",
        encoding="utf-8",
    )
    (tmp_path / "pyocd_user.py").write_text(
        "from pathlib import Path\nPath('user-hook-ran').touch()\n", encoding="utf-8")
    sdk.open_error = RuntimeError("Target not detected")
    with pytest.raises(RuntimeError, match="无法连接目标芯片"):
        daplink.DaplinkFlasher().detect(target="stm32g030f6px", probe_id=sdk.probe.unique_id)
    session, = sdk.sessions
    assert session.options.get("connect_mode") == "attach"
    assert session.options.get("auto_unlock") is False
    assert session.options.get("resume_on_disconnect") is False
    assert session.options.get("frequency") == 400000
    assert session.options.get("target_override") == "stm32g030f6px"
    assert not (tmp_path / "user-hook-ran").exists()
    assert not sdk.programs and not sdk.register_reads
    assert_released(sdk)


@pytest.mark.parametrize("status,reason", [(True, "已锁定"), (RuntimeError("lock read failed"), "lock read failed")])
def test_lock_check_stops_before_chip_identification_or_programming(tmp_path, sdk, status, reason):
    sdk.lock_status = status
    flasher = daplink.DaplinkFlasher()
    with pytest.raises(RuntimeError, match=reason) as detection:
        flasher.detect()
    with pytest.raises(RuntimeError, match=reason) as flashing:
        flasher.flash(str(sdk.firmware))
    code, result = run_worker(tmp_path, sdk)
    assert code == 1 and not result["ok"] and "verified" not in result
    assert str(detection.value) == str(flashing.value) == result["error"]
    assert "ST-Link" in result["error"] and "自动解锁" in result["error"]
    assert len(sdk.sessions) == 3
    assert all(s.options.get("auto_unlock") is False for s in sdk.sessions)
    assert not sdk.programs and not sdk.register_reads and not sdk.reads
    assert_released(sdk)


def test_detection_finds_g030_using_full_probe_id_and_pack(sdk, tmp_path):
    sdk.board.target_type = "stm32g030f6px"
    other_probe = SimpleNamespace(unique_id=sdk.probe.unique_id + "-OTHER")
    sdk.probes.append(other_probe)
    pack = tmp_path / "STM32G0xx_DFP.pack"
    pack.touch()  # The fake board replaces pack loading. Test option forwarding.
    flasher = daplink.DaplinkFlasher()

    with pytest.raises(RuntimeError, match="未找到"):
        flasher.detect(probe_id="STLINK")
    assert not sdk.sessions

    info = flasher.detect(target="stm32g030f6px", probe_id=sdk.probe.unique_id.lower(), pack=pack)
    session, = sdk.sessions
    assert session.probe is sdk.probe
    assert session.options.get("target_override") == "stm32g030f6px"
    assert session.options.get("pack") == str(pack)
    assert session.options.get("auto_unlock") is False
    assert session.options.get("connect_mode") == "attach"
    assert session.options.get("resume_on_disconnect") is False
    assert info["chip"] == "STM32G030F6PX"
    assert info["core"] == "Cortex-M0+"
    assert info["chip_source"] == "configured_target"
    assert info["series"] == ""
    assert_released(sdk)


def test_detection_closes_partially_open_session_on_failure(sdk):
    sdk.open_error = RuntimeError("SWD open failed")
    with pytest.raises(RuntimeError, match="SWD open failed"):
        daplink._open_session()
    assert len(sdk.sessions) == 1
    assert_released(sdk)


@pytest.mark.parametrize("count", [0, 2])
def test_detection_refuses_missing_or_multiple_probes(sdk, count):
    sdk.probes = [sdk.probe] * count
    with pytest.raises(RuntimeError, match="未检测到烧录器|多个烧录器"):
        daplink._open_session()
    assert not sdk.sessions
    assert_released(sdk)


def test_detected_stlink_without_target_reports_chip_failure_on_all_paths(tmp_path, sdk):
    from pyocd.core import exceptions

    sdk.probe.description = "ST-Link V2"
    sdk.open_error = exceptions.Error(
        "Target not detected. Check connection to target. Potentially reduce debug clock.")
    flasher = daplink.DaplinkFlasher()
    with pytest.raises(RuntimeError) as detected:
        flasher.detect()
    with pytest.raises(RuntimeError) as flashed:
        flasher.flash(str(sdk.firmware))
    code, result = run_worker(tmp_path, sdk)
    assert code == 1 and not result["ok"] and not sdk.programs
    assert str(detected.value) == str(flashed.value) == result["error"]
    for text in ("已检测到烧录器", "ST-Link V2", "目标芯片", "供电", "SWDIO", "SWCLK", "GND"):
        assert text in result["error"]
    assert "DAPLink" not in result["error"]
    assert len(sdk.sessions) == 3
    assert_released(sdk)


def test_probe_enumeration_and_access_failures_are_not_missing_targets(sdk, monkeypatch):
    sdk.probe.description = "J-Link"
    sdk.open_error = PermissionError("USB access denied")
    with pytest.raises(RuntimeError, match="已检测到烧录器.*J-Link.*USB access denied") as error:
        daplink.DaplinkFlasher().detect()
    assert "目标芯片" not in str(error.value)
    assert_released(sdk)

    def fail_enumeration(**kwargs):
        raise OSError("USB unavailable")

    monkeypatch.setattr(DebugProbeAggregator, "get_all_connected_probes", fail_enumeration)
    with pytest.raises(RuntimeError, match="烧录器枚举失败.*USB unavailable") as error:
        daplink.DaplinkFlasher().detect()
    assert "未检测到" not in str(error.value)


def test_busy_probe_keeps_device_name_and_never_opens_session(tmp_path, sdk):
    with ResourceLease("debug-probes"):
        with pytest.raises(RuntimeError, match="已检测到烧录器.*ST-Link.*占用") as error:
            daplink.DaplinkFlasher().detect()
        code, result = run_worker(tmp_path, sdk)
    assert code == 1 and result["error"] == str(error.value)
    assert not sdk.sessions and not sdk.programs
    assert_released(sdk)


def test_probe_falls_back_to_product_name_when_description_unavailable(sdk):
    sdk.probe.description = " "
    sdk.probe.product_name = "STLINK-V3"
    assert daplink.DaplinkFlasher().detect()["probe"] == "STLINK-V3"
    sdk.open_error = RuntimeError("Target not detected")
    with pytest.raises(RuntimeError, match="已检测到烧录器.*STLINK-V3.*目标芯片"):
        daplink.DaplinkFlasher().detect()
    assert_released(sdk)


def test_unsupported_chip_is_distinct_from_a_missing_target(sdk):
    from pyocd.core import exceptions

    sdk.open_error = exceptions.TargetSupportError("Unknown target testchip")
    with pytest.raises(RuntimeError, match="已检测到烧录器.*ST-Link.*testchip.*CMSIS") as error:
        daplink.DaplinkFlasher().detect(target="testchip")
    assert "SWDIO" not in str(error.value)
    assert_released(sdk)


def test_legacy_flash_entry_opens_before_programming_and_verifies(sdk):
    sdk.base = 0x08000000
    assert daplink.DaplinkFlasher().flash(str(sdk.firmware))
    session, = sdk.sessions
    assert session.options.get("auto_unlock") is False
    assert session.options.get("connect_mode") == "halt"
    assert session.options.get("resume_on_disconnect") is True
    assert sdk.programs == [(sdk.data, {"base_address": sdk.base})]
    assert len(sdk.reads) == 2
    assert_released(sdk)


def test_clock_applies_to_detect_and_program_and_blocks_overflow(sdk, tmp_path):
    flasher = daplink.DaplinkFlasher()
    flasher.detect(frequency=400000)
    assert sdk.sessions[-1].options.get('frequency') == 400000
    assert flasher.flash(str(sdk.firmware), base=sdk.base, frequency=800000)
    assert sdk.sessions[-1].options.get('frequency') == 800000
    sdk.board.target.memory_map[0].length = 65536
    code, result = run_worker(tmp_path, sdk)
    assert code == 1 and 'Flash' in result['error'] and len(sdk.programs) == 1
    assert_released(sdk)


@pytest.mark.parametrize('mode', ['passed', 'port_busy', 'bad_readback', 'no_boot'])
def test_monitored_flash_reserves_port_then_discards_stale_input_before_one_reset(
        tmp_path, sdk, monkeypatch, mode):
    events = []
    sdk.mismatch = mode == 'bad_readback'

    class Monitor:
        timeout = .05
        data = b'READY stale'

        def __enter__(self):
            events.append('open')
            if mode == 'port_busy':
                raise OSError('busy')
            return self

        def __exit__(self, *_):
            events.append('close')

        def reset_input_buffer(self):
            assert sdk.reads
            events.append('clear')
            self.data = b''

        def read(self, n):
            result, self.data = self.data[:2], self.data[2:]
            return result

    connection = Monitor()

    def reset():
        events.append('reset')
        if mode == 'passed':
            connection.data = b'new READY'

    monkeypatch.setattr('serial.Serial', lambda **kwargs: connection)
    monkeypatch.setattr(sdk.board.target, 'reset', reset, raising=False)
    request = tmp_path / 'monitor.json'
    response = tmp_path / 'result.json'
    request.write_text(json.dumps(dict(
        backend='daplink', firmware_path=str(sdk.firmware), base=sdk.base,
        probe_id=sdk.probe.unique_id, target='', port='SIM', baud=115200,
        startup=dict(reset=True, expect='READY', timeout=.1), response=str(response)
    )), encoding='utf8')
    result = flash_job.worker(str(request))
    data = json.loads(response.read_text(encoding='utf8'))
    if mode == 'port_busy':
        assert result == 1 and not sdk.programs
    elif mode == 'bad_readback':
        assert result == 1 and events == ['open', 'close']
    else:
        assert result == 0 and events == ['open', 'clear', 'reset', 'close']
        assert data['startup']['expected_found'] is (mode == 'passed')
        assert 'stale' not in data['startup']['reply_text']
    assert_released(sdk)
