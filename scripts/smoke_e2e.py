# -*- coding: utf-8 -*-
"""发版前真实环境冒烟与前后端零盲区审核脚本（E2E Smoke & Contract Audit）。

四道防漏审门禁：
1. Web/API 真实接口冒烟：TestClient 实测核心 GET 接口全部返回 200 且首页契约完整；
2. 前后端路由零 404 交叉审计：扫描 web/app.js 与 extension/*.js 中全部 /api/... 调用，
   与真实 FastAPI 路由表逐一比对，任何前端调用不存在后端路由立即阻断；
3. 真机超长组件/模型名防溢出 + 禁止加载函数静默 catch(e){} 审计；
4. 可选外网 B 站真实标题冒烟、真实本地音频 ASR 冒烟、以及打包产物 GPU CUDA 存在性校验。

用法：
    python scripts/smoke_e2e.py --skip-network
    python scripts/smoke_e2e.py --bvid BV1Vt2Kz3EgX --audio clip60.wav
    python scripts/smoke_e2e.py --skip-network --check-dist dist/AIVideoStudio
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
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


def _route_to_regex(route_path: str) -> re.Pattern:
    # 将 FastAPI 路径参数 {vid} / {path:path} 转成正则，兼容前端模板字符串替换后的 __PARAM__
    parts = re.split(r"(\{[^}]+\})", route_path)
    buf = ["^"]
    for part in parts:
        if part.startswith("{") and part.endswith("}"):
            if ":path" in part:
                buf.append(".+")
            else:
                buf.append("[^/]+")
        else:
            buf.append(re.escape(part))
    buf.append("$")
    return re.compile("".join(buf))


def smoke_frontend_api_routes() -> tuple[bool, str]:
    """扫描 web/app.js 与 extension/*.js 全部 /api/... 调用，对照 FastAPI 路由表做零 404 交叉审计。"""
    import app.main as main_mod

    route_patterns = []
    for r in main_mod.app.routes:
        path = getattr(r, "path", "")
        if path.startswith("/api/"):
            route_patterns.append((path, _route_to_regex(path)))

    js_files = [ROOT / "web" / "app.js"] + sorted((ROOT / "extension").glob("*.js"))
    # 匹配 "/api/..."、'/api/...'、`/api/...`（兼容 ${paused?"resume":"pause"} 等模板表达式）
    api_lit_re = re.compile(r"""[`"'](/api/(?:\$\{[^}]+\}|[a-zA-Z0-9_./:-])+)(?:\?[^`"']*)?[`"']""")
    checked = set()
    missing = []

    def _expand_templates(raw_path: str) -> list[str]:
        # 对 `${cond?"a":"b"}` 展开成实际分支路径，普通 `${id}` 归一成 PARAM
        m = re.search(r'\$\{[^}]*\?\s*["\']([^"\']+)["\']\s*:\s*["\']([^"\']+)["\']\s*\}', raw_path)
        if m:
            left = raw_path[:m.start()] + m.group(1) + raw_path[m.end():]
            right = raw_path[:m.start()] + m.group(2) + raw_path[m.end():]
            return _expand_templates(left) + _expand_templates(right)
        return [re.sub(r"\$\{[^}]+\}", "PARAM", raw_path)]

    for js_file in js_files:
        if not js_file.is_file():
            continue
        for lineno, line in enumerate(js_file.read_text(encoding="utf-8").splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("//") or stripped.startswith("*"):
                continue
            for m in api_lit_re.finditer(line):
                raw_path = m.group(1)
                if raw_path.endswith("/"):
                    continue  # 前缀拼接（如 "/api/videos/" + id）跳过
                for expanded in _expand_templates(raw_path):
                    norm = re.sub(r"/+", "/", expanded).rstrip("/")
                    if norm in checked:
                        continue
                    checked.add(norm)
                    if not any(pat.match(norm) for _, pat in route_patterns):
                        missing.append(f"{js_file.relative_to(ROOT)}:{lineno} -> {raw_path} ({norm})")

    if missing:
        return False, "发现前端调用了后端不存在的 API 路由：\n    " + "\n    ".join(missing)
    return True, f"前后端路由交叉审计通过（共扫描 {len(checked)} 条去重 /api/ 路径，0 缺失）"


def smoke_app_routes() -> tuple[bool, str]:
    import tempfile
    from fastapi.testclient import TestClient
    import app.main as main_mod
    import db as db_mod

    old_db_path = db_mod.DB_PATH
    with tempfile.TemporaryDirectory(prefix="aivideo-smoke-") as tmp:
        db_mod.DB_PATH = str(Path(tmp) / "smoke.db")
        db_mod.init()
        try:
            client = TestClient(main_mod.app, base_url="http://127.0.0.1:8000")
            r_health = client.get("/healthz")
            if r_health.status_code != 200 or r_health.json().get("service") != "video-asr":
                return False, f"/healthz 异常：{r_health.status_code} {r_health.text[:200]}"

            # 校验页面静态契约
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

            # 实测全部核心无副作用 GET 接口（防止漏路由导致页面永久「正在检查…」）
            token = main_mod._app_token_value()
            headers = {"X-App-Token": token} if token else {}
            core_gets = (
                "/api/settings",
                "/api/terms",
                "/api/models/local",
                "/api/models/diarization",
                "/api/system/environment",
                "/api/system/storage",
                "/api/system/app-update",
            )
            for ep in core_gets:
                resp = client.get(ep, headers=headers)
                if resp.status_code != 200:
                    return False, f"核心接口 {ep} 返回 HTTP {resp.status_code}：{resp.text[:160]}"
            local_json = client.get("/api/models/local", headers=headers).json()
            if "ready" not in local_json or "progress" not in local_json:
                return False, f"/api/models/local 返回字段不完整：{local_json}"
            return True, f"/healthz + {len(core_gets)} 个核心 GET 接口全 200 OK (v{main_mod.APP_VERSION})"
        finally:
            db_mod.DB_PATH = old_db_path


def smoke_env_long_names_and_silent_catch() -> tuple[bool, str]:
    """用真实超长组件/模型名校验精简逻辑，并检查关键设置加载函数无静默 catch(e){}。"""
    app_js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    for fn_name in ("loadLocalWhisperStatus", "loadEnvironment", "loadStorage", "loadAppUpdate"):
        m = re.search(rf"async function {fn_name}\([^)]*\)\{{[\s\S]*?\n\}}", app_js)
        if not m:
            return False, f"未找到关键加载函数：{fn_name}"
        if re.search(r"catch\s*\([^)]*\)\s*\{\s*\}", m.group(0)):
            return False, f"函数 {fn_name} 存在静默空 catch(e){{}}，接口失败会让页面永久卡在加载中"

    node = shutil.which("node")
    if not node:
        return True, "无静默加载吞错（跳过 Node 长名检查：未找到 node）"
    js_check = r"""
const fs = require("fs");
const src = fs.readFileSync(process.argv[1], "utf8");
function extract(name) {
  const i = src.indexOf("function " + name + "(");
  if (i < 0) throw new Error("missing " + name);
  let p = src.indexOf("{", i), d = 0;
  for (; p < src.length; p++) {
    if (src[p] === "{") d++;
    else if (src[p] === "}") { d--; if (d === 0) return src.slice(i, p + 1); }
  }
  throw new Error("unclosed " + name);
}
const fn = new Function(extract("shortFfmpegVer") + "\n" + extract("shortWhisperName") + "\nreturn {shortFfmpegVer, shortWhisperName};")();
const ff = fn.shortFfmpegVer("9.0.2-full_build-www.gyan.dev");
const w1 = fn.shortWhisperName("models--mobiuslabsgmbh--faster-whisper-large-v3-turbo");
const w2 = fn.shortWhisperName("models--dropbox-dash--faster-whisper-large-v3-turbo");
if (ff !== "v9.0.2") throw new Error("ffmpeg short failed: " + ff);
if (w1 !== "large-v3-turbo" || w2 !== "large-v3-turbo") throw new Error("whisper short failed: " + w1 + "," + w2);
console.log(JSON.stringify({ff, w1, w2}));
"""
    proc = subprocess.run([node, "-e", js_check, str(ROOT / "web" / "app.js")],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        return False, f"超长名称精简校验失败：{proc.stderr or proc.stdout}"
    return True, "无静默加载吞错，超长 ffmpeg/Whisper 名称精简校验通过（v9.0.2 / large-v3-turbo）"


def smoke_dist_gpu_runtime(dist_dir: str) -> tuple[bool, str]:
    root = Path(dist_dir)
    internal = root / "_internal"
    if not internal.is_dir():
        return False, f"dist/_internal 不存在：{internal}"
    cuda_dlls = list(internal.rglob("cublas64_12*.dll")) + list(internal.rglob("cudnn*.dll"))
    if not cuda_dlls:
        return False, f"GPU 打包产物缺少 CUDA 12 / cuDNN DLL（{internal}），请确认 AIVIDEO_CPU_ONLY=0"
    total_mb = sum(p.stat().st_size for p in root.rglob("*") if p.is_file()) / (1024 * 1024)
    return True, f"GPU 运行库完整（检出 {len(cuda_dlls)} 个 CUDA/cuDNN DLL，dist 总计 {total_mb:.0f} MB）"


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
    parser = argparse.ArgumentParser(description="发版前真实环境冒烟与零盲区审核")
    parser.add_argument("--skip-network", action="store_true", help="跳过外网 B 站接口冒烟")
    parser.add_argument("--bvid", default="BV1Vt2Kz3EgX", help="用于冒烟测试的 B 站 BV 号")
    parser.add_argument("--audio", help="可选：真实 WAV 样本路径，用于实测本地 ASR")
    parser.add_argument("--check-dist", help="可选：校验指定 dist 目录是否包含 GPU CUDA 运行库")
    args = parser.parse_args(argv)

    checks: list[tuple[str, tuple[bool, str]]] = [
        ("前后端路由零404审计", smoke_frontend_api_routes()),
        ("核心接口与页面冒烟", smoke_app_routes()),
        ("长名精简与静默吞错审计", smoke_env_long_names_and_silent_catch()),
    ]
    if args.check_dist:
        checks.append(("GPU 运行库打包审计", smoke_dist_gpu_runtime(args.check_dist)))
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
