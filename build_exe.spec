# -*- mode: python ; coding: utf-8 -*-
# Windows/Linux 原生构建；npm ci --prefix tools/lvgl 后运行 PyInstaller。
import sys
import shutil
from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules, collect_data_files, collect_dynamic_libs, copy_metadata

node = shutil.which('node')
converter = Path('tools/lvgl/node_modules/lv_font_conv/lv_font_conv.js')
if not node or not converter.is_file():
    raise RuntimeError('完整打包需要 Node.js 与 npm ci --prefix tools/lvgl')
a = Analysis(
    ['launch.py', 'cli_launch.py'], pathex=[],
    binaries=[(node, 'tools/lvgl')] + collect_dynamic_libs('freetype') + collect_dynamic_libs('cmsis_pack_manager') + collect_dynamic_libs('libusb_package'),
    datas=[('aibox/ui/app.ico', 'aibox/ui'),
           ('aibox/ui/combobox_arrow.png', 'aibox/ui'),
           ('aibox/ui/controls', 'aibox/ui/controls'),
           ('tools/lvgl/node_modules', 'tools/lvgl/node_modules')]
          + collect_data_files('esptool') + copy_metadata('esptool') + collect_data_files('freetype')
          + collect_data_files('pyocd') + copy_metadata('pyocd') + copy_metadata('paramiko') + copy_metadata('hidapi'),
    hiddenimports=['serial', 'hid'] + collect_submodules('pyocd') + collect_submodules('aibox') + collect_submodules('esptool') + collect_submodules('bleak.backends') + collect_submodules('cantools.database') + collect_submodules('bitstruct'),
    hookspath=[], hooksconfig={}, runtime_hooks=[],
    excludes=['tkinter', 'matplotlib', 'numpy', 'pytest', 'mcp'], noarchive=False,
)
pyz = PYZ(a.pure)
platform_options = {'icon':'aibox/ui/app.ico', 'version':'version_info.txt'} if sys.platform == 'win32' else {}
gui_scripts = [s for s in a.scripts if s[0] != 'cli_launch']
cli_scripts = [s for s in a.scripts if s[0] != 'launch']
exe = EXE(pyz, gui_scripts, [], exclude_binaries=True,
          name='aibox', debug=False, bootloader_ignore_signals=False,
          strip=False, upx=False, console=False, **platform_options)
cli_options = {'icon':'aibox/ui/app.ico', 'version':'version_info_cli.txt'} if sys.platform == 'win32' else {}
cli = EXE(pyz, cli_scripts, [], exclude_binaries=True,
          name='aibox-cli', debug=False, bootloader_ignore_signals=False,
          strip=False, upx=False, console=True, **cli_options)
bundle = COLLECT(exe, cli, a.binaries, a.datas,
                 strip=False, upx=False, name='aibox')
