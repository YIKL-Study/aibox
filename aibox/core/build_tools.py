"""Explicit build recipes for STM32 projects; toolchains remain external."""
import re
import os
import time
import uuid
from pathlib import Path
from aibox.core.process_tools import cancelled, executable, fingerprint, resolve_path, run_process

BACKENDS = ('cmake', 'make', 'ninja', 'platformio', 'cubeide', 'keil')
ARTIFACT_PATTERNS = ['**/*.elf', '**/*.hex', '**/*.bin', '**/*.axf', '**/*.map']
CANDIDATES = dict(cmake=('cmake',), make=('make', 'mingw32-make'), ninja=('ninja',),
                  platformio=('pio', 'platformio'), cubeide=('stm32cubeide',), keil=('UV4.exe',))


def build_plan(operation='inspect', parameters=None, base_dir=None):
    """Resolve static recipe inputs and commands without running the toolchain."""
    p = dict(parameters or {})
    allowed = {'backend', 'executable', 'project_dir', 'build_dir', 'target', 'config', 'jobs',
               'configure', 'configure_args', 'project_file', 'timeout', 'artifact_patterns'}
    if set(p) - allowed or operation not in ('inspect', 'run'):
        raise ValueError('未知构建操作/参数')
    backend = p.get('backend', 'cmake')
    if backend not in BACKENDS:
        raise ValueError('未知构建后端')
    for key in ('project_dir', 'build_dir'):
        if key in p and (not isinstance(p[key], str) or not p[key].strip()):
            raise ValueError(key + ' 须为非空路径文本')
    root = resolve_path(p.get('project_dir', '.'), base_dir)
    if not root.is_dir():
        raise ValueError('工程目录不存在')
    out = resolve_path(p.get('build_dir', 'build'), root)
    jobs = p.get('jobs', 4)
    if type(jobs) is not int or not 1 <= jobs <= 64:
        raise ValueError('并行任务须为 1–64')
    target, config = p.get('target', ''), p.get('config', 'Debug')
    if any(not isinstance(v, str) or '\x00' in v or '\n' in v for v in (target, config)):
        raise ValueError('target/config 须为单行文本')
    arguments = p.get('configure_args', [])
    if not isinstance(arguments, list) or len(arguments) > 64 or any(not isinstance(v, str) or '\x00' in v for v in arguments):
        raise ValueError('configure_args 须为最多 64 项参数数组')
    if type(p.get('configure', False)) is not bool:
        raise ValueError('configure 须为布尔值')
    patterns = p.get('artifact_patterns', ARTIFACT_PATTERNS)
    if not isinstance(patterns, list) or not 1 <= len(patterns) <= 16 or any(not isinstance(v, str) or not v or Path(v).is_absolute() or '..' in Path(v).parts for v in patterns):
        raise ValueError('产物模式须为构建目录内的相对模式')
    try:
        tool = executable(p.get('executable', ''), CANDIDATES[backend], base_dir)
        missing = None
    except ValueError as exc:
        tool, missing = p.get('executable') or CANDIDATES[backend][0], str(exc)
    commands = []
    if backend == 'cmake':
        if p.get('configure'):
            commands.append([tool, '-S', str(root), '-B', str(out),
                             *(['-DCMAKE_BUILD_TYPE=' + config] if config else []), *arguments])
        command = [tool, '--build', str(out), '--parallel', str(jobs), '--config', config]
        if target:
            command += ['--target', target]
    elif backend == 'make':
        command = [tool, '-C', str(root), '-j', str(jobs)] + ([target] if target else [])
    elif backend == 'ninja':
        command = [tool, '-C', str(out), '-j', str(jobs)] + ([target] if target else [])
    elif backend == 'platformio':
        command = [tool, 'run', '--project-dir', str(root), '--jobs', str(jobs)]
        if target:
            command += ['--environment', target]
    elif backend == 'cubeide':
        command = [tool, '-nosplash', '--launcher.suppressErrors', '-application',
                   'org.eclipse.cdt.managedbuilder.core.headlessbuild', '-data', str(out / '.workspace'),
                   '-import', str(root), '-build', target or (root.name + '/' + config)]
    else:
        if not p.get('project_file'):
            raise ValueError('Keil 须选择 .uvproj/.uvprojx 文件')
        project = resolve_path(p['project_file'], root)
        if not project.is_file() or project.suffix.lower() not in ('.uvproj', '.uvprojx'):
            raise ValueError('Keil 工程文件不存在或格式不受支持')
        command = [tool, '-b', str(project)] + (['-t', target] if target else [])
    commands.append(command)
    return dict(backend=backend, project_dir=str(root), build_dir=str(out), commands=commands,
                available=missing is None, missing=missing, artifacts=[])


def build(operation='inspect', parameters=None, base_dir=None, log_dir=None, cancel=None, register=None, logger=None):
    p = dict(parameters or {})
    result = build_plan(operation, p, base_dir)
    if operation == 'inspect':
        return result
    if result['missing']:
        raise ValueError(result['missing'])
    root = Path(result['project_dir'])
    from aibox.core.debug_tools import ResourceLease
    key = str(root).casefold() if os.name == 'nt' else str(root)
    with ResourceLease('build:' + key):
        return _run_build(p, result, log_dir, cancel, register, logger)


def _run_build(p, result, log_dir, cancel, register, logger):
    root, out = Path(result['project_dir']), Path(result['build_dir'])
    backend, commands = result['backend'], result['commands']
    patterns = p.get('artifact_patterns', ARTIFACT_PATTERNS)
    timeout = p.get('timeout', 600)
    if type(timeout) not in (int, float) or not 1 <= timeout <= 7200:
        raise ValueError('构建超时须为 1–7200 秒')
    started = time.monotonic()
    wall_started = time.time()
    directory = resolve_path(log_dir or 'logs') / ('build-' + uuid.uuid4().hex)
    directory.mkdir(parents=True)
    result['steps'] = []
    for index, command in enumerate(commands):
        cancelled(cancel)
        remaining = timeout - (time.monotonic() - started)
        if remaining < .05:
            result['status'] = 'timeout'
            return result
        keil_log = directory / 'keil.txt'
        if backend == 'keil':
            command = command + ['-o', str(keil_log)]
        step = run_process(command, cwd=root, timeout=remaining, cancel=cancel, register=register,
                           log_path=directory / f'{index}.log', logger=logger)
        if backend == 'keil':
            if keil_log.exists():
                with keil_log.open('rb') as stream:
                    raw = stream.read(65536)
                step['keil_log'] = str(keil_log)
                step['output'] += raw.decode('utf-16' if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8', errors='replace')
            if step['returncode'] == 1 and step['status'] == 'failed':
                step['status'] = 'passed'  # UV4: 0=no warnings, 1=warnings, >=2=errors.
        result['steps'].append(step)
        result['status'] = step['status']
        if step['status'] != 'passed':
            break
    output = '\n'.join(s['output'] for s in result['steps'])
    pattern = re.compile(r'^(.+?):(\d+)(?::(\d+))?:\s*(fatal error|error|warning|note):\s*(.*)$', re.M)
    result['diagnostics'] = [dict(file=m[1], line=int(m[2]), column=int(m[3]) if m[3] else None,
                                  severity=m[4], message=m[5]) for m in list(pattern.finditer(output))[:200]]
    windows_pattern = re.compile(r'^(.+?)\((\d+)(?:,(\d+))?\):\s*(fatal error|error|warning|note)(?:\s+[A-Za-z]\d+)?:\s*(.*)$', re.M)
    result['diagnostics'] += [dict(file=m[1], line=int(m[2]), column=int(m[3]) if m[3] else None,
                                   severity=m[4], message=m[5]) for m in list(windows_pattern.finditer(output))[:200]]
    if result['status'] == 'passed' and any(d['severity'] in ('error', 'fatal error') for d in result['diagnostics']):
        result['status'] = 'failed'
        result['failure_reason'] = '构建进程退出但编译诊断仍含错误，未接受旧产物'
    if result['status'] == 'passed' and out.is_dir():
        seen = set()
        for pattern in patterns:
            for candidate in out.glob(pattern):
                cancelled(cancel)
                if time.monotonic() - started > timeout:
                    result['artifact_scan_truncated'] = True
                    break
                path = candidate.resolve()
                if out not in path.parents or not path.is_file() or path in seen:
                    continue
                seen.add(path)
                if len(seen) > 64:
                    result['artifact_scan_truncated'] = True
                    break
                value = fingerprint(path, cancel)
                value['kind'] = path.suffix.lower().lstrip('.')
                value['modified_during_build'] = path.stat().st_mtime >= wall_started
                result['artifacts'].append(value)
            if result.get('artifact_scan_truncated'):
                break
    from aibox.core.firmware_library import archive_build
    archive_build(result, cancel)
    result['artifacts'].sort(key=lambda item: item['path'])
    result['outputs'] = {kind: [item['path'] for item in result['artifacts'] if item['kind'] == kind] for kind in ('elf','axf','bin','hex','map')}
    result['elapsed_ms'] = (time.monotonic() - started) * 1000
    return result
