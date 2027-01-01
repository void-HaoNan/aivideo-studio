# -*- coding: utf-8 -*-
"""Round 2 UX/性能/提示审计专项回归测试。

覆盖：
1. CUDA PTX 磁盘缓存配置（解决 RTX 5060 / sm_120 冷启动 77s JIT 问题）
2. env_check OCR 有效设备与分辨率联动（1280px GPU / 960px CPU）
3. 说话人分离模型 SHA-256 损坏校验（corrupted=True / ready=False）
4. 视觉模型优先级（qwen3.8-omni-flash 首选）
5. Pipeline 非致命告警累积、动态进度追踪、多图计时累加
6. 前端辅助逻辑回归（visionModelSupported glm-4v、pickVisionModel、esc(0)、
   jobLiveStatus 去重与 done 告警、stageDisplay、elapsedChip 暂停停止计时、
   runWithTrustConfirm 真实点击二次确认）
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import asr_backends
import db
import env_check
import events
import main
import model_manager
import ocr_frames
import pipeline
import vision_understanding


class CudaPtxCacheConfigTest(unittest.TestCase):
    def test_configure_cuda_ptx_cache_sets_defaults_and_creates_dir(self):
        with tempfile.TemporaryDirectory(prefix="ptx-cache-test-") as tmp:
            cache_dir = os.path.join(tmp, "cuda_ptx")
            saved_env = {k: os.environ.get(k) for k in
                         ("CUDA_CACHE_DISABLE", "CUDA_CACHE_MAXSIZE", "CUDA_CACHE_PATH")}
            try:
                for k in saved_env:
                    os.environ.pop(k, None)
                with mock.patch.object(asr_backends, "_cuda_ptx_cache_dir",
                                       return_value=cache_dir):
                    result = asr_backends._configure_cuda_ptx_cache()
                self.assertEqual(result, cache_dir)
                self.assertTrue(os.path.isdir(cache_dir))
                self.assertEqual(os.environ.get("CUDA_CACHE_DISABLE"), "0")
                self.assertEqual(os.environ.get("CUDA_CACHE_MAXSIZE"), "2147483648")
                self.assertEqual(os.environ.get("CUDA_CACHE_PATH"), cache_dir)
            finally:
                for k, v in saved_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_configure_cuda_ptx_cache_respects_existing_env(self):
        with tempfile.TemporaryDirectory(prefix="ptx-cache-custom-") as tmp:
            custom_dir = os.path.join(tmp, "user_ptx")
            saved_env = {k: os.environ.get(k) for k in
                         ("CUDA_CACHE_DISABLE", "CUDA_CACHE_MAXSIZE", "CUDA_CACHE_PATH")}
            try:
                os.environ["CUDA_CACHE_PATH"] = custom_dir
                os.environ["CUDA_CACHE_MAXSIZE"] = "4294967296"
                os.environ.pop("CUDA_CACHE_DISABLE", None)
                result = asr_backends._configure_cuda_ptx_cache()
                self.assertEqual(result, custom_dir)
                self.assertTrue(os.path.isdir(custom_dir))
                self.assertEqual(os.environ.get("CUDA_CACHE_MAXSIZE"), "4294967296")
                self.assertEqual(os.environ.get("CUDA_CACHE_DISABLE"), "0")
            finally:
                for k, v in saved_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v


class EnvCheckAndModelIntegrityTest(unittest.TestCase):
    def test_gpu_report_links_ocr_device_and_side_len_to_asr_device(self):
        with mock.patch.object(env_check, "_ocr_gpu_available", return_value=True):
            auto_rep = env_check._gpu_report("auto", True, 1, "RTX 5060", "")
            self.assertEqual(auto_rep["ocr_effective_device"], "cuda")
            self.assertEqual(auto_rep["ocr_det_limit_side_len"], 1280)

            cpu_rep = env_check._gpu_report("cpu", True, 1, "RTX 5060", "")
            self.assertEqual(cpu_rep["ocr_effective_device"], "cpu")
            self.assertEqual(cpu_rep["ocr_det_limit_side_len"], 960)

    def test_diarization_models_payload_flags_corrupted_sha256(self):
        with tempfile.TemporaryDirectory(prefix="dia-sha-") as tmp:
            dia_dir = os.path.join(tmp, model_manager.DIARIZATION_SUBDIR)
            os.makedirs(dia_dir, exist_ok=True)
            for spec in model_manager.DIARIZATION_CATALOG.values():
                p = os.path.join(dia_dir, spec["filename"])
                with open(p, "wb") as f:
                    f.write(b"corrupted-not-real-onnx")
            with mock.patch.object(main, "_models_root", return_value=tmp):
                payload = main._diarization_models_payload()
            self.assertTrue(payload["corrupted"])
            self.assertFalse(payload["ready"])
            self.assertTrue(all(m["corrupted"] and not m["installed"]
                                for m in payload["models"]))

    def test_vision_model_priority_prefers_qwen38_omni_flash(self):
        self.assertGreater(len(vision_understanding.VISION_MODEL_PRIORITY), 0)
        self.assertEqual(vision_understanding.VISION_MODEL_PRIORITY[0],
                         "qwen3.8-omni-flash")

    def test_ocr_default_scene_threshold_is_015(self):
        import inspect
        sig = inspect.signature(ocr_frames.sample_frames)
        self.assertEqual(sig.parameters["scene_threshold"].default, 0.15)


class PipelineProgressAndWarningsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="pipe-r2-")
        self.addCleanup(self.tmp.cleanup)
        self.old_db = db.DB_PATH
        db.DB_PATH = os.path.join(self.tmp.name, "app.db")
        self.addCleanup(self._restore)
        db.init()
        self.vid = db.create_video("test.mp4", "local")
        events.clear(self.vid)

    def _restore(self):
        db.DB_PATH = self.old_db

    def test_append_warning_merges_and_deduplicates(self):
        pipeline._append_warning(self.vid, "告警一")
        pipeline._append_warning(self.vid, "告警二")
        pipeline._append_warning(self.vid, "告警一")
        row = db.get(self.vid)
        self.assertEqual(row["error"], "告警一；告警二")

    def test_progress_tracker_advances_without_asr_and_emits_progress_events(self):
        tracker = pipeline._ProgressTracker(
            self.vid, {"prep": 8, "asr": 0, "ocr": 26, "vision": 24},
            base=30, span=60)
        p1 = tracker.set("prep", 1.0, stage="抽取视频帧中")
        p2 = tracker.set("ocr", 0.5, stage="画面文字转写中 5/10 帧")
        p3 = tracker.set("ocr", 1.0)
        p4 = tracker.set("vision", 1.0)
        self.assertGreater(p1, 30)
        self.assertGreater(p2, p1)
        self.assertGreater(p3, p2)
        self.assertEqual(p4, 90)
        emitted = events.recent(self.vid)
        self.assertTrue(all(e.get("type") == "progress" for e in emitted))

    def test_run_image_assets_accumulates_timings_across_images(self):
        img1 = os.path.join(self.tmp.name, "a.png")
        img2 = os.path.join(self.tmp.name, "b.png")
        for p in (img1, img2):
            with open(p, "wb") as f:
                f.write(b"\x89PNG\r\n\x1a\n")
        images = [
            {"kind": "image", "path": img1, "ref": "img-1", "label": "图1",
             "order": 1, "motion": "still", "has_audio": False},
            {"kind": "image", "path": img2, "ref": "img-2", "label": "图2",
             "order": 2, "motion": "still", "has_audio": False},
        ]
        timings = {}
        ticks = iter([10.0, 10.12, 20.0, 20.18])

        def fake_ocr(*args, **kwargs):
            return {"status": "ok", "blocks": [{"text": "hello", "start": 0, "end": 0}]}

        with mock.patch.object(pipeline.ocr_frames, "run_ocr", side_effect=fake_ocr), \
                mock.patch.object(pipeline.time, "monotonic", side_effect=lambda: next(ticks)):
            ocr_res, _ = pipeline._run_image_assets(
                self.vid, images, True, False, self.tmp.name,
                {}, {}, lambda: False, pipeline._CpuGate(), timings)
        self.assertEqual(ocr_res["status"], "ok")
        self.assertEqual(timings["image_ocr"], 300)


class FrontendHelpersRound2Test(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "需要 Node.js 运行前端辅助回归")
    def test_round2_frontend_helpers(self):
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

const escLine = src.match(/const esc = [^\n]+/)[0];
const elapsedLine = src.match(/const elapsedChip = [\s\S]*?^};/m)[0];
const statusLine = src.match(/const STATUS = \{[\s\S]*?\};/)[0];
const activeLine = src.match(/const ACTIVE = \[[^\n]+\];/)[0];
const stageLabelsLine = src.match(/const JOB_STAGE_LABELS = \{[\s\S]*?\};/)[0];
const stageReLine = src.match(/const STAGE_CODE_RE = [^\n]+/)[0];
const parseTsLine = src.match(/const _parseTs = [^\n]+/)[0];
const fmtElapsedLine = src.match(/const fmtElapsed = [\s\S]*?};/)[0];

let confirmCalls = 0;
let directCalls = 0;
let current = null, modelDownloadNote = "";
function openActionConfirm(t, m, ok, fn) { confirmCalls++; }

const code = [
  escLine, statusLine, activeLine, stageLabelsLine, stageReLine,
  parseTsLine, fmtElapsedLine, elapsedLine,
  extractFn("stageDisplay"),
  extractFn("fmtDurationSeconds"),
  extractFn("jobStageTimings"),
  extractFn("jobModuleStatusParts"),
  extractFn("jobLiveStatus"),
  extractFn("normalizeModelIds"),
  extractFn("visionModelSupported"),
  extractFn("pickVisionModel"),
  extractFn("runWithTrustConfirm"),
  `({
    escZero: esc(0),
    escNull: esc(null),
    glm4v: visionModelSupported("glm-4v"),
    glm45v: visionModelSupported("glm-4.5v"),
    qwen38: visionModelSupported("qwen3.8-omni-flash"),
    deepseekChat: visionModelSupported("deepseek-chat"),
    picked: pickVisionModel(["qwen-vl-max", "qwen3.8-omni-flash", "qwen-vl-plus"]),
    stageLocal: stageDisplay("重新处理中 · local"),
    stageDoubao: stageDisplay("重新处理中 · doubao"),
    pausedDedup: jobLiveStatus({id:"a", status:"paused", stage:"已暂停"}),
    confirmDedup: jobLiveStatus({id:"a", status:"awaiting_confirm", stage:"时长 2.5 小时，等待确认"}),
    doneWarn: jobLiveStatus({id:"a", status:"done", ocr_status:"partial", error:"云端字幕转写失败，已自动回退本地字幕转写", stage_timings:{asr:5000}}),
    elapsedPaused: elapsedChip({status:"paused", started_at:"2026-01-01 00:00:00"}),
    elapsedConfirm: elapsedChip({status:"awaiting_confirm", started_at:"2026-01-01 00:00:00"}),
    trustCheck: (() => {
      runWithTrustConfirm({isTrusted:true}, "t", "m", "ok", () => { directCalls++; });
      runWithTrustConfirm(undefined, "t", "m", "ok", () => { directCalls++; });
      return {confirmCalls, directCalls};
    })()
  })`
].join("\n");

const out = eval(code);
process.stdout.write(JSON.stringify(out));
"""
        proc = subprocess.run(
            ["node", "-e", script, app_js],
            capture_output=True, text=True, encoding="utf-8", timeout=15,
        )
        self.assertEqual(proc.returncode, 0, f"node failed: {proc.stderr}")
        r = json.loads(proc.stdout)
        self.assertEqual(r["escZero"], "0")
        self.assertEqual(r["escNull"], "")
        self.assertTrue(r["glm4v"], "glm-4v 应被识别为支持的视觉模型")
        self.assertTrue(r["glm45v"])
        self.assertTrue(r["qwen38"])
        self.assertFalse(r["deepseekChat"])
        self.assertEqual(r["picked"], "qwen3.8-omni-flash")
        self.assertEqual(r["stageLocal"], "重新处理中 · 本地字幕转写")
        self.assertEqual(r["stageDoubao"], "重新处理中 · 云端字幕转写")
        self.assertEqual(r["pausedDedup"], "已暂停")
        self.assertEqual(r["confirmDedup"], "时长 2.5 小时，等待确认")
        self.assertIn("⚠ 画面文字部分完成", r["doneWarn"])
        self.assertIn("云端字幕转写失败", r["doneWarn"])
        self.assertEqual(r["elapsedPaused"], "")
        self.assertEqual(r["elapsedConfirm"], "")
        self.assertEqual(r["trustCheck"], {"confirmCalls": 1, "directCalls": 1})


if __name__ == "__main__":
    unittest.main()
