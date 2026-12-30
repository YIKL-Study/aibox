"""Project-local device checkpoints. File operations never open hardware."""
import copy
import json
import os
import re
import uuid
from contextlib import contextmanager
from pathlib import Path

from aibox.core.board_profiles import confirm_port, scan, validate_board

FORMAT='aibox-device'
MAX_BYTES=2*1024**2
KEYS={'port','baud','serial_params','flash','esp','ble','modbus','lora','can','protocol','codec','debug','production','terminal','stm32','linux','automation','quick_buttons','send_history'}
UI_KEYS={'crlf','checksum','send_mode','at_mode','plot_pattern','frame_enable','frame_header','frame_len_off','frame_len_size','frame_crc','frame_fields'}
EMPTY={'version':1,'active':None,'profiles':[]}
OPERATIONS=('list','inspect','check','save','import','export','remove','select','task','scan','workflow')


def text(value,name,maximum,empty=True):
    if not isinstance(value,str) or len(value)>maximum or not empty and not value.strip():raise ValueError(f'{name} 须为文本，最多 {maximum} 字符')
    return value


def device_values(settings):
    from aibox.core.workspace import validate_settings
    from aibox.core.network_tools import redact
    from aibox.core.automation import report_data, task_settings
    if not isinstance(settings,dict):raise ValueError('设备 settings 须为对象')
    values={k:copy.deepcopy(v) for k,v in settings.items() if k in KEYS}
    if not isinstance(settings.get('ui',{}),dict):raise ValueError('ui 须为对象')
    values['ui']={k:copy.deepcopy(v) for k,v in settings.get('ui',{}).items() if k in UI_KEYS}
    validate_settings(values)
    for section,key in [('can','log_path'),('protocol','record_path'),('automation','report_path')]:
        if section in values:values[section].pop(key,None)
    automation=values.get('automation',{})
    if automation.get('document'):
        try:automation['document']=json.dumps(task_settings(json.loads(automation['document'])),ensure_ascii=False,indent=2)
        except ValueError:raise ValueError('请先修正调试任务 JSON，再保存设备档案') from None
    for key in ('build','template','airtime'):
        value=values.get('lora',{}).get(key)
        if value:
            try:values['lora'][key]=json.dumps(report_data(json.loads(value)),ensure_ascii=False,indent=2)
            except ValueError:raise ValueError('请先修正 LoRa '+key+' JSON，再保存设备档案') from None
    return redact(values)


def validate_profile(value):
    from aibox.core.workspace import validate_settings
    if not isinstance(value,dict) or set(value)-{'format','version','id','name','board','notes','settings','board_config'}:raise ValueError('设备档案包含未知字段')
    if value.get('format')!=FORMAT or type(value.get('version')) is not int or value['version']!=1:raise ValueError('设备档案格式/版本不受支持')
    if not isinstance(value.get('id'),str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,63}',value['id']):raise ValueError('设备 id 须为字母开头的 1–64 位标识符')
    text(value.get('name'),'name',128,False);text(value.get('board',''),'board',256);text(value.get('notes',''),'notes',4096)
    settings=value.get('settings',{})
    if not isinstance(settings,dict) or set(settings)-KEYS-{'ui'}:raise ValueError('设备 settings 包含非设备配置')
    if not isinstance(settings.get('ui',{}),dict) or set(settings.get('ui',{}))-UI_KEYS:raise ValueError('设备 ui 包含非设备配置')
    validate_settings(settings)
    # Keep the known GUI field shapes explicit; malformed imports must not partly apply.
    for section in ('ble','can','protocol','codec','automation','lora'):
        for key,item in settings.get(section,{}).items():
            if type(item) not in (str,int,float,bool):raise ValueError(section+'.'+key+' 配置类型不受支持')
    for section,keys in {'ble':['device','name','service','characteristic','mode'],'can':['dbc_path','frame','signal','filter_id','format'],'protocol':['template_path','template','values','cases','packet'],'automation':['task_path','document'],'lora':['packet','template','payload','build','airtime','command','expect']}.items():
        for key in keys:
            if key in settings.get(section,{}) and not isinstance(settings[section][key],str):raise ValueError(section+'.'+key+' 须为文本')
    for section,key,low,high in [('ble','timeout',1,120),('ble','chunk',0,512),('ble','interval',0,1000),('can','speed',.1,20),('protocol','speed',.1,20)]:
        if key in settings.get(section,{}):
            v=settings[section][key]
            if type(v) not in (int,float) or not low<=v<=high:raise ValueError(section+'.'+key+' 超出范围')
    for section,key in [('ble','response'),('automation','resume'),('esp','resume'),('esp','verify'),('lora','module_decode')]:
        if key in settings.get(section,{}) and type(settings[section][key]) is not bool:raise ValueError(section+'.'+key+' 须为布尔值')
    for section,key,options in [('ble','mode',('HEX','文本')),('can','format',('candump','jsonl')),('lora','ending',('CRLF','LF','无')),('lora','version',('1.0.4','1.1')),('lora','encoding',('hex','base64'))]:
        if key in settings.get(section,{}) and settings[section][key] not in options:raise ValueError(section+'.'+key+' 选项不受支持')
    for section,key,low,high in [('ble','chunk',0,512),('ble','interval',0,1000),('lora','baud',1,10000000)]:
        if key in settings.get(section,{}):
            v=settings[section][key]
            if type(v) is not int or not low<=v<=high:raise ValueError(section+'.'+key+' 须为范围内整数')
    result=copy.deepcopy(value);result['settings']=device_values(settings)
    if 'board_config' in value:
        result['board_config'] = validate_board(value['board_config'])
    if len(json.dumps(result,ensure_ascii=False,allow_nan=False).encode('utf-8'))>256*1024:raise ValueError('单个设备档案限制 256 KiB')
    return result


def validate_catalog(value):
    if not isinstance(value,dict) or set(value)-{'version','active','profiles'} or type(value.get('version')) is not int or value['version']!=1:raise ValueError('设备档案集合格式错误')
    rows=value.get('profiles')
    if not isinstance(rows,list) or len(rows)>32:raise ValueError('每个工程最多 32 个设备档案')
    profiles=[validate_profile(p) for p in rows];ids=[p['id'] for p in profiles]
    if len(ids)!=len(set(ids)):raise ValueError('设备 id 重复')
    active=value.get('active')
    if active is not None and active not in ids:raise ValueError('活动设备不存在')
    return dict(version=1,active=active,profiles=profiles)


def read_profile(path):
    from aibox.core.protocol import read_text
    return validate_profile(json.loads(read_text(path,MAX_BYTES)))


def profile_paths(profile,source_root,target_root=None):
    from aibox.core.workspace import resolve_settings_paths,_paths
    result=validate_profile(profile)
    result['settings']=resolve_settings_paths(result['settings'],source_root)
    if target_root is not None:result['settings']=_paths(result['settings'],Path(target_root).resolve(),True)
    return result


def exported_catalog(catalog,source_root,target_root):
    result=validate_catalog(catalog)
    result['profiles']=[profile_paths(p,source_root,target_root) for p in result['profiles']]
    return result


@contextmanager
def project_lock(path):
    lock_path=path.with_name('.'+path.name+'.devices.lock')
    with lock_path.open('a+b') as stream:
        stream.seek(0,os.SEEK_END)
        if stream.tell()==0:stream.write(b'0');stream.flush()
        stream.seek(0)
        try:
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:raise ValueError('另一个进程正在更新设备档案，请稍后重试') from None
        try:yield
        finally:
            if os.name=='nt':
                stream.seek(0);msvcrt.locking(stream.fileno(),msvcrt.LK_UNLCK,1)
            else:fcntl.flock(stream.fileno(),fcntl.LOCK_UN)


def replace_device_settings(current,snapshot,defaults):
    result=copy.deepcopy(current);base=device_values(defaults);saved=device_values(snapshot)
    for key in KEYS:
        result.pop(key,None)
        if key in saved:
            from aibox.core.workspace import merge_settings
            result[key]=merge_settings(base.get(key,{}),saved[key]) if isinstance(saved[key],dict) else copy.deepcopy(saved[key])
        elif key in base:result[key]=copy.deepcopy(base[key])
    result['ui']={k:v for k,v in result.get('ui',{}).items() if k not in UI_KEYS}
    result['ui'].update(base.get('ui',{}));result['ui'].update(saved.get('ui',{}))
    return result


def materialize(settings,root):
    from aibox.core.protocol import read_text,Template
    from aibox.core.automation import validate_task,load_task
    result=copy.deepcopy(settings)
    protocol=result.get('protocol',{})
    if not protocol.get('template') and protocol.get('template_path'):
        document=json.loads(read_text(protocol['template_path']));Template(document);protocol['template']=json.dumps(document,ensure_ascii=False,indent=2)
    elif protocol.get('template'):Template(json.loads(protocol['template']))
    automation=result.get('automation',{})
    if not automation.get('document') and automation.get('task_path'):
        automation['document']=json.dumps(load_task(automation['task_path']),ensure_ascii=False,indent=2)
    elif automation.get('document'):validate_task(json.loads(automation['document']))
    return result


class DeviceProfiles:
    def __init__(self,project,owner_pid=None):
        self.project=project;self.owner_pid=owner_pid

    def catalog(self):return validate_catalog(self.project.data.get('devices',EMPTY))

    def list(self):
        catalog=self.catalog()
        return dict(active=catalog['active'],profiles=[{k:v for k,v in p.items() if k!='settings'} for p in catalog['profiles']])

    def get(self,profile_id):
        profile=next((p for p in self.catalog()['profiles'] if p['id']==profile_id),None)
        if profile is None:raise ValueError('设备档案不存在：'+str(profile_id))
        return profile_paths(profile,self.project.path.parent)

    def _commit(self,catalog,settings=None):
        from aibox.core.workspace import Project,write_json,_paths,project_values,validate_settings
        from aibox.core.runtime_info import list_runtime
        with project_lock(self.project.path):
            for item in list_runtime():
                if item.get('pid')==self.owner_pid:continue
                if item.get('project_path') and Path(item['project_path']).resolve()==self.project.path:raise ValueError('该工程已在 GUI 中打开，请在 GUI 管理档案或先关闭工程')
            live=Project.open(self.project.path)
            if live.data!=self.project.data:raise ValueError('工程文件已变化，请重新加载后再更新档案')
            data=copy.deepcopy(self.project.data);data['devices']=validate_catalog(catalog)
            if settings is not None:
                from aibox.core.workspace import merge_settings
                preserved={k:v for k,v in data.get('settings',{}).items() if k not in KEYS}
                preserved['ui']={k:v for k,v in preserved.get('ui',{}).items() if k not in UI_KEYS}
                normalized=_paths(validate_settings(project_values(settings)),self.project.path.parent,True)
                data['settings']=merge_settings(preserved,normalized)
            if len(json.dumps(data,ensure_ascii=False,allow_nan=False).encode('utf-8'))>MAX_BYTES:raise ValueError('含设备档案的工程限制 2 MiB')
            write_json(self.project.path,data);self.project.data=data

    def save(self,name,settings,profile_id='',board='',notes='',board_config=None):
        from aibox.core.workspace import resolve_settings_paths
        catalog=self.catalog();existing=next((p for p in catalog['profiles'] if p['id']==profile_id),None) if profile_id else None
        ident=profile_id or 'device_'+uuid.uuid4().hex[:16]
        profile=validate_profile(dict(format=FORMAT,version=1,id=ident,name=name,board=board,notes=notes,settings=device_values(resolve_settings_paths(settings,self.project.path.parent))))
        if board_config is None and existing:
            board_config = existing.get('board_config')
        if board_config is not None:
            profile['board_config'] = validate_board(board_config)
        profile=profile_paths(profile,self.project.path.parent,self.project.path.parent)
        if existing:catalog['profiles'][catalog['profiles'].index(existing)]=profile
        else:catalog['profiles'].append(profile)
        self._commit(catalog)
        return self.get(ident)

    def import_file(self,path):
        profile=profile_paths(read_profile(path),Path(path).resolve().parent,self.project.path.parent)
        catalog=self.catalog()
        if any(p['id']==profile['id'] for p in catalog['profiles']):raise ValueError('设备 id 已存在；请修改导入文件 id 或明确更新现有档案')
        catalog['profiles'].append(profile);self._commit(catalog);return self.get(profile['id'])

    def export_file(self,profile_id,path):
        from aibox.core.workspace import write_json
        profile=profile_paths(self.get(profile_id),self.project.path.parent,Path(path).resolve().parent)
        write_json(path,profile,new=True);return dict(path=str(Path(path).resolve()),profile_id=profile_id)

    def remove(self,profile_id):
        catalog=self.catalog()
        if catalog['active']==profile_id:raise ValueError('请先切换或取消活动设备，再删除该档案')
        self.get(profile_id);catalog['profiles']=[p for p in catalog['profiles'] if p['id']!=profile_id];self._commit(catalog)
        return dict(removed=profile_id)

    def prepared(self,profile_id,current=None,defaults=None,matched_port=None):
        profile=self.get(profile_id)
        if matched_port:
            profile['settings']['port'] = matched_port
        own=materialize(profile['settings'],self.project.path.parent)
        if own.get('automation',{}).get('document') or own.get('automation',{}).get('task_path'):
            own['automation']['document']=json.dumps(self.task(profile_id, matched_port)['document'],ensure_ascii=False,indent=2)
        return replace_device_settings(self.project.settings() if current is None else current,own,{} if defaults is None else defaults)

    def select(self,profile_id,current=None,defaults=None,prepared=None,matched_port=None):
        catalog=self.catalog()
        settings = prepared
        if settings is None:
            settings=self.prepared(profile_id,current,defaults,matched_port) if profile_id is not None else current
        if matched_port:
            if settings.get('port') != matched_port:
                raise ValueError('界面端口与确认端口不一致')
            profile = next(p for p in catalog['profiles'] if p['id'] == profile_id)
            profile['settings']['port'] = matched_port
        catalog['active']=profile_id;self._commit(catalog,settings)
        return dict(active=profile_id,settings=self.project.settings())

    def check(self,profile_id):
        profile=self.get(profile_id);settings=profile['settings'];resources=[]
        def add(kind,path):
            if not path:return
            item=dict(kind=kind,path=path,exists=Path(path).is_dir() if kind=='build_source' else Path(path).is_file(),error=None)
            if item['exists']:
                try:
                    if kind=='protocol':
                        from aibox.core.protocol import Template,read_text
                        Template(json.loads(read_text(path)))
                    elif kind=='dbc':
                        from aibox.core.can_tools import Database
                        Database(path)
                    elif kind=='task':
                        from aibox.core.automation import load_task
                        load_task(path);self.task(profile_id)
                    elif kind=='elf':
                        from aibox.core.cortex_debug import elf_info
                        elf_info(path)
                except (ValueError,TypeError,OSError) as exc:item['error']=str(exc)
            resources.append(item)
        for kind,section,key in [('boot_firmware','flash','boot_firmware'),('probe_firmware','flash','probe_firmware'),('protocol','protocol','template_path'),('dbc','can','dbc_path'),('task','automation','task_path')]:add(kind,settings.get(section,{}).get(key))
        for offset,path in settings.get('esp',{}).get('files',[]):add('esp@'+offset,path)
        development=settings.get('stm32',{})
        add('build_source',development.get('build',{}).get('project_dir'))
        add('keil_project',development.get('build',{}).get('project_file'))
        for key in ('key_filename','known_hosts'):add('ssh_'+key,settings.get('linux',{}).get('connection',{}).get(key))
        for section in ('crash','gdb'):add('elf',development.get(section,{}).get('elf'))
        for section,key,kind in [('protocol','template','protocol_inline'),('automation','document','task_inline')]:
            value=settings.get(section,{}).get(key)
            if not value:continue
            item=dict(kind=kind,path=None,exists=True,error=None)
            try:
                if kind=='protocol_inline':
                    from aibox.core.protocol import Template
                    Template(json.loads(value))
                else:self.task(profile_id)
            except (ValueError,TypeError,OSError) as exc:item['error']=str(exc)
            resources.append(item)
        return dict(profile_id=profile_id,ok=all(r['exists'] and not r['error'] for r in resources),resources=resources)

    def task(self,profile_id,matched_port=None):
        from aibox.core.automation import load_task,validate_task
        from aibox.core.workspace import _paths
        profile=self.get(profile_id);s=profile['settings'];automation=s.get('automation',{})
        path=automation.get('task_path','');base=Path(path).parent if path else self.project.path.parent
        if automation.get('document'):document=json.loads(automation['document'])
        elif path:document=load_task(path)
        else:raise ValueError('该设备未绑定调试任务')
        bindings={'id':profile_id,'name':profile['name'],'board':profile.get('board',''),'port':matched_port or s.get('port',''),'baud':s.get('baud',115200),
                  'ble_device':s.get('ble',{}).get('device',''),'ble_characteristic':s.get('ble',{}).get('characteristic',''),
                  'boot_firmware':s.get('flash',{}).get('boot_firmware',''),'probe_firmware':s.get('flash',{}).get('probe_firmware',''),
                  'protocol_template':s.get('protocol',{}).get('template_path',''),'can_dbc':s.get('can',{}).get('dbc_path',''),
                  'elf':s.get('stm32',{}).get('gdb',{}).get('elf') or s.get('stm32',{}).get('crash',{}).get('elf',''),
                  'build_project_dir':s.get('stm32',{}).get('build',{}).get('project_dir',''),
                  'build_dir':s.get('stm32',{}).get('build',{}).get('build_dir',''),
                  'gdb_host':s.get('stm32',{}).get('gdb',{}).get('host','127.0.0.1'),
                  'gdb_port':s.get('stm32',{}).get('gdb',{}).get('port',3333),
                  'ssh_host':s.get('linux',{}).get('connection',{}).get('host',''),
                  'ssh_port':s.get('linux',{}).get('connection',{}).get('port',22),
                  'ssh_user':s.get('linux',{}).get('connection',{}).get('username',''),
                  'ssh_key':s.get('linux',{}).get('connection',{}).get('key_filename',''),
                  'ssh_fingerprint':s.get('linux',{}).get('connection',{}).get('host_fingerprint','')}
        def bind(value):
            if isinstance(value,dict):return {k:bind(v) for k,v in value.items()}
            if isinstance(value,list):return [bind(v) for v in value]
            if isinstance(value,str) and value.startswith('@device.'):
                key=value[len('@device.'):]
                if key not in bindings or bindings[key]=='':raise ValueError('设备绑定不存在或为空：'+value)
                return bindings[key]
            return value
        document=bind(copy.deepcopy(document));validate_task(document);document.pop('report',None)
        if not document['name'].startswith(profile['name']+' · '):document['name']=profile['name']+' · '+document['name']
        wrapped={'automation':{'document':json.dumps(document,ensure_ascii=False)}}
        resolved=json.loads(_paths(wrapped,base,False)['automation']['document'])
        return dict(profile_id=profile_id,name=profile['name'],base_dir=str(base),document=resolved)


def execute(project,operation,profile_id='',parameters=None,owner_pid=None):
    if parameters is not None and not isinstance(parameters,dict):raise ValueError('parameters 须为对象')
    p=dict(parameters or {})
    allowed={'list':set(),'inspect':set(),'check':set(),'save':{'name','settings','board','notes','board_config'},'import':{'path'},'export':{'path'},'remove':set(),'select':{'port'},'task':set(),'scan':set(),'workflow':{'output'}}
    if operation not in OPERATIONS or set(p)-allowed[operation]:raise ValueError('未知设备档案操作或参数')
    manager=DeviceProfiles(project,owner_pid)
    if operation=='list':return manager.list()
    if operation=='inspect':return manager.get(profile_id)
    if operation == 'workflow':
        from aibox.core.board_workflow import workflow
        from aibox.core.resources import write_outputs
        profile = manager.get(profile_id)
        document = workflow(profile)
        result = dict(profile_id=profile_id, name=profile['name'], document=document)
        if 'output' in p:
            output = project.path.parent / text(p['output'], 'output', 2048, False)
            if output.suffix.lower() != '.json':
                raise ValueError('请选择新的 JSON 任务文件')
            result['output'] = write_outputs({output: json.dumps(document, ensure_ascii=False, indent=2).encode()})[0]
        return result
    if operation=='scan':
        profiles = [manager.get(profile_id)] if profile_id else manager.catalog()['profiles']
        return scan(profiles)
    if operation=='check':return manager.check(profile_id)
    if operation=='save':return manager.save(p.get('name',''),p['settings'] if 'settings' in p else project.settings(),profile_id,p.get('board',''),p.get('notes',''),p.get('board_config'))
    if operation in ('import','export'):
        path=p.get('path')
        if not isinstance(path,str) or not path.strip():raise ValueError('需要 path')
        path=(project.path.parent/path).resolve()
        return manager.import_file(path) if operation=='import' else manager.export_file(profile_id,path)
    if operation=='remove':return manager.remove(profile_id)
    if operation=='select':
        port = confirm_port(manager.get(profile_id), p['port']) if 'port' in p else None
        return manager.select(profile_id or None, matched_port=port)
    return manager.task(profile_id)
