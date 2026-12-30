import json
import socket
import struct
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import pytest
from aibox.core.network_tools import http_request, MQTTSession, redact, safe_url


@contextmanager
def http_server():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith('/large'): body = b'x' * 50000
            else: body = json.dumps({'value': 42, 'token': 'SECRET_RESPONSE'}).encode()
            self.send_response(200); self.send_header('Content-Type', 'application/json; charset=utf-8'); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
            self.send_response(201); self.end_headers(); self.wfile.write(body)
        def log_message(self, *args): pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    try: yield 'http://127.0.0.1:%d' % server.server_port
    finally: server.shutdown(); server.server_close(); thread.join(2)


def test_http_real_roundtrip_redaction_limits_and_upload(tmp_path):
    log = []
    with http_server() as url:
        result = http_request('GET', url + '/?token=SECRET_QUERY', headers={'Authorization': 'Bearer SECRET_HEADER'}, logger=lambda *v: log.append(v))
        assert result['status'] == 200 and json.loads(result['body'])['value'] == 42
        assert 'SECRET' not in str(log)
        limited = http_request('GET', url + '/large', max_bytes=100)
        assert limited['bytes'] == 100 and limited['truncated']
        result = http_request('POST', url, body='hello')
        assert result['status'] == 201 and result['body'] == 'hello'
        source = tmp_path / 'upload.txt'; source.write_text('uploaded-file')
        assert 'uploaded-file' in http_request('POST', url, upload=source)['body']
    with pytest.raises(ValueError): http_request('GET', 'http://user:pass@localhost/')


def test_mqtt_real_protocol_subscribe_publish():
    server = socket.socket(); server.bind(('127.0.0.1', 0)); server.listen(1); server.settimeout(3)
    events = []; received = []; errors = []
    def exact(conn, count):
        out = b''
        while len(out) < count:
            piece = conn.recv(count-len(out))
            if not piece: raise EOFError()
            out += piece
        return out
    def serve():
        try:
            conn, _ = server.accept()
            with conn:
                conn.settimeout(3)
                while True:
                    first = exact(conn, 1)[0]; length = 0; multiplier = 1
                    while True:
                        byte = exact(conn,1)[0]; length += (byte & 127) * multiplier
                        if not byte & 128: break
                        multiplier *= 128
                    data = exact(conn, length)
                    kind = first >> 4
                    if kind == 1: conn.sendall(b'\x20\x02\x00\x00')
                    elif kind == 8:
                        conn.sendall(b'\x90\x03'+data[:2]+b'\x00')
                        topic, payload = b'device/status', b'{"temp":25}'
                        packet = struct.pack('>H',len(topic))+topic+payload
                        conn.sendall(bytes([0x30,len(packet)])+packet)
                    elif kind == 3:
                        topic_len = int.from_bytes(data[:2], 'big')
                        qos = (first >> 1) & 3
                        pos = 2 + topic_len
                        if qos:
                            mid = data[pos:pos+2]
                            pos += 2
                        # publish() can return as soon as the client receives PUBACK.
                        received.append(data[pos:])
                        if qos:
                            conn.sendall(b'\x40\x02' + mid)
                    elif kind == 12: conn.sendall(b'\xd0\x00')
                    elif kind == 14: return
        except (EOFError,OSError): pass
        except BaseException as exc: errors.append(exc)
    thread=threading.Thread(target=serve,daemon=True); thread.start()
    session=MQTTSession('127.0.0.1', server.getsockname()[1], timeout=2, on_message=events.append)
    try:
        session.connect(); session.subscribe('device/#')
        import time
        deadline=time.monotonic()+2
        while not events and time.monotonic()<deadline: time.sleep(0.01)
        assert events and events[0]['topic']=='device/status'
        assert session.publish('device/cmd','run',qos=1)['published']
        assert received == [b'run']
    finally:
        session.close(); server.close(); thread.join(3)
    assert not errors


def test_network_gui_settings_never_persist_credentials(qtbot, tmp_path):
    from aibox.ui.main_window import MainWindow
    from aibox.core.workspace import Project
    win=MainWindow(); qtbot.addWidget(win); page=win.network_tools_page
    page.password.setText('SECRET_PASSWORD'); page.headers.setPlainText('{"Authorization":"SECRET_HEADER","X-Value":"ok"}')
    page.url.setText('https://example.org/?token=SECRET_QUERY')
    page.body.setPlainText('{"password":"SECRET_BODY","value":1}')
    settings=page.settings()
    assert 'SECRET' not in json.dumps(settings)
    project=Project.create(tmp_path/'a.json','A',{'network_tools':{'mqtt':{'password':'SECRET_PW','username':'name'},'http':{'headers':{'Authorization':'SECRET_HEADER'},'body':'{"token":"SECRET_BODY"}'}}})
    exported=project.export(tmp_path/'export.json')
    assert 'SECRET' not in exported.path.read_text()
    assert 'username' not in exported.data['settings']['network_tools']['mqtt']
    win.close()
