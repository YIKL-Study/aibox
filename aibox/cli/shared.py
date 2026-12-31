"""Window-local proxies for existing, authenticated CLI connections. No local fallback."""
import os
import threading

from aibox.cli.session import request
from aibox.core.shared_devices import KINDS

OPERATIONS = {
    'ble': {'ble_services', 'ble_read', 'ble_write', 'ble_subscribe', 'ble_events'},
    'ssh': {'ssh_operation'},
    'gdb': {'gdb_operation'},
}


def inspect_connections(session_id):
    result = request(session_id, dict(operation='connections', params={}), timeout=5)
    if not result.get('ok'):
        raise ValueError('无法查看连接。请确认该会话由 aibox 4.0 或更新版本启动。')
    states = result['data']
    if not isinstance(states, dict) or not all(isinstance(states.get(k), dict) for k in KINDS):
        raise ValueError('会话连接信息不完整，未绑定设备')
    return states


class SharedConnection:
    """A view never follows a different session or a reconnected target."""

    def __init__(self, info, kind, token, state, services, send):
        self.session_id = info['session_id']
        self.base_dir = info['base_dir']
        self.kind = kind
        self.connection_id = state['connection_id']
        self.services = services
        self._token = token
        self._send = send
        self._state = state.copy()
        self._lock = threading.Lock()
        self._closed = False
        self._revision = 0

    @classmethod
    def attach(cls, info, kind, connection_id, *, send=None):
        if kind not in KINDS or not connection_id:
            raise ValueError('请选择具体的已连接设备')
        send = send or request
        params = dict(kind=kind, connection_id=connection_id, client_pid=os.getpid())
        result = send(info['session_id'], dict(operation='connection_attach', params=params), timeout=10)
        if not result['ok']:
            raise ValueError(result['error']['message'])
        data = result['data']
        token = data.get('view_id')
        if not isinstance(token, str) or not token:
            raise ValueError('会话未返回有效的窗口标识')
        state = data['status']
        link = cls(info, kind, token, state, data.get('services'), send)
        if state.get('connection_id') != connection_id or not state.get('connected'):
            link.close()
            raise ValueError('共享目标已变化，请重新核对设备')
        return link

    def status(self):
        # Safe from Qt: never contacts the worker.
        with self._lock:
            return self._state.copy()

    def _lost(self, reason):
        with self._lock:
            self._state.update(connected=False, terminal_open=False, lost_reason=reason)

    def _exchange(self, name, params, timeout):
        with self._lock:
            if self._closed or not self._state['connected']:
                raise RuntimeError(self._state.get('lost_reason') or '共享连接已解除')
        try:
            result = self._send(self.session_id, dict(operation=name, params=dict(params, view_id=self._token)),
                                timeout=timeout)
            if result['ok']:
                return result['data']
            error = result['error']
            code, message = error['code'], error['message']
        except Exception as exc:
            reason = 'CLI 会话失联，操作结果未知，未重试'
            self._lost(reason)
            raise RuntimeError(reason) from exc
        if code == 'CONNECTION_CHANGED':
            self._lost(message)
        raise RuntimeError(message)

    def refresh(self):
        with self._lock:
            revision = self._revision
        try:
            response = self._exchange('connections', {}, 5)
        except RuntimeError as exc:
            self._lost(str(exc))
            raise
        current = response.get(self.kind) if isinstance(response, dict) else None
        if not isinstance(current, dict) or type(current.get('connected')) is not bool:
            reason = '会话连接信息不完整，请解除绑定后重新核对'
            self._lost(reason)
            raise RuntimeError(reason)
        if not current.get('connected') or current.get('connection_id') != self.connection_id:
            self._lost('原设备已断开或更换，请解除绑定后重新核对')
        else:
            with self._lock:
                # A slow poll must not roll back a newer PTY result or revive a lost device.
                if self._state['connected'] and not self._closed and revision == self._revision:
                    self._state.update(current)
        return self.status()

    def call(self, name, **params):
        if name not in OPERATIONS[self.kind] or 'view_id' in params:
            raise ValueError('此窗口不可调用该操作或覆盖绑定')
        timeout = 90
        if name == 'ssh_operation':
            timeout = max(timeout, (params.get('parameters') or {}).get('timeout', 60) + 20)
        result = self._exchange(name, params, timeout)
        if isinstance(result, dict):
            state = result
            if name == 'gdb_operation' and isinstance(result.get('status'), dict):
                state = result['status']
            if state.get('connected') is False:
                self._lost('设备连接已断开，未重试')
            elif 'terminal_open' in state or 'target_state' in state:
                with self._lock:
                    if self._state['connected'] and not self._closed:
                        self._revision += 1
                        for key in ('terminal_open', 'target_state', 'elf_source_changed', 'stop_reason', 'stop_id'):
                            if key in state:
                                self._state[key] = state[key]
        return result

    def disconnect(self):
        """Only after an explicit user action. Server checks this exact view atomically."""
        result = self._exchange(self.kind + '_disconnect', {}, 90)
        if not isinstance(result, dict) or result.get('connected') is not False:
            reason = '未能确认设备已断开，请核对设备状态。未重试。'
            self._lost(reason)
            raise RuntimeError(reason)
        self._lost('已明确断开共享设备')
        return result

    def close(self):
        """Drop just the local view. May also release a view after a lost operation."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._state.update(connected=False, terminal_open=False)
        result = self._send(self.session_id, dict(operation='connection_detach', params=dict(view_id=self._token)),
                            timeout=10)
        if not result['ok']:
            raise RuntimeError(result['error']['message'])
