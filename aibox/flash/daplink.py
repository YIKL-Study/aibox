"""DAPLink 烧录器：基于 pyOCD 的芯片检测与烧录（T5-2，AC-018/021/023）。

检测流程：打开 pyOCD 会话 → 读 CPUID/DBGMCU_IDCODE/Flash 区 → 组装芯片信息。
pyOCD 连接细节（探头枚举、SWD 协议）由 _open_session 封装，便于测试桩替换。
"""
from aibox.flash.base import Flasher, register_flasher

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


def _list_probes():
    """枚举已连接探头描述列表；枚举失败返回空（可被测试桩替换）"""
    try:
        from pyocd.probe.aggregator import DebugProbeAggregator
        return [p.description for p in DebugProbeAggregator.get_all_connected_probes()]
    except Exception:
        return []


def _open_session(*, target=None, probe_id=None, pack=None):
    """打开 pyOCD 会话（连接 pyOCD 支持的探头，包括 ST-Link）。

    先枚举探头：无探头时立即抛错，避免 pyOCD auto_open 挂起等待交互（AC-021）。
    有探头但连接失败时抛出含原因的 RuntimeError，由 detect 捕获转友好提示。
    """
    from pathlib import Path
    from pyocd.probe.aggregator import DebugProbeAggregator

    options = {}
    if target is not None:
        options["target_override"] = target
    if pack is not None:
        pack_path = Path(pack).expanduser().resolve()
        if not pack_path.is_file() or pack_path.suffix.lower() != ".pack":
            raise ValueError("CMSIS Device Family Pack 文件不存在或扩展名不是 .pack: %s" % pack_path)
        options["pack"] = str(pack_path)

    try:
        probes = DebugProbeAggregator.get_all_connected_probes()
    except Exception as exc:
        raise RuntimeError("探头枚举失败: %s" % (str(exc) or type(exc).__name__)) from exc
    if probe_id is not None:
        probes = [probe for probe in probes if probe.unique_id.casefold() == probe_id.casefold()]
        if not probes:
            raise RuntimeError("未找到 ID 为 %s 的调试探头" % probe_id)
    if not probes:
        raise RuntimeError("未检测到任何调试探头")
    if len(probes) != 1:
        raise RuntimeError("存在多个探头，请使用 detect --probe-id 指定完整探头 ID")
    from pyocd.core.session import Session
    from aibox.core.debug_tools import ResourceLease
    lease=ResourceLease('debug-probes')
    session = None
    try:
        session = Session(probes[0], auto_open=False, **options)
        # auto_open only applies to context entry; this session is returned to a caller.
        session.open()
        return _OwnedSession(session,lease)
    except Exception as exc:
        try:
            if session is not None:
                session.close()
        finally:
            lease.close()
        raise RuntimeError("无法连接探头: %s" % exc) from exc


class _OwnedSession:
    def __init__(self,session,lease):self.session=session;self.lease=lease
    def __getattr__(self,name):return getattr(self.session,name)
    def close(self):
        try:self.session.close()
        finally:self.lease.close()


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
    """DAPLink 烧录器：检测芯片（烧录操作在 T6-1 实现）"""

    name = "daplink"

    def list_probes(self):
        """枚举已连接 DAPLink 探头，返回描述列表；枚举失败返回空（AC-021）"""
        return _list_probes()

    def detect(self, **connection_options):
        """探测调试探头与目标芯片，返回芯片信息 dict（AC-018）。

        可选 target、probe_id 和 pack 参数直接用于创建 pyOCD 会话。

        失败场景（AC-021）：
        - 无探头/连接失败 → RuntimeError 含"未发现 DAPLink"
        - SWD 读失败（断线/接线错） → RuntimeError 含"SWD 连接失败"+"请检查接线"
        """
        try:
            session = _open_session(**connection_options)
        except RuntimeError as exc:
            raise RuntimeError("未发现 DAPLink: %s" % exc) from exc
        try:
            target = session.target
            probe_desc = getattr(getattr(session, "probe", None), "description", "DAPLink")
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
                raise RuntimeError("SWD 连接失败，请检查接线 (%s)" % exc) from exc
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

    def flash(self, firmware_path, progress=None):
        """烧录固件：校验 → 打开会话 → 擦写 → 进度回调（T6-1，AC-019/AC-022）

        校验失败（格式错误/超容量）抛 ValueError 且不写入（AC-022）；
        烧录中硬件异常返回 False（AC-019 边界）；无探头抛含"未发现 DAPLink"的 RuntimeError（AC-021）。
        """
        self.validate(firmware_path)  # 格式/存在/非空校验（AC-022）
        suffix = firmware_path.lower().rsplit(".", 1)[-1]
        # hex 解析提前：格式错误在开销最小处暴露
        if suffix == "hex":
            segments = _parse_hex(firmware_path)
        else:
            segments = _parse_bin(firmware_path)

        try:
            session = _open_session()
        except RuntimeError as exc:
            raise RuntimeError("未发现 DAPLink: %s" % exc)
        try:
            target = session.target
            if not callable(getattr(target,'flash_program',None)):
                # pyOCD's public target API exposes flash through FileProgrammer,
                # not target.flash_erase/flash_program (legacy injected adapters).
                from pyocd.flash.file_programmer import FileProgrammer
                if progress:progress(0)
                FileProgrammer(session,progress=(lambda value:progress(round(value*100))) if progress else None).program(firmware_path,base_address=0x08000000)
                for addr,data in segments:
                    for offset in range(0,len(data),65536):
                        piece=data[offset:offset+65536]
                        if bytes(target.read_memory_block8(addr+offset,len(piece)))!=piece:raise ValueError('烧录后读回校验失败')
                if progress:progress(100)
                return True
            flash_size = self._flash_size(target)
            # 超容量拒绝：总数据不超 Flash（AC-022）
            total = sum(len(d) for _, d in segments)
            end = max(addr + len(d) for addr, d in segments)
            if flash_size and end > 0x08000000 + flash_size:
                raise ValueError(
                    "固件超出 Flash 容量: 结束地址 0x%08X 超出 0x%08X" % (end, 0x08000000 + flash_size)
                )
            last_p = -1  # 跟踪最后上报的进度值，避免重复上报
            if progress:
                progress(0)
                last_p = 0
            try:
                # 先擦除所有涉及页，再写入；进度按写入字节累加
                for addr, data in segments:
                    target.flash_erase(addr, len(data))
                written = 0
                for addr, data in segments:
                    target.flash_program(addr, data)
                    written += len(data)
                    if progress and total:
                        p = int(written * 100 / total)
                        if p != last_p:
                            progress(p)
                            last_p = p
            except Exception:
                return False  # 硬件异常 → 失败返回（不抛未捕获异常）
            # 收尾补 100（循环内已报 100 则不重复）
            if progress and last_p != 100:
                progress(100)
            return True
        finally:
            session.close()
