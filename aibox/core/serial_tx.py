"""One bounded writer per serial connection. A stuck driver never owns the UI thread."""
import queue
import threading
from concurrent.futures import Future

WRITE_TIMEOUT = 2.0
MAX_FRAME_BYTES = 1024 * 1024


class SerialWriteQueue:
    def __init__(self, sender, capacity=8, timeout=WRITE_TIMEOUT + .25):
        self.sender=sender; self.timeout=timeout
        self._queue=queue.Queue(maxsize=capacity); self._lock=threading.RLock()
        self._closed=False; self._current=None; self._watchdog=None
        self._thread=threading.Thread(target=self._run,daemon=True);self._thread.start()

    @property
    def pending(self):
        with self._lock:return self._queue.qsize()+int(self._current is not None)

    def submit(self, action):
        future=Future()
        with self._lock:
            if self._closed:raise RuntimeError('发送通道已停止，请关闭后重新连接')
            try:self._queue.put_nowait((future,action))
            except queue.Full:raise RuntimeError('发送队列已满，未发送本次数据；请降低发送频率') from None
        return future

    def close(self):
        """Invalidate queued work immediately; driver cancellation/close belongs to a cleanup thread."""
        with self._lock:
            if self._closed:return
            self._closed=True
            if hasattr(self.sender,'invalidate'):self.sender.invalidate()
            if self._watchdog:self._watchdog.cancel()
            if self._current and not self._current.done():self._current.set_exception(RuntimeError('发送已取消；写入结果可能不确定，未自动重试'))
            while True:
                try:item=self._queue.get_nowait()
                except queue.Empty:break
                if item is not None and item[0].set_running_or_notify_cancel():
                    item[0].set_exception(RuntimeError('发送已取消，队列数据未发送'))
            self._queue.put_nowait(None)

    def _expire(self,future):
        with self._lock:
            if future.done():return
            # Invalidate before reporting: late driver success must not become a TX success log.
            if hasattr(self.sender,'invalidate'):self.sender.invalidate()
            future.set_exception(TimeoutError('串口写入超时（蓝牙连接或驱动可能阻塞），发送结果不确定，未自动重试'))
            self.close()

    def _run(self):
        while True:
            item=self._queue.get()
            if item is None:return
            future,action=item
            with self._lock:
                if self._closed:
                    if future.set_running_or_notify_cancel():
                        future.set_exception(RuntimeError('发送通道已停止'))
                    continue
                if not future.set_running_or_notify_cancel():
                    continue
                self._current=future
                self._watchdog=threading.Timer(self.timeout,self._expire,args=(future,));self._watchdog.daemon=True;self._watchdog.start()
            try:result=action();error=None
            except Exception as exc:result=None;error=exc
            with self._lock:
                self._watchdog.cancel();self._watchdog=None;self._current=None
                if not future.done():
                    if error is None:future.set_result(result)
                    else:future.set_exception(error)
                if error is not None:self.close()
