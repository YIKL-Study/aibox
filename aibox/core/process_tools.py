"""Bounded external tools with argument lists, cancellation and process-tree cleanup."""
import hashlib
import os
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path


def resolve_path(value, base_dir=None):
    return (Path(base_dir or '.') / str(value)).resolve()


def executable(value='', candidates=(), base_dir=None):
    if value and (Path(str(value)).is_absolute() or '/' in str(value) or '\\' in str(value)):
        value = str(resolve_path(value, base_dir))
    for name in ([value] if value else candidates):
        path = shutil.which(str(name))
        if path:
            return str(Path(path).resolve())
    raise ValueError('找不到外部工具：' + (str(value) if value else ' / '.join(candidates)))


def cancelled(cancel):
    if cancel is not None and cancel.is_set():
        raise ValueError('操作已取消')


def fingerprint(path, cancel=None, limit=512 * 1024 ** 2):
    path = Path(path).resolve()
    before = path.stat()
    if not path.is_file() or before.st_size > limit:
        raise ValueError('文件须存在且不超过 512 MiB：' + str(path))
    digest = hashlib.sha256()
    size = 0
    with path.open('rb') as stream:
        while True:
            cancelled(cancel)
            raw = stream.read(65536)
            if not raw:
                break
            size += len(raw)
            if size > limit:
                raise ValueError('文件读取超过限制')
            digest.update(raw)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError('文件正在变化，请等待生成完成')
    return dict(path=str(path), size=size, sha256=digest.hexdigest(), mtime_ns=after.st_mtime_ns)


def process_options():
    if os.name == 'nt':
        return dict(creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW)
    return dict(start_new_session=True)


class ToolScope:
    """Own native resources for a direct service call, independently of task jobs."""
    def __init__(self):
        self.cancel = threading.Event()
        self.lock = threading.Lock()
        self.resources = []

    def register(self, resource):
        with self.lock:
            if not self.cancel.is_set():
                self.resources.append(resource)
                return resource
        resource.close()
        raise ValueError('服务调用已取消')

    def close(self):
        with self.lock:
            self.cancel.set()
            resources, self.resources = self.resources, []
        for resource in resources:
            try:
                resource.close()
            except Exception:
                pass


class ProcessHandle:
    def __init__(self, process):
        self.process = process
        self.lock = threading.Lock()
        self.closed = False

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            process = self.process
            if os.name == 'nt':
                if process.poll() is None:
                    try:
                        subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
            else:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            if process.poll() is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            process.wait(timeout=5)


def run_process(argv, cwd=None, timeout=60, cancel=None, register=None, log_path=None,
                logger=None, max_output=2 * 1024 ** 2, tail_bytes=65536, on_tick=None):
    """Drain output with a bounded log/tail and optionally poll state from the caller thread."""
    if not isinstance(argv, list) or not argv or any(not isinstance(a, str) or '\x00' in a for a in argv):
        raise ValueError('命令须为不含 NUL 的参数数组')
    if type(timeout) not in (int, float) or not 0.05 <= timeout <= 7200:
        raise ValueError('进程超时须为 0.05–7200 秒')
    cancelled(cancel)
    started = time.monotonic()
    stream = Path(log_path).open('xb') if log_path else None
    state = dict(tail=bytearray(), total=0, error=None)
    process = None
    reader = None
    handle = None
    status = 'passed'
    try:
        process = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **process_options())
        handle = ProcessHandle(process)
        if register:
            register(handle)

        def drain():
            last_notice = 0
            try:
                while True:
                    raw = os.read(process.stdout.fileno(), 4096)
                    if not raw:
                        break
                    previous = state['total']
                    state['total'] += len(raw)
                    state['tail'].extend(raw)
                    del state['tail'][:-tail_bytes]
                    if stream and previous < max_output:
                        stream.write(raw[:max_output - previous])
                    if logger and previous < max_output and time.monotonic() - last_notice >= .1:
                        logger(raw.decode('utf-8', errors='replace'))
                        last_notice = time.monotonic()
            except Exception as exc:
                state['error'] = str(exc)

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        next_tick = started
        while process.poll() is None:
            if cancel is not None and cancel.is_set():
                status = 'cancelled'
                break
            now = time.monotonic()
            if now - started > timeout:
                status = 'timeout'
                break
            if state['error']:
                raise OSError('读取/保存进程输出失败：' + state['error'])
            if on_tick is not None and now >= next_tick:
                on_tick()
                next_tick = now + .2
            time.sleep(.025)
        if cancel is not None and cancel.is_set():
            status = 'cancelled'
        if status != 'passed':
            handle.close()
        reader.join(1)
        if reader.is_alive():
            # A build child can retain stdout after its parent exits.
            handle.close()
            reader.join(2)
            if status == 'passed':
                status = 'failed'
        if reader.is_alive():
            raise RuntimeError('子进程输出未关闭，不能确认构建已完成')
        if state['error']:
            raise OSError('读取/保存进程输出失败：' + state['error'])
        if status == 'passed' and process.returncode != 0:
            status = 'failed'
        return dict(status=status, returncode=process.returncode, command=argv,
                    cwd=str(Path(cwd or '.').resolve()), elapsed_ms=(time.monotonic() - started) * 1000,
                    output=bytes(state['tail']).decode('utf-8', errors='replace'),
                    output_bytes=state['total'], truncated=state['total'] > tail_bytes,
                    log_truncated=state['total'] > max_output, log_path=str(log_path) if log_path else None)
    finally:
        if handle and (process.poll() is None or reader and reader.is_alive()):
            handle.close()
        if reader:
            reader.join(2)
        if process and process.stdout and not (reader and reader.is_alive()):
            process.stdout.close()
        if stream:
            stream.close()
        if handle:
            # Registered handles must never later signal a recycled process group.
            with handle.lock:
                handle.closed = True
