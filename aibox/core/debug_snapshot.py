"""Bounded, inspectable debug context. Does not send commands or switch projects."""
import json
import re
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from aibox.core.network_tools import redact, safe_payload
from aibox.core.process_tools import cancelled, fingerprint, resolve_path
from aibox.core.resources import write_outputs


def scrub(value):
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in redact(value).items()}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    if isinstance(value, str):
        value = safe_payload(value)
        value = re.sub(r'(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+', r'\1***', value)
        # Serial lines may prefix a JSON fragment with a timestamp or unrelated text.
        value = re.sub(r"""(?i)((?:authorization|cookie)["']?\s*[:=]\s*)[^\r\n]+""",
                       r'\1***', value)
        return re.sub(
            r"""(?i)((?:password|passwd|token|secret|api[_-]?key|app[_-]?key|nwk[_-]?s[_-]?key|app[_-]?s[_-]?key)["']?\s*[:=]\s*)"""
            r"""(?:"(?:\\.|[^"\\\n])*(?:"|$)|'(?:\\.|[^'\\\n])*(?:'|$)|\S+)""", r'\1***', value)
    return value


def collect_snapshot(project=None, log_dir='logs', pid=None, files=None, tail_lines=100,
                     include_settings=False, output=None, base_dir=None, context=None, cancel=None):
    from aibox import __version__
    from aibox.core.diagnostics import environment
    from aibox.core.runtime_info import list_runtime
    from aibox.core.workspace import Project
    if type(tail_lines) is not int or not 0 <= tail_lines <= 500 or type(include_settings) is not bool:
        raise ValueError('日志行数须为 0–500，include_settings 须为布尔值')
    if pid is not None and (type(pid) is not int or pid <= 0):
        raise ValueError('pid 须为正整数')
    if files is not None and (not isinstance(files, list) or len(files) > 16 or any(not isinstance(v, str) for v in files)):
        raise ValueError('files 须为最多 16 个文件路径')
    base = resolve_path(base_dir or '.')
    project_object = Project.open(resolve_path(project, base)) if project else None
    root = Path(project_object.log_dir) if project_object else resolve_path(log_dir, base)
    instances = list_runtime(cleanup=False)
    selected = next((item for item in instances if item.get('pid') == pid), None) if pid else None
    if pid and selected is None:
        raise ValueError('指定 GUI 实例不存在')
    # A selected GUI is authoritative. Never mix its logs with another bound project.
    if selected:
        if project_object and selected.get('project_path') != str(project_object.path):
            raise ValueError('指定 GUI 与绑定工程不一致')
        root = Path(selected['log_dir']).resolve()
    cancelled(cancel)
    result = dict(format='aibox-debug-snapshot', version=1, app_version=__version__,
                  created_at=datetime.now(timezone.utc).isoformat(), environment=environment(),
                  log_dir=str(root), selected_pid=pid, instances=instances[:32],
                  project=None, context=context or {}, artifacts=[], logs=[],
                  redaction='Known fields/patterns only; inspect raw device text before sharing.')
    if project_object:
        result['project'] = dict(path=str(project_object.path), name=project_object.name,
                                 active_device=project_object.data.get('devices', {}).get('active'))
        if include_settings:
            result['project']['settings'] = project_object.settings()
        base = project_object.path.parent
    for value in files or []:
        cancelled(cancel)
        result['artifacts'].append(fingerprint(resolve_path(value, base), cancel))
    candidates = []
    if root.is_dir() and tail_lines:
        # At most 4096 top-level names and 64 KiB per selected file; no recursive crawl.
        for index, path in enumerate(root.iterdir()):
            cancelled(cancel)
            if index >= 4096:
                result['directory_scan_truncated'] = True
                break
            if path.is_file() and path.suffix in ('.log', '.jsonl') and not path.is_symlink():
                candidates.append(path)
        candidates.sort(key=lambda p: p.stat().st_mtime_ns, reverse=True)
        for path in candidates[:4]:
            cancelled(cancel)
            with path.open('rb') as stream:
                size = path.stat().st_size
                stream.seek(max(0, size - 65536))
                raw = stream.read(65536)
            if size > 65536:
                raw = raw.partition(b'\n')[2]
            lines = list(deque(raw.decode('utf-8', errors='replace').splitlines(), maxlen=tail_lines))
            result['logs'].append(dict(path=str(path), total_bytes=size, tail=lines,
                                       truncated=size > len(raw) or len(lines) == tail_lines))
    result = scrub(result)
    if output:
        destination = resolve_path(output, base)
        write_outputs({destination: json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False).encode('utf-8')})
        result['output'] = str(destination)
    return result
