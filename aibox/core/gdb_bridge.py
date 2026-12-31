"""Persistent GDB/MI session. Structured operations only; no monitor/shell/load API."""
import json
import ipaddress
import os
import re
import secrets
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from aibox.core.cortex_debug import decode_fault, elf_info, u32
from aibox.core.debug_tools import ResourceLease
from aibox.core.process_tools import cancelled, executable, process_options
from aibox.core.watch_values import watch_scalar

OPERATIONS = ('status', 'events', 'registers', 'backtrace', 'evaluate', 'memory',
              'breakpoint_add', 'breakpoint_remove', 'halt', 'continue', 'step', 'next', 'finish', 'wait_stop', 'fault')
WATCH_OPERATIONS = ('watch_read', 'watch_write')
WATCH_LIMIT = 16
_IDENTIFIER = r'[A-Za-z_][A-Za-z_0-9]*'
_WATCH_PATH = re.compile(
    rf'(?:::)?{_IDENTIFIER}(?:::{_IDENTIFIER})*'
    rf'(?:(?:\.|->){_IDENTIFIER}|\[(?:0[xX][0-9a-fA-F]+|[0-9]+)\])*'
)
_WATCH_NUMBER = re.compile(r'[+-]?(?:0[xX][0-9a-fA-F]+|0[bB][01]+|(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)')


def watch_expression(value):
    if not isinstance(value, str) or len(value) > 256 or not _WATCH_PATH.fullmatch(value.strip()):
        raise ValueError('请输入变量名、成员或固定下标，例如 counter、state.speed、buf[3]')
    return value.strip()


def watch_literal(value):
    if isinstance(value, str) and len(value) <= 80:
        value = value.strip()
        if value in ('true', 'false'):
            return '1' if value == 'true' else '0'
        if _WATCH_NUMBER.fullmatch(value):
            # GDB interprets a leading zero as octal for C integers. The Watch
            # field uses decimal unless an explicit base prefix is present.
            if re.fullmatch(r'[+-]?[0-9]+', value):
                return str(int(value, 10))
            return value
    raise ValueError('请输入一个数值或 true / false，例如 -12、0xFF、0b1010、1.25')


def launch_gdb(tool):
    return subprocess.Popen([tool, '--quiet', '--nx', '--nh', '--interpreter=mi2'],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            **process_options())


class GdbSession:
    def __init__(self, elf, host='127.0.0.1', port=3333, gdb='', timeout=5, base_dir=None, cancel=None, register=None):
        if not isinstance(host, str) or not host.strip() or len(host) > 253 or any(c.isspace() or c in '/\\"' for c in host):
            raise ValueError('GDB Server host 须为主机名/IP')
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', host):
                raise ValueError('不接受 GDB pipe/命令传输；host 须为 DNS 主机名或 IP')
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError('GDB Server 端口须为 1–65535')
        if type(timeout) not in (int, float) or not .1 <= timeout <= 30:
            raise ValueError('GDB 命令超时须为 0.1–30 秒')
        self.elf = elf_info(elf, base_dir)
        self.tool = executable(gdb, ('arm-none-eabi-gdb', 'gdb-multiarch', 'gdb'), base_dir)
        self.host, self.port, self.timeout = host.strip(), port, timeout
        self.cancel = cancel
        self.lock = threading.RLock()
        self.condition = threading.Condition()
        self.closed = False
        self.dead = False
        self.target_state = 'connecting'
        # A stop from a discarded session must not match a reconnected target.
        self.stop_id = secrets.randbits(48)
        self.stop_reason = None
        self.elf_changed = False
        self.sequence = 0
        self.token = 0
        self.waiting = None
        self.reply = None
        self.history = deque(maxlen=500)
        self.leases = []
        self.process = None
        self.reader = None
        try:
            # Coordinate with this toolbox's flashing; an external server still owns its probe.
            self.leases.append(ResourceLease('debug-probes'))
            self.leases.append(ResourceLease(f'tcp:{self.host.casefold()}:{port}'))
            self.process = launch_gdb(self.tool)
            if register:
                register(self)
            self.reader = threading.Thread(target=self._read, daemon=True)
            self.reader.start()
            self.command('-gdb-set auto-load off')
            self.command('-gdb-set may-call-functions off')
            self.command('-gdb-set mi-async on')
            self.command('-gdb-set pagination off')
            self.command('-gdb-set confirm off')
            self.command('-file-exec-and-symbols ' + json.dumps(self.elf['path'], ensure_ascii=False))
            endpoint = f'[{self.host}]:{port}' if ':' in self.host else f'{self.host}:{port}'
            # GDB's target-select forwards this argument to the remote target;
            # unlike ordinary MI string parameters, quotes can become literal.
            # host/port were restricted to DNS/IP syntax above, so no quoting is needed.
            self.command('-target-select remote ' + endpoint)
            with self.condition:
                if self.target_state == 'connecting':
                    self.target_state = 'connected'
        except BaseException:
            self.close()
            raise

    def _read(self):
        from pygdbmi.gdbmiparser import parse_response
        try:
            while True:
                raw = self.process.stdout.readline(262145)
                if not raw:
                    break
                if len(raw) > 262144:
                    break
                try:
                    record = parse_response(raw.decode('utf-8', errors='replace').rstrip())
                except Exception:
                    record = dict(type='unparsed', payload=raw[:8192].decode('utf-8', errors='replace'))
                if not record:
                    continue
                with self.condition:
                    if record.get('type') == 'result' and record.get('token') == self.waiting:
                        self.reply = record
                        if record.get('message') == 'running':
                            self.target_state = 'running'
                        self.condition.notify_all()
                    if record.get('type') == 'notify' and record.get('message') in ('running', 'stopped'):
                        self.target_state = record['message']
                        if record['message'] == 'stopped':
                            self.stop_id += 1
                            self.stop_reason = (record.get('payload') or {}).get('reason')
                            if str(self.stop_reason).startswith('exited'):
                                self.target_state = 'exited'
                        self.condition.notify_all()
                    self.sequence += 1
                    encoded = json.dumps(record, ensure_ascii=False)
                    event = record if len(encoded) <= 8192 else dict(type=record.get('type'), truncated=True, preview=encoded[:8192])
                    self.history.append(dict(seq=self.sequence, **event))
        finally:
            with self.condition:
                self.dead = True
                self.condition.notify_all()

    def command(self, command, *, ignore_cancel=False):
        cancel = None if ignore_cancel else self.cancel
        with self.lock:
            cancelled(cancel)
            if self.closed or self.dead or self.process.poll() is not None:
                raise ValueError('GDB 会话已关闭')
            with self.condition:
                self.token += 1
                self.waiting, self.reply = self.token, None
                self.process.stdin.write((str(self.token) + command + '\n').encode('utf-8'))
                self.process.stdin.flush()
                deadline = time.monotonic() + self.timeout
                while self.reply is None and not self.closed and not self.dead and not (cancel and cancel.is_set()):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self.condition.wait(min(.05, remaining))
                response = self.reply
                self.waiting = None
            if response is None:
                self.close()
                cancelled(cancel)
                raise TimeoutError('GDB 无响应/连接结束，已关闭客户端；目标状态可能不确定，未重试')
            if response.get('message') == 'error':
                raise ValueError('GDB：' + str(response.get('payload', {}).get('msg', '命令失败')))
            return response.get('payload') or {}

    def status(self):
        with self.condition:
            return dict(connected=not self.closed and not self.dead and self.process is not None and self.process.poll() is None,
                        target_state=self.target_state, stop_reason=self.stop_reason, stop_id=self.stop_id,
                        elf=self.elf['path'], elf_sha256=self.elf['sha256'], elf_source_changed=self.elf_changed,
                        tool=self.tool, host=self.host, port=self.port)

    def events(self, after=0, limit=100):
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError('事件游标须非负，limit 须为 1–500')
        with self.condition:
            records = [dict(r) for r in self.history if r['seq'] > after][:limit]
            oldest = self.history[0]['seq'] if self.history else self.sequence + 1
            return dict(events=records, next_cursor=records[-1]['seq'] if records else max(after, self.sequence),
                        lost=max(0, oldest - 1 - after), status=self.status())

    def operation(self, operation='status', parameters=None):
        p = dict(parameters or {})
        allowed = {
            'status': set(), 'events': {'after', 'limit'}, 'registers': set(),
            'backtrace': {'limit'}, 'evaluate': {'expression'}, 'memory': {'address', 'size'},
            'breakpoint_add': {'location', 'hardware'}, 'breakpoint_remove': {'number'},
            'halt': set(), 'continue': set(), 'step': set(), 'next': set(), 'finish': set(),
            'wait_stop': {'timeout'},
            'fault': {'core', 'frame_address', 'extended_frame'},
            'watch_read': {'expressions'}, 'watch_write': {'expression', 'value', 'stop_id', 'expected_value'},
        }
        if operation not in allowed or set(p) - allowed[operation]:
            raise ValueError('未知 GDB 操作/参数')
        if operation == 'status':
            return self.status()
        if operation == 'events':
            return self.events(**p)
        if operation in WATCH_OPERATIONS:
            with self.lock:
                if operation == 'watch_read':
                    return self._watch_read(p.get('expressions'))
                return self._watch_write(p.get('expression'), p.get('value'), p.get('stop_id'), p.get('expected_value'))
        self._check_elf()
        if self.elf_changed and operation in ('evaluate', 'backtrace', 'breakpoint_add', 'step', 'next', 'finish'):
            raise ValueError('调试 ELF 已变化/丢失，请使用匹配的符号文件重新连接；未重新加载或修改目标')
        if operation == 'wait_stop':
            timeout = p.get('timeout', 5)
            if type(timeout) not in (int, float) or not .1 <= timeout <= 60:
                raise ValueError('等待暂停超时须为 0.1–60 秒')
            deadline = time.monotonic() + timeout
            with self.condition:
                while self.target_state != 'stopped':
                    cancelled(self.cancel)
                    if self.closed or self.dead:
                        raise ValueError('GDB 已断开')
                    if self.target_state == 'exited':
                        raise ValueError('目标已退出，未重启')
                    if time.monotonic() >= deadline:
                        raise TimeoutError('等待目标暂停超时；可显式 halt，未重发执行操作')
                    self.condition.wait(.05)
            return self.status()
        if operation == 'registers':
            names = self.command('-data-list-register-names').get('register-names', [])
            if len(names) > 1024:
                raise ValueError('目标寄存器数量超出限制')
            values = self.command('-data-list-register-values x').get('register-values', [])
            return dict(registers=[dict(name=names[int(v['number'])] if int(v['number']) < len(names) else v['number'], **v) for v in values])
        if operation == 'backtrace':
            limit = p.get('limit', 20)
            if type(limit) is not int or not 1 <= limit <= 100:
                raise ValueError('调用栈层数须为 1–100')
            return self.command(f'-stack-list-frames 0 {limit - 1}')
        if operation == 'evaluate':
            expression = p.get('expression', '')
            if not isinstance(expression, str) or len(expression) > 256 or not re.fullmatch(r'&?[A-Za-z_$][\w$]*(?:(?:\.|->)[A-Za-z_]\w*|\[(?:0x[0-9a-fA-F]+|\d+)\])*', expression):
                raise ValueError('只允许变量、寄存器、成员、固定下标及地址查询；不接受函数或赋值')
            return self.command('-data-evaluate-expression ' + json.dumps(expression))
        if operation == 'memory':
            address, size = u32(p.get('address')), p.get('size', 64)
            if type(size) is not int or not 1 <= size <= 4096 or address + size > 1 << 32:
                raise ValueError('内存读取须为 1–4096 字节，地址不跨 32 位空间')
            result = self.command(f'-data-read-memory-bytes 0x{address:x} {size}')
            result['bytes_read'] = sum(len(bytes.fromhex(v['contents'])) for v in result.get('memory', []))
            result['complete'] = result['bytes_read'] == size
            return result
        if operation == 'breakpoint_add':
            location = p.get('location', '')
            if not isinstance(location, str) or len(location) > 1024 or not re.fullmatch(r'(?:\*0x[0-9a-fA-F]+|[A-Za-z_][\w:<>~]*|[^\r\n";]+:\d+)', location):
                raise ValueError('断点位置须为函数、文件:行号或 *0x地址')
            if type(p.get('hardware', False)) is not bool:
                raise ValueError('hardware 须为布尔值')
            return self.command('-break-insert ' + ('-h ' if p.get('hardware') else '') + json.dumps(location, ensure_ascii=False))
        if operation == 'breakpoint_remove':
            number = str(p.get('number', ''))
            if not re.fullmatch(r'\d+(?:\.\d+)?', number):
                raise ValueError('断点编号非法')
            return self.command('-break-delete ' + number)
        if operation == 'fault':
            core = p.get('core', 'cortex-m4')
            if core not in ('cortex-m3', 'cortex-m4', 'cortex-m7', 'cortex-m33'):
                raise ValueError('当前 SCB 故障采集仅支持 M3/M4/M7/M33 模型')
            registers = {}
            for name, address in (('cfsr', 0xe000ed28), ('hfsr', 0xe000ed2c), ('mmfar', 0xe000ed34), ('bfar', 0xe000ed38)):
                result = self.operation('memory', dict(address=address, size=4))
                if not result['complete']:
                    raise ValueError('故障寄存器读取不完整')
                registers[name] = int.from_bytes(bytes.fromhex(result['memory'][0]['contents']), 'little')
            for value in self.operation('registers')['registers']:
                if value['name'] in ('pc', 'lr', 'sp', 'msp', 'psp', 'xpsr'):
                    match = re.match(r'(?:0x[0-9a-fA-F]+|\d+)', value['value'])
                    if match:
                        registers[value['name']] = u32(match[0])
            stack = None
            if p.get('frame_address') is not None:
                if type(p.get('extended_frame', False)) is not bool:
                    raise ValueError('extended_frame 须为布尔值')
                address = u32(p['frame_address']) + (72 if p.get('extended_frame') else 0)
                result = self.operation('memory', dict(address=address, size=32))
                if not result['complete']:
                    raise ValueError('异常帧读取不完整')
                raw = bytes.fromhex(result['memory'][0]['contents'])
                stack = [int.from_bytes(raw[i:i + 4], 'little') for i in range(0, 32, 4)]
            return decode_fault(registers, stack, core)
        command = {'halt': '-exec-interrupt --all', 'continue': '-exec-continue',
                   'step': '-exec-step', 'next': '-exec-next', 'finish': '-exec-finish'}[operation]
        result = self.command(command)
        return dict(result=result, status=self.status())

    def _check_elf(self):
        try:
            stat = Path(self.elf['path']).stat()
            self.elf_changed = (stat.st_size, stat.st_mtime_ns) != (self.elf['size'], self.elf['mtime_ns'])
        except OSError:
            self.elf_changed = True

    def _watch_stop(self, stop_id=None):
        status = self.status()
        if not status['connected']:
            raise ValueError('GDB 已断开')
        if status['target_state'] != 'stopped':
            raise ValueError('请先暂停目标，再读写 Watch 变量')
        if stop_id is not None and stop_id != status['stop_id']:
            raise ValueError('暂停位置已变化，请先刷新 Watch 变量')
        if self.elf_changed:
            raise ValueError('调试 ELF 已变化或丢失，请重新连接匹配的符号文件')
        return status

    def _watch_object(self, expression):
        item = self.command('-var-create - * ' + json.dumps(expression))
        name = item.get('name', '')
        if not isinstance(name, str) or not re.fullmatch(r'var[0-9]+', name):
            raise ValueError('GDB 未返回有效的变量对象')
        return name, item

    def _delete_watch_object(self, name):
        if not self.closed and not self.dead:
            try:
                self.command('-var-delete ' + name, ignore_cancel=True)
            except (ValueError, OSError, TimeoutError):
                # Preserve the read/write outcome even if disconnect prevents cleanup.
                pass

    def _watch_editable(self, name, item):
        if watch_scalar(item.get('type', '')) is None:
            return False
        return self.command('-var-show-attributes ' + name).get('attr') == 'editable'

    def _watch_read(self, expressions):
        if not isinstance(expressions, list) or not 1 <= len(expressions) <= WATCH_LIMIT:
            raise ValueError(f'请输入 1–{WATCH_LIMIT} 个 Watch 变量')
        names = [watch_expression(expression) for expression in expressions]
        self._check_elf()
        stop_id = self._watch_stop()['stop_id']
        rows = []
        for expression in names:
            cancelled(self.cancel)
            self._watch_stop(stop_id)
            try:
                name, item = self._watch_object(expression)
            except ValueError as exc:
                cancelled(self.cancel)
                self._watch_stop(stop_id)
                rows.append(dict(expression=expression, error=str(exc)))
                continue
            try:
                value = item.get('value')
                row = dict(expression=expression, type=item.get('type', ''))
                if not value or value in ('<optimized out>', '<unavailable>'):
                    row['error'] = '当前作用域无法读取变量值，请检查调试符号、断点和优化设置'
                else:
                    row['value'] = value
                    row['writable'] = self._watch_editable(name, item)
                rows.append(row)
            finally:
                self._delete_watch_object(name)
        return dict(variables=rows, status=self._watch_stop(stop_id))

    def _watch_evaluate(self, expression):
        return self.command('-data-evaluate-expression ' + json.dumps(expression)).get('value')

    def _watch_write(self, expression, value, stop_id, expected_value=None):
        expression = watch_expression(expression)
        literal = watch_literal(value)
        if type(stop_id) is not int or stop_id < 1:
            raise ValueError('请先读取变量并提供当前暂停编号')
        if expected_value is not None and not isinstance(expected_value, str):
            raise ValueError('expected_value 应使用读取时返回的原始字符串')
        self._check_elf()
        self._watch_stop(stop_id)
        name, item = self._watch_object(expression)
        try:
            if item.get('value') in (None, '', '<optimized out>', '<unavailable>'):
                raise ValueError('当前作用域无法读取变量，已停止写入')
            if not self._watch_editable(name, item):
                raise ValueError('当前变量不可写，请选择已知数值类型的可编辑变量或成员')
            if expected_value is not None and item['value'] != expected_value:
                raise ValueError('变量值已变化，请刷新后再设置')
            scalar = watch_scalar(item['type']).resolve(expression, self._watch_evaluate)
            expected = scalar.number(literal)
            self._check_elf()
            self._watch_stop(stop_id)
            # Only the generated object name and a validated literal enter this MI command.
            try:
                assigned = self.command(f'-var-assign {name} {literal}').get('value')
            except (OSError, TimeoutError) as exc:
                raise ValueError('未能确认目标是否已写入，请重新连接并刷新后核对') from exc
            except ValueError as exc:
                if self.cancel and self.cancel.is_set():
                    raise ValueError('写入已取消，目标值可能已改变，请刷新后核对') from exc
                raise
            try:
                self._watch_stop(stop_id)
                # Evaluate again to read target state, rather than the cached variable object.
                observed = self._watch_evaluate(expression)
                if observed in (None, '', '<optimized out>', '<unavailable>'):
                    raise ValueError('目标未返回可读值')
                status = self._watch_stop(stop_id)
            except (ValueError, OSError, TimeoutError) as exc:
                raise ValueError('GDB 已接受写入，但回读失败，请刷新后核对：' + str(exc)) from exc
            return dict(expression=expression, value=observed, type=item.get('type', ''),
                        confirmed=scalar.matches(assigned, expected) and scalar.matches(observed, expected),
                        status=status)
        finally:
            self._delete_watch_object(name)

    def close(self):
        with self.condition:
            if self.closed:
                return
            self.closed = True
            self.target_state = 'disconnected'
            self.condition.notify_all()
        if self.process:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=2)
            if self.reader and self.reader is not threading.current_thread():
                self.reader.join(2)
            for pipe in (self.process.stdin, self.process.stdout):
                if pipe:
                    pipe.close()
        for lease in reversed(self.leases):
            lease.close()
        self.leases.clear()
