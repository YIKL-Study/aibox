"""Local-only virtual serial commands. No device enumeration or GUI routing."""
import json
from pathlib import Path
import sys

from aibox.core.app_paths import default_logs
from aibox.core import serial_simulator as sim
from aibox.core.resources import write_outputs


def register_parser(sub):
    parser = sub.add_parser('simulate', help='虚拟串口设备 · 录制转场景、试发和离线验收')
    commands = parser.add_subparsers(dest='action', required=True)
    info = commands.add_parser('channels', help='查看录制中的串口通道')
    info.add_argument('capture')
    convert = commands.add_parser('import', help='导入一条串口通道的 JSONL 录制')
    convert.add_argument('capture')
    convert.add_argument('--channel')
    convert.add_argument('--name', default='串口录制')
    convert.add_argument('--first', type=int, default=1, help='首轮，从 1 开始')
    convert.add_argument('--last', type=int, help='末轮，包含此轮')
    convert.add_argument('--out', required=True)
    send = commands.add_parser('send', help='单独试发指定轮次。省略数据可接收主动上报')
    send.add_argument('scenario')
    send.add_argument('--index', type=int, default=1, help='从 1 开始')
    data = send.add_mutually_exclusive_group()
    data.add_argument('--text')
    data.add_argument('--hex')
    send.add_argument('--crlf', action='store_true')
    send.add_argument('--timeout', type=float, default=3)
    for name, desc in [('task', '生成独立模拟任务文件'), ('run', '运行场景或用场景检验串口任务')]:
        child = commands.add_parser(name, help=desc)
        child.add_argument('scenario')
        child.add_argument('--task', help='可选，复用已有串口任务的指令和断言')
        if name == 'task':
            child.add_argument('--out', required=True)
        else:
            child.add_argument('--log-dir', default=default_logs())
            child.add_argument('--report', help='新 JSON 报告路径')


def _save(path, value):
    path = Path(path)
    if path.suffix.lower() != '.json':
        raise ValueError('输出须为新 JSON 文件')
    return dict(output=write_outputs({path: sim.serialize(value)})[0],
                exchanges=len(value.get('simulation', value)['exchanges']))


def _execute(args):
    from aibox.core.automation import TaskRunner, load_task
    if args.action in ('channels', 'import'):
        records = sim.load(args.capture, capture=True)
        if args.action == 'channels':
            return dict(channels=sim.channels(records))
        return _save(args.out, sim.from_capture(records, args.channel, first=args.first,
                                               last=args.last, name=args.name))
    scene = sim.load(args.scenario)
    if args.action == 'send':
        if not 1 <= args.index <= len(scene['exchanges']):
            raise ValueError('试发轮次超出场景范围')
        row = scene['exchanges'][args.index - 1]
        dev = sim.VirtualSerial(sim.scenario(scene['name'], [row]))
        data = bytes.fromhex(args.hex) if args.hex is not None else (args.text or '').encode()
        result = dev.exchange(data + (b'\r\n' if args.crlf else b''), args.timeout)
        raw = result.pop('data')
        result.update(simulated=True, exchange=args.index, reply_text=raw.decode('utf8', errors='replace'),
                      reply_hex=raw.hex(' '), status='passed' if result['event'] == 'reply' else 'failed')
        return result
    task = sim.bind_task(scene, load_task(args.task)) if args.task else sim.make_task(scene)
    if args.action == 'task':
        return _save(args.out, task)
    return TaskRunner(args.log_dir).run(task, args.report)


def run(args):
    try:
        result = _execute(args)
    except (ValueError, TypeError, OSError, OverflowError, RecursionError, KeyError) as exc:
        print(json.dumps(dict(status='failed', error=str(exc)), ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return 0 if result.get('status', 'passed') == 'passed' else 1
