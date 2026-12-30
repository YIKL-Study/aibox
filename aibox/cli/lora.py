"""Offline LoRa tooling; serial modules use the existing send/task commands."""
import json
import sys


def register_parser(sub):
    root=sub.add_parser('lora',help='LoRaWAN 离线编解码、空中时间与应用负载（JSON）')
    actions=root.add_subparsers(dest='lora_action',required=True)
    for operation in ('decode','encode','airtime','payload','mac'):
        p=actions.add_parser(operation)
        if operation in ('decode','payload','mac'):p.add_argument('data',help='HEX（decode/payload 可用 parameters 指定 Base64）')
        p.add_argument('--parameters',default='{}',help='操作参数 JSON，encode 为报文字段，airtime 为射频参数')
        if operation in ('decode','encode'):p.add_argument('--keys-env',default='{}',help='密钥类型到环境变量名的 JSON 对象，不在参数中传递密钥值')


def run(args):
    try:
        from aibox.core.lora import execute
        result=execute(args.lora_action,getattr(args,'data',''),json.loads(args.parameters),json.loads(getattr(args,'keys_env','{}')))
        print(json.dumps(result,ensure_ascii=False,allow_nan=False));return 0
    except (ValueError,TypeError,KeyError,OverflowError) as exc:
        print(str(exc),file=sys.stderr);return 1
