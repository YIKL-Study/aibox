"""独立 esptool 工作进程，日志文件适用于 PyInstaller windowed 模式。"""
import contextlib
import json
import sys
import traceback


def main(path):
    with open(path, encoding='utf-8') as stream:
        request = json.load(stream)
    with open(request['log'], 'w', encoding='utf-8', buffering=1) as stream:
        with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
            try:
                import esptool
                for index, command in enumerate(request['commands'], 1):
                    print('=== ESP 阶段 %d/%d ===' % (index, len(request['commands'])), flush=True)
                    esptool.main(command)
                return 0
            except SystemExit as exc:
                return int(exc.code or 0)
            except BaseException:
                traceback.print_exc()
                return 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1]))
