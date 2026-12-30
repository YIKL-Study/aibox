"""One-shot BLE CLI. Persistent sessions are available through GUI/CLI session."""
from aibox.core.app_paths import default_logs

import json
import sys
import time


def register_parser(sub):
    root=sub.add_parser('ble',help='原生 BLE 扫描、GATT 读写和通知（JSON）')
    actions=root.add_subparsers(dest='ble_action',required=True)
    scan=actions.add_parser('scan');scan.add_argument('--timeout',type=float,default=5);scan.add_argument('--name',default='');scan.add_argument('--service',default='')
    for action in ('services','read','write','listen'):
        p=actions.add_parser(action);p.add_argument('--device',required=True);p.add_argument('--timeout',type=float,default=10);p.add_argument('--log-dir',default=default_logs())
        if action!='services':p.add_argument('--characteristic',required=True)
        if action=='write':
            group=p.add_mutually_exclusive_group(required=True);group.add_argument('--hex');group.add_argument('--text')
            p.add_argument('--no-response',action='store_true');p.add_argument('--chunk-size',type=int);p.add_argument('--interval-ms',type=float,default=0)
        if action=='listen':p.add_argument('--seconds',type=float,default=10)


def run(args):
    session=writer=recorder=None
    try:
        from aibox.core.ble import BLESession,scan,timeout_value
        if args.ble_action=='scan':print(json.dumps(scan(args.timeout,args.name,args.service),ensure_ascii=False));return 0
        if args.ble_action=='listen':timeout_value(args.seconds)
        from aibox.core.log_writer import LogWriter
        from aibox.core.timeline import EventRecorder
        writer=LogWriter(args.log_dir);recorder=EventRecorder(args.log_dir);writer.event_sink=recorder.from_log
        session=BLESession(args.device,args.timeout,writer.push);services=session.connect()
        if args.ble_action=='services':result=services
        elif args.ble_action=='read':result=session.read(args.characteristic)
        elif args.ble_action=='write':
            from aibox.core.data_tools import parse_hex
            payload=parse_hex(args.hex) if args.hex is not None else args.text.encode()
            result=session.write(args.characteristic,payload,not args.no_response,args.chunk_size,args.interval_ms)
        else:
            session.subscribe(args.characteristic);deadline=time.monotonic()+args.seconds
            while time.monotonic()<deadline and session.connected:time.sleep(min(0.05,max(0,deadline-time.monotonic())))
            result=session.events(limit=1000)
        print(json.dumps(result,ensure_ascii=False));return 0
    except Exception as exc:print(str(exc),file=sys.stderr);return 1
    finally:
        if session:session.close()
        if writer:writer.close()
        if recorder:recorder.close()
