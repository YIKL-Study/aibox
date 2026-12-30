"""基于 pyOCD 的烧录器检测与固件烧录。保留 daplink 作为配置和 CLI 标识。

检测流程：打开 pyOCD 会话 → 读 CPUID/DBGMCU_IDCODE/Flash 区 → 组装芯片信息。
pyOCD 连接细节（探头枚举、SWD 协议）由 _open_session 封装，便于测试桩替换。
"""
import os
from contextlib import ExitStack

from aibox.flash.base import Flasher, register_flasher
from aibox.flash.preflight import DEFAULT_BASE, check_regions, snapshot, validate_options, verify_image

PROBE_SUPPORT = "支持 DAPLink（CMSIS-DAP）、ST-Link V2/V3、J-Link（需 SEGGER 驱动）和 Picoprobe。"
DETECT_NOTE = "pyOCD 检测会连接芯片，不主动请求暂停、复位或自动解锁。芯片初始化仍可能影响运行状态。"

# ARM CPUID 寄存器 (0xE000ED00) PARTNO 字段 → 内核名（CMSIS 规范）
# CPUID 位 [15:4] 为 PARTNO。
_CORE_NAMES = {
    0xC10: "Cortex-M0",
    0xC60: "Cortex-M0+",
    0xC23: "Cortex-M3",
    0xC24: "Cortex-M4",
    0xC27: "Cortex-M7",
    0xD20: "Cortex-M23",
    0xD22: "Cortex-M33",
}

# STM32 DBGMCU_IDCODE (0xE0042000) 低 12 位 DEV_ID → 系列名
# 依据 RM0008/RM0090 等参考手册的 DEV_ID 表
_DEV_SERIES = {
    0x410: "STM32F1", 0x412: "STM32F1_LD",
    0x414: "STM32F2", 0x415: "STM32F4",
    0x418: "STM32F4_Dev",
    0x419: "STM32F1_HD",
    0x420: "STM32F1_Medium",
    0x422: "STM32F405",
    0x430: "STM32F411",
    0x431: "STM32F446",
    0x432: "STM32F7",
    0x435: "STM32L4",
    0x437: "STM32L0",
    0x439: "STM32L1",
    0x446: "STM32F1",
    0x448: "STM32F3",
    0x450: "STM32H7",
    0x458: "STM32G0",
    0x460: "STM32G4",
    0x470: "STM32MP1",
}


def _probe_name(probe):
    """优先显示设备自报的名称。部分驱动在设备断开后无法读取描述。"""
    for field in ("description", "product_name"):
        try:
            name = getattr(probe, field, None)
        except Exception:
            continue
        if isinstance(name, str) and name.strip():
            return name.strip()
    return "型号未知"


def _list_probes():
    """枚举已连接探头描述列表；枚举失败返回空（可被测试桩替换）"""
    try:
        from pyocd.probe.aggregator import DebugProbeAggregator
        return [_probe_name(p) for p in DebugProbeAggregator.get_all_connected_probes()]
    except Exception:
        return []


def connected_probes():
    """Return the complete IDs without opening a programming session."""
    try:
        from pyocd.probe.aggregator import DebugProbeAggregator
        return [dict(name=_probe_name(p), probe_id=str(p.unique_id or ''))
                for p in DebugProbeAggregator.get_all_connected_probes()]
    except Exception as exc:
        raise RuntimeError(f'烧录器枚举失败（{str(exc) or type(exc).__name__}）') from exc


def reserve_probe(resources, probe_id=None, *, exact_id=True):
    """选中并预留烧录器。检测按完整 ID 匹配，自动化任务沿用 pyOCD 的 ID 筛选方式。"""
    from aibox.core.debug_tools import ResourceLease

    try:
        from pyocd.probe.aggregator import DebugProbeAggregator

        if exact_id:
            probes = DebugProbeAggregator.get_all_connected_probes()
            if probe_id is not None:
                probes = [p for p in probes if (p.unique_id or "").casefold() == probe_id.casefold()]
        else:
            probes = DebugProbeAggregator.get_all_connected_probes(unique_id=probe_id)
    except Exception as exc:
        raise RuntimeError(f"烧录器枚举失败（{str(exc) or type(exc).__name__}）") from exc
    if not probes:
        if probe_id is not None:
            raise RuntimeError(f"未找到 ID 为 {probe_id} 的烧录器，请核对设备编号和 USB 连接。")
        raise RuntimeError("未检测到烧录器，请检查 USB 连接、驱动和设备访问权限。")
    if len(probes) > 1:
        raise RuntimeError("检测到多个烧录器，请在列表选择或用 --probe-id 指定完整 ID，自动化任务可设置 probe_id。")
    probe = probes[0]
    try:
        resources.enter_context(ResourceLease("debug-probes"))
    except ValueError as exc:
        raise RuntimeError(
            f"已检测到烧录器（{_probe_name(probe)}），但调试资源正被占用。请检查其他检测、烧录任务或 GDB 会话。"
        ) from exc
    return probe


def connect_probe(resources, probe, **options):
    """禁止连接时自动解锁，确认目标可访问后再交给检测或烧录流程。"""
    from pyocd.core import exceptions
    from pyocd.core.session import Session

    name = _probe_name(probe)
    try:
        # On supported protected chips pyOCD can erase the target during open().
        session = resources.enter_context(Session(probe, auto_open=True, auto_unlock=False, **options))
    except Exception as exc:
        reason = str(exc) or type(exc).__name__
        found = f"已检测到烧录器（{name}），"
        # pyOCD reports a failed debug-port handshake as a generic Error.
        if "target not detected" in reason.casefold():
            message = "但无法连接目标芯片。请检查目标板供电和 GND、SWDIO、SWCLK 接线，必要时降低调试时钟。"
        elif isinstance(exc, exceptions.TargetSupportError):
            message = f"但无法加载目标芯片配置（{reason}）。请核对 pyOCD 目标名称和 CMSIS 设备包。"
        elif isinstance(exc, exceptions.TargetError):
            message = f"但目标芯片初始化失败（{reason}）。请检查目标板供电、调试接线和芯片型号。"
        elif isinstance(exc, (exceptions.ProbeError, PermissionError)):
            message = f"但无法访问烧录器（{reason}）。请检查 USB 连接、驱动、权限及设备占用情况。"
        else:
            message = f"但无法打开调试会话（{reason}）。"
        raise RuntimeError(found + message) from exc

    # Some targets open successfully despite read protection. Do not try to
    # identify or program them. The caller's ExitStack still owns the session.
    try:
        is_locked = getattr(session.target, "is_locked", None)
        locked = is_locked() if callable(is_locked) else False
    except Exception as exc:
        raise RuntimeError(
            f"已检测到烧录器（{name}），但无法确认芯片保护状态（{exc}）。已停止操作，未请求自动解锁。"
        ) from exc
    if locked:
        raise RuntimeError(f"已检测到烧录器（{name}），但目标芯片已锁定。已停止操作，未请求自动解锁或擦除。")
    return session


def _open_session(*, target=None, probe_id=None, pack=None, frequency=None, for_detection=False):
    """校验参数后打开唯一匹配的烧录器，会话关闭时释放设备锁。"""
    from pathlib import Path

    validate_options(target=target, probe_id=probe_id, pack=pack, frequency=frequency)
    options = {}
    if frequency is not None:
        options["frequency"] = frequency
    if for_detection:
        # Keep target/pack and clock settings, but do not allow project hooks
        # to change the detection policy before pyOCD connects. None triggers
        # automatic discovery of pyocd_user.py, so supply an empty script.
        options.update(connect_mode="attach", resume_on_disconnect=False, user_script=os.devnull)
    if target is not None:
        options["target_override"] = target
    if pack is not None:
        options["pack"] = str(Path(pack).expanduser().resolve())

    with ExitStack() as resources:
        probe = reserve_probe(resources, probe_id)
        session = connect_probe(resources, probe, **options)
        return _OwnedSession(session, resources.pop_all())


class _OwnedSession:
    def __init__(self, session, resources):
        self.session = session
        self.resources = resources

    def __getattr__(self, name):
        return getattr(self.session, name)

    def close(self):
        self.resources.close()


def _decode_core(cpuid):
    """由 CPUID 寄存器值解码内核名；未知 PARTNO 返回原始十六进制"""
    partno = (cpuid >> 4) & 0xFFF
    return _CORE_NAMES.get(partno, "Unknown(0x%03X)" % partno)


def _decode_series(dev_id):
    """由 DBGMCU DEV_ID 解码芯片系列；未收录返回空串"""
    return _DEV_SERIES.get(dev_id & 0xFFF, "")


def _parse_hex(path):
    """复用固件工具的严格 Intel HEX 解析，返回待写入的地址/数据段。

    支持 00–05 记录；03/05 为启动地址元数据，不改变数据地址或作为
    固件字节写入。长度、校验、EOF 和地址重叠等在接触硬件前校验。
    """
    from aibox.core.firmware import load_image
    image = load_image(path)
    return [(segment.address, segment.read(segment.address, segment.size))
            for segment in image.segments]


def _parse_bin(path):
    """解析 .bin → [(基址 0x08000000, 数据)] 单段（T6-1，内部 Flash 起始地址）"""
    from pathlib import Path
    data = Path(path).read_bytes()
    return [(0x08000000, data)]


@register_flasher
class DaplinkFlasher(Flasher):
    """通过 pyOCD 支持的烧录器检测和烧写目标芯片。"""

    name = "daplink"

    def list_probes(self):
        """枚举已连接烧录器，返回描述列表。"""
        return _list_probes()

    def detect(self, **connection_options):
        """按可选的 target、probe_id 和 pack 参数检测烧录器和芯片。"""
        session = _open_session(for_detection=True, **connection_options)
        try:
            target = session.target
            probe_desc = _probe_name(getattr(session, "probe", None))
            # pyOCD stores the configured target type on Board for built-in and pack targets.
            board = getattr(session, "board", None)
            chip = getattr(board, "target_type", None) or getattr(target, "target_name", "")
            chip = str(chip or "").upper()
            explicit_target = connection_options.get("target") is not None
            try:
                cpuid = target.read32(0xE000ED00)
                # With an explicit pyOCD target, verify SWD using the ARM CPUID only.
                # Preserve the legacy family lookup for calls without a target.
                series = "" if explicit_target else _decode_series(target.read32(0xE0042000))
            except Exception as exc:
                raise RuntimeError(
                    f"已检测到烧录器（{probe_desc}），但读取目标芯片信息失败（{exc}）。请检查 SWD 接线和芯片型号。"
                ) from exc
            info = {
                "probe": probe_desc,
                "chip": chip,
                "core": _decode_core(cpuid),
                "flash_size": self._flash_size(target),
                "series": series,
            }
            if explicit_target:
                info["chip_source"] = "configured_target"
            return info
        finally:
            session.close()

    @staticmethod
    def _flash_size(target):
        """从 memory_map 提取 flash region 容量；无 flash region 返回 0"""
        mmap = getattr(target, "memory_map", None)
        if not mmap:
            return 0
        try:
            for region in mmap:
                if getattr(region, "is_flash", False):
                    return int(region.length)
        except Exception:
            return 0
        return 0

    @staticmethod
    def validate(firmware_path):
        """烧录前校验固件：扩展名与非空检查（AC-022），通过返回字节数

        超 Flash 容量的拒绝在 flash 时结合 detect 结果执行（T6-1）。
        """
        from pathlib import Path
        p = Path(firmware_path)
        if p.suffix.lower() not in (".hex", ".bin"):
            raise ValueError("固件格式错误: 仅支持 .hex/.bin（%s）" % p.name)
        if not p.exists():
            raise ValueError("固件文件不存在: %s" % p)
        size = p.stat().st_size
        if size == 0:
            raise ValueError("固件文件为空: %s" % p.name)
        return size

    def check(self, firmware_path, *, base=DEFAULT_BASE, check_target=False, **options):
        """Offline by default. A requested live check only opens an attach session."""
        validate_options(base=base, **options)
        with snapshot(firmware_path, base) as (path, image, sha):
            info = image.info()
            result = dict(ok=True, written=False, target_checked=False, sha256=sha,
                          start=image.start, end=image.end, data_bytes=info['data_bytes'],
                          segment_count=len(info['segments']), address_source='hex' if path.endswith('.hex') else 'base',
                          settings=options)
            if check_target:
                session = _open_session(for_detection=True, **options)
                try:
                    result.update(flash_regions=check_regions(image, session.target),
                                  probe_id=session.probe.unique_id, probe=_probe_name(session.probe),
                                  target_checked=True)
                finally:
                    session.close()
            return result

    def flash(self, firmware_path, progress=None, *, base=DEFAULT_BASE, **options):
        """Check the same bytes and memory map that are used for programming."""
        validate_options(base=base, **options)
        self.verified_sha256 = None
        self.actual_probe_id = None
        with snapshot(firmware_path, base) as (path, image, sha):
            session = _open_session(**options)
            try:
                self.actual_probe_id = getattr(getattr(session, 'probe', None), 'unique_id', None)
                target = session.target
                check_regions(image, target)
                if progress:
                    progress(0)
                if callable(getattr(target, 'flash_program', None)):
                    return self._legacy_write(target, image, progress)

                from pyocd.flash.file_programmer import FileProgrammer
                callback = (lambda value: progress(min(99, round(value * 100)))) if progress else None
                FileProgrammer(session, progress=callback).program(path, base_address=base)
                verify_image(image, target)
                self.verified_sha256 = sha
                if progress:
                    progress(100)
                return True
            finally:
                session.close()

    @staticmethod
    def _legacy_write(target, image, progress):
        """Compatibility for existing erase/program adapters."""
        total = sum(seg.size for seg in image.segments)
        try:
            for seg in image.segments:
                target.flash_erase(seg.address, seg.size)
            written = last = 0
            for seg in image.segments:
                target.flash_program(seg.address, seg.read(seg.address, seg.size))
                written += seg.size
                percent = written * 100 // total
                if progress and percent != last:
                    progress(percent)
                    last = percent
        except Exception:
            return False
        return True
