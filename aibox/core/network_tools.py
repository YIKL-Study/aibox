"""HTTP 与 MQTT 调试，默认 TLS 验证，凭据不写普通日志或模板。"""
import json
import math
import re
import threading
import time
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
from pathlib import Path

SENSITIVE = re.compile(r'password|passwd|secret|token|authorization|cookie|api[-_]?key|(?:app|nwk)[_-]?(?:s[_-]?)?key', re.I)


def redact(value):
    if isinstance(value, dict):
        return {key: (item if str(key).endswith('_env') or key in ('headers_env','keys_env') else '***' if SENSITIVE.search(str(key)) else redact(item)) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


def safe_url(url):
    parts = urlsplit(url)
    host = parts.hostname or ''
    if ':' in host: host = '[' + host + ']'
    if parts.port: host += ':' + str(parts.port)
    query = urlencode([(key, '***' if SENSITIVE.search(key) else value) for key, value in parse_qsl(parts.query, keep_blank_values=True)])
    return urlunsplit((parts.scheme, host, parts.path, query, ''))


def safe_payload(payload):
    try:
        return json.dumps(redact(json.loads(payload)), ensure_ascii=False)
    except (ValueError, TypeError):
        return payload


def http_options(method, url, headers=None, body='', upload=None, timeout=10, max_bytes=5 * 1024 ** 2, ca_file=None):
    method = method.upper()
    parts = urlsplit(url)
    if method not in ('GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS') or parts.scheme not in ('http', 'https') or not parts.hostname or parts.username is not None:
        raise ValueError('HTTP 方法或 URL 非法；不接受 URL 内嵌凭据')
    if not math.isfinite(timeout) or not 0.1 <= timeout <= 120 or type(max_bytes) is not int or not 1 <= max_bytes <= 64 * 1024 ** 2:
        raise ValueError('HTTP 超时 0.1–120 秒，响应限制 1–64 MiB')
    headers = dict(headers or {})
    if len(body.encode('utf-8')) > 16 * 1024 ** 2 or upload and Path(upload).stat().st_size > 16 * 1024 ** 2:
        raise ValueError('HTTP 请求体和上传文件限制 16 MiB')
    if any(not isinstance(k, str) or not isinstance(v, str) or '\n' in k + v or '\r' in k + v for k, v in headers.items()):
        raise ValueError('HTTP 请求头格式错误')
    return method, headers


def http_request(method, url, headers=None, body='', upload=None, timeout=10, max_bytes=5 * 1024 ** 2, ca_file=None, cancel=None, logger=None):
    import requests
    method, headers = http_options(method, url, headers, body, upload, timeout, max_bytes, ca_file)
    started = time.monotonic(); stream = None
    session = requests.Session(); session.max_redirects = 5
    try:
        if upload:
            stream = open(upload, 'rb')
        if cancel is not None and cancel.is_set(): raise ValueError('HTTP 已取消')
        with session.request(method, url, headers=headers, data=body.encode('utf-8') if not upload else None,
                             files={'file': stream} if stream else None, timeout=(min(timeout, 10), timeout),
                             verify=ca_file or True, stream=True) as response:
            content = bytearray(); truncated = False
            for chunk in response.iter_content(16384):
                if cancel is not None and cancel.is_set(): raise ValueError('HTTP 已取消')
                if time.monotonic() - started > timeout: raise TimeoutError('HTTP 总读取时间超时')
                remaining = max_bytes - len(content)
                content.extend(chunk[:remaining])
                if len(chunk) > remaining:
                    truncated = True; break
            encoding = response.encoding or 'utf-8'
            try: text = bytes(content).decode(encoding, errors='replace')
            except LookupError: text = bytes(content).decode('utf-8', errors='replace')
            result = dict(method=method, url=safe_url(response.url), status=response.status_code,
                          headers=dict(response.headers), body=text, body_hex=bytes(content).hex(' '),
                          bytes=len(content), truncated=truncated, elapsed_ms=(time.monotonic() - started) * 1000)
            if logger:
                logger('HTTP', json.dumps(dict(method=method, url=safe_url(url), status=result['status'], bytes=result['bytes'],
                                              truncated=truncated, elapsed_ms=result['elapsed_ms'], body=safe_payload(text)), ensure_ascii=False))
            return result
    finally:
        if stream is not None: stream.close()
        session.close()


class MQTTSession:
    def __init__(self, host, port=1883, client_id='', username='', password='', tls=False, ca_file='', timeout=10, on_message=None, on_state=None, logger=None):
        if not host or type(port) is not int or not 1 <= port <= 65535 or not 0.1 <= timeout <= 60:
            raise ValueError('MQTT 主机、端口或超时非法')
        self.host, self.port, self.timeout = host, port, timeout
        self.client_id, self.username, self.password, self.tls, self.ca_file = client_id, username, password, tls, ca_file
        self.on_message, self.on_state, self.logger = on_message, on_state, logger
        self.client = None; self.connected = False; self._ready = threading.Event(); self._error = ''; self._closing = False

    def connect(self):
        import paho.mqtt.client as mqtt
        self._ready.clear(); self._error = ''; self._closing = False
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=self.client_id, protocol=mqtt.MQTTv311, reconnect_on_failure=True)
        self.client = client
        client.connect_timeout = self.timeout
        client.reconnect_delay_set(min_delay=1, max_delay=30)
        if self.username: client.username_pw_set(self.username, self.password)
        if self.tls: client.tls_set(ca_certs=self.ca_file or None)
        client.on_connect = self._on_connect; client.on_disconnect = self._on_disconnect; client.on_message = self._on_message
        client.on_subscribe = lambda client, userdata, mid, reasons, properties: self.on_state('订阅确认 %s：%s' % (mid, ', '.join(str(reason) for reason in reasons))) if self.on_state and not self._closing else None
        try:
            client.connect(self.host, self.port, keepalive=30)
            client.loop_start()
            if not self._ready.wait(self.timeout): raise TimeoutError('MQTT CONNACK 超时')
            if not self.connected: raise ValueError('MQTT 连接失败：' + self._error)
        except BaseException:
            self.close(); raise

    def _on_connect(self, client, userdata, flags, reason, properties):
        if self._closing:
            client.disconnect()
            return
        self.connected = not reason.is_failure
        self._error = str(reason) if reason.is_failure else ''
        self._ready.set()
        if self.connected:
            for topic, qos in getattr(self, '_subscriptions', {}).items(): client.subscribe(topic, qos)
        if self.on_state: self.on_state('已连接' if self.connected else self._error)

    def _on_disconnect(self, client, userdata, flags, reason, properties):
        self.connected = False
        if self.on_state and not self._closing: self.on_state('断连，等待重连（1–30 秒退避）')

    def _on_message(self, client, userdata, message):
        payload = bytes(message.payload[:65536])
        result = dict(topic=message.topic, payload=payload.decode('utf-8', errors='replace'), hex=payload.hex(' '),
                      qos=message.qos, retain=message.retain, truncated=len(message.payload) > len(payload), ts=time.time())
        if self.logger: self.logger('MQTT_RX', json.dumps({**result, 'payload': safe_payload(result['payload']), 'hex': '(omitted)'}, ensure_ascii=False))
        if self.on_message: self.on_message(result)

    def subscribe(self, topic, qos=0):
        if not self.connected: raise ValueError('MQTT 未连接')
        if not topic or '\x00' in topic or type(qos) is not int or qos not in (0, 1, 2): raise ValueError('MQTT 主题或 QoS 非法')
        code, mid = self.client.subscribe(topic, qos)
        if code: raise ValueError('MQTT 订阅失败：%s' % code)
        if not hasattr(self, '_subscriptions'): self._subscriptions = {}
        self._subscriptions[topic] = qos
        return dict(queued=True, mid=mid, topic=topic, qos=qos)

    @staticmethod
    def validate_publish(topic, payload, qos=0, retain=False):
        if not topic or any(c in topic for c in ('+', '#', '\x00')) or type(qos) is not int or qos not in (0, 1, 2): raise ValueError('MQTT 发布主题或 QoS 非法')
        if type(retain) is not bool: raise ValueError('MQTT retain 须为布尔值')
        if len(payload.encode('utf-8')) > 1024 * 1024: raise ValueError('MQTT 发布限制 1 MiB')

    def publish(self, topic, payload, qos=0, retain=False):
        if not self.connected: raise ValueError('MQTT 未连接')
        self.validate_publish(topic, payload, qos, retain)
        info = self.client.publish(topic, payload, qos=qos, retain=retain)
        info.wait_for_publish(timeout=self.timeout)
        if not info.is_published(): raise TimeoutError('MQTT 发布确认超时')
        result = dict(topic=topic, qos=qos, retain=retain, mid=info.mid, published=True)
        if self.logger: self.logger('MQTT_TX', json.dumps({**result, 'payload': safe_payload(payload)}, ensure_ascii=False))
        return result

    def close(self):
        self._closing = True; self.connected = False
        client, self.client = self.client, None
        if client is not None:
            client.disconnect(); client.loop_stop()
