
from aibox.core.app_paths import default_logs
import json
import os
import queue
import sys
import time
from aibox.core.network_tools import http_request, MQTTSession
from aibox.core.log_writer import LogWriter


def register_parser(sub):
    http = sub.add_parser('http', help='HTTP 请求（响应有大小限制，TLS 默认验证）')
    http.add_argument('--method', choices=['GET','POST','PUT','PATCH','DELETE','HEAD','OPTIONS'], default='GET')
    http.add_argument('--url', required=True); http.add_argument('--headers', default='{}'); http.add_argument('--body', default='')
    http.add_argument('--upload'); http.add_argument('--ca-file'); http.add_argument('--timeout', type=float, default=10)
    http.add_argument('--max-bytes', type=int, default=5 * 1024 ** 2); http.add_argument('--log-dir', default=default_logs())
    mqtt = sub.add_parser('mqtt', help='MQTT 订阅/发布（密码通过显式指定的环境变量读取）')
    actions = mqtt.add_subparsers(dest='mqtt_action', required=True)
    for action in ('publish','subscribe'):
        parser = actions.add_parser(action)
        parser.add_argument('--host', required=True); parser.add_argument('--port', type=int, default=1883); parser.add_argument('--client-id', default='')
        parser.add_argument('--username', default=''); parser.add_argument('--password-env'); parser.add_argument('--tls', action='store_true'); parser.add_argument('--ca-file', default='')
        parser.add_argument('--timeout', type=float, default=10); parser.add_argument('--topic', required=True); parser.add_argument('--qos', choices=[0,1,2], type=int, default=0)
        parser.add_argument('--log-dir', default=default_logs())
        if action=='publish': parser.add_argument('--payload', required=True); parser.add_argument('--retain', action='store_true')
        else: parser.add_argument('--seconds', type=float, default=10); parser.add_argument('--max-messages', type=int, default=100)


def run(args):
    writer, session = None, None
    try:
        writer = LogWriter(args.log_dir)
        if args.command == 'http':
            headers = json.loads(args.headers)
            if not isinstance(headers, dict): raise ValueError('请求头须为 JSON 对象')
            result = http_request(args.method, args.url, headers, args.body, args.upload, args.timeout, args.max_bytes, args.ca_file, logger=writer.push)
        else:
            password = ''
            if args.password_env:
                if args.password_env not in os.environ: raise ValueError('指定的密码环境变量未配置')
                password = os.environ[args.password_env]
            messages = queue.Queue(maxsize=1000)
            def message(value):
                try: messages.put_nowait(value)
                except queue.Full: pass
            session = MQTTSession(args.host, args.port, args.client_id, args.username, password, args.tls, args.ca_file,
                                  args.timeout, on_message=message, logger=writer.push)
            session.connect()
            if args.mqtt_action == 'publish': result = session.publish(args.topic, args.payload, args.qos, args.retain)
            else:
                if not 0.1 <= args.seconds <= 3600 or not 1 <= args.max_messages <= 1000: raise ValueError('订阅时长 0.1–3600 秒，消息上限 1–1000')
                session.subscribe(args.topic, args.qos); deadline = time.monotonic() + args.seconds; received = []
                while time.monotonic() < deadline and len(received) < args.max_messages:
                    try: received.append(messages.get(timeout=min(0.1, max(0.001, deadline-time.monotonic()))))
                    except queue.Empty: pass
                result = dict(messages=received, count=len(received))
        print(json.dumps(result, ensure_ascii=False)); return 0
    except Exception as exc:
        print(str(exc), file=sys.stderr); return 1
    finally:
        if session is not None: session.close()
        if writer is not None: writer.close()
