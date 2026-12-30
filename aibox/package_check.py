"""显式调用的安装包自检：不访问设备、不读取用户配置。"""
import json
import tempfile
from pathlib import Path


def run(destination):
    result={'status':'failed'}
    try:
        from PySide6.QtGui import QColor, QPalette
        from PySide6.QtWidgets import QApplication
        from PIL import Image
        from aibox.core.resources import convert_image,convert_font
        from aibox.core.workspace import MemoryStore
        from aibox.core.log_writer import LogWriter
        from aibox.core.alert import AlertEngine
        from aibox.ui.main_window import MainWindow
        import paho.mqtt.client, requests, pyocd, hid
        from aibox import __version__
        from aibox.core.updates import describe
        assert describe(dict(tag_name='v' + __version__, draft=False, prerelease=False,
                             published_at='2026-01-01T00:00:00Z'))['status'] == 'current'
        from aibox.core.usb_hid import execute as hid_command
        assert callable(hid.enumerate) and callable(hid.device)
        assert hid_command(dict(action='preview', report_id=2, hex='0A'))['wire_hex'] == '02 0A'
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            source=root/'pixel.png';Image.new('RGB',(2,2),'red').save(source)
            convert_image(source,root/'image.c',mode='lvgl9')
            candidates=[Path('C:/Windows/Fonts/arial.ttf'),Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf')]
            font=next((p for p in candidates if p.is_file()),None)
            if font is None:raise RuntimeError('安装包自检需要系统 Arial 或 DejaVuSans 字体')
            convert_font([str(font)],root/'font.c','AB12',mode='lvgl9',name='check_font')
            # Importing esptool verifies frozen dependencies without touching a port.
            import esptool
            from aibox.core.can_tools import Database
            dbc=Database(text='VERSION ""\nNS_ :\nBS_:\nBU_: Device\nBO_ 291 Sample: 1 Device\n SG_ Value : 0|8@1+ (1,0) [0|255] "" Device\n')
            packet=dbc.encode('Sample',{'Value':42})
            assert dbc.decode(packet)['signals']['Value']==42
            from aibox.core.device_profiles import DeviceProfiles
            from aibox.core.workspace import Project
            check_project=Project.create(root/'device-project.json','check',{})
            profiles=DeviceProfiles(check_project)
            profiles.save('check',{'port':'TEST','baud':115200},profile_id='selfcheck')
            assert profiles.select('selfcheck')['active']=='selfcheck'
            from aibox.core.protocol import Template
            template=Template(dict(version=1,name='selfcheck',fixed_size=2,fields=[dict(name='value',offset=0,type='u16')]))
            assert template.encode({'value':65535})['values']['value']==65535
            from aibox.core.iot_codec import execute as codec
            assert codec('matter','decode','15 24 00 2a 18')['document']['items'][0]['items'][0]['value']==42
            assert codec('cbor','encode',parameters={'json':{'ok':True}})['hex']=='a1 62 6f 6b f5'
            from aibox.core.debug_tools import itm
            assert itm('01 41')['text']=='A'
            from aibox.core.hardware_calculators import resistor
            assert resistor('01C','eia96')['resistance_ohm']==10000
            from aibox.core.release_tools import build,verify,run_unit
            (root/'check.bin').write_bytes(b'check firmware')
            build('check','1.0',[{'id':'app','path':str(root/'check.bin'),'address':134217728}],str(root/'release.json'))
            assert verify(root/'release.json')['valid']
            assert run_unit(str(root/'release.json'),'SELFCHECK',{'version':1,'name':'unit','steps':[{'id':'serial','type':'mark','params':{'text':'@unit.serial'}}]},str(root/'batch'))['status']=='passed'
            from aibox.core.terminal import TerminalModel
            terminal=TerminalModel();terminal.feed(b'normal\x1b[?1049hALT\x1b[?1049l')
            assert terminal.text()=='normal'
            import psutil
            from pygdbmi.gdbmiparser import parse_response
            from aibox.core.cortex_debug import decode_fault, elf_info
            import struct
            assert psutil.Process().pid > 0
            assert parse_response('1^done,value="7"')['payload']['value']=='7'
            assert decode_fault({'cfsr':'0x8200','bfar':'0x20010000'})['bfar']==0x20010000
            elf=root/'check.elf'
            elf.write_bytes(b'\x7fELF\x01\x01\x01'+b'\x00'*9+struct.pack('<HHIIIIIHHHHHH',2,40,1,0x08000001,0,0,0x05000000,52,0,0,0,0,0))
            assert elf_info(elf)['machine']=='EM_ARM'
            import paramiko
            from aibox.core.ssh_session import fingerprint as ssh_fingerprint, validate_connection
            ssh_key=paramiko.RSAKey.generate(2048)
            assert ssh_fingerprint(ssh_key).startswith('SHA256:')
            validate_connection(dict(host='127.0.0.1',username='selfcheck',host_fingerprint=ssh_fingerprint(ssh_key)))
            # Exercise sys.executable's DNS-worker path in the frozen binary too.
            # localhost stays offline; no board, public DNS, or server is needed.
            from aibox.core.network_diagnostics import resolve
            import ipaddress
            addresses=resolve('localhost',timeout=10)
            assert addresses and all(ipaddress.ip_address(row['address'][0]).is_loopback for row in addresses)
            app=QApplication.instance() or QApplication([])
            writer=LogWriter(root/'logs')
            cfg = MemoryStore({'toolbox': {'favorites': ['inventory', 'serial'],
                                           'recent': ['inventory'], 'last_route': 'inventory'}})
            win=MainWindow(writer=writer,alert=AlertEngine(rules=[]),cfg=cfg)
            win.show();app.processEvents()
            assert win.toolbox.current_route == 'home'
            assert win.toolbox.favorites == ['serial'] and not win.toolbox.recent
            assert not win.open_btn.icon().isNull() and win.open_btn.graphicsEffect().isEnabled()
            assert win.palette().color(QPalette.ColorRole.Window) == QColor("#FFFFFF")
            win.toolbox.open_tool('serial')
            app.processEvents()
            assert win.log_view.palette().color(QPalette.ColorRole.Base) == QColor("#FFFFFF")
            win._set_serial_filters(['TEMP', 'ERR'], ['DEBUG', 'heartbeat'])
            win._on_data(b'TEMP 23\nERR timeout\nTEMP DEBUG\nERR heartbeat\nOTHER\n')
            win._flush_to_view()
            assert win.log_view.toPlainText() == 'TEMP 23\nERR timeout'
            from aibox.ui.tool_catalog import CATALOG
            from aibox.ui.data_highlight import DataHighlighter
            routes = ['home', 'ai', 'tools', *CATALOG]
            for index, w, h in ((1, 1024, 720), (2, 1280, 800)):
                win.resize(w, h)
                win.toolbox.theme_box.setCurrentIndex(index)
                for route in routes:
                    win.toolbox.open_tool(route)
                    app.processEvents()
                    assert win.toolbox.current_route == route and not win.grab().isNull()
                    assert win._sender is None and not win._tx_pending and not win.simulator_page.active
                highlighters = win.findChildren(DataHighlighter)
                assert highlighters and all(item.dark == (index == 2) for item in highlighters)
            win._append_assist('RX', b'\x00\x01')
            assert win._assist_totals['RX'] == (2, 1)
            win._clear_assist()
            assert win._assist_totals['RX'] == (0, 0)
            win.toolbox.open_tool('home')
            win.close();app.processEvents()
            for name in ('data_page','firmware_page','calculators_page','modbus_page','esp_page','network_tools_page','resources_page','automation_page','timeline_page','ble_page','hid_page','library_page','lora_page','can_page','protocol_page','analysis_page','codec_page','debug_page','production_page','diagnostics_page','terminal_page','dual_serial_page','stm32_page','linux_page','devices_page'):
                getattr(win,name).shutdown()
            for name in ('forward_page','reports_page','toolbox'):getattr(win,name).shutdown()
            win.shutdown();win.close_workspace_resources();writer.close()
        result={'status':'passed','gui_route_count':len(routes),'checks':['GUI', 'all workbench routes in light and dark', 'independent network counters','image','freetype','bundled Node/LVGL font','esptool import','HIDAPI offline report','offline release metadata','pyocd','HTTP/MQTT','CAN/DBC codec','protocol codec','Matter TLV / CBOR','device profiles','ITM','hardware calculations','firmware manifest/unit reports','VT serial terminal','STM32 fault/ELF','GDB MI parser','psutil native import','SSH crypto/host-key validation','Linux workbench lifecycle','DNS subprocess','legacy toolbox preferences','white workbench, icons and glow','serial include/exclude rules','dual serial and artifact routes']}
    except Exception as exc:
        import traceback
        result['error']=repr(exc)
        result['traceback']=traceback.format_exc()
    Path(destination).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    return 0 if result['status']=='passed' else 1
