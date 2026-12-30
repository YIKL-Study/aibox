"""Bounded task composition. Each parallel branch owns its resources and results."""
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
import copy
import math
import time

CONTROL = {
    'parallel': {'branches'},
    'branch': {'source', 'op', 'value', 'then', 'else'},
    'repeat': {'count', 'steps'},
    'try': {'steps', 'on_error'},
    'fail': {'message'},
}
LEAVES = {'hid', 'serial', 'debug', 'modbus', 'ble', 'mark', 'wait', 'assert', 'snapshot'}
COMPARISONS = ('eq', 'ne', 'lt', 'le', 'gt', 'ge', 'contains')


def groups(step):
    kind = step.get('type')
    params = step.get('params', {})
    if kind == 'parallel':
        branches = params.get('branches')
        return branches if isinstance(branches, list) else []
    if kind == 'branch':
        return [params.get('then')] + ([params['else']] if 'else' in params else [])
    if kind == 'repeat':
        return [params.get('steps')]
    if kind == 'try':
        return [params.get('steps'), params.get('on_error')]
    return []


def leaves(steps):
    for step in steps:
        if step['type'] in CONTROL:
            for block in groups(step):
                yield from leaves(block)
        else:
            yield step


def _endpoint(step):
    from aibox.core.runtime_info import _serial_key
    p = step.get('params', {})
    kind = step['type']
    if kind == 'serial' or (kind == 'modbus' and p.get('mode', 'tcp') == 'rtu'):
        return 'serial', _serial_key(p.get('port', ''))
    if kind == 'modbus':
        from aibox.core.modbus import ModbusClient
        host = p.get('host', ModbusClient().host)
        return 'tcp', str(host).casefold(), str(p.get('tcp_port', 502))
    if kind == 'debug':
        values = p.get('parameters', {})
        if not isinstance(values, dict):
            raise ValueError('SCPI parameters 须为对象')
        return 'tcp', str(values.get('host', '')).casefold(), str(values.get('port', 5025))
    if kind == 'ble':
        return 'ble', str(p.get('device', '')).casefold()
    return None


def max_steps(steps):
    """Check the entire tree before any dispatch, including inactive branches."""
    identifiers = set()

    def visit(block, depth=0, parallel=False):
        if not isinstance(block, list) or not block or depth > 4:
            raise ValueError('控制块需要非空步骤列表，最多嵌套 4 层')
        total = 0
        for step in block:
            if not isinstance(step, dict) or not isinstance(step.get('type'), str):
                raise ValueError('步骤需要有效 type')
            key = step.get('id')
            if not isinstance(key, str) or key in identifiers:
                raise ValueError('所有步骤 id 必须唯一')
            identifiers.add(key)
            if len(identifiers) > 200:
                raise ValueError('任务最多 200 个步骤，包括各分支')
            kind, params = step['type'], step.get('params', {})
            if not isinstance(params, dict):
                raise ValueError('步骤参数须为对象')
            if depth and kind not in CONTROL and kind not in LEAVES:
                raise ValueError('控制块暂不支持此类设备操作 ' + kind)
            if depth and kind == 'debug' and params.get('operation') != 'scpi':
                raise ValueError('控制块的 debug 步骤仅支持 SCPI')
            children = groups(step)
            if kind == 'parallel' and (parallel or not isinstance(children, list) or not 2 <= len(children) <= 8):
                raise ValueError('parallel 需要 2–8 个分支，不可嵌套并行')
            costs = [visit(group, depth + 1, parallel or kind == 'parallel') for group in children]
            if kind == 'parallel':
                from aibox.core.usb_hid import overlaps
                used = set()
                hid_devices = []
                for group in children:
                    devices = [s.get('params', {}) for s in leaves(group) if s['type'] == 'hid'
                               and s.get('params', {}).get('action') not in ('list', 'preview')]
                    if any(overlaps(first, second) for first in hid_devices for second in devices):
                        raise ValueError(f'{key} 的并行分支可能占用同一 HID 设备，请指定不同的接口或序列号')
                    hid_devices.extend(devices)
                    endpoints = {_endpoint(s) for s in leaves(group)} - {None}
                    if used & endpoints:
                        raise ValueError(f'{key} 的并行分支重复占用同一设备')
                    used.update(endpoints)
            if kind == 'repeat':
                count = params.get('count')
                if type(count) is not int or not 1 <= count <= 100:
                    raise ValueError('repeat 次数须为 1–100 的整数')
                costs[0] *= count
            if kind == 'try' and any(s['type'] not in ('mark', 'snapshot') for s in params['on_error']):
                raise ValueError('on_error 仅允许标记和日志快照')
            if kind == 'fail':
                message = params.get('message')
                if not isinstance(message, str) or not message.strip() or len(message) > 1024:
                    raise ValueError('fail 需要 1–1024 字符说明')
            total += 1 + (max(costs) if kind == 'branch' else sum(costs))
            if total > 1000:
                raise ValueError('任务展开后最多执行 1000 个步骤')
        return total
    return visit(steps)


def validate_control(step, prior, allow_bindings):
    from aibox.core.automation import validate_task
    p = step.get('params', {})
    if step['type'] == 'branch':
        parts = p['source'].split('.') if isinstance(p.get('source'), str) else []
        if not parts or parts[0] not in prior or not all(x.strip() for x in parts):
            raise ValueError('branch 只能使用前序步骤的有效结果路径')
        if p.get('op') not in COMPARISONS or 'value' not in p:
            raise ValueError('branch 需要比较操作 op 和 value')
        if p['op'] in ('gt', 'ge', 'lt', 'le'):
            _numeric(p['value'])
    for block in groups(step):
        validate_task(dict(version=1, name=step['id'], steps=block),
                      allow_bindings=allow_bindings, _prior=prior)


def _numeric(value):
    if type(value) not in (float, int) or (type(value) is float and not math.isfinite(value)):
        raise ValueError('条件比较需要有效数字，检查设备返回的读数')
    return value


def _matches(params, results):
    from aibox.core.automation import result_path
    actual, expected, op = result_path(results, params['source']), params['value'], params['op']
    if op in ('lt', 'le', 'gt', 'ge'):
        _numeric(actual)
        _numeric(expected)
    return {'eq': lambda: actual == expected, 'ne': lambda: actual != expected,
            'lt': lambda: actual < expected, 'le': lambda: actual <= expected,
            'gt': lambda: actual > expected, 'ge': lambda: actual >= expected,
            'contains': lambda: expected in actual}[op]()


def summary(kind, value):
    # Keep raw results in memory for later assertions, never duplicate them in reports.
    from aibox.core.automation import report_data
    if kind in CONTROL:
        value = {key: item for key, item in value.items() if key != 'values'}
    return report_data(value)


def _sequence(runner, task_id, steps, outer, records, **location):
    local = dict(outer)
    for step in steps:
        runner.check()
        key, kind = step['id'], step['type']
        entry = dict(id=key, type=kind, **location)
        start = time.monotonic()
        if runner.recorder:
            runner.recorder.record('task', 'step_start', {'type': kind, **location}, task_id, key)
        try:
            value = runner.dispatch(task_id, step, copy.deepcopy(step.get('params', {})), local, entry)
            runner.check()
            local[key] = value
            entry.update(status='passed', result=summary(kind, value))
        except Exception as exc:
            from aibox.core.automation import report_data
            entry.update(status='cancelled' if runner.cancel_event.is_set() else 'failed', error=str(exc))
            if hasattr(exc, 'result'):
                entry['result'] = report_data(exc.result)
            raise
        finally:
            entry['elapsed_ms'] = (time.monotonic() - start) * 1000
            records.append(entry)
            if runner.recorder:
                runner.recorder.record('task', entry['status'], entry, task_id, key)
    return {step['id']: local[step['id']] for step in steps}


def _parallel(runner, task_id, branches, outer, records):
    children = []
    histories = [[] for _ in branches]
    try:
        for _ in branches:
            children.append(runner.child())
        with ThreadPoolExecutor(max_workers=len(children), thread_name_prefix='aibox-device') as pool:
            futures = [pool.submit(_sequence, child, task_id, block, outer, history, branch=index)
                       for index, (child, block, history) in enumerate(zip(children, branches, histories), 1)]
            try:
                done, _ = wait(futures, return_when=FIRST_EXCEPTION)
                for future in futures:
                    if future in done:
                        future.result()
                return {key: value for future in futures for key, value in future.result().items()}
            except BaseException:
                for child in children:
                    child.request_cancel()
                for child in children:
                    child.cancel()
                raise
    finally:
        for child, history in zip(children, histories):
            runner.release_child(child)
            records.extend(history)


def execute_control(runner, task_id, kind, p, results, entry):
    if kind == 'fail':
        raise ValueError(p['message'])
    records = entry['children'] = []
    if kind == 'parallel':
        values = _parallel(runner, task_id, p['branches'], results, records)
        return dict(branches=len(p['branches']), values=values)
    if kind == 'repeat':
        for i in range(p['count']):
            values = _sequence(runner, task_id, p['steps'], results, records, iteration=i + 1)
        return dict(iterations=p['count'], values=values)
    if kind == 'branch':
        selected = 'then' if _matches(p, results) else 'else'
        values = _sequence(runner, task_id, p.get(selected, []), results, records, selected=selected)
        return dict(selected=selected, values=values)
    if kind == 'try':
        try:
            values = _sequence(runner, task_id, p['steps'], results, records, phase='steps')
        except Exception as original:
            # Never issue recovery commands after a cancel or deadline.
            runner.check()
            try:
                _sequence(runner, task_id, p['on_error'], results, records, phase='on_error')
            except Exception as secondary:
                raise ValueError(f'{original}；异常现场保存失败 {secondary}') from original
            raise
        return dict(values=values)
    raise ValueError('未知控制步骤')
