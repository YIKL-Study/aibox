"""Create declarative board tasks and bind a flash to exactly one fresh artifact."""
from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from aibox.core.board_profiles import validate_board
from aibox.core.process_tools import cancelled, fingerprint, resolve_path


def workflow(profile):
    from aibox.core.automation import validate_task
    settings = profile['settings']
    config = validate_board(profile.get('board_config', {}))
    build = deepcopy(settings.get('stm32', {}).get('build', {}))
    verify = config.get('verify', {})
    port = settings.get('port')
    if not build.get('project_dir') or not config.get('firmware') or not config.get('flash'):
        raise ValueError('请先在档案中配置 STM32 构建目录、固件产物和烧录方式')
    if not port or not verify.get('boot') or not verify.get('command'):
        raise ValueError('需要串口、启动标志、版本查询命令和版本标志')
    try:
        args = json.loads(build.get('configure_args') or '[]')
    except (ValueError, TypeError) as exc:
        raise ValueError('构建 configure_args 须为 JSON 字符串数组') from exc
    if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
        raise ValueError('构建 configure_args 须为 JSON 字符串数组')
    build['configure_args'] = args
    connection = dict(port=port, baud=settings.get('baud', 115200))
    if 'usb' in config:
        connection['usb'] = config['usb']
    timeout = verify.get('timeout', 10)
    flash = config['flash']
    serial_params = deepcopy(settings.get('serial_params') or {})
    match = verify.get('match', 'line')
    ending = verify.get('ending', 'crlf')
    suffix = dict(crlf=True) if ending == 'crlf' else dict(ending=ending)
    monitor = dict(expect=verify['boot'], timeout=timeout, reset=flash['backend'] == 'daplink',
                   serial_params=serial_params, match=match)
    steps = [
        dict(id='build', type='build', params=dict(operation='run', parameters=build,
                                                    artifact=config['firmware'])),
        dict(id='flash', type='flash', params=dict(**flash, **connection,
                                                   firmware_from='build', startup=monitor)),
        dict(id='boot', type='assert', params=dict(source='flash.startup.expected_found',
                                                   op='eq', value=True)),
        dict(id='version', type='serial', params=dict(**connection, text=verify['command'],
                                                      after='boot', expect=verify['expect'], timeout=timeout,
                                                      serial_params=deepcopy(serial_params), match=match, **suffix)),
    ]
    duration = build.get('timeout', 600) + flash.get('timeout', 300) + 2 * timeout + 30
    return validate_task(dict(version=1, name=profile['name'] + ' · 编译与启动验证',
                              timeout_s=duration, steps=steps), allow_bindings=False)


def validate_startup(params):
    from aibox.core.serial_params import validate_serial
    startup = params.get('startup')
    if not isinstance(startup, dict) or set(startup) - {'match', 'serial_params'} != {'expect', 'reset', 'timeout'}:
        raise ValueError('启动验证需要 expect、reset 和 timeout')
    if type(startup['reset']) is not bool or startup['reset'] != (params.get('backend') == 'daplink'):
        raise ValueError('DAPLink 启动验证须明确请求复位，串口 Boot 不支持探头复位')
    if not isinstance(startup['expect'], str) or not startup['expect'].strip():
        raise ValueError('启动标志不能为空')
    validate_serial(dict(port=params.get('port'), baud=params.get('baud', 115200),
                         expect=startup['expect'], timeout=startup['timeout'],
                         serial_params=startup.get('serial_params', {}),
                         match=startup.get('match', 'contains')), allow_bindings=False)


def _identity(path):
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_ino, stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns


def before_build(params, base_dir):
    spec = params.setdefault('parameters', {})
    root = resolve_path(spec.get('project_dir', '.'), base_dir)
    out = resolve_path(spec.get('build_dir', 'build'), root)
    relative = validate_board({'firmware': params['artifact']})['firmware']
    target = out / relative
    if target.resolve() != target:
        raise ValueError('固件产物不能指向链接或构建目录以外的位置')
    # Restrict artifact discovery to the declared file, regardless of other build outputs.
    spec['artifact_patterns'] = [relative]
    return target, _identity(target)


def accept_output(result, before, cancel):
    target, old = before
    matches = [item for item in result.get('artifacts', []) if Path(item['path']) == target]
    if (result.get('status') != 'passed' or len(matches) != 1 or
            not matches[0].get('modified_during_build') or target.resolve() != target or
            _identity(target) == old):
        raise ValueError('构建未生成指定的新固件，已停止烧录。请确认产物路径或完整重新构建')
    current = fingerprint(target, cancel)
    if not current['size'] or any(current[key] != matches[0].get(key) for key in ('sha256', 'mtime_ns', 'size')):
        raise ValueError('本次构建的固件为空或校验信息不一致，已停止烧录')
    return current


@contextmanager
def verified_copy(artifact, cancel):
    """Stage only checked bytes. Later edits to the build directory cannot change the write."""
    source = Path(artifact['path'])
    if source.resolve() != source or fingerprint(source, cancel) != artifact:
        raise ValueError('构建后固件已变化，拒绝烧录')
    with TemporaryDirectory(prefix='aibox-verified-') as temp:
        stage = Path(temp) / source.name
        with source.open('rb') as src, stage.open('xb') as dst:
            remaining = artifact['size']
            while remaining:
                cancelled(cancel)
                data = src.read(min(remaining, 65536))
                if not data:
                    raise ValueError('复制固件时源文件已缩短')
                dst.write(data)
                remaining -= len(data)
            if src.read(1):
                raise ValueError('复制固件时源文件已增长')
        if fingerprint(stage, cancel)['sha256'] != artifact['sha256']:
            raise ValueError('烧录副本与编译产物不一致')
        cancelled(cancel)
        yield str(stage)
