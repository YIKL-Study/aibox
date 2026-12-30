"""从透明 PNG 母版生成多尺寸 Windows ICO，不对旧 ICO 再次抠图。

安装构建依赖：python -m pip install Pillow
用法：python tools/make_icon.py [--source path.png] [--output path.ico]
"""
import argparse
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=ROOT / 'aibox/ui/app.png')
    parser.add_argument('--output', type=Path, default=ROOT / 'aibox/ui/app.ico')
    args = parser.parse_args()
    with Image.open(args.source) as source:
        image = source.convert('RGBA')
    if image.width != image.height or image.width < 256:
        parser.error('母版必须为至少 256 × 256 的正方形 PNG')
    if image.getchannel('A').getbbox() is None:
        parser.error('母版为空白透明图')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    image.save(args.output, format='ICO', sizes=[(size, size) for size in SIZES])
    with Image.open(args.output) as icon:
        actual = icon.ico.sizes()
        if actual != {(size, size) for size in SIZES}:
            raise RuntimeError('ICO 尺寸校验失败')
    print('生成图标：%s（%s）' % (args.output, ', '.join(str(size) for size in SIZES)))


if __name__ == '__main__':
    main()
