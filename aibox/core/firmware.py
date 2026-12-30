"""地址化固件镜像。BIN 按需读取，HEX 保留稀疏地址，所有输出生成新文件。"""
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

ADDRESS_END = 1 << 32
MAX_OUTPUT = 512 * 1024 * 1024
MAX_HEX_DATA = 128 * 1024 * 1024


def check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise ValueError('任务已取消')


@dataclass
class Segment:
    address: int
    size: int
    path: object = None
    offset: int = 0
    data: object = None

    @property
    def end(self):
        return self.address + self.size

    def read(self, address, size):
        offset = address - self.address
        if offset < 0 or size < 0 or offset + size > self.size:
            raise ValueError('读取超出数据段')
        if self.path is not None:
            with Path(self.path).open('rb') as stream:
                stream.seek(self.offset + offset)
                result = stream.read(size)
            if len(result) != size:
                raise ValueError('源文件已变化，请重新加载')
            return result
        return bytes(self.data[offset:offset + size])


class FirmwareImage:
    def __init__(self, segments, sources=(), entry=None):
        self.segments = sorted(segments, key=lambda seg: seg.address)
        if not self.segments:
            raise ValueError('固件没有数据')
        previous = None
        for seg in self.segments:
            if seg.address < 0 or seg.size <= 0 or seg.end > ADDRESS_END:
                raise ValueError('地址或长度超出 32 位地址空间')
            if previous is not None and seg.address < previous.end:
                raise ValueError('数据段地址重叠：0x%08X' % seg.address)
            previous = seg
        self.sources = tuple(Path(path).resolve() for path in sources)
        self.entry = entry
        self.start, self.end = self.segments[0].address, self.segments[-1].end

    def info(self):
        ranges = []
        for seg in self.segments:
            if ranges and ranges[-1]['end'] == seg.address:
                ranges[-1]['end'] = seg.end
                ranges[-1]['size'] += seg.size
            else:
                ranges.append(dict(start=seg.address, end=seg.end, size=seg.size))
        return dict(start=self.start, end=self.end, data_bytes=sum(seg.size for seg in self.segments),
                    span_bytes=self.end - self.start,
                    holes=[dict(start=a['end'], end=b['start'], size=b['start'] - a['end']) for a, b in zip(ranges, ranges[1:])],
                    segments=ranges, entry_record=self.entry[0] if self.entry else None)

    def block(self, address, size, fill=255):
        if not 0 <= address < ADDRESS_END or size < 0 or address + size > ADDRESS_END or not 0 <= fill <= 255:
            raise ValueError('地址、长度或填充值非法')
        output = bytearray([fill]) * size
        for seg in self.segments:
            if seg.address >= address + size:
                break
            low, high = max(address, seg.address), min(address + size, seg.end)
            if low < high:
                output[low - address:high - address] = seg.read(low, high - low)
        return bytes(output)


def load_image(path, base=0x08000000, cancel=None):
    path = Path(path).resolve()
    if path.suffix.lower() == '.bin':
        check_cancel(cancel)
        return FirmwareImage([Segment(base, path.stat().st_size, path=path)], [path])
    if path.suffix.lower() != '.hex':
        raise ValueError('仅支持 .bin 与 Intel .hex 文件')
    segments, entry, base_address, eof, total = [], None, 0, False, 0
    with path.open('r', encoding='ascii') as stream:
        for number, line in enumerate(stream, 1):
            check_cancel(cancel)
            line = line.strip()
            if not line:
                continue
            try:
                if eof or not line.startswith(':') or len(line) % 2 != 1 or any(c not in '0123456789abcdefABCDEF' for c in line[1:]):
                    raise ValueError('记录格式错误或 EOF 后仍有记录')
                raw = bytes.fromhex(line[1:])
                if len(raw) < 5 or len(raw) != raw[0] + 5 or sum(raw) & 255:
                    raise ValueError('记录长度或校验和错误')
                count, addr, kind = raw[0], int.from_bytes(raw[1:3], 'big'), raw[3]
                data = raw[4:-1]
                if kind == 0:
                    if addr + count > 65536:
                        raise ValueError('数据记录跨越 64 KiB 边界')
                    if count:
                        total += count
                        if total > MAX_HEX_DATA:
                            raise ValueError('HEX 数据超过 128 MiB，建议使用 BIN')
                        absolute = base_address + addr
                        if segments and segments[-1].end == absolute:
                            segments[-1].data.extend(data)
                            segments[-1].size += count
                        else:
                            segments.append(Segment(absolute, count, data=bytearray(data)))
                elif kind == 1 and count == 0 and addr == 0:
                    eof = True
                elif kind in (2, 4) and count == 2 and addr == 0:
                    base_address = int.from_bytes(data, 'big') << (4 if kind == 2 else 16)
                elif kind in (3, 5) and count == 4 and addr == 0:
                    if entry is not None and entry != (kind, data):
                        raise ValueError('启动地址记录冲突')
                    entry = (kind, data)
                else:
                    raise ValueError('不支持的记录类型或记录字段非法')
            except ValueError as exc:
                raise ValueError('HEX 第 %d 行：%s' % (number, exc)) from exc
    if not eof:
        raise ValueError('HEX 缺少 EOF 结束记录')
    return FirmwareImage(segments, [path], entry)


def merge_images(images):
    if not images:
        raise ValueError('请选择固件')
    entries = {image.entry for image in images if image.entry is not None}
    if len(entries) > 1:
        raise ValueError('多个固件的启动地址记录冲突')
    return FirmwareImage([s for image in images for s in image.segments],
                         [p for image in images for p in image.sources], next(iter(entries), None))


def validate_operation_range(image, operation, start, end):
    if operation == 'crop' and (start is None or end is None or not image.start <= start < end <= image.end):
        raise ValueError('裁剪范围必须位于镜像范围内，结束地址不包含在输出中')
    if operation == 'fill' and (start is None or end is None or not 0 <= start <= image.start < image.end <= end <= ADDRESS_END):
        raise ValueError('填充范围必须包含整个源镜像；缩小范围请使用裁剪')


def _record(kind, address, data=b''):
    raw = bytes([len(data)]) + address.to_bytes(2, 'big') + bytes([kind]) + data
    return ':' + (raw + bytes([(-sum(raw)) & 255])).hex().upper() + '\n'


def write_image(image, output, format=None, start=None, end=None, fill=255, pad=False, cancel=None):
    output = Path(output).resolve()
    format = (format or output.suffix.lstrip('.')).lower()
    start = image.start if start is None else start
    end = image.end if end is None else end
    if format not in ('bin', 'hex') or not 0 <= fill <= 255 or not 0 <= start < end <= ADDRESS_END:
        raise ValueError('格式、输出范围或填充值非法；结束地址不包含在输出中')
    if output.suffix.lower() != '.' + format:
        raise ValueError('输出文件扩展名须与所选格式一致（.bin / .hex）')
    if output.exists() or output in image.sources:
        raise ValueError('输出必须为新文件，不覆盖源文件或已有文件')
    ranges = [(max(start, seg.address), min(end, seg.end)) for seg in image.segments if seg.end > start and seg.address < end]
    if not ranges and not pad:
        raise ValueError('所选范围没有固件数据')
    generated = end - start if format == 'bin' or pad else sum(high - low for low, high in ranges)
    if generated > MAX_OUTPUT:
        raise ValueError('输出数据超过 512 MiB，请缩小范围；HEX 可保留稀疏地址')
    fd, temp_name = tempfile.mkstemp(prefix='.firmware-', dir=str(output.parent))
    try:
        with os.fdopen(fd, 'wb') as stream:
            if format == 'bin':
                for addr in range(start, end, 65536):
                    check_cancel(cancel)
                    stream.write(image.block(addr, min(65536, end - addr), fill))
            else:
                if pad:
                    ranges = [(start, end)]
                upper = None
                for low, high in ranges:
                    for chunk in range(low, high, 65536):
                        check_cancel(cancel)
                        buffer = image.block(chunk, min(65536, high - chunk), fill)
                        offset = 0
                        while offset < len(buffer):
                            addr = chunk + offset
                            if addr >> 16 != upper:
                                upper = addr >> 16
                                stream.write(_record(4, 0, upper.to_bytes(2, 'big')).encode('ascii'))
                            length = min(16, len(buffer) - offset, 65536 - (addr & 65535))
                            stream.write(_record(0, addr & 65535, buffer[offset:offset + length]).encode('ascii'))
                            offset += length
                if image.entry and start <= image.start and end >= image.end:
                    stream.write(_record(image.entry[0], 0, image.entry[1]).encode('ascii'))
                stream.write(_record(1, 0).encode('ascii'))
        check_cancel(cancel)
        # 排他创建也适用于 FAT32 等不支持硬链接的目标文件系统。
        created = False
        try:
            with output.open('xb') as target:
                created = True
                with Path(temp_name).open('rb') as source:
                    while True:
                        check_cancel(cancel)
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        target.write(chunk)
        except BaseException:
            if created:
                output.unlink(missing_ok=True)
            raise
    finally:
        Path(temp_name).unlink(missing_ok=True)
    return dict(path=str(output), format=format, start=start, end=end, data_bytes=generated, file_bytes=output.stat().st_size)


def preview(image, address=None, size=256):
    address = image.start if address is None else address
    if size < 1 or size > 4096 or not image.start <= address < image.end:
        raise ValueError('预览地址须在镜像范围内，每页 1–4096 字节')
    data = image.block(address, min(size, image.end - address))
    lines = []
    for offset in range(0, len(data), 16):
        chunk = data[offset:offset + 16]
        lines.append('%08X  %-47s  %s' % (address + offset, chunk.hex(' ').upper(), ''.join(chr(b) if 32 <= b <= 126 else '.' for b in chunk)))
    return dict(address=address, size=len(data), text='\n'.join(lines), hole_fill='FF')


def compare_images(left, right, cancel=None, sample_limit=64):
    # 按数据段的并集比较，跨越巨大稀疏空洞时不扫描空洞。
    ranges = []
    for seg in sorted(left.segments + right.segments, key=lambda s: s.address):
        if ranges and seg.address <= ranges[-1][1]:
            ranges[-1] = (ranges[-1][0], max(ranges[-1][1], seg.end))
        else:
            ranges.append((seg.address, seg.end))
    count, samples = 0, []
    for low, high in ranges:
        for addr in range(low, high, 65536):
            check_cancel(cancel)
            size = min(65536, high - addr)
            a, b = left.block(addr, size), right.block(addr, size)
            masks = []
            for image in (left, right):
                mask = bytearray(size)
                for seg in image.segments:
                    if seg.address >= addr + size:
                        break
                    start, end = max(addr, seg.address), min(addr + size, seg.end)
                    if start < end:
                        mask[start - addr:end - addr] = b'\x01' * (end - start)
                masks.append(mask)
            for i in range(size):
                if a[i] != b[i] or masks[0][i] != masks[1][i]:
                    count += 1
                    if len(samples) < sample_limit:
                        samples.append(dict(address=addr + i, left=a[i] if masks[0][i] else None, right=b[i] if masks[1][i] else None))
    return dict(equal=count == 0 and left.entry == right.entry, different_bytes=count,
                entry_points_equal=left.entry == right.entry,
                entry_records={label: dict(type=image.entry[0], data=image.entry[1].hex().upper()) if image.entry else None for label, image in (('left', left), ('right', right))},
                samples=samples, truncated=count > len(samples))
