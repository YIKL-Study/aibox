"""Exercise independent serial I/O and stale external build artifacts."""
import hashlib
import os
from queue import Empty, Queue
from types import SimpleNamespace

import pytest

from aibox.core.artifact_watch import ArtifactTracker
from aibox.core.workspace import Project
from aibox.ui.dual_serial import DualSerialPage
from aibox.ui.main_window import MainWindow


class FakePort:
    def __init__(self):
        self.received = Queue()
        self.writes = []
        self.closed = False

    def read(self, size):
        try:
            return self.received.get(timeout=.02)
        except Empty:
            return b''

    def write(self, data):
        self.writes.append(data)
        return len(data)

    def close(self):
        self.closed = True


def test_two_ports_keep_their_traffic_and_lifecycle_separate(qtbot):
    ports = {'COM7': FakePort(), 'COM8': FakePort()}
    opens = []

    def open_port(port, baud, **settings):
        opens.append((port, baud))
        return ports[port]

    owner = SimpleNamespace(_open_port_fn=open_port, _reader=None, _serial_closing=None)
    page = DualSerialPage(owner)
    qtbot.addWidget(page)
    left, right = page.lanes['a'], page.lanes['b']
    try:
        left.port.setEditText('COM7')
        left.baud.setValue(460800)
        left.toggle()
        qtbot.waitUntil(left.send_button.isEnabled)
        right.port.setEditText('COM7')
        right.toggle()
        assert right.session is None
        assert '已在 aibox 中打开' in right.status.text()
        right.port.setEditText('COM8')
        right.toggle()
        qtbot.waitUntil(right.send_button.isEnabled)
        assert opens == [('COM7', 460800), ('COM8', 115200)]

        ports['COM7'].received.put(b'left')
        ports['COM8'].received.put(b'right')
        qtbot.waitUntil(lambda: 'left' in left.log.toPlainText() and 'right' in right.log.toPlainText())
        assert 'right' not in left.log.toPlainText()
        assert 'left' not in right.log.toPlainText()
        left.input.setText('AT')
        left.ending.setCurrentText('CRLF')
        left.send()
        right.mode.setCurrentText('HEX')
        right.input.setText('A5 02')
        right.send()
        qtbot.waitUntil(lambda: bool(ports['COM7'].writes and ports['COM8'].writes))
        assert ports['COM7'].writes == [b'AT\r\n']
        assert ports['COM8'].writes == [b'\xa5\x02']
        qtbot.waitUntil(lambda: left.totals.text() == 'RX 4 B  TX 4 B')
        qtbot.waitUntil(lambda: right.totals.text() == 'RX 5 B  TX 2 B')
        assert left.state.text() == right.state.text() == '已连接'

        left.toggle()
        qtbot.waitUntil(lambda: left.session is None)
        assert ports['COM7'].closed
        assert right.send_button.isEnabled() and not ports['COM8'].closed
    finally:
        page.shutdown()
        for pane in page.lanes.values():
            if pane.session:
                assert pane.session.finished.wait(2)


def test_external_artifact_waits_for_stability_and_detects_replacement(tmp_path):
    output = tmp_path / 'out'
    output.mkdir()
    path = output / 'app.bin'
    path.write_bytes(b'first')
    (output / 'unrelated.txt').write_text('ignored')
    tracker = ArtifactTracker(output)
    assert tracker.scan()['waiting'] == 1
    first = tracker.scan()['items'][0]
    assert first['sha256'] == hashlib.sha256(b'first').hexdigest()

    changed = output / 'new'
    changed.write_bytes(b'other')
    original_stat = path.stat()
    os.utime(changed, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    changed.replace(path)
    with pytest.raises(ValueError, match='变化'):
        tracker.current_path(first)
    assert tracker.scan()['items'] == []
    second = tracker.scan()['items'][0]
    assert second['sha256'] == hashlib.sha256(b'other').hexdigest()
    assert tracker.current_path(second) == str(path.resolve())
    path.unlink()
    assert not tracker.scan()['items']


def test_new_routes_and_artifact_handoff(qtbot, tmp_path):
    window = MainWindow()
    qtbot.addWidget(window)
    try:
        window.toolbox.open_tool('dual_serial')
        assert window.toolbox.current_tool == 'dual_serial'
        window.toolbox.open_tool('stm32_artifacts')
        panel = window.stm32_page.artifacts
        assert window.stm32_page.tabs.currentWidget() is panel
        path = tmp_path / 'app.bin'
        path.write_bytes(b'firmware')
        panel.directory.setText(str(tmp_path))
        panel.toggle_watch()
        panel.timer.stop()
        qtbot.waitUntil(lambda: not panel.active)
        panel.scan()
        qtbot.waitUntil(lambda: panel.probe.isEnabled())
        panel.stage('probe')
        assert window.flash_input.text() == str(path.resolve())
        assert window.toolbox.current_route == 'stm32_flash'
        assert not window._flash_busy

        path.write_bytes(b'new version')
        panel.stage('probe')
        assert '变化' in panel.status.text()
    finally:
        window.close()


def test_new_preferences_are_saved_as_part_of_project(tmp_path):
    folder = tmp_path / 'build'
    folder.mkdir()
    path = tmp_path / 'board.aibox.json'
    project = Project.create(path, 'board', {
        'dual_serial': {'a': {'port': 'COM7', 'baud': 460800}, 'b': {'port': 'COM8'}},
        'stm32': {'artifacts': {'directory': str(folder)}},
    })
    assert project.data['settings']['stm32']['artifacts']['directory'] == 'build'
    current = Project.open(path).settings()
    assert current['dual_serial']['a']['baud'] == 460800
    assert current['stm32']['artifacts']['directory'] == str(folder.resolve())
