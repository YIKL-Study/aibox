"""Cancellable native flasher subprocess. No shell, retry, or implicit erase-all."""
from contextlib import ExitStack
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from aibox.core.debug_tools import number,count
from aibox.core.firmware import load_image


def run_flash(backend, firmware_path, port='', baud=115200, base=0x08000000, probe_id='', target='',
              timeout=300, cancel=None, startup=None, usb=None, frequency=None, board_id=''):
    from aibox.core.firmware_library import Library

    def program(private):
        return _run_flash(backend, private, port=port, baud=baud, base=base, probe_id=probe_id, target=target,
                          timeout=timeout, cancel=cancel, startup=startup, usb=usb, frequency=frequency)

    return Library().flash(firmware_path, backend, program, board_id=board_id, base=base,
                           probe_id=probe_id, port=port, target=target, cancel=cancel)


def _run_flash(backend,firmware_path,port='',baud=115200,base=0x08000000,probe_id='',target='',timeout=300,cancel=None,startup=None,usb=None,frequency=None):
    from aibox.flash.preflight import validate_options
    validate_options(base=base, probe_id=probe_id or None, target=target or None, frequency=frequency)
    if frequency is not None and backend != 'daplink':
        raise ValueError('仅 pyOCD 支持 SWD 频率')
    if backend not in ('daplink','ymodem','xmodem'):raise ValueError('flash backend=daplink/ymodem/xmodem')
    count(baud,1200,2000000,'波特率');number(timeout,1,3600,'烧录超时');count(base,0,2**32-1,'BIN 基址')
    path=Path(firmware_path).resolve();load_image(path,base,cancel)
    if backend!='daplink' and (not isinstance(port,str) or not port):raise ValueError('串口 Boot 烧录须提供 port')
    from aibox.core.runtime_info import serial_port_in_use
    if startup is not None:
        from aibox.core.board_workflow import validate_startup
        validate_startup(dict(backend=backend, port=port, baud=baud, startup=startup))
    if (backend!='daplink' or startup is not None) and serial_port_in_use(port):raise ValueError('烧录串口被其他工具箱实例占用')
    with tempfile.TemporaryDirectory(prefix='aibox-flash-') as directory:
        request=Path(directory)/'request.json';response=Path(directory)/'response.json'
        request.write_text(json.dumps(dict(backend=backend,firmware_path=str(path),port=port,baud=baud,base=base,probe_id=probe_id,target=target,frequency=frequency,startup=startup,usb=usb,response=str(response))),encoding='utf-8')
        args=[sys.executable,'--aibox-flash-worker',str(request)] if getattr(sys,'frozen',False) else [sys.executable,'-m','aibox.core.flash_job',str(request)]
        if cancel is not None and cancel.is_set():raise ValueError('烧录已取消，未开始')
        process=subprocess.Popen(args,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        end=time.monotonic()+timeout+(startup or {}).get("timeout", 0)
        try:
            while process.poll() is None:
                if cancel is not None and cancel.is_set():raise ValueError('烧录已取消；设备状态可能不完整，需重新完整烧录校验；未自动重试')
                if time.monotonic()>end:raise TimeoutError('烧录超时；设备状态可能不完整，未自动重试')
                time.sleep(.05)
            if not response.exists():raise ValueError('烧录子进程异常退出，结果未知；未自动重试')
            result=json.loads(response.read_text(encoding='utf-8'))
            if process.returncode or not result.get('ok'):raise ValueError(result.get('error','烧录失败'))
            return result
        finally:
            if process.poll() is None:
                process.terminate()
                try:process.wait(timeout=2)
                except subprocess.TimeoutExpired:process.kill();process.wait(timeout=2)


def _application_framing(settings):
    from aibox.core.serial_params import framing
    values = framing(settings.get('serial_params', {}))
    values['bytesize'] = values.pop('databits')
    return values


def _monitor(p):
    import os
    import serial
    from aibox.core.serial_params import confirm_framing
    options = _application_framing(p['startup'])
    port = serial.Serial(port=p['port'], baudrate=p['baud'], timeout=.05, write_timeout=2,
                         **options, **({'exclusive': True} if os.name != 'nt' else {}))
    try:
        confirm_framing(port, options)
        return port
    except Exception:
        port.close()
        raise


def _startup(connection, settings, target=None):
    from aibox.core.serial_reply import read_reply
    connection.timeout = .05
    if target is None and settings.get('serial_params'):
        # X/YMODEM itself remains 8N1. Only switch after the final ACK.
        from aibox.core.serial_params import confirm_framing
        options = _application_framing(settings)
        connection.apply_settings(options)
        confirm_framing(connection, options)
    if target is not None:
        # A previous boot must never satisfy the check for the newly verified image.
        connection.reset_input_buffer()
        target.reset()
    started = time.monotonic()
    found, data = read_reply(connection, settings['expect'], settings['timeout'],
                             lambda _: None, max_bytes=1024**2, match=settings.get('match', 'contains'))
    return dict(expected_found=found, reply_text=data.decode('utf8', errors='replace'),
                received_bytes=len(data), elapsed_ms=round((time.monotonic() - started) * 1000))


def worker(request):
    p=json.loads(Path(request).read_text(encoding='utf-8'));result={'ok':False}
    try:
        from aibox.core.debug_tools import ResourceLease
        if p.get('usb') is not None:
            from aibox.core.board_profiles import confirm_port, validate_board
            rule = validate_board(dict(usb=p['usb']))
            confirm_port(dict(board_config=rule), p['port'])
        startup = p.get('startup')
        if startup is not None:
            from aibox.core.board_workflow import validate_startup
            validate_startup(p)
        if p['backend']=='daplink':
            from aibox.flash.daplink import connect_probe, reserve_probe
            from aibox.flash.preflight import check_regions, snapshot, validate_options, verify_image
            from pyocd.flash.file_programmer import FileProgrammer

            with ExitStack() as resources:
                frequency = p.get('frequency')
                validate_options(base=p['base'], frequency=frequency, target=p['target'] or None,
                                 probe_id=p['probe_id'] or None)
                path, image, sha = resources.enter_context(snapshot(p['firmware_path'], p['base']))
                probe = reserve_probe(resources, p['probe_id'] or None, exact_id=False)
                if startup:
                    connection = resources.enter_context(_monitor(p))
                options = {'frequency': frequency} if frequency is not None else {}
                session = connect_probe(resources, probe, target_override=p['target'] or None, **options)
                check_regions(image, session.target)
                FileProgrammer(session).program(path, base_address=p['base'])
                verify_image(image, session.target)
                result = dict(ok=True, backend='daplink', probe_id=probe.unique_id, verified=True, sha256=sha)
                if startup:
                    result['startup'] = _startup(connection, startup, session.target)
        else:
            import os
            import serial
            from aibox.flash.uart import YmodemFlasher,XmodemFlasher
            factory=YmodemFlasher if p['backend']=='ymodem' else XmodemFlasher
            with ResourceLease('boot:'+p['port'].casefold()):
                # The parent already checked other GUI ownership before spawning.
                # Its own production reservation must not reject this delegated worker.
                with serial.Serial(port=p['port'],baudrate=p['baud'],timeout=1,write_timeout=2,**({'exclusive':True} if os.name!='nt' else {})) as connection:
                    flasher=factory(port=p['port'],baud=p['baud'],current_port=connection)
                    if not flasher.flash(p['firmware_path']):raise ValueError('Boot 烧录失败；未自动重试')
                    result=dict(ok=True,backend=p['backend'],verified=False,note='协议传输完成，不等于设备 Flash 读回校验')
                    if startup:
                        result['startup'] = _startup(connection, startup)
    except Exception as exc:result=dict(ok=False,error=str(exc))
    Path(p['response']).write_text(json.dumps(result,ensure_ascii=False),encoding='utf-8')
    return 0 if result['ok'] else 1


if __name__=='__main__':raise SystemExit(worker(sys.argv[1]))
