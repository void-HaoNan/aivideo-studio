# -*- coding: utf-8 -*-
"""从唯一权威源 web/brand.svg 重新生成统一的液态玻璃品牌图标。

QSvgRenderer 只实现 SVG Tiny 1.2 子集：不支持 rgba() 颜色值，也不支持
feDropShadow 滤镜。直接渲染会把半透明白色光带与底部折射层画成不透明黑块，
并让播放三角带出黑色残影。因此渲染前对同一份 SVG 文本做等价改写：
rgba() 拆成 #RRGGBB + fill-opacity，移除滤镜引用；构图、配色和透明圆角不变。

用法（仓库根目录，Windows + Git Bash）：
    .venv/Scripts/python.exe packaging/make_icons.py
    .venv/Scripts/python.exe packaging/make_icons.py --output-dir tmp/icons
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from io import BytesIO
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BRAND_SVG = ROOT / "web" / "brand.svg"
ICON_DIR = ROOT / "packaging" / "icons"
ICON_NAMES = ("start.ico", "stop.ico")
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)
RENDER_SIZE = 256

# Qt 只认 #rgb/#rrggbb/rgb()；rgb() 值也统一归一化为十六进制。
_RGBA_FILL = re.compile(
    r'fill="rgba\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*([0-9.]+)\s*\)"')
_FILTER_REF = re.compile(r'\s+filter="url\(#[^"]+\)"')

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

def qt_compatible_svg(svg_text):
    """把 brand.svg 改写成 QSvgRenderer 能完整呈现的等价 SVG 文本。"""

    def _to_hex_fill(match):
        red, green, blue, alpha = match.groups()
        return 'fill="#%02x%02x%02x" fill-opacity="%s"' % (
            int(red), int(green), int(blue), alpha)

    return _FILTER_REF.sub("", _RGBA_FILL.sub(_to_hex_fill, svg_text))


def render_svg_png(svg_path, size=RENDER_SIZE):
    """离屏渲染 SVG 到 size×size 的 ARGB32 QImage，返回 PNG 字节。

    自建的应用实例在渲染结束后立即销毁，避免 QGuiApplication 残留污染
    同进程后续的 QtWidgets.QApplication 使用方（首次向导/启动窗测试）。
    """
    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication.instance()
    owned = app is None
    if owned:
        app = QGuiApplication([])

    from PySide6.QtCore import QByteArray, QBuffer, QIODevice
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    renderer = image = painter = buffer = None
    try:
        svg_text = Path(svg_path).read_text(encoding="utf-8")
        renderer = QSvgRenderer(QByteArray(qt_compatible_svg(svg_text).encode("utf-8")))
        if not renderer.isValid():
            raise ValueError("无法解析 SVG：%s" % svg_path)

        image = QImage(size, size, QImage.Format_ARGB32)
        image.fill(0)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        renderer.render(painter)
        painter.end()

        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        if not image.save(buffer, "PNG"):
            raise RuntimeError("QImage 编码 PNG 失败：%s" % svg_path)
        return bytes(buffer.data())
    finally:
        if owned:
            import shiboken6
            for obj in (painter, buffer, image, renderer):
                if obj is not None:
                    shiboken6.delete(obj)
            shiboken6.delete(app)


def build_ico(png_bytes, sizes=ICO_SIZES):
    """用 Pillow 把一张 PNG 缩放组装成多尺寸 ICO 字节。"""
    from PIL import Image

    sizes = tuple(sorted({int(item) for item in sizes}))
    if not sizes:
        raise ValueError("ICO 至少需要一个尺寸")
    if min(sizes) < 1 or max(sizes) > RENDER_SIZE:
        raise ValueError("ICO 尺寸必须在 1..%d 之间：%s" % (RENDER_SIZE, sizes))

    source = Image.open(BytesIO(png_bytes))
    source.load()
    source = source.convert("RGBA")
    frames = [source.resize((size, size), Image.LANCZOS) for size in sizes]
    output = BytesIO()
    frames[-1].save(
        output, format="ICO", sizes=[(size, size) for size in sizes],
        append_images=frames[:-1])
    return output.getvalue()


def write_icons(output_dir=ICON_DIR, svg_path=BRAND_SVG, sizes=ICO_SIZES):
    """渲染一次品牌图，把同一份 ICO 写入 start.ico 与 stop.ico。"""
    sizes = tuple(sorted({int(item) for item in sizes}))
    if not sizes or max(sizes) > RENDER_SIZE:
        raise ValueError("ICO 尺寸必须在 1..%d 之间：%s" % (RENDER_SIZE, sizes))
    png_bytes = render_svg_png(svg_path, RENDER_SIZE)
    ico_bytes = build_ico(png_bytes, sizes)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name in ICON_NAMES:
        path = output_dir / name
        path.write_bytes(ico_bytes)
        written.append(path)
    return written


def _parse_sizes(text):
    sizes = tuple(int(part) for part in text.replace("x", ",").split(",")
                  if part.strip())
    if not sizes:
        raise argparse.ArgumentTypeError("尺寸列表为空")
    return sizes


def build_parser():
    parser = argparse.ArgumentParser(
        description="从 web/brand.svg 生成统一的液态玻璃品牌图标")
    parser.add_argument("--svg", type=Path, default=BRAND_SVG,
                        help="品牌 SVG 源文件（默认 web/brand.svg）")
    parser.add_argument("--output-dir", type=Path, default=ICON_DIR,
                        help="ICO 输出目录（默认 packaging/icons）")
    parser.add_argument("--sizes", type=_parse_sizes,
                        default=ICO_SIZES,
                        help="逗号分隔的 ICO 尺寸（默认 16,24,32,48,64,128,256）")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        written = write_icons(args.output_dir, args.svg, args.sizes)
    except (OSError, ValueError, RuntimeError) as error:
        print("生成图标失败：%s" % error, file=sys.stderr)
        return 1
    for path in written:
        print("已生成 %s（%d 字节）" % (path, path.stat().st_size))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
