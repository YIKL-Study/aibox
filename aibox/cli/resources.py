import json
import sys
from aibox.core.resources import convert_image, convert_font, color_values


def register_parser(sub):
    root=sub.add_parser('resource',help='图片/字体/LVGL/颜色资源转换（新文件）'); actions=root.add_subparsers(dest='resource_action',required=True)
    image=actions.add_parser('image'); image.add_argument('source'); image.add_argument('--out',required=True); image.add_argument('--mode',choices=['raw','lvgl8','lvgl9'],default='lvgl9')
    image.add_argument('--pixel-format',choices=['MONO','RGB565','RGB888','ARGB8888'],default='RGB565'); image.add_argument('--format',choices=['c','bin'],default='c')
    image.add_argument('--name',default='image_asset'); image.add_argument('--endian',choices=['little','big'],default='little'); image.add_argument('--scan',choices=['row','column'],default='row')
    image.add_argument('--bit-order',choices=['msb','lsb'],default='msb'); image.add_argument('--threshold',type=int,default=128); image.add_argument('--invert',action='store_true'); image.add_argument('--background',default='#FFFFFF'); image.add_argument('--align',type=int,default=1)
    font=actions.add_parser('font'); font.add_argument('--font',action='append',required=True); font.add_argument('--chars',required=True); font.add_argument('--size',type=int,default=24); font.add_argument('--bpp',type=int,choices=[1,2,4,8],default=4)
    font.add_argument('--out',required=True); font.add_argument('--mode',choices=['raw','lvgl8','lvgl9'],default='lvgl9'); font.add_argument('--format',choices=['c','bin'],default='c'); font.add_argument('--name',default='font_asset')
    color=actions.add_parser('color'); color.add_argument('value')


def run(args):
    try:
        if args.resource_action=='image':result=convert_image(args.source,args.out,args.mode,args.pixel_format,args.format,args.name,args.endian,args.scan,args.bit_order,args.threshold,args.invert,args.background,args.align)
        elif args.resource_action=='font':result=convert_font(args.font,args.out,args.chars,args.size,args.bpp,args.mode,args.format,args.name)
        else:result=color_values(args.value)
        result.pop('glyphs',None); print(json.dumps(result,ensure_ascii=False)); return 0
    except Exception as exc:print(str(exc),file=sys.stderr); return 1
