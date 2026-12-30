"""esptool 4.x 子进程适配；可取消、固定参数白名单，不通过 shell 执行。"""
import importlib.metadata
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CHIPS = ('auto', 'esp8266', 'esp32', 'esp32s2', 'esp32s3', 'esp32c3')
BEFORE = ('default_reset', 'no_reset')
AFTER = ('hard_reset', 'soft_reset', 'no_reset')


def validate_files(files, limit=16 * 1024 * 1024):
    if not isinstance(files, list) or not files:
        raise ValueError('至少选择一个 BIN 固件及地址')
    result = []
    for item in files:
        address, path = item
        path = Path(path).resolve()
        if type(address) is not int or address < 0 or address % 4 or address >= limit:
            raise ValueError('固件地址须为 4 字节对齐的非负整数且在 Flash 容量内')
        if path.suffix.lower() != '.bin' or not path.is_file() or path.stat().st_size == 0:
            raise ValueError('固件须为非空 BIN 文件：%s' % path)
        size = path.stat().st_size
        if address + size > limit:
            raise ValueError('固件超过配置的 Flash 容量：%s' % path)
        result.append((address, str(path), size))
    ordered = sorted(result)
    for previous, current in zip(ordered, ordered[1:]):
        if ((previous[0] + previous[2] + 4095) // 4096) * 4096 > current[0] // 4096 * 4096:
            raise ValueError('固件共用或重叠擦除扇区（4 KiB），请先合并固件')
    return ordered


def build_commands(action, port, files=None, chip='auto', baud=460800, before='default_reset', after='hard_reset', verify=True, limit=16 * 1024 * 1024):
    if not isinstance(port, str) or not port.strip() or chip not in CHIPS or before not in BEFORE or after not in AFTER:
        raise ValueError('ESP 串口、芯片型号或复位方式非法')
    if type(baud) is not int or not 1200 <= baud <= 2000000:
        raise ValueError('ESP 波特率须为 1200–2000000')
    common = ['--chip', chip, '--port', port, '--baud', str(baud), '--before', before, '--after', after]
    if action == 'detect':
        return [common + ['flash_id']]
    if action == 'erase':
        return [common + ['erase_flash']]
    if action not in ('flash', 'verify'):
        raise ValueError('未知 ESP 操作')
    pairs = []
    for address, path, _ in validate_files(files, limit):
        pairs.extend([hex(address), path])
    if action == 'verify':
        return [common + ['verify_flash'] + pairs]
    commands = [common + ['write_flash', '--flash_size', 'detect'] + pairs]
    if verify:
        commands.append(common + ['verify_flash'] + pairs)
    return commands


def run_esp(action, port, files=None, chip='auto', baud=460800, before='default_reset', after='hard_reset',
            verify=True, limit=16 * 1024 * 1024, cancel=None, output=None, timeout=600, launcher=None,
            board_id='', record_id=None, confirm=False):
    def execute(selected):
        return _run_esp(action, port, selected, chip=chip, baud=baud, before=before, after=after,
                        verify=verify, limit=limit, cancel=cancel, output=output, timeout=timeout, launcher=launcher)

    if action != 'flash':
        if record_id is not None:
            raise ValueError('历史记录仅适用于 ESP 烧录')
        return execute(files)
    from aibox.core.firmware_library import Library
    return Library().flash_esp(files, execute, board_id=board_id, port=port, chip=chip, limit=limit,
                               cancel=cancel, record_id=record_id, confirm=confirm)


def _run_esp(action, port, files=None, chip='auto', baud=460800, before='default_reset', after='hard_reset', verify=True,
            limit=16 * 1024 * 1024, cancel=None, output=None, timeout=600, launcher=None):
    commands = build_commands(action, port, files, chip, baud, before, after, verify, limit)
    from aibox.core.runtime_info import serial_port_in_use
    if serial_port_in_use(port):
        raise ValueError('ESP 串口被其他工具箱实例占用')
    try:
        version = importlib.metadata.version('esptool')
        if version.split('.')[0] != '4':
            raise ValueError('需要 esptool 4.x，当前为 %s' % version)
    except importlib.metadata.PackageNotFoundError as exc:
        raise ValueError('缺少 esptool：安装 esptool>=4.8,<5 后重试') from exc
    if not 1 <= timeout <= 3600:
        raise ValueError('ESP 任务超时须为 1–3600 秒')
    captured = []
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix='aibox-esp-') as directory:
        log = Path(directory) / 'worker.log'
        request = Path(directory) / 'request.json'
        request.write_text(json.dumps(dict(commands=commands, log=str(log))), encoding='utf-8')
        if getattr(sys, 'frozen', False):
            command = [sys.executable, '--aibox-esp-worker', str(request)]
        else:
            command = [sys.executable, '-m', 'aibox.core.esp_worker', str(request)]
        process = (launcher or subprocess.Popen)(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        position = 0
        try:
            while True:
                if log.exists():
                    with log.open('r', encoding='utf-8', errors='replace') as stream:
                        stream.seek(position)
                        chunk = stream.read()
                        position = stream.tell()
                    if chunk:
                        captured.append(chunk)
                        if output:
                            output(chunk)
                if cancel is not None and cancel.is_set():
                    raise ValueError('ESP 任务已取消；若正在写入，需重新完整烧录并校验')
                if time.monotonic() - started > timeout:
                    raise TimeoutError('ESP 任务超时；未自动重试')
                code = process.poll()
                if code is not None:
                    # 退出后再读取最后一段输出。
                    if log.exists():
                        with log.open(encoding='utf-8', errors='replace') as stream:
                            stream.seek(position)
                            tail = stream.read()
                        if tail:
                            captured.append(tail)
                            if output:
                                output(tail)
                    if code:
                        raise ValueError('esptool 失败（退出码 %d）：%s' % (code, ''.join(captured)[-3000:]))
                    break
                time.sleep(0.05)
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
    text = ''.join(captured)
    size = re.search(r'Detected flash size:\s*(\d+)\s*(KB|MB)', text, re.I)
    return dict(ok=True, action=action, port=port, chip=chip, esptool_version=version,
                verified=action == 'verify' or action == 'flash' and verify,
                detected_flash_bytes=int(size[1]) * (1024 if size[2].upper() == 'KB' else 1024 ** 2) if size else None,
                elapsed_s=time.monotonic() - started, output=text[-20000:])
