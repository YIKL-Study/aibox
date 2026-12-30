"""Hashed firmware manifests and explicit per-unit workflows with frozen images."""
import copy
import hashlib
import html
import json
import os
import re
import uuid
from datetime import datetime,timezone
from pathlib import Path
from aibox.core.debug_tools import ResourceLease
from aibox.core.firmware import load_image,merge_images
from aibox.core.resources import write_outputs

FORMAT='aibox-firmware'
MAX_FILE=512*1024**2
MAX_TOTAL=1024**3
IDENTIFIER=r'[A-Za-z][A-Za-z0-9_-]{0,63}'


def check(cancel):
    if cancel is not None and cancel.is_set():raise ValueError('逐台任务已取消')


def address(value):
    if isinstance(value,str):
        try:value=int(value,0)
        except ValueError:raise ValueError('地址须为整数或 0x 十六进制') from None
    if type(value) is not int or not 0<=value<2**32:raise ValueError('地址须为非负 32 位整数')
    return value


def read_json(path):
    with Path(path).open('rb') as stream:raw=stream.read(1024**2+1)
    if len(raw)>1024**2:raise ValueError('JSON 文件上限 1 MiB')
    return json.loads(raw)


def file_digest(path,cancel=None,copy_to=None):
    path=Path(path);before=path.stat()
    if not path.is_file() or not 0<before.st_size<=MAX_FILE:raise ValueError('固件须为非空文件，上限 512 MiB')
    digest=hashlib.sha256();size=0;target=Path(copy_to).open('xb') if copy_to else None
    try:
        with path.open('rb') as stream:
            while True:
                check(cancel);raw=stream.read(256*1024)
                if not raw:break
                size+=len(raw)
                if size>MAX_FILE:raise ValueError('固件在读取期间增长，超过大小限制')
                digest.update(raw)
                if target:target.write(raw)
        after=path.stat()
        if size!=before.st_size or (before.st_size,before.st_mtime_ns,before.st_ino)!=(after.st_size,after.st_mtime_ns,after.st_ino):raise ValueError('固件在读取期间变化，请重新生成清单')
        if target:target.flush();os.fsync(target.fileno())
    finally:
        if target:target.close()
    return size,digest.hexdigest()


def validate_document(document):
    if not isinstance(document,dict) or set(document)-{'format','version','name','firmware_version','files'} or document.get('format')!=FORMAT or type(document.get('version')) is not int or document['version']!=1:raise ValueError('固件清单格式须为 aibox-firmware version:1')
    for key in ('name','firmware_version'):
        if not isinstance(document.get(key),str) or not document[key].strip() or len(document[key])>128:raise ValueError(key+' 须为 1–128 字符')
    files=document.get('files')
    if not isinstance(files,list) or not 1<=len(files)<=32:raise ValueError('清单需要 1–32 个固件文件')
    ids=set();total=0
    for item in files:
        if not isinstance(item,dict) or set(item)-{'id','path','size','sha256','address'} or not re.fullmatch(IDENTIFIER,str(item.get('id',''))) or item['id'] in ids:raise ValueError('文件 id 须唯一且为字母开头标识符')
        ids.add(item['id'])
        if not isinstance(item.get('path'),str) or not item['path'] or len(item['path'])>4096 or Path(item['path']).suffix.lower() not in ('.bin','.hex'):raise ValueError('固件 path 须为 BIN/Intel HEX 文件路径')
        if type(item.get('size')) is not int or not 0<item['size']<=MAX_FILE or not isinstance(item.get('sha256'),str) or not re.fullmatch('[0-9a-f]{64}',item['sha256']):raise ValueError('文件大小或 SHA256 非法')
        total+=item['size']
        if item['path'].lower().endswith('.bin'):address(item.get('address'))
        elif 'address' in item:raise ValueError('HEX 内含地址，不接受额外基址')
    if total>MAX_TOTAL:raise ValueError('清单总文件大小限制 1 GiB')
    return document


def build(name,firmware_version,files,output=None,base_dir=None,cancel=None):
    if not isinstance(files,list) or not 1<=len(files)<=32:raise ValueError('需要 1–32 个文件')
    base=Path(base_dir or '.').resolve();target=(base/output).resolve() if output else None;root=target.parent if target else base
    entries=[];images=[];total=0
    for item in files:
        check(cancel)
        if not isinstance(item,dict) or set(item)-{'id','path','address'}:raise ValueError('文件参数只允许 id/path/address')
        source=(base/str(item.get('path',''))).resolve();size,digest=file_digest(source,cancel)
        total+=size
        if total>MAX_TOTAL:raise ValueError('清单总文件大小限制 1 GiB')
        entry=dict(id=item.get('id'),path=Path(os.path.relpath(source,root)).as_posix() if source.drive==root.drive else str(source),size=size,sha256=digest)
        if source.suffix.lower()=='.bin':entry['address']=address(item.get('address'))
        elif 'address' in item:raise ValueError('HEX 不接受额外基址')
        entries.append(entry);images.append(load_image(source,entry.get('address',0),cancel))
    document=dict(format=FORMAT,version=1,name=name,firmware_version=firmware_version,files=entries)
    validate_document(document);merge_images(images)
    if target:write_outputs({target:json.dumps(document,ensure_ascii=False,indent=2).encode('utf-8')})
    return dict(document=document,path=str(target) if target else None)


def load(path,base_dir=None):
    path=(Path(base_dir or '.')/path).resolve();return validate_document(read_json(path)),path.parent


def verify(path,base_dir=None,cancel=None):
    document,root=load(path,base_dir);files=[];images=[]
    for item in document['files']:
        check(cancel);source=(root/item['path']).resolve();size,digest=file_digest(source,cancel)
        if size!=item['size'] or digest!=item['sha256']:raise ValueError('固件哈希或大小与清单不符：'+item['id'])
        image=load_image(source,item.get('address',0),cancel);images.append(image)
        files.append(dict(item,path=str(source),segments=image.info()['segments']))
    merge_images(images)
    fingerprint=hashlib.sha256(json.dumps(document,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode('utf-8')).hexdigest()
    return dict(valid=True,name=document['name'],firmware_version=document['firmware_version'],manifest_sha256=fingerprint,files=files)


def bind_task(document,paths,serial,version):
    def bind(value):
        if isinstance(value,dict):return {k:bind(v) for k,v in value.items()}
        if isinstance(value,list):return [bind(v) for v in value]
        if isinstance(value,str):
            if value=='@unit.serial':return serial
            if value=='@release.version':return version
            if value.startswith('@image.'):
                key=value[7:]
                if key not in paths:raise ValueError('清单中无文件绑定：'+key)
                return paths[key]
        return value
    return bind(copy.deepcopy(document))


def validate_unit(serial, document, allow_retest=False):
    from aibox.core.automation import validate_task
    if not isinstance(serial,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,95}',serial):raise ValueError('序列号须为 1–96 位字母数字/点/下划线/短横线')
    if type(allow_retest) is not bool:raise ValueError('allow_retest 须为布尔值')
    validate_task(document)
    if 'simulation' in document:raise ValueError('虚拟串口测试不能作为逐台实物验收')
    if any(step['type']=='production' for step in document['steps']):raise ValueError('逐台任务不能嵌套 production 步骤')
    if 'report' in document:raise ValueError('逐台任务报告由当前流程统一生成，请移除 task.report')


def unit_task(document, files, serial, version):
    """Check manifest bindings both at preflight and again against the frozen copies."""
    from aibox.core.automation import validate_task
    by_id = {item['id']: item for item in files}

    def image(key):
        item = by_id.get(key[7:]) if isinstance(key, str) and key.startswith('@image.') else None
        if item is None:
            raise ValueError('烧录文件必须使用 @image.ID 清单绑定')
        return item

    prepared = copy.deepcopy(document)
    for step in prepared['steps']:
        params = step.get('params', {})
        if step['type'] == 'esp' and params.get('action') in ('flash', 'verify'):
            if params['action'] == 'flash':
                params.setdefault('board_id', serial)
            for offset, key in params.get('files', []):
                if address(offset) != image(key).get('address'):
                    raise ValueError('ESP 烧录文件/地址必须来自已冻结清单')
        if step['type'] == 'flash':
            params.setdefault('board_id', serial)
            item = image(params.get('firmware_path'))
            if Path(item['path']).suffix.lower() == '.bin':
                params['base'] = item['address']
    paths = {key: item['path'] for key, item in by_id.items()}
    return validate_task(bind_task(prepared, paths, serial, version), allow_bindings=False)


def run_unit(manifest,serial,document,report_dir='production',allow_retest=False,base_dir=None,cancel=None,writer=None,recorder=None,runner_factory=None):
    from aibox.core.automation import TaskRunner
    validate_unit(serial, document, allow_retest)
    base=Path(base_dir or '.').resolve();root=(base/report_dir).resolve();root.mkdir(parents=True,exist_ok=True)
    unit_key=hashlib.sha256(serial.encode()).hexdigest();units=root/'units';units.mkdir(exist_ok=True)
    with ResourceLease('production:'+str(root)+':'+serial):
        marker=units/(unit_key+'.json')
        if marker.exists() and not allow_retest:raise ValueError('序列号已有执行记录（含失败/中断）；复测须显式 allow_retest=true')
        attempt=uuid.uuid4().hex;session=root/'sessions'/attempt;session.mkdir(parents=True);frozen=session/'firmware';frozen.mkdir()
        stamp=datetime.now(timezone.utc).isoformat();result=dict(serial=serial,attempt_id=attempt,status='running',started_at=stamp,manifest=str((base/manifest).resolve()),report=str(session/'unit.json'),retest=marker.exists())
        # Reserve before verification. A crashed run remains visible and requires an explicit retest.
        from aibox.core.workspace import write_json
        write_json(marker,result)
        try:
            check(cancel);validated=verify(manifest,base,cancel)
            result.update(firmware_version=validated['firmware_version'],manifest_sha256=validated['manifest_sha256'])
            snapshots=[]
            for item in validated['files']:
                dest=frozen/(item['id']+Path(item['path']).suffix.lower());size,digest=file_digest(item['path'],cancel,dest)
                if size!=item['size'] or digest!=item['sha256']:raise ValueError('快照与已验证清单不符：'+item['id'])
                snapshots.append(dict(item,path=str(dest)))
            # Verify frozen addresses/overlap as well as bytes before any task can write hardware.
            merge_images([load_image(i['path'],i.get('address',0),cancel) for i in snapshots])
            task = unit_task(document, snapshots, serial, validated['firmware_version'])
            if writer:writer.push('PRODUCTION',json.dumps(dict(serial=serial,attempt=attempt,manifest=validated['manifest_sha256'])))
            report=(runner_factory or TaskRunner)(session,base,writer=writer,recorder=recorder,cancel=cancel).run(task)
            result.update(status=report['status'],task_report=report['report'],files=[{k:v for k,v in i.items() if k!='segments'} for i in snapshots])
        except Exception as exc:
            result.update(status='cancelled' if cancel is not None and cancel.is_set() else 'failed',error=str(exc))
        result['finished_at']=datetime.now(timezone.utc).isoformat()
        body=json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False)
        write_outputs({session/'unit.json':body.encode('utf-8'),session/'unit.html':('<!doctype html><meta charset="utf-8"><h1>'+html.escape(serial)+'</h1><pre>'+html.escape(body)+'</pre>').encode('utf-8')})
        write_json(marker,result)
        with ResourceLease('ledger:'+str(root)):
            with (root/'units.jsonl').open('a',encoding='utf-8') as stream:stream.write(json.dumps(result,ensure_ascii=False,allow_nan=False)+'\n');stream.flush();os.fsync(stream.fileno())
        if writer:writer.push('PRODUCTION',json.dumps(dict(serial=serial,status=result['status'],report=result['report'])))
        return result


def execute(operation,parameters=None,base_dir=None,cancel=None):
    p={} if parameters is None else parameters
    allowed={'build':{'name','firmware_version','files','output'},'verify':{'path'}}
    if operation not in allowed or not isinstance(p,dict) or set(p)-allowed[operation]:raise ValueError('未知清单操作或参数')
    return (build if operation=='build' else verify)(**p,base_dir=base_dir,cancel=cancel)

GUIDE=dict(manifest={'format':FORMAT,'version':1,'name':'board','firmware_version':'1.0.0','files':[{'id':'app','path':'app.bin','address':134217728,'size':4,'sha256':'actual SHA256 required'}]},build={'name':'board','firmware_version':'1.0.0','files':[{'id':'app','path':'app.bin','address':'0x08000000'}],'output':'release.json'},bindings=['@image.ID','@unit.serial','@release.version'],notes=['Manifest build/verify does not flash. SHA256 provides integrity, not authentication/signatures. Version is release metadata, not proof of the running device version; explicitly query/assert firmware version in the task.','production_start returns a job ID; task runs only after strict manifest checks and a second hashed immutable-by-convention snapshot copy. Flash steps may only use frozen @image.ID paths. ESP addresses must match the manifest.','Firmware size <=512 MiB each,32 files,1 GiB total. BIN address required; HEX embeds addresses. Overlap rejected.','Per report_dir, serial is unique across successful, failed, or interrupted attempts. Retest requires explicit allow_retest=true and creates a new attempt, never overwrites reports. Running units are OS locked.','Task must not nest production and must not choose a report path; generated task/unit JSON+HTML reports and units.jsonl retain attempts. No automatic serial increment, chip OTP programming or retry.','Use type=flash params backend=daplink|ymodem|xmodem, firmware_path=@image.app, port/baud for boot, optional probe_id/target for pyOCD. Native flash executes in a cancellable worker process. Probe requires exactly one matching probe and performs readback comparison. Boot reports transfer only, not Flash verification.','Existing esp task supports multiple frozen files/addresses and verify=true. Reuse serial/debug/assert steps for actual device checks. No implicit flash or device-version validation.','Cancellation/timeout during flashing leaves device state uncertain; reprogram and verify explicitly. Physical probe/boot/ESP validation is pending actual hardware.'])
