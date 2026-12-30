"""Evidence-based framing suggestions from local, already captured examples."""
import json
from pathlib import Path
import threading

import pytest

from aibox.cli.__main__ import main
from aibox.core.data_tools import calculate_check
from aibox.core.protocol import Template, execute
from aibox.core.protocol_analysis import analyze, samples, verify


def frame(value, extra=b'', order='big', check='CRC-16/MODBUS', start=0, footer=b''):
    payload = b'\x12' + value.to_bytes(2, order) + extra
    prefix = b'\xaa\x55' + bytes([len(payload)]) + payload
    width = 2 if check.startswith('CRC-16') else 1
    word = calculate_check(prefix[start:], check)['value'].to_bytes(width, 'little')
    return prefix + word + footer


def text(values, timed=True):
    return '\n'.join((f'{i*.125} | ' if timed else '') + raw.hex(' ') for i, raw in enumerate(values))


@pytest.mark.parametrize('order', ['big', 'little'])
@pytest.mark.parametrize('check,start,footer', [('CRC-16/MODBUS', 0, b''), ('SUM8', 2, b'\r\n'),
                                              ('XOR8', 0, b''), ('LRC', 0, b'')])
def test_variable_length_checks_footer_and_byte_order(order, check, start, footer):
    data = [frame(i+254, bytes(range(i)), order, check, start, footer) for i in range(6)]
    report = analyze(text(data))
    assert report['count'] == report['distinct'] == 6
    assert report['intervals']['median_ms'] == pytest.approx(125)
    template = report['template']
    assert template['header'].upper().replace(' ', '') == 'AA55'
    assert template['length']['offset'] == 2
    assert template['length']['adjust'] == len(data[0])-3
    assert template['checksum']['algorithm'] == check and template['checksum']['start'] == start
    assert bytes.fromhex(template.get('footer', '')) == footer
    assert any(h['offset'] == 4 and h['size'] == 2 and h['endian'] == order for h in report['endian'])
    assert any(c['offset'] == 5 and c['changes'] for c in report['columns'])
    assert report['verification']['matched'] == 6 and report['verification']['passed']
    for raw in data:
        Template(template).decode(raw)


def test_fixed_frames_do_not_prove_a_length_field():
    data = [frame(x) for x in (100, 101, 102, 103)]
    report = analyze(text(data, False))
    assert not report['intervals']
    assert report['template']['fixed_size'] == 8 and 'length' not in report['template']
    assert not report['length_candidates'] and report['warnings']
    assert report['verification']['passed']


def test_duplicates_are_not_independent_evidence():
    raw = frame(1)
    report = analyze(text([raw] * 8))
    assert report['distinct'] == 1
    assert report['template'].get('checksum', {}).get('algorithm', 'none') == 'none'
    assert not report['endian']
    assert any('重复' in hint for hint in report['warnings'])


def test_anomalous_sample_is_reported_and_never_silently_removed(tmp_path, capsys):
    data = [frame(x) for x in range(8)]
    data[3] = data[3][:-1] + bytes([data[3][-1] ^ 1])
    content = text(data)
    result = analyze(content)
    assert result['checksum_candidates'][0]['matches'] == 7
    assert result['verification']['matched'] == 7
    assert result['verification']['failures'][0]['sample'] == 4
    assert not result['verification']['passed']
    source, output = tmp_path / 'bad.txt', tmp_path / 'unchecked.json'
    source.write_text(content, 'utf8')
    assert main(['protocol', 'analyze', '--input', str(source), '--output', str(output)]) != 0
    assert not output.exists()


def test_unrelated_variable_length_frames_have_no_false_universal_template():
    result = analyze('AA 00 10\nBB 03 34 67\n77 25 91 89 34')
    assert result['template'] is None
    assert result['warnings'] and not result['verification']['passed']


def test_recording_filters_directions_and_joins_explicit_sizes():
    frames = [frame(i) for i in range(3)]
    records = []
    for i, raw in enumerate(frames):
        for delta, direction, fragment in [(0, 'TX', b'\x01'), (.01, 'RX', raw[:3]), (.02, 'RX', raw[3:])]:
            records.append(json.dumps(dict(time_s=i+delta, source='serial', channel='demo',
                                           direction=direction, data=fragment.hex(), boundary=False)))
    data = '\n'.join(records)
    with pytest.raises(ValueError, match='通道|方向'):
        analyze(data)
    result = analyze(data, filters={'direction':'RX'}, frame_size=8)
    assert result['count'] == 3 and result['intervals']['mean_ms'] == pytest.approx(1000)
    assert result['verification']['passed']
    with pytest.raises(ValueError, match='残留|剩余'):
        analyze(data, filters={'direction':'RX'}, frame_size=7)
    with pytest.raises(ValueError, match='边界'):
        analyze(data.replace('"boundary": false', '"boundary": true'), filters={'direction':'RX'}, frame_size=8)


def test_jsonl_without_boundaries_discloses_assumption():
    data = '\n'.join(json.dumps(dict(time_s=i, source='serial', channel='A', direction='RX',
                                     data=frame(i).hex())) for i in range(5))
    report = analyze(data)
    assert any('分块' in w for w in report['warnings'])


@pytest.mark.parametrize('content', ['AA', '00\n00 0z', '0.1 | 01\n0.01 | 02', '1 | 02\n03',
                                     'NaN | AA\n2 | FF', '0 | AA\n1e309 | 02', '00\n' * 1025,
                                     '00' * 4097 + '\nAA', '  \n  ', 'AA\n' + 'AA ' * 1048576])
def test_bad_samples_and_resource_bounds(content):
    with pytest.raises(ValueError):
        analyze(content)


def test_cancellation_and_validation_roundtrip():
    data = text([frame(i) for i in range(4)])
    stop = threading.Event()
    stop.set()
    with pytest.raises(ValueError, match='取消'):
        analyze(data, cancel=stop)
    parsed = samples(data)
    doc = analyze(data)['template']
    doc['header'] = 'BB 55'
    checked = verify(doc, parsed)
    assert not checked['passed'] and checked['matched'] == 0


def test_cli_saves_only_a_decodable_template_without_overwriting(tmp_path, capsys):
    src, out = tmp_path/'frames.txt', tmp_path/'template.json'
    src.write_text(text([frame(i) for i in range(6)]), 'utf8')
    args = ['protocol','analyze','--input',str(src),'--output',str(out)]
    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    template = json.loads(out.read_text('utf8'))
    assert result['template'] == template
    previous = out.read_bytes()
    assert main(args) == 1 and previous == out.read_bytes()
    valid = execute('validate', parameters={'template_path':out.name}, base_dir=tmp_path)
    assert valid['valid']
    assert execute('analyze', parameters={'path':src.name}, base_dir=tmp_path)['verification']['passed']


def test_gui_samples_edited_template_revalidation_and_no_device_action(qtbot, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QMessageBox
    from aibox.ui.main_window import MainWindow
    def forbidden(*args, **kwargs):
        pytest.fail('local analysis opened a device')
    win = MainWindow(open_port_fn=forbidden)
    win.show()
    qtbot.addWidget(win)
    win.toolbox.open_tool('analysis')
    page = win.analysis_page
    page.demo.click()
    assert page.source.toPlainText().strip() == Path('examples/protocol/measurements.txt').read_text('utf8').strip()
    page.run.click()
    qtbot.waitUntil(lambda: not page.active)
    assert '125' in page.summary.toPlainText() and 'MODBUS' in page.summary.toPlainText()
    assert page.columns.rowCount() == 8 and page.apply.isEnabled()
    doc = json.loads(page.draft.toPlainText())
    doc['header'] = '11 22'
    page.draft.setPlainText(json.dumps(doc))
    assert not page.apply.isEnabled() and not page.save.isEnabled()
    page.check.click()
    qtbot.waitUntil(lambda: not page.active)
    assert not page.apply.isEnabled()
    doc.update(header='AA 55', name='自定义模板')
    page.draft.setPlainText(json.dumps(doc, ensure_ascii=False))
    page.check.click()
    qtbot.waitUntil(lambda: not page.active)
    assert page.apply.isEnabled()
    before = win.protocol_page.template.toPlainText()
    previous_packet = win.protocol_page.packet.toPlainText()
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.No)
    page.apply.click()
    assert win.protocol_page.template.toPlainText() == before
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.Yes)
    page.apply.click()
    assert json.loads(win.protocol_page.template.toPlainText()) == doc
    assert win.protocol_page.packet.toPlainText() == previous_packet
    win.toolbox.open_tool('analysis')
    page.source.appendPlainText('01 02')
    assert not page.apply.isEnabled() and not page.check.isEnabled()
    win.close()


def test_analysis_task_and_checked_example(tmp_path):
    from aibox.core.automation import TaskRunner, load_task
    path = Path('examples/tasks/analyze-frames.json').resolve()
    doc = load_task(path)
    report = TaskRunner(tmp_path, base_dir=path.parent).run(doc)
    assert report['status'] == 'passed'
    sample = analyze(path=path.parent.parent/'protocol'/'measurements.txt')
    assert Template(sample['template']).decode(frame(254))['values']['field_4'] == 254


@pytest.mark.parametrize('order', ['big', 'little'])
def test_length_survives_carry_and_sparse_fixed_fields(order):
    data = []
    for size in (252, 255, 256, 258):
        raw = b'\xA5\x5A' + size.to_bytes(2, order) + b'\x97' * size
        raw += calculate_check(raw, 'CRC-32/ISO-HDLC')['value'].to_bytes(4, order)
        data.append(raw)
    result = analyze(text(data))
    assert result['verification']['passed']
    assert result['template']['length'] == dict(offset=2, size=2, endian=order, adjust=8)
    assert result['template']['checksum']['algorithm'] == 'CRC-32/ISO-HDLC'
    assert result['template']['checksum']['endian'] == order
    assert len(result['template']['fields']) <= 128


def test_whole_frame_check_does_not_infer_from_one_constant_check_value():
    data = [bytes([0xAA, i, 10-i, 0xB4]) for i in range(1, 6)]
    data.append(b'\xAA\x08\x08\xB4')
    candidates = analyze(text(data))['checksum_candidates']
    assert not any(c['algorithm']=='SUM8' and c['start']==0 for c in candidates)


def test_frame_observation_does_not_guess_missing_samples_or_clip_to_export():
    rows = [frame(i) for i in range(4)]
    batch = samples(text(rows))
    doc = analyze(text(rows))['template']
    doc['header'] = '00 01'
    checked = verify(doc, batch)
    assert [item['sample'] for item in checked['failures']] == [1, 2, 3, 4]
    with pytest.raises(ValueError):
        analyze(text(rows), path='example.txt')
    with pytest.raises(ValueError):
        analyze(text(rows), frame_size=8)


def test_preflight_validates_inputs_without_running_inference(monkeypatch, tmp_path):
    from aibox.core import protocol_analysis
    from aibox.core.automation import load_task
    from aibox.core.task_preflight import preflight
    doc = load_task(Path('examples/tasks/analyze-frames.json'))
    params = doc['steps'][0]['params']
    params['data'] = text([frame(i) for i in range(5)])
    params['parameters'] = {'name': '测试'}
    monkeypatch.setattr(protocol_analysis, 'inspect', lambda *a, **k: pytest.fail('analysis repeated'))
    preflight(doc, tmp_path)
    for bad in ({'name': ' '}, {'name': 0}, {'unknown': 0}, {'filters': []}, {'frame_size': 0}):
        params['parameters'] = bad
        with pytest.raises(ValueError, match='预检'):
            preflight(doc, tmp_path)
    params['parameters'] = {}
    params['data'] = '0g\n01'
    with pytest.raises(ValueError, match='HEX'):
        preflight(doc, tmp_path)


def test_largest_permitted_batch_and_overflow():
    content = ('aa' * 4096 + '\n') * 64
    assert len(samples(content).frames) == 64
    with pytest.raises(ValueError, match='256 KiB'):
        samples(content + '01')
