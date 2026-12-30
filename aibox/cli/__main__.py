"""AI 串口工具命令行入口（T3-1 read / T5-3 detect）。

用法示例：
    python -m aibox read --tail 50
    python -m aibox read --grep Error --tail 100
    python -m aibox read --dir TX --date 20261014
    python -m aibox detect            # 检测烧录器与芯片（T5-3，AC-024）
"""
from aibox.core.app_paths import default_logs

import argparse
import json
import sys
import time
from pathlib import Path

from aibox.core.log_query import query_lines


def main(argv=None, *, prog='aibox'):
    """CLI 主入口，返回退出码（0 成功）"""
    from aibox import __version__
    raw = sys.argv[1:] if argv is None else argv
    if len(raw) == 2 and raw[0] == '--aibox-session-worker':
        from aibox.cli.session import worker
        return worker(raw[1])
    parser = argparse.ArgumentParser(prog=prog, description="aibox 嵌入式工具箱")
    parser.add_argument('--version', action='version', version='%(prog)s ' + __version__)
    sub = parser.add_subparsers(dest="command", required=True)

    # read 子命令：读取串口日志（AI 读取接口）
    p_read = sub.add_parser("read", help="读取串口日志（支持 tail/grep/方向/日期过滤）")
    p_read.add_argument("--log-dir", default=default_logs(), help="日志目录（可覆盖默认位置）")
    p_read.add_argument("--tail", type=int, default=None, help="只返回最后 N 行")
    p_read.add_argument("--grep", default=None, help="按关键词过滤")
    p_read.add_argument("--dir", dest="direction", default=None, choices=["TX", "RX"],
                        help="按方向过滤（TX=发送，RX=接收）")
    p_read.add_argument("--date", default=None, help="日期 YYYYMMDD（默认今天）")
    p_read.add_argument("--context", type=int, default=0,
                        help="grep/dir 命中行带前后 N 行（重叠区间自动合并，批18）")
    p_read.add_argument("--since", default=None,
                        help="只返回最近时长内的行，如 30s / 5m / 2h（批18）")
    p_read.add_argument("--json", action="store_true",
                        help="以 JSON 数组输出（ts/dir/text 字段，批18）")
    p_read.add_argument("--follow", action="store_true",
                        help="持续跟随输出新行（Ctrl+C 退出，批19）")

    # detect 子命令：检测烧录器与目标芯片（T5-3，AC-018/AC-024）
    from aibox.flash.daplink import DETECT_NOTE, PROBE_SUPPORT
    flasher_help = "默认使用 pyOCD 烧录器（参数值 daplink），串口 Boot 可选 ymodem 或 xmodem"
    p_det = sub.add_parser("detect", help="检测烧录器与芯片信息（JSON 输出）",
                           description=f"{PROBE_SUPPORT} {DETECT_NOTE}")
    p_det.add_argument("--flasher", default="daplink", help=flasher_help)
    p_det.add_argument("--port", default=None,
                       help="串口烧录器（ymodem/xmodem）的端口，如 COM9")
    p_det.add_argument("--baud", type=int, default=115200,
                       help="串口检测波特率（默认 115200）")

    p_det.add_argument("--target", help="pyOCD 目标全名，例如 stm32g030f6px")
    p_det.add_argument("--probe-id", help="完整的 pyOCD 烧录器 ID")
    p_det.add_argument("--pack", help="本机 CMSIS Device Family Pack 文件路径")
    p_det.add_argument("--frequency", type=int, help="SWD 频率 (Hz)，留空使用 pyOCD 配置")
    sub.add_parser("probes", help="列出烧录器和完整 ID，不连接目标芯片")

    # flash 子命令：烧录固件（T6-2，AC-019/AC-022/AC-024；批8 串口协议）
    p_flash = sub.add_parser("flash", help="烧录固件到芯片（JSON 输出进度记录）", description=PROBE_SUPPORT)
    source = p_flash.add_mutually_exclusive_group(required=True)
    source.add_argument("--firmware", help="固件文件路径（.hex/.bin）")
    source.add_argument("--version-id", help="本机固件库完整版本 ID")
    p_flash.add_argument("--board", default='', help="记录的板卡唯一编号，历史重烧必填")
    p_flash.add_argument("--confirm", action="store_true", help="确认写入历史版本")
    p_flash.add_argument("--flasher", default="daplink", help=flasher_help)
    p_flash.add_argument("--probe-id", help="完整的 pyOCD 烧录器 ID")
    p_flash.add_argument("--target", help="pyOCD 目标全名")
    p_flash.add_argument("--pack", help="本机 CMSIS Device Family Pack 文件路径")
    p_flash.add_argument("--frequency", type=int, help="SWD 频率 (Hz)")
    p_flash.add_argument("--base", type=lambda text: int(text, 0), help="BIN 基址，默认 0x08000000，HEX 用内置地址")
    check = p_flash.add_mutually_exclusive_group()
    check.add_argument("--check", action="store_true", help="仅离线检查文件，不连接设备")
    check.add_argument("--check-target", action="store_true", help="连接芯片核对 Flash 范围，不烧录")
    p_flash.add_argument("--port", default=None,
                         help="串口烧录器（ymodem/xmodem）的端口，如 COM9")
    p_flash.add_argument("--baud", type=int, default=115200,
                         help="串口烧录波特率（默认 115200）")

    # stats 子命令：日志统计（批14 功能A，JSON 输出吞吐量/关键词频率/错误行）
    p_stats = sub.add_parser("stats", help="日志统计（JSON 输出吞吐量、关键词频率、错误行）")
    p_stats.add_argument("--log-dir", default=default_logs(), help="日志目录（可覆盖默认位置）")
    p_stats.add_argument("--date", default=None, help="日期 YYYYMMDD（默认今天）")
    p_stats.add_argument("--keywords", default=None,
                         help="自定义关键词，逗号分隔（默认内置错误词表）")

    # forward 子命令：串口-网络透传转发（批14 功能B，无 GUI 长驻运行）
    p_fwd = sub.add_parser("forward", help="串口-网络透传转发（Ctrl+C 退出）")
    p_fwd.add_argument("--port", required=True, help="串口名，如 COM9")
    p_fwd.add_argument("--baud", type=int, default=115200, help="波特率（默认 115200）")
    p_fwd.add_argument("--mode", default="tcp_server",
                       choices=["tcp_client", "tcp_server", "udp"],
                       help="转发模式（默认 tcp_server）")
    p_fwd.add_argument("--addr", required=True,
                       help="网络地址 ip:port（tcp_server 为绑定地址，其余为对端地址）")

    # send 子命令：AI 直接发命令给设备（批17，可选 --expect 等回应，闭环）
    p_send = sub.add_parser("send", help="发数据到串口（文本/HEX，可选等待回应）")
    p_send.add_argument("--port", required=True, help="串口名，如 COM9")
    p_send.add_argument("--pid", type=int, help="指定 GUI 进程，端口必须匹配。用 where 查看 PID")
    p_send.add_argument("--baud", type=int, help="波特率（直连默认 115200，GUI 默认沿用当前值，已连接时须匹配）")
    g = p_send.add_mutually_exclusive_group(required=True)
    g.add_argument("--text", default=None, help="文本内容（UTF-8 原样发送）")
    g.add_argument("--hex", dest="hex_data", default=None,
                   help='HEX 内容（如 "01 0xAA"，空格与 0x 前缀可省略）')
    p_send.add_argument("--crlf", action="store_true", help="发送后追加 \\r\\n")
    p_send.add_argument("--expect", default=None,
                        help="发送后等待回应包含该子串（区分大小写）")
    p_send.add_argument("--timeout", type=float, default=3.0,
                        help="--expect 等待超时秒数（默认 3）")
    p_send.add_argument("--log-dir", default=default_logs(), help="日志目录（可覆盖默认位置）")

    # mark 子命令：往当天日志插事件锚点（批17，AI 按时间段切片分析的坐标）
    p_mark = sub.add_parser("mark", help="在日志中插入 [MARK] 事件锚点行")
    p_mark.add_argument("--text", default=None, help="锚点内容（如 开始压力测试）")
    p_mark.add_argument("--log-dir", default=default_logs(), help="日志目录（可覆盖默认位置）")

    # where 子命令：读取运行时发现文件，输出工具/日志目录与连接状态（批20）
    p_where = sub.add_parser("where", help="查看运行实例、日志目录、串口占用和共享状态（JSON）")

    # ctrl 子命令：遥控 GUI 的串口开关/状态（批23，经命令桥，GUI 在运行时可用）
    p_ctrl = sub.add_parser("ctrl",
                            help="遥控运行中的 GUI：status 查状态 / open 开串口 / close 关串口")
    p_ctrl.add_argument("action", choices=["status", "open", "close"],
                        help="status=查询连接状态；open=打开（可覆盖端口/波特率）；close=关闭")
    p_ctrl.add_argument("--pid", type=int, help="指定 GUI 进程，多窗口时用 where 查看 PID")
    p_ctrl.add_argument("--port", default=None, help="open 时指定串口，status/close 时核对目标串口")
    p_ctrl.add_argument("--baud", default=None, help="open 时覆盖波特率")

    # launch 子命令：AI 自动拉起 GUI（批23.5，分离进程，等发现文件出现即返回）
    sub.add_parser("launch", help="启动串口工具 GUI（已运行则直接返回实例信息）")

    # snapshot 子命令：导出最近时长内的日志为独立小文件（批19，正好塞进 AI 上下文）
    p_snap = sub.add_parser("snapshot", help="导出最近一段日志（AI 上下文切片）")
    p_snap.add_argument("--last", default="10m",
                        help="导出最近时长，如 30s / 5m / 2h（默认 10m）")
    p_snap.add_argument("--grep", default=None, help="关键词过滤")
    p_snap.add_argument("--dir", dest="direction", default=None,
                        choices=["TX", "RX"], help="方向过滤")
    p_snap.add_argument("--date", default=None, help="日期 YYYYMMDD（默认今天）")
    p_snap.add_argument("--out", default=None,
                        help="输出文件路径（缺省打印到 stdout）")
    p_snap.add_argument("--log-dir", default=default_logs(), help="日志目录（可覆盖默认位置）")

    from aibox.cli.data_tools import register_parser, run as run_data_tools
    register_parser(sub)
    from aibox.cli.firmware import register_parser as register_firmware, run as run_firmware
    register_firmware(sub)
    from aibox.cli import firmware_library
    firmware_library.register_parser(sub)
    from aibox.cli.calculators import register_parser as register_calculators, run as run_calculators
    register_calculators(sub)
    from aibox.cli.workspace import register_parser as register_projects, run as run_projects
    register_projects(sub)
    from aibox.cli.modbus import register_parser as register_modbus, run as run_modbus
    register_modbus(sub)
    from aibox.cli.esp import register_parser as register_esp, run as run_esp
    register_esp(sub)
    from aibox.cli.network_tools import register_parser as register_network_tools, run as run_network_tools
    register_network_tools(sub)
    from aibox.cli.resources import register_parser as register_resources, run as run_resources
    register_resources(sub)
    from aibox.cli.automation import register_parser as register_automation, run as run_automation
    register_automation(sub)
    from aibox.cli import serial_simulator
    serial_simulator.register_parser(sub)
    from aibox.cli.ble import register_parser as register_ble, run as run_ble
    register_ble(sub)
    from aibox.cli.lora import register_parser as register_lora, run as run_lora
    register_lora(sub)
    from aibox.cli.can_tools import register_parser as register_can, run as run_can
    register_can(sub)
    from aibox.cli.protocol import register_parser as register_protocol, run as run_protocol
    register_protocol(sub)
    from aibox.cli.iot_codec import register_parser as register_codec, run as run_codec
    register_codec(sub)
    from aibox.cli.debug_tools import register_parser as register_debug, run as run_debug
    register_debug(sub)
    from aibox.cli.production import register_parser as register_production, run as run_production
    register_production(sub)
    from aibox.cli.diagnostics import register_parser as register_diagnostics, run as run_diagnostics
    register_diagnostics(sub)
    from aibox.cli import acquisition
    acquisition.register_parser(sub)
    from aibox.cli import device_panel, usb_hid, updates
    updates.register_parser(sub)
    usb_hid.register_parser(sub)
    device_panel.register_parser(sub)
    from aibox.cli.device_profiles import register_parser as register_devices, run as run_devices
    register_devices(sub)
    from aibox.cli.stm32_tools import register_parser as register_stm32, run as run_stm32
    register_stm32(sub)
    from aibox.cli.linux_tools import register_parser as register_linux, run as run_linux
    register_linux(sub)
    from aibox.cli import session
    session.register_parser(sub)
    from aibox.cli import activity
    activity.register_parser(sub)
    args = parser.parse_args(argv)
    handlers = {
        'update': updates.run,
        'simulate': serial_simulator.run,
        'activity': activity.run, 'session': session.run, 'linux': run_linux,
        **dict.fromkeys(('build', 'crash', 'context', 'net', 'gdb'), run_stm32),
        'device': run_devices, 'diagnose': run_diagnostics, 'panel': device_panel.run, 'hid': usb_hid.run, 'plot': acquisition.run, 'capture': acquisition.run, 'production': run_production,
        'debug': run_debug, 'codec': run_codec, 'protocol': run_protocol, 'can': run_can,
        'lora': run_lora, 'ble': run_ble, 'data': run_data_tools, 'firmware': run_firmware, 'library': firmware_library.run,
        'calc': run_calculators, 'project': run_projects, 'modbus': run_modbus, 'esp': run_esp,
        'http': run_network_tools, 'mqtt': run_network_tools, 'resource': run_resources,
        'task': run_automation, 'timeline': run_automation,
    }
    return activity.track(args, handlers.get(args.command, _serial_command))


def _serial_command(args):
    def _parse_duration(text):
        """时长字符串 → 秒数（30s/5m/2h）；非法返回 None（批18/19 共用）"""
        unit = text[-1]
        mult = {"s": 1, "m": 60, "h": 3600}.get(unit)
        if mult is None or not text[:-1].isdigit():
            return None
        return int(text[:-1]) * mult

    if args.command == "read":
        # --since 单位解析：30s / 5m / 2h → 秒数；非法单位报错退出
        since = None
        if args.since:
            since = _parse_duration(args.since)
            if since is None:
                print("非法 --since 值 %r（支持 30s / 5m / 2h）" % args.since,
                      file=sys.stderr)
                return 1
        filters = dict(date=args.date, tail=args.tail, grep=args.grep,
                       direction=args.direction, context=args.context, since=since)

        def _emit(ls):
            """按 --json 与否输出一批行（follow 循环复用）"""
            if args.json:
                import re as _re
                arr = []
                for line in ls:
                    m = _re.match(
                        r"\[([\d:.]+)\] \[(TX|RX|MARK|SESSION)\] (.*)$", line)
                    arr.append(
                        {"ts": m.group(1), "dir": m.group(2), "text": m.group(3)}
                        if m else {"ts": "", "dir": "", "text": line}
                    )
                print(json.dumps(arr, ensure_ascii=False))
            else:
                for line in ls:
                    print(line)

        if args.follow:
            # 跟随模式（批19）：tail -f 语义，每 0.5s 轮询新行直到 Ctrl+C
            from aibox.core.log_query import follow_new_lines

            state = {}
            try:
                _emit(follow_new_lines(args.log_dir, state, **filters))
                sys.stdout.flush()
                while True:
                    time.sleep(0.5)
                    fresh = follow_new_lines(args.log_dir, state, **filters)
                    if fresh:
                        _emit(fresh)
                        sys.stdout.flush()
            except KeyboardInterrupt:
                pass
            return 0
        _emit(query_lines(args.log_dir, **filters))
        return 0

    if args.command == "stats":
        # 统计当天日志 → JSON 到 stdout（AI 一条命令掌握日志全貌）
        from aibox.core.stats import compute_stats
        kws = args.keywords.split(",") if args.keywords else None
        lines = query_lines(Path(args.log_dir), date=args.date)
        print(json.dumps(compute_stats(lines, keywords=kws), ensure_ascii=False))
        return 0

    if args.command == "send":
        from aibox.cli.serial_commands import send
        return send(args)

    if args.command == "launch":
        # AI 自动拉起 GUI（批23.5）：优先启动登记的 exe（与用户日常使用一致），
        # 无登记时回退 pip 环境的 python -m aibox.ui；分离进程，等发现文件出现即返回
        import os as _os
        import subprocess as _sub
        import time as _t

        from aibox.core.runtime_info import list_runtime, read_install
        infos = list_runtime()
        if infos:
            print(json.dumps({"ok": True, "already_running": True,
                              "instances": infos}, ensure_ascii=False))
            return 0
        ins = read_install()
        sibling = Path(sys.executable).parent / ('aibox.exe' if _os.name == 'nt' else 'aibox')
        if getattr(sys, 'frozen', False) and sibling.is_file():
            argv = [str(sibling)]
        elif ins and _os.path.isfile(ins["exe_path"]):
            argv = [ins["exe_path"]]  # exe 模式：日志目录在 exe 旁，与用户习惯一致
        elif getattr(sys, 'frozen', False):
            print('找不到同目录的 aibox GUI，请完整解压运行包并保留 _internal 目录', file=sys.stderr)
            return 1
        else:
            argv = [sys.executable, "-m", "aibox.ui"]  # pip 模式回退
        flags = 0
        if _os.name == "nt":  # Windows 分离进程：CLI 退出不带走 GUI
            flags = _sub.DETACHED_PROCESS | _sub.CREATE_NEW_PROCESS_GROUP
        _sub.Popen(argv, creationflags=flags,
                   stdout=_sub.DEVNULL, stderr=_sub.DEVNULL, stdin=_sub.DEVNULL)
        deadline = _t.time() + 15
        while _t.time() < deadline:  # GUI 启动后写 %APPDATA% 发现文件，出现即视为就绪
            infos = list_runtime()
            if infos:
                print(json.dumps({"ok": True, "already_running": False,
                                  "instances": infos}, ensure_ascii=False))
                return 0
            _t.sleep(0.3)
        print("GUI 启动超时（15s 内未发现运行时文件，检查 PySide6 环境）", file=sys.stderr)
        return 1

    if args.command == "ctrl":
        from aibox.cli.serial_commands import control
        return control(args)

    if args.command == "where":
        # 运行时发现（批21 多实例安全）：AI 第一步跑它拿 log_dir 数组，后续 read --log-dir <任一目录>
        from aibox.core.runtime_info import list_runtime, serial_owners

        infos = [dict(item, serial_owners=serial_owners(item)) for item in list_runtime()]
        if not infos:
            print("未发现运行中的工具实例（%APPDATA%/aibox/ 下无存活实例）："
                  "请先打开软件（aibox-ui 或 exe）", file=sys.stderr)
            return 1
        # JSON 数组：每个元素是一个实例（pid/install_dir/log_dir/port/baud/connected）
        print(json.dumps(infos, ensure_ascii=False))
        return 0

    if args.command == "mark":
        # 日志事件锚点（批17）：独立进程 append [MARK] 行，UI read 可读出
        from aibox.core.log_writer import append_line

        text = (args.text or "").strip()
        if not text:
            print("mark 需要 --text 非空内容", file=sys.stderr)
            return 1
        append_line(args.log_dir, "MARK", text)
        print(json.dumps({"ok": True, "marked": text}, ensure_ascii=False))
        return 0

    if args.command == "snapshot":
        # 上下文切片（批19）：导出最近时长内的日志为独立小文件或 stdout
        from datetime import datetime as _dt

        seconds = _parse_duration(args.last)
        if seconds is None:
            print("非法 --last 值 %r（支持 30s / 5m / 2h）" % args.last,
                  file=sys.stderr)
            return 1
        lines = query_lines(
            Path(args.log_dir), date=args.date, grep=args.grep,
            direction=args.direction, since=seconds,
        )
        header = (
            "# aibox snapshot %s\n# last=%s grep=%s dir=%s lines=%d\n"
            % (_dt.now().strftime("%Y-%m-%d %H:%M:%S"), args.last,
               args.grep or "-", args.direction or "-", len(lines))
        )
        body = header + "\n".join(lines) + ("\n" if lines else "")
        if args.out:
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(body)
            print(json.dumps(
                {"ok": True, "out": args.out, "lines": len(lines)},
                ensure_ascii=False))
        else:
            sys.stdout.write(body)
        return 0

    if args.command == "forward":
        # 无 GUI 透传转发：串口 ↔ 网络互连，Ctrl+C 优雅退出
        import serial
        from aibox.core.network_forward import NetworkForwarder
        try:
            from aibox.core.serial_reader import SerialReader
            ser = SerialReader.open_port(args.port, args.baud, timeout=0.1)
            fwd = NetworkForwarder(args.mode, args.addr, on_to_serial=ser.write)
            fwd.start()
            print(json.dumps({"ok": True, "mode": args.mode, "addr": args.addr,
                              "port": args.port, "baud": args.baud},
                             ensure_ascii=False))
            try:
                while True:
                    data = ser.read(4096)
                    if data:
                        fwd.send_to_net(data)
            except KeyboardInterrupt:
                pass
            finally:
                fwd.stop()
                ser.close()
            return 0
        except Exception as exc:
            print(str(exc), file=sys.stderr)
            return 1

    if args.command == "probes":
        from aibox.flash.daplink import connected_probes
        try:
            print(json.dumps(dict(probes=connected_probes()), ensure_ascii=False))
            return 0
        except Exception as exc:
            print(str(exc), file=sys.stderr)
            return 1

    if args.command == "detect":
        # 检测失败 → 错误到 stderr、非 0 退出码（AC-021 CLI 侧）
        from aibox.flash import get_flasher
        try:
            fl = get_flasher(args.flasher)
            # 串口烧录器：注入端口/波特率（daplink 忽略，批9 补齐 detect 路径）
            if hasattr(fl, "configure"):
                fl.configure(port=args.port, baud=args.baud)
            probe_options = {
                name: value
                for name, value in (("target", args.target), ("probe_id", args.probe_id),
                                    ("pack", args.pack), ("frequency", args.frequency))
                if value is not None
            }
            if probe_options and fl.name != "daplink":
                raise ValueError("--target、--probe-id、--frequency 和 --pack 仅适用于 pyOCD 烧录器检测")
            info = fl.detect(**probe_options)
        except Exception as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(json.dumps(info, ensure_ascii=False))
        return 0

    if args.command == "flash":
        # 烧录：失败（校验/无探头/硬件）→ stderr、非 0；成功 → JSON 含进度（AC-024）
        from aibox.flash import get_flasher
        progress_log = []
        try:
            fl = get_flasher(args.flasher)
            # 串口烧录器：注入端口/波特率（daplink 忽略）
            if hasattr(fl, "configure"):
                fl.configure(port=args.port, baud=args.baud)
            options = {k: getattr(args, k) for k in ('target', 'probe_id', 'pack', 'frequency', 'base')
                       if getattr(args, k) is not None}
            if (options or args.check or args.check_target) and fl.name != 'daplink':
                raise ValueError('烧录器参数及烧录前检查仅适用于 pyOCD')
            from aibox.core.firmware_library import Library, flash_file
            if args.check or args.check_target:
                if args.version_id is not None:
                    with Library().checked(args.version_id, base=options.get('base')) as (private, saved):
                        options['base'] = saved['base']
                        check = fl.check(private, check_target=args.check_target, **options)
                else:
                    check = fl.check(args.firmware, check_target=args.check_target, **options)
                print(json.dumps(check, ensure_ascii=False))
                return 0
            if args.version_id is not None and not args.confirm:
                raise ValueError('请先核对历史版本，再使用 --board 编号和 --confirm 确认重烧')
            result = flash_file(fl, args.firmware, progress_log.append, options, board_id=args.board,
                                version_id=args.version_id, port=args.port)
            ok = result['ok']
        except Exception as exc:
            print(str(exc), file=sys.stderr)
            return 1
        if not ok:
            print("烧录失败: 目标中止或链路异常", file=sys.stderr)
            return 1
        print(json.dumps(dict(result, progress=progress_log), ensure_ascii=False))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
