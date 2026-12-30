"""Read-only comparison of two version-1 TaskRunner reports."""
from collections import Counter
import json
import math
from pathlib import Path
import re

from aibox.core.network_tools import SENSITIVE
from aibox.core.resources import write_outputs

LIMIT = 16 * 1024 * 1024
STATES = ('passed', 'failed', 'cancelled')
IDENTIFIER = re.compile(r'[A-Za-z_][A-Za-z0-9_-]{0,63}')
PRIVATE_METRIC = re.compile(
    r'credential|private[-_]?key|passcode|(?:^|[-_])(?:pin|otp|pwd|key)(?:[-_]|$)', re.I)


def save_report(output, data):
    path = Path(output)
    if path.suffix.lower() != '.json':
        raise ValueError('报告输出须为新的 JSON 文件')
    return write_outputs({path: json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2).encode()})[0]


def _number(value):
    return type(value) in (int, float) and abs(value) < 1e100 and math.isfinite(value)


def _duration(row):
    value = row.get('elapsed_ms')
    if value is not None and (not _number(value) or value < 0):
        raise ValueError('报告耗时须为有限的非负数')
    return value


def _load(path):
    path = Path(path)
    if not path.is_file():
        raise ValueError('请选择任务 JSON 报告文件')
    with path.open('rb') as stream:
        raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError('单份任务报告上限为 16 MiB')
    value = json.loads(raw.decode('utf-8-sig'))
    if (not isinstance(value, dict) or type(value.get('version')) is not int or value['version'] != 1
            or value.get('status') not in STATES or not isinstance(value.get('steps'), list)
            or len(value['steps']) > 201):
        raise ValueError('需要版本 1 的任务执行报告')
    steps = {}
    hashes = []
    for row in value['steps']:
        if (not isinstance(row, dict) or row.get('status') not in STATES or
                not isinstance(row.get('type'), str) or not IDENTIFIER.fullmatch(row['type'])):
            raise ValueError('报告步骤类型或状态无效')
        key = row.get('id')
        if key is None and row['type'] == 'runner':
            key = '<runner>'
        elif not isinstance(key, str) or not IDENTIFIER.fullmatch(key):
            raise ValueError('报告步骤 ID 无效')
        if key in steps:
            raise ValueError(f'报告包含重复步骤 {key}')
        _duration(row)
        steps[key] = row
        result = row.get('result')
        if isinstance(result, dict) and row['type'] in ('build', 'flash'):
            source = result.get('selected_artifact' if row['type'] == 'build' else 'artifact')
            digest = source.get('sha256') if isinstance(source, dict) else None
            if isinstance(digest, str) and re.fullmatch('[0-9a-fA-F]{64}', digest):
                hashes.append(dict(step=key, sha256=digest.lower(), verified=result.get('verified') is True))
    summary = dict(status=value['status'], elapsed_ms=_duration(value), firmware=hashes)
    if type(value.get('simulated', False)) is not bool:
        raise ValueError('报告的 simulated 字段须为布尔值')
    if value.get('simulated'):
        summary['simulated'] = True
    return summary, steps


def _metrics(row):
    result = row.get('result')
    if not isinstance(result, dict):
        return {}
    found = {}
    for key in ('value', 'elapsed_ms', 'latency_ms', 'received_bytes', 'sent_bytes', 'temperature',
                'voltage', 'current', 'faults', 'reboots', 'silences', 'disconnects', 'rx_records'):
        if _number(result.get(key)):
            found[key] = result[key]
    for name in ('values', 'measurements', 'metrics', 'signals', 'startup', 'response_ms', 'selected_artifact'):
        sub = result.get(name)
        if not isinstance(sub, (dict, list)):
            continue
        for key, number in (sub.items() if isinstance(sub, dict) else enumerate(sub)):
            if len(found) >= 64:
                break
            key = str(key)
            if (re.fullmatch(r'[\w.-]{1,64}', key) and not SENSITIVE.search(key)
                    and not PRIVATE_METRIC.search(key) and _number(number)
                    and (name != 'selected_artifact' or key == 'size')):
                found[f'{name}.{key}'] = number
    return found


def _delta(a, b):
    return b - a if a is not None and b is not None else None


def _missing_evidence(row):
    # TaskRunner stops a monitor step on inconclusive input and wraps it as failed.
    result = row.get('result')
    return (row.get('type') == 'monitor' and isinstance(result, dict)
            and result.get('status') == 'inconclusive')


def compare(baseline, current, output=None):
    old, left = _load(baseline)
    new, right = _load(current)
    if old.get('simulated') != new.get('simulated'):
        raise ValueError('虚拟串口任务与非模拟任务的报告不能混合对比')
    rows = []
    for key in dict.fromkeys([*left, *right]):
        a, b = left.get(key, {}), right.get(key, {})
        if not a:
            change = 'added'
        elif not b:
            change = 'missing'
        elif a['type'] != b['type']:
            change = 'type_changed'
        elif (a['type'] == 'runner' or 'cancelled' in (a['status'], b['status'])
              or _missing_evidence(a) or _missing_evidence(b)):
            change = 'incomplete'
        elif a['status'] == 'passed' and b['status'] == 'failed':
            change = 'regressed'
        elif a['status'] == 'failed' and b['status'] == 'passed':
            change = 'recovered'
        elif b['status'] == 'failed':
            change = 'still_failed'
        else:
            change = 'unchanged'
        pair = change not in ('missing', 'added', 'type_changed', 'incomplete')
        previous, latest = _metrics(a), _metrics(b)
        metrics = {k: dict(before=previous.get(k), after=latest.get(k),
                           delta=_delta(previous.get(k), latest.get(k)) if pair else None)
                   for k in sorted(previous.keys() | latest.keys())}
        rows.append(dict(id=key, before=a.get('status'), after=b.get('status'), change=change,
                         before_type=a.get('type'), after_type=b.get('type'),
                         before_ms=_duration(a), after_ms=_duration(b),
                         elapsed_delta_ms=_delta(_duration(a), _duration(b)) if pair else None,
                         metrics=metrics))
    counts = Counter(row['change'] for row in rows)
    failures = [row for row in right.values() if row['status'] == 'failed']
    if counts['regressed']:
        status = 'regression'
    elif any(not _missing_evidence(row) for row in failures) or (new['status'] == 'failed' and not failures):
        status = 'failed'
    elif (not left or not right or new['status'] != 'passed' or old['status'] == 'cancelled'
          or (old['status'] == 'failed' and not counts['recovered'])
          or counts['missing'] or counts['type_changed'] or counts['incomplete']
          or any(row['status'] == 'cancelled' or _missing_evidence(row) for row in right.values())):
        status = 'inconclusive'
    else:
        status = 'passed'
    result = dict(format='aibox-regression', version=1, status=status, baseline=old, current=new,
                  elapsed_delta_ms=_delta(old['elapsed_ms'], new['elapsed_ms']),
                  counts=dict(counts), steps=rows)
    if output:
        save_report(output, result)
    return result
