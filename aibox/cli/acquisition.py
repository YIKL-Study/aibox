"""Passive UART measurements and triggered reports."""
import json
from pathlib import Path
import sys


def register_parser(sub):
    from aibox.core.app_paths import default_logs
    plot = sub.add_parser('plot', help='从带时间戳的串口日志提取曲线并测量、导出 CSV')
    plot.add_argument('--input', required=True)
    plot.add_argument('--pattern', required=True, help='每个数值捕获组对应一个通道')
    plot.add_argument('--csv', help='新 CSV 文件路径，保留最近 500 个采样点')
    plot.add_argument('--cursors', nargs=2, type=int, metavar=('A', 'B'), help='窗口内从 1 开始的两个点序号')
    plot.add_argument('--edge', choices=['rising', 'falling'])
    plot.add_argument('--channel', help='触发通道名，默认第一个')
    plot.add_argument('--level', type=float)
    plot.add_argument('--post', type=int, default=0, help='触发后保留的采样点数')
    capture = sub.add_parser('capture', help='从已有日志回放或实时抓取异常现场，不发送指令')
    capture.add_argument('action', choices=['replay', 'monitor', 'list', 'show'])
    capture.add_argument('--log-dir', default=default_logs(), help='日志目录，报告位于 captures 子目录')
    capture.add_argument('--input', help='回放的串口日志或要查看的 JSON 报告')
    capture.add_argument('--seconds', type=float, default=60)
    capture.add_argument('--before', type=float, default=30)
    capture.add_argument('--after', type=float, default=10)
    capture.add_argument('--trigger', default='HardFault')
    capture.add_argument('--boot', default='BOOT')
    capture.add_argument('--heartbeat', default='', help='心跳关键词，留空不检查')
    capture.add_argument('--silence', type=float, default=30)


def plot_log(args):
    from aibox.core.fault_capture import LogRecords
    from aibox.core.plot_model import PlotModel
    model = PlotModel()
    model.set_pattern(args.pattern)
    if not model.channels:
        raise ValueError('请输入有效提取规则')
    if args.edge:
        if args.level is None:
            raise ValueError('触发需要 --level')
        model.arm(args.channel, args.edge, args.level, args.post)
    elif args.level is not None or args.post or args.channel:
        raise ValueError('触发参数需要 --edge')
    def feed(stamp, direction, text):
        if direction == 'RX':
            model.feed_line(text, stamp)
    log = LogRecords(feed)
    log.replay(args.input)
    if not model.times:
        raise ValueError('日志没有匹配的 RX 数值行')
    result = dict(samples=len(model.times), total=model.total, channels=list(model.channels),
                  start_s=model.times[0], end_s=model.times[-1], trigger_sample=model.trigger_sample,
                  frozen=model.frozen, counts=dict(log.counters))
    if args.cursors:
        result['measurement'] = model.measure(*(i - 1 for i in args.cursors))
    if args.csv:
        result['csv'] = model.export_csv(args.csv)
    return result


def run(args):
    try:
        from aibox.core.fault_capture import capture_logs, read_report
        if args.command == 'plot':
            result = plot_log(args)
        elif bool(args.input) != (args.action in ('show', 'replay')):
            raise ValueError('仅回放和查看报告时需要 --input')
        elif args.action == 'show':
            result = read_report(args.input)
        elif args.action == 'list':
            import heapq
            root = Path(args.log_dir).resolve() / 'captures'
            items = (str(p) for p in root.glob('fault-*.json') if p.is_file() and not p.is_symlink())
            result = dict(reports=heapq.nlargest(100, items))
        else:
            result = capture_logs(args.log_dir, path=args.input, seconds=args.seconds, before=args.before,
                                  after=args.after, trigger=args.trigger, boot=args.boot,
                                  heartbeat=args.heartbeat, silence=args.silence)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 0
    except (ValueError, OSError, OverflowError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
