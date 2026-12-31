"""Shared STM32 development dispatch for UI, CLI and declarative tasks."""
import json
from aibox.core.process_tools import cancelled

DOMAINS = {'build': ('inspect', 'run'), 'crash': ('inspect', 'symbolize', 'fault'),
           'context': ('collect',), 'network': ('inspect', 'dns', 'tcp')}


class DevelopmentFailure(ValueError):
    def __init__(self, message, result):
        super().__init__(message)
        self.result = result


def validate_development_settings(settings):
    """Validate saved UI shapes, including incomplete drafts, without tool execution."""
    string_fields = {
        'build': 'backend executable project_dir build_dir target config configure_args project_file',
        'artifacts': 'directory',
        'crash': 'elf addr2line addresses core cfsr hfsr mmfar bfar pc lr xpsr stack',
        'gdb': 'elf gdb host location number expression address core',
        'snapshot': 'files', 'network': 'host',
    }
    integer_fields = {'build': {'jobs': 64, 'timeout': 7200}, 'artifacts': {}, 'crash': {},
                      'gdb': {'port': 65535, 'timeout': 30, 'size': 4096},
                      'snapshot': {'tail_lines': 500}, 'network': {'port': 65535, 'timeout': 30}}
    boolean_fields = {'build': {'configure'}, 'artifacts': set(), 'crash': {'with_symbols'},
                      'gdb': set(), 'snapshot': {'include_settings'}, 'network': set()}
    if not isinstance(settings, dict) or set(settings) - set(string_fields):
        raise ValueError('stm32 配置包含未知页')
    for section, values in settings.items():
        strings = set(string_fields[section].split())
        fields = strings | set(integer_fields[section]) | boolean_fields[section]
        if section == 'gdb':
            fields.add('watch_expressions')
        if not isinstance(values, dict) or set(values) - fields:
            raise ValueError('stm32.' + section + ' 包含未知字段')
        for key, value in values.items():
            if key in strings and (not isinstance(value, str) or len(value) > 65536):
                raise ValueError('stm32.' + section + '.' + key + ' 须为文本')
            if key in integer_fields[section] and (type(value) is not int or not 0 <= value <= integer_fields[section][key]):
                raise ValueError('stm32.' + section + '.' + key + ' 数值超出范围')
            if key in boolean_fields[section] and type(value) is not bool:
                raise ValueError('stm32.' + section + '.' + key + ' 须为布尔值')
            if key == 'watch_expressions':
                from aibox.core.gdb_bridge import WATCH_LIMIT, watch_expression
                if not isinstance(value, list) or len(value) > WATCH_LIMIT:
                    raise ValueError(f'stm32.gdb.watch_expressions 须为最多 {WATCH_LIMIT} 项的列表')
                for expression in value:
                    watch_expression(expression)
    if settings.get('build', {}).get('backend', 'cmake') not in ('cmake', 'make', 'ninja', 'platformio', 'cubeide', 'keil'):
        raise ValueError('未知构建系统')


def execute(domain, operation, parameters=None, base_dir=None, log_dir='logs', project=None,
            cancel=None, register=None, logger=None, context=None):
    if domain not in DOMAINS or operation not in DOMAINS[domain]:
        raise ValueError('未知 STM32/AI 工作台操作')
    if parameters is not None and not isinstance(parameters, dict):
        raise ValueError('parameters 须为对象')
    cancelled(cancel)
    if domain == 'build':
        from aibox.core.build_tools import build
        return build(operation, parameters, base_dir, log_dir, cancel, register, logger)
    if domain == 'crash':
        from aibox.core.cortex_debug import crash
        return crash(operation, parameters, base_dir, cancel, register)
    if domain == 'network':
        from aibox.core.network_diagnostics import diagnose_network
        return diagnose_network(operation, parameters, cancel, register)
    from aibox.core.debug_snapshot import collect_snapshot
    p = dict(parameters or {})
    if set(p) - {'pid', 'files', 'tail_lines', 'include_settings', 'output'}:
        raise ValueError('未知快照参数')
    return collect_snapshot(project=project, log_dir=log_dir, base_dir=base_dir, context=context, cancel=cancel, **p)


def gdb_batch(parameters, base_dir=None, cancel=None, register=None):
    from aibox.core.gdb_bridge import GdbSession, OPERATIONS
    p = dict(parameters)
    commands = p.pop('commands', [{'operation': 'registers'}, {'operation': 'backtrace'}])
    if set(p) - {'elf', 'host', 'port', 'gdb', 'timeout'} or 'elf' not in p:
        raise ValueError('GDB 批处理须指定 elf 和受支持的连接参数')
    if not isinstance(commands, list) or not 1 <= len(commands) <= 32:
        raise ValueError('GDB 批处理须为 1–32 个操作')
    for command in commands:
        if not isinstance(command, dict) or set(command) - {'operation', 'parameters'} or command.get('operation') not in OPERATIONS:
            raise ValueError('未知 GDB 批处理操作')
    session = GdbSession(**p, base_dir=base_dir, cancel=cancel, register=register)
    try:
        results = []
        size = 0
        for command in commands:
            cancelled(cancel)
            value = session.operation(command['operation'], command.get('parameters'))
            size += len(json.dumps(value, ensure_ascii=False))
            if size > 2 * 1024 ** 2:
                raise ValueError('GDB 批处理结果超过 2 MiB')
            results.append(dict(operation=command['operation'], result=value))
        return dict(status='passed', connection=session.status(), results=results)
    finally:
        session.close()
