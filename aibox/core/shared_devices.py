"""Per-connection UI views, owned by an authenticated local CLI worker."""
from dataclasses import dataclass
from uuid import UUID, uuid4

KINDS = ('ble', 'ssh', 'gdb')


def ble_subscription_key(characteristic):
    """Match Bleak's 16/32/128-bit UUID aliases without loading a Bluetooth backend."""
    value = characteristic
    if len(value) in (4, 8):
        value = value.zfill(8) + '-0000-1000-8000-00805f9b34fb'
    try:
        return str(UUID(value))
    except ValueError:
        # In-memory clients can also use symbolic characteristic names.
        return characteristic.casefold()


class ConnectionChanged(ValueError):
    """A request refers to a released view or a previous device generation."""

    def __init__(self):
        super().__init__('原共享连接已断开或已更换，请解除绑定并重新核对目标。未重试。')


@dataclass
class View:
    pid: int
    terminal: object = None


class SharedDevice:
    """One live device generation. All view lookups run under ToolService._lock."""

    def __init__(self, kind, session):
        self.kind, self.session = kind, session
        self.id = uuid4().hex
        self.views = {}
        self.subscriptions = {}

    def status(self, view=None):
        if self.kind == 'ble':
            result = dict(connected=self.session.connected, device=self.session.device)
        else:
            current = self.session.status()
            # Never pass connection dictionaries, credentials, command history or buffers.
            fields = (('host', 'port', 'username', 'fingerprint', 'terminal_open') if self.kind == 'ssh'
                      else ('host', 'port', 'target_state', 'stop_reason', 'stop_id', 'elf', 'elf_sha256', 'elf_source_changed'))
            result = {name: current[name] for name in fields if name in current}
            result['connected'] = current['connected']
            if view and view.terminal:
                result['terminal_open'] = view.terminal.status()['terminal_open']
        return dict(result, connection_id=self.id, views=len(self.views), connecting=False)

    def attach(self, connection_id, pid):
        if self.id != connection_id or not self.status()['connected']:
            raise ConnectionChanged()
        if len(self.views) >= 64:
            raise ValueError('此连接已绑定 64 个窗口，请先解除不用的绑定')
        token = uuid4().hex
        services = self.session.services() if self.kind == 'ble' else None
        view = View(pid, self.session.new_terminal() if self.kind == 'ssh' else None)
        self.views[token] = view
        return dict(view_id=token, status=self.status(view), services=services)

    def subscribe(self, view_id, characteristic, enabled):
        """One physical notification subscription, independent CLI and GUI owners."""
        key = ble_subscription_key(characteristic)
        original, owners = self.subscriptions.get(key, (characteristic, set()))
        if enabled:
            if not self.session.connected:
                if view_id is not None:
                    raise ConnectionChanged()
                raise ValueError('BLE device is disconnected')
            if not owners:
                self.session.subscribe(original, True)
                self.subscriptions[key] = (original, owners)
            owners.add(view_id)
        elif view_id in owners:
            owners.remove(view_id)
            if not owners:
                # Remove ownership before I/O. A lost acknowledgement must never cause
                # window cleanup to repeat the same unsubscribe.
                del self.subscriptions[key]
                self.session.subscribe(original, False)
        return dict(characteristic=characteristic, subscribed=enabled)

    def release(self, view_id, view):
        if view.terminal:
            view.terminal.close()
        if self.kind == 'ble':
            errors = []
            for key, (original, owners) in list(self.subscriptions.items()):
                if view_id not in owners:
                    continue
                try:
                    self.subscribe(view_id, original, False)
                except Exception as exc:
                    # No phantom subscribers, and never replay an uncertain device command.
                    self.subscriptions.pop(key, None)
                    errors.append(str(exc))
            if errors:
                raise RuntimeError('已解除窗口绑定，部分 BLE 通知停止结果未知：' + errors[0])
