"""Keep installation files separate from mutable data without changing portable usage."""
import os
import sys
from pathlib import Path


def installed():
    return bool(getattr(sys, 'frozen', False) and
                Path(sys.executable).with_name('installed.flag').is_file())


def default_config():
    if installed():
        return str(Path(os.environ.get('APPDATA', Path.home())) / 'aibox' / 'config.json')
    return 'config.json'


def default_logs():
    if installed():
        return str(Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'aibox' / 'logs')
    return 'logs'
