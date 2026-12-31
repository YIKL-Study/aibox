"""Shared frozen entry dispatch. Worker processes never create a GUI."""
import sys


def main(argv=None, *, cli=False):
    args = list(sys.argv[1:] if argv is None else argv)
    if cli and len(args) == 2 and args[0] == '--aibox-install-record':
        from aibox.core.runtime_info import setup_record
        return setup_record(args[1])
    if len(args) == 2 and args[0] == '--aibox-dns-worker':
        from aibox.core.network_diagnostics import dns_worker
        return dns_worker(args[1])
    if len(args) == 2 and args[0] == '--aibox-update-worker':
        from aibox.core.updates import worker
        return worker(args[1])
    if len(args) == 4 and args[0] == '--aibox-download-worker':
        from aibox.core.update_install import worker
        return worker(*args[1:])
    if len(args) == 2 and args[0] == '--aibox-hid-worker':
        from aibox.core.usb_hid import worker
        return worker(args[1])
    if len(args) == 2 and args[0] == '--aibox-esp-worker':
        from aibox.core.esp_worker import main as worker
        return worker(args[1])
    if len(args) == 2 and args[0] == '--aibox-flash-worker':
        from aibox.core.flash_job import worker
        return worker(args[1])
    if len(args) == 2 and args[0] == '--self-check':
        from aibox.package_check import run
        return run(args[1])
    if cli:
        # Keep console streams UTF-8, including redirected JSON.
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            if hasattr(stream, 'reconfigure'):
                stream.reconfigure(encoding='utf-8', errors='backslashreplace')
        from aibox.cli.__main__ import main as run
        return run(args, prog='aibox-cli')
    from aibox.ui.__main__ import run
    return run()
