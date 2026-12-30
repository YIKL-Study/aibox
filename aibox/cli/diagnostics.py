import json
import sys

from aibox.core.app_paths import default_logs
from aibox.core.diagnostics import execute
from aibox.core.resources import write_outputs


def register_parser(sub):
    parser = sub.add_parser('diagnose', help='环境和离线自检、被动串口监测与日志回放')
    parser.add_argument('operation', choices=['environment', 'soak', 'monitor', 'replay'])
    parser.add_argument('--seconds', type=float, default=30, help='监测时长，最多 604800 秒')
    parser.add_argument('--out', help='新 JSON 报告路径。实时监测默认保存到日志目录的 reports')
    parser.add_argument('--log-dir', default=default_logs(), help='监测正在追加的串口日志目录')
    parser.add_argument('--input', help='回放一份串口日志')
    parser.add_argument('--boot', default='BOOT', help='启动标志')
    parser.add_argument('--fault', action='append', help='异常标志，可重复，覆盖默认关键词')
    parser.add_argument('--ignore-fault', action='append', help='排除的完整短语，可重复；同一行的其他故障仍计入')
    parser.add_argument('--silence', type=float, default=30, help='静默阈值，单位为秒')
    parser.add_argument('--request', help='已有 TX 帧中的请求标志，仅读取')
    parser.add_argument('--reply', help='对应 RX 标志，与 --request 成对使用')
    parser.add_argument('--progress', action='store_true', help='监测进度输出到 stderr')


def run(args):
    try:
        if args.operation in ('monitor', 'replay'):
            from aibox.core.stability import monitor, replay, report_path
            options = dict(boot=args.boot, faults=args.fault, ignore_faults=args.ignore_fault, silence=args.silence,
                           request=args.request, reply=args.reply)
            if args.operation == 'replay':
                if not args.input:
                    raise ValueError('回放需要 --input 日志文件')
                result = replay(args.input, output=args.out, **options)
            else:
                if args.input:
                    raise ValueError('监测使用 --log-dir，回放已有文件请用 replay')
                def display(info):
                    print(f"{info['elapsed_ms'] / 1000:.1f}s  RX {info['rx_records']}  "
                          f"faults {info['faults']}  silences {info['silences']}", file=sys.stderr, flush=True)
                result = monitor(args.log_dir, seconds=args.seconds, output=args.out or report_path(args.log_dir),
                                 progress=display if args.progress else None, **options)
            print(json.dumps(result, ensure_ascii=False, allow_nan=False))
            return 0 if result['status'] == 'passed' else 1
        result=execute(args.operation,args.seconds)
        if args.out:write_outputs({args.out:json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False).encode('utf-8')})
        print(json.dumps(result,ensure_ascii=True,allow_nan=False));return 1 if result.get('status') in ('failed','cancelled') else 0
    except (OSError,ValueError) as exc:print(str(exc),file=sys.stderr);return 1
