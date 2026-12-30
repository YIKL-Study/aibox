
from aibox.core.app_paths import default_logs
import json
import sys
from pathlib import Path
from aibox.core.automation import TaskRunner,load_task
from aibox.core.timeline import EventRecorder,query_timeline
from aibox.core.log_writer import LogWriter


def register_parser(sub):
    tasks=sub.add_parser('task',help='白名单声明式调试任务，失败即停，无自动重试');actions=tasks.add_subparsers(dest='task_action',required=True)
    run=actions.add_parser('run');run.add_argument('file');run.add_argument('--log-dir',default=default_logs());run.add_argument('--report');run.add_argument('--project')
    validate=actions.add_parser('validate');validate.add_argument('file')
    check = actions.add_parser('preflight', help='检查已解析任务及本地输入，不连接设备、不执行任务')
    check.add_argument('file')
    compare = actions.add_parser('compare', help='按步骤 ID 对比两份任务 JSON 报告')
    compare.add_argument('baseline')
    compare.add_argument('current')
    compare.add_argument('--out', help='可选的新 JSON 报告路径')
    timeline=sub.add_parser('timeline',help='查询跨通道 JSONL 时间线');timeline.add_argument('--log-dir',default=default_logs());timeline.add_argument('--source');timeline.add_argument('--grep');timeline.add_argument('--task-id');timeline.add_argument('--limit',type=int,default=500)


def run(args):
    writer,recorder,runner=None,None,None
    try:
        if args.command=='timeline':print(json.dumps(query_timeline(args.log_dir,args.source,args.grep,args.task_id,args.limit),ensure_ascii=False));return 0
        if args.task_action == 'compare':
            from aibox.core.regression import compare
            result = compare(args.baseline, args.current, args.out)
            print(json.dumps(result, ensure_ascii=False, allow_nan=False))
            return 0 if result['status'] == 'passed' else 1
        document=load_task(args.file)
        from aibox.core.task_flow import CONTROL, max_steps
        info = dict(valid=True, name=document['name'], steps=len(document['steps']))
        if any(s['type'] in CONTROL for s in document['steps']):
            info['max_steps'] = max_steps(document['steps'])
        if args.task_action == 'preflight':
            from aibox.core.task_preflight import preflight
            preflight(document, Path(args.file).resolve().parent)
            print(json.dumps(info, ensure_ascii=False))
            return 0
        if args.task_action=='validate':print(json.dumps(info, ensure_ascii=False));return 0
        project=None;directory=args.log_dir
        if args.project:
            from aibox.core.workspace import Project
            project=Project.open(args.project);directory=project.log_dir
        writer=LogWriter(directory);recorder=EventRecorder(directory,project.path if project else None);writer.event_sink=recorder.from_log
        runner=TaskRunner(directory,Path(args.file).resolve().parent,recorder,writer)
        from aibox.core.collaboration import run_tracked, task_activity
        activity = task_activity('cli', document, directory, project=project.path if project else None)
        try:result=run_tracked(runner,document,args.report,activity)
        except KeyboardInterrupt:
            runner.cancel();raise ValueError('任务被中断')
        print(json.dumps(result,ensure_ascii=False));return 0 if result['status']=='passed' else 1
    except Exception as exc:print(str(exc),file=sys.stderr);return 1
    finally:
        if writer is not None:writer.close()
        if recorder is not None:recorder.close()
