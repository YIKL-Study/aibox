import json
import threading

import pytest
from aibox.core.firmware import (
    ADDRESS_END, FirmwareImage, Segment, _record, compare_images, load_image,
    merge_images, preview, validate_operation_range, write_image,
)
from aibox.cli.__main__ import main
from aibox.core.config import ConfigStore
from aibox.ui.main_window import MainWindow


def make_hex(path, records):
    path.write_text(''.join(_record(*r) for r in records) + _record(1, 0), encoding='ascii')
    return path


def test_sparse_hex_roundtrip_and_holes(tmp_path):
    source = make_hex(tmp_path / 'in.hex', [(4, 0, b'\x08\x00'), (0, 0, b'AB'), (0, 8, b'CD'), (5, 0, b'\x08\x00\x00\x01')])
    image = load_image(source)
    assert image.info()['holes'] == [dict(start=0x08000002, end=0x08000008, size=6)]
    result = write_image(image, tmp_path / 'out.bin', fill=0xAA)
    assert result['start'] == 0x08000000
    assert (tmp_path / 'out.bin').read_bytes() == b'AB' + b'\xAA' * 6 + b'CD'
    write_image(image, tmp_path / 'out.hex')
    restored = load_image(tmp_path / 'out.hex')
    assert restored.info() == image.info()
    assert compare_images(image, restored)['equal']
    assert source.read_text().endswith(':00000001FF\n')


def test_hex_address_types_and_boundary(tmp_path):
    path = make_hex(tmp_path / 'seg.hex', [(2, 0, b'\x12\x34'), (0, 2, b'abc')])
    assert load_image(path).start == 0x12342
    image = FirmwareImage([Segment(0xFFFF, 3, data=b'abc')])
    write_image(image, tmp_path / 'cross.hex')
    loaded = load_image(tmp_path / 'cross.hex')
    assert loaded.block(0xFFFF, 3) == b'abc'
    assert compare_images(image, loaded)['equal']
    last = FirmwareImage([Segment(0xFFFFFFFF, 1, data=b'Z')])
    write_image(last, tmp_path / 'last.hex')
    assert load_image(tmp_path / 'last.hex').end == ADDRESS_END


@pytest.mark.parametrize('content', [
    ':\n', ':00000001FE\n', ':0200000001FD\n', ':0100000001FE\n',
    ':00000001FF\n:00000001FF\n', ':0100000201FC\n:00000001FF\n',
    ':0100000001FE\n:0100000002FD\n:00000001FF\n',
    ':00000001FF\n', ':00 000001FF\n',
])
def test_invalid_hex_rejected(tmp_path, content):
    path = tmp_path / 'bad.hex'
    path.write_text(content)
    with pytest.raises(ValueError):
        load_image(path)


def test_bin_file_backed_preview_bounds(tmp_path):
    source = tmp_path / 'in.bin'
    source.write_bytes(bytes(range(256)) * 1024)
    image = load_image(source, 0x1000)
    assert image.segments[0].data is None
    assert preview(image, 0x1100)['size'] == 256
    assert preview(image, image.end - 1)['size'] == 1
    for base in (-1, ADDRESS_END):
        with pytest.raises(ValueError):
            load_image(source, base)
    with pytest.raises(ValueError):
        preview(image, image.end)
    source.write_bytes(b'')
    with pytest.raises(ValueError, match='源文件已变化'):
        image.block(0x1000, 10)
    with pytest.raises(ValueError):
        load_image(source)


def test_merge_crop_fill_and_safe_outputs(tmp_path):
    a = FirmwareImage([Segment(0x1000, 2, data=b'AB')])
    b = FirmwareImage([Segment(0x1004, 2, data=b'CD')])
    merged = merge_images([b, a])
    write_image(merged, tmp_path / 'merge.bin')
    assert (tmp_path / 'merge.bin').read_bytes() == b'AB\xff\xffCD'
    with pytest.raises(ValueError, match='重叠'):
        merge_images([a, a])
    write_image(merged, tmp_path / 'crop.hex', start=0x1001, end=0x1005)
    assert load_image(tmp_path / 'crop.hex').block(0x1001, 4) == b'B\xff\xffC'
    write_image(merged, tmp_path / 'pad.hex', start=0xFFE, end=0x1008, fill=0, pad=True)
    assert load_image(tmp_path / 'pad.hex').block(0xFFE, 10) == b'\x00\x00AB\x00\x00CD\x00\x00'
    for operation, start, end in [('crop', 0xFFF, 0x1006), ('fill', 0x1001, 0x1006)]:
        with pytest.raises(ValueError):
            validate_operation_range(merged, operation, start, end)
    with pytest.raises(ValueError, match='新文件'):
        write_image(merged, tmp_path / 'merge.bin')
    with pytest.raises(ValueError):
        write_image(merged, tmp_path / 'wrong.hex', format='bin')
    with pytest.raises(ValueError):
        write_image(merged, tmp_path / 'too-big.bin', start=0, end=ADDRESS_END)
    cancelled = threading.Event()
    cancelled.set()
    with pytest.raises(ValueError, match='取消'):
        write_image(merged, tmp_path / 'cancel.bin', cancel=cancelled)
    assert not (tmp_path / 'cancel.bin').exists()
    assert not list(tmp_path.glob('.firmware-*'))
    original = tmp_path / 'original.bin'
    original.write_bytes(b'AB')
    with pytest.raises(ValueError):
        write_image(load_image(original), original)
    assert original.read_bytes() == b'AB'


def test_comparison_missing_bytes_and_sparse_ranges():
    left = FirmwareImage([Segment(0, 1, data=b'A'), Segment(0xFFFFFFFE, 1, data=b'\xff')])
    right = FirmwareImage([Segment(0, 1, data=b'B')])
    result = compare_images(left, right, sample_limit=1)
    assert result['different_bytes'] == 2
    assert result['truncated']
    assert result['samples'] == [dict(address=0, left=65, right=66)]


def test_cli_conversion_and_failure(tmp_path, capsys):
    source = tmp_path / 'in.bin'
    source.write_bytes(b'ABC')
    target = tmp_path / 'out.hex'
    assert main(['firmware', 'convert', str(source), '--base', '0x1000', '--out', str(target)]) == 0
    assert json.loads(capsys.readouterr().out)['start'] == 0x1000
    assert main(['firmware', 'inspect', str(target)]) == 0
    assert json.loads(capsys.readouterr().out)['data_bytes'] == 3
    assert main(['firmware', 'compare', str(source), str(target), '--left-base', '0x1000']) == 0
    assert json.loads(capsys.readouterr().out)['equal']
    assert main(['firmware', 'convert', str(source), '--out', str(source)]) == 1
    assert capsys.readouterr().err


def test_gui_export_flash_handoff_and_saved_parameters(qtbot, tmp_path):
    source, target = tmp_path / '源 文件.bin', tmp_path / '输出.hex'
    source.write_bytes(bytes(range(256)) * 2)
    cfg = ConfigStore(tmp_path / 'config.json')
    win = MainWindow(cfg=cfg)
    qtbot.addWidget(win)
    page = win.firmware_page
    page.add_source(source, '0x1000')
    page.operation.setCurrentText('格式转换')
    page.format_box.setCurrentText('hex')
    page.output_path.setText(str(target))
    page.run()
    qtbot.waitUntil(lambda: page.run_button.isEnabled())
    assert target.exists(), page.result.toPlainText()
    assert page.boot_button.isEnabled()
    page.boot_button.click()
    assert win.boot_fw_input.text() == str(target)
    assert not win._flash_busy
    page.probe_button.click()
    assert win.flash_input.text() == str(target)
    page.show_page(256)
    qtbot.waitUntil(lambda: page.run_button.isEnabled())
    assert page.preview_address.text() == '0x1100'
    win.close()
    restored = MainWindow(cfg=cfg)
    qtbot.addWidget(restored)
    assert restored.firmware_page.settings()['sources'] == [[str(source), '0x1000']]
    assert restored.firmware_page.format_box.currentText() == 'hex'
    restored.close()


def test_entry_conflicts_and_crop_boundaries(tmp_path):
    a = FirmwareImage([Segment(0, 2, data=b'AB')], entry=(5, b'\x00\x00\x00\x00'))
    b = FirmwareImage([Segment(4, 2, data=b'CD')], entry=(5, b'\x00\x00\x00\x04'))
    with pytest.raises(ValueError, match='启动地址'):
        merge_images([a, b])
    equal_data_other_entry = FirmwareImage(a.segments, entry=b.entry)
    assert not compare_images(a, equal_data_other_entry)['equal']
    write_image(a, tmp_path / 'crop.hex', start=1, end=2)
    assert load_image(tmp_path / 'crop.hex').entry is None
    write_image(a, tmp_path / 'whole.hex')
    assert load_image(tmp_path / 'whole.hex').entry == a.entry


def test_cli_merge_crop_and_fill(tmp_path, capsys):
    a, b = tmp_path / 'a.bin', tmp_path / 'b.bin'
    a.write_bytes(b'AB')
    b.write_bytes(b'CD')
    merged = tmp_path / 'merged.hex'
    assert main(['firmware', 'merge', str(a), str(b), '--base', '0x1000', '--base', '0x1004', '--out', str(merged)]) == 0
    capsys.readouterr()
    crop = tmp_path / 'crop.bin'
    assert main(['firmware', 'crop', str(merged), '--start', '0x1001', '--end', '0x1005', '--out', str(crop)]) == 0
    capsys.readouterr()
    assert crop.read_bytes() == b'B\xff\xffC'
    padded = tmp_path / 'pad.bin'
    assert main(['firmware', 'fill', str(merged), '--start', '0xFFE', '--end', '0x1008', '--fill-byte', '0', '--out', str(padded)]) == 0
    capsys.readouterr()
    assert padded.read_bytes() == b'\0\0AB\0\0CD\0\0'


def test_gui_nondefault_bin_base_not_staged_to_probe(qtbot, tmp_path):
    source = tmp_path / 'source.bin'
    source.write_bytes(b'ABC')
    win = MainWindow()
    qtbot.addWidget(win)
    page = win.firmware_page
    page.add_source(source, '0x1000')
    page.operation.setCurrentText('格式转换')
    page.output_path.setText(str(tmp_path / 'output.bin'))
    page.run()
    qtbot.waitUntil(lambda: page.run_button.isEnabled())
    assert page.boot_button.isEnabled(), page.result.toPlainText()
    assert not page.probe_button.isEnabled()
    win.close()


def test_firmware_gui_cancel_cleanup(qtbot, monkeypatch):
    from aibox.ui import firmware
    started = threading.Event()

    def slow_load(path, base, cancel):
        started.set()
        if cancel.wait(3):
            raise ValueError('任务已取消')
        raise AssertionError('取消未生效')

    monkeypatch.setattr(firmware, 'load_image', slow_load)
    win = MainWindow()
    qtbot.addWidget(win)
    page = win.firmware_page
    page.add_source('source.bin')
    page.run()
    qtbot.waitUntil(started.is_set)
    page.cancel_button.click()
    qtbot.waitUntil(lambda: page.run_button.isEnabled())
    assert '取消' in page.result.toPlainText()
    win.close()
    assert page._closed
