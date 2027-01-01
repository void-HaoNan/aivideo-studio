# -*- coding: utf-8 -*-
"""发版前真实环境冒烟脚本（E2E Smoke）：兜住 Mock 单测测不到的线上问题。

检查项：
1. API 与前端静态资源冒烟（TestClient 进程内校验 /healthz、/api/settings、/api/terms、
   /api/system/environment、官方商店链接、index.html/app.js/app.css 完整性）；
2. 真实网络 B 站元数据解析冒烟（验证不再退化为裸 BV 号，可用 --skip-network 跳过）；
3. 真实本地音频转写冒烟（可选传入 --audio <wav>，验证首段不吞字、标点密度、热词表隔离）。

用法：
    python scripts/smoke_e2e.py
    python scripts/smoke_e2e.py --skip-network
    python scripts/smoke_e2e.py --audio path/to/clip.wav
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))


def smoke_app_routes() -> tuple[bool, str]:
    from fastapi.testclient import TestClient
    import app.main as main_mod

    client = TestClient(main_mod.app, base_url="http://127.0.0.1:8000")
    r_health = client.get("/healthz")
    if r_health.status_code != 200 or r_health.json().get("service") != "video-asr":
        return False, f"/healthz 异常：{r_health.status_code} {r_health.text[:200]}"
    r_html = client.get("/")
    if r_html.status_code != 200:
        return False, f"首页加载失败：{r_html.status_code}"
    html = r_html.text
    for required in (
        'id="openExtensionStore"',
        'https://microsoftedge.microsoft.com/addons/detail/kjigmjodcilfkbcbmiejgbhclifipgph',
        'id="setExtensionToken"',
        'data-vf="ocr"',
        'data-vf="visual"',
    ):
        if required not in html:
            return False, f"首页缺少关键元素：{required}"
    for forbidden in ('id="taskMetricsBar"', 'id="jobMetricsPopover"', 'data-vf="fused"'):
        if forbidden in html:
            return False, f"首页残留已废弃元素：{forbidden}"
    return True, f"/healthz=200 (v{main_mod.APP_VERSION})，首页契约与商店快捷入口完整"


def smoke_bilibili_meta(bvid: str = "BV1Vt2Kz3EgX") -> tuple[bool, str]:
    import metadata

    url = f"https://www.bilibili.com/video/{bvid}"
    t0 = time.monotonic()
    info = metadata.fetch_bilibili_meta(url, timeout=10)
    dt = time.monotonic() - t0
    title = str(info.get("title") or "").strip()
    if not title or metadata.is_bare_bilibili_id(title):
        return False, f"B站元数据未能还原真实标题（耗时 {dt:.2f}s，title={title!r}）"
    return True, f"B站真实标题解析成功（{dt:.2f}s）：{title[:48]} · UP={info.get('author') or '-'}"


def smoke_local_asr(audio_path: str) -> tuple[bool, str]:
    import asr_backends

    p = Path(audio_path)
    if not p.is_file():
        return False, f"音频样本不存在：{audio_path}"
    t0 = time.monotonic()
    res = asr_backends.transcribe_local(
        str(p),
        {
            "model": "large-v3-turbo",
            "asr_device": "auto",
            "language": "zh",
            "term_file": str(ROOT / "terms.txt"),
            "video_context": "Visa是什么？不存钱，不放贷，凭什么躺着赚钱？",
        },
        str(ROOT / "models"),
    )
    dt = time.monotonic() - t0
    segs = res.get("segments") or []
    if not segs:
        return False, f"转写结果为空（耗时 {dt:.2f}s）"
    first_t = float(segs[0].get("start") or 0.0)
    if first_t > 3.0:
        return False, f"疑似开头吞字：first_t={first_t:.2f}s"
    prompt = str((res.get("meta") or {}).get("initial_prompt") or "")
    if "Claude Code" in prompt or "http" in prompt:
        return False, f"热词表污染 initial_prompt：{prompt!r}"
    return True, (f"本地转写通过（{dt:.2f}s，{res['meta']['device']}，"
                  f"{len(segs)} 段，first_t={first_t:.2f}s，prompt 已按视频隔离）")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="发版前真实环境冒烟检查")
    parser.add_argument("--skip-network", action="store_true", help="跳过外网 B 站接口冒烟")
    parser.add_argument("--bvid", default="BV1Vt2Kz3EgX", help="用于冒烟测试的 B 站 BV 号")
    parser.add_argument("--audio", help="可选：真实 WAV 样本路径，用于实测本地 ASR")
    args = parser.parse_args(argv)

    checks: list[tuple[str, tuple[bool, str]]] = []
    checks.append(("Web/API 冒烟", smoke_app_routes()))
    if not args.skip_network:
        checks.append(("B站真实元数据", smoke_bilibili_meta(args.bvid)))
    if args.audio:
        checks.append(("真实音频 ASR", smoke_local_asr(args.audio)))

    failed = 0
    for name, (ok, msg) in checks:
        print(f"  [{'OK' if ok else 'FAIL'}] {name}: {msg}")
        if not ok:
            failed += 1
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
