import json
import os
import struct
import subprocess
from pathlib import Path
import pytest
from PIL import Image
from aibox.core.resources import convert_image, convert_font, color_values

FONT=next((p for p in (Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'),Path('C:/Windows/Fonts/arial.ttf')) if p.exists()),Path('/missing-font'))


def test_image_binary_layouts_and_mono_orders(tmp_path):
    source=tmp_path/'pixel.png'; image=Image.new('RGBA',(2,1)); image.putdata([(255,0,0,255),(0,255,0,255)]); image.save(source)
    raw=tmp_path/'raw.bin'; convert_image(source,raw,output_format='bin',pixel_format='RGB565')
    assert raw.read_bytes()==b'\x00\xf8\xe0\x07'
    v9=tmp_path/'v9.bin'; convert_image(source,v9,mode='lvgl9',output_format='bin',pixel_format='RGB888',align=4)
    assert struct.unpack('<BBHHHHH',v9.read_bytes()[:12])==(0x19,0x0F,0,2,1,8,0)
    assert v9.read_bytes()[12:]==b'\x00\x00\xff\x00\xff\x00\x00\x00'
    v8=tmp_path/'v8.bin'; convert_image(source,v8,mode='lvgl8',output_format='bin')
    assert struct.unpack('<I',v8.read_bytes()[:4])[0]==4|(2<<10)|(1<<21)
    mono=Image.new('RGB',(9,1),'white'); mono.putpixel((0,0),(0,0,0)); mono.putpixel((8,0),(0,0,0)); mono.save(source)
    msb=tmp_path/'msb.bin'; convert_image(source,msb,pixel_format='MONO',output_format='bin')
    assert msb.read_bytes()==b'\x80\x80'
    lsb=tmp_path/'lsb.bin'; convert_image(source,lsb,pixel_format='MONO',output_format='bin',bit_order='lsb')
    assert lsb.read_bytes()==b'\x01\x01'
    with pytest.raises(ValueError): convert_image(source,msb,pixel_format='MONO',output_format='bin')


def test_rgba_alpha_and_validation(tmp_path):
    source=tmp_path/'pixel.png'; Image.new('RGBA',(1,1),(1,2,3,4)).save(source)
    output=tmp_path/'alpha.bin'; result=convert_image(source,output,mode='lvgl9',pixel_format='ARGB8888',output_format='bin')
    assert output.read_bytes()[12:]==b'\x03\x02\x01\x04'
    assert Path(result['preview']).exists()
    with pytest.raises(ValueError): convert_image(source,tmp_path/'bad.c',mode='lvgl8',pixel_format='RGB888')
    with pytest.raises(ValueError): convert_image(source,tmp_path/'bad.c',mode='lvgl9',endian='big')
    assert color_values('#FF0000')['rgb565']=='0xF800'


@pytest.mark.skipif(not FONT.exists(),reason='参考字体未安装')
def test_native_font_and_official_lvgl_converter(tmp_path):
    binary=tmp_path/'raw_font.bin'
    result=convert_font([str(FONT)],binary,'AB12',size=20,bpp=4,mode='raw',output_format='bin')
    assert struct.unpack('<4sHHII',binary.read_bytes()[:16])==(b'AIFN',1,20,4,4)
    assert result['glyph_count']==4
    cfile=tmp_path/'myfont.c'; result=convert_font([str(FONT)],cfile,'AB12',size=20,mode='lvgl9',name='myfont')
    assert 'const lv_font_t myfont' in cfile.read_text()
    assert result['output_bytes']>0
    with pytest.raises(ValueError,match='缺少'):
        convert_font([str(FONT)],tmp_path/'missing.c','\U0010ffff')


def test_generated_images_and_font_compile_against_real_lvgl_headers(tmp_path):
    source=tmp_path/'pixel.png'; Image.new('RGBA',(3,2),(255,0,0,128)).save(source)
    compiled=0
    headers = Path(os.environ.get('AIBOX_LVGL_TEST_ROOT', '/tmp'))
    for major,root in ((8,headers/'lvgl-8.3.11'),(9,headers/'lvgl-9.2.2')):
        if not root.exists():continue
        image=tmp_path/('image%d.c'%major); convert_image(source,image,mode='lvgl%d'%major,name='test_image')
        font=tmp_path/('font%d.c'%major); convert_font([str(FONT)],font,'AB12',mode='lvgl%d'%major,name='test_font')
        for path in (image,font):
            args=['gcc','-std=c99','-fsyntax-only','-DLV_CONF_SKIP','-DLV_COLOR_DEPTH=16','-I'+str(root),str(path)]
            result=subprocess.run(args,capture_output=True,text=True)
            assert result.returncode==0,result.stderr
            compiled+=1
    if not compiled:pytest.skip('本机 LVGL v8/v9 参考头文件未准备')
    assert compiled==4
