"""Linux board operations shared by GUI, CLI and declarative tasks."""
import json
import time
from pathlib import Path

from aibox.core.process_tools import cancelled
from aibox.core.ssh_session import (SSHSession, CONNECTION_KEYS, OPERATION_KEYS, number,
                                    probe_host, validate_connection, validate_operation)

BATCH_OPERATIONS = set(OPERATION_KEYS) - {'status'} - {k for k in OPERATION_KEYS if k.startswith('terminal_')}


class LinuxFailure(ValueError):
    def __init__(self, result):
        self.result = result
        super().__init__('Linux 任务失败，后续操作未执行；检查 results 中的退出码和输出')


def validate_batch(parameters, allow_bindings=False):
    if not isinstance(parameters, dict) or set(parameters) - {'connection', 'operations'}:
        raise ValueError('Linux 批处理需要 connection 和 operations')
    connection = parameters.get('connection', {})
    if allow_bindings and isinstance(connection, dict):
        connection = dict(connection)
        for key, value in list(connection.items()):
            if isinstance(value, str) and value.startswith('@device.'):
                connection[key] = 22 if key == 'port' else 10 if key == 'timeout' else '' if key == 'host_fingerprint' else 'device'
    validate_connection(connection)
    operations = parameters.get('operations')
    if not isinstance(operations, list) or not 1 <= len(operations) <= 32:
        raise ValueError('Linux 批处理需要 1–32 个操作')
    for item in operations:
        if not isinstance(item, dict) or set(item) - {'operation', 'parameters'} or item.get('operation') not in BATCH_OPERATIONS:
            raise ValueError('未知 Linux 批处理操作；交互终端使用持久 SSH 会话')
        validate_operation(item['operation'], item.get('parameters'))
    return parameters


def execute(operation, connection, parameters=None, base_dir=None, cancel=None, register=None, logger=None):
    if operation == 'probe':
        if parameters:
            raise ValueError('probe 不接受额外参数')
        return probe_host(connection, cancel, register)
    operations = parameters.get('operations') if operation == 'batch' and isinstance(parameters, dict) else None
    if operation == 'batch':
        if not isinstance(parameters, dict) or set(parameters) - {'operations'}:
            raise ValueError('Linux batch 参数只允许 operations')
        validate_batch(dict(connection=connection, operations=operations))
    else:
        if operation not in BATCH_OPERATIONS:
            raise ValueError('未知 Linux 单次操作')
        validate_operation(operation, parameters)
        operations = [dict(operation=operation, parameters=parameters or {})]
    session = SSHSession(connection, base_dir=base_dir, cancel=cancel, register=register)
    results = []
    size = 0
    try:
        for item in operations:
            cancelled(cancel)
            name = item['operation']
            if logger:
                logger('Linux ' + name + ' → ' + connection['host'])
            try:
                value = session.operation(name, item.get('parameters'), cancel)
            except Exception as exc:
                value = dict(status='failed', error=str(exc))
            size += len(json.dumps(value, ensure_ascii=False))
            if size > 2 * 1024 ** 2:
                value = dict(status='failed', error='Linux 批处理结果超过 2 MiB，后续操作未执行')
            results.append(dict(operation=name, result=value))
            if value.get('status') == 'failed':
                result = dict(status='failed', connection=session.status(), results=results)
                raise LinuxFailure(result)
        return dict(status='passed', connection=session.status(), results=results) if operation == 'batch' else results[0]['result']
    finally:
        session.close()


def diagnostics(session, parameters, cancel=None):
    sample = parameters.get('sample_seconds', .2)
    deadline = time.monotonic() + parameters.get('timeout', 15)
    files = ('/etc/os-release', '/proc/version', '/proc/uptime', '/proc/loadavg', '/proc/meminfo', '/proc/net/dev')
    raw, errors = {}, {}
    with session.channel(cancel, max(.1, deadline - time.monotonic()), sftp=True) as sftp:
        def read(path):
            try:
                cancelled(cancel)
                with sftp.open(path, 'rb') as stream:
                    data = stream.read(65537)
                if len(data) > 65536:
                    raise ValueError('诊断文件超过 64 KiB')
                return data.decode('utf-8', errors='replace')
            except OSError as exc:
                errors[path] = str(exc)
                return ''
        first = read('/proc/stat')
        end = time.monotonic() + sample
        while time.monotonic() < end:
            cancelled(cancel)
            time.sleep(min(.025, max(0, end - time.monotonic())))
        second = read('/proc/stat')
        for path in files:
            raw[path] = read(path)
    result = dict(host=session.connection['host'], sample_seconds=sample, errors=errors,
                  system=dict(os_release=raw['/etc/os-release'], kernel=raw['/proc/version'].strip()),
                  uptime=raw['/proc/uptime'].strip(), load_average=raw['/proc/loadavg'].strip())
    try:
        before = [int(v) for v in first.splitlines()[0].split()[1:9]]
        after = [int(v) for v in second.splitlines()[0].split()[1:9]]
        total = sum(after) - sum(before)
        idle = after[3] + after[4] - before[3] - before[4]
        result['cpu_percent'] = round(100 * (total - idle) / total, 2) if total > 0 else None
    except (ValueError, IndexError):
        result['cpu_percent'] = None
    memory = {}
    for line in raw['/proc/meminfo'].splitlines():
        key, _, value = line.partition(':')
        if key in ('MemTotal', 'MemFree', 'MemAvailable', 'Buffers', 'Cached', 'SwapTotal', 'SwapFree'):
            try:
                memory[key] = int(value.split()[0]) * 1024
            except (ValueError, IndexError):
                pass
    result['memory_bytes'] = memory
    interfaces = []
    for line in raw['/proc/net/dev'].splitlines():
        name, sep, values = line.partition(':')
        if not sep:
            continue
        try:
            v = [int(x) for x in values.split()]
            interfaces.append(dict(name=name.strip(), rx_bytes=v[0], rx_packets=v[1], tx_bytes=v[8], tx_packets=v[9]))
        except (ValueError, IndexError):
            continue
    result['interfaces'] = interfaces[:128]
    cancelled(cancel)
    result['disk_usage'] = session.execute('df -Pk', timeout=max(.1, deadline - time.monotonic()), max_bytes=65536, cancel=cancel)
    return result


def validate_settings(value):
    keys = {'connection', 'command', 'local_file', 'remote_file', 'remote_dir', 'local_dir', 'log_path',
            'overwrite', 'executable', 'terminal_encoding', 'terminal_font_size'}
    if not isinstance(value, dict) or set(value) - keys:
        raise ValueError('linux 配置包含未知字段')
    validate_connection(value.get('connection', {}), draft=True)
    if value.get('terminal_encoding', 'utf-8') not in ('utf-8','gb18030','latin-1'):
        raise ValueError('未知 Linux 终端编码')
    for key, item in value.items():
        if key == 'connection':
            continue
        if key in ('overwrite', 'executable'):
            if type(item) is not bool:
                raise ValueError('linux.' + key + ' 须为布尔值')
        elif key == 'terminal_font_size':
            number(item, key, 8, 28, True)
        elif not isinstance(item, str) or len(item) > 16384:
            raise ValueError('linux.' + key + ' 须为文本')


GUIDE = dict(
    connection=dict(host='192.168.1.100', port=22, username='root', host_fingerprint='SHA256:<verified fingerprint>',
                    key_filename='keys/board_ed25519', timeout=10),
    operations=sorted(OPERATION_KEYS), batch_operations=sorted(BATCH_OPERATIONS),
    flow=['ssh_probe: read untrusted fingerprint; verify independently', 'ssh_connect: known_hosts or verified pin required',
          'ssh_operation: exec/SFTP/diagnostics or terminal_open → terminal_read/send/resize', 'ssh_disconnect'],
    notes=['No automatic host-key acceptance, reconnect, command replay, sudo or service restart.',
           'password_env/passphrase_env select credentials from the service process; GUI may use an unsaved in-memory password.',
           'Remote paths are absolute POSIX paths. Local paths resolve against the project/server/task directory.',
           'Upload stages and SHA256-verifies by default. overwrite requires atomic posix-rename support; no remove-first fallback.',
           'Download publishes a new local file only. Interrupted transfers may leave a remote .aibox-*.part file.',
           'SSH channel closure on timeout/cancel does not prove the remote process was killed; inspect target before another action.',
           'Terminal input is not separately logged. Read buffers are bounded; overflow pauses/closes terminal with an explicit error.',
           'BusyBox/read-only diagnostics may lack /proc files, df, journalctl or dmesg permission; inspect per-field errors.',
           'GUI windows can explicitly bind a CLI SSH connection via connections and connection_attach. Each view has its own terminal. Detaching a view keeps the transport alive. ssh_disconnect closes all channels for all views. Deployment tasks use their own connection. No model API, forwarding/tunneling, SSH agent forwarding or jump-host support.'])
