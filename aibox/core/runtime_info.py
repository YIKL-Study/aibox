"""运行时发现信息（批20/批21）：GUI 启动时向固定发现点写入自身状态，供 AI 自动定位。

- 发现点固定 %APPDATA%\\aibox\\ 目录，每个实例一个分片文件 runtime_<pid>.json
  （多实例安全：两个 exe / exe+源码同时开互不覆盖，各自 log_dir 可分别读取）
- 内容：安装目录、日志目录绝对路径、连接状态、版本、pid
- GUI 退出时只删除自己 pid 的分片；list_runtime 聚合时顺带清理死进程残留文件
- 目录下无任何存活实例 = 工具当前未运行
"""
import ctypes
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path

from aibox import __version__

BRIDGE_PROTOCOL = 2

if os.name == 'nt':
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    _kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    _kernel32.WaitForSingleObject.restype = wintypes.DWORD
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel32.CloseHandle.restype = wintypes.BOOL


def _runtime_dir():
    """发现点目录：C:\\Users\\<user>\\AppData\\Roaming\\aibox（动态计算，测试可替换 APPDATA）"""
    return Path(os.environ.get("APPDATA", str(Path.home()))) / "aibox"


def _runtime_path(pid=None):
    """分片文件路径：runtime_<pid>.json；pid 缺省取当前进程"""
    pid = os.getpid() if pid is None else pid
    return _runtime_dir() / f"runtime_{pid}.json"


def _pid_alive(pid):
    """判断进程是否存活（用于过滤异常退出残留的分片文件）。

    - Windows 查询进程退出信号。无法访问时保守视为存活，避免误清理其他窗口。
    - 其他平台：os.kill(pid, 0) 探测（信号 0 不产生实际效果）
    """
    if type(pid) is not int or not 0 < pid < 2 ** 31:
        return False
    if os.name == "nt":
        SYNCHRONIZE = 0x00100000
        ERROR_ACCESS_DENIED = 5
        WAIT_OBJECT_0 = 0
        handle = _kernel32.OpenProcess(SYNCHRONIZE, False, pid)
        if not handle:
            return ctypes.get_last_error() == ERROR_ACCESS_DENIED
        try:
            # A launcher can retain an open handle to a process that already exited.
            return _kernel32.WaitForSingleObject(handle, 0) != WAIT_OBJECT_0
        finally:
            _kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def write_runtime(log_dir, install_dir=None, port=None, baud=None, connected=False,
                  bridge_port=None):
    """写入/更新当前实例的运行时发现信息（GUI 启动与串口状态变化时调用）。

    - log_dir: 日志目录绝对路径（AI 拿它直接喂 --log-dir）
    - install_dir: 工具安装目录（源码项目根或 exe 所在目录，绝对路径）
    - port/baud/connected: 当前串口连接状态（未连接时 connected=False）
    - pid: 写入方进程号（决定分片文件名，多实例互不干扰）
    """
    data = {
        "pid": os.getpid(),
        "version": __version__,
        "bridge_protocol": BRIDGE_PROTOCOL,
        "serial_options": True,
        "install_dir": str(Path(install_dir).resolve()) if install_dir else None,
        "log_dir": str(Path(log_dir).resolve()),
        "port": port,
        "baud": baud,
        "connected": connected,
        "bridge_port": bridge_port,  # 批22：AI 命令桥端口（None=未启用）
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    path = _runtime_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Readers must never mistake a partially written record for a dead GUI.
    _replace_runtime_data(path, data)
    return path


def update_runtime_connection(port, baud, connected, closing=False, *, serial_lanes=None,
                              close_failed=False, serial_boot=False, serial_reconnect=None):
    """只更新本实例分片中的连接状态字段；文件不存在则跳过（多实例安全：不动别人）"""
    path = _runtime_path()
    if not path.exists():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return
        data["port"], data["baud"], data["connected"] = port, baud, connected
        data["closing"] = closing
        data["close_failed"] = close_failed
        data["serial_boot"] = serial_boot
        if serial_lanes is not None:
            data["serial_lanes"] = serial_lanes
        if serial_reconnect is not None:
            data["serial_reconnect"] = serial_reconnect
        data["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        _replace_runtime_data(path, data)
    except (json.JSONDecodeError, OSError):
        pass  # 损坏/占用不致命，下次全量写入会覆盖


def update_runtime_bridge(bridge_port):
    """只更新本实例分片中的桥端口字段（批22：桥启动/停止时调用）；文件不存在则跳过"""
    path = _runtime_path()
    if not path.exists():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        data["bridge_port"] = bridge_port
        data["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        _replace_runtime_data(path, data)
    except (json.JSONDecodeError, OSError):
        pass


def _replace_runtime_data(path, data):
    descriptor, temporary = tempfile.mkstemp(prefix='.runtime-', dir=str(path.parent))
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def update_runtime_workspace(log_dir, project_path=None, project_name=None, device_id=None, device_name=None):
    """只更新当前实例的工作区与日志位置，保留桥端口及安装信息。"""
    path = _runtime_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        data.update(log_dir=str(Path(log_dir).resolve()),
                    project_path=str(Path(project_path).resolve()) if project_path else None,
                    project_name=project_name,device_id=device_id,device_name=device_name,
                    updated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        _replace_runtime_data(path, data)
    except (OSError, json.JSONDecodeError):
        pass


def update_runtime_modbus(state):
    path = _runtime_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get('modbus') == state:
            return
        data['modbus'] = state
        _replace_runtime_data(path, data)
    except (OSError, json.JSONDecodeError):
        pass


def _serial_key(value):
    value = str(value or '').strip()
    if not value:
        return ''
    return value.removeprefix('\\\\.\\').casefold() if os.name == 'nt' else os.path.realpath(value)


def same_serial_port(left, right):
    """Match Windows COM aliases and POSIX symlinks without folding POSIX case."""
    key = _serial_key(left)
    return bool(key) and key == _serial_key(right)


SERIAL_OWNER_NAMES = {
    'main': '数据收发', 'boot': '串口 Boot 烧录', 'dual_a': '双串口 A', 'dual_b': '双串口 B',
    'modbus': 'Modbus RTU', 'esp': 'ESP 烧录', 'automation': '自动化任务', 'production': '逐台测试',
}
SERIAL_STATE_NAMES = {
    'opening': '正在打开', 'connected': '已连接', 'closing': '正在释放', 'close_failed': '释放失败',
    'running': '执行中', 'reserved': '已预留', 'waiting': '等待重连', 'reconnecting': '正在重连',
}


def serial_owners(instance):
    """Normalize a single live GUI snapshot. Observers never claim a second handle."""
    rows = []

    def add(owner, port, state, baud=None):
        if isinstance(port, str) and port.strip():
            rows.append(dict(pid=instance.get('pid'), owner=owner, port=port.strip(),
                             state=state, baud=baud, observers=[]))

    if instance.get('closing'):
        state = 'close_failed' if instance.get('close_failed') else 'closing'
        add('main', instance.get('port'), state, instance.get('baud'))
    elif instance.get('connected'):
        boot = instance.get('serial_boot')
        add('boot' if boot else 'main', instance.get('port'),
            'running' if boot else 'connected', instance.get('baud'))
    else:
        recovery = instance.get('serial_reconnect')
        if isinstance(recovery, dict) and recovery.get('active'):
            state = recovery.get('state')
            status = ('closing' if state == 'cancelling' else 'close_failed' if state == 'close_failed'
                      else 'reconnecting' if state == 'reconnecting' else 'waiting')
            add('main', recovery.get('port'), status, recovery.get('baud'))
            candidate = recovery.get('candidate')
            if candidate and not same_serial_port(candidate, recovery.get('port')):
                add('main', candidate, status, recovery.get('baud'))

    lanes = instance.get('serial_lanes')
    for lane in lanes if isinstance(lanes, list) else ():
        if not isinstance(lane, dict) or lane.get('owner') not in ('dual_a', 'dual_b'):
            continue
        if lane.get('shared'):
            for row in rows:
                if row['owner'] in ('main', 'boot') and same_serial_port(row['port'], lane.get('port')):
                    row['observers'].append(lane['owner'])
        else:
            state = lane.get('state')
            add(lane['owner'], lane.get('port'), state if state in (
                'connected', 'opening', 'closing', 'close_failed') else 'reserved', lane.get('baud'))

    modbus = instance.get('modbus')
    if isinstance(modbus, dict) and modbus.get('mode') == 'rtu' and (modbus.get('connected') or modbus.get('reserved')):
        add('modbus', modbus.get('port'), 'connected' if modbus.get('connected') else 'opening', modbus.get('baud'))
    esp = instance.get('esp')
    if isinstance(esp, dict) and esp.get('active'):
        add('esp', esp.get('port'), 'running')
    task = instance.get('automation')
    if isinstance(task, dict) and task.get('active') and isinstance(task.get('ports'), list):
        for port in task['ports']:
            if isinstance(port, str) and not any(same_serial_port(row['port'], port) for row in rows):
                add('production' if task.get('production') else 'automation', port, 'reserved')
    return rows


def serial_conflict(row):
    return (f"{row['port']} 已在 aibox 中打开或预留，"
            f"{SERIAL_OWNER_NAMES[row['owner']]} · {SERIAL_STATE_NAMES[row['state']]} "
            f"（PID {row['pid']}）")


def select_gui_bridge(action, port=None, pid=None, *, owner_only=False):
    """Resolve one GUI before any I/O. Only an unowned send can use direct serial."""
    instances = list_runtime()
    owners = []
    for item in instances:
        matches = [row for row in serial_owners(item) if same_serial_port(row['port'], port)]
        if matches:
            owners.append(item)
        for row in matches:
            if action != 'status' and row['owner'] != 'main':
                raise ValueError(serial_conflict(row) + '，请在对应页面操作')
    if pid is not None:
        selected = next((item for item in instances if item.get('pid') == pid), None)
        if selected is None:
            raise ValueError(f'未找到 GUI PID={pid}，请用 where 核对')
        if owners and selected not in owners:
            raise ValueError(f'端口 {port} 由其他窗口占用，请用 where 核对 PID')
    elif len(owners) == 1:
        selected = owners[0]
    elif len(owners) > 1:
        raise ValueError(f'多个 GUI 声明占用 {port}，请用 where 核对端口和 PID')
    elif action == 'send' and (owner_only or not instances):
        return None
    elif not instances:
        raise ValueError('未发现运行中的工具实例，请先打开 aibox GUI')
    elif len(instances) != 1:
        raise ValueError('无法确定目标窗口，请用 where 查看实例并通过 --pid 指定 GUI')
    else:
        selected = instances[0]

    bridge_port = selected.get('bridge_port')
    if type(bridge_port) is not int or not 1 <= bridge_port <= 65535:
        raise ValueError(f"GUI PID={selected.get('pid')} 没有可用的命令桥")
    if port and selected.get('connected') and not same_serial_port(selected.get('port'), port) and not (
            action == 'status' and selected in owners):
        raise ValueError(f"GUI 正在使用 {selected.get('port')}，与请求的 {port} 不一致")
    if action in ('send', 'open') and selected.get('closing'):
        raise ValueError(f"GUI PID={selected.get('pid')} 正在关闭串口，请等待释放")
    recovery = selected.get('serial_reconnect')
    if action in ('send', 'open') and isinstance(recovery, dict) and recovery.get('active'):
        raise ValueError(f"GUI PID={selected.get('pid')} 正在重连，请先核对设备")
    return selected


def serial_port_in_use(port):
    """查询其他存活 GUI 实例声明的串口占用，实际打开仍依赖 OS 独占。"""
    return any(same_serial_port(row['port'], port)
               for instance in list_runtime() if instance.get('pid') != os.getpid()
               for row in serial_owners(instance))


def update_runtime_esp(state):
    path = _runtime_path()
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        data['esp'] = state
        _replace_runtime_data(path, data)
    except (OSError, json.JSONDecodeError):
        pass


def update_runtime_automation(state):
    path=_runtime_path()
    try:
        data=json.loads(path.read_text(encoding='utf-8'))
        if data.get('automation')==state:return
        data['automation']=state;_replace_runtime_data(path,data)
    except (OSError,json.JSONDecodeError):pass


def read_runtime(pid=None):
    """读取指定（缺省当前）实例的运行时信息 dict；文件不存在返回 None"""
    path = _runtime_path(pid)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def list_runtime(cleanup=True):
    """聚合所有存活实例的运行时信息（AI 的 where 命令走这里）。

    - 扫描发现点目录全部 runtime_*.json，逐个解析
    - pid 已死的分片视为异常退出残留，默认顺手删除（cleanup=True）
    - 损坏文件同样清理；旧版单文件 runtime.json（无 pid 分片）一并清掉
    - 返回按 pid 排序的数组；无存活实例返回空数组
    """
    infos = []
    d = _runtime_dir()
    if not d.is_dir():
        return infos
    targets = list(d.glob("runtime_*.json"))
    legacy = d / "runtime.json"  # 批20 旧版单文件，升级后清理
    if legacy.exists():
        targets.append(legacy)
    for path in targets:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            pid = data.get('pid') if isinstance(data, dict) else None
            if type(pid) is not int or not 0 < pid <= 0xFFFFFFFF or path.name != f"runtime_{pid}.json":
                raise ValueError  # 文件名与 pid 不符，按残留处理
            if _pid_alive(pid):
                infos.append(data)
                continue
        except OSError:
            continue  # A transient read error does not prove that a live GUI exited.
        except (ValueError, OverflowError):
            pass
        if cleanup:  # 死进程/损坏/旧版文件：删除残留
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
    infos.sort(key=lambda x: x.get("pid", 0))
    return infos


def clear_runtime(pid=None):
    """删除当前（或指定）实例的分片文件（GUI 正常退出时调用，只清自己的）"""
    try:
        _runtime_path(pid).unlink(missing_ok=True)
    except OSError:
        pass


def _install_path():
    """install.json 固定登记文件路径（永久，退出不清除，AI 零依赖定位 exe 用）"""
    return Path(os.environ.get("APPDATA", str(Path.home()))) / "aibox" / "install.json"


def write_install(exe_path, log_dir=None, cli_path=None):
    """全量重写安装登记（批23.5：每次 GUI 启动都调用，exe 挪位置后自动刷新最新路径）"""
    data = {"exe_path": str(exe_path),
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    if log_dir:
        data["last_log_dir"] = str(log_dir)
    if cli_path:
        data['cli_path'] = str(cli_path)
    path = _install_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _replace_runtime_data(path, data)
        return True
    except OSError:
        return False  # GUI 启动可继续，安装程序需检查写入是否成功


def setup_record(action):
    """Internal setup hook. Accept no paths and never touch user settings or agents."""
    import sys
    from aibox.core.app_paths import installed, default_logs
    cli = Path(sys.executable).resolve()
    gui = cli.with_name('aibox.exe')
    if not installed() or cli.name.lower() != 'aibox-cli.exe':
        return 1
    if action == 'register':
        return 0 if gui.is_file() and write_install(gui, default_logs(), cli_path=cli) else 1
    if action == 'remove':
        record = read_install()
        if not record:
            return 0
        if record.get('exe_path') != str(gui) or record.get('cli_path') != str(cli):
            return 0  # Another installation or a portable GUI refreshed discovery.
        try:
            _install_path().unlink(missing_ok=True)
            return 0
        except OSError:
            return 1
    return 1


def read_install():
    """读安装登记；不存在/损坏返回 None（AI 无 CLI 时的零依赖入口）"""
    try:
        data = json.loads(_install_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) and data.get("exe_path") else None
    except (OSError, ValueError):
        return None
