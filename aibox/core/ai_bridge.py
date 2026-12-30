"""AI 命令桥（批22）：GUI 进程内起本地 TCP 服务，CLI send 经桥由 GUI 代发。

- 目的：GUI 打开串口独占设备，CLI 直连会 PermissionError；经桥代发后
  TX/RX 全走 GUI 的显示与落盘，日志全量单一数据源（硬约束不破坏）
- 协议：127.0.0.1 + 逐行 JSON（一请求一行 → 一响应一行，处理完即断开）
  请求 {"cmd": "send", "text"/"hex", "crlf", "expect", "timeout", "port"}
  响应 {"ok", "sent_bytes", "sent_hex", "expected_found", "reply_text",
        "reply_hex", "elapsed_s", "auto_opened", "port", "error"}
- 桥地址端口写进 runtime_<pid>.json（bridge_port 字段），AI 经 aibox-cli where 获知
"""
import json
import socket
import threading

from aibox.core.serial_reply import send_result, wait_expect
from aibox.core.runtime_info import BRIDGE_PROTOCOL, same_serial_port
from aibox.core.serial_params import bridge_baud


def _read_message(conn):
    """Require a complete JSON line. EOF alone is not an instruction to execute."""
    buf = bytearray()
    while True:
        chunk = conn.recv(4096)
        if not chunk:
            raise ValueError('命令桥消息未完整接收')
        buf.extend(chunk)
        if b'\n' in chunk:
            if not chunk.endswith(b'\n') or b'\n' in chunk[:-1]:
                raise ValueError('命令桥每次只接收一行 JSON')
            return json.loads(buf.decode('utf-8'))


class AIBridgeServer:
    """本地 JSON 行协议 TCP 服务：每个请求独立连接，handler 串行处理"""

    def __init__(self, handler):
        self._handler = handler
        self._sock = None
        self._thread = None
        self._stopped = False
        self._lock = threading.Lock()  # 请求处理串行化（写串口不可并发）

    def start(self, host="127.0.0.1"):
        """启动监听（自动挑空闲端口），返回实际端口"""
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((host, 0))
        self._sock.listen(4)
        self._stopped = False
        self._thread = threading.Thread(target=self._accept_loop, args=(self._sock,), daemon=True)
        self._thread.start()
        return self._sock.getsockname()[1]

    def stop(self):
        """停止服务并关闭监听套接字"""
        self._stopped = True
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def _accept_loop(self, listener):
        while not self._stopped:
            try:
                conn, _ = listener.accept()
            except OSError:
                break  # stop() 关闭监听后正常退出
            threading.Thread(target=self._serve_one, args=(conn,), daemon=True).start()

    def _dispatch(self, req):
        if not isinstance(req, dict):
            return dict(ok=False, error='非法请求（非 JSON 对象）')
        # Keep the queue within the client's overhead budget. Never execute a
        # pending close/send after a previous long-running expect finishes.
        if not self._lock.acquire(timeout=1.0):
            return dict(ok=False, error='命令桥忙，等待超过 1 秒，本次操作未执行')
        try:
            if self._stopped:
                return dict(ok=False, error='命令桥已停止，本次操作未执行')
            return self._handler(req)
        except Exception as exc:
            return dict(ok=False, error=str(exc))
        finally:
            self._lock.release()

    def _serve_one(self, conn):
        """处理单个连接：读一行请求 → handler → 回一行响应（异常转结构化错误）"""
        try:
            conn.settimeout(10)
            try:
                req = _read_message(conn)
            except ValueError:
                resp = dict(ok=False, error='命令桥请求不是完整的 JSON 行，未执行')
            else:
                resp = self._dispatch(req)
            conn.sendall((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
        except OSError:
            pass  # 客户端提前断开等网络错误忽略
        finally:
            try:
                conn.close()
            except OSError:
                pass


def send_via_bridge(host, port, request, timeout=10.0):
    """CLI 侧客户端：发一行 JSON 请求，收一行 JSON 响应；任何失败返回 ok=False"""
    try:
        sock = socket.create_connection((host, port), timeout=min(timeout, 10.0))
        try:
            sock.settimeout(timeout)
            sock.sendall((json.dumps(request, ensure_ascii=False) + "\n").encode("utf-8"))
            reply = _read_message(sock)
            if not isinstance(reply, dict) or type(reply.get("ok")) is not bool:
                raise ValueError("命令桥响应缺少有效的 ok 字段")
            return reply
        finally:
            sock.close()
    except (OSError, ValueError, OverflowError) as exc:
        return {"ok": False, "error": "命令桥通信失败，执行结果未确认，未自动重试: %s" % exc}


def request_gui(instance, request):
    """Send exactly once to the resolved GUI. Never fall back after a bridge call."""
    request = dict(request, target_pid=instance.get('pid'))
    baud = None
    if request['cmd'] in ('open', 'send'):
        try:
            baud = bridge_baud(request.get('baud'))
        except ValueError as exc:
            return dict(ok=False, error=str(exc))
        if ('serial_params' in request or request.get('match') == 'line') and not instance.get('serial_options'):
            return dict(ok=False, error='旧版 GUI 无法核对串口参数或整行匹配，请先更新 GUI，未发送')
        # Previously shipped GUIs ignore cancellation permits and explicit send baud.
        if (request.get('permit') or baud is not None) and instance.get('bridge_protocol') != BRIDGE_PROTOCOL:
            return dict(ok=False, error='旧版 GUI 无法核对波特率或取消任务，请先换用新版 GUI，未执行')
        if baud is not None and instance.get('connected') and instance.get('baud') is not None:
            if str(instance['baud']) != str(baud):
                return dict(ok=False, baud=instance['baud'], error=f"已连接波特率 {instance['baud']} 与请求的 {baud} 不一致，未操作")
    # Close can take up to 5 s on the GUI thread and another 5 s in the driver.
    # Send reserves 1 s for the bridge queue, 5 s for open, 3 s for write and 1 s for IPC.
    timeout = 12.0 if request['cmd'] == 'close' else 10.0
    if request['cmd'] == 'send':
        request['require_connected'] = bool(instance.get('connected'))
        if request.get('expect'):
            timeout += request.get('timeout', 3)
    reply = send_via_bridge('127.0.0.1', instance['bridge_port'], request, timeout=timeout)
    pid = instance.get('pid')
    if reply.get('ok'):
        wrong_pid = pid is not None and reply.get('pid', pid) != pid
        wrong_port = (request.get('port') and 'port' in reply and
                      not same_serial_port(request['port'], reply['port']))
        if wrong_pid or wrong_port:
            return dict(ok=False, error='命令桥返回的 PID 或端口与请求不一致，执行结果未确认，未自动重试')
        if baud is not None and str(reply.get('baud')) != str(baud):
            return dict(ok=False, error='命令桥未确认请求的波特率，执行结果未确认，未自动重试')
    if pid is not None:
        reply.setdefault('pid', pid)
    if request['cmd'] == 'send':
        return send_result(reply, request.get('expect'))
    return reply
