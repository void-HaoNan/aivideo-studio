# -*- coding: utf-8 -*-
"""Round 3 专项回归测试：左图右文灯箱、图文/导出、X/YouTube 接入、插件提审合规。"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app"), os.path.join(ROOT, "packaging")):
    if path not in sys.path:
        sys.path.insert(0, path)

import content_assets
import db
import exporter
import metadata
import pack_extension
import pipeline
import uploads


class ImageUploadAndExportRound3Test(unittest.TestCase):
    def test_uploads_accepts_local_image_files(self):
        with tempfile.TemporaryDirectory(prefix="up-img-") as tmp:
            old_dir = uploads.runtime_paths.DATA_DIR
            uploads.runtime_paths.DATA_DIR = tmp
            try:
                saved = uploads.save_upload(io.BytesIO(b"\x89PNG\r\n\x1a\nfake"), "slide.png")
                self.assertTrue(os.path.isfile(saved))
                self.assertTrue(saved.endswith("slide.png"))
            finally:
                uploads.runtime_paths.DATA_DIR = old_dir

    def test_exporter_uses_source_label_and_includes_description(self):
        video = {
            "title": "X 图文测试",
            "platform": "twitter",
            "source": "https://x.com/user/status/123",
            "description": "这是完整推文正文内容，包含要点。",
            "duration": 0,
        }
        timeline = {
            "segments": [],
            "speakers": [],
            "ocr": [{"start": None, "end": None, "text": "图表标题", "source_label": "图1"}],
            "visual": [{"start": None, "end": None, "text": "架构流程图",
                        "verbatim": "", "frame": "", "source_label": "图1"}],
        }
        md = exporter.export_markdown(video, timeline, {})
        self.assertIn("## 作品简介", md)
        self.assertIn("这是完整推文正文内容，包含要点。", md)
        self.assertIn("- [图1] 图表标题", md)
        self.assertIn("- [图1] 架构流程图", md)
        self.assertNotIn("[00:00]", md)


class XAndYouTubeRound3Test(unittest.TestCase):
    def test_ytdlp_quality_format_maps_heights(self):
        self.assertIn("height<=720", pipeline._ytdlp_quality_format("720p"))
        self.assertIn("height<=1080", pipeline._ytdlp_quality_format("1080p"))
        self.assertIn("height<=2160", pipeline._ytdlp_quality_format("4k"))
        # 显式自定义格式不被覆盖
        self.assertEqual(pipeline._ytdlp_quality_format("720p", "best"), "best")

    def test_translate_ytdlp_error_chinese_guidance(self):
        msg = pipeline._translate_ytdlp_error(
            "ERROR: Sign in to confirm you're not a bot", platform="youtube")
        self.assertIn("人机验证", msg)
        self.assertIn("Cookie", msg)
        msg_x = pipeline._translate_ytdlp_error(
            "ERROR: No video could be found in this tweet", platform="twitter")
        self.assertIn("不包含视频流", msg_x)

    def test_download_twitter_falls_back_to_official_syndication_for_photo_tweet(self):
        with tempfile.TemporaryDirectory(prefix="x-photo-") as workdir:
            fake_tweet = {
                "text": "这是一条带图 X 推文\n第二行说明",
                "user": {"name": "测试作者", "screen_name": "tester"},
                "mediaDetails": [
                    {"type": "photo",
                     "media_url_https": "https://pbs.twimg.com/media/abc123.jpg",
                     "ext_alt_text": "图表1"},
                ],
            }

            def fake_dl_img(img_url, dst_path, proxy="", timeout=30):
                os.makedirs(os.path.dirname(dst_path), exist_ok=True)
                with open(dst_path, "wb") as f:
                    f.write(b"\xff\xd8\xff\xd9")
                return dst_path

            with mock.patch.object(pipeline, "download_generic",
                                   side_effect=RuntimeError("该 X 推文不包含视频流（图文/纯文推文）")), \
                    mock.patch.object(pipeline, "_fetch_x_syndication", return_value=fake_tweet), \
                    mock.patch.object(pipeline, "_download_x_image", side_effect=fake_dl_img):
                first = pipeline.download_twitter(
                    "https://x.com/tester/status/1899999999999999999",
                    workdir, {"download": {}},
                )
            self.assertTrue(os.path.isfile(first))
            manifest = content_assets.load_manifest(workdir)
            self.assertIsNotNone(manifest)
            self.assertEqual(manifest["kind"], "image")
            self.assertIn("带图 X 推文", manifest["description"])
            self.assertEqual(len(manifest["items"]), 1)

    def test_parse_youtube_playlist_returns_collection_items(self):
        fake_json = json.dumps({
            "title": "AI 课程合集",
            "entries": [
                {"id": "dQw4w9WgXcQ", "title": "第一课", "duration": 120},
                {"id": "abcDEF12345", "title": "第二课", "duration": 240},
            ],
        })
        fake_proc = mock.Mock(returncode=0, stdout=fake_json)
        with mock.patch.object(metadata, "yt_dlp_exe", return_value="yt-dlp"), \
                mock.patch.object(metadata.subprocess, "run", return_value=fake_proc):
            res = metadata.parse_playlist(
                "https://www.youtube.com/playlist?list=PL1234567890")
        self.assertTrue(res["is_collection"])
        self.assertEqual(res["title"], "AI 课程合集")
        self.assertEqual(len(res["items"]), 2)
        self.assertEqual(res["items"][0]["url"], "https://www.youtube.com/watch?v=dQw4w9WgXcQ")


class ExtensionAndFrontendRound3Test(unittest.TestCase):
    def test_pack_extension_validates_minimal_manifest_and_builds_zip(self):
        manifest = pack_extension.validate_manifest()
        self.assertNotIn("content_scripts", manifest)
        self.assertEqual(set(manifest["host_permissions"]),
                         {"http://127.0.0.1/*", "http://localhost/*"})
        with tempfile.TemporaryDirectory(prefix="ext-zip-") as tmp:
            zip_path, _ = pack_extension.build_zip(tmp)
            self.assertTrue(os.path.isfile(zip_path))

    @unittest.skipUnless(shutil.which("node"), "需要 Node.js")
    def test_extension_cache_strips_recent_tasks_and_visual_thumb_renders(self):
        popup_js = os.path.join(ROOT, "extension", "popup.js")
        app_js = os.path.join(ROOT, "web", "app.js")
        script = r"""
const fs = require("fs");
function extractFn(src, name) {
  const marker = "function " + name + "(";
  const idx = src.indexOf(marker);
  if (idx < 0) throw new Error("missing " + marker);
  let i = src.indexOf("{", idx), depth = 0, inStr = null, escFlag = false;
  for (; i < src.length; i++) {
    const ch = src[i];
    if (inStr) {
      if (escFlag) { escFlag = false; continue; }
      if (ch === "\\") { escFlag = true; continue; }
      if (ch === inStr) inStr = null;
      continue;
    }
    if (ch === "'" || ch === '"' || ch === "`") { inStr = ch; continue; }
    if (ch === "{") depth++;
    else if (ch === "}") { depth--; if (depth === 0) return src.slice(idx, i + 1); }
  }
  throw new Error("unclosed " + name);
}
const popupSrc = fs.readFileSync(process.argv[1], "utf8");
const appSrc = fs.readFileSync(process.argv[2], "utf8");

const pickFn = eval("(" + extractFn(popupSrc, "pickCacheableSettings") + ")");
const cleaned = pickFn({
  task_preset: "asr_ocr", asr_enabled: true, ocr_enabled: true,
  vision_enabled: false, diarization_enabled: false,
  ui_theme: "light", ui_accent: "mint",
  extension_origin: "chrome-extension://abc", extension_token_set: true,
  recent_tasks: [{id: "secret1", title: "private"}],
  api_key: "sk-secret",
});

const openConfirmSrc = extractFn(appSrc, "openActionConfirm");
let delegated = false;
function accountConfirmOpen(t, m, ok) { delegated = true; return Promise.resolve(true); }
const openConfirmFn = eval("(" + openConfirmSrc + ")");
let ran = false;
openConfirmFn("标题", "消息", "确认", () => { ran = true; });

setTimeout(() => {
  process.stdout.write(JSON.stringify({
    hasRecent: "recent_tasks" in cleaned,
    hasApiKey: "api_key" in cleaned,
    preset: cleaned.task_preset,
    delegated,
    ran,
  }));
}, 10);
"""
        proc = subprocess.run(
            ["node", "-e", script, popup_js, app_js],
            capture_output=True, text=True, encoding="utf-8", timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        r = json.loads(proc.stdout)
        self.assertFalse(r["hasRecent"], "缓存不得包含 recent_tasks")
        self.assertFalse(r["hasApiKey"], "缓存不得包含 api_key")
        self.assertEqual(r["preset"], "asr_ocr")
        self.assertTrue(r["delegated"])
        self.assertTrue(r["ran"])

    @unittest.skipUnless(shutil.which("node"), "需要 Node.js")
    def test_build_task_metrics_calculates_realtime_speed_and_stage_breakdown(self):
        app_js = os.path.join(ROOT, "web", "app.js")
        script = r"""
const fs = require("fs");
const src = fs.readFileSync(process.argv[1], "utf8");
function extractFn(name) {
  const marker = "function " + name + "(";
  const idx = src.indexOf(marker);
  if (idx < 0) throw new Error("missing " + marker);
  let i = src.indexOf("{", idx), depth = 0, inStr = null, escFlag = false;
  for (; i < src.length; i++) {
    const ch = src[i];
    if (inStr) {
      if (escFlag) { escFlag = false; continue; }
      if (ch === "\\") { escFlag = true; continue; }
      if (ch === inStr) inStr = null;
      continue;
    }
    if (ch === "'" || ch === '"' || ch === "`") { inStr = ch; continue; }
    if (ch === "{") depth++;
    else if (ch === "}") { depth--; if (depth === 0) return src.slice(idx, i + 1); }
  }
  throw new Error("unclosed " + name);
}
const code = [
  src.match(/const STATUS = \{[\s\S]*?\};/)[0],
  src.match(/const ACTIVE = \[[^\n]+\];/)[0],
  src.match(/const JOB_STAGE_LABELS = \{[\s\S]*?\};/)[0],
  src.match(/const STAGE_CODE_RE = [^\n]+/)[0],
  src.match(/const _parseTs = [^\n]+/)[0],
  src.match(/const fmtElapsed = [\s\S]*?};/)[0],
  src.match(/const VISUAL_ERROR_RENAMES = \[[\s\S]*?\];/)[0],
  extractFn("stageDisplay"),
  extractFn("visualErrorText"),
  extractFn("fmtDurationSeconds"),
  extractFn("fmtSpeedRatio"),
  extractFn("buildTaskMetrics"),
  `buildTaskMetrics({
    id: "v1", status: "done", backend: "local", duration: 435,
    started_at: "2026-01-01 00:00:00", finished_at: "2026-01-01 00:00:52",
    stage_timings: {
      download: 3100, extract_audio: 1200, frames: 1500,
      asr: 20800, asr_gpu: 1, asr_batch_size: 8,
      ocr: 18200, ocr_gpu: 1, ocr_det_side: 1280,
      ocr_init_ms: 300, ocr_inference_ms: 16400,
      ocr_frames_total: 96, ocr_reused_frames: 3, ocr_watermarks_filtered: 2,
      finalize: 400
    }
  })`
].join("\n");
process.stdout.write(JSON.stringify(eval(code)));
"""
        proc = subprocess.run(
            ["node", "-e", script, app_js],
            capture_output=True, text=True, encoding="utf-8", timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        m = json.loads(proc.stdout)
        self.assertEqual(m["totalText"], "52秒")
        self.assertEqual(m["overallSpeed"], "8.4× 实时")
        by_key = {s["key"]: s for s in m["stages"]}
        self.assertEqual(by_key["asr"]["badge"], "GPU×8")
        self.assertEqual(by_key["asr"]["speed"], "21× 实时")
        self.assertEqual(by_key["ocr"]["badge"], "GPU 1280px")
        self.assertEqual(by_key["ocr"]["speed"], "5.3 帧/秒")
        self.assertIn("过滤 2 处固定水印", by_key["ocr"]["note"])
        self.assertEqual(by_key["asr"]["barPct"], 100)

    @unittest.skipUnless(shutil.which("node"), "需要 Node.js")
    def test_scheme_b_job_mode_tiles_visual_filters_and_follow_playback(self):
        with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as f:
            html = f.read()
        with open(os.path.join(ROOT, "web", "app.css"), encoding="utf-8") as f:
            css = f.read()
        app_js = os.path.join(ROOT, "web", "app.js")
        with open(app_js, encoding="utf-8") as f:
            src = f.read()

        # 1. 播放器下方无耗时栏，无悬停浮卡；画面筛选严格只有 3 种且无隐藏缩略图开关
        self.assertNotIn('id="taskMetricsBar"', html)
        self.assertNotIn('id="jobMetricsPopover"', html)
        self.assertIn('id="jobActionMenu"', html)
        self.assertIn('data-vf="ocr"', html)
        self.assertIn('data-vf="visual"', html)
        self.assertIn('data-vf="fused"', html)
        self.assertNotIn('data-vf="all"', html)
        self.assertIn('id="visualExpandAllBtn"', html)

        # 2. 160x90 缩略图、4 行折叠、融合统一 52px 左轨
        self.assertIn("grid-template-columns:160px minmax(0,1fr)", css)
        self.assertIn("width:160px;height:90px", css)
        self.assertIn("-webkit-line-clamp:4", css)
        self.assertIn(".fused-visual-row{display:grid;grid-template-columns:52px minmax(0,1fr)", css)

        # 3. 画面转写与融合跟播同步（含切 tab / 切子模式自动回到当前播放位置）
        self.assertIn('function syncPlaybackFollow(opts={}){', src)
        self.assertIn('if((tab==="asr"||tab==="ocr")&&!searchActive) syncPlaybackFollow({forceScroll:true});', src)

        # 4. 4 格处理矩阵逻辑（已完成/未处理/进行中带帧进度/失败/纯图）
        script = r"""
const fs = require("fs");
const src = fs.readFileSync(process.argv[1], "utf8");
function extractFn(name) {
  const marker = "function " + name + "(";
  const idx = src.indexOf(marker);
  if (idx < 0) throw new Error("missing " + marker);
  let i = src.indexOf("{", idx), depth = 0, inStr = null, escFlag = false;
  for (; i < src.length; i++) {
    const ch = src[i];
    if (inStr) {
      if (escFlag) { escFlag = false; continue; }
      if (ch === "\\") { escFlag = true; continue; }
      if (ch === inStr) inStr = null;
      continue;
    }
    if (ch === "'" || ch === '"' || ch === "`") { inStr = ch; continue; }
    if (ch === "{") depth++;
    else if (ch === "}") { depth--; if (depth === 0) return src.slice(idx, i + 1); }
  }
  throw new Error("unclosed " + name);
}
const code = [
  src.match(/const ACTIVE = \[[^\n]+\];/)[0],
  extractFn("fmtCompactMs"),
  extractFn("extractFrameProgress"),
  extractFn("buildJobModeTiles"),
  `({
    doneTwo: buildJobModeTiles({
      status: "done", ocr_status: "ok", vision_status: "skipped",
      stage_timings: { asr: 20800, ocr: 18200 }
    }),
    runningOcr: buildJobModeTiles({
      status: "processing", stage: "画面文字转写中 48/96 帧",
      ocr_status: "running", vision_status: "pending",
      stage_timings: { asr: 19400 }
    }),
    failedVision: buildJobModeTiles({
      status: "done", ocr_status: "ok", vision_status: "failed",
      stage_timings: { asr: 6400, ocr: 5800 }
    }),
    pureImage: buildJobModeTiles({
      status: "done", content_kind: "image", ocr_status: "ok", vision_status: "ok",
      stage_timings: { image_ocr: 3200, image_vision: 4800 }
    })
  })`
].join("\n");
process.stdout.write(JSON.stringify(eval(code)));
"""
        proc = subprocess.run(
            ["node", "-e", script, app_js],
            capture_output=True, text=True, encoding="utf-8", timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        res = json.loads(proc.stdout)
        self.assertEqual([(t["key"], t["state"], t["value"]) for t in res["doneTwo"]], [
            ("asr", "done", "20.8s"),
            ("ocr", "done", "18.2s"),
            ("vision", "off", "未处理"),
            ("diarize", "off", "未处理"),
        ])
        self.assertEqual([(t["key"], t["state"], t["value"]) for t in res["runningOcr"]], [
            ("asr", "done", "19.4s"),
            ("ocr", "running", "48/96帧"),
            ("vision", "pending", "等待中"),
            ("diarize", "off", "未处理"),
        ])
        self.assertEqual(res["failedVision"][2]["state"], "failed")
        self.assertEqual(res["pureImage"][0]["state"], "off")
        self.assertEqual(res["pureImage"][0]["value"], "未处理")
        self.assertEqual(res["pureImage"][1]["value"], "3.2s")
        self.assertEqual(res["pureImage"][2]["value"], "4.8s")


if __name__ == "__main__":
    unittest.main()
