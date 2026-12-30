"""Common, non-programming checks for manual and automated pyOCD writes."""
from contextlib import contextmanager
import hashlib
from pathlib import Path
import tempfile

from aibox.core.debug_tools import count
from aibox.core.firmware import load_image, MAX_OUTPUT

DEFAULT_BASE = 0x08000000


def validate_options(*, base=DEFAULT_BASE, frequency=None, probe_id=None, target=None, pack=None):
    count(base, 0, 2**32 - 1, 'BIN 基址')
    if frequency is not None:
        count(frequency, 1, 100_000_000, 'SWD 频率 (Hz)')
    for name, value in [('probe_id', probe_id), ('target', target)]:
        if value is not None and (not isinstance(value, str) or not value.strip() or
                                  value != value.strip() or not value.isprintable()):
            raise ValueError(name + ' 须为非空单行文本')
    if pack is not None:
        path = Path(pack).expanduser().resolve()
        if not path.is_file() or path.suffix.lower() != '.pack':
            raise ValueError('CMSIS Device Family Pack 文件不存在或扩展名不是 .pack: %s' % path)


@contextmanager
def snapshot(source, base=DEFAULT_BASE):
    """Parse, program and verify one private copy, even during concurrent rebuilds."""
    validate_options(base=base)
    path = Path(source)
    if path.suffix.lower() not in ('.bin', '.hex'):
        raise ValueError('固件格式错误: 仅支持 .hex/.bin')
    if not path.is_file():
        raise ValueError('固件文件不存在: %s' % path)
    with tempfile.TemporaryDirectory(prefix='aibox-image-') as directory:
        copy = Path(directory) / ('image' + path.suffix.lower())
        digest = hashlib.sha256()
        with path.open('rb') as src, copy.open('xb') as dst:
            initial = path.stat()
            while chunk := src.read(1024 * 1024):
                if dst.tell() + len(chunk) > MAX_OUTPUT:
                    raise ValueError('固件文件超过 512 MiB')
                dst.write(chunk)
                digest.update(chunk)
            if not dst.tell():
                raise ValueError('固件文件为空')
            if (initial.st_size != dst.tell() or initial.st_mtime_ns != path.stat().st_mtime_ns
                    or initial.st_ino != path.stat().st_ino):
                raise ValueError('固件正在变化，请构建完成后重新检查')
        yield str(copy), load_image(copy, base), digest.hexdigest()


def check_regions(image, target):
    """Require every data byte to lie in mapped Flash. Gaps in sparse HEX are fine."""
    ranges = sorted((int(getattr(r, 'start', DEFAULT_BASE)), int(r.length))
                    for r in (getattr(target, 'memory_map', None) or ())
                    if getattr(r, 'is_flash', False) and r.length > 0)
    if not ranges:
        raise ValueError('目标缺少 Flash 地址映射，请指定正确的 pyOCD target 或设备包。')
    merged = []
    for start, size in ranges:
        if merged and start <= merged[-1]['end']:
            merged[-1]['end'] = max(merged[-1]['end'], start + size)
        else:
            merged.append(dict(start=start, end=start + size))
    index = 0
    for segment in image.segments:
        while index < len(merged) and merged[index]['end'] <= segment.address:
            index += 1
        if (index >= len(merged) or segment.address < merged[index]['start']
                or segment.end > merged[index]['end']):
            raise ValueError('固件超出 Flash 容量或落入空洞: 0x%08X–0x%08X，请核对基址和目标型号。'
                             % (segment.address, segment.end - 1))
    return merged


def verify_image(image, target):
    for segment in image.segments:
        for offset in range(0, segment.size, 65536):
            addr = segment.address + offset
            size = min(65536, segment.size - offset)
            if bytes(target.read_memory_block8(addr, size)) != segment.read(addr, size):
                raise ValueError('烧录后读回校验失败 (0x%08X)' % addr)
