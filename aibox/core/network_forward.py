"""网络透传转发器（批14 功能B）：串口 ↔ 网络双向透传。

三模式（对齐 sscom 的 TCP 客户端/服务器/UDP 形态）：
- tcp_client：主动连接远端服务器（addr 为对端 ip:port）
- tcp_server：本机监听端口（addr 为绑定 ip:port），支持多客户端，串口数据广播
- udp：无连接，数据报发往 addr 指定对端，同时绑定本机端口收对端回包

线程模型：accept/recv 均在后台线程，网络来数据经 on_to_serial 回调上抛
（UI 集成时由调用方切回主线程；防回环由调用方保证——回调数据不再回发网络）。
"""

import socket
import uuid
import threading


def parse_addr(text):
    """解析 "ip:port" 字符串为 (ip: str, port: int)，非法抛 ValueError"""
    try:
        ip, port = text.rsplit(":", 1)
        return ip.strip(), int(port)
    except (ValueError, AttributeError):
        raise ValueError("地址格式应为 ip:port，如 192.168.1.5:9000")


class NetworkForwarder:
    """串口-网络透传转发器（三模式）。

    用法：
        fwd = NetworkForwarder("tcp_server", "0.0.0.0:9000", on_to_serial=cb)
        fwd.start()
        fwd.send_to_net(b"...")   # 串口 RX 数据
        fwd.stop()
    """

    def __init__(self, mode, addr, on_to_serial=None, on_event=None):
        """mode: tcp_client/tcp_server/udp；addr: "ip:port"；on_to_serial: 网络来数据回调"""
        if mode not in ("tcp_client", "tcp_server", "udp"):
            raise ValueError("未知转发模式: %s" % mode)
        self.mode = mode
        self.ip, self.port = parse_addr(addr)
        self._on_to_serial = on_to_serial
        self._on_event = on_event
        self._channels = {}
        self._session = uuid.uuid4().hex
        self._sock = None            # 主 socket（连接/监听/UDP）
        self._clients = []           # tcp_server 已连接客户端列表
        self._clients_lock = threading.Lock()
        self._running = False
        self._threads = []
        self._local_port = None      # udp 模式本机绑定端口

    # ---- 生命周期 ----

    def start(self):
        """启动转发（建连/监听/绑定 + 后台收发线程）"""
        if self._running:
            return
        self._session = uuid.uuid4().hex
        self._channels = {}
        self._running = True  # 先置位再 spawn，避免后台线程首轮检查即退出
        if self.mode == "tcp_client":
            sock = socket.create_connection((self.ip, self.port), timeout=5)
            sock.settimeout(None)
            self._sock = sock
            self._channels[sock] = self._session+"/"+uuid.uuid4().hex
            self._spawn(self._recv_loop, sock)
        elif self.mode == "tcp_server":
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, True)
            sock.bind((self.ip, self.port))
            sock.listen(5)
            self._sock = sock
            self._spawn(self._accept_loop, sock)
        else:  # udp
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.bind(("0.0.0.0", 0))  # 本机随机端口收包
            self._local_port = sock.getsockname()[1]
            self._sock = sock
            self._spawn(self._udp_recv_loop, sock)

    def stop(self):
        """停止转发并关闭全部 socket（幂等，可重复调用）"""
        self._running = False
        with self._clients_lock:
            for c in self._clients:
                try:
                    c.close()
                except OSError:
                    pass
            self._clients = []
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        self._threads = []

    def status(self):
        """运行状态快照：running / clients（tcp_server 已连接数）"""
        with self._clients_lock:
            return {"running": self._running, "clients": len(self._clients)}

    @property
    def tcp_peer_closed(self):
        """The receive loop closes a TCP client socket on EOF, even before stop()."""
        sock = self._sock
        return self.mode == 'tcp_client' and sock is not None and sock.fileno() < 0

    @property
    def local_port(self):
        """udp 模式本机绑定端口（start 后有效）"""
        return self._local_port

    # ---- 数据面 ----

    def _event(self,direction,data,channel,boundary=False):
        if self._on_event is not None:
            try:self._on_event(direction,data,channel,boundary)
            except Exception:pass  # Optional observers cannot change transport results.

    def send_to_net(self, data):
        """串口 RX 数据 → 网络（tcp 广播给所有客户端 / udp 发往对端）"""
        if not self._running:
            raise RuntimeError("转发器未启动")
        if self.mode == "udp":
            self._sock.sendto(data, (self.ip, self.port))
            self._event("TX",data,f"{self._session}/{self.ip}:{self.port}",True)
            return
        if self.mode == "tcp_client":  # 客户端模式：单连接直发
            channel=self._channels.get(self._sock,self._session+"/"+uuid.uuid4().hex)
            self._sock.sendall(data)
            self._event("TX",data,channel)
            return
        with self._clients_lock:
            targets = list(self._clients)
        dead = []
        for c in targets:
            try:
                channel=self._channels.get(c,self._session+"/"+uuid.uuid4().hex)
                c.sendall(data)
                self._event("TX",data,channel)
            except OSError:
                dead.append(c)
        if dead:  # 广播失败的连接下次轮询由 recv 侧清理
            with self._clients_lock:
                for c in dead:
                    if c in self._clients:
                        self._clients.remove(c)

    # ---- 后台线程 ----

    def _spawn(self, fn, *args):
        t = threading.Thread(target=fn, args=args, daemon=True)
        t.start()
        self._threads.append(t)

    def _accept_loop(self, sock):
        """tcp_server：循环 accept 新客户端并各自起 recv 线程"""
        while self._running:
            try:
                cli, _ = sock.accept()
            except OSError:
                break
            with self._clients_lock:
                self._channels[cli]=self._session+"/"+uuid.uuid4().hex
                self._clients.append(cli)
            self._spawn(self._recv_loop, cli)

    def _recv_loop(self, sock):
        """tcp 收包线程：网络 → on_to_serial 回调；断开则清理"""
        channel=self._channels.get(sock,self._session+"/"+uuid.uuid4().hex)
        while self._running:
            try:
                data = sock.recv(4096)
            except OSError:
                break
            if not data:
                break
            self._event("RX",data,channel)
            if self._on_to_serial:
                self._on_to_serial(data)
        with self._clients_lock:
            if sock in self._clients:
                self._clients.remove(sock)
        self._channels.pop(sock,None)
        try:
            sock.close()
        except OSError:
            pass

    def _udp_recv_loop(self, sock):
        """udp 收包线程：对端回包 → on_to_serial 回调"""
        while self._running:
            try:
                data, peer = sock.recvfrom(65536)
            except OSError:
                break
            self._event("RX",data,f"{self._session}/{peer[0]}:{peer[1]}",True)
            if data and self._on_to_serial:
                self._on_to_serial(data)
