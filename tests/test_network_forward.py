"""批14 功能B：TCP/UDP 透传转发（三模式：TCP客户端 / TCP服务器 / UDP）

纯转发器逻辑（无 GUI）：串口 RX → 网络；网络 → 串口回调（防回环由调用方保证）。
三模式均以 127.0.0.1 本地回环实测收发。
"""

import socket
import time

import pytest

from aibox.core.network_forward import parse_addr, NetworkForwarder


def _free_port():
    """取一个空闲 TCP 端口避免测试间冲突"""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _recv_once(sock, timeout=2.0):
    """阻塞收一段数据（带超时）"""
    sock.settimeout(timeout)
    return sock.recv(4096)


# ---- 地址解析 ----

def test_parse_addr_basic():
    """ip:port 解析为 (str, int)"""
    assert parse_addr("192.168.1.5:9000") == ("192.168.1.5", 9000)
    assert parse_addr("0.0.0.0:8080") == ("0.0.0.0", 8080)


def test_parse_addr_invalid():
    """非法地址 → ValueError"""
    with pytest.raises(ValueError):
        parse_addr("no-port")
    with pytest.raises(ValueError):
        parse_addr("1.2.3.4:abc")


# ---- TCP 客户端模式：连远端服务器，双向透传 ----

def test_tcp_client_roundtrip():
    """tcp_client：串口数据发往远端服务器，远端数据回调 on_to_serial"""
    port = _free_port()
    srv = socket.socket()
    srv.bind(("127.0.0.1", port))
    srv.listen(1)
    got_from_serial = []
    fwd = NetworkForwarder("tcp_client", "127.0.0.1:%d" % port,
                           on_to_serial=got_from_serial.append)
    fwd.start()
    cli, _ = srv.accept()
    try:
        # 串口 → 网络
        fwd.send_to_net(b"from serial")
        assert _recv_once(cli) == b"from serial"
        # 网络 → 串口回调
        cli.sendall(b"from net")
        deadline = time.time() + 2
        while not got_from_serial and time.time() < deadline:
            time.sleep(0.02)
        assert got_from_serial == [b"from net"]
    finally:
        fwd.stop()
        cli.close()
        srv.close()


# ---- TCP 服务器模式：监听端口，多客户端广播 ----

def test_tcp_server_broadcast_multi_clients():
    """tcp_server：监听端口，串口数据广播给所有已连接客户端"""
    port = _free_port()
    got = []
    fwd = NetworkForwarder("tcp_server", "127.0.0.1:%d" % port,
                           on_to_serial=got.append)
    fwd.start()
    c1 = socket.create_connection(("127.0.0.1", port), timeout=2)
    # 等服务器 accept 完成（轮询端口可连即算就绪，此处靠 recv 重试）
    c2 = socket.create_connection(("127.0.0.1", port), timeout=2)
    time.sleep(0.3)  # 等两个连接都被 accept
    try:
        fwd.send_to_net(b"broadcast")
        assert _recv_once(c1) == b"broadcast"
        assert _recv_once(c2) == b"broadcast"
    finally:
        fwd.stop()
        c1.close()
        c2.close()


def test_tcp_server_client_to_serial():
    """tcp_server：任一客户端发来的数据回调 on_to_serial"""
    port = _free_port()
    got = []
    fwd = NetworkForwarder("tcp_server", "127.0.0.1:%d" % port,
                           on_to_serial=got.append)
    fwd.start()
    c = socket.create_connection(("127.0.0.1", port), timeout=2)
    time.sleep(0.3)
    try:
        c.sendall(b"cmd from client")
        deadline = time.time() + 2
        while not got and time.time() < deadline:
            time.sleep(0.02)
        assert b"cmd from client" in got
    finally:
        fwd.stop()
        c.close()


# ---- UDP 模式：无连接，指定对端收发 ----

def test_udp_roundtrip():
    """udp：串口数据发往对端，对端回包回调 on_to_serial"""
    port = _free_port()
    peer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    peer.bind(("127.0.0.1", 0))
    pport = peer.getsockname()[1]
    got = []
    fwd = NetworkForwarder("udp", "127.0.0.1:%d" % pport,
                           on_to_serial=got.append)
    fwd.start()
    try:
        fwd.send_to_net(b"udp hello")
        data, _ = peer.recvfrom(4096)
        assert data == b"udp hello"
        peer.sendto(b"udp reply", ("127.0.0.1", fwd.local_port))
        deadline = time.time() + 2
        while not got and time.time() < deadline:
            time.sleep(0.02)
        assert b"udp reply" in got
    finally:
        fwd.stop()
        peer.close()


# ---- 生命周期 ----

def test_stop_closes_and_stop_twice_ok():
    """stop 后资源关闭，重复 stop 不抛异常"""
    port = _free_port()
    fwd = NetworkForwarder("tcp_server", "127.0.0.1:%d" % port)
    fwd.start()
    fwd.stop()
    fwd.stop()  # 幂等


def test_send_before_start_raises():
    """未 start 就 send_to_net → 明确报错"""
    fwd = NetworkForwarder("tcp_client", "127.0.0.1:1")
    with pytest.raises(RuntimeError):
        fwd.send_to_net(b"x")


def test_invalid_mode_raises():
    """非法模式 → ValueError"""
    with pytest.raises(ValueError):
        NetworkForwarder("http", "127.0.0.1:80")


def test_status_reports_running():
    """status() 反馈运行状态与已连接客户端数（tcp_server 场景）"""
    port = _free_port()
    fwd = NetworkForwarder("tcp_server", "127.0.0.1:%d" % port)
    assert fwd.status()["running"] is False
    fwd.start()
    time.sleep(0.2)
    c = socket.create_connection(("127.0.0.1", port), timeout=2)
    time.sleep(0.3)
    st = fwd.status()
    assert st["running"] is True
    assert st["clients"] >= 1
    fwd.stop()
    c.close()
