"""ELF/source lookup and offline Cortex-M fault explanation; never connects a probe."""
import re
from pathlib import Path
from aibox.core.process_tools import cancelled, executable, fingerprint, resolve_path, run_process

FAULTS = {
    0: ('IACCVIOL', '执行了 MPU 不允许取指的地址'),
    1: ('DACCVIOL', '访问了 MPU 不允许的数据地址'),
    3: ('MUNSTKERR', '异常返回时内存管理出栈失败'),
    4: ('MSTKERR', '异常进入时内存管理压栈失败'),
    5: ('MLSPERR', '浮点延迟压栈发生内存管理错误'),
    7: ('MMARVALID', 'MMFAR 地址有效'),
    8: ('IBUSERR', '取指发生总线错误'),
    9: ('PRECISERR', '精确数据总线错误，可结合故障指令定位'),
    10: ('IMPRECISERR', '非精确总线错误，当前 PC 不一定是故障指令'),
    11: ('UNSTKERR', '异常返回时总线出栈失败'),
    12: ('STKERR', '异常进入时总线压栈失败'),
    13: ('LSPERR', '浮点延迟压栈发生总线错误'),
    15: ('BFARVALID', 'BFAR 地址有效'),
    16: ('UNDEFINSTR', '执行了未定义指令'),
    17: ('INVSTATE', '处理器状态非法，检查 Thumb 状态和跳转目标'),
    18: ('INVPC', '异常返回值或返回上下文非法'),
    19: ('NOCP', '访问了未启用或不存在的协处理器/FPU'),
    24: ('UNALIGNED', '启用对齐检查时出现未对齐访问'),
    25: ('DIVBYZERO', '启用除零陷阱时发生整数除零'),
}
CORES = ('cortex-m0', 'cortex-m0+', 'cortex-m3', 'cortex-m4', 'cortex-m7', 'cortex-m23', 'cortex-m33')


def u32(value, name='地址/寄存器'):
    if type(value) is int:
        result = value
    elif isinstance(value, str) and re.fullmatch(r'(?:0[xX][0-9a-fA-F]+|[0-9]+)', value.strip()):
        result = int(value.strip(), 16 if value.strip().lower().startswith('0x') else 10)
    else:
        raise ValueError(name + ' 须为整数或带 0x 前缀的十六进制文本')
    if not 0 <= result <= 0xffffffff:
        raise ValueError(name + ' 超出 32 位范围')
    return result


def elf_info(elf, base_dir=None, cancel=None):
    from elftools.elf.elffile import ELFFile
    from elftools.common.exceptions import ELFError
    path = resolve_path(elf, base_dir)
    info = fingerprint(path, cancel)
    try:
        with path.open('rb') as stream:
            if stream.read(4) != b'\x7fELF':
                raise ValueError('选择的不是 ELF/AXF 文件')
            stream.seek(0)
            image = ELFFile(stream)
            if image.num_sections() > 8192 or image.num_segments() > 4096:
                raise ValueError('ELF 段/节数量超过限制')
            info.update(machine=image['e_machine'], bits=image.elfclass, little_endian=image.little_endian,
                        entry=image['e_entry'], has_debug_info=image.get_section_by_name('.debug_info') is not None,
                        sections=[dict(name=s.name, address=s['sh_addr'], size=s['sh_size'])
                                  for s in image.iter_sections() if s['sh_flags'] & 2][:128])
    except ELFError as exc:
        raise ValueError('ELF 格式错误：' + str(exc)) from exc
    after = path.stat()
    if (after.st_size, after.st_mtime_ns) != (info['size'], info['mtime_ns']):
        raise ValueError('ELF 正在变化，请等待生成完成后重试读取')
    return info


def symbolize(elf, addresses, addr2line='', timeout=10, base_dir=None, cancel=None, register=None):
    if not isinstance(addresses, list) or not 1 <= len(addresses) <= 128:
        raise ValueError('地址列表须为 1–128 项')
    info = elf_info(elf, base_dir, cancel)
    arm = info['machine'] == 'EM_ARM'
    originals = [u32(v) for v in addresses]
    normalized = [v & ~1 if arm else v for v in originals]
    tool = executable(addr2line, ('arm-none-eabi-addr2line', 'llvm-addr2line', 'addr2line'), base_dir)
    result = run_process([tool, '-a', '-f', '-C', '-i', '-e', info['path'],
                          *[f'0x{v:x}' for v in normalized]], timeout=timeout, cancel=cancel, register=register)
    if result['status'] != 'passed' or result['truncated']:
        raise ValueError('地址定位未完成：' + result['status'] + '\n' + result['output'])
    groups = []
    for line in result['output'].splitlines():
        if re.fullmatch(r'0x[0-9a-fA-F]+', line.strip()):
            groups.append([])
        elif groups:
            groups[-1].append(line)
    if len(groups) != len(originals):
        raise ValueError('addr2line 输出不完整或格式不受支持')
    values = []
    for original, address, lines in zip(originals, normalized, groups):
        frames = []
        for index in range(0, len(lines) - 1, 2):
            location = lines[index + 1]
            match = re.match(r'^(.*):(\d+|\?)(?:\s.*)?$', location)
            frames.append(dict(function=lines[index], location=location,
                               file=match[1] if match else None,
                               line=int(match[2]) if match and match[2].isdigit() else None))
        values.append(dict(original=f'0x{original:08x}', address=f'0x{address:08x}',
                           thumb_bit_cleared=original != address, frames=frames,
                           resolved=any(f['function'] != '??' or f.get('line') for f in frames)))
    return dict(elf=info, tool=tool, addresses=values,
                note='符号必须来自与运行固件匹配的 ELF；返回地址未自动减指令长度。')


def decode_fault(registers=None, stack=None, core='cortex-m4', text=''):
    if core not in CORES:
        raise ValueError('未知 Cortex-M 型号')
    allowed = {'cfsr', 'hfsr', 'dfsr', 'mmfar', 'bfar', 'shcsr', 'pc', 'lr', 'sp', 'msp', 'psp', 'xpsr'}
    if not isinstance(registers or {}, dict) or set(registers or {}) - allowed:
        raise ValueError('未知故障寄存器字段')
    if not isinstance(text, str) or len(text) > 65536:
        raise ValueError('故障日志须为最多 64 KiB 文本')
    extracted = {}
    for key, value in re.findall(r'\b(CFSR|HFSR|DFSR|MMFAR|BFAR|SHCSR|PC|LR|SP|MSP|PSP|XPSR)\s*[:=]\s*(0x[0-9a-fA-F]+|[0-9]+)', text, re.I):
        extracted[key.lower()] = u32(value, key)
    extracted.update({key: u32(value, key) for key, value in (registers or {}).items()})
    if stack is not None:
        if not isinstance(stack, list) or len(stack) != 8:
            raise ValueError('stack 须为基础异常帧的 8 个字：r0,r1,r2,r3,r12,lr,pc,xpsr')
        frame = dict(zip(('r0', 'r1', 'r2', 'r3', 'r12', 'lr', 'pc', 'xpsr'), [u32(v, 'stack') for v in stack]))
    else:
        frame = None
    unavailable = core in ('cortex-m0', 'cortex-m0+', 'cortex-m23')
    if unavailable and any(extracted.get(k) for k in ('cfsr', 'hfsr', 'mmfar', 'bfar')):
        raise ValueError('所选内核不提供此 CFSR/HFSR 故障模型，不能套用 M3/M4 寄存器解释')
    cfsr, hfsr = extracted.get('cfsr', 0), extracted.get('hfsr', 0)
    flags = [dict(name=name, bit=bit, explanation=explanation) for bit, (name, explanation) in FAULTS.items() if cfsr & (1 << bit)]
    if core == 'cortex-m33' and cfsr & (1 << 20):
        flags.append(dict(name='STKOF', bit=20, explanation='栈溢出检查触发'))
    hardfault = [name for bit, name in ((1, 'VECTTBL'), (30, 'FORCED'), (31, 'DEBUGEVT')) if hfsr & (1 << bit)]
    result = dict(core=core, registers={k: f'0x{v:08x}' for k, v in extracted.items()},
                  flags=flags, hardfault=hardfault, fault_status_available=not unavailable,
                  mmfar=extracted.get('mmfar') if cfsr & (1 << 7) else None,
                  bfar=extracted.get('bfar') if cfsr & (1 << 15) else None,
                  basic_frame=frame, possible_causes_only=True)
    lr = extracted.get('lr')
    if lr is not None and lr & 0xffffffe0 == 0xffffffe0:
        result['exception_return'] = dict(stack='PSP' if lr & 4 else 'MSP',
                                          mode='thread' if lr & 8 else 'handler',
                                          extended_fp_frame=not bool(lr & 16))
    return result


def crash(operation='fault', parameters=None, base_dir=None, cancel=None, register=None):
    p = dict(parameters or {})
    if operation == 'inspect':
        if set(p) - {'elf'}:
            raise ValueError('ELF 查看只接受 elf')
        return elf_info(p['elf'], base_dir, cancel)
    if operation == 'symbolize':
        return symbolize(**p, base_dir=base_dir, cancel=cancel, register=register)
    if operation != 'fault' or set(p) - {'registers', 'stack', 'core', 'text', 'elf', 'addr2line', 'timeout'}:
        raise ValueError('未知崩溃定位操作/参数')
    cancelled(cancel)
    result = decode_fault(**{k: p[k] for k in ('registers', 'stack', 'core', 'text') if k in p})
    if p.get('elf'):
        frame = result['basic_frame'] or result['registers']
        addresses = [frame[k] for k in ('pc', 'lr') if k in frame and u32(frame[k]) < 0xffffffe0]
        if addresses:
            result['symbols'] = symbolize(p['elf'], addresses, p.get('addr2line', ''), p.get('timeout', 10), base_dir, cancel, register)
    return result
