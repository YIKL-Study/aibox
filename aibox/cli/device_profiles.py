import json
import sys
from aibox.core.device_profiles import OPERATIONS,execute
from aibox.core.workspace import Project


def register_parser(sub):
    root=sub.add_parser('device',help='工程设备档案（文件配置操作，不控制正在运行的 GUI）')
    root.add_argument('operation',choices=OPERATIONS)
    root.add_argument('--project',required=True)
    root.add_argument('--id',default='',dest='profile_id')
    root.add_argument('--parameters',default='{}',help='操作参数 JSON。scan 只枚举，select 可指定 port 复核后应用。路径相对工程目录')


def run(args):
    try:
        project = Project.open(args.project)
        if hasattr(args, 'activity'):
            args.activity.bind_project(project)
        value=execute(project,args.operation,args.profile_id,json.loads(args.parameters))
        print(json.dumps(value,ensure_ascii=False,allow_nan=False));return 0
    except (ValueError,TypeError,KeyError,OSError) as exc:print(str(exc),file=sys.stderr);return 1
