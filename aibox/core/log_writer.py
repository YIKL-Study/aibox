"""日志写入器：接收串口数据，带时间戳按天写入纯文本日志文件。

落盘是第一优先级（AI 读取的数据根基，AC-014）：
- 有界队列 + 独立写入线程，投递即入队，不受 UI 影响
- 行格式 [HH:MM:SS.mmm] [RX|TX] 内容；不可解码字节以 \\xNN 转义（AC-012）
- 按天分文件，跨天自动切换（AC-005）；关闭时排空队列再退出

磁盘增长控制（批 5，可选，默认不限制以兼容旧行为）：
- max_file_bytes：单文件超限轮转到 _002/_003…（控制单文件大小）
- max_total_bytes：所有日志总量超限后删最旧文件（严格封顶）
- keep_days：启动时删除超过 N 天的历史日志（按天清理）
"""
import os
import queue
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from aibox.core.log_files import SerialLogFile, log_key

# 队列容量上限：防止读取线程投递过快时内存无限增长
QUEUE_MAX = 10000

# 单文件轮转上限（固定 5MB，批6：不在界面配置）
DEFAULT_MAX_FILE_BYTES = 5 * 1024 * 1024

# 不可打印的控制字符（NUL、BEL 等），写入日志前转义为 \xNN
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def append_line(log_dir, direction, text, now=None):
    """CLI send/mark shares rotation and append ordering with the GUI."""
    target = SerialLogFile(log_dir)
    try:
        return target.append(now or datetime.now(), direction, text, DEFAULT_MAX_FILE_BYTES)
    finally:
        target.close()


class LogWriter:
    """按天日志文件的后台写入线程"""

    def __init__(self, log_dir, now_fn=None, queue_max=QUEUE_MAX,
                 max_file_bytes=DEFAULT_MAX_FILE_BYTES, max_total_bytes=None, keep_days=None):
        self.log_dir = Path(log_dir)  # 兼容 str 路径
        self._window_lease = None
        self._now = now_fn or datetime.now
        self._queue = queue.Queue(maxsize=queue_max)
        self._closed = False
        self.error = None
        self.rejected = 0
        self.event_sink = None
        self._output = SerialLogFile(self.log_dir)
        # 磁盘控制策略（None=不限制）
        self._max_file_bytes = max_file_bytes
        self._max_total_bytes = max_total_bytes
        self._keep_days = keep_days
        self._cleanup_old_files()  # 启动时按天清理历史日志
        self._enforce_total_limit()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def reserve_window(self):
        """Keep the normal directory for the first GUI, isolate other live GUIs."""
        from aibox.core.debug_tools import ResourceLease
        if self._window_lease is not None:
            return
        root = self.log_dir.resolve()
        try:
            self._window_lease = ResourceLease('gui-logs:' + os.path.normcase(str(root)))
        except ValueError:
            # One GUI per process in the desktop entry. Embedded views can share a PID.
            import uuid
            target = root / 'windows' / str(os.getpid())
            try:
                self._window_lease = ResourceLease('gui-logs:' + os.path.normcase(str(target.resolve())))
            except ValueError:
                target = target.with_name(target.name + '-' + uuid.uuid4().hex)
                self._window_lease = ResourceLease('gui-logs:' + os.path.normcase(str(target.resolve())))
            self.log_dir = target
            self._output = SerialLogFile(target)

    def push(self, direction, data):
        """投递一条数据（direction: RX/TX；data: str 或 bytes）"""
        if self._closed:
            raise RuntimeError("LogWriter 已关闭")
        # Record observation time before queueing. Disk backlog must not distort TX/RX latency.
        self._enqueue((direction, data, self._now()))
        if self.event_sink is not None:
            self.event_sink(direction, data)

    def flush(self):
        if self._closed: return
        done = threading.Event()
        self._enqueue(('__flush__', done))
        self._wait_control(done,'日志刷新')

    def _enqueue(self,item):
        if self.error or not self._thread.is_alive():raise RuntimeError('日志写入线程失败：'+str(self.error or '线程已停止'))
        try:self._queue.put(item,timeout=.1)
        except queue.Full:
            self.rejected+=1
            raise RuntimeError('日志队列已满，当前数据未入队；请检查磁盘/日志写入状态') from None

    def _wait_control(self,done,label):
        end=time.monotonic()+10
        while not done.wait(.05):
            if self.error or not self._thread.is_alive():raise RuntimeError(label+'失败：'+str(self.error or '线程已停止'))
            if time.monotonic()>end:raise RuntimeError(label+'超时')

    def health(self):
        return dict(alive=self.is_alive(),closed=self._closed,error=self.error,queued=self._queue.qsize(),capacity=self._queue.maxsize,rejected=self.rejected)

    def update_limits(self, max_file_bytes=None, max_total_bytes=None, keep_days=None):
        """运行中更新磁盘清理上限并立即执行（批6：应用按钮即时生效）

        参数为 None 表示不限制；更新后立即按天清理与总量封顶。
        """
        self._max_file_bytes = max_file_bytes
        self._max_total_bytes = max_total_bytes
        self._keep_days = keep_days
        self._cleanup_old_files()
        self._enforce_total_limit()

    def is_alive(self):
        """写入线程是否仍在运行"""
        return self._thread.is_alive()

    def clear_logs(self):
        """手动清空全部日志文件（批7：经队列在写入线程内执行，与写入严格串行）

        必须在串口关闭时由 UI 调用（无新数据投递），阻塞至删除完成。
        """
        if self._closed:
            raise RuntimeError("LogWriter 已关闭")
        done = threading.Event()
        self._enqueue(("__clear__", done))
        self._wait_control(done,'清空日志')

    def close(self):
        """排空队列、关闭文件并等待线程退出"""
        if self._closed:
            return
        self._closed = True
        if self._thread.is_alive():
            try:self._queue.put(None,timeout=.1)
            except queue.Full:
                # No unbounded queue wait when the disk or native write is stalled.
                self.error=self.error or '关闭日志时队列仍满，后台线程尚未完成'
                return
        self._thread.join(timeout=10)

    # ---- 内部实现 ----

    def _run(self):
        try:self._run_inner()
        except Exception as exc:
            self.error=str(exc) or type(exc).__name__
        finally:
            try:
                self._output.close()
            except OSError as exc:
                self.error = self.error or str(exc)
            if self._window_lease is not None:
                self._window_lease.close()

    def _run_inner(self):
        """写入线程主循环：顺序消费队列直至收到关闭哨兵（含清空控制项）"""
        while True:
            try:item = self._queue.get(timeout=.1)
            except queue.Empty:
                if self._closed:break
                continue
            if item is None:
                break
            if item[0] == '__flush__':
                # The underlying binary output is unbuffered. This is a queue barrier.
                item[1].set()
                continue
            if item[0] == "__clear__":  # 手动清空：先于后续数据执行，完成后通知调用方
                self._do_clear_logs()
                item[1].set()
                continue
            direction, data, now = item
            self._write_line(now, direction, data)

    def _do_clear_logs(self):
        """关句柄、删全部日志文件并复位轮转状态（写入线程内调用，Windows 下需先关句柄才能删）"""
        with self._output.locked():
            self._output.reset()
            for f in self.log_dir.glob("serial_*.log"):
                try:
                    f.unlink()
                except OSError:
                    pass  # 单个文件删除失败不阻断其余清理

    def _write_line(self, now, direction, data):
        """格式化一行并写入当天文件（跨天切换 + 超限轮转）"""
        self._output.append(now, direction, self._to_text(data), self._max_file_bytes)

    @staticmethod
    def _to_text(data):
        """bytes → 可读文本：无效 UTF-8 与不可打印控制字符均转义为 \\xNN（AC-012）

        串口数据天然携带行尾换行，此处去掉尾部 \\r\\n，避免与行格式追加的 \\n 叠加出空行。
        """
        if isinstance(data, str):
            text = data
        else:
            text = data.decode("utf-8", errors="backslashreplace")
            text = _CTRL_RE.sub(lambda m: "\\x%02x" % ord(m.group()), text)
        return text.rstrip("\r\n")

    def _cleanup_old_files(self):
        """启动时删除超过保留天数的历史日志（按天清理）"""
        if not self._keep_days:
            return
        self.log_dir.mkdir(parents=True, exist_ok=True)
        cutoff = (self._now() - timedelta(days=self._keep_days)).strftime("%Y%m%d")
        for f in self.log_dir.glob("serial_*.log"):
            key = log_key(f.name)
            if key and key[0] < cutoff:
                try:
                    f.unlink()
                except OSError:
                    pass

    def _enforce_total_limit(self):
        """总量封顶：所有日志文件总大小超限时，从最旧开始删除"""
        if not self._max_total_bytes:
            return
        self.log_dir.mkdir(parents=True, exist_ok=True)
        files = []
        for path in self.log_dir.glob('serial_*.log'):
            key = log_key(path.name)
            if key:
                try:
                    files.append((key, path, path.stat().st_size))
                except FileNotFoundError:
                    continue
        total = sum(size for _, _, size in files)
        for _, path, size in sorted(files):
            if total <= self._max_total_bytes:
                break
            try:
                path.unlink()
                total -= size
            except OSError:
                pass
