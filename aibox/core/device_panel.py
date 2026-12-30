"""Declarative serial panels. Config, telemetry, and outgoing bytes stay separate."""
import copy
from decimal import Decimal, InvalidOperation
import json
import math
from pathlib import Path
import re

MAX_CONFIG = 256 * 1024
MAX_LINE = 65536
_KEY = re.compile(r'[A-Za-z_][A-Za-z_0-9.-]{0,47}')
_NUMBER = re.compile(r'[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?')
_ENDING = {'none': b'', 'cr': b'\r', 'lf': b'\n', 'crlf': b'\r\n'}
_FIELDS = {
    'value': {'field', 'unit'}, 'indicator': {'field', 'on'},
    'gauge': {'field', 'unit', 'min', 'max'}, 'plot': {'field', 'unit'},
    'button': {'text', 'hex', 'ending'},
    'slider': {'text', 'ending', 'min', 'max', 'default', 'unit'},
    'number': {'text', 'ending', 'min', 'max', 'default', 'unit', 'decimals'},
}


def _object(items):
    fields = {}
    for key, value in items:
        if key in fields:
            raise ValueError('重复字段 ' + key)
        fields[key] = value
    return fields


def _parse(text):
    try:
        return json.loads(text, object_pairs_hook=_object)
    except RecursionError as exc:
        raise ValueError('JSON 嵌套过深') from exc


def _label(value):
    if (not isinstance(value, str) or not value.strip() or len(value) > 64
            or not value.isprintable() or '<' in value or '>' in value):
        raise ValueError('面板标题、控件名称和单位须为简短的纯文本')


def _key(value):
    if not isinstance(value, str) or not _KEY.fullmatch(value):
        raise ValueError('id 和 field 使用字母、数字、下划线、点或短横线，不能以数字开头')


def _decimal(widget, raw):
    digits = widget.get('decimals', 0)
    try:
        text = str(raw)
        if len(text) > 48 or not _NUMBER.fullmatch(text):
            raise ValueError('请输入数值')
        value = Decimal(text)
        if (not value.is_finite() or not Decimal(str(widget['min'])) <= value <= Decimal(str(widget['max']))
                or value != value.quantize(Decimal(1).scaleb(-digits))):
            raise ValueError('数值超出范围或精度')
        return f'{value:.{digits}f}'
    except (InvalidOperation, OverflowError) as exc:
        raise ValueError('数值格式错误') from exc


def _number(value):
    if type(value) not in (int, float) or not -1_000_000_000 <= value <= 1_000_000_000:
        raise ValueError('面板范围须为有限数值，绝对值不超过十亿')
    return value


def _validate(widget):
    if not isinstance(widget, dict):
        raise ValueError('控件须为对象')
    kind = widget.get('type')
    if not isinstance(kind, str) or kind not in _FIELDS or set(widget) - {'type', 'id', 'label'} - _FIELDS[kind]:
        raise ValueError('不支持的控件或字段')
    _key(widget.get('id'))
    _label(widget.get('label'))
    if 'unit' in widget:
        _label(widget['unit'])
    if 'field' in _FIELDS[kind]:
        _key(widget.get('field'))
    if 'on' in widget:
        _number(widget['on'])
    if 'min' in _FIELDS[kind]:
        if _number(widget.get('min')) >= _number(widget.get('max')):
            raise ValueError('min 须小于 max')
    if kind in ('slider', 'number'):
        digits = widget.get('decimals', 0)
        if type(digits) is not int or not 0 <= digits <= 6:
            raise ValueError('decimals 须为 0–6 的整数')
        if kind == 'slider' and not all(type(widget[key]) is int for key in ('min', 'max')):
            raise ValueError('滑块范围须为整数')
        for key in ('min', 'max', 'default'):
            if key in widget:
                _decimal(widget, _number(widget[key]))
    if 'text' not in _FIELDS[kind]:
        return
    if 'hex' in widget:
        hex_text = widget['hex']
        if (not isinstance(hex_text, str) or len(hex_text) > 12288 or 'text' in widget or 'ending' in widget
                or not 1 <= len(bytes.fromhex(hex_text)) <= 4096):
            raise ValueError('请为按钮单独指定 1–4096 字节 HEX')
        return
    text = widget.get('text')
    if (not isinstance(text, str) or not text.strip() or not text.isprintable()
            or len(text.encode('utf8')) > 4000 or widget.get('ending', 'none') not in tuple(_ENDING)):
        raise ValueError('控件命令须为可打印文本，换行使用 ending')
    rest = text.replace('{value}', '')
    if '{' in rest or '}' in rest or text.count('{value}') != int(kind != 'button'):
        raise ValueError('滑块和数值框须有且仅有一个 {value}，按钮使用固定命令')


class Panel:
    def __init__(self, config):
        if (not isinstance(config, dict) or set(config) != {'version', 'title', 'widgets'}
                or type(config['version']) is not int or config['version'] != 1):
            raise ValueError('面板需要 version=1、title、widgets')
        _label(config['title'])
        widgets = config['widgets']
        if not isinstance(widgets, list) or not 1 <= len(widgets) <= 48:
            raise ValueError('面板须包含 1–48 个控件')
        identifiers = set()
        for widget in widgets:
            _validate(widget)
            if widget['id'] in identifiers:
                raise ValueError('重复的控件 id ' + widget['id'])
            identifiers.add(widget['id'])
        if len(json.dumps(config, ensure_ascii=False).encode('utf8')) > MAX_CONFIG:
            raise ValueError('面板过大')
        self.config = copy.deepcopy(config)
        self.widgets = self.config['widgets']
        self.fields = {widget['field'] for widget in self.widgets if 'field' in widget}
        self.reset()

    @classmethod
    def load(cls, path):
        with Path(path).open('rb') as stream:
            raw = stream.read(MAX_CONFIG + 1)
        if len(raw) > MAX_CONFIG:
            raise ValueError('面板文件超过 256 KiB')
        return cls.parse(raw.decode('utf-8-sig'))

    @classmethod
    def parse(cls, text):
        if len(text.encode('utf8')) > MAX_CONFIG:
            raise ValueError('面板文件超过 256 KiB')
        return cls(_parse(text))

    def reset(self):
        self.values = {}
        self._tail = b''
        self._discard = False

    def decode(self, line):
        line = line.strip()
        if not line or len(line) > MAX_LINE:
            return {}
        if line.startswith('{'):
            try:
                pairs = _parse(line)
            except ValueError:
                return {}
        else:
            pairs = {}
            for token in re.split(r'[,;\s]+', line):
                key, sep, value = token.partition('=')
                if sep and key in self.fields and _NUMBER.fullmatch(value):
                    pairs[key] = float(value)
        if not isinstance(pairs, dict):
            return {}
        values = {}
        for key in self.fields & pairs.keys():
            value = pairs[key]
            if type(value) in (int, float, bool) and -1e100 <= value <= 1e100 and math.isfinite(value):
                values[key] = int(value) if isinstance(value, bool) else value
        return values

    def feed(self, raw, on_sample=None):
        changed = {}
        parts = re.split(br'[\r\n]', self._tail + raw)
        self._tail = parts.pop()
        for part in parts:
            if self._discard:
                self._discard = False
                continue
            if len(part) > MAX_LINE:
                continue
            sample = self.decode(part.decode('utf8', errors='replace'))
            self.values.update(sample)
            changed.update(sample)
            if sample and on_sample:
                on_sample(sample)
        if len(self._tail) > MAX_LINE:
            self._discard = True
            self._tail = b''
        return changed

    def command(self, key, value=None):
        widget = next((w for w in self.widgets if w['id'] == key), None)
        if widget is None or widget['type'] not in ('button', 'slider', 'number'):
            raise ValueError('请指定可发送的控件 id')
        if widget['type'] == 'button':
            if value is not None:
                raise ValueError('固定按钮不接收数值')
            if 'hex' in widget:
                return bytes.fromhex(widget['hex'])
            text = widget['text']
        else:
            text = widget['text'].replace('{value}', _decimal(widget, value))
        return text.encode('utf8') + _ENDING[widget.get('ending', 'none')]
