"""Portable CLI entry; shared runtime is alongside the GUI executable."""
import multiprocessing
import sys


if __name__ == '__main__':
    multiprocessing.freeze_support()
    from aibox.entrypoint import main
    sys.exit(main(cli=True))
