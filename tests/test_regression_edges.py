"""Comparison boundaries using offline TaskRunner reports."""
import json

from aibox.core.automation import TaskRunner
from aibox.core.regression import compare


def test_no_rx_is_neither_a_regression_nor_a_recovery(tmp_path):
    def run(direction, text):
        log = tmp_path / 'input.log'
        log.write_text(f'[12:00:00.000] [{direction}] {text}\n', encoding='utf8')
        task = dict(version=1, name='offline', steps=[
            dict(id='observe', type='monitor', params=dict(input=log.name))])
        return TaskRunner(tmp_path, tmp_path).run(task)['report']

    good = run('RX', 'READY')
    missing = run('TX', 'private-payload')
    bad = run('RX', 'HardFault')
    for before, after in ((good, missing), (missing, good)):
        result = compare(before, after)
        assert result['status'] == 'inconclusive'
        assert result['counts'] == {'incomplete': 1}
        assert result['steps'][0]['metrics']['rx_records']['delta'] is None
        assert 'private-payload' not in str(result)
    assert compare(good, bad)['status'] == 'regression'
    assert compare(bad, good)['counts'] == {'recovered': 1}
    assert compare(missing, bad)['status'] == 'failed'


def test_protocol_measurements_exclude_credentials_and_free_text(tmp_path):
    def run(voltage):
        values = {'voltage': voltage, 'PIN': 4321, 'private_key': 7711,
                  'credential': 7654, 'raw log line\n': 9876, 'token': 9870}
        task = dict(version=1, name='read', steps=[dict(id='read', type='protocol',
                                                        params=dict(operation='decode'))])
        handlers = {'protocol': lambda params, runner: dict(values=values)}
        return TaskRunner(tmp_path, tmp_path, handlers=handlers).run(task)['report']

    result = compare(run(3), run(4))
    assert result['steps'][0]['metrics'] == {'values.voltage': dict(before=3, after=4, delta=1)}


def test_no_success_from_baseline_without_failure_evidence(tmp_path):
    def report(name, status, step):
        path = tmp_path / name
        path.write_text(json.dumps(dict(version=1, status=status, steps=[step])), encoding='utf8')
        return path

    step = dict(id='boot', type='serial', status='passed')
    baseline = report('before.json', 'failed', step)
    current = report('after.json', 'passed', step)
    assert compare(baseline, current)['status'] == 'inconclusive'
    runner = report('runner.json', 'passed', dict(id=None, type='runner', status='passed'))
    assert compare(runner, runner)['status'] == 'inconclusive'


def test_same_id_with_changed_type_preserves_evidence_without_deltas(tmp_path):
    def run(kind, value):
        task = dict(version=1, name='read', steps=[dict(id='sample', type=kind,
                                                        params=dict(operation='decode'))])
        handlers = {kind: lambda params, runner: dict(values={'rpm': value})}
        return TaskRunner(tmp_path, tmp_path, handlers=handlers).run(task)['report']

    result = compare(run('protocol', 500), run('can', 900))
    assert result['status'] == 'inconclusive'
    row, = result['steps']
    assert row['change'] == 'type_changed' and row['elapsed_delta_ms'] is None
    assert row['metrics']['values.rpm'] == dict(before=500, after=900, delta=None)
