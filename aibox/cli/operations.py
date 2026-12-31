"""Whitelisted CLI session operations. Build help and validate from the same signatures."""
import inspect
import json
from typing import Literal, get_args, get_origin

from aibox.core.automation import PARAMS
from aibox.core.shared_devices import ConnectionChanged


def error(exc):
    code = ('CONNECTION_CHANGED' if isinstance(exc, ConnectionChanged) else 'INVALID_ARGUMENT' if isinstance(exc, (ValueError, TypeError))
            else 'TIMEOUT' if isinstance(exc, TimeoutError) else 'OPERATION_FAILED')
    result = dict(ok=False, error=dict(code=code, message=str(exc)))
    if hasattr(exc, 'result'):
        from aibox.core.automation import report_data
        result['data'] = report_data(exc.result)
    return result


def call(function, *args, **kwargs):
    return dict(ok=True, data=function(*args, **kwargs))


def _matches(value, annotation):
    if get_origin(annotation) is Literal:
        return value in get_args(annotation)
    if get_args(annotation):
        return any(_matches(value, item) for item in get_args(annotation))
    if annotation is float:
        return type(value) in (int, float)
    return type(value) is annotation


def invoke(commands, name, params):
    try:
        if name not in commands or not isinstance(params, dict):
            raise ValueError('Unknown operation or invalid object. See session tools.')
        fn = commands[name]
        signature = inspect.signature(fn)
        bound = signature.bind(**params)
        for key, value in bound.arguments.items():
            annotation = signature.parameters[key].annotation
            if not _matches(value, annotation):
                raise ValueError(f'{key} must match {annotation}')
        return fn(**params)
    except Exception as exc:
        return error(exc)


def describe(fn):
    return dict(name=fn.__name__, description=inspect.getdoc(fn),
                parameters={p.name: dict(type=str(p.annotation), required=p.default is p.empty,
                                         **({} if p.default is p.empty else {'default': p.default}))
                            for p in inspect.signature(fn).parameters.values()})


def registry(service=None):
    commands, guides = {}, {}

    def command(fn):
        commands[fn.__name__] = fn
        return fn

    def guide(name):
        def register(fn):
            guides[name] = fn
            return fn
        return register

    @command
    def capabilities() -> dict:
        """Discover task step parameter names, current project/log directory and service limits."""
        return dict(ok=True,data=service.info())

    @command
    def connections(view_id: str | None=None) -> dict:
        """List BLE, SSH and GDB targets held by this CLI session, without credentials or commands.
        Inspect connected, connection_id and views. An optional window view_id also checks its lifetime."""
        return call(service.connections, view_id)

    @command
    def connection_attach(kind: Literal['ble', 'ssh', 'gdb'], connection_id: str, client_pid: int) -> dict:
        """Bind a local window to an existing connection returned by connections. Pass the returned
        view_id on its operations, including explicit disconnect. Regular CLI use needs no attachment."""
        return call(service.connection_attach, kind, connection_id, client_pid)

    @command
    def connection_detach(view_id: str) -> dict:
        """Release one window view, including its own terminal/notification subscriptions.
        Does not stop the CLI session or disconnect the shared device."""
        return call(service.connection_detach, view_id)

    @command
    def project_inspect() -> dict:
        """Read the session's bound project settings with known credentials redacted. Does not switch an active GUI's project."""
        if service.project is None: return dict(ok=True,data=None)
        from aibox.core.automation import report_data
        devices=service.device_profile('list')
        return dict(ok=True,data=dict(path=str(service.project.path),name=service.project.name,settings=report_data(service.project.settings()),devices=devices))

    @guide('task')
    def task_guide() -> str:
        """Task structure, parameter whitelist and examples; read before constructing a new task."""
        import json
        return json.dumps(dict(format=dict(version=1,name='example',steps=[dict(id='request',type='http',params=dict(method='GET',url='http://127.0.0.1:8000/')),dict(id='check',type='assert',params=dict(source='request.status',op='eq',value=200))]),parameters={k:sorted(v) for k,v in PARAMS.items()},notes=['File paths are relative to the bound project/session directory.','Use a monitor step for passive board stability. Read from the session log directory, or specify input for replay. Set task timeout_s longer than the observation. Compare two saved reports via task compare.','For a board workflow use device_profile_tool workflow. A flash firmware_from must name a prior build with an explicit fresh artifact. With a pyOCD programmer (backend=daplink), startup.reset requests one hardware reset after verification.','Task reports and raw logs are stored under log_dir/jobs/job_id.','A GUI-owned serial port is sent through its exact command bridge, with no direct retry.','For ESP/RTU flashing, explicitly release the GUI port first.','BLE notify action subscribes before an optional write, then waits for expect text.','Linux steps explicitly execute remote Shell commands/SFTP after verified SSH authentication; read session guide linux.', 'Read docs/AI使用指南.md for examples.']),ensure_ascii=False)

    @command
    def devices_list() -> dict:
        """List serial ports and running GUIs, including their project/device ownership. Does not scan BLE."""
        def action():
            from serial.tools.list_ports import comports
            from aibox.core.runtime_info import list_runtime, serial_owners
            return dict(serial_ports=[dict(port=p.device,description=p.description,hwid=p.hwid) for p in comports()],
                        instances=[dict(item, serial_owners=serial_owners(item)) for item in list_runtime()])
        return call(action)

    @command
    def gui_control(pid: int, action: Literal['status','open','close'], port: str='', baud: int | None=None) -> dict:
        """Explicitly query/open/close serial in a selected running GUI. Use devices_list to choose its PID."""
        def control():
            from aibox.core.runtime_info import select_gui_bridge
            from aibox.core.ai_bridge import request_gui
            item=select_gui_bridge(action, port, pid)
            response=request_gui(item,dict(cmd=action,port=port,baud=baud))
            if not response.get('ok'): raise ValueError(response.get('error','GUI control failed'))
            return response
        return call(control)

    @command
    def task_validate(document: dict) -> dict:
        """Validate a version:1 declarative task without executing it. No arbitrary scripts."""
        from aibox.core.automation import validate_task
        def validate():
            validate_task(document)
            return dict(valid=True,name=document['name'],steps=len(document['steps']))
        return call(validate)

    @command
    def task_start(document: dict) -> dict:
        """Run a validated declarative task in background. Supports the current capabilities.task_steps whitelist, including build, crash, context, network, gdb and linux. Relative file paths use the bound project/session directory. Inspect capabilities for allowed parameters. Returns job_id immediately; one active task per session. Results include new JSON/HTML reports."""
        return call(service.start_task,document)

    @command
    def job_status(job_id: str, after: int=0) -> dict:
        """Get task state, result/report and incremental step events after a cursor; lost signals evicted events."""
        return call(service.job_status,job_id,after)

    @command
    def job_cancel(job_id: str) -> dict:
        """Request cancellation and connection cleanup. Poll until terminal state; already-written device data is not rolled back."""
        return call(service.cancel_job,job_id)

    @command
    def logs_read(job_id: str | None=None, grep: str | None=None, limit: int=200) -> dict:
        """Read bounded raw log evidence for a task, or this session's log directory."""
        return call(service.logs,job_id,grep,limit)

    @command
    def timeline_read(job_id: str | None=None, source: str | None=None, grep: str | None=None, limit: int=200) -> dict:
        """Read structured cross-channel events for a task or this session."""
        return call(service.timeline,job_id,source,grep,limit)

    @command
    def ble_scan(timeout: float=5, name: str='', service_uuid: str='') -> dict:
        """Scan native BLE advertisements, with optional name/service filters. Requires a system Bluetooth adapter."""
        from aibox.core.ble import scan
        return call(scan,timeout,name,service_uuid)

    @command
    def ble_connect(device: str, timeout: float=10) -> dict:
        """Connect and reserve a BLE peripheral; return GATT services. Identifier comes from ble_scan, not an invented MAC address."""
        return call(service.ble_connect,device,timeout)

    @command
    def ble_services(view_id: str | None=None) -> dict:
        """Inspect the connected peripheral's GATT services/properties."""
        return call(service.ble_call,'services',view_id=view_id)

    @command
    def ble_read(characteristic: str, view_id: str | None=None) -> dict:
        """Read a GATT characteristic by UUID; returns HEX and UTF-8 text."""
        return call(service.ble_call,'read',view_id=view_id,characteristic=characteristic)

    @command
    def ble_write(characteristic: str, hex_data: str, response: bool=True, chunk_size: int | None=None, interval_ms: float=0, view_id: str | None=None) -> dict:
        """Explicit GATT write, no replay. Oversized payloads require an explicit chunk_size. Query properties first."""
        from aibox.core.data_tools import parse_hex
        try: payload=parse_hex(hex_data)
        except ValueError as exc: return dict(ok=False,error=dict(code='INVALID_ARGUMENT',message=str(exc)))
        return call(service.ble_call,'write',view_id=view_id,characteristic=characteristic,data=payload,response=response,chunk_size=chunk_size,interval_ms=interval_ms)

    @command
    def ble_subscribe(characteristic: str, enabled: bool=True, view_id: str | None=None) -> dict:
        """Enable or stop Notify/Indicate. Read received notifications with ble_events."""
        return call(service.ble_call,'subscribe',view_id=view_id,characteristic=characteristic,enabled=enabled)

    @command
    def ble_events(after: int=0, limit: int=100, view_id: str | None=None) -> dict:
        """Incrementally read the last 1000 BLE notifications; keep next_cursor and inspect lost."""
        return call(service.ble_call,'events',view_id=view_id,after=after,limit=limit)

    @command
    def ble_disconnect(view_id: str | None=None) -> dict:
        """Disconnect the BLE peripheral for the session and all attached windows. Release its cross-process lease."""
        return call(service.ble_disconnect,view_id=view_id)

    @command
    def lora_tool(operation: Literal['decode','encode','airtime','payload','mac'], data: str='', parameters: dict | None=None, keys_env: dict | None=None) -> dict:
        """Offline LoRa/LoRaWAN codec, timing and payload templates; never transmits. Decode: HEX/Base64, version 1.0.4 or 1.1 (structure only), explicit full FCnt for data crypto. Encode: 1.0.4 only. keys_env maps app_key/nwk_s_key/app_s_key to environment variable names. Airtime takes full radio payload_bytes; region/DR is a timing preset, not a compliance check. Read session guide lora for examples."""
        from aibox.core.lora import execute
        return call(execute,operation,data,parameters,keys_env)

    @command
    def can_tool(operation: Literal['inspect','database','decode','encode','log','signals'], data: str='', parameters: dict | None=None) -> dict:
        """Offline CAN/CAN FD, J1939, DBC and timestamped logs. Never opens a CAN adapter or sends frames. Paths resolve against the bound project/session directory. Read session guide can for schema/examples. log returns bounded pages; signals returns numerical points with source time offsets."""
        from aibox.core.can_tools import execute
        return call(execute,operation,data,parameters,base_dir=service.base_dir)

    @command
    def device_profile_tool(operation: Literal['list','inspect','check','save','import','export','remove','select','task','scan','workflow'], profile_id: str='', parameters: dict | None=None) -> dict:
        """Manage profiles in the bound project. No device connections or sends. File mutations reject GUI-owned projects and active service jobs/BLE; manage the open project through its GUI. workflow previews build, flash, boot and version checks and optionally writes a new JSON file via output. Review commands, artifact and reset before running. save takes name/settings/board/notes/board_config; scan enumerates USB matches without opening ports. select with an explicit port rechecks the saved rule and updates the profile port; import/export take path. select changes saved settings for the next project load, not a running GUI. task prepares a validated task with exact @device.NAME value bindings and absolute resource paths; call task_start separately to execute. Read session guide device."""
        return call(service.device_profile,operation,profile_id,parameters)

    @guide('device')
    def device_guide() -> str:
        """Profile schema, resource paths and declarative task bindings."""
        import json
        return json.dumps(dict(format='aibox-device',version=1,operations=['list','inspect','check','save','import','export','remove','select','task','scan','workflow'],save_parameters={'board_config':{'usb':{'vid':'1A86','pid':'7523','serial':'my-board'},'firmware':'app.bin','flash':{'backend':'daplink'},'verify':{'boot':'READY','command':'version','expect':'1.0'}},'name':'sensor','board':'model','notes':'','settings':{'port':'COM9','baud':115200,'ble':{'device':'','characteristic':''},'protocol':{'template_path':'sensor.json'},'can':{'dbc_path':'vehicle.dbc'},'automation':{'task_path':'test.json'}}},bindings=['id','name','board','port','baud','ble_device','ble_characteristic','boot_firmware','probe_firmware','protocol_template','can_dbc','elf','build_project_dir','build_dir','gdb_host','gdb_port','ssh_host','ssh_port','ssh_user','ssh_key','ssh_fingerprint'],notes=['Profiles are project-local optional metadata; old version:1 projects still work.','Resource paths resolve from the project; imported profiles resolve paths from their own file first. Export rewrites paths and does not copy firmware/logs.','No automatic hardware actions. GUI applies only when all connections/jobs/recording/replay are idle.','Editing a profile does not apply it; current edits require an explicit save to update its checkpoint.','Saved inline protocol/task editor content takes precedence over source paths. Path-only entries load their file when applying/preparing.','task resolves exact strings such as @device.port; no scripts, expressions or substring interpolation. Empty/unknown bindings fail.','task returns an executable document with resource paths made absolute; call task_start only after explicit intent to run the task.','File mutations use OS locking and reject stale project snapshots and projects opened in a GUI.','check reports missing/invalid resources; selecting does not open ports or flash firmware.']),ensure_ascii=False)

    @command
    def protocol_tool(operation: Literal['validate','decode','encode','stream','test','replay','analyze'], data: str='', parameters: dict | None=None) -> dict:
        """Declarative binary framing, checksums, fields, building, test cases and offline recording replay. No hardware sends. For analyze, supply one frame per line or a local path and optional filters, then check warnings and verification. Other operations take template or template_path. Paths use the bound directory. Read session guide protocol. To actually send a generated frame, use an explicit serial task with hex_from referring to a previous protocol encode step. test returns passed=false when sample expectations fail."""
        from aibox.core.protocol import execute
        return call(execute,operation,data,parameters,base_dir=service.base_dir)

    @command
    def codec_tool(format: Literal['matter','cbor'], operation: Literal['decode','encode'], data: str='', parameters: dict | None=None) -> dict:
        """Offline Matter TLV / RFC 8949 CBOR typed JSON and byte spans. No commissioning, decryption or hardware sends. Decode data=HEX OR parameters.path=binary file. Encode parameters.document=typed document OR json=plain JSON (CBOR only). Read session guide codec."""
        from aibox.core.iot_codec import execute
        return call(execute,format,operation,data,parameters,base_dir=service.base_dir)

    @command
    def debug_tool(operation: Literal['scpi','rtt','itm'], parameters: dict | None=None) -> dict:
        """TCP SCPI query/explicit write, bounded RTT TCP capture (J-Link/OpenOCD server must already run), or offline page-0 ITM decode. Read session guide debug. Long captures should run as a debug task via task_start for cancellation. Never retries writes."""
        from aibox.core.debug_tools import execute
        return call(execute,operation,parameters,base_dir=service.base_dir,logger=lambda d,raw:service.writer.push(operation.upper()+'_'+d,raw.hex(' ')))

    @command
    def firmware_manifest(operation: Literal['build','verify'], parameters: dict) -> dict:
        """Create a new hashed BIN/HEX manifest or strictly verify it. No flashing. Paths relative to bound project. Read session guide production."""
        from aibox.core.release_tools import execute
        return call(execute,operation,parameters,base_dir=service.base_dir)

    @command
    def production_start(manifest: str, serial: str, document: dict, report_dir: str='production', allow_retest: bool=False) -> dict:
        """Explicitly run one unit with verified frozen firmware, duplicate serial protection and JSON/HTML reports. Task may flash hardware only when its steps explicitly request it. Returns a background job ID, cancel via job_cancel. Read session guide production."""
        return call(service.start_task,dict(version=1,name='Unit '+serial,steps=[dict(id='unit',type='production',params=dict(manifest=manifest,serial=serial,document=document,report_dir=report_dir,allow_retest=allow_retest))]))

    @command
    def diagnostics(operation: Literal['environment','soak']='environment', seconds: float=30) -> dict:
        """Read-only known dependency/platform metadata, or <=600s bounded offline codec/framing/capture/logging/plot test. No hardware, scans or environment/credential dump. Not physical endurance certification. Use diagnose task for cancellable long checks."""
        from aibox.core.diagnostics import execute
        return call(execute,operation,seconds)

    @command
    def build_tool(operation: Literal['inspect','run']='inspect', parameters: dict | None=None) -> dict:
        """Inspect or run an explicit CMake/Make/Ninja/PlatformIO/CubeIDE/Keil build. External tools required. For long builds use a build task and poll job_status. Returns bounded logs, diagnostics and hashed ELF/BIN/HEX artifacts. Read session guide stm32."""
        return call(service.development,'build',operation,parameters)

    @command
    def crash_tool(operation: Literal['inspect','symbolize','fault']='fault', parameters: dict | None=None) -> dict:
        """Offline ELF/source lookup or Cortex-M fault decode; no probe. Symbolization needs a matching ELF and external addr2line. Thumb address bit is normalized only for ARM ELF. Read session guide stm32."""
        return call(service.development,'crash',operation,parameters)

    @command
    def debug_snapshot(parameters: dict | None=None) -> dict:
        """Collect bounded project/instance/log/health/artifact evidence without hardware commands. Optional exact GUI PID; its log directory is authoritative. Known-field redaction only. Output is a new JSON file when requested."""
        return call(service.development,'context','collect',parameters)

    @command
    def network_diagnostics(operation: Literal['inspect','dns','tcp']='inspect', parameters: dict | None=None) -> dict:
        """Read local interfaces/IPv4 routes, resolve one host or check one explicit TCP port. No application bytes or port scanning. TCP connected=false is a diagnostic result; inspect it, not only ok. DNS timeout/cancel terminates its worker."""
        return call(service.development,'network',operation,parameters)

    @command
    def gdb_connect(elf: str, host: str='127.0.0.1', port: int=3333, gdb: str='', timeout: float=5) -> dict:
        """Explicitly connect a persistent GDB/MI client to an already-running GDB Server and matching ELF. Connecting may halt the target according to server behavior. No automatic reset, flash, monitor or shell. Read session guide stm32."""
        return call(service.gdb_connect,elf=elf,host=host,port=port,gdb=gdb,timeout=timeout)

    @command
    def linux_tool(operation: str, connection: dict, parameters: dict | None=None) -> dict:
        """One-shot Linux SSH exec/SFTP/list/stat/logs/diagnostics or explicit batch. probe reads an UNTRUSTED host fingerprint without authentication. Known-hosts or independently verified pin required for connection. Credentials via named environment variables or key file; never automatically trust/reconnect/replay. Use linux tasks for long deployment batches. Read session guide linux."""
        return call(service.linux_tool,operation,connection,parameters)

    @command
    def ssh_connect(connection: dict) -> dict:
        """Open one persistent SSH session for this CLI session. Requires explicit host/user and known_hosts or verified SHA256 host_fingerprint. Password/passphrase use *_env names; no agent forwarding. Does not open a terminal or run commands automatically."""
        return call(service.ssh_connect,connection)

    @command
    def ssh_operation(operation: str='status', parameters: dict | None=None, view_id: str | None=None) -> dict:
        """Explicit persistent SSH exec/SFTP/diagnostics or terminal_open/read/send/resize/close. exec exit_code!=0 is status=failed: inspect it. terminal_read returns bounded raw hex/error; keyboard input is not logged. Upload verifies staged SHA256 by default; overwrite needs atomic posix-rename. An explicit disconnect affects all views and the remote process may continue."""
        return call(service.ssh_operation,operation,parameters,view_id=view_id)

    @command
    def ssh_disconnect(view_id: str | None=None) -> dict:
        """Close this session’s SSH connection and channels for all attached windows. No automatic reconnect or replay; channel closure does not prove a remote process was killed."""
        return call(service.ssh_disconnect,view_id=view_id)

    @guide('linux')
    def linux_guide() -> str:
        import json
        from aibox.core.linux_tools import GUIDE
        return json.dumps(GUIDE,ensure_ascii=False)

    @command
    def gdb_operation(operation: str='status', parameters: dict | None=None, view_id: str | None=None) -> dict:
        """Structured GDB controls and diagnostics. watch_read takes 1–16 expressions on a paused target.
        watch_write takes expression, literal string value, and the same stop_id. Supply expected_value
        from the row to reject stale edits. Check confirmed and the returned value. Never retry a write
        automatically. evaluate stays read-only. No raw MI/CLI or function calls."""
        return call(service.gdb_operation,operation,parameters,view_id=view_id)

    @command
    def gdb_disconnect(view_id: str | None=None) -> dict:
        """Close this session’s GDB client for all attached windows and release ownership. Does not kill the external server; target behavior on disconnection is server-specific."""
        return call(service.gdb_disconnect,view_id=view_id)

    @guide('stm32')
    def stm32_guide() -> str:
        import json
        from aibox.core.gdb_bridge import OPERATIONS, WATCH_OPERATIONS
        return json.dumps(dict(build=dict(operation='inspect',parameters=dict(backend='cmake',project_dir='.',build_dir='build',configure=True,configure_args=['-G','Ninja'])),
            fault=dict(operation='fault',parameters=dict(core='cortex-m4',registers=dict(cfsr='0x8200',hfsr='0x40000000',bfar='0x20010000'))),
            snapshot=dict(tail_lines=100,include_settings=False,files=['build/app.elf']),
            gdb=dict(connect=dict(elf='build/app.elf',host='127.0.0.1',port=3333),operations=OPERATIONS + WATCH_OPERATIONS,
                     watch_read=dict(expressions=['counter', 'state.speed']),
                     watch_write=dict(expression='counter', value='0x2A', stop_id='<from watch_read status.stop_id>',
                                      expected_value='<exact value from the same variable row>')),
            network=dict(operation='tcp',parameters=dict(host='127.0.0.1',port=3333,timeout=3)),
            notes=['External toolchains, GDB/addr2line and GDB Server are not bundled or launched automatically.','Long builds use task_start with type build; failed builds stop later task steps.','Only explicit targets are probed; no implicit reset/flash/retry.','Raw logs and arbitrary build output may contain sensitive business data despite known-field redaction.','GUI windows may explicitly bind a CLI GDB connection. Execution state and breakpoints are shared. connection_detach releases a view. gdb_disconnect affects all clients.','The ELF must match the actual running firmware.']),ensure_ascii=False)

    @guide('production')
    def production_guide() -> str:
        import json
        from aibox.core.release_tools import GUIDE
        return json.dumps(GUIDE,ensure_ascii=True)

    @guide('debug')
    def debug_guide() -> str:
        import json
        from aibox.core.debug_tools import GUIDE
        return json.dumps(GUIDE,ensure_ascii=True)

    @guide('codec')
    def codec_guide() -> str:
        """Codec schema, limits and examples."""
        from aibox.core.iot_codec import guide as codec_schema
        import json
        return json.dumps(codec_schema(),ensure_ascii=False)

    @guide('protocol')
    def protocol_guide() -> str:
        """Protocol template schema, frame boundaries, record schema and examples."""
        import json
        from aibox.core.protocol import CHECKS,FORMATS,OPERATIONS
        return json.dumps(dict(operations=list(OPERATIONS),types=list(FORMATS)+['bytes','text'],checksums=list(CHECKS),template={'version':1,'name':'sample','header':'aa55','fixed_size':5,'checksum':{'algorithm':'SUM8'},'fields':[{'name':'value','offset':2,'type':'u16','endian':'little'}]},notes=['Use analyze on complete HEX frames, one per line, or parameters.path with a local file. For JSONL choose one flow via filters. Inspect warnings, verification and all unmatched samples before using the editable template.','All offsets are bytes from frame start. Fields must not overlap headers/length/checksum/footer; disjoint integer bit fields can share storage.','Choose fixed_size OR length={offset,size:1|2|4,endian,adjust}. Frame total = length value + adjust, max4096. Variable streams require a header.','Checksum lives immediately before footer. Range start inclusive/end exclusive, end defaults to checksum location.','Field scale/bias map raw to physical values; encode rejects nonintegral quantization and overflow. choices maps raw integer strings to unique labels. const is a physical value or label.','stream accepts data HEX OR chunks list, max1MiB; pending bytes, invalid candidates and noise are reported.','test cases: {data,values:{field:expected}} OR {data,expect_error:true}; failed expectations produce passed=false.','Replay JSONL records: {time_s,source,channel,direction:RX|TX,data:HEX,boundary:false}. Parser state is isolated per source/channel/direction. boundary=true forbids joining adjacent messages (UDP).','Replay inputs <=8MiB/20000 records/4MiB raw, max128 flows. Filter source/channel/direction; offset/limit pages at most1000 frames.','Software timestamps mark acquisition, not wire-level ordering. A frame timestamp is the time of its last chunk. Replay never sends.','CLI: aibox protocol OP --parameters JSON [--data HEX/JSONL]. Automation: protocol step with optional input_from=prior.reply_hex; serial step may use hex_from=build.hex.']),ensure_ascii=False)

    @guide('can')
    def can_guide() -> str:
        """CAN frame fields, log formats, DBC and offline examples."""
        import json
        return json.dumps(dict(operations=['inspect','database','decode','encode','log','signals'],transport='offline',frame={'id':'0x123','extended':False,'fd':False,'brs':False,'esi':False,'remote':False,'data':'1122','dlc':2,'timestamp':0,'channel':'can0'},notes=['ID hex needs 0x. DBC uses exact ID AND standard/extended flag.','DLC is the wire code: 9 means 12 bytes. FD lengths: 0-8,12,16,20,24,32,48,64.','candump FD flags: BRS=1, ESI=2, Linux FDF=4 is accepted and normalized to fd=true.','Classic RTR: empty data and requested dlc 0-8. Error frames unsupported.','Logs: candump -L or native JSONL, nondecreasing timestamps, max 8 MiB/20000 frames.','log parameters: path,format,filters (id/mask/extended/channel),offset,limit (max1000). data accepts inline logs instead of path.','DBC: provide dbc_path (cp1252) OR dbc_text (Unicode).','signals: log parameters plus DBC and signal=Message.Signal. Returns time_s/value/unit; skipped decode errors are counted.','J1939 fields are an ID interpretation; no transport reassembly or SPN database.'],examples=[dict(operation='inspect',parameters={'frame':{'id':'0x18FEF100','extended':True,'data':'0001020304050607'}}),dict(operation='decode',parameters={'dbc_path':'vehicle.dbc','frame':{'id':'0x123','data':'7d00fb1234010000'}}),dict(operation='encode',parameters={'dbc_path':'vehicle.dbc','message':'Vehicle','signals':{'Speed':12.5,'Temperature':-45,'Pressure':2330,'Mode':1}}),dict(operation='log',parameters={'path':'capture.log','format':'candump','filters':{'id':'0x123'},'limit':100}),dict(operation='signals',parameters={'path':'capture.log','dbc_path':'vehicle.dbc','signal':'Vehicle.Speed'})]),ensure_ascii=False)

    @guide('lora')
    def lora_guide() -> str:
        """LoRa operations, key/counter rules, region presets and payload field examples."""
        import json
        from aibox.core.lora import REGION_RATES
        return json.dumps(dict(operations=['decode','encode','airtime','payload','mac'],versions={'1.0.4':'decode/build/MIC/AES','1.1':'structure only; no keys/crypto'},region_rates=REGION_RATES,examples=[dict(operation='decode',data='AAQDAgEEAwIBBQQDAgUEAwItEGqZDhI=',parameters={'encoding':'base64'},keys_env={'app_key':'LORA_APP_KEY'}),dict(operation='airtime',parameters={'payload_bytes':13,'region':'EU868','data_rate':5}),dict(operation='payload',data='2909e40c',parameters={'fields':[{'name':'temperature','offset':0,'type':'i16','scale':0.01},{'name':'battery_mv','offset':2,'type':'u16'}]})],notes=['No frame-counter rollover guesses: provide full 32-bit fcnt for data crypto.','MIC invalid blocks payload decryption.','No keys are stored in projects; keys_env contains variable names only.','Serial LoRa modules use existing serial tasks, followed by a lora payload step with input_from.','No radio capture/AT dialect is assumed.']),ensure_ascii=False)

    @command
    def resource_convert(kind: Literal['image','font','color'], parameters: dict) -> dict:
        """Convert display resources using the existing core. image: source/output plus converter parameters; font: fonts/output/chars; color: value. Outputs must be new files."""
        if {'converter','cancel'} & parameters.keys():
            return dict(ok=False,error=dict(code='INVALID_ARGUMENT',message='Internal converter/cancel overrides are not exposed'))
        from aibox.core.resources import convert_image,convert_font,color_values
        return call({'image':convert_image,'font':convert_font,'color':color_values}[kind],**parameters)

    @command
    def calculator(name: str, parameters: dict) -> dict:
        """Calculate engineering values. Unknown names return available calculators and parameter defaults."""
        def calculate():
            from aibox.core.calculator_catalog import CALCULATORS,parse_parameters
            if name not in CALCULATORS:
                return {key:dict(label=item[0],fields=[dict(name=f[0],description=f[1],default=f[2]) for f in item[2]]) for key,item in CALCULATORS.items()}
            params=parse_parameters(name,parameters)
            return dict(parameters=params,result=CALCULATORS[name][1](**params))
        return call(calculate)

    return commands, guides
