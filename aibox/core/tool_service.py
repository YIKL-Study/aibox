"""Local AI tool service. Shared task core; no model API, shell or GUI imports."""
import copy
import threading
import uuid
from collections import deque
from contextlib import nullcontext
from pathlib import Path

from aibox.core.shared_devices import ConnectionChanged, KINDS, SharedDevice
from aibox.core.automation import SerialFailure, TaskRunner, validate_task, report_data
from aibox.core.log_writer import LogWriter
from aibox.core.timeline import EventRecorder, query_timeline


class ToolService:
    def __init__(self, log_dir='logs', project=None):
        from aibox.core.workspace import Project
        self.project=Project.open(project) if project else None
        self.log_dir=Path(self.project.log_dir if self.project else log_dir).resolve()
        self.base_dir=self.project.path.parent if self.project else Path.cwd()
        self._jobs={}; self._lock=threading.RLock(); self._closed=False; self.ble=None
        self._gdb=None; self._gdb_connecting=False; self._gdb_cancel=threading.Event()
        self._development_calls=set()
        self._ssh=None; self._ssh_scope=None; self._ssh_connecting=False
        self._ble_lock=threading.RLock()
        self._devices = {}
        self._ble_connecting = self._reaping = False
        self._stop_views = threading.Event()
        self.writer=LogWriter(self.log_dir); self.recorder=EventRecorder(self.log_dir,self.project.path if self.project else None)
        self.writer.event_sink=self.recorder.from_log

    def _view(self, kind, view_id):
        """Check identity while taking the exact device reference, never just its address."""
        if view_id is None:
            return None
        device = self._devices.get(kind)
        if self._closed or not device or view_id not in device.views:
            raise ConnectionChanged()
        return device.views[view_id]

    def view_pid(self, view_id):
        """Return only the PID of a registered window for the activity history."""
        if isinstance(view_id, str) and view_id:
            with self._lock:
                for device in self._devices.values():
                    if view_id in device.views:
                        return device.views[view_id].pid
        return None

    def connections(self, view_id=None):
        with self._lock:
            states = {}
            for kind in KINDS:
                device = self._devices.get(kind)
                if device:
                    states[kind] = device.status(device.views.get(view_id))
                else:
                    states[kind] = dict(connected=False, connecting=getattr(self, '_' + kind + '_connecting', False),
                                        connection_id=None, views=0)
            if view_id is not None and not any(view_id in device.views for device in self._devices.values()):
                raise ConnectionChanged()
            return states

    def connection_attach(self, kind, connection_id, client_pid):
        from aibox.core.runtime_info import _pid_alive
        if type(client_pid) is not int or not 0 < client_pid < 2 ** 31 or not _pid_alive(client_pid):
            raise ValueError('绑定需要当前窗口的有效进程号')
        with (self._ble_lock if kind == 'ble' else nullcontext()), self._lock:
            device = self._devices.get(kind)
            if self._closed or device is None:
                raise ConnectionChanged()
            result = device.attach(connection_id, client_pid)
            if not self._reaping:
                self._reaping = True
                threading.Thread(target=self._watch_views, daemon=True).start()
            return result

    def connection_detach(self, view_id):
        with self._lock:
            device = next((d for d in self._devices.values() if view_id in d.views), None)
            if device is None:
                return dict(detached=False)
        with (self._ble_lock if device.kind == 'ble' else nullcontext()):
            with self._lock:
                if self._devices.get(device.kind) is not device or view_id not in device.views:
                    return dict(detached=False)
                view = device.views.pop(view_id)
            device.release(view_id, view)
        return dict(detached=True)

    def reap_views(self, alive):
        with self._lock:
            clients = [(key, view.pid) for d in self._devices.values() for key, view in d.views.items()]
        for key, pid in clients:
            if not alive(pid):
                try:
                    self.connection_detach(key)
                except (RuntimeError, OSError):
                    pass  # Local view revoked. Never disconnect other users on failed cleanup.

    def _watch_views(self):
        from aibox.core.runtime_info import _pid_alive
        while not self._stop_views.wait(5):
            self.reap_views(_pid_alive)
            with self._lock:
                if not any(d.views for d in self._devices.values()):
                    self._reaping = False
                    break

    def info(self):
        from aibox import __version__
        from aibox.core.automation import PARAMS
        from aibox.core.ssh_session import OPERATION_KEYS
        return dict(version=__version__,transport='cli',shared_connections=list(KINDS),log_dir=str(self.log_dir),project_path=str(self.project.path) if self.project else None,
                    development_operations={'build':['inspect','run'],'crash':['inspect','symbolize','fault'],'network':['inspect','dns','tcp'],'context':['collect']},
                    gdb_transport='Persistent structured GDB/MI; external GDB Server and ELF required',
                    ssh_operations=sorted(OPERATION_KEYS),
                    linux_transport='Verified SSH host keys, explicit remote exec/SFTP/PTY; independent persistent session',
                    task_steps={k:sorted(v) for k,v in PARAMS.items()},job_limit=64,active_job_limit=1,
                    device_operations=['list','inspect','check','save','import','export','remove','select','task','scan','workflow'],active_device=self.project.data.get('devices',{}).get('active') if self.project else None,
                    protocol_operations=['validate','decode','encode','stream','test','replay'],protocol_transport='local capture/replay; explicit serial task for sends',
                    can_operations=['inspect','database','decode','encode','log','signals'],can_transport='offline',
                    debug_operations=['scpi','rtt','itm'],debug_transport='raw TCP RTT/SCPI; offline ITM',
                    codec_formats=['matter','cbor'],codec_operations=['decode','encode'],codec_transport='offline',
                    lora_operations=['decode','encode','airtime','payload','mac'],ble_connected=bool(self.ble and self.ble.connected))

    def development(self, domain, operation, parameters=None):
        from aibox.core.stm32_tools import execute
        from aibox.core.process_tools import ToolScope
        scope = ToolScope()
        with self._lock:
            if self._closed:
                raise ValueError('Tool service is closed')
            context = dict(logging=self.writer.health(), jobs=[dict(id=j['id'], state=j['state'], log_dir=j['log_dir'],
                           error=j.get('error'), report=(j.get('result') or {}).get('report')) for j in self._jobs.values()])
            session = self._gdb
            ssh = self._ssh
            self._development_calls.add(scope)
        try:
            if session:
                context['gdb'] = session.status()
            if ssh:
                context['ssh'] = ssh.status()
            return execute(domain, operation, parameters, self.base_dir, self.log_dir,
                           self.project.path if self.project else None, cancel=scope.cancel,
                           register=scope.register, context=context)
        finally:
            scope.close()
            with self._lock:
                self._development_calls.discard(scope)

    def linux_tool(self, operation, connection, parameters=None):
        from aibox.core.linux_tools import execute
        from aibox.core.process_tools import ToolScope
        scope=ToolScope()
        with self._lock:
            if self._closed:raise ValueError('Tool service is closed')
            self._development_calls.add(scope)
        try:
            return execute(operation,connection,parameters,base_dir=self.base_dir,cancel=scope.cancel,register=scope.register)
        finally:
            scope.close()
            with self._lock:self._development_calls.discard(scope)

    def ssh_connect(self, connection):
        from aibox.core.ssh_session import SSHSession
        from aibox.core.process_tools import ToolScope
        scope=ToolScope()
        with self._lock:
            if self._closed or self._ssh is not None or self._ssh_connecting:raise ValueError('服务已关闭或已有 SSH 会话，请先断开')
            self._ssh_connecting=True;self._ssh_scope=scope
        try:
            session=SSHSession(connection,base_dir=self.base_dir,cancel=scope.cancel,register=scope.register)
            with self._lock:
                if self._closed or scope.cancel.is_set():raise ValueError('SSH 连接已取消')
                self._ssh=session
                self._devices['ssh'] = SharedDevice('ssh', session)
            return session.status()
        except BaseException:
            scope.close()
            with self._lock:
                if self._ssh_scope is scope:self._ssh_scope=None
            raise
        finally:
            with self._lock:self._ssh_connecting=False

    def ssh_operation(self, operation='status', parameters=None, view_id=None):
        with self._lock:
            view = self._view('ssh', view_id)
            session, scope = self._ssh, self._ssh_scope
        if session is None:
            if operation=='status':return dict(connected=False,connecting=self._ssh_connecting)
            raise ValueError('请先连接 SSH')
        if view:
            if operation.startswith('terminal_'):
                return view.terminal.operation(operation, parameters, cancel=scope.cancel)
            if operation == 'status':
                status = session.operation(operation, parameters, cancel=scope.cancel)
                return dict(status, **view.terminal.status())
        return session.operation(operation,parameters,cancel=scope.cancel)

    def ssh_disconnect(self, view_id=None):
        with self._lock:
            self._view('ssh', view_id)
            self._devices.pop('ssh', None)
            scope,self._ssh_scope=self._ssh_scope,None
            self._ssh=None
        if scope:scope.close()
        return dict(connected=False)

    def gdb_connect(self, **parameters):
        from aibox.core.gdb_bridge import GdbSession
        with self._lock:
            if self._closed or self._gdb_connecting or self._gdb is not None:
                raise ValueError('服务已关闭或已有 GDB 会话；先断开再连接')
            self._gdb_connecting = True
            self._gdb_cancel = threading.Event()
            cancel = self._gdb_cancel
        session = None
        try:
            session = GdbSession(**parameters, base_dir=self.base_dir, cancel=cancel)
            with self._lock:
                if self._closed or cancel.is_set():
                    raise ValueError('GDB 连接已取消')
                self._gdb = session
                self._devices['gdb'] = SharedDevice('gdb', session)
            return session.status()
        except BaseException:
            if session:
                session.close()
            raise
        finally:
            with self._lock:
                self._gdb_connecting = False

    def gdb_operation(self, operation='status', parameters=None, view_id=None):
        with self._lock:
            self._view('gdb', view_id)
            session = self._gdb
        if session is None:
            if operation == 'status':
                return dict(connected=False, connecting=self._gdb_connecting)
            raise ValueError('先连接 GDB Server')
        return session.operation(operation, parameters)

    def gdb_disconnect(self, view_id=None):
        with self._lock:
            self._view('gdb', view_id)
            self._devices.pop('gdb', None)
            self._gdb_cancel.set()
            session, self._gdb = self._gdb, None
        if session:
            session.close()
        return dict(connected=False)

    def device_profile(self,operation,profile_id='',parameters=None):
        from aibox.core.device_profiles import execute
        from aibox.core.workspace import Project
        mutation=operation in ('save','import','remove','select')
        with (self._ble_lock if mutation else nullcontext()),self._lock:
            if self._closed:raise ValueError('Tool service is closed')
            if self.project is None:raise ValueError('Bind a project when starting a CLI session to use device profiles')
            if operation in ('save','import','remove','select') and (self.ble is not None or any(j['state'] in ('running','cancelling') for j in self._jobs.values())):raise ValueError('Stop active jobs/BLE before editing or selecting device profiles')
            project=Project.open(self.project.path)
            result=execute(project,operation,profile_id,parameters)
            self.project=project
            self.recorder.record('device',operation,dict(profile_id=profile_id or None))
            return result

    def start_task(self, document, base_dir=None):
        validate_task(document, allow_bindings=False)
        document=copy.deepcopy(document)
        with self._lock:
            if self._closed: raise ValueError('Tool service is closed')
            if any(j['state'] in ('running','cancelling') for j in self._jobs.values()): raise ValueError('A task is already active; query or cancel it first')
            if len(self._jobs)>=64:
                del self._jobs[next(iter(self._jobs))]
            key=uuid.uuid4().hex; root=self.log_dir/'jobs'/key
            writer=LogWriter(root); recorder=EventRecorder(root,self.project.path if self.project else None); writer.event_sink=recorder.from_log
            job=dict(id=key,state='running',events=deque(maxlen=500),seq=0,result=None,error=None,log_dir=str(root))
            from aibox.core.collaboration import task_activity
            activity = task_activity('session', document, self.log_dir, job_id=key,
                                     session_id=getattr(self, 'session_id', None),
                                     project=self.project.path if self.project else None)
            def on_step(event):
                activity.step(event)
                with self._lock:
                    job['seq']+=1; job['events'].append(dict(seq=job['seq'],**report_data(event)))
            runner=TaskRunner(root,base_dir or self.base_dir,recorder,writer,on_step=on_step)
            runner.monitor_dir = self.log_dir
            runner.monitor_writer = self.writer
            # Bridge only when the exact requested serial port is already opened by a GUI.
            def serial(params,ctx):
                from aibox.core.runtime_info import select_gui_bridge
                timeout=params.get('timeout',3)
                instance=select_gui_bridge('send',params['port'],owner_only=True)
                if instance is None: return ctx._serial(params)
                if params.get('capture_s'): raise ValueError('GUI bridge does not support capture_s; use expect or close GUI serial first')
                from aibox.core.ai_bridge import request_gui
                from aibox.core.serial_params import serial_payload
                payload=serial_payload(params)
                with ctx.bridge_permit() as permit:
                    reply=request_gui(instance, dict(cmd='send',port=params['port'],baud=params.get('baud'),hex=payload.hex(),
                                                     permit=permit,expect=params.get('expect'),timeout=timeout,
                                                     **{k: params[k] for k in ('serial_params', 'match') if k in params}))
                if not reply['ok']: raise SerialFailure(reply)
                return reply
            runner.handlers['serial']=serial; job['runner']=runner; self._jobs[key]=job
            def work():
                result=None; error=None; state='failed'
                try:
                    result=runner.run(document); state=result['status']
                except Exception as exc: error=str(exc)
                finally:
                    try: writer.close(); recorder.close()
                    except Exception as exc: error='Log cleanup failed: '+str(exc); state='failed'
                    if getattr(writer,'error',None):error='Log write failed: '+writer.error;state='failed'
                # Terminal state means report AND queued evidence have finished writing.
                with self._lock: job.update(state=state,result=result,error=error)
                activity.finish(state, result)
            job['thread']=threading.Thread(target=work,daemon=True); job['thread'].start()
            return dict(job_id=key,state='running',log_dir=str(root))

    def job_status(self, job_id, after=0):
        if type(after) is not int or after<0: raise ValueError('Cursor must be a nonnegative integer')
        with self._lock:
            job=self._jobs.get(job_id)
            if job is None: raise ValueError('Unknown or expired job ID')
            events=[dict(e) for e in job['events'] if e['seq']>after]
            return dict(job_id=job_id,state=job['state'],result=job['result'],error=job['error'],log_dir=job['log_dir'],events=events,
                        next_cursor=events[-1]['seq'] if events else max(after,job['seq']),lost=max(0,job['seq']-len(job['events'])-after))

    def cancel_job(self, job_id):
        with self._lock:
            job=self._jobs.get(job_id)
            if job is None: raise ValueError('Unknown or expired job ID')
            if job['state'] in ('running','cancelling'):
                job['state']='cancelling'
                job['runner'].request_cancel()
                threading.Thread(target=job['runner'].cancel,daemon=True).start()
            return dict(job_id=job_id,state=job['state'])

    def logs(self, job_id=None, grep=None, limit=200):
        from aibox.core.log_query import query_lines
        if type(limit) is not int or not 1<=limit<=1000: raise ValueError('Log limit must be 1–1000')
        root=self.job_status(job_id)['log_dir'] if job_id else self.log_dir
        return dict(log_dir=str(root),lines=list(query_lines(root,grep=grep,tail=limit)))

    def timeline(self, job_id=None, source=None, grep=None, limit=200):
        root=self.job_status(job_id)['log_dir'] if job_id else self.log_dir
        return query_timeline(root,source=source,grep=grep,limit=limit)

    def ble_connect(self, device, timeout=10):
        from aibox.core.ble import BLESession
        with self._ble_lock:
            with self._lock:
                if self._closed:
                    raise ValueError('Tool service is closed')
                if self.ble is not None:
                    raise ValueError('Disconnect existing BLE session first')
                self._ble_connecting = True
            try:
                session = BLESession(device, timeout, logger=self.writer.push)
                try:
                    result = session.connect()
                    with self._lock:
                        if self._closed:
                            raise ValueError('BLE 连接已取消')
                        self.ble = session
                        self._devices['ble'] = SharedDevice('ble', session)
                    return dict(device=device, services=result)
                except BaseException:
                    session.close()
                    raise
            finally:
                with self._lock:
                    self._ble_connecting = False

    def ble_call(self, method, view_id=None, **kwargs):
        with self._ble_lock:
            with self._lock:
                self._view('ble', view_id)
                device = self._devices.get('ble')
            if device is None:
                raise ValueError('No BLE session; call ble_connect first')
            if method == 'subscribe':
                return device.subscribe(view_id, **kwargs)
            return getattr(device.session, method)(**kwargs)

    def ble_disconnect(self, view_id=None):
        with self._ble_lock:
            with self._lock:
                self._view('ble', view_id)
                self._devices.pop('ble', None)
                session, self.ble = self.ble, None
            if session is not None:
                session.close()
            return dict(connected=False)

    def close(self):
        with self._lock:
            if self._closed: return
            self._closed=True; jobs=list(self._jobs.values())
            self._stop_views.set()
            development=list(self._development_calls)
            self._gdb_cancel.set()
        for scope in development:scope.close()
        self.ssh_disconnect()
        for job in jobs:
            if job['state'] in ('running','cancelling'): self.cancel_job(job['id'])
        for job in jobs: job['thread'].join(12)
        self.gdb_disconnect(); self.ble_disconnect(); self.writer.close(); self.recorder.close()
