"""PyInstaller 打包入口：Windows 生成 aibox.exe，Linux 生成 aibox。

exe 双击后与 python -m aibox.ui 等效：工作目录下的 config.json / logs/
仍按相对路径解析（绿色软件，配置与日志跟着 exe 所在目录走）。
"""
import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    from aibox.entrypoint import main
    sys.exit(main())
