"""Track stable firmware outputs from external compilers."""
import os
from pathlib import Path

from aibox.core.process_tools import cancelled, fingerprint

FORMATS = {'.bin', '.hex', '.elf', '.axf'}
MAX_ENTRIES = 12000
MAX_ARTIFACTS = 128
HASHES_PER_SCAN = 8


def artifact_stamp(path):
    stat = path.stat(follow_symlinks=False)
    return stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino


class ArtifactTracker:
    def __init__(self, directory):
        self.directory = Path(directory).expanduser().resolve()
        self._seen = {}
        self._ready = {}

    def scan(self, cancel=None):
        if not self.directory.is_dir():
            raise ValueError('跟踪目录不存在或不是文件夹')
        candidates, visited = {}, 0
        clipped = False
        for parent, dirs, files in os.walk(self.directory, followlinks=False, onerror=self._raise_walk_error):
            cancelled(cancel)
            budget = MAX_ENTRIES - visited
            if budget <= 0:
                clipped = True
                break
            visited += len(dirs) + len(files)
            clipped |= visited > MAX_ENTRIES
            for name in files[:budget]:
                path = Path(parent) / name
                if path.suffix.lower() not in FORMATS:
                    continue
                try:
                    if path.is_symlink() or not path.is_file() or self.directory not in path.resolve().parents:
                        continue
                    candidates[path] = artifact_stamp(path)
                except OSError:
                    continue
        newest = sorted(candidates, key=lambda path: (-candidates[path][1], str(path).casefold()))
        clipped |= len(newest) > MAX_ARTIFACTS
        seen, ready = {}, {}
        remaining = HASHES_PER_SCAN
        unavailable = 0
        for path in newest[:MAX_ARTIFACTS]:
            cancelled(cancel)
            stamp = candidates[path]
            seen[path] = stamp
            if stamp != self._seen.get(path):
                continue  # Require the same file metadata in two consecutive scans.
            cached = self._ready.get(path)
            if cached is not None and cached['stamp'] == stamp:
                ready[path] = cached
                continue
            if remaining == 0:
                continue
            remaining -= 1
            try:
                item = fingerprint(path, cancel)
                if artifact_stamp(path) != stamp:
                    continue
            except (OSError, ValueError):
                cancelled(cancel)
                unavailable += 1
                continue
            ready[path] = dict(item, stamp=stamp, kind=path.suffix.lower().lstrip('.'))
        self._seen, self._ready = seen, ready
        return dict(items=list(ready.values()), waiting=len(seen) - len(ready) - unavailable,
                    unavailable=unavailable, truncated=clipped)

    @staticmethod
    def _raise_walk_error(error):
        raise error

    def current_path(self, item):
        path = Path(item['path'])
        try:
            if (path.is_symlink() or not path.is_file() or self.directory not in path.resolve().parents
                    or artifact_stamp(path) != item['stamp']):
                raise ValueError('产物已变化，请等列表刷新后再选用')
        except OSError as exc:
            raise ValueError('产物已移动或删除，请等列表刷新后再选用') from exc
        return str(path)
