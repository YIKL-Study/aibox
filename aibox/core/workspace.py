"""版本化工程文件及配置分层。工程内路径以工程文件目录解析。"""
import copy
import json
import os
import shutil
import tempfile
from pathlib import Path

FORMAT = 'aibox-project'
VERSION = 1
PROJECT_KEYS = {'port', 'baud', 'serial_params', 'alert_rules', 'clean', 'quick_buttons', 'send_history', 'flash', 'firmware_tools', 'modbus', 'esp', 'network_tools', 'resources', 'automation', 'ble', 'lora', 'can', 'protocol', 'codec', 'debug', 'production', 'terminal', 'dual_serial', 'device_panel', 'stm32', 'linux'}
PROJECT_UI = {'crlf', 'checksum', 'send_mode', 'at_mode', 'alert_popup', 'popup_debounce', 'popup_trigger',
              'forward_mode', 'forward_addr', 'assist_mode', 'assist_addr', 'assist_hex', 'plot_pattern',
              'frame_enable', 'frame_header', 'frame_len_off', 'frame_len_size', 'frame_crc', 'frame_fields',
              'filter_mode', 'filter_include', 'filter_exclude', 'auto_reconnect'}


class MemoryStore:
    def __init__(self, value=None):
        self.value = copy.deepcopy(value or {})

    def load(self):
        return copy.deepcopy(self.value)

    def save(self, data):
        self.value = copy.deepcopy(data)


def project_values(settings):
    result = {key: copy.deepcopy(value) for key, value in settings.items() if key in PROJECT_KEYS}
    ui = settings.get('ui', {})
    if isinstance(ui, dict):
        result['ui'] = {key: copy.deepcopy(value) for key, value in ui.items() if key in PROJECT_UI}
    return result


def merge_settings(original, updates):
    result = copy.deepcopy(original)
    for key, value in updates.items():
        if key != 'device_panel' and isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = merge_settings(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def validate_settings(settings):
    if not isinstance(settings, dict):
        raise ValueError('工程 settings 必须为对象')
    for key in ('serial_params', 'ui', 'clean', 'flash', 'firmware_tools', 'modbus', 'esp', 'network_tools', 'resources', 'automation', 'ble', 'lora', 'can', 'protocol', 'codec', 'debug', 'production', 'terminal', 'dual_serial', 'device_panel', 'stm32', 'linux'):
        if key in settings and not isinstance(settings[key], dict):
            raise ValueError('%s 必须为对象' % key)
    for key in ('quick_buttons', 'send_history'):
        if key in settings and (not isinstance(settings[key], list) or not all(isinstance(v, str) for v in settings[key])):
            raise ValueError('%s 必须为文本数组' % key)
    if 'alert_rules' in settings:
        if not isinstance(settings['alert_rules'], list):
            raise ValueError('告警规则必须为数组')
        for rule in settings['alert_rules']:
            if not isinstance(rule, str) and not (isinstance(rule, dict) and isinstance(rule.get('pattern'), str) and isinstance(rule.get('color', '#C0392B'), str)):
                raise ValueError('告警规则格式错误')
    if 'port' in settings and not isinstance(settings['port'], str):
        raise ValueError('端口必须为文本')
    if 'baud' in settings and (type(settings['baud']) is not int or not 0 < settings['baud'] <= 10000000):
        raise ValueError('波特率须为 1–10000000 的整数')
    ui = settings.get('ui', {})
    int_fields = {'popup_debounce': (1, 300), 'frame_len_off': (0, 1024)}
    for key, (low, high) in int_fields.items():
        if key in ui and (type(ui[key]) is not int or not low <= ui[key] <= high):
            raise ValueError('%s 参数超出范围' % key)
    filter_lists = {'filter_include', 'filter_exclude'}
    for key in filter_lists:
        if key in ui and (not isinstance(ui[key], list) or not all(isinstance(term, str) for term in ui[key])):
            raise ValueError('%s 必须为文本数组' % key)
    bool_fields = {'at_mode', 'alert_popup', 'assist_hex', 'frame_enable', 'auto_reconnect'}
    for key in PROJECT_UI - bool_fields - set(int_fields) - filter_lists:
        if key in ui and not isinstance(ui[key], str):
            raise ValueError('%s 必须为文本' % key)
    choices = {
        'crlf': ('不加', '\\r\\n', '\\n'), 'checksum': ('无', 'CRC16-Modbus', '累加和8', 'XOR8'),
        'send_mode': ('文本', 'HEX'), 'forward_mode': ('关闭', 'TCP客户端', 'TCP服务器', 'UDP'),
        'assist_mode': ('TCP客户端', 'TCP服务器', 'UDP'), 'frame_len_size': ('1', '2'),
        'frame_crc': ('无', '累加和8', 'CRC16-Modbus'), 'filter_mode': ('原文', 'HEX'),
    }
    for key, options in choices.items():
        if key in ui and ui[key] not in options:
            raise ValueError('%s 选项不受支持' % key)
    for key in bool_fields:
        if key in ui and not (isinstance(ui[key], bool) or type(ui[key]) is int and ui[key] in (0, 1)):
            raise ValueError('%s 须为布尔值' % key)
    for key, options in {'databits': ('7', '8'), 'stopbits': ('1', '1.5', '2'), 'parity': ('None', 'Even', 'Odd')}.items():
        if key in settings.get('serial_params', {}) and str(settings['serial_params'][key]) not in options:
            raise ValueError('串口参数 %s 不受支持' % key)
    for key in ('keep_days', 'total_mb'):
        value = settings.get('clean', {}).get(key, 0)
        maximum = 3650 if key == 'keep_days' else 102400
        if type(value) is not int or not 0 <= value <= maximum:
            raise ValueError('日志清理参数非法')
    if 'device_panel' in settings and settings['device_panel'] != {}:
        from aibox.core.device_panel import Panel
        Panel(settings['device_panel'])
    for field, value in settings.get('flash', {}).items():
        if field in ('frequency', 'base') and value != '':
            from aibox.flash.preflight import validate_options
            validate_options(**{field: value})
            continue
        if not isinstance(value, str):
            raise ValueError('烧录配置必须为文本')
    if settings.get('flash', {}).get('boot_protocol', 'ymodem') not in ('ymodem', 'xmodem'):
        raise ValueError('串口 Boot 协议不受支持')
    sources = settings.get('firmware_tools', {}).get('sources', [])
    if not isinstance(sources, list) or not all(isinstance(pair, list) and len(pair) == 2 and all(isinstance(v, str) for v in pair) for pair in sources):
        raise ValueError('固件文件列表格式错误')
    codec=settings.get('codec',{})
    for key in ('data','document','format'):
        if key in codec and not isinstance(codec[key],str):raise ValueError('codec.'+key+' 须为文本')
    for key in ('sequence','plain'):
        if key in codec and type(codec[key]) is not bool:raise ValueError('codec.'+key+' 须为布尔值')
    if codec.get('format','matter') not in ('matter','cbor'):raise ValueError('未知 codec 格式')
    from aibox.core.stm32_tools import validate_development_settings
    validate_development_settings(settings.get('stm32',{}))
    from aibox.core.linux_tools import validate_settings as validate_linux
    validate_linux(settings.get('linux',{}))
    terminal=settings.get('terminal',{})
    for key,options in [('encoding',('utf-8','gb18030','latin-1')),('enter',('CR','LF','CRLF')),('backspace',('DEL','BS'))]:
        if key in terminal and terminal[key] not in options:raise ValueError('terminal.'+key+' 选项非法')
    if 'font_size' in terminal and (type(terminal['font_size']) is not int or not 8<=terminal['font_size']<=28):raise ValueError('终端字号须为 8–28')
    for key in ('local_echo','auto_size'):
        if key in terminal and type(terminal[key]) is not bool:raise ValueError('terminal.'+key+' 须为布尔值')
    dual_serial = settings.get('dual_serial', {})
    if set(dual_serial) - {'a', 'b'}:
        raise ValueError('双串口配置只接受 A、B 两路')
    for lane in dual_serial.values():
        if not isinstance(lane, dict) or set(lane) - {'port', 'baud', 'mode', 'ending'}:
            raise ValueError('双串口配置有未知字段')
        if not isinstance(lane.get('port', ''), str):
            raise ValueError('双串口端口须为文本')
        baud = lane.get('baud', 115200)
        if type(baud) is not int or not 0 < baud <= 10000000:
            raise ValueError('双串口波特率须为 1–10000000 的整数')
        if lane.get('mode', '文本') not in ('文本', 'HEX') or lane.get('ending', '不加行尾') not in ('不加行尾', 'CRLF', 'LF'):
            raise ValueError('双串口发送格式或行尾选项非法')
    debug=settings.get('debug',{})
    if debug.get('selected','scpi') not in ('scpi','rtt','itm'):raise ValueError('未知 debug 格式')
    if 'parameters' in debug and (not isinstance(debug['parameters'],dict) or any(k not in ('scpi','rtt','itm') or not isinstance(v,str) for k,v in debug['parameters'].items())):raise ValueError('debug.parameters 须为各操作的 JSON 文本映射')
    production=settings.get('production',{})
    for key in ('name','version','files','manifest','report_dir','task'):
        if key in production and not isinstance(production[key],str):raise ValueError('production.'+key+' 须为文本')
    return copy.deepcopy(settings)


def _paths(settings, root, relative):
    settings = copy.deepcopy(settings)

    def convert(value, base=None):
        base = root if base is None else base
        if not value:
            return value
        if not isinstance(value, str):
            raise ValueError('文件路径必须为文本')
        if value.startswith(('@device.','@image.','@unit.','@release.')):
            return value  # Declarative task bindings resolve before task execution.
        path = Path(value)
        if not path.is_absolute():
            path = base / path
        path = path.resolve()
        if relative:
            try:
                return Path(os.path.relpath(path, base)).as_posix()
            except ValueError:  # Windows 跨盘符引用保留绝对路径。
                return str(path)
        return str(path)

    flash = settings.get('flash', {})
    for key in ('boot_firmware', 'probe_firmware', 'pack'):
        if key in flash:
            flash[key] = convert(flash[key])
    tools = settings.get('firmware_tools', {})
    if 'sources' in tools:
        tools['sources'] = [[convert(path), base] for path, base in tools['sources']]
    if 'output' in tools:
        tools['output'] = convert(tools['output'])
    esp = settings.get('esp', {})
    if 'files' in esp:
        if not isinstance(esp['files'], list) or not all(isinstance(pair, list) and len(pair) == 2 and all(isinstance(value, str) for value in pair) for pair in esp['files']):
            raise ValueError('ESP 固件列表格式错误')
        esp['files'] = [[offset, convert(path)] for offset, path in esp['files']]
    network = settings.get('network_tools', {})
    for section, keys in (('http', ('upload', 'ca')), ('mqtt', ('ca',))):
        values = network.get(section, {}) if isinstance(network, dict) else {}
        if isinstance(values, dict):
            for key in keys:
                if key in values: values[key] = convert(values[key])
    resources = settings.get('resources', {})
    if isinstance(resources, dict):
        if 'output' in resources: resources['output'] = convert(resources['output'])
        image = resources.get('image', {})
        if isinstance(image, dict) and 'source' in image: image['source'] = convert(image['source'])
        font = resources.get('font', {})
        if isinstance(font, dict) and isinstance(font.get('fonts'), str): font['fonts'] = '\n'.join(convert(value) for value in font['fonts'].splitlines() if value.strip())
    protocol = settings.get('protocol', {})
    production=settings.get('production',{})
    for key in ('manifest','report_dir'):
        if production.get(key):production[key]=convert(production[key])
    if isinstance(production.get('files'),str):
        try:
            items=json.loads(production['files'])
            if isinstance(items,list):
                for item in items:
                    if isinstance(item,dict) and item.get('path'):item['path']=convert(item['path'])
                production['files']=json.dumps(items,ensure_ascii=False)
        except (ValueError,TypeError):pass
    if isinstance(production.get('task'),str):
        production['task']=_paths({'automation':{'document':production['task']}},root,relative)['automation']['document']
    development=settings.get('stm32',{})
    linux=settings.get('linux',{})
    for key in ('known_hosts','key_filename'):
        if linux.get('connection',{}).get(key):linux['connection'][key]=convert(linux['connection'][key])
    for key in ('local_file','local_dir'):
        if linux.get(key):linux[key]=convert(linux[key])
    artifacts = development.get('artifacts', {})
    if artifacts.get('directory'):
        artifacts['directory'] = convert(artifacts['directory'])
    build=development.get('build',{})
    build_root=(root/str(build.get('project_dir') or '.')).resolve()
    if build.get('project_dir'):build['project_dir']=convert(build['project_dir'])
    for key in ('build_dir','project_file'):
        if build.get(key):build[key]=convert(build[key],build_root)
    for section,key in [('build','executable'),('crash','addr2line'),('gdb','gdb')]:
        value=development.get(section,{}).get(key,'')
        if value and (Path(value).is_absolute() or '/' in value or '\\' in value):development[section][key]=convert(value)
    for section in ('crash','gdb'):
        if development.get(section,{}).get('elf'):development[section]['elf']=convert(development[section]['elf'])
    snapshot=development.get('snapshot',{})
    if snapshot.get('files'):snapshot['files']=';'.join(convert(v.strip()) for v in snapshot['files'].split(';') if v.strip())
    debug=settings.get('debug',{})
    if isinstance(debug.get('parameters'),dict) and isinstance(debug['parameters'].get('itm'),str):
        try:
            params=json.loads(debug['parameters']['itm'])
            if isinstance(params,dict) and params.get('path'):
                params['path']=convert(params['path']);debug['parameters']['itm']=json.dumps(params,ensure_ascii=False)
        except (ValueError,TypeError):pass
    if isinstance(protocol, dict):
        for key in ('template_path','record_path'):
            if key in protocol: protocol[key] = convert(protocol[key])
    can = settings.get('can', {})
    if isinstance(can, dict):
        for key in ('dbc_path', 'log_path'):
            if key in can: can[key] = convert(can[key])
    automation = settings.get('automation', {})
    if isinstance(automation, dict):
        task_path=automation.get('task_path')
        task_root=(root/str(task_path)).resolve().parent if task_path else root
        task_convert=lambda value: convert(value,task_root)
        for key in ('task_path', 'report_path'):
            if key in automation: automation[key] = convert(automation[key])
        if isinstance(automation.get('document'),str):
            try:
                document=json.loads(automation['document'])
                if isinstance(document,dict):
                    if document.get('report'):document['report']=task_convert(document['report'])
                    for step in document.get('steps',[]):
                        if not isinstance(step,dict):continue
                        params=step.get('params',{})
                        if not isinstance(params,dict):continue
                        if step.get('type')=='gdb' and params.get('elf'):params['elf']=task_convert(params['elf'])
                        if step.get('type')=='linux':
                            for key in ('known_hosts','key_filename'):
                                if params.get('connection',{}).get(key):params['connection'][key]=task_convert(params['connection'][key])
                            for operation in params.get('operations',[]):
                                values=operation.get('parameters',{})
                                if operation.get('operation') in ('upload','download') and values.get('local'):values['local']=task_convert(values['local'])
                        if step.get('type')=='gdb' and params.get('gdb'):
                            tool=params['gdb']
                            if Path(tool).is_absolute() or '/' in tool or '\\' in tool:params['gdb']=task_convert(tool)
                        if step.get('type') in ('build','crash','context') and isinstance(params.get('parameters'),dict):
                            values=params['parameters']
                            for key in ('executable','addr2line'):
                                tool=values.get(key,'')
                                if tool and (Path(tool).is_absolute() or '/' in tool or '\\' in tool):values[key]=task_convert(tool)
                            if step['type']=='build':
                                project_base=(task_root/str(values.get('project_dir') or '.')).resolve()
                                if values.get('project_dir'):values['project_dir']=task_convert(values['project_dir'])
                                for key in ('build_dir','project_file'):
                                    if values.get(key):values[key]=convert(values[key],project_base)
                            if step['type']=='crash' and values.get('elf'):values['elf']=task_convert(values['elf'])
                            if step['type']=='context':
                                if values.get('files'):values['files']=[task_convert(v) for v in values['files']]
                                if values.get('output'):values['output']=task_convert(values['output'])
                        if step.get('type') == 'monitor' and params.get('input'):
                            params['input'] = task_convert(params['input'])
                        if step.get('type')=='esp' and isinstance(params.get('files'),list):
                            params['files']=[[offset,task_convert(path)] for offset,path in params['files']]
                        if step.get('type')=='flash' and params.get('firmware_path'):params['firmware_path']=task_convert(params['firmware_path'])
                        if step.get('type')=='production':
                            for key in ('manifest','report_dir'):
                                if params.get(key):params[key]=task_convert(params[key])
                            if isinstance(params.get('document'),dict):
                                params['document']=json.loads(_paths({'automation':{'document':json.dumps(params['document'])}},task_root,relative)['automation']['document'])
                        if step.get('type')=='protocol' and isinstance(params.get('parameters'),dict):
                            for key in ('path','template_path'):
                                if params['parameters'].get(key):params['parameters'][key]=task_convert(params['parameters'][key])
                        if step.get('type')=='debug' and params.get('operation')=='itm' and isinstance(params.get('parameters'),dict):
                            if params['parameters'].get('path'):params['parameters']['path']=task_convert(params['parameters']['path'])
                        if step.get('type')=='codec' and isinstance(params.get('parameters'),dict):
                            if params['parameters'].get('path'):params['parameters']['path']=task_convert(params['parameters']['path'])
                        if step.get('type')=='can' and isinstance(params.get('parameters'),dict):
                            for key in ('path','dbc_path'):
                                if params['parameters'].get(key):params['parameters'][key]=task_convert(params['parameters'][key])
                        if step.get('type') in ('http','mqtt_publish'):
                            for key in ('upload','ca_file'):
                                if params.get(key):params[key]=task_convert(params[key])
                    automation['document']=json.dumps(document,ensure_ascii=False,indent=2)
            except (ValueError,TypeError,KeyError):pass  # 尚未完成的编辑草稿仍可保存。
    return settings


def resolve_settings_paths(settings, root):
    return _paths(settings, Path(root).resolve(), False)


def write_json(path, data, new=False):
    path = Path(path)
    if new and path.exists():
        raise ValueError('目标文件已存在，请选择新文件')
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not path.with_suffix(path.suffix + '.bak').exists():
        shutil.copy2(path, path.with_suffix(path.suffix + '.bak'))
    fd, temporary = tempfile.mkstemp(prefix='.project-', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        if new:
            # 排他创建；兼容不支持硬链接的文件系统。
            created = False
            try:
                with path.open('x', encoding='utf-8') as target:
                    created = True
                    with open(temporary, encoding='utf-8') as source:
                        target.write(source.read())
            except BaseException:
                if created:
                    path.unlink(missing_ok=True)
                raise
        else:
            os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


class Project:
    def __init__(self, path, data):
        self.path = Path(path).resolve()
        if not isinstance(data, dict) or data.get('format') not in (FORMAT, 'aiserial-project') or type(data.get('version')) is not int or data['version'] != VERSION:
            raise ValueError('不是支持的工程文件，或工程版本不受支持')
        if not isinstance(data.get('name'), str) or not data['name'].strip():
            raise ValueError('工程名称不能为空')
        if not isinstance(data.get('log_dir'), str) or not data['log_dir'].strip():
            raise ValueError('工程日志目录不能为空')
        validate_settings(data.get('settings', {}))
        if 'devices' in data:
            from aibox.core.device_profiles import validate_catalog
            validate_catalog(data['devices'])
        self.data = copy.deepcopy(data)

    @property
    def name(self):
        return self.data['name']

    @property
    def log_dir(self):
        return (self.path.parent / self.data['log_dir']).resolve()

    def settings(self):
        return _paths(self.data.get('settings', {}), self.path.parent, False)

    def save(self, settings):
        validate_settings(project_values(settings))
        data = copy.deepcopy(self.data)
        values = project_values(settings)
        data['settings'] = _paths(merge_settings(data.get('settings', {}), values), self.path.parent, True)
        write_json(self.path, data)
        self.data = data

    @classmethod
    def open(cls, path):
        with Path(path).open(encoding='utf-8') as stream:
            return cls(path, json.load(stream))

    @classmethod
    def create(cls, path, name, settings):
        path = Path(path).resolve()
        if not isinstance(settings, dict):
            raise ValueError('工程配置必须为对象')
        values = validate_settings(project_values(resolve_settings_paths(settings, Path.cwd())))
        project = cls(path, dict(format=FORMAT, version=VERSION, name=name,
                                log_dir='logs/' + path.stem, settings=_paths(values, path.parent, True)))
        write_json(path, project.data, new=True)
        return project

    def export(self, path, settings=None):
        target = Path(path).resolve()
        data = copy.deepcopy(self.data)
        values = self.settings()
        if settings is not None:
            validate_settings(project_values(settings))
            values = merge_settings(values, resolve_settings_paths(project_values(settings), self.path.parent))
        data['settings'] = _paths(values, target.parent, True)
        if 'devices' in data:
            from aibox.core.device_profiles import exported_catalog
            data['devices']=exported_catalog(data['devices'],self.path.parent,target.parent)
        from aibox.core.network_tools import redact, safe_payload, safe_url
        data['settings'] = redact(data['settings'])
        network = data['settings'].get('network_tools', {})
        if isinstance(network, dict):
            http = network.get('http', {})
            if isinstance(http, dict):
                if 'body' in http: http['body'] = safe_payload(http['body'])
                if 'url' in http: http['url'] = safe_url(http['url'])
            mqtt = network.get('mqtt', {})
            if isinstance(mqtt, dict): mqtt.pop('username', None)
        automation=data['settings'].get('automation',{})
        if isinstance(automation,dict) and isinstance(automation.get('document'),str):
            try:
                from aibox.core.automation import task_settings
                automation['document']=json.dumps(task_settings(json.loads(automation['document'])),ensure_ascii=False,indent=2)
            except ValueError:pass
        try:
            data['log_dir'] = Path(os.path.relpath(self.log_dir, target.parent)).as_posix()
        except ValueError:
            data['log_dir'] = str(self.log_dir)
        write_json(target, data, new=True)
        return Project(target, data)


class ProjectStore:
    def __init__(self, project, global_store, defaults):
        self.project, self.global_store = project, global_store
        self.defaults = project_values(defaults)

    def load(self):
        global_values = self.global_store.load()
        values = project_values(self.project.settings())
        project_settings = merge_settings(self.defaults, values)
        result = {**global_values, **project_settings}
        result['ui'] = {**global_values.get('ui', {}), **project_settings.get('ui', {})}
        return result

    def save(self, data):
        self.project.save(data)
        original = self.global_store.load()
        preferences = {key: value for key, value in data.items() if key not in PROJECT_KEYS and key != 'ui'}
        preferences['ui'] = {**original.get('ui', {}), **{key: value for key, value in data.get('ui', {}).items() if key not in PROJECT_UI}}
        self.global_store.save({**original, **preferences})
