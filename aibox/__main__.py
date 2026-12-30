"""包级入口：python -m aibox 转发到 CLI（T3-1）"""
import sys

from aibox.cli.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
