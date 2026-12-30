"""批22：AI 命令桥 —— GUI 占用串口时 CLI send 自动经 GUI 代发，收发全走 GUI 落盘"""

import json
import threading
import time

from aibox.cli.__main__ import main as cli_main
from aibox.core.ai_bridge import AIBridgeServer, send_via_bridge
from aibox.core.log_writer import LogWriter
from aibox.ui.main_window import MainWindow

from tests.test_main_window import FastFakeSerial


# ---- core：桥服务与客户端 ----

class Wire:
    """In-memory connection with the same line boundaries as the TCP protocol."""

    def __init__(self, message=b''):
        self.message = message

    def settimeout(self, seconds):
        self.timeout = seconds

    def recv(self, size):
        piece, self.message = self.message[:size], self.message[size:]
        return piece

    def sendall(self, message):
        self.message += message

    def close(self):
        pass


def test_bridge_rejects_interrupted_message_before_dispatch():
    seen = []
    server = AIBridgeServer(lambda req: seen.append(req) or {'ok': True})
    for message in (b'', b'{"cmd":"send","text":"AT"}', b'\n{"cmd":"open"}',
                    b'{"cmd":"open"}\n{"cmd":"close"}\n'):
        wire = Wire(message)
        server._serve_one(wire)
        assert not seen
        assert json.loads(wire.message)['ok'] is False


def test_bridge_accepts_long_utf8_line_split_inside_character():
    req = {'cmd': 'send', 'text': 'a' * 4073 + '串口'}
    raw = json.dumps(req, ensure_ascii=False, separators=(',', ':')).encode('utf-8') + b'\n'
    assert len(raw) > 4096
    server = AIBridgeServer(lambda message: {'ok': True, 'echo': message})
    wire = Wire(raw)
    server._serve_one(wire)
    assert json.loads(wire.message) == {'ok': True, 'echo': req}


def test_bridge_rejects_interrupted_response_without_retry(monkeypatch):
    requests = []

    class Interrupted(Wire):
        def sendall(self, message):
            requests.append(json.loads(message))
            self.message = b'{"ok":true,"expected_found":true}'

    monkeypatch.setattr('aibox.core.ai_bridge.socket.create_connection', lambda *a, **k: Interrupted())
    result = send_via_bridge('127.0.0.1', 1234, {'cmd': 'send', 'text': 'AT'})
    assert result['ok'] is False and len(requests) == 1


def test_bridge_busy_command_expires_instead_of_running_late():
    seen = []
    server = AIBridgeServer(lambda req: seen.append(req) or {'ok': True})
    wire = Wire(b'{"cmd":"close"}\n')
    worker = threading.Thread(target=server._serve_one, args=(wire,))
    with server._lock:
        worker.start()
        worker.join(timeout=2.5)
    worker.join(timeout=1)
    assert not seen and not worker.is_alive()
    assert json.loads(wire.message)['ok'] is False
    # No retry or replay, and a new request still works after the active command ends.
    wire = Wire(b'{"cmd":"status"}\n')
    server._serve_one(wire)
    assert seen == [{'cmd': 'status'}] and json.loads(wire.message)['ok']


def test_bridge_stop_invalidates_already_accepted_connections():
    seen = []
    server = AIBridgeServer(lambda req: seen.append(req) or {'ok': True})
    wire = Wire(b'{"cmd":"open"}\n')
    server.stop()
    server._serve_one(wire)
    assert not seen and json.loads(wire.message)['ok'] is False


def test_bridge_roundtrip():
    """请求一行 JSON → handler 处理 → 回一行 JSON；多请求串行处理"""
    seen = []

    def handler(req):
        seen.append(req)
        return {"ok": True, "echo": req.get("text")}

    srv = AIBridgeServer(handler)
    port = srv.start()
    try:
        resp = send_via_bridge("127.0.0.1", port, {"cmd": "send", "text": "AT"})
        assert resp == {"ok": True, "echo": "AT"}
        resp2 = send_via_bridge("127.0.0.1", port, {"cmd": "send", "text": "hi"})
        assert resp2["echo"] == "hi"
        assert seen == [{"cmd": "send", "text": "AT"}, {"cmd": "send", "text": "hi"}]
    finally:
        srv.stop()


def test_bridge_bad_request_returns_error():
    """非法 JSON/请求崩溃都返回结构化错误，不挂掉服务（下一条请求仍可用）"""
    srv = AIBridgeServer(lambda req: 1 / 0)  # handler 必崩
    port = srv.start()
    try:
        resp = send_via_bridge("127.0.0.1", port, {"cmd": "send"})
        assert resp["ok"] is False and "error" in resp
        resp2 = send_via_bridge("127.0.0.1", port, {"cmd": "send"})
        assert resp2["ok"] is False  # 服务仍存活
    finally:
        srv.stop()


def test_bridge_connect_refused():
    """桥未启动 → 客户端拿到 ok=False 的结构化错误"""
    resp = send_via_bridge("127.0.0.1", 1, {"cmd": "send"}, timeout=1)
    assert resp["ok"] is False and "error" in resp


# ---- MainWindow 桥处理器 ----

def _build_open(qtbot, tmp_path):
    """构造并打开端口的主窗口"""
    fake = FastFakeSerial([])
    writer = LogWriter(tmp_path)
    win = MainWindow(open_port_fn=lambda p, b, **kw: fake, writer=writer)
    qtbot.addWidget(win)
    win.handle_open()
    return win, fake, writer


def _build_closed(qtbot, tmp_path):
    """构造未打开端口的主窗口（验证桥自动打开）"""
    fake = FastFakeSerial([])
    writer = LogWriter(tmp_path)
    win = MainWindow(open_port_fn=lambda p, b, **kw: fake, writer=writer)
    qtbot.addWidget(win)
    return win, fake, writer


def _read_log(writer):
    """读当日日志全文（等待落盘；LogWriter 无固定文件名属性，按 glob 取最新）"""
    time.sleep(0.3)
    files = sorted(writer.log_dir.glob("serial_*.log"))
    assert files, "日志文件不存在"
    return "".join(f.read_text(encoding="utf-8") for f in files)


def test_bridge_send_text_logs_tx(qtbot, tmp_path):
    """桥代发文本：写进串口、[TX] 落盘、返回 ok 与 sent_bytes"""
    win, fake, writer = _build_open(qtbot, tmp_path)
    resp = win._bridge_handle({"cmd": "send", "text": "AT+GMR"})
    assert resp["ok"] is True
    assert resp["sent_bytes"] == 6 and resp["sent_hex"] == "41 54 2b 47 4d 52"
    assert b"AT+GMR" in fake.written
    assert "[TX] AT+GMR" in _read_log(writer)
    win.shutdown()
    writer.close()


def test_bridge_send_hex_and_crlf(qtbot, tmp_path):
    """桥代发 HEX + 自动回车：按字节正确组装"""
    win, fake, writer = _build_open(qtbot, tmp_path)
    resp = win._bridge_handle({"cmd": "send", "hex": "01 03 0x00 00", "crlf": True})
    assert resp["ok"] is True
    assert fake.written[-1] == bytes([0x01, 0x03, 0x00, 0x00, 0x0D, 0x0A])
    win.shutdown()
    writer.close()


def test_bridge_expect_matches_rx(qtbot, tmp_path):
    """--expect：发送后设备回包（注入 fake 读缓冲）→ matched=True 且带回包内容"""
    win, fake, writer = _build_open(qtbot, tmp_path)

    def delayed_reply():
        time.sleep(0.3)
        fake._chunks.append(b"OK\r\n")  # SerialReader 线程读到 → _on_data → 桥捕获

    t = threading.Thread(target=delayed_reply)
    t.start()
    resp = win._bridge_handle({"cmd": "send", "text": "AT", "expect": "OK", "timeout": 3})
    t.join()
    assert resp["ok"] is True and resp["expected_found"] is True
    assert "OK" in resp["reply_text"]
    assert "[RX] OK" in _read_log(writer)  # 回包也全量落盘
    win.shutdown()
    writer.close()


def test_bridge_expect_timeout(qtbot, tmp_path):
    """--expect 无回应：matched=False → CLI 语义为失败"""
    win, fake, writer = _build_open(qtbot, tmp_path)
    resp = win._bridge_handle({"cmd": "send", "text": "AT", "expect": "OK", "timeout": 0.5})
    assert resp["ok"] is True and resp["expected_found"] is False
    assert resp["reply_text"] == ""
    win.shutdown()
    writer.close()


def test_bridge_port_mismatch_rejected(qtbot, tmp_path):
    """GUI 已开 COM 请求另一 COM → 明确报错，不误发"""
    win, fake, writer = _build_open(qtbot, tmp_path)
    resp = win._bridge_handle({"cmd": "send", "text": "x", "port": "COM99"})
    assert resp["ok"] is False and "COM99" in resp["error"]
    assert fake.written == []
    win.shutdown()
    writer.close()


def test_bridge_auto_open_when_closed(qtbot, tmp_path):
    """GUI 未开串口：桥自动按窗口当前配置打开再代发（保持打开，GUI 状态真实）"""
    win, fake, writer = _build_closed(qtbot, tmp_path)
    win.port_box.setCurrentText("COM9")
    resp = win._bridge_handle({"cmd": "send", "text": "AT"})
    assert resp["ok"] is True and resp["auto_opened"] is True
    assert resp["port"] == "COM9"
    assert b"AT" in fake.written
    assert win._reader is not None  # 打开后保持
    win.shutdown()
    writer.close()


def test_bridge_never_opens_a_different_configured_port(qtbot, tmp_path):
    win, fake, writer = _build_closed(qtbot, tmp_path)
    try:
        win.port_box.setCurrentText("COM3")
        resp = win._bridge_handle({"cmd": "send", "port": "COM9", "text": "AT"})
        assert not resp["ok"] and win._sender is None and not fake.written
        assert win.port_box.currentText() == "COM3"
    finally:
        win.shutdown()
        writer.close()


def test_bridge_rechecks_pid_and_port_before_controlling_window(qtbot, tmp_path):
    import os
    win, fake, writer = _build_closed(qtbot, tmp_path)
    try:
        win.port_box.setCurrentText("COM3")
        win.handle_open()
        original = win._sender
        for req in ({"cmd": "open", "port": "COM9"},
                    {"cmd": "send", "port": "COM3", "target_pid": os.getpid() + 1, "text": "AT"},
                    {"cmd": "close", "port": "COM9"},
                    {"cmd": "close", "target_pid": os.getpid() + 1}):
            assert not win._bridge_handle(req)["ok"], req
            assert win._sender is original and not fake.written
    finally:
        win.shutdown()
        writer.close()


def test_bridge_lost_connection_after_selection_does_not_auto_reopen(qtbot, tmp_path):
    win, fake, writer = _build_closed(qtbot, tmp_path)
    try:
        win.port_box.setCurrentText("COM9")
        resp = win._bridge_handle({"cmd": "send", "port": "COM9", "text": "AT",
                                   "require_connected": True})
        assert not resp["ok"] and win._sender is None and not fake.written
    finally:
        win.shutdown()
        writer.close()


def test_bridge_queued_open_is_rejected_after_window_shutdown(qtbot, tmp_path):
    from concurrent.futures import Future
    win, fake, writer = _build_closed(qtbot, tmp_path)
    future = Future()
    try:
        win.shutdown()
        win._handle_bridge_ctl(dict(action='open', port='COM9', baud='', future=future))
        assert not future.result(timeout=1)['ok']
        assert win._sender is None and not fake.written
    finally:
        win.shutdown()
        writer.close()


def test_bridge_empty_text_rejected(qtbot, tmp_path):
    """空文本不发（与 UI 发送规则一致）"""
    win, fake, writer = _build_open(qtbot, tmp_path)
    resp = win._bridge_handle({"cmd": "send", "text": "   "})
    assert resp["ok"] is False and fake.written == []
    win.shutdown()
    writer.close()


# ---- 批23：桥串口控制（open/close/status）----

def test_bridge_status_reports_state(qtbot, tmp_path):
    """status：返回连接状态/端口/波特率，只读不改"""
    win, fake, writer = _build_open(qtbot, tmp_path)
    resp = win._bridge_handle({"cmd": "status"})
    assert resp["ok"] is True
    assert resp["connected"] is True
    assert resp["port"] == win.port_box.currentText().strip()
    win.shutdown()
    writer.close()


def test_bridge_open_close_roundtrip(qtbot, tmp_path):
    """open 带覆盖参数：切端口/波特率并打开；close 关闭；幂等不报错"""
    win, fake, writer = _build_closed(qtbot, tmp_path)
    def request(args):
        result=[]
        thread=threading.Thread(target=lambda:result.append(win._bridge_handle(args)))
        thread.start();qtbot.waitUntil(lambda:not thread.is_alive(),timeout=7000);thread.join()
        return result[0]
    resp = request({"cmd": "open", "port": "COM9", "baud": "115200"})
    assert resp["ok"] is True and resp["connected"] is True and resp["port"] == "COM9"
    assert win.baud_box.currentText().strip() == "115200"
    assert resp["already_open"] is False
    resp2 = request({"cmd": "close"})
    assert resp2["ok"] is True and resp2["connected"] is False
    resp3 = request({"cmd": "close"})   # 重复关闭幂等
    assert resp3["ok"] is True and resp3["already_closed"] is True
    resp4 = request({"cmd": "open"})    # 无参按当前配置再开
    assert resp4["ok"] is True and resp4["connected"] is True
    assert resp4["already_open"] is False
    resp5 = request({"cmd": "open"})    # 已开幂等
    assert resp5["ok"] is True and resp5["already_open"] is True
    win.shutdown()
    writer.close()


def test_window_closing_device_keeps_bridge_for_same_pid(qtbot, tmp_path, monkeypatch):
    """Exercise the actual window and runtime file even when local TCP clients are blocked."""
    from aibox.core import runtime_info
    monkeypatch.setenv('APPDATA', str(tmp_path))
    runtime_info.write_runtime(tmp_path)
    win, _, writer = _build_closed(qtbot, tmp_path)
    bridge = win._start_bridge()
    try:
        assert bridge and win._bridge_handle(dict(cmd='open', port='COM9'))['connected']
        win.handle_close()
        qtbot.waitUntil(lambda: win._serial_closing is None)
        instance = runtime_info.select_gui_bridge('open', 'COM3')
        assert instance['bridge_port'] == bridge and not instance['connected']
        assert win._bridge_handle(dict(cmd='open', port='COM3'))['port'] == 'COM3'
        win._handle_disconnected()
        qtbot.waitUntil(lambda: win._serial_closing is None)
        assert runtime_info.read_runtime()['bridge_port'] == bridge
    finally:
        win.shutdown()
        writer.close()
    assert runtime_info.read_runtime()['bridge_port'] is None


def test_cli_bridge_roundtrip_with_two_windows_and_simulated_serial(qtbot, tmp_path, monkeypatch, capsys):
    """Exercise both JSON endpoints in memory and use the real GUI writer and reader."""
    import os
    from aibox.core import runtime_info
    from aibox.core.tool_service import ToolService
    from tests.test_cli_session import wait_job

    monkeypatch.setenv('APPDATA', str(tmp_path))
    win, fake, writer = _build_closed(qtbot, tmp_path)
    win.port_box.setCurrentText('COM9')
    win.handle_open()
    pid = os.getpid()
    windows = [dict(pid=pid - 1, connected=True, port='COM3', bridge_port=31003, bridge_protocol=2),
               dict(pid=pid, connected=True, port='COM9', bridge_port=31009, bridge_protocol=2)]
    monkeypatch.setattr(runtime_info, 'list_runtime', lambda: windows)
    bridge = AIBridgeServer(win._bridge_handle)
    targets = []

    class Client(Wire):
        def sendall(self, message):
            other = Wire(message)
            bridge._serve_one(other)
            self.message = other.message

    def connect(address, timeout):
        targets.append(address)
        return Client()

    monkeypatch.setattr('aibox.core.ai_bridge.socket.create_connection', connect)
    reply = [b'BUSY']
    original = fake.write

    def write(data):
        count = original(data)
        fake._chunks.extend(reply)
        return count

    monkeypatch.setattr(fake, 'write', write)
    service = ToolService(tmp_path / 'local-session')
    try:
        args = ['send', '--port', 'COM9', '--text', 'AT', '--expect', 'OK', '--timeout', '0.25']
        assert cli_main(args) == 1
        result = json.loads(capsys.readouterr().out)
        assert not result['ok'] and result['pid'] == pid and result['reply_text'] == 'BUSY'
        task = dict(version=1, name='two windows', steps=[
            dict(id='request', type='serial', params=dict(port='COM9', text='AT', expect='OK', timeout=.25)),
            dict(id='never', type='serial', params=dict(port='COM9', text='NEVER')),
        ])
        job = wait_job(service, service.start_task(task)['job_id'])
        assert job['state'] == 'failed' and len(job['result']['steps']) == 1
        assert job['result']['steps'][0]['result']['reply_text'] == 'BUSY'
        reply[:] = [b'O', b'K\r\n']
        assert cli_main(args + ['--pid', str(pid)]) == 0
        result = json.loads(capsys.readouterr().out)
        assert result['ok'] and result['expected_found'] and result['reply_text'] == 'OK\r\n'
        assert targets == [('127.0.0.1', 31009)] * 3
        assert fake.written == [b'AT'] * 3
    finally:
        service.close()
        win.shutdown()
        writer.close()


def test_live_bridge_remains_discoverable_after_serial_close(qtbot, tmp_path, monkeypatch):
    """Close only the device, then find and reopen it through the same GUI process."""
    from aibox.core import runtime_info
    monkeypatch.setenv('APPDATA', str(tmp_path))
    runtime_info.write_runtime(tmp_path)
    win, _, writer = _build_closed(qtbot, tmp_path)
    bridge = win._start_bridge()

    def request(action, **params):
        reply = []
        thread = threading.Thread(target=lambda: reply.append(
            send_via_bridge('127.0.0.1', bridge, dict(cmd=action, **params))))
        thread.start()
        qtbot.waitUntil(lambda: not thread.is_alive(), timeout=8000)
        thread.join()
        assert reply[0]['ok'], reply
        return reply[0]

    try:
        assert bridge
        assert request('open', port='COM9')['connected']
        assert not request('close')['connected']
        qtbot.waitUntil(lambda: win._serial_closing is None)
        assert runtime_info.read_runtime()['bridge_port'] == bridge
        assert not request('status')['connected']
        assert request('open', port='COM3')['port'] == 'COM3'
    finally:
        win.shutdown()
        writer.close()
    assert runtime_info.read_runtime()['bridge_port'] is None


# ---- CLI：send 自动走桥 ----

def test_cli_send_routes_through_bridge(tmp_path, monkeypatch, capsys):
    """runtime 有存活实例 → CLI send 自动走桥，不直连串口"""
    srv = AIBridgeServer(lambda req: {"ok": True, "expected_found": True,
                                      "sent_bytes": 2, "reply_text": "OK"})
    port = srv.start()
    monkeypatch.setattr("aibox.core.runtime_info.list_runtime",
                        lambda cleanup=True: [{"pid": 1, "bridge_port": port}])
    try:
        code = cli_main(["send", "--port", "COM9", "--text", "AT", "--expect", "OK"])
        out = capsys.readouterr().out
        assert code == 0
        assert json.loads(out)["expected_found"] is True
    finally:
        srv.stop()


def test_cli_send_expect_fail_via_bridge(tmp_path, monkeypatch, capsys):
    """桥返回未命中 → 退出码非 0"""
    srv = AIBridgeServer(lambda req: {"ok": True, "expected_found": False})
    port = srv.start()
    monkeypatch.setattr("aibox.core.runtime_info.list_runtime",
                        lambda cleanup=True: [{"pid": 1, "bridge_port": port}])
    try:
        assert cli_main(["send", "--port", "COM9", "--text", "AT", "--expect", "OK"]) == 1
    finally:
        srv.stop()


def test_cli_send_no_instance_falls_back_direct(tmp_path, monkeypatch):
    """无存活实例（GUI 没开）→ 走原有直连路径（由既有直连测试覆盖，这里验证不碰桥）"""
    monkeypatch.setenv("APPDATA", str(tmp_path))  # 空 APPDATA：无 runtime 分片
    import serial as serial_mod

    opened = []

    class FakePort:
        def __init__(self, *a, **kw):
            opened.append(a)
        def write(self, data):
            return len(data)
        def read(self, size=1):
            return b""
        def close(self):
            pass

    monkeypatch.setattr(serial_mod, "Serial", FakePort)
    assert cli_main(["send", "--port", "COM9", "--text", "AT"]) == 0
    assert opened  # 直连路径执行


# ---- CLI：launch（批23.5 AI 自动拉起 GUI）----

def test_cli_launch_spawns_gui_when_not_running(tmp_path, monkeypatch, capsys):
    """无存活实例 → 分离进程拉起 GUI 并等待发现文件出现后返回实例信息"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    calls = []

    def fake_popen(*a, **kw):
        calls.append(a)
        # 模拟 GUI 启动后写入 runtime 分片（write_runtime 动态读 APPDATA 环境变量）
        from aibox.core.runtime_info import write_runtime
        write_runtime(str(tmp_path / "logs"), port="COM9")
        return None

    monkeypatch.setattr("subprocess.Popen", fake_popen)
    assert cli_main(["launch"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["already_running"] is False and out["instances"][0]["port"] == "COM9"
    assert calls  # 确实拉起了 GUI


def test_cli_launch_noop_when_running(tmp_path, monkeypatch, capsys):
    """已有存活实例 → 不重复拉起，直接返回现状"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    from aibox.core.runtime_info import write_runtime
    write_runtime(str(tmp_path / "logs"), port="COM9")
    spawned = []
    monkeypatch.setattr("subprocess.Popen", lambda *a, **kw: spawned.append(a))
    assert cli_main(["launch"]) == 0
    assert json.loads(capsys.readouterr().out)["already_running"] is True
    assert not spawned  # 未重复拉起


# ---- 批23.5：install.json 安装登记 + launch 优先 exe ----

def test_install_roundtrip_and_refresh(tmp_path, monkeypatch):
    """登记/读取往返；重复写入全量刷新（exe 挪位置后路径更新）"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    from aibox.core.runtime_info import read_install, write_install

    assert read_install() is None  # 未登记
    write_install(r"D:\old\AI串口工具.exe", r"D:\old\logs")
    assert read_install()["exe_path"] == r"D:\old\AI串口工具.exe"
    write_install(r"E:\new\AI串口工具.exe", r"E:\new\logs")  # 挪位置后重写
    ins = read_install()
    assert ins["exe_path"] == r"E:\new\AI串口工具.exe"
    assert ins["last_log_dir"] == r"E:\new\logs"
    assert "updated_at" in ins


def test_cli_launch_prefers_registered_exe(tmp_path, monkeypatch, capsys):
    """有登记且 exe 存在 → launch 启动 exe 而非 python -m"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    fake_exe = tmp_path / "AI串口工具.exe"
    fake_exe.write_bytes(b"MZ")  # isfile 检查通过即可
    from aibox.core.runtime_info import write_install, write_runtime
    write_install(str(fake_exe), str(tmp_path / "logs"))
    spawned = []

    def fake_popen(argv, **kw):
        spawned.append(argv)
        # 模拟 GUI 启动后写发现文件
        write_runtime(str(tmp_path / "logs"))
        return None

    monkeypatch.setattr("subprocess.Popen", fake_popen)
    assert cli_main(["launch"]) == 0
    assert json.loads(capsys.readouterr().out)["already_running"] is False
    assert spawned and spawned[0] == [str(fake_exe)]  # 启动的是 exe


def test_cli_launch_falls_back_python_when_exe_missing(tmp_path, monkeypatch, capsys):
    """登记的 exe 已被删 → 回退 python -m aibox.ui"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    from aibox.core.runtime_info import write_install, write_runtime
    write_install(str(tmp_path / "gone.exe"))  # 路径不存在
    spawned = []

    def fake_popen(argv, **kw):
        spawned.append(argv)
        write_runtime(str(tmp_path / "logs"))
        return None

    monkeypatch.setattr("subprocess.Popen", fake_popen)
    assert cli_main(["launch"]) == 0
    assert spawned[0][-2:] == ["-m", "aibox.ui"]  # 回退 python 模块启动


# ---- CLI：ctrl（批23 串口遥控）----

def test_cli_ctrl_status_open_close(tmp_path, monkeypatch, capsys):
    """aibox ctrl：status/open/close 经桥，JSON 输出，状态码随成败"""
    srv = AIBridgeServer(lambda req: {
        "status": {"ok": True, "connected": False, "port": "COM9"},
        "open": {"ok": True, "connected": True, "port": "COM9", "already_open": False, "baud": req.get("baud")},
        "close": {"ok": True, "connected": False, "already_closed": False},
    }.get(req.get("cmd"), {"ok": False, "error": "未知命令"}))
    port = srv.start()
    monkeypatch.setattr("aibox.core.runtime_info.list_runtime",
                        lambda cleanup=True: [{"pid": 1, "bridge_port": port, "bridge_protocol": 2}])
    try:
        assert cli_main(["ctrl", "status"]) == 0
        assert json.loads(capsys.readouterr().out)["connected"] is False
        assert cli_main(["ctrl", "open", "--port", "COM9", "--baud", "115200"]) == 0
        opened = json.loads(capsys.readouterr().out)
        assert opened["connected"] is True and int(opened["baud"]) == 115200
        assert cli_main(["ctrl", "close"]) == 0
        capsys.readouterr()
    finally:
        srv.stop()


def test_cli_ctrl_failure_exit_code(tmp_path, monkeypatch, capsys):
    """桥返回失败 / 无实例 → 非 0 退出码"""
    srv = AIBridgeServer(lambda req: {"ok": False, "error": "打开失败"})
    port = srv.start()
    monkeypatch.setattr("aibox.core.runtime_info.list_runtime",
                        lambda cleanup=True: [{"pid": 1, "bridge_port": port}])
    try:
        assert cli_main(["ctrl", "open"]) == 1
    finally:
        srv.stop()
    monkeypatch.setenv("APPDATA", str(tmp_path / "empty"))  # 无实例
    assert cli_main(["ctrl", "status"]) == 1
