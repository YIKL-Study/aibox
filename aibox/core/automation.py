"""声明式调试任务，白名单步骤、无本地 eval/任意脚本、失败即停、不自动重试。

Linux exec 步骤明确执行用户指定的远端 Shell 命令。
"""
import copy
import html
import json
import math
import os
import re
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from aibox.core.network_tools import redact, safe_payload, safe_url
from aibox.core.resources import write_outputs
from aibox.core.serial_params import framing, serial_payload, validate_serial
from aibox.core import task_flow, usb_hid

PARAMS={
 'wait':{'seconds'},'mark':{'text'},
 'serial':{'port','baud','serial_params','match','ending','text','hex','crlf','expect','expect_event','expect_hex','timeout','capture_s','checksum','hex_from','usb','after'},
 'esp':{'action','board_id','port','files','chip','baud','before','after','verify','limit','timeout'},
 'modbus':{'mode','host','tcp_port','port','baud','parity','stopbits','timeout','unit','function','address','count','values','address_base','data_type','byte_order','word_order','scale','offset'},
 'http':{'method','url','headers','headers_env','body','upload','timeout','max_bytes','ca_file'},
 'mqtt_publish':{'host','port','client_id','username','password_env','tls','ca_file','timeout','topic','payload','qos','retain'},
 'ble':{'device','action','characteristic','hex','text','response','chunk_size','interval_ms','notify_characteristic','expect','seconds','timeout'},
 'lora':{'operation','data','parameters','keys_env','input_from'},
 'can':{'operation','data','parameters'},
 'protocol':{'operation','data','parameters','input_from'},
 'codec':{'format','operation','data','parameters','input_from'},
 'debug':{'operation','parameters'},
 'build':{'operation','parameters','artifact'},
 'crash':{'operation','parameters'},
 'network':{'operation','parameters'},
 'context':{'parameters'},
 'gdb':{'elf','host','port','gdb','timeout','commands'},
 'linux':{'connection','operations'},
 'diagnose':{'operation','seconds'},
 'monitor':{'seconds','input','silence','boot','faults','ignore_faults','request','reply'},
 'flash':{'backend','board_id','firmware_path','firmware_from','port','baud','base','probe_id','target','frequency','timeout','usb','startup'},
 'production':{'manifest','serial','document','report_dir','allow_retest'},
 'assert':{'source','op','value'},'snapshot':{'seconds','grep','direction','limit'},
}


PARAMS['hid'] = usb_hid.FIELDS
PARAMS.update(task_flow.CONTROL)


class SerialFailure(ValueError):
    """Keep partial device evidence when a serial task must stop."""

    def __init__(self, result):
        self.result = result
        super().__init__(result['error'])


def report_data(value):
    value=redact(value)
    if isinstance(value,dict):
        result={}
        for key,item in value.items():
            if str(key).endswith('_env') or key in ('headers_env','keys_env'):result[key]=item;continue
            if key in ('body_hex','reply_hex'):continue
            if key in ('body','payload','reply_text') and isinstance(item,str):item=safe_payload(item)
            if key=='url' and isinstance(item,str):item=safe_url(item)
            result[key]=report_data(item)
        return result
    if isinstance(value,list):return [report_data(item) for item in value]
    if isinstance(value,str):return safe_payload(value)
    return value


def task_settings(document):
    """Preserve literal wire data while retaining report-style credential filtering."""
    saved = report_data(document)
    if not isinstance(document, dict) or not isinstance(document.get('steps'), list):
        return saved
    if 'simulation' in document:
        from aibox.core.serial_simulator import validate
        try:
            saved['simulation'] = copy.deepcopy(validate(document['simulation']))
        except ValueError:
            # An incomplete scene must not bypass redaction of the other fields.
            pass
    for step, dest in zip(document['steps'], saved['steps']):
        if not isinstance(step, dict) or not isinstance(step.get('params'), dict):
            continue
        p, out = step['params'], dest['params']
        if isinstance(step.get('type'), str) and step['type'] in task_flow.CONTROL:
            for nested, output in zip(task_flow.groups(step), task_flow.groups(dest)):
                if isinstance(nested, list) and isinstance(output, list):
                    output[:] = task_settings({'steps': nested})['steps']
        if step.get('type') == 'production' and 'document' in p:
            out['document'] = task_settings(p['document'])
        if step.get('type') not in ('serial', 'flash'):
            continue
        if step['type'] == 'flash':
            if not isinstance(p.get('startup'), dict):
                continue
            p, out = p['startup'], out['startup']
        for key in ('text', 'hex', 'expect', 'expect_hex'):
            literal = p.get(key)
            if not isinstance(literal, str):
                continue
            # A JSON-looking command is still a byte string. Do not normalize
            # numbers, whitespace, newlines or escapes. Check duplicate keys too.
            sensitive = False
            def inspect(pairs):
                nonlocal sensitive
                from aibox.core.network_tools import SENSITIVE
                sensitive |= any(SENSITIVE.search(k) for k, _ in pairs)
                return dict(pairs)
            try:
                json.loads(literal, object_pairs_hook=inspect)
            except ValueError:
                pass
            # A masked command must fail validation, never send the mask itself.
            out[key] = ('' if key == 'expect' else None) if sensitive else literal
    return saved


def load_task(path):
    path=Path(path).resolve()
    if path.stat().st_size>1024**2:raise ValueError('任务文件限制 1 MiB')
    with path.open(encoding='utf-8') as stream:document=json.load(stream)
    validate_task(document)
    return document


def validate_task(document, *, allow_bindings=True, _prior=None):
    if not isinstance(document,dict) or type(document.get('version')) is not int or document['version']!=1:raise ValueError('任务格式版本须为 1')
    if set(document)-{'version','name','steps','report','timeout_s','simulation'}:raise ValueError('任务包含未知字段')
    if not isinstance(document.get('name'),str) or not document['name'].strip():raise ValueError('任务名称不能为空')
    if 'report' in document and not isinstance(document['report'],str):raise ValueError('报告路径须为文本')
    timeout=document.get('timeout_s',600)
    if type(timeout) not in (int,float) or not math.isfinite(timeout) or not 1<=timeout<=86400:raise ValueError('任务总超时须为 1–86400 秒')
    steps=document.get('steps')
    if not isinstance(steps,list) or not 1<=len(steps)<=200:raise ValueError('任务需要 1–200 个步骤')
    if _prior is None and any(isinstance(s, dict) and isinstance(s.get('type'), str)
                              and s['type'] in task_flow.CONTROL for s in steps):
        task_flow.max_steps(steps)
    ids=set(_prior or ())
    producers=set()
    for step in steps:
        if not isinstance(step,dict) or set(step)-{'id','type','params'}:raise ValueError('步骤只允许 id/type/params；不支持隐式重试或脚本')
        key=step.get('id');kind=step.get('type');params=step.get('params',{})
        if not isinstance(key,str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]{0,63}',key) or key in ids:raise ValueError('步骤 id 须唯一且为标识符')
        if not isinstance(kind, str) or kind not in PARAMS or not isinstance(params,dict) or set(params)-PARAMS[kind]:raise ValueError('未知步骤类型或参数：%s'%kind)
        if kind in task_flow.CONTROL:
            task_flow.validate_control(step, ids, allow_bindings)
        if kind == 'hid':
            usb_hid.validate(params)
        if kind in ('serial', 'flash') and 'usb' in params:
            from aibox.core.board_profiles import validate_board
            validate_board(dict(usb=params['usb']))
            if not params.get('port'):
                raise ValueError('USB 匹配需要明确指定端口')
        if kind == 'build' and 'artifact' in params:
            from aibox.core.board_profiles import validate_board
            validate_board(dict(firmware=params['artifact']))
            if params.get('operation') != 'run':
                raise ValueError('只有实际编译才能提供烧录产物')
            producers.add(key)
        if kind == 'flash':
            from aibox.core.task_preflight import flash_options
            try:
                flash_options(params)
            except ValueError as exc:
                raise ValueError(f'步骤 {key} 烧录参数错误：{exc}') from exc
            if ('firmware_from' in params) == ('firmware_path' in params):
                raise ValueError('步骤 %s 须在 firmware_path 和 firmware_from 中指定一项' % key)
            if 'firmware_from' in params:
                ref = params['firmware_from']
                if not isinstance(ref, str) or ref not in producers:
                    raise ValueError('firmware_from 须引用前面指定了产物的编译步骤')
            if 'startup' in params:
                from aibox.core.board_workflow import validate_startup
                validate_startup(params)
        if kind=='linux':
            from aibox.core.linux_tools import validate_batch
            validate_batch(params,allow_bindings=allow_bindings)
        if kind=='assert' and (params.get('op') not in ('eq','ne','gt','ge','lt','le','contains') or not isinstance(params.get('source'),str)):
            raise ValueError('断言须提供 source 和白名单 op')
        if kind == 'assert':
            parts = params['source'].split('.')
            if parts[0] not in ids or not all(part.strip() for part in parts):
                raise ValueError('断言只能引用前面步骤的有效结果路径')
        if kind=='serial':
            if 'after' in params and (not isinstance(params['after'], str) or params['after'] not in ids):
                raise ValueError('串口 after 必须引用前面已完成的步骤')
            if 'hex_from' in params:
                ref = params['hex_from']
                parts = ref.split('.') if isinstance(ref, str) else []
                if not parts or parts[0] not in ids or not all(part.strip() for part in parts):
                    raise ValueError(f'串口步骤 {key} 的 hex_from 须为前面步骤的有效结果路径')
            try:
                validate_serial(params, allow_bindings=allow_bindings)
            except ValueError as exc:
                raise ValueError(f'串口步骤 {key} 参数错误，{exc}') from exc
        if kind=='protocol':
            from aibox.core.protocol import OPERATIONS
            if params.get('operation') not in OPERATIONS:raise ValueError('未知协议操作')
            if 'input_from' in params and (params['operation'] not in ('decode','stream','replay') or 'data' in params or not isinstance(params['input_from'],str) or params['input_from'].split('.')[0] not in ids):raise ValueError('协议 input_from 只能引用前面步骤并用于 decode/stream/replay；与 data 互斥')
        if kind in ('build','crash','network'):
            from aibox.core.stm32_tools import DOMAINS
            if params.get('operation') not in DOMAINS[kind] or not isinstance(params.get('parameters',{}),dict):raise ValueError('未知开发工具操作/参数')
        if kind=='gdb' and not isinstance(params.get('elf'),str):raise ValueError('GDB 须提供 ELF')
        if kind=='context' and not isinstance(params.get('parameters',{}),dict):raise ValueError('快照 parameters 须为对象')
        if kind == 'monitor':
            from aibox.core.stability import Observation, _seconds
            options = dict(params)
            if 'input' in options:
                path = options.pop('input')
                if not isinstance(path, str) or not path.strip() or 'seconds' in options:
                    raise ValueError('回放需要 input 文件，不能同时设置 seconds')
            else:
                _seconds(options.pop('seconds', 30), '监测时长')
            Observation(**options)
        if kind=='diagnose' and params.get('operation','environment') not in ('environment','soak'):raise ValueError('未知诊断操作')
        if kind=='flash' and params.get('backend') not in ('daplink','ymodem','xmodem'):raise ValueError('未知烧录 backend')
        if kind=='production':
            child = params.get('document')
            if not isinstance(child, dict) or not isinstance(child.get('steps'), list):
                raise ValueError('逐台任务需要有效的任务文档')
            if any(s.get('type') == 'production' for s in child['steps'] if isinstance(s, dict)):
                raise ValueError('逐台任务不能嵌套 production')
            if 'simulation' in child:
                raise ValueError('虚拟串口测试不能作为逐台实物验收')
            validate_task(child, allow_bindings=allow_bindings)
        if kind=='debug':
            from aibox.core.debug_tools import OPERATIONS
            if params.get('operation') not in OPERATIONS:raise ValueError('未知 RTT/SCPI/ITM 操作')
        if kind=='codec':
            from aibox.core.iot_codec import FORMATS,OPERATIONS
            if params.get('format') not in FORMATS or params.get('operation') not in OPERATIONS:raise ValueError('未知 Matter/CBOR 格式或操作')
            if 'input_from' in params and (params['operation']!='decode' or 'data' in params or not isinstance(params['input_from'],str) or params['input_from'].split('.')[0] not in ids):raise ValueError('codec input_from 只能引用前面步骤并用于 decode，且与 data 互斥')
        if kind=='can':
            from aibox.core.can_tools import OPERATIONS
            if params.get('operation') not in OPERATIONS:raise ValueError('未知 CAN 操作')
        if kind=='lora':
            if params.get('operation') not in ('decode','encode','airtime','payload','mac'):raise ValueError('未知 LoRa 操作')
            if 'input_from' in params and (not isinstance(params['input_from'],str) or params['input_from'].split('.')[0] not in ids):raise ValueError('LoRa input_from 只能引用前面步骤')
            if 'input_from' in params and 'data' in params:raise ValueError('LoRa data 与 input_from 互斥')
        if kind=='wait' and (type(params.get('seconds')) not in (int,float) or not math.isfinite(params['seconds']) or not 0<=params['seconds']<=3600):raise ValueError('等待时间须在 0–3600 秒')
        required={'flash':('backend',),'production':('manifest','serial','document'),'serial':('port',),'ble':('device','action','characteristic'),'esp':('action','port'),'modbus':('unit','function','address'),'http':('method','url'),'mqtt_publish':('host','topic','payload'),'assert':('source','op')}
        if any(name not in params for name in required.get(kind,())):raise ValueError('步骤 %s 缺少必要参数'%key)
        ids.add(key)
    from aibox.core.serial_simulator import validate_task_simulation
    validate_task_simulation(document)
    return document


def result_path(results,path):
    value=results
    for key in path.split('.'):
        if isinstance(value,dict) and key in value:value=value[key]
        elif isinstance(value,list) and key.isdigit() and int(key)<len(value):value=value[int(key)]
        else:raise ValueError('断言结果路径不存在：%s'%path)
    return value


class CancelScope:
    """Local cancellation with an external parent; child timeouts do not cancel parents."""
    def __init__(self,parent=None):self.parent=parent;self.local=threading.Event()
    def is_set(self):return self.local.is_set() or self.parent is not None and self.parent.is_set()
    def set(self):self.local.set()
    def wait(self,timeout=None):
        end=None if timeout is None else time.monotonic()+timeout
        while not self.is_set():
            remaining=None if end is None else end-time.monotonic()
            if remaining is not None and remaining<=0:return False
            self.local.wait(.05 if remaining is None else min(.05,remaining))
        return True


class TaskRunner:
    def __init__(self,log_dir,base_dir=None,recorder=None,writer=None,cancel=None,handlers=None,on_step=None):
        self.log_dir=Path(log_dir).resolve();self.base_dir=Path(base_dir or '.').resolve()
        self.recorder,self.writer,self.cancel_event=recorder,writer,CancelScope(cancel)
        self.handlers=handlers or {};self.on_step=on_step;self._resources=[];self._lock=threading.Lock()
        self._deadline=None
        self._timed_out=False
        self._serial_permit = None
        self._children = set()
        self.monitor_dir = self.log_dir
        self.monitor_writer = writer
        self.monitor_progress = None

    @contextmanager
    def bridge_permit(self):
        from aibox.core.serial_guard import SerialPermit
        with self._lock:
            self.check()
            permit = self._serial_permit = SerialPermit(self._deadline)
        try:
            yield permit.info
        finally:
            with self._lock:
                self._serial_permit = None
                permit.close()

    def child(self):
        child = TaskRunner(self.log_dir, self.base_dir, self.recorder, self.writer,
                           cancel=self.cancel_event, handlers=self.handlers)
        child._deadline = self._deadline
        with self._lock:
            self.check()
            self._children.add(child)
        return child

    def release_child(self, child):
        with self._lock:
            self._children.discard(child)
        child.close_resources()

    def close_resources(self):
        with self._lock:
            resources, self._resources = self._resources, []
        for resource in resources:
            try:
                resource.close()
            except Exception:
                pass

    def request_cancel(self):
        """Revoke queued work before acknowledging cancellation. Drivers close separately."""
        with self._lock:
            try:
                if self._serial_permit is not None:
                    self._serial_permit.close()
            finally:
                self.cancel_event.set()
            children = list(self._children)
        for child in children:
            child.request_cancel()

    def cancel(self):
        self.request_cancel()
        with self._lock:
            children = list(self._children)
        for child in children:
            child.cancel()
        self.close_resources()

    def check(self):
        if self._timed_out:raise TimeoutError('任务总超时，未自动重试')
        if self.cancel_event.is_set():raise ValueError('任务已取消')
        if self._deadline is not None and time.monotonic()>=self._deadline:raise TimeoutError('任务总超时，未自动重试')

    def register(self,resource):
        with self._lock:self._resources.append(resource)
        self.check();return resource

    def path(self,value):return str((self.base_dir/str(value)).resolve())

    def log(self,direction,text):
        if self.writer is not None:self.writer.push(direction,text)

    def event(self,task_id,step_id,state,data):
        if self.recorder:self.recorder.record('task',state,redact(data),task_id,step_id)
        if self.on_step:self.on_step(dict(task_id=task_id,step_id=step_id,state=state,data=redact(data)))

    def run(self,document,report=None):
        from aibox.core.task_preflight import preflight
        document=copy.deepcopy(document)
        preflight(document, self.base_dir, self.cancel_event)
        from aibox.core.serial_simulator import VirtualSerial
        virtual = VirtualSerial(document['simulation']) if 'simulation' in document else None
        task_id=uuid.uuid4().hex;started=time.monotonic();results={};records=[];status='passed'
        self._deadline=started+document.get('timeout_s',600)
        report=Path(report or document.get('report') or self.log_dir/'reports'/('task_'+task_id+'.json'))
        if not report.is_absolute():report=self.base_dir/report
        report=report.resolve();html_report=report.with_suffix('.html')
        if report.suffix.lower()!='.json' or report.exists() or html_report.exists():raise ValueError('报告必须为新的 .json 文件（同时生成 HTML）')
        if self.recorder:self.recorder.set_context(task_id,None)
        self.event(task_id,None,'start',{'name':document['name']})
        def expire():
            self._timed_out=True;self.cancel()
        deadline_timer=threading.Timer(max(0,self._deadline-time.monotonic()),expire);deadline_timer.daemon=True;deadline_timer.start()
        try:
            for step in document['steps']:
                if self.recorder:self.recorder.set_context(task_id,step['id'])
                self.check();step_start=time.monotonic();self.event(task_id,step['id'],'step_start',{'type':step['type']})
                entry=dict(id=step['id'],type=step['type'])
                try:
                    params=copy.deepcopy(step.get('params',{}))
                    if step['type'] == 'monitor' and self.on_step:
                        last_update = [-1.0]
                        def progress(data, step_id=step['id']):
                            if last_update[0] < 0 or time.monotonic() - last_update[0] >= 1:
                                last_update[0] = time.monotonic()
                                summary = {key: data[key] for key in ('elapsed_ms', 'rx_records', 'reboots',
                                                                      'faults', 'silences', 'disconnects')}
                                self.on_step(dict(task_id=task_id, step_id=step_id, state='monitoring', data=summary))
                        self.monitor_progress = progress
                    value = self.dispatch(task_id, step, params, results, entry, virtual)
                    self.check()
                    results[step['id']] = value
                    entry.update(status='passed', result=task_flow.summary(step['type'], value))
                except Exception as exc:
                    if time.monotonic() >= self._deadline and not self.cancel_event.is_set():
                        self._timed_out = True
                        self.cancel_event.set()
                    status='failed' if self._timed_out else 'cancelled' if self.cancel_event.is_set() else 'failed'
                    entry.update(status=status,error='任务总超时，未自动重试' if self._timed_out else str(exc))
                    from aibox.core.stm32_tools import DevelopmentFailure
                    from aibox.core.linux_tools import LinuxFailure
                    if isinstance(exc,(DevelopmentFailure,LinuxFailure,SerialFailure)):entry['result']=report_data(exc.result)
                entry['elapsed_ms']=(time.monotonic()-step_start)*1000;records.append(entry)
                self.event(task_id,step['id'],entry['status'],entry)
                if status!='passed':break
        except KeyboardInterrupt:
            self.cancel();status='cancelled';records.append(dict(id=None,type='runner',status=status,error='用户中断任务'))
        except Exception as exc:
            status='failed' if self._timed_out else 'cancelled' if self.cancel_event.is_set() else 'failed'
            records.append(dict(id=None,type='runner',status=status,error=str(exc)))
        finally:
            deadline_timer.cancel()
            self.close_resources()
            if self.recorder:self.recorder.set_context()
        result=dict(version=1,task_id=task_id,name=document['name'],status=status,steps=records,
                    elapsed_ms=(time.monotonic()-started)*1000,finished_at=datetime.now().astimezone().isoformat(),log_dir=str(self.log_dir),report=str(report))
        if virtual is not None:
            result.update(simulated=True, scenario=document['simulation']['name'])
        if self.recorder and self.recorder.error:result['timeline_error']=self.recorder.error
        if self.recorder and self.recorder.dropped:result['timeline_dropped']=self.recorder.dropped
        self.event(task_id,None,status,{'report':str(report),'elapsed_ms':result['elapsed_ms']})
        body=json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False)
        title = html.escape(document['name'])
        if virtual is not None:
            title = '【离线模拟】' + title
        page=f'<!doctype html><meta charset="utf-8"><title>{title}</title><h1>{title}</h1><p>{status}</p><pre>{html.escape(body)}</pre>'
        write_outputs({report:body.encode('utf-8'),html_report:page.encode('utf-8')})
        if self.recorder:self.recorder.flush()
        return result

    def dispatch(self, task_id, step, params, results, entry, virtual=None):
        self.check()
        if step['type'] in task_flow.CONTROL:
            return task_flow.execute_control(self, task_id, step['type'], params, results, entry)
        if step['type'] in ('serial', 'flash') and 'usb' in params:
            from aibox.core.board_profiles import confirm_port, validate_board
            rule = validate_board(dict(usb=params.pop('usb')))
            confirm_port(dict(board_config=rule), params['port'])
            if step['type'] == 'flash':
                params['usb'] = rule['usb']
            self.check()
        if step['type'] == 'serial':
            params.pop('after', None)
        if step['type']=='serial' and 'hex_from' in params:
            params['hex']=result_path(results,params.pop('hex_from'))
        if virtual is not None and step['type'] == 'serial':
            # Never dispatch virtual traffic through session handlers or the GUI bridge.
            from aibox.core.serial_simulator import run_step
            value = run_step(virtual, params, self.cancel_event)
        elif virtual is None and step['type'] in self.handlers:
            value = self.handlers[step['type']](params, self)
        else:
            value = self.execute(step['type'], params, results)
        return value

    def execute(self,kind,params,results):
        p=dict(params)
        if kind=='linux':
            from aibox.core.linux_tools import execute
            return execute('batch',p['connection'],{'operations':p['operations']},base_dir=self.base_dir,
                           cancel=self.cancel_event,register=self.register,
                           logger=lambda message:self.log('LINUX',message))
        if kind=='wait':
            self.cancel_event.wait(min(p['seconds'],max(0,self._deadline-time.monotonic()) if self._deadline else p['seconds']));self.check()
            return dict(waited_s=p['seconds'])
        if kind=='mark':
            text=str(p.get('text',''));self.log('MARK',text);return dict(text=text)
        if kind=='assert':
            actual=result_path(results,p['source']);expected=p.get('value');op=p['op']
            operations={'eq':lambda:actual==expected,'ne':lambda:actual!=expected,'gt':lambda:actual>expected,'ge':lambda:actual>=expected,'lt':lambda:actual<expected,'le':lambda:actual<=expected,'contains':lambda:expected in actual}
            if not operations[op]():raise ValueError('断言失败：%s (%s) 未通过'%(p['source'],op))
            return dict(passed=True,source=p['source'],op=op)
        if kind in ('build','crash','network','context'):
            from aibox.core.stm32_tools import execute, DevelopmentFailure
            before = None
            if kind == 'build' and 'artifact' in p:
                from aibox.core.board_workflow import before_build
                before = before_build(p, self.base_dir)
            value=execute(kind,p.get('operation','collect'),p.get('parameters'),base_dir=self.base_dir,log_dir=self.log_dir,
                          project=None,context={'logging':self.writer.health() if self.writer else None,
                          'project_path':getattr(self.recorder,'project_path',None),
                          'previous_steps':{key:{k:value[k] for k in ('status','outputs','artifacts','report','core','flags') if k in value} for key,value in list(results.items())[-20:] if isinstance(value,dict)}},cancel=self.cancel_event,register=self.register)
            self.log(kind.upper(),json.dumps(value,ensure_ascii=False)[:65536])
            if value.get('status') in ('failed','cancelled','timeout'):raise DevelopmentFailure(kind+' '+value['status']+'；请检查 result 中的输出日志/诊断',value)
            if before is not None:
                from aibox.core.board_workflow import accept_output
                try:
                    value['selected_artifact'] = accept_output(value, before, self.cancel_event)
                except (OSError, ValueError) as exc:
                    raise DevelopmentFailure(str(exc), value) from exc
            return value
        if kind=='gdb':
            from aibox.core.stm32_tools import gdb_batch
            return gdb_batch(p,base_dir=self.base_dir,cancel=self.cancel_event,register=self.register)
        if kind=='protocol':
            from aibox.core.protocol import execute
            if 'input_from' in p:p['data']=result_path(results,p.pop('input_from'))
            value=execute(**p,base_dir=self.base_dir,cancel=self.cancel_event)
            self.log('PROTOCOL',json.dumps(value,ensure_ascii=False))
            if p['operation']=='test' and not value['passed']:raise ValueError('协议样例未全部通过，请查看 PROTOCOL 日志')
            return value
        if kind=='flash':
            from aibox.core.flash_job import run_flash
            if 'firmware_from' in p:
                from aibox.core.board_workflow import verified_copy
                artifact = results[p.pop('firmware_from')]['selected_artifact']
                with verified_copy(artifact, self.cancel_event) as path:
                    self.check()
                    result = run_flash(**p, firmware_path=path, cancel=self.cancel_event)
                result['artifact'] = artifact
            else:
                p['firmware_path']=self.path(p['firmware_path'])
                result = run_flash(**p,cancel=self.cancel_event)
            if 'startup' in result:
                self.log('RX', result['startup'].get('reply_text', ''))
            return result
        if kind=='production':
            from aibox.core.release_tools import run_unit
            value=run_unit(**p,base_dir=self.base_dir,cancel=self.cancel_event,writer=self.writer,recorder=self.recorder)
            if value['status']!='passed':raise ValueError('逐台测试 '+value['status']+'；报告：'+value['report'])
            return value
        if kind == 'monitor':
            from aibox.core.stability import monitor, replay
            from aibox.core.stm32_tools import DevelopmentFailure
            if 'input' in p:
                result = replay(self.path(p.pop('input')), cancel=self.cancel_event, **p)
            else:
                result = monitor(self.monitor_dir, writer=self.monitor_writer, cancel=self.cancel_event,
                                 progress=self.monitor_progress, **p)
            if result['status'] != 'passed':
                raise DevelopmentFailure('监测未通过：' + result['status'], result)
            return result
        if kind=='diagnose':
            from aibox.core.diagnostics import execute
            value=execute(**p,cancel=self.cancel_event)
            if value.get('status')=='failed':raise ValueError('离线稳定性检查失败：'+value.get('error',''))
            return value
        if kind=='debug':
            from aibox.core.debug_tools import execute
            return execute(**p,base_dir=self.base_dir,cancel=self.cancel_event,register=self.register,logger=lambda d,raw:self.log(p['operation'].upper()+'_'+d,raw.hex(' ')))
        if kind=='codec':
            from aibox.core.iot_codec import execute
            if 'input_from' in p:p['data']=result_path(results,p.pop('input_from'))
            value=execute(**p,base_dir=self.base_dir,cancel=self.cancel_event)
            self.log('CODEC',json.dumps(dict(format=value['format'],size=value['size'],nodes=value['nodes'])))
            return value
        if kind=='can':
            from aibox.core.can_tools import execute
            value=execute(**p,base_dir=self.base_dir,cancel=self.cancel_event)
            self.log('CAN',json.dumps(value,ensure_ascii=False));return value
        if kind=='lora':
            from aibox.core.lora import execute
            if 'input_from' in p:p['data']=result_path(results,p.pop('input_from'))
            value=execute(**p);self.log('LORA',json.dumps(value,ensure_ascii=False));return value
        if kind == 'hid':
            value = usb_hid.execute(p, cancel=self.cancel_event, register=self.register)
            self.log('HID', json.dumps(value, ensure_ascii=False))
            return value
        if kind=='ble':
            from aibox.core.ble import run_task_step
            return run_task_step(p,self)
        if kind=='serial':
            if 'hex_from' in p:p['hex']=result_path(results,p.pop('hex_from'))
            return self._serial(p)
        if kind=='esp':
            from aibox.core.esp import run_esp
            if 'files' in p:p['files']=[(int(address,0) if isinstance(address,str) else address,self.path(path)) for address,path in p['files']]
            return run_esp(**p,cancel=self.cancel_event,output=lambda text:self.log('ESP',text.replace('\n','\\n')))
        if kind=='modbus':
            from aibox.core.modbus import ModbusClient,decode_registers
            connection={key:p.pop(key) for key in list(p) if key in ('mode','host','tcp_port','port','baud','parity','stopbits','timeout')}
            interpretation={key:p.pop(key) for key in list(p) if key in ('data_type','byte_order','word_order','scale','offset')}
            client=self.register(ModbusClient(**connection,logger=self.log))
            try:
                client.connect();self.check();value=client.execute(**p)
                if value['function'] in (3,4):value['decoded_values']=decode_registers(value['values'],**interpretation)
                self.log('MODBUS',json.dumps(value,ensure_ascii=False));return value
            finally:client.close()
        if kind=='http':
            from aibox.core.network_tools import http_request
            environment=p.pop('headers_env',{})
            if not isinstance(environment,dict):raise ValueError('headers_env 须为 请求头:环境变量名 的对象')
            headers=dict(p.get('headers',{}))
            for key,name in environment.items():
                if not isinstance(name,str) or name not in os.environ:raise ValueError('HTTP 认证环境变量未配置')
                headers[key]=os.environ[name]
            p['headers']=headers
            for key in ('upload','ca_file'):
                if p.get(key):p[key]=self.path(p[key])
            return http_request(**p,cancel=self.cancel_event,logger=self.log)
        if kind=='mqtt_publish':
            from aibox.core.network_tools import MQTTSession
            topic=p.pop('topic');payload=p.pop('payload');qos=p.pop('qos',0);retain=p.pop('retain',False);password_env=p.pop('password_env',None)
            if password_env:
                if password_env not in os.environ:raise ValueError('MQTT 密码环境变量未配置')
                p['password']=os.environ[password_env]
            if p.get('ca_file'):p['ca_file']=self.path(p['ca_file'])
            session=self.register(MQTTSession(**p,logger=self.log))
            try:session.connect();self.check();return session.publish(topic,payload,qos,retain)
            finally:session.close()
        if kind=='snapshot':
            from aibox.core.log_query import query_lines
            seconds=p.get('seconds',600);limit=p.get('limit',200)
            if type(seconds) not in (int,float) or not 0<seconds<=86400 or type(limit) is not int or not 1<=limit<=1000:raise ValueError('切片时长 0–86400 秒，条数 1–1000')
            if self.writer is not None:self.writer.flush()
            return dict(lines=list(query_lines(self.log_dir,grep=p.get('grep'),direction=p.get('direction'),since=seconds,tail=limit)))
        raise ValueError('未知任务步骤')

    def _serial(self,p):
        from aibox.core.serial_reader import SerialReader
        timeout=p.get('timeout',3);capture=p.get('capture_s',0)
        data=serial_payload(p)
        expect=p.get('expect')
        self.check()
        options = framing(p['serial_params']) if 'serial_params' in p else {}
        port=self.register(SerialReader.open_port(p['port'],p.get('baud',115200),timeout=0.05, **options))
        port.write_timeout=timeout
        try:
            self.check()
            if options:
                from aibox.core.serial_params import confirm_framing
                confirm_framing(port, options)
            if data:
                written=port.write(data)
                if written!=len(data):raise ValueError('串口写入不完整，未重试')
                self.log('TX',data)
            from aibox.core.serial_reply import read_reply, send_result
            matched, reply = read_reply(port, expect, timeout if expect else capture,
                                        lambda chunk: self.log('RX', chunk),
                                        check=self.check, max_bytes=1024**2, match=p.get('match', 'contains'))
            result = dict(sent_bytes=len(data), reply_text=reply.decode('utf-8', errors='replace'),
                          reply_hex=reply.hex(' '), expected_found=matched)
            if expect and not matched:
                raise SerialFailure(send_result(dict(result, ok=True), expect))
            return result
        finally:port.close()
