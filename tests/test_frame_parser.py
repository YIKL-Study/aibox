"""批12 功能②：协议帧解析器（增量状态机）

覆盖：模板配置校验（帧头/长度偏移/长度字节/CRC/字段）、基本字段解析
（u8/u16le/u16be/u32le/f32le）、sum8 与 CRC16-Modbus 校验、坏 CRC 跳过、
噪声重同步、半包拼接、一包多帧、非法长度丢弃、UI 帧行绿色显示（仅显示不落盘）
与解析配置持久化。

帧格式约定：帧头 + [长度字段@长度偏移] + 数据区 + [校验]，
长度值 = 长度字段之后到帧尾的字节数（含校验），帧总长 = 长度偏移+长度字节+长度值。
"""

import pytest

from aibox.core.config import ConfigStore
from aibox.core.frame_parser import FrameParser
from aibox.core.log_writer import LogWriter
from aibox.core.checksum import crc16_modbus
from tests.test_main_window import FastFakeSerial


def _build(qtbot, tmp_path):
    """构造注入 fake 串口/写入器/配置的主窗口"""
    fake = FastFakeSerial()
    writer = LogWriter(tmp_path)
    cfg = ConfigStore(tmp_path / "config.json")
    from aibox.ui.main_window import MainWindow

    win = MainWindow(open_port_fn=lambda p, b, **kw: fake, writer=writer, cfg=cfg)
    qtbot.addWidget(win)
    win.show()
    return win, fake, writer, cfg


# ---- 配置校验 ----

def test_bad_header_raises():
    """帧头非十六进制 → ValueError"""
    with pytest.raises(ValueError):
        FrameParser("ZZ 55", 2, 1, "none", [("temp", 1, "u8")])


def test_bad_crc_type_raises():
    """未知校验类型 → ValueError"""
    with pytest.raises(ValueError):
        FrameParser("AA55", 2, 1, "md5", [("temp", 1, "u8")])


def test_bad_len_size_raises():
    """长度字节数只允许 1/2 → ValueError"""
    with pytest.raises(ValueError):
        FrameParser("AA55", 2, 3, "none", [("temp", 1, "u8")])


def test_bad_field_type_raises():
    """未知字段类型 → ValueError"""
    with pytest.raises(ValueError):
        FrameParser("AA55", 2, 1, "none", [("temp", 1, "f64le")])


def test_field_size_mismatch_raises():
    """字段字节数与类型不符（u16 配 3 字节）→ ValueError"""
    with pytest.raises(ValueError):
        FrameParser("AA55", 2, 1, "none", [("temp", 3, "u16le")])


# ---- 字段解析 ----

def test_parse_u8_field():
    """u8 字段：AA 55 01 19 → temp=25"""
    p = FrameParser("AA55", 2, 1, "none", [("temp", 1, "u8")])
    frames = p.feed(bytes([0xAA, 0x55, 0x01, 0x19]))
    assert len(frames) == 1
    assert frames[0]["values"] == [("temp", 25)]


def test_parse_f32le_field():
    """f32le 字段：25.5 → 00 00 CC 41（长度值=数据区4字节，无校验）"""
    p = FrameParser("AA55", 2, 1, "none", [("temp", 4, "f32le")])
    frames = p.feed(b"\xAA\x55\x04" + b"\x00\x00\xCC\x41")
    assert frames[0]["values"] == [("temp", 25.5)]


def test_parse_u16le_and_u16be():
    """u16le 小端 / u16be 大端字节序正确"""
    p = FrameParser("AA55", 2, 1, "none", [("a", 2, "u16le"), ("b", 2, "u16be")])
    frames = p.feed(b"\xAA\x55\x04\x34\x12\x12\x34")
    assert frames[0]["values"] == [("a", 0x1234), ("b", 0x1234)]


def test_parse_u32le_field():
    """u32le 字段：0x11223344 → 44 33 22 11"""
    p = FrameParser("AA55", 2, 1, "none", [("n", 4, "u32le")])
    frames = p.feed(b"\xAA\x55\x04\x44\x33\x22\x11")
    assert frames[0]["values"] == [("n", 0x11223344)]


# ---- 校验 ----

def test_sum8_crc_ok_and_bad():
    """累加和8：校验通过产出帧，坏校验帧被跳过（长度值含1字节校验）"""
    frame = b"\xAA\x55\x02\x19"  # 长度值 2 = 数据 0x19 + 校验 1 字节
    p = FrameParser("AA55", 2, 1, "sum8", [("temp", 1, "u8")])
    assert p.feed(frame + bytes([sum(frame) & 0xFF]))[0]["values"] == [("temp", 25)]
    assert p.feed(frame + b"\x00") == []  # 坏 CRC：跳过不产出


def test_crc16_modbus_ok_and_bad():
    """CRC16-Modbus：附加小端 2 字节，坏校验跳过（长度值含2字节校验）"""
    frame = b"\xAA\x55\x03\x19"  # 长度值 3 = 数据 0x19 + 校验 2 字节
    p = FrameParser("AA55", 2, 1, "crc16_modbus", [("temp", 1, "u8")])
    crc = crc16_modbus(frame)
    frames = p.feed(frame + crc.to_bytes(2, "little"))
    assert frames[0]["values"] == [("temp", 25)]
    assert p.feed(frame + b"\x00\x00") == []


# ---- 状态机行为 ----

def test_noise_resync():
    """帧头前噪声与伪帧头片段被跳过，帧仍正确解析"""
    p = FrameParser("AA55", 2, 1, "none", [("temp", 1, "u8")])
    frames = p.feed(b"\x01\x02\xAA\x03\xAA\x55\x01\x19")
    assert len(frames) == 1
    assert frames[0]["values"] == [("temp", 25)]


def test_partial_frame_across_feeds():
    """半包：帧分两次到达，到齐后才产出（缓冲拼接）"""
    p = FrameParser("AA55", 2, 1, "none", [("temp", 1, "u8")])
    assert p.feed(b"\xAA\x55") == []
    assert p.feed(b"\x01") == []
    frames = p.feed(b"\x19")
    assert frames[0]["values"] == [("temp", 25)]


def test_multiple_frames_in_one_chunk():
    """一包多帧：一次 feed 产出多个解析结果"""
    p = FrameParser("AA55", 2, 1, "none", [("temp", 1, "u8")])
    frames = p.feed(b"\xAA\x55\x01\x19" + b"\xAA\x55\x01\x2A")
    assert [f["values"][0][1] for f in frames] == [25, 42]


def test_bogus_length_dropped_and_resync():
    """非法超长长度值：丢弃该帧头重新同步，后续合法帧不受影响"""
    p = FrameParser("AA55", 2, 2, "none", [("temp", 1, "u8")])
    bad = b"\xAA\x55\xFF\xFF"  # 长度值 0xFFFF 超上限
    frames = p.feed(bad + b"\xAA\x55\x01\x00\x19")  # 合法帧：长度=1（2字节小端）
    assert len(frames) == 1
    assert frames[0]["values"] == [("temp", 25)]


def test_frame_raw_hex_recorded():
    """解析结果带原始帧 hex 串（便于排查）"""
    p = FrameParser("AA55", 2, 1, "none", [("temp", 1, "u8")])
    frames = p.feed(b"\xAA\x55\x01\x19")
    assert frames[0]["raw"] == "aa 55 01 19"


# ---- UI 集成 ----

def test_ui_frame_line_green(qtbot, tmp_path):
    """启用解析后 RX 帧数据 → 日志区出现绿色 [帧] 行"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.frame_header_edit.setText("AA 55")
    win.spin_frame_len_off.setValue(2)
    win.frame_fields_edit.setText("temp:1:u8")
    win.chk_frame.setChecked(True)
    win.btn_frame_apply.click()
    win._on_data(b"\xAA\x55\x01\x19\r\n")
    win._flush_to_view()
    text = win.log_view.toPlainText()
    assert "[帧] temp=25 crc=OK" in text
    win.shutdown()
    writer.close()


def test_ui_frame_disabled_no_line(qtbot, tmp_path):
    """未启用解析 → 无 [帧] 行（回归保护）"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win._on_data(b"\xAA\x55\x01\x19\r\n")
    win._flush_to_view()
    assert "[帧]" not in win.log_view.toPlainText()
    win.shutdown()
    writer.close()


def test_ui_frame_line_not_in_events(qtbot, tmp_path):
    """帧行仅显示不落盘：不进事件流（模式切换重建不复活，日志文件无此行）"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.frame_fields_edit.setText("temp:1:u8")
    win.chk_frame.setChecked(True)
    win.btn_frame_apply.click()
    win._on_data(b"\xAA\x55\x01\x19")
    win._flush_to_view()
    assert all("[帧]" not in str(d) for _, d in win._events)
    win.shutdown()
    writer.close()


def test_ui_frame_bad_config_status(qtbot, tmp_path):
    """字段配置非法时应用 → 状态栏提示且不启用"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.frame_fields_edit.setText("temp:9:u8")
    win.chk_frame.setChecked(True)
    win.btn_frame_apply.click()
    assert win._frame_enabled is False
    win.shutdown()
    writer.close()


def test_frame_help_present(qtbot, tmp_path):
    """设置页常驻字段格式使用说明（名称:字节数:类型 与类型列表）"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    assert "字段格式" in win.frame_help_label.text()
    assert "u16le" in win.frame_help_label.text()
    win.shutdown()
    writer.close()


def test_frame_config_persisted(qtbot, tmp_path):
    """帧解析配置持久化，重启后恢复"""
    win, fake, writer, cfg = _build(qtbot, tmp_path)
    win.frame_header_edit.setText("AB CD")
    win.spin_frame_len_off.setValue(3)
    win.frame_fields_edit.setText("v:2:u16le")
    win._save_settings()
    win.shutdown()
    writer.close()

    win2, fake2, writer2, cfg2 = _build(qtbot, tmp_path)
    assert win2.frame_header_edit.text() == "AB CD"
    assert win2.spin_frame_len_off.value() == 3
    assert win2.frame_fields_edit.text() == "v:2:u16le"
    win2.shutdown()
    writer2.close()
