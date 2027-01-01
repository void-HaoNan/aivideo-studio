# -*- coding: utf-8 -*-
"""打包 Chrome Web Store / Microsoft Edge Add-ons 商店上架扩展包与合规视觉素材。

用法（仓库根目录）::

    python packaging/pack_extension.py

产物输出到 ``dist/extension/``：
- ``aivideo-extension-v<version>.zip``：干净的商店上传包（仅含运行时文件，不含文档与测试）
- ``store-assets/edge-logo-300x300.png``：Edge Add-ons 商店 300×300 徽标（无透明通道）
- ``store-assets/chrome-icon-128x128.png``：Chrome Web Store 128×128 规范留白图标（96×96 + 16px 边距）
- ``store-assets/chrome-promo-440x280.png``：Chrome 440×280 小宣传图（24-bit RGB 无透明通道）
- ``store-assets/screenshot-*.png``：1280×800 24-bit RGB（无透明通道）商店截图
"""
import argparse
import json
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXT_DIR = os.path.join(ROOT, "extension")
SHOTS_DIR = os.path.join(ROOT, "docs", "screenshots")
DEFAULT_OUT = os.path.join(ROOT, "dist", "extension")

RUNTIME_FILES = (
    "manifest.json",
    "popup.html",
    "popup.css",
    "popup.js",
    "presets.js",
    "sites.js",
    "service-worker.js",
    "icons/brand-16.png",
    "icons/brand-32.png",
    "icons/brand-48.png",
    "icons/brand-128.png",
)


def validate_manifest(ext_dir=EXT_DIR):
    manifest_path = os.path.join(ext_dir, "manifest.json")
    with open(manifest_path, encoding="utf-8") as f:
        manifest = json.load(f)
    if manifest.get("manifest_version") != 3:
        raise ValueError("manifest_version 必须为 3")
    version = str(manifest.get("version") or "").strip()
    if not version:
        raise ValueError("manifest.json 缺少 version")
    for rel in RUNTIME_FILES:
        full = os.path.join(ext_dir, rel.replace("/", os.sep))
        if not os.path.isfile(full):
            raise FileNotFoundError(f"缺少扩展运行时文件：{rel}")
    forbidden = {"tabs", "history", "cookies", "webRequest", "downloads", "<all_urls>"}
    perms = set(manifest.get("permissions") or []) | set(manifest.get("host_permissions") or [])
    overlap = perms & forbidden
    if overlap:
        raise ValueError(f"检测到超出最小权限集的高危权限：{sorted(overlap)}")
    return manifest


def build_zip(out_dir=DEFAULT_OUT, ext_dir=EXT_DIR):
    manifest = validate_manifest(ext_dir)
    os.makedirs(out_dir, exist_ok=True)
    zip_path = os.path.join(out_dir, f"aivideo-extension-v{manifest['version']}.zip")
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in RUNTIME_FILES:
            full = os.path.join(ext_dir, rel.replace("/", os.sep))
            zf.write(full, arcname=rel)
    return zip_path, manifest


def _fit_rgb(image, target_size, bg=(244, 247, 252)):
    from PIL import Image
    tw, th = target_size
    canvas = Image.new("RGB", (tw, th), bg)
    src = image.convert("RGBA")
    ratio = min((tw - 32) / max(src.width, 1), (th - 32) / max(src.height, 1))
    nw = max(1, int(round(src.width * ratio)))
    nh = max(1, int(round(src.height * ratio)))
    resized = src.resize((nw, nh), Image.Resampling.LANCZOS)
    x = (tw - nw) // 2
    y = (th - nh) // 2
    canvas.paste(resized, (x, y), resized)
    return canvas


def build_store_assets(out_dir=DEFAULT_OUT, ext_dir=EXT_DIR, shots_dir=SHOTS_DIR):
    from PIL import Image
    assets_dir = os.path.join(out_dir, "store-assets")
    os.makedirs(assets_dir, exist_ok=True)
    written = []

    icon_src = os.path.join(ext_dir, "icons", "brand-128.png")
    with Image.open(icon_src) as im:
        # 1) Chrome Web Store 128x128 规范图标（96x96 图案 + 16px 透明留白）
        padded = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
        art = im.convert("RGBA").resize((96, 96), Image.Resampling.LANCZOS)
        padded.paste(art, (16, 16), art)
        p_chrome = os.path.join(assets_dir, "chrome-icon-128x128.png")
        padded.save(p_chrome, "PNG")
        written.append(p_chrome)

        # 2) Edge Add-ons 300x300 商店徽标（24-bit RGB）
        edge_logo = _fit_rgb(im, (300, 300), bg=(244, 247, 252))
        p_edge = os.path.join(assets_dir, "edge-logo-300x300.png")
        edge_logo.save(p_edge, "PNG")
        written.append(p_edge)

        # 3) Chrome 440x280 小宣传图（24-bit RGB 无透明通道）
        promo = _fit_rgb(im, (440, 280), bg=(236, 244, 255))
        p_promo = os.path.join(assets_dir, "chrome-promo-440x280.png")
        promo.save(p_promo, "PNG")
        written.append(p_promo)

    # 4) 1280x800 24-bit RGB 商店截图（优先取横屏主界面与字幕图）
    candidates = [
        ("01-main-ui.png", "screenshot-01-workspace-1280x800.png"),
        ("08-player-subtitles.png", "screenshot-02-subtitles-1280x800.png"),
        ("09-entity-overview.png", "screenshot-03-entities-1280x800.png"),
    ]
    for src_name, dst_name in candidates:
        src_path = os.path.join(shots_dir, src_name)
        if not os.path.isfile(src_path):
            continue
        with Image.open(src_path) as shot:
            rgb = _fit_rgb(shot, (1280, 800), bg=(242, 246, 252))
            dst_path = os.path.join(assets_dir, dst_name)
            rgb.save(dst_path, "PNG")
            written.append(dst_path)

    return written


def main(argv=None):
    parser = argparse.ArgumentParser(description="打包浏览器扩展商店上传包与合规素材")
    parser.add_argument("--out", default=DEFAULT_OUT, help="输出目录（默认 dist/extension）")
    parser.add_argument("--no-assets", action="store_true", help="只打 zip，不生成图片素材")
    args = parser.parse_args(argv)
    zip_path, manifest = build_zip(args.out)
    print(f"[OK] 扩展上传包：{zip_path} (v{manifest['version']})")
    if not args.no_assets:
        assets = build_store_assets(args.out)
        for p in assets:
            print(f"[OK] 商店素材：{p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
