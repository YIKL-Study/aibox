"""嵌入式图片/字体资源转换。输出新文件，明确区分 raw、LVGL v8/v9 和自定义字体。"""
import io
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path


_identifier = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,63}$')


def identifier(name):
    if not _identifier.fullmatch(name): raise ValueError('C 名称须为 1–64 位标识符')
    return name


def check_cancel(cancel):
    if cancel is not None and cancel.is_set(): raise ValueError('资源转换已取消')


def write_outputs(outputs, cancel=None):
    paths = {Path(path).resolve(): value for path, value in outputs.items()}
    if len(paths) != len(outputs) or any(path.exists() for path in paths): raise ValueError('所有输出必须为新文件，不覆盖已有文件')
    created = []
    try:
        for path, content in paths.items():
            check_cancel(cancel); path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('xb') as stream:
                created.append(path)
                for offset in range(0, len(content), 1024 ** 2):
                    check_cancel(cancel); stream.write(content[offset:offset + 1024 ** 2])
    except BaseException:
        for path in created: path.unlink(missing_ok=True)
        raise
    return [str(path) for path in paths]


def c_array(name, data):
    identifier(name)
    lines = [', '.join('0x%02X' % value for value in data[start:start + 16]) for start in range(0, len(data), 16)]
    return 'static const uint8_t %s[] = {\n    %s\n};\n' % (name, ',\n    '.join(lines) or '0')


def color_values(value):
    value = value.strip().removeprefix('#')
    if not re.fullmatch('[0-9a-fA-F]{6}', value): raise ValueError('颜色格式须为 #RRGGBB')
    r, g, b = (int(value[i:i + 2],16) for i in (0,2,4))
    rgb565 = (r >> 3) << 11 | (g >> 2) << 5 | b >> 3
    return dict(hex='#' + value.upper(), rgb=[r,g,b], rgb565='0x%04X' % rgb565,
                little_endian=rgb565.to_bytes(2,'little').hex(' ').upper(), big_endian=rgb565.to_bytes(2,'big').hex(' ').upper())


def convert_image(source, output, mode='raw', pixel_format='RGB565', output_format='c', name='image_asset',
                  endian='little', scan='row', bit_order='msb', threshold=128, invert=False, background='#FFFFFF', align=1, cancel=None):
    from PIL import Image, ImageOps, ImageColor
    identifier(name); output = Path(output).resolve()
    if mode not in ('raw','lvgl8','lvgl9') or pixel_format not in ('MONO','RGB565','RGB888','ARGB8888') or output_format not in ('c','bin'):
        raise ValueError('图片模式/格式非法')
    if endian not in ('little','big') or scan not in ('row','column') or bit_order not in ('msb','lsb') or type(threshold) is not int or not 0 <= threshold <= 255 or align not in (1,4,8,16,32,64): raise ValueError('取模参数非法')
    if mode != 'raw' and (pixel_format=='MONO' or endian!='little'): raise ValueError('LVGL 描述符仅支持小端 RGB565/RGB888/ARGB8888；单色或交换字节请用 raw')
    if mode == 'lvgl8' and (pixel_format not in ('RGB565','ARGB8888') or align != 1): raise ValueError('LVGL v8 支持 RGB565（深度16）或 ARGB8888（深度32），不支持行填充')
    if pixel_format=='MONO' and align!=1: raise ValueError('单色扫描不使用彩色行对齐，align 须为 1')
    if output.suffix.lower() != '.' + output_format: raise ValueError('输出扩展名须与格式一致')
    with Image.open(source) as opened:
        if opened.width * opened.height > 4 * 1024 ** 2: raise ValueError('图片限制 4M 像素')
        image = ImageOps.exif_transpose(opened).convert('RGBA')
    width, height = image.size
    if mode == 'lvgl8' and (width > 2047 or height > 2047): raise ValueError('LVGL v8 宽高最多 2047')
    if max(width,height) > 65535: raise ValueError('宽高超出 16 位')
    bg = Image.new('RGBA',image.size,ImageColor.getrgb(background)+(255,)); bg.alpha_composite(image)
    opaque = bg.convert('RGB'); data=bytearray(); stride=0
    if pixel_format=='MONO':
        gray=opaque.convert('L'); preview=Image.new('RGBA', image.size, (255,255,255,255))
        outer, inner=(height,width) if scan=='row' else (width,height)
        for first in range(outer):
            check_cancel(cancel); line=bytearray((inner+7)//8)
            for second in range(inner):
                x,y=(second,first) if scan=='row' else (first,second)
                bit=(gray.getpixel((x,y)) < threshold) ^ bool(invert)
                if bit: line[second//8] |= 1 << (7-second%8 if bit_order=='msb' else second%8)
                preview.putpixel((x,y),(0,0,0,255) if bit else (255,255,255,255))
            data.extend(line)
        stride=(inner+7)//8
    else:
        bpp={'RGB565':2,'RGB888':3,'ARGB8888':4}[pixel_format]
        stride=((width*bpp+align-1)//align)*align
        if stride>65535: raise ValueError('LVGL 行跨度超过 16 位')
        preview=image.copy() if pixel_format=='ARGB8888' else opaque.convert('RGBA')
        for y in range(height):
            check_cancel(cancel); line=bytearray()
            for x in range(width):
                if pixel_format=='ARGB8888':
                    r,g,b,a=image.getpixel((x,y)); line.extend((b,g,r,a))
                else:
                    r,g,b=opaque.getpixel((x,y))
                    if pixel_format=='RGB565':
                        value=(r>>3)<<11|(g>>2)<<5|b>>3; line.extend(value.to_bytes(2,endian))
                        preview.putpixel((x,y),((r>>3)*255//31,(g>>2)*255//63,(b>>3)*255//31,255))
                    elif mode=='lvgl9': line.extend((b,g,r))
                    else: line.extend((r,g,b))
            line.extend(b'\0'*(stride-len(line))); data.extend(line)
    header=b''; color_enum=None
    if mode=='lvgl8': header=struct.pack('<I',(4 if pixel_format=='RGB565' else 5)|(width<<10)|(height<<21))
    if mode=='lvgl9':
        code={'RGB565':0x12,'RGB888':0x0F,'ARGB8888':0x10}[pixel_format]
        header=struct.pack('<BBHHHHH',0x19,code,0,width,height,stride,0)
    if output_format=='bin': content=header+bytes(data)
    else:
        text='#include <stdint.h>\n'
        if mode!='raw': text+='#include "lvgl.h"\n'
        text+=c_array(name+'_map',data)
        if mode=='lvgl8':
            depth=16 if pixel_format=='RGB565' else 32
            text+='#if LVGL_VERSION_MAJOR != 8 || LV_COLOR_DEPTH != %d\n#error "LVGL v8 color depth mismatch"\n#endif\n' % depth
            if depth==16: text+='#if LV_COLOR_16_SWAP\n#error "Generated RGB565 requires LV_COLOR_16_SWAP=0"\n#endif\n'
            cf='LV_IMG_CF_TRUE_COLOR' if depth==16 else 'LV_IMG_CF_TRUE_COLOR_ALPHA'
            text+='const lv_img_dsc_t %s = {.header={.cf=%s,.always_zero=0,.w=%d,.h=%d},.data_size=%d,.data=%s_map};\n' % (name,cf,width,height,len(data),name)
        elif mode=='lvgl9':
            text+='#if LVGL_VERSION_MAJOR != 9\n#error "LVGL v9 required"\n#endif\n'
            text+='const lv_image_dsc_t %s = {.header={.magic=LV_IMAGE_HEADER_MAGIC,.cf=LV_COLOR_FORMAT_%s,.flags=0,.w=%d,.h=%d,.stride=%d},.data_size=%d,.data=%s_map};\n' % (name,pixel_format,width,height,stride,len(data),name)
        else: text+='const uint32_t %s_width=%d, %s_height=%d, %s_stride=%d;\n' % (name,width,name,height,name,stride)
        content=text.encode('utf-8')
    buffer=io.BytesIO(); preview.thumbnail((1024,1024)); preview.save(buffer,format='PNG')
    meta=dict(mode=mode,pixel_format=pixel_format,width=width,height=height,stride=stride,payload_bytes=len(data), endian=endian,scan=scan,bit_order=bit_order,
              memory_order='BGRA' if pixel_format=='ARGB8888' else 'BGR' if mode=='lvgl9' and pixel_format=='RGB888' else pixel_format,
              source=str(Path(source).resolve()), output=str(output))
    preview_path=output.with_name(output.name+'.preview.png'); manifest=output.with_name(output.name+'.json')
    meta['files']=write_outputs({output:content,preview_path:buffer.getvalue(),manifest:json.dumps(meta,ensure_ascii=False,indent=2).encode()},cancel)
    meta['preview']=str(preview_path)
    return meta


def _font_sources(fonts, chars, size, directory):
    from fontTools.ttLib import TTFont
    import freetype
    faces=[]; coverage=[]
    for index,path in enumerate(fonts):
        with TTFont(path) as font:
            coverage.append(set((font.getBestCmap() or {}).keys()))
            normalized=Path(directory)/('%d.ttf'%index); font.flavor=None; font.save(normalized)
        # Keep FreeType from locking the temporary TTF during Windows cleanup.
        face = freetype.Face.from_bytes(normalized.read_bytes())
        face.set_pixel_sizes(0, size)
        faces.append(face)
    missing=[ord(char) for char in chars if not any(ord(char) in values for values in coverage)]
    if missing: raise ValueError('字体缺少字符：'+', '.join('U+%04X'%value for value in missing[:20]))
    return faces, coverage


def convert_font(fonts, output, chars, size=24, bpp=4, mode='lvgl9', output_format='c', name='font_asset', cancel=None, converter=None):
    from PIL import Image
    import freetype
    identifier(name); output=Path(output).resolve()
    if isinstance(fonts,str): fonts=[fonts]
    if not fonts or len(fonts)>8 or any(Path(path).suffix.lower() not in ('.ttf','.otf','.woff') for path in fonts): raise ValueError('选择 1–8 个 TTF/OTF/WOFF 字体')
    chars=''.join(sorted(set(char for char in chars if ord(char)>=32 and ord(char)!=127),key=ord))
    if not chars or len(chars)>4096 or type(size) is not int or not 1<=size<=128 or bpp not in (1,2,4,8): raise ValueError('字符 1–4096，字号 1–128，Bpp 1/2/4/8')
    if mode not in ('raw','lvgl8','lvgl9') or output_format not in ('c','bin') or output.suffix.lower()!='.'+output_format: raise ValueError('字体模式或输出扩展名非法')
    check_cancel(cancel)
    with tempfile.TemporaryDirectory(prefix='aibox-font-') as directory:
        faces,coverage=_font_sources(fonts,chars,size,directory)
        columns=min(8,len(chars)); cell=size+16; preview=Image.new('RGBA',(columns*cell,math.ceil(min(len(chars),64)/columns)*cell),(255,255,255,255))
        data=bytearray(); glyphs=[]
        for index,char in enumerate(chars):
            check_cancel(cancel); face=next(face for face,cmap in zip(faces,coverage) if ord(char) in cmap)
            face.load_char(char, freetype.FT_LOAD_RENDER)
            bitmap=face.glyph.bitmap; width,height=bitmap.width,bitmap.rows; pitch=bitmap.pitch; buffer=bytes(bitmap.buffer)
            pixels=[]
            for y in range(height):
                row=y if pitch>=0 else height-1-y
                pixels.extend(buffer[row*abs(pitch):row*abs(pitch)+width])
            offset=len(data)
            for y in range(height):
                line=bytearray((width*bpp+7)//8)
                for x in range(width):
                    value=(pixels[y*width+x]*((1<<bpp)-1)+127)//255
                    bit=x*bpp; line[bit//8] |= value << (8-bpp-bit%8)
                data.extend(line)
            glyphs.append(dict(codepoint=ord(char),width=width,height=height,advance=round(face.glyph.advance.x/64),x_offset=face.glyph.bitmap_left,y_offset=-face.glyph.bitmap_top,offset=offset))
            if index<64 and width and height:
                mask=Image.frombytes('L',(width,height),bytes(pixels)); tile=Image.new('RGBA',(width,height),(0,0,0,255))
                preview.paste(tile,((index%columns)*cell+8+face.glyph.bitmap_left,(index//columns)*cell+size-face.glyph.bitmap_top+8),mask)
        preview_buffer=io.BytesIO(); preview.save(preview_buffer,format='PNG')
        if mode=='raw':
            if output_format=='bin':
                header=struct.pack('<4sHHII',b'AIFN',1,size,bpp,len(glyphs)); base=16+20*len(glyphs)
                records=b''.join(struct.pack('<IIHHHhhH',g['codepoint'],base+g['offset'],g['width'],g['height'],g['advance'],g['x_offset'],g['y_offset'],0) for g in glyphs)
                content=header+records+bytes(data)
            else:
                content=('#include <stdint.h>\n'+c_array(name+'_bitmap',data)+
                         'typedef struct {uint32_t codepoint,offset; uint16_t width,height,advance; int16_t x_offset,y_offset;} '+name+'_glyph_t;\n'+
                         'const '+name+'_glyph_t '+name+'_glyphs[] = {\n'+',\n'.join('    {%d,%d,%d,%d,%d,%d,%d}'%(g['codepoint'],g['offset'],g['width'],g['height'],g['advance'],g['x_offset'],g['y_offset']) for g in glyphs)+'\n};\n'+
                         'const uint32_t '+name+'_bpp='+str(bpp)+', '+name+'_glyph_count='+str(len(glyphs))+';\n').encode()
        else:
            root=Path(getattr(sys,'_MEIPASS',Path(__file__).resolve().parents[2]))
            bundled_node=root/'tools/lvgl'/('node.exe' if sys.platform=='win32' else 'node')
            node=str(bundled_node) if bundled_node.is_file() else shutil.which('node')
            script=Path(converter) if converter else root/'tools/lvgl/node_modules/lv_font_conv/lv_font_conv.js'
            if not node or not script.is_file(): raise ValueError('LVGL 字体转换需要 Node.js 与 lv_font_conv 1.5.3：在源码目录执行 npm ci --prefix tools/lvgl')
            temporary=Path(directory)/('font.'+output_format)
            command=[node,str(script),'--size',str(size),'--bpp',str(bpp),'--format','lvgl' if output_format=='c' else 'bin','--output',str(temporary),'--lv-font-name',name,'--lv-include','lvgl.h']
            assigned=set()
            for path,cmap in zip(fonts,coverage):
                symbols=''.join(char for char in chars if ord(char) in cmap and ord(char) not in assigned)
                if symbols:
                    command+=['--font',str(Path(path).resolve()),'--symbols',symbols]; assigned.update(map(ord,symbols))
            log_path=Path(directory)/'converter.log'
            log_stream=log_path.open('wb')
            try:
                process=subprocess.Popen(command,stdout=log_stream,stderr=subprocess.STDOUT)
            except BaseException:
                log_stream.close();raise
            started=time.monotonic()
            try:
                while process.poll() is None:
                    check_cancel(cancel)
                    if time.monotonic()-started>120: raise TimeoutError('字体转换超时')
                    time.sleep(0.05)
                log_stream.flush(); log=log_path.read_text(encoding='utf-8',errors='replace')
                if process.returncode: raise ValueError('lv_font_conv 失败：'+log[-2000:])
                content=temporary.read_bytes()
            finally:
                if process.poll() is None:
                    process.terminate()
                    try: process.wait(3)
                    except subprocess.TimeoutExpired: process.kill(); process.wait(3)
                log_stream.close()
        meta=dict(mode=mode,size=size,bpp=bpp,glyph_count=len(glyphs),bitmap_bytes=len(data),estimated_raw_flash_bytes=len(data)+20*len(glyphs), output_bytes=len(content), glyphs=glyphs,
                  native_format='AIFN v1 (custom, not LVGL)' if mode=='raw' else 'lv_font_conv 1.5.3')
        preview_path=output.with_name(output.name+'.preview.png'); manifest=output.with_name(output.name+'.json')
        meta['files']=write_outputs({output:content,preview_path:preview_buffer.getvalue(),manifest:json.dumps(meta,ensure_ascii=False,indent=2).encode()},cancel)
        meta['preview']=str(preview_path)
        return meta
