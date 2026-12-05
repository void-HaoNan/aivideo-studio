# -*- coding: utf-8 -*-
"""品牌图标生成脚本的离线回归：SVG 渲染、多尺寸 ICO、透明度与幂等性。

不启动真实服务、不调用打包工具、不覆盖 packaging/icons 下的真实图标。
"""
import importlib.util
import os
import shutil
import sys
import tempfile
import unittest
from io import BytesIO

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "packaging", "make_icons.py")
BRAND_SVG = os.path.join(ROOT, "web", "brand.svg")


def _load_make_icons():
    spec = importlib.util.spec_from_file_location("aivideo_make_icons", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["aivideo_make_icons"] = module
    spec.loader.exec_module(module)
    return module


def _channel_distance(left, right):
    return max(abs(a - b) for a, b in zip(left, right))


class MakeIconsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = _load_make_icons()
        cls.tmp = tempfile.mkdtemp(prefix="aivideo_icons_")
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)
        cls.png = cls.module.render_svg_png(BRAND_SVG, 256)
        cls.ico = cls.module.build_ico(cls.png)

    def test_svg_renders_valid_transparent_png(self):
        self.assertTrue(self.png.startswith(b"\x89PNG\r\n\x1a\n"))
        with Image.open(BytesIO(self.png)) as image:
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.mode, "RGBA")
            self.assertEqual(image.size, (256, 256))
            self.assertEqual(image.getextrema()[3], (0, 255))

    def test_qt_compatibility_rewrite_keeps_glass_layers_opaque_free(self):
        with open(BRAND_SVG, encoding="utf-8") as file:
            source = self.module.qt_compatible_svg(file.read())
        self.assertNotIn("rgba(", source)
        self.assertIn('fill-opacity=".08"', source)
        self.assertNotIn('filter="url(#glyph-shadow)"', source)
        with Image.open(BytesIO(self.png)) as image:
            raw = image.convert("RGBA").tobytes()
        dark = sum(1 for index in range(0, len(raw), 4)
                   if raw[index + 3] > 200
                   and max(raw[index:index + 3]) < 20)
        self.assertEqual(dark, 0, "不支持的颜色/滤镜不能退化成黑色块")

    def test_ico_contains_all_seven_sizes(self):
        self.assertEqual(self.ico[:4], b"\x00\x00\x01\x00")
        with Image.open(BytesIO(self.ico)) as icon:
            self.assertEqual(icon.format, "ICO")
            self.assertEqual(sorted(icon.ico.sizes()), [
                (size, size) for size in (16, 24, 32, 48, 64, 128, 256)])
        count = int.from_bytes(self.ico[4:6], "little")
        self.assertEqual(count, 7)

    def test_ico_center_is_brand_blue_and_corners_are_transparent(self):
        brand_blue = (0x25, 0x63, 0xEB)
        with Image.open(BytesIO(self.ico)) as icon:
            image = icon.convert("RGBA")
        center = image.getpixel((128, 128))
        self.assertEqual(center[3], 255)
        self.assertLessEqual(_channel_distance(center[:3], brand_blue), 24,
                             "中心像素应接近品牌蓝 #2563eb：%s" % (center,))
        self.assertGreater(center[2], center[0])
        self.assertGreater(center[2], center[1])
        for corner in ((0, 0), (255, 0), (0, 255), (255, 255)):
            self.assertEqual(image.getpixel(corner)[3], 0, corner)

    def test_generation_is_idempotent(self):
        self.assertEqual(self.module.render_svg_png(BRAND_SVG, 256), self.png)
        self.assertEqual(self.module.build_ico(self.png), self.ico)

    def test_write_icons_emits_identical_start_and_stop_in_temp_dir(self):
        first = os.path.join(self.tmp, "first")
        second = os.path.join(self.tmp, "second")
        written = self.module.write_icons(first, BRAND_SVG)
        self.assertEqual([os.path.basename(path) for path in written],
                         ["start.ico", "stop.ico"])
        self.module.write_icons(second, BRAND_SVG)
        for name in ("start.ico", "stop.ico"):
            with open(os.path.join(first, name), "rb") as file:
                payload = file.read()
            with open(os.path.join(second, name), "rb") as file:
                self.assertEqual(file.read(), payload, name)
            with Image.open(os.path.join(first, name)) as icon:
                self.assertEqual(sorted(icon.ico.sizes()), [
                    (size, size)
                    for size in (16, 24, 32, 48, 64, 128, 256)])
        with open(os.path.join(first, "start.ico"), "rb") as start, \
                open(os.path.join(first, "stop.ico"), "rb") as stop:
            self.assertEqual(start.read(), stop.read(),
                             "启动与停止图标必须使用同一玻璃图像")


if __name__ == "__main__":
    unittest.main()
