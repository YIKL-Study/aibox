"""Native BLE/GATT shared by Qt and CLI. No automatic write replay."""
import asyncio
import concurrent.futures
import hashlib
import json
import math
import os
import threading
import time
from collections import deque
from pathlib import Path


def timeout_value(value):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0.1 <= value <= 60:
        raise ValueError('BLE timeout must be 0.1–60 seconds')
    return value


class DeviceLease:
    """OS advisory lock shared by all aibox processes, released on process exit."""
    def __init__(self, device):
        from aibox.core.runtime_info import _runtime_dir
        root = _runtime_dir() / 'ble-locks'
        root.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha256(device.strip().casefold().encode()).hexdigest()
        self.stream = (root / (key + '.lock')).open('a+b')
        try:
            if os.name == 'nt':
                import msvcrt
                self.stream.seek(0); self.stream.write(b'0'); self.stream.flush(); self.stream.seek(0)
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.stream.close()
            raise ValueError('BLE device is already in use by another aibox connection') from None

    def close(self):
        self.stream.close()  # Do not unlink: another process may be locking this inode.


def scan(timeout=5, name='', service='', scanner=None):
    timeout_value(timeout)
    if scanner is None:
        from bleak import BleakScanner
        scanner = BleakScanner
    async def discover():
        found = await scanner.discover(timeout=timeout, return_adv=True, service_uuids=[service] if service else None)
        result = []
        for device, adv in found.values():
            label = adv.local_name or device.name or ''
            if name and name.casefold() not in label.casefold(): continue
            result.append(dict(device=device.address, name=label, rssi=adv.rssi,
                               service_uuids=adv.service_uuids, service_data={k: bytes(v).hex(' ') for k,v in adv.service_data.items()},
                               manufacturer_data={str(k): bytes(v).hex(' ') for k,v in adv.manufacturer_data.items()}, tx_power=adv.tx_power))
        return sorted(result, key=lambda item: item['rssi'], reverse=True)
    return asyncio.run(discover())


class BLESession:
    def __init__(self, device, timeout=10, logger=None, client_factory=None):
        if not isinstance(device, str) or not device.strip(): raise ValueError('BLE device identifier is required')
        self.device = device.strip(); self.timeout = timeout_value(timeout); self.logger = logger
        self.client_factory = client_factory; self.client = None; self.connected = False
        self._lease = None; self._closed = False; self._closing = False; self._events = deque(maxlen=1000)
        self._pending = None; self._future_lock = threading.Lock()
        self._sequence = 0; self._events_lock = threading.Lock(); self._io = threading.RLock()
        self._loop = asyncio.new_event_loop(); self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run_loop, daemon=True); self._thread.start(); self._ready.wait(2)

    def _run_loop(self):
        asyncio.set_event_loop(self._loop); self._ready.set(); self._loop.run_forever()
        pending = asyncio.all_tasks(self._loop)
        for task in pending: task.cancel()
        if pending: self._loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        self._loop.close()

    def _call(self, action):
        if self._closed: raise ValueError('BLE session is closed')
        future = asyncio.run_coroutine_threadsafe(action(), self._loop)
        with self._future_lock: self._pending=future
        try: return future.result(self.timeout + 2)
        except concurrent.futures.TimeoutError:
            future.cancel(); raise TimeoutError('BLE operation timed out; no write retry') from None
        except concurrent.futures.CancelledError:
            raise ValueError('BLE operation cancelled; no write retry') from None
        finally:
            with self._future_lock:
                if self._pending is future: self._pending=None

    def _log(self, direction, data):
        if self.logger: self.logger(direction, json.dumps(data, ensure_ascii=False))

    def _disconnected(self, client):
        self.connected = False
        self._log('BLE_STATE', dict(device=self.device, connected=False))
        # Keep the lease until close: prevents a pending operation racing a new owner.

    def connect(self):
        with self._io:
            if self.connected: return self.services()
            if self._closed: raise ValueError('BLE session is closed')
            if self.client is not None: raise ValueError('Disconnected session must be closed before reconnecting')
            self._lease = DeviceLease(self.device)
            async def action():
                factory = self.client_factory
                if factory is None:
                    from bleak import BleakClient
                    factory = BleakClient
                self.client = factory(self.device, timeout=self.timeout, disconnected_callback=self._disconnected)
                await self.client.connect(); self.connected = self.client.is_connected
                if not self.connected: raise ValueError('BLE connection failed')
                return self.services()
            try:
                result = self._call(action); self._log('BLE_STATE', dict(device=self.device, connected=True)); return result
            except BaseException:
                self.close(); raise

    def _require(self):
        if self._closing or not self.connected or self.client is None: raise ValueError('BLE device is disconnected')

    def services(self):
        self._require()
        return [dict(uuid=service.uuid, description=service.description,
                     characteristics=[dict(uuid=c.uuid, handle=c.handle, description=c.description, properties=list(c.properties),
                                           max_write_without_response_size=c.max_write_without_response_size,
                                           descriptors=[dict(uuid=d.uuid, handle=d.handle) for d in c.descriptors]) for c in service.characteristics])
                for service in self.client.services]

    def read(self, characteristic):
        with self._io:
            self._require()
            async def action(): return bytes(await self.client.read_gatt_char(characteristic))
            value = self._call(action)
            result = dict(device=self.device, characteristic=characteristic, hex=value.hex(' '), text=value.decode('utf-8',errors='replace'))
            self._log('BLE_RX', result); return result

    def write(self, characteristic, data, response=True, chunk_size=None, interval_ms=0):
        if not isinstance(data, bytes) or not data or len(data)>1024**2: raise ValueError('BLE write needs 1–1048576 bytes')
        if type(response) is not bool: raise ValueError('response must be boolean')
        if type(interval_ms) not in (int,float) or not math.isfinite(interval_ms) or not 0<=interval_ms<=1000: raise ValueError('interval_ms must be 0–1000')
        with self._io:
            self._require()
            async def action():
                char = self.client.services.get_characteristic(characteristic)
                if char is None: raise ValueError('Unknown BLE characteristic')
                required = 'write' if response else 'write-without-response'
                if required not in char.properties: raise ValueError('Characteristic does not support '+required)
                maximum = 512 if response else char.max_write_without_response_size
                size = len(data) if chunk_size is None else chunk_size
                if type(size) is not int or not 1<=size<=maximum: raise ValueError('Set an explicit chunk_size within 1–%s; packets are not split implicitly'%maximum)
                sent = 0
                for offset in range(0,len(data),size):
                    packet=data[offset:offset+size]
                    await self.client.write_gatt_char(char,packet,response=response)
                    sent+=len(packet); self._log('BLE_TX',dict(device=self.device,characteristic=characteristic,hex=packet.hex(' '),bytes=len(packet),response=response))
                    if interval_ms and sent<len(data): await asyncio.sleep(interval_ms/1000)
                return dict(bytes=sent, chunks=(len(data)+size-1)//size, response=response)
            return self._call(action)

    def subscribe(self, characteristic, enabled=True):
        with self._io:
            self._require()
            def receive(sender, value):
                raw=bytes(value); payload=raw[:65536]
                with self._events_lock:
                    self._sequence+=1
                    event=dict(seq=self._sequence,ts=time.time(),device=self.device,characteristic=characteristic,
                               hex=payload.hex(' '),text=payload.decode('utf-8',errors='replace'),truncated=len(raw)>len(payload))
                    self._events.append(event)
                self._log('BLE_RX',event)
            async def action():
                if enabled: await self.client.start_notify(characteristic,receive)
                else: await self.client.stop_notify(characteristic)
                return dict(characteristic=characteristic,subscribed=enabled)
            return self._call(action)

    def events(self, after=0, limit=100):
        if type(after) is not int or after<0 or type(limit) is not int or not 1<=limit<=1000: raise ValueError('Invalid BLE cursor/limit')
        with self._events_lock:
            earliest=self._events[0]['seq'] if self._events else self._sequence+1
            items=[dict(item) for item in self._events if item['seq']>after][:limit]
            return dict(events=items,next_cursor=items[-1]['seq'] if items else max(after,self._sequence),lost=max(0,earliest-after-1),connected=self.connected)

    def close(self):
        with self._future_lock:
            if self._closed or self._closing: return
            self._closing=True
            if self._pending is not None: self._pending.cancel()
        with self._io:
            if self._closed: return
            try:
                if self.client is not None:
                    async def action(): await self.client.disconnect()
                    try: self._call(action)
                    except Exception: pass
            finally:
                self.connected=False; self._closed=True
                self._loop.call_soon_threadsafe(self._loop.stop)
                self._thread.join(3)
                if self._lease is not None: self._lease.close(); self._lease=None


def run_task_step(params, runner):
    """One task step can subscribe, write a command, then await a notification."""
    from aibox.core.data_tools import parse_hex
    kind=params['action']; characteristic=params['characteristic']
    if kind not in ('read','write','notify'): raise ValueError('BLE task action must be read/write/notify')
    if 'hex' in params and 'text' in params: raise ValueError('BLE text and hex are mutually exclusive')
    seconds=timeout_value(params.get('seconds',5));expect=params.get('expect')
    if expect is not None and (not isinstance(expect,str) or not expect): raise ValueError('BLE expect must be nonempty text')
    session=runner.register(BLESession(params['device'],params.get('timeout',10),runner.log))
    try:
        session.connect();runner.check()
        if kind=='read':return session.read(characteristic)
        if kind=='notify':session.subscribe(params.get('notify_characteristic') or characteristic)
        if kind=='write' or 'hex' in params or 'text' in params:
            data=parse_hex(params['hex']) if 'hex' in params else params.get('text','').encode()
            written=session.write(characteristic,data,params.get('response',True),params.get('chunk_size'),params.get('interval_ms',0))
            if kind=='write':return written
        deadline=time.monotonic()+seconds;events=[];cursor=0;matched=False;lost=0
        while time.monotonic()<deadline:
            runner.check()
            if not session.connected:raise ValueError('BLE disconnected while waiting for notification')
            result=session.events(cursor,1000);cursor=result['next_cursor'];lost+=result['lost'];events.extend(result['events']);events=events[-1000:]
            matched=expect is not None and any(expect in event['text'] for event in events)
            if matched:break
            runner.cancel_event.wait(min(0.05,max(0,deadline-time.monotonic())))
        if expect is not None and not matched:raise TimeoutError('BLE expected notification was not received')
        return dict(events=events,matched=matched,lost=lost)
    finally:session.close()
