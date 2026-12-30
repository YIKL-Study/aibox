"""Local interface/routes and explicit bounded DNS/TCP probes; no port scanning."""
import errno
import ipaddress
import json
import sys
import tempfile
import os
import selectors
import socket
import time
from pathlib import Path
from aibox.core.process_tools import cancelled, executable, run_process


def _lookup(host, port):
    entries = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    unique, seen = [], set()
    for family, kind, protocol, _, address in entries:
        key = (family, address)
        if family in (socket.AF_INET, socket.AF_INET6) and key not in seen:
            seen.add(key)
            unique.append(dict(family=int(family), type=kind, protocol=protocol, address=address))
        if len(unique) >= 64:
            break
    return unique


def dns_worker(request_path):
    with Path(request_path).open('rb') as stream:
        raw = stream.read(4097)
    if len(raw) > 4096:
        raise ValueError('DNS worker request too large')
    request = json.loads(raw)
    try:
        result = dict(ok=True, addresses=_lookup(request['host'], request['port']))
    except Exception as exc:
        result = dict(ok=False, error=str(exc))
    Path(request['response']).write_text(json.dumps(result, ensure_ascii=True), encoding='utf-8')
    return 0


def resolve(host, port=0, timeout=5, cancel=None, register=None):
    if not isinstance(host, str) or not host or len(host) > 253 or any(c.isspace() or c in '/\\' for c in host):
        raise ValueError('host 须为不含 URL/空白的主机名/IP')
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError('端口须为 0–65535')
    if type(timeout) not in (int, float) or not .1 <= timeout <= 30:
        raise ValueError('DNS 超时须为 0.1–30 秒')
    cancelled(cancel)
    # Numeric IPs need no native resolver or subprocess.
    try:
        ip = ipaddress.ip_address(host)
        family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
        address = (str(ip), port, 0, 0) if ip.version == 6 else (str(ip), port)
        return [dict(family=int(family), type=int(socket.SOCK_STREAM), protocol=int(socket.IPPROTO_TCP), address=address)]
    except ValueError:
        pass
    # Explicit stdio is essential when running in a detached session.
    # No inherited multiprocessing main module, console or anonymous IPC handles.
    with tempfile.TemporaryDirectory(prefix='aibox-dns-') as directory:
        request = Path(directory) / 'request.json'
        response = Path(directory) / 'response.json'
        request.write_text(json.dumps(dict(host=host, port=port, response=str(response))), encoding='utf-8')
        argv = [sys.executable, '--aibox-dns-worker', str(request)] if getattr(sys, 'frozen', False) else [sys.executable, '-m', 'aibox.core.network_diagnostics', str(request)]
        result = run_process(argv, timeout=timeout, cancel=cancel, register=register, max_output=16384, tail_bytes=16384)
        if result['status'] == 'cancelled':
            raise ValueError('DNS 解析已取消，已终止解析子进程')
        if result['status'] == 'timeout':
            raise TimeoutError('DNS 解析超时，已终止解析子进程')
        if result['status'] != 'passed' or not response.is_file():
            raise ValueError('DNS 解析子进程异常退出：' + result['output'])
        with response.open('rb') as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError('DNS 解析结果超过限制')
        value = json.loads(raw)
        if not value['ok']:
            raise ValueError('DNS 解析失败：' + value['error'])
        return value['addresses']


def inspect_network(cancel=None, register=None):
    import psutil
    stats = psutil.net_if_stats()
    interfaces = []
    for name, addresses in list(psutil.net_if_addrs().items())[:64]:
        cancelled(cancel)
        state = stats.get(name)
        interfaces.append(dict(name=name, up=state.isup if state else None, mtu=state.mtu if state else None,
                               addresses=[dict(family=str(v.family), address=v.address, netmask=v.netmask,
                                               broadcast=v.broadcast) for v in addresses[:32]]))
    result = dict(hostname=socket.gethostname(), interfaces=interfaces)
    if os.name == 'nt':
        routes = run_process([executable('route.exe'), 'print', '-4'], timeout=5, cancel=cancel, register=register)
        result['routes'] = dict(status=routes['status'], format='windows-route-print', text=routes['output'])
    else:
        source = Path('/proc/net/route')
        routes = []
        if source.exists():
            with source.open() as stream:
                for index, line in enumerate(stream):
                    if not index:
                        continue
                    if index > 256:
                        break
                    columns = line.split()
                    if len(columns) >= 8:
                        decode = lambda text: str(ipaddress.IPv4Address(bytes.fromhex(text)[::-1]))
                        routes.append(dict(interface=columns[0], destination=decode(columns[1]),
                                           gateway=decode(columns[2]), netmask=decode(columns[7]), metric=int(columns[6])))
        result['routes'] = dict(format='linux-ipv4-routes', entries=routes)
    return result


def diagnose_network(operation='inspect', parameters=None, cancel=None, register=None):
    p = dict(parameters or {})
    if operation == 'inspect':
        if p:
            raise ValueError('本机接口查看无需参数')
        return inspect_network(cancel, register)
    if operation not in ('dns', 'tcp') or set(p) - {'host', 'port', 'timeout'}:
        raise ValueError('未知网络诊断操作/参数')
    timeout = p.get('timeout', 5)
    port = p.get('port', 0)
    if operation == 'tcp' and (type(port) is not int or not 1 <= port <= 65535):
        raise ValueError('TCP 端口须为 1–65535')
    started = time.monotonic()
    addresses = resolve(p.get('host', ''), port, timeout, cancel, register)
    result = dict(host=p['host'], port=port, addresses=addresses, elapsed_ms=(time.monotonic() - started) * 1000)
    if operation == 'dns':
        return result
    attempts = []
    deadline = started + timeout
    for entry in addresses[:8]:
        cancelled(cancel)
        if time.monotonic() >= deadline:
            break
        with socket.socket(entry['family'], entry['type'], entry['protocol']) as sock:
            sock.setblocking(False)
            address = tuple(entry['address'])
            status = sock.connect_ex(address)
            pending = {errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EALREADY, 10035, 10036}
            if status in pending:
                with selectors.DefaultSelector() as selector:
                    selector.register(sock, selectors.EVENT_WRITE)
                    while time.monotonic() < deadline:
                        cancelled(cancel)
                        if selector.select(min(.05, max(0, deadline - time.monotonic()))):
                            status = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                            break
                    else:
                        status = errno.ETIMEDOUT
            attempts.append(dict(address=address, connected=status == 0, error_code=status,
                                 error=None if status == 0 else os.strerror(status) if status < 10000 else f'Winsock {status}'))
            if status == 0:
                break
    result.update(connected=any(v['connected'] for v in attempts), attempts=attempts,
                  elapsed_ms=(time.monotonic() - started) * 1000, application_bytes_sent=0)
    return result


if __name__ == '__main__':
    raise SystemExit(dns_worker(sys.argv[1]))
