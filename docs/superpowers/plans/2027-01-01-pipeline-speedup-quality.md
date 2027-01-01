# AIVideoStudio 全链路「质速双优」转写与画面解析实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将 AIVideoStudio 的端到端转写与画面解析速度提升 3–5×（本地 GPU）/ 2.5–3.5×（云端），同时通过高清 GPU OCR、2×2 局部去重、空间阅读序排版、跨帧边缘水印过滤及云端视觉场景聚类与 OCR 上下文融合，显著提升画面解析完整度与可读性。

**Architecture:** 围绕「单任务内各环节最优并发」改造 5 个核心模块：预处理去 `loudnorm` 并支持硬件解码抽帧与冷却封顶；本地 Whisper 在 CUDA 下启用 `BatchedInferencePipeline`；本地 RapidOCR 在 CUDA 环境切换 `onnxruntime-gpu` 并常驻缓存（GPU 保留 1280px 高清、CPU 降 960px），叠加 2×2 局部去重、`dt_boxes` 空间排版与固定边缘水印过滤；`pipeline.py` 将单锁 `_CpuGate` 升级为 `cpu_gate`/`gpu_gate` 双资源门控并让 `diarize_cli.py` 开启多线程；云端视觉支持自适应 OCR 协同、连续场景聚类去冗余、OCR 参考文本注入与 4 路受控并发；豆包云端 ASR 增加 WAV→MP3 压缩、自适应轮询与流式静音切段受控并发。

**Tech Stack:** Python 3.12, `faster-whisper==1.2.1` (`BatchedInferencePipeline`), `ctranslate2==4.9.1`, `onnxruntime-gpu` (CUDA 12.9 + cuDNN 9.28) / `onnxruntime` (CPU fallback), `rapidocr-onnxruntime==1.4.4`, `sherpa-onnx==2.0.3`, `numpy`, `Pillow`, `ffmpeg`/`ffprobe`, `unittest`.

**Spec:** `docs/superpowers/specs/2027-01-01-pipeline-speedup-design.md`

## Global Constraints

- Hardware baseline: Windows, Python 3.12.10, 24 logical CPU cores, RTX 5060 Laptop 8 GB VRAM (CUDA 12.9 + cuDNN 9.28); must gracefully fall back on CPU-only environments (`AIVIDEO_CPU_ONLY=1` default bundle).
- Never exceed 8 GB VRAM: never load multiple Whisper instances; serialize GPU ASR and GPU OCR on `gpu_gate`.
- Keep `config.example.json` strictly aligned with code constants (`tests/test_config_example_defaults.py` must pass).
- No destructive DB schema changes (`ocr_blocks` / `visual_blocks` columns unchanged) and no new Web UI settings controls.
- Keep all HTTP requests on `http_redirect.open_same_origin`, preserve cooperative pause/cancel (`_Paused`, `_Canceled`, `ASRCancelled`), and keep standard 16k WAV PyAV-bypassed (`decode_audio_pcm16_float32`).
- Test runner: `.\.venv\Scripts\python.exe -m unittest <test_module> -v`.

## Review Focus

1. **Corrupted/unreadable frame during 2×2 grid dHash or Vision scene clustering** → must never raise; treat as unique frame so it is preserved instead of silently dropped (pinned in Tasks 4 and 6).
2. **Short video (< 10 frames) or single-image task with repeated edge text** → watermark filter must not activate (`< 10` frames guard), preventing false deletion of real slide titles/headers (pinned in Task 4).
3. **Local CUDA ASR fails mid-transcription and falls back to CPU while CPU OCR or diarization runs** → must release `gpu_gate` and acquire `cpu_gate` cleanly without deadlock and without overlapping CPU-heavy modules (pinned in Task 5).
4. **Vision batch hits HTTP 429 under concurrency while another batch fails with 401 or user pauses** → 401/pause must immediately abort pending batches and interrupt 429 backoff sleep within ≤ 0.2s (pinned in Task 6).
5. **Doubao long audio (> 3 min) with `enable_speaker_info=True` or missing `ffmpeg` where raw WAV chunk exceeds 20 MB** → speaker-enabled must stay single-shot (never split speaker IDs); oversized uncompressible payload must raise `ASRConfigUnrecoverable` before any `_post` and never silently fall back to local (pinned in Task 7).

## File Structure

| File | Responsibility |
| --- | --- |
| `config.example.json` | 同步新增/调整的技术默认值（`asr.audio_loudnorm`, `asr.local.batched/batch_size`, `asr.doubao.chunk_enabled/concurrency`, `ocr.device/hwaccel/use_cls/scene_threshold/min_scene_interval/det_limit_side_len_gpu/det_limit_side_len_cpu/filter_watermarks`, `vision.max_frames/max_batches/concurrency/wait_for_ocr/scene_cluster`, `diarization.num_threads`） |
| `ocr_frames.py` | 硬件解码抽帧与冷却封顶、GPU/CPU 设备探测与回退、常驻引擎缓存、2×2 分块 dHash、`dt_boxes` 空间阅读序排版、跨帧固定边缘水印过滤 |
| `asr_backends.py` | CUDA `BatchedInferencePipeline` 批处理与降级、豆包 WAV→MP3 压缩、双重直传上限、自适应轮询、流式静音切段受控并发 |
| `app/pipeline.py` | `extract_audio` 默认去 `loudnorm`、`_ResourceGates`（`cpu_gate` + `gpu_gate`）双门控与动态降级切锁、`_ocr_runtime_config` 按 `db.has_setting` 覆盖、自适应 `vision.wait_for_ocr` |
| `app/diarize_cli.py` | `sherpa-onnx` 分割与声纹提取多线程配置（向后兼容 5 参数 CLI） |
| `app/vision_understanding.py` | `DEFAULT_MAX_FRAMES=32` / `DEFAULT_MAX_BATCHES=8` / `DEFAULT_CONCURRENCY=4`、连续场景双判据聚类、OCR 上下文注入与升级 Prompt、`ThreadPoolExecutor` 并发与 429 退避 |
| `app/env_check.py` | `gpu` 体检字典补充只读 `ocr_gpu_available` 字段 |
| `app/exporter.py` | `_ocr_lines` 保留多行 OCR 排版缩进（单行输出字节级不变） |
| `web/app.css` | `.visual-row .txt` 增加 `white-space: pre-line` 保留多行 OCR 排版 |
| `requirements.clean.txt` | `[CUDA 12]` 区块注明 `onnxruntime-gpu` 替换说明 |

---

### Task 1: Preprocessing Speedups & Config Defaults Alignment

**Files:**
- Modify: `config.example.json`
- Modify: `app/pipeline.py` (`extract_audio`, `_ocr_runtime_config`, `sample_frames` call args)
- Modify: `ocr_frames.py` (`_hwaccel_args`, `sample_frames`)
- Test: `tests/test_config_example_defaults.py`, `tests/test_ocr_frames.py`, `tests/test_ocr_improvements.py`, `tests/test_stage_timings.py`

**Interfaces:**
- Consumes: none
- Produces:
  - `pipeline.extract_audio(video, workdir, checkpoint=None, loudnorm=False) -> str`
  - `ocr_frames.sample_frames(video, out_dir, fps=0.2, max_frames=400, max_width=1280, should_stop=None, probe_timeout=60, ffmpeg_timeout=3600, scene_detect=False, scene_threshold=0.3, min_scene_interval=1.0, hwaccel="none", conf=None) -> tuple[list, float, float]`
  - `config.example.json` keys aligned with Tasks 2–7 defaults.

- [ ] **Step 1: Write failing tests for fast `extract_audio`, scene cooldown/cap, and hwaccel fallback**

In `tests/test_ocr_improvements.py`, add tests to `SceneDetectTest`:
- `test_scene_filter_includes_min_scene_interval_cooldown`: calls `sample_frames(..., scene_detect=True, scene_threshold=0.15, min_scene_interval=1.0)` and asserts `"select='gt(scene,0.15)*gte(t-prev_selected_t,1.000000)"` (or equivalent formatted cooldown keeping `"select='gt(scene,0.15)"` prefix) in `-vf`.
- `test_scene_frames_capped_to_max_frames_preserving_endpoints`: simulates 10 extracted `f_*.jpg` files with `max_frames=4`, asserts returned `len(frames) == 4`, first & last timestamps preserved, and dropped files removed.
- `test_hwaccel_failure_falls_back_to_software_decode`: mocks `Popen` failing on first call (with `-hwaccel`) and succeeding on second call (without `-hwaccel`), asserts 2nd call omits `-hwaccel` and returns frames cleanly; also verifies `_Cancelled` does NOT trigger retry.

In `tests/test_stage_timings.py` (or `tests/test_parallel_pipeline.py`), add `test_extract_audio_omits_loudnorm_by_default_and_honors_flag`: mocks `pipeline.run`, asserts default `extract_audio` passes `"-af", "highpass=f=80"` (no `loudnorm`), and `loudnorm=True` passes `"highpass=f=80,loudnorm=I=-16:TP=-1.5:LRA=11"`.

- [ ] **Step 2: Run targeted tests to verify they fail**

Run: `.\.venv\Scripts\python.exe -m unittest tests/test_ocr_improvements.py tests/test_stage_timings.py -v`
Expected: FAIL on newly added tests (missing `min_scene_interval`/`hwaccel` kwargs and `loudnorm` still present).

- [ ] **Step 3: Implement `extract_audio` fast filter, `sample_frames` hwaccel + cooldown + cap, and sync `config.example.json`**

1. In `app/pipeline.py`:
   - Update `extract_audio(video, workdir, checkpoint=None, loudnorm=False)`: use `highpass=f=80` when `loudnorm` is False, else `highpass=f=80,loudnorm=I=-16:TP=-1.5:LRA=11`. Pass `loudnorm=bool(asr_cfg.get("audio_loudnorm", False))` from `process()`.
   - Update `_ocr_runtime_config(cfg)`: check `db.has_setting(setting_key)` before overriding `ocr_cfg[config_key] = bool(db.get_setting(setting_key, False))` so explicit DB `False` overrides config `True`.
   - Pass `scene_threshold=ocr_cfg.get("scene_threshold", 0.15)`, `min_scene_interval=ocr_cfg.get("min_scene_interval", 1.0)`, `hwaccel=ocr_cfg.get("hwaccel", "auto")` to `ocr_frames.sample_frames` in `process()`.
2. In `ocr_frames.py`:
   - Add `_probe_hwaccel_mode(requested)` caching first working hwaccel (`d3d11va` then `cuda` on Windows when `"auto"`, or explicit mode; `"none"` returns `""`). Note: when `sample_frames` is called directly without `hwaccel` argument (default `"none"`), no extra probe runs so existing `Popen`-mocked tests keep exact single-call behavior!
   - When `scene_detect=True`, build `vf` as `select='gt(scene,{thr:g})*gte(t-prev_selected_t,{min_gap:.6f})+isnan(prev_selected_t)+gte(t-prev_selected_t,{interval:.6f})',{scale},showinfo` (note: keeping `select='gt(scene,{thr:g})` at the start preserves `test_scene_filter_combines_scene_and_interval`).
   - If `-hwaccel` invocation returns non-zero (and not `_Cancelled`), mark that hwaccel unusable in cache and retry once without `-hwaccel`.
   - After `sample_frames` collects `files` + `stamps`, if `scene_detect` and `len(files) > max_frames`: uniformly select `max_frames` indices keeping `0` and `len(files)-1`, delete dropped jpg files, and return selected `(index, pts_time, path)` tuples.
3. In `config.example.json`: add the spec's pinned keys (keep `vision.max_frames`/`max_batches` synced in Task 6 alongside `vision_understanding.py` constants so `test_config_example_defaults.py` stays green at every commit!):
   - `asr.audio_loudnorm: false`, `asr.local.batched: true`, `asr.local.batch_size: 8`, `asr.doubao.chunk_enabled: true`, `asr.doubao.concurrency: 3`
   - `ocr.device: "auto"`, `ocr.hwaccel: "auto"`, `ocr.use_cls: false`, `ocr.scene_threshold: 0.15`, `ocr.min_scene_interval: 1.0`, `ocr.det_limit_side_len_gpu: 1280`, `ocr.det_limit_side_len_cpu: 960`, `ocr.filter_watermarks: true`
   - `diarization.num_threads: 0` (0 = auto `min(8, max(2, cpu_count // 2))`)

- [ ] **Step 4: Run tests to verify they pass**

Run: `.\.venv\Scripts\python.exe -m unittest tests/test_config_example_defaults.py tests/test_ocr_frames.py tests/test_ocr_improvements.py tests/test_stage_timings.py -v`
Expected: PASS (all tests OK).

- [ ] **Step 5: Commit**

```bash
git add config.example.json app/pipeline.py ocr_frames.py tests/test_ocr_improvements.py tests/test_stage_timings.py
git commit -m "perf: remove default loudnorm, add hwaccel decode and bounded scene detection"
```

---

### Task 2: Local ASR GPU Batching (`BatchedInferencePipeline`)

**Files:**
- Modify: `asr_backends.py` (`_BATCHED_CACHE`, `_load_batched_model`, `transcribe_local`)
- Test: `tests/test_asr_improvements.py`, `tests/test_asr_dispatch.py`

**Interfaces:**
- Consumes: `config.example.json` `asr.local.batched` (default `True` on CUDA), `asr.local.batch_size` (default `8`, range `1–32`)
- Produces: `asr_backends.transcribe_local(...)` returning `meta["batched"]: bool`, `meta["batch_size"]: int | None`

- [ ] **Step 1: Write failing tests in `tests/test_asr_improvements.py`**

Add tests in `LocalTranscribeTest`:
- `test_cuda_uses_batched_pipeline_by_default_and_filters_unsupported_kwargs`: fakes `faster_whisper.WhisperModel` and `faster_whisper.BatchedInferencePipeline`, mocks `_cuda_available=True`, verifies `BatchedInferencePipeline.transcribe` receives `batch_size=8`, `beam_size=5`, `word_timestamps=True`, `vad_parameters=...`, does NOT receive `vad_filter` or `condition_on_previous_text`, and returns `result["meta"]["batched"] is True`, `result["meta"]["batch_size"] == 8`.
- `test_cpu_stays_non_batched_even_when_batched_enabled`: with `asr_device="cpu"`, asserts `WhisperModel.transcribe` is called and `BatchedInferencePipeline` is not constructed, `meta["batched"] is False`.
- `test_batched_runtime_error_falls_back_to_standard_cuda_then_cpu`: mocks `BatchedInferencePipeline.transcribe` raising `RuntimeError("cuDNN")`, verifies it tries standard `WhisperModel.transcribe` on CUDA first before falling back to CPU, and never swallows `ASRCancelled` or `_SegmentCallbackError`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.\.venv\Scripts\python.exe -m unittest tests/test_asr_improvements.py -v`
Expected: FAIL (new tests fail because `BatchedInferencePipeline` is not invoked yet).

- [ ] **Step 3: Implement `BatchedInferencePipeline` caching, dispatch, and fallback in `asr_backends.py`**

- Add `_BATCHED_CACHE = {}` guarded by `_MODEL_LOCK`; cache key `(model_source, device, compute, models_dir)` returning `BatchedInferencePipeline(model=model)`.
- Enable batched mode only when `device == "cuda"` and `bool(conf.get("batched", True))` and `getattr(faster_whisper_mod, "BatchedInferencePipeline", None) is not None`.
- Parse `batch_size = max(1, min(32, int(conf.get("batch_size", 8))))` (safe fallback to `8` on invalid/bool values).
- Build `batched_kwargs` from `kwargs` removing `vad_filter` and `condition_on_previous_text` and setting `batch_size=batch_size`.
- Wrap call: if batched fails with non-(`ASRCancelled`, `_SegmentCallbackError`), retry standard `model.transcribe(model_input, **kwargs)` on CUDA (resetting `used_batched = False`); if that also fails, proceed into existing CUDA→CPU fallback (respecting `strict and requested_device == "cuda"`).
- Add `meta["batched"] = used_batched` and `meta["batch_size"] = batch_size if used_batched else None`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.\.venv\Scripts\python.exe -m unittest tests/test_asr_improvements.py tests/test_asr_dispatch.py tests/test_asr_device.py tests/test_asr_transcribe_fallback.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add asr_backends.py tests/test_asr_improvements.py
git commit -m "perf(asr): enable faster-whisper BatchedInferencePipeline on CUDA with safe fallback"
```

---

### Task 3: Local OCR GPU Acceleration (`onnxruntime-gpu`), Engine Caching & Env Diagnostic

**Files:**
- Modify: `ocr_frames.py` (`probe_ocr_device`, `_engine_params`, `_ENGINE_CACHE`, `create_engine`, `run_ocr`)
- Modify: `app/env_check.py` (`_check_gpu`, `_gpu_report`)
- Modify: `requirements.clean.txt` (`[CUDA 12]` section)
- Test: `tests/test_ocr_frames.py`, `tests/test_asr_device.py`

**Interfaces:**
- Consumes: `asr_backends._setup_cuda_dlls()`, `asr_backends.probe_cuda()`, `db.get_setting("asr_device", "auto")`
- Produces:
  - `ocr_frames.probe_ocr_device(conf=None) -> dict` returning `{"device": "cuda"|"cpu", "available": bool, "reason": str}`
  - `ocr_frames.run_ocr(...)` returning `"device": "cuda"|"cpu"` and optional `"device_fallback_reason": str|None`
  - `env_check.check_environment()["gpu"]["ocr_gpu_available"]: bool`

- [ ] **Step 1: Install `onnxruntime-gpu` in `.venv` (replacing CPU `onnxruntime`) and verify `CUDAExecutionProvider` loads on RTX 5060**

Run (outside sandbox if network needed for pip):
```powershell
.\.venv\Scripts\python.exe -m pip uninstall -y onnxruntime
.\.venv\Scripts\python.exe -m pip install onnxruntime-gpu
```
Verify:
```powershell
.\.venv\Scripts\python.exe -c "import sys; sys.path.insert(0, 'd:/AI-video'); import asr_backends; asr_backends._setup_cuda_dlls(); import onnxruntime as ort; print(ort.__version__, ort.get_available_providers())"
```
Expected: `'CUDAExecutionProvider'` present in `get_available_providers()`, and test single-frame `RapidOCR(det_use_cuda=True, rec_use_cuda=True, use_cls=False)` succeeds on `work/ddda3584ab31/frames/f_00001.jpg`. Record exact working version in `requirements.clean.txt` `[CUDA 12]` comment block.

- [ ] **Step 2: Write failing offline tests for `probe_ocr_device`, GPU/CPU params, caching, fallback, and `ocr_gpu_available`**

In `tests/test_ocr_frames.py`, add tests:
- `test_probe_ocr_device_respects_asr_device_cpu_when_ocr_auto`: mocks `db.get_setting("asr_device", ...)` returning `"cpu"` and `CUDAExecutionProvider` available; asserts `probe_ocr_device({"device": "auto"})["device"] == "cpu"`, while `probe_ocr_device({"device": "cuda"})["device"] == "cuda"`.
- `test_gpu_ocr_uses_1280_max_single_cached_engine_and_disables_cls`: mocks `probe_ocr_device` -> `"cuda"` and fake `RapidOCR`, calls `run_ocr` twice; asserts `det_use_cuda=True`, `rec_use_cuda=True`, `use_cls=False`, `det_limit_type="max"`, `det_limit_side_len=1280`, `workers=1`, and engine reused on second call (`engines_initialized == 0` on 2nd call when cached, or cached factory hit once).
- `test_cpu_ocr_uses_960_max_and_gpu_init_failure_falls_back_to_cpu`: mocks GPU `RapidOCR` init raising `RuntimeError("CUDA error")`, asserts automatic fallback to CPU `RapidOCR` with `det_limit_side_len=960`, `result["status"] == "ok"`, `result["device"] == "cpu"`, and `result["device_fallback_reason"]` populated.

In `tests/test_asr_device.py` (or `tests/test_ocr_frames.py`), add `test_env_check_gpu_includes_ocr_gpu_available_bool`: verifies `env_check.check_environment()["gpu"]["ocr_gpu_available"]` is a `bool`.

- [ ] **Step 3: Run tests to verify they fail**

Run: `.\.venv\Scripts\python.exe -m unittest tests/test_ocr_frames.py -v`
Expected: FAIL (`probe_ocr_device` not defined).

- [ ] **Step 4: Implement GPU/CPU OCR detection, parameters, caching, fallback, and `env_check` field**

1. In `ocr_frames.py`:
   - Add `_setup_cuda_dlls()` delegation (call `asr_backends._setup_cuda_dlls()` safely if available) before importing `onnxruntime` / `rapidocr_onnxruntime`.
   - Implement `probe_ocr_device(conf=None)`:
     - Read `requested = str((conf or {}).get("device") or "auto").strip().lower()`.
     - If `requested == "cpu"`: return `{"device": "cpu", "available": False, "reason": ""}`.
     - If `requested == "auto"` and `db.get_setting("asr_device", None) == "cpu"`: return `{"device": "cpu", "available": False, "reason": "全局设备已设为 cpu"}`.
     - Check `"CUDAExecutionProvider" in onnxruntime.get_available_providers()` and `asr_backends.probe_cuda()["available"]`; return `"cuda"` if both true, else `"cpu"` with reason.
   - Implement `_engine_params(conf, device)`:
     - Common: `use_cls = bool(conf.get("use_cls", False))`, `det_limit_type = "max"`, `det_limit_side_len = int(conf.get("det_limit_side_len_gpu", 1280))` for `"cuda"` else `int(conf.get("det_limit_side_len_cpu", 960))`.
     - If `device == "cuda"`: add `det_use_cuda=True`, `rec_use_cuda=True`, and `cls_use_cuda=True` (if `use_cls`).
     - If `device == "cpu"`: include `_thread_params(conf)` (`intra_op_num_threads` / `inter_op_num_threads`).
   - Add `_GPU_ENGINE_CACHE = {}` and `_GPU_ENGINE_LOCK = threading.Lock()` (cache key from `id(RapidOCR)` + sorted params tuple so mocked `RapidOCR` classes in tests never collide with real cache!). Note: when GPU engine fails during init or first call, evict cache key and retry seamlessly on CPU (`workers = _worker_count(conf)`), setting `result["device"] = "cpu"` and `result["device_fallback_reason"]`.
   - In GPU mode, force `workers = 1` and guard engine calls with `_GPU_ENGINE_LOCK`.
   - Set `result["device"] = effective_device` and `result["device_fallback_reason"] = fallback_reason`.
2. In `app/env_check.py`: add `"ocr_gpu_available": bool(_ocr_gpu_available())` to `_gpu_report(...)` return dict.
3. In `requirements.clean.txt`: document `onnxruntime-gpu==<verified_version>` in the `[CUDA 12]` section.

- [ ] **Step 5: Run tests to verify they pass**

Run: `.\.venv\Scripts\python.exe -m unittest tests/test_ocr_frames.py tests/test_ocr_improvements.py tests/test_asr_device.py -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add ocr_frames.py app/env_check.py requirements.clean.txt tests/test_ocr_frames.py
git commit -m "perf(ocr): add GPU RapidOCR with CUDA/CPU auto-detection, caching, and fallback"
```

---

### Task 4: Local OCR Quality Enhancements (2×2 Grid dHash, `dt_boxes` Layout, Watermark Filter, Multi-line Export & UI)

**Files:**
- Modify: `ocr_frames.py` (`frame_grid_dhash`, `grid_dhash_close`, `_layout_lines`, `_filter_watermarks`, `run_ocr`)
- Modify: `app/exporter.py` (`_ocr_lines`)
- Modify: `web/app.css` (`.visual-row .txt`)
- Test: `tests/test_ocr_improvements.py`, `tests/test_exporter.py`

**Interfaces:**
- Consumes: `ocr_frames.run_ocr` frame list & RapidOCR `[box, text, score]` items
- Produces:
  - `ocr_frames.frame_grid_dhash(path, grid=(2, 2), hash_size=8) -> tuple[int, ...] | None`
  - `ocr_frames.grid_dhash_close(a, b, threshold=4) -> bool`
  - `ocr_frames.run_ocr(...)` returning spatially ordered multi-line `block["text"]`, optional `result["filtered_watermarks"]: list[str]`

- [ ] **Step 1: Write failing tests (including Review Focus items #1 & #2)**

In `tests/test_ocr_improvements.py`:
- `test_grid_dhash_detects_local_quadrant_change_on_static_background`: creates two 128×128 images identical in 3 quadrants but with distinct high-contrast text/pattern in bottom-right quadrant; asserts `grid_dhash_close(h1, h2, threshold=4) is False`.
- `test_grid_dhash_unreadable_frame_never_crashes_and_not_reused` *(Review Focus #1)*: unreadable `.jpg` returns `None`, `grid_dhash_close(None, valid)` is `False`, and `run_ocr` keeps the frame instead of crashing or dropping it.
- `test_layout_sorting_groups_same_row_and_orders_top_to_bottom`: feeds mock RapidOCR items with `dt_boxes` out of reading order (row 2 before row 1, right column before left column); asserts `block["text"]` orders row 1 left→right then `\n` then row 2, and separates wide column gaps with `" | "`; also tests mock items with `box=None` fall back to `" | "`.
- `test_watermark_filter_removes_stable_edge_watermark_with_ocr_jitter`: constructs 12 frames where top-right corner (`x > 0.85, y < 0.15`) has `"Bilibili@卡普迪姆"` / `"Bilibili@卡普通姆"` / `"Bilibili@卡普道"` in 11/12 frames while center content varies; asserts watermark is stripped from `blocks`, listed in `result["filtered_watermarks"]`, and center content is preserved.
- `test_watermark_filter_skipped_under_10_frames` *(Review Focus #2)*: constructs 6 frames all sharing a top header; asserts header is NOT stripped (`filtered_watermarks == []`).

In `tests/test_exporter.py`:
- `test_markdown_preserves_multiline_ocr_and_keeps_single_line_unchanged`: asserts single-line OCR exports as `- [00:05] 单行内容` and multi-line `"标题\n左列 | 右列"` exports as `- [00:05] 标题\n  左列 | 右列`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.\.venv\Scripts\python.exe -m unittest tests/test_ocr_improvements.py tests/test_exporter.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement 2×2 grid dHash, `dt_boxes` layout sorting, watermark filtering, and multi-line export/CSS**

1. In `ocr_frames.py`:
   - `frame_grid_dhash(path, grid=(2, 2), hash_size=8)`: crop image into `rows × cols` tiles with Pillow and compute 64-bit dHash per tile; return tuple of ints or `None` on decode failure. `grid_dhash_close(a, b, threshold)`: returns `True` iff both non-None, same length, and `all(hamming_distance(x, y) <= threshold for x, y in zip(a, b))`. Use `frame_grid_dhash` + `grid_dhash_close` when `dedup_phash=True` (keep `frame_dhash` & `hamming_distance` untouched for backwards compatibility).
   - `_layout_lines(items, img_size=None)`: if items lack valid 4-point numeric `box`, fall back to `" | ".join(...)`. Otherwise compute `(x0, y0, x1, y1, cx, cy, h)` per box; sort by `cy`, group into logical rows where `abs(cy - row_cy) <= 0.5 * min(h, row_h)`, sort each row by `x0`; join adjacent spans on same row with `" | "` if horizontal gap `> 2.5 * avg_char_width` else `" "`; join logical rows with `"\n"`. Attach normalized `bbox = [x0/w, y0/h, x1/w, y1/h]` on each line dict when image size is known.
   - `_filter_watermarks(per_frame, conf)`: enabled when `conf.get("filter_watermarks", True)` and `len(per_frame) >= 10`. Collect lines whose normalized bbox center is in edge margins (`cx <= 0.15 or cx >= 0.85 or cy <= 0.15 or cy >= 0.85`). Cluster edge lines whose normalized text similarity `>= 0.75` and center drift `< 0.08` in both axes. Any cluster appearing in `>= 60%` of `per_frame` is marked watermark; remove matching edge lines before rebuilding each frame's `text` and running adjacent-block merge; store representative watermark texts in `result["filtered_watermarks"]`.
2. In `app/exporter.py`: update `_ocr_lines` to split raw text on `\n`, clean each non-empty line via `_single_line`, emit `- [MM:SS] first_line` and `  subsequent_line` for remaining lines.
3. In `web/app.css`: add `.visual-row .txt{white-space:pre-line}`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.\.venv\Scripts\python.exe -m unittest tests/test_ocr_improvements.py tests/test_ocr_frames.py tests/test_exporter.py tests/test_web_contracts.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add ocr_frames.py app/exporter.py web/app.css tests/test_ocr_improvements.py tests/test_exporter.py
git commit -m "feat(ocr): add 2x2 grid dHash, dt_boxes reading-order layout, watermark filter, and multiline display"
```

---

### Task 5: Resource-Aware Dual-Gate Scheduling (`cpu_gate` / `gpu_gate`) & Multi-Threaded Diarization

**Files:**
- Modify: `app/pipeline.py` (`_ResourceGates`, `_resolve_local_asr_device`, `process` gate acquisition & CUDA→CPU dynamic gate switch)
- Modify: `asr_backends.py` (`transcribe_local` optional `on_device_fallback` hook for releasing `gpu_gate` & acquiring `cpu_gate`)
- Modify: `app/diarize_cli.py` (`num_threads` on segmentation & embedding configs, optional 6th CLI arg)
- Test: `tests/test_parallel_pipeline.py`, `tests/test_diarize_cli.py`

**Interfaces:**
- Consumes: `asr_backends.probe_cuda()`, `ocr_frames.probe_ocr_device(ocr_cfg)`
- Produces:
  - `pipeline._ResourceGates` with `cpu` and `gpu` `_CpuGate` instances
  - `asr_backends.transcribe(..., on_device_fallback=None)` / `transcribe_local(..., on_device_fallback=None)`
  - `diarize_cli.main([script, wav, seg, emb, thr, out, num_threads?])`

- [ ] **Step 1: Write failing tests (including Review Focus item #3)**

In `tests/test_parallel_pipeline.py`:
- `test_gpu_asr_overlaps_cpu_ocr_and_diarization`: mocks `probe_cuda` available (`asr_device="cuda"`), `probe_ocr_device` returning `"cpu"`; uses `ActivityTracker` + `threading.Event` barriers to verify `"asr"` overlaps with `"ocr"` AND `"asr"` overlaps with `"diarize"`, while `"ocr"` and `"diarize"` do NOT overlap each other.
- `test_gpu_asr_and_gpu_ocr_serialize_on_gpu_gate`: mocks both ASR and OCR resolving to `"cuda"`; verifies `"asr"` and `"ocr"` do NOT overlap (protecting 8 GB VRAM), while `"diarize"` overlaps with `"asr"`/`"ocr"`.
- `test_gpu_asr_dynamic_cpu_fallback_switches_from_gpu_to_cpu_gate` *(Review Focus #3)*: mocks local ASR starting on CUDA (holding `gpu_gate`), invoking `on_device_fallback("cpu")` while CPU OCR is running on `cpu_gate`; verifies `gpu_gate` is released, fallback waits for `cpu_gate` without deadlock, and CPU ASR fallback never overlaps CPU OCR.

In `tests/test_diarize_cli.py`:
- `test_diarize_cli_sets_num_threads_default_and_explicit`: verifies `OfflineSpeakerSegmentationModelConfig` and `SpeakerEmbeddingExtractorConfig` receive `num_threads >= 2` by default (5-arg call) and exact `num_threads=4` when passed as optional 6th CLI arg.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.\.venv\Scripts\python.exe -m unittest tests/test_parallel_pipeline.py tests/test_diarize_cli.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `_ResourceGates`, dynamic fallback gate switch, and `diarize_cli` threading**

1. In `app/diarize_cli.py`: accept 5 or 6 args (`len(argv) in (6, 7)`). Default `threads = min(8, max(2, (os.cpu_count() or 4) // 2))` unless 6th arg is positive int; pass `num_threads=threads` to both `OfflineSpeakerSegmentationModelConfig` and `SpeakerEmbeddingExtractorConfig`. In `app/pipeline.py:Diarizer`, accept optional `num_threads=0` and pass it when > 0.
2. In `asr_backends.py`: add optional `on_device_fallback=None` parameter to `transcribe` and `transcribe_local`. Right before reloading/running on CPU after a CUDA load or transcribe error, invoke `on_device_fallback()` if provided (allow `ASRCancelled` to propagate cleanly).
3. In `app/pipeline.py`:
   - Add `_ResourceGates` owning `cpu = _CpuGate()` and `gpu = _CpuGate()` (keep `_CpuGate` class intact for compatibility).
   - Add `_resolve_local_asr_device(asr_cfg)`: returns `"cuda"` only when `asr_device` (from DB or `asr_cfg["local"]`) is not `"cpu"` and `asr_backends.probe_cuda()["available"]` is True; else `"cpu"`. Note: in `test_cpu_heavy_modules_never_run_at_the_same_time`, ensure CPU-mode behavior is preserved (if `asr_backends.transcribe` is mocked on a CUDA machine without specifying `asr_device="cpu"`, update that test or mock `_resolve_local_asr_device` to `"cpu"` so CPU-gate serialization remains explicitly tested alongside the new GPU-overlap tests!).
   - In `run_asr`: acquire `gates.gpu` if `local_asr_dev == "cuda"` else `gates.cpu`; pass `on_device_fallback` callback that releases `gates.gpu` and acquires `gates.cpu` (raising `ASRCancelled` if `module_should_stop()`), and track `held_gate` in a mutable cell so `finally:` always releases whichever gate is currently held!
   - In `run_ocr`: check `ocr_dev = ocr_frames.probe_ocr_device(ocr_cfg)["device"]`, acquire `gates.gpu` if `ocr_dev == "cuda"` else `gates.cpu`.
   - In `run_diarization`: always acquire `gates.cpu`.
   - In `local_context` (for cloud→local fallback): acquire `gates.gpu` or `gates.cpu` according to `_resolve_local_asr_device(asr_cfg)`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.\.venv\Scripts\python.exe -m unittest tests/test_parallel_pipeline.py tests/test_diarize_cli.py tests/test_process_cancellation.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add app/pipeline.py asr_backends.py app/diarize_cli.py tests/test_parallel_pipeline.py tests/test_diarize_cli.py
git commit -m "perf(pipeline): separate GPU/CPU resource gates and enable multi-threaded diarization"
```

---

### Task 6: Cloud Vision Scene Clustering, OCR Context Fusion, Upgraded Prompt & Bounded Concurrency

**Files:**
- Modify: `app/vision_understanding.py` (`DEFAULT_MAX_FRAMES=32`, `DEFAULT_MAX_BATCHES=8`, `DEFAULT_CONCURRENCY=4`, `PROMPT`, `_cluster_frames`, `_budget_frames`, `_post`, `run_vision`)
- Modify: `app/pipeline.py` (`run_vision` adaptive `wait_for_ocr="auto"`)
- Modify: `config.example.json` (`vision.max_frames: 32`, `vision.max_batches: 8`, `vision.concurrency: 4`, `vision.wait_for_ocr: "auto"`, `vision.scene_cluster: true`)
- Test: `tests/test_vision_understanding.py`, `tests/test_vision_improvements.py`, `tests/test_vision_budget.py`, `tests/test_pipeline_desktop.py`, `tests/test_config_example_defaults.py`

**Interfaces:**
- Consumes: `ocr_frames.frame_grid_dhash`, `ocr_frames.grid_dhash_close`, `ocr_frames.probe_ocr_device`
- Produces:
  - `vision_understanding.DEFAULT_MAX_FRAMES = 32`, `DEFAULT_MAX_BATCHES = 8`, `DEFAULT_CONCURRENCY = 4`
  - `vision_understanding.run_vision(sampled, conf, should_stop=None, ocr_blocks=None, on_status=None, video_id=None)` supporting `concurrency`, `scene_cluster`, OCR context injection, and cluster-span timestamps

- [ ] **Step 1: Write failing tests (including Review Focus items #1 & #4)**

In `tests/test_vision_improvements.py`:
- `test_scene_clustering_merges_consecutive_similar_frames_preserving_cluster_span`: creates 6 real JPEG frames (`A1, A2, A3` near-identical at `0s, 5s, 10s`; `B1, B2` different image at `15s, 20s`; `A4` return-to-A at `25s`) with `ocr_blocks` richest on `A2`; asserts `run_vision` sends 3 representative frames (`A2, B1/B2, A4`) — preserving `A → B → A` — and emitted blocks have `start=0.0, end=15.0` (cluster start → next cluster start, no `0–5s` gap!).
- `test_scene_clustering_handles_unreadable_frame_without_dropping` *(Review Focus #1)*: includes a corrupt `.jpg` among real frames; asserts no exception and frame is kept as its own cluster.
- `test_ocr_context_injected_into_vision_payload`: mocks `http_redirect.open_same_origin`, runs `run_vision` with `ocr_blocks`, asserts outgoing JSON payload contains `"OCR参考文字："` for frames that have OCR text (truncated ≤ 400 chars).
- `test_concurrent_batches_abort_on_401_and_interrupt_429_backoff` *(Review Focus #4)*: configures `concurrency=4`, batch 1 returns HTTP 429 (with `Retry-After: 30`), batch 2 raises `VisionHTTPError(401, ...)` (and a sibling test triggers `should_stop=True`); asserts `run_vision` finishes in `< 1.0s`, cancels remaining batches, and returns `"skipped"` (on 401) or `"cancelled"` (on stop).

In `tests/test_pipeline_desktop.py`:
- Update `test_vision_receives_completed_ocr_blocks` to test both explicit `wait_for_ocr=True` and `"auto"` when `ocr_dev == "cuda"`.
- Add `test_vision_auto_does_not_block_on_slow_cpu_ocr`: mocks `probe_ocr_device` -> `"cpu"`, makes fake OCR wait on an event set by fake Vision; asserts Vision starts immediately without deadlocking on CPU OCR.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.\.venv\Scripts\python.exe -m unittest tests/test_vision_improvements.py tests/test_pipeline_desktop.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement Vision clustering, OCR context prompt fusion, concurrency + backoff, and `pipeline.py` adaptive coordination**

1. In `app/vision_understanding.py`:
   - Set `DEFAULT_MAX_FRAMES = 32`, `DEFAULT_MAX_BATCHES = 8`, `DEFAULT_CONCURRENCY = 4`, `MAX_CONCURRENCY = 6`.
   - Upgrade `PROMPT` to instruct the model to focus on visual structure/relationships (diagrams, flowcharts, tables, UI operations, state changes, OCR typo corrections) and avoid repeating already-accurate OCR text in `verbatim` (keeping `{"observations":[{"frame","text","verbatim"}]}` schema intact).
   - Implement `_cluster_frames(frames, ocr_blocks=None, phash_threshold=4, pixel_threshold=0.03)`:
     - Skip clustering (return 1-to-1 clusters) if `ocr_blocks` is a numeric score list or frames cannot be decoded by Pillow (preserves `test_vision_budget.py` & `test_vision_improvements.py` fake/solid-color tests!).
     - Consecutive run-length grouping: merge frame `i` into current cluster iff `grid_dhash_close(gh_prev, gh_cur, phash_threshold)` AND `_pixel_change(thumb_prev, thumb_cur) < pixel_threshold`.
     - For each cluster, pick representative frame with longest OCR text (or middle frame when no OCR), record `cluster_start = cluster[0][1]`. Always retain first and last cluster when budgeting down to `limit`.
   - Update `_budget_frames(frames, limit, ocr_blocks=None, pixel_weight=False)`: preserve existing uniform fallback when `ocr_blocks is None and not pixel_weight`; when `pixel_weight=True` and `ocr_blocks` is empty, score frames by thumbnail L1 `_pixel_change`.
   - Update `_post(conf, frames, ..., ocr_context=None)`: when `ocr_context` has non-empty text for `os.path.basename(path)`, append `{"type": "text", "text": f"OCR参考文字：{text[:400]}"}` right after `帧名：...`.
   - Update `run_vision`:
     - Parse `concurrency = _bounded_int(conf, "concurrency", DEFAULT_CONCURRENCY, 1, MAX_CONCURRENCY)`.
     - Use shared `cancel_event = threading.Event()` and `state_lock = threading.Lock()` protecting `usage`, `streamed_batches`, `fallback_batches`, `fallback_reason`, `split_calls`, `failed`, `errors`, `blocks`.
     - Add interruptible exponential backoff (`[1.0, 2.0, 4.0]`, respecting numeric `Retry-After` capped at `15s`, checking `cancel_event` / `should_stop` every `0.1s`) on HTTP `429` and `5xx`.
     - When `concurrency > 1` and `len(batches) > 1`, submit batches via `ThreadPoolExecutor(max_workers=concurrency)`; on `VisionConfigError` / `400/401/403` / `_BatchCancelled`, set `cancel_event` and cancel unstarted futures.
     - Assign block `start` = cluster's `cluster_start` and `end` = next kept cluster's `cluster_start` (or `ts + interval` for last); sort final `result["blocks"]` deterministically by `(start, frame_order)`.
2. In `app/pipeline.py` `run_vision`:
   - Read `wait_mode = vision_cfg.get("wait_for_ocr", "auto")`. Wait for `ocr_future.result()` iff `wait_mode is True` or (`wait_mode == "auto"` and `ocr_dev == "cuda"`); otherwise only read `ocr_future.result()` if `ocr_future.done()`, else pass `pixel_weight=True` via `vision_cfg` copy and start immediately.
3. In `config.example.json`: update `vision.max_frames: 32`, `vision.max_batches: 8`, add `vision.concurrency: 4`, `vision.wait_for_ocr: "auto"`, `vision.scene_cluster: true`.
4. Update `tests/test_vision_understanding.py:test_partial_batch_failure_preserves_other_visual_evidence` to use deterministic batch-keyed side_effect (or explicit `concurrency=1` plus a concurrent partial-failure test) and `tests/test_vision_budget.py` if any assertion hardcoded `24` vs `DEFAULT_MAX_FRAMES`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.\.venv\Scripts\python.exe -m unittest tests/test_vision_understanding.py tests/test_vision_improvements.py tests/test_vision_budget.py tests/test_pipeline_desktop.py tests/test_config_example_defaults.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add app/vision_understanding.py app/pipeline.py config.example.json tests/test_vision_understanding.py tests/test_vision_improvements.py tests/test_vision_budget.py tests/test_pipeline_desktop.py
git commit -m "feat(vision): add scene clustering, OCR context fusion, adaptive wait, and concurrent batches"
```

---

### Task 7: Cloud ASR (Doubao AUC) Compression, Adaptive Polling & Streaming Silence-Guided Chunking

**Files:**
- Modify: `asr_backends.py` (`MAX_TOTAL_INLINE_AUDIO_BYTES`, `MAX_INLINE_DURATION_SEC`, `_find_wav_silence_splits`, `_compress_wav_to_mp3`, `_doubao_poll_delays`, `_transcribe_doubao_single`, `_transcribe_doubao`)
- Test: `tests/test_asr_dispatch.py`, `tests/test_doubao_language.py`

**Interfaces:**
- Consumes: `config.example.json` `asr.doubao.chunk_enabled` (default `True`), `asr.doubao.concurrency` (default `3`, range `1–5`)
- Produces: `asr_backends.transcribe_doubao(...)` returning `meta["chunked"]: bool`, `meta["chunk_count"]: int`, `meta["audio_format"]: "mp3"|"wav"`

- [ ] **Step 1: Write failing tests in `tests/test_asr_dispatch.py` (including Review Focus item #5)**

Add tests:
- `test_doubao_adaptive_poll_intervals_start_fast_and_cap_at_config`: mocks `_sleep_interruptibly` and `_post` returning PENDING twice then OK; asserts sleep sequence starts at `1.0`, `1.5`, capped by `poll_interval`.
- `test_doubao_streaming_silence_splitter_cuts_inside_silence_window`: writes a synthetic 400s 16k mono WAV (low-amplitude silence bands around 150s and 300s, sine/noise speech elsewhere); asserts `_find_wav_silence_splits` produces 3 chunks whose boundaries land inside the silence regions and total span equals exact WAV duration.
- `test_doubao_long_audio_chunks_concurrently_and_offsets_timestamps`: writes a 360s synthetic WAV, mocks `_compress_wav_to_mp3` and `_post`; verifies 2–3 concurrent submissions, merged utterances have exact `chunk_start_sec` offset added in chronological order, and `meta["chunked"] is True`.
- `test_doubao_speaker_info_enabled_never_chunks` *(Review Focus #5)*: passes same 360s WAV with `enable_speaker_info=True`; asserts single submission (`chunked=False`, `chunk_count=1`).
- `test_doubao_uncompressible_oversized_chunk_raises_unrecoverable` *(Review Focus #5)*: mocks ffmpeg unavailable and WAV chunk size `> MAX_INLINE_AUDIO_BYTES` (or total duration `> MAX_INLINE_DURATION_SEC`); asserts `ASRConfigUnrecoverable` raised before `_post` and `transcribe()` does NOT silently fall back to local.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.\.venv\Scripts\python.exe -m unittest tests/test_asr_dispatch.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement compression, adaptive polling, and streaming silence-guided concurrent chunking in `asr_backends.py`**

- Constants: `MAX_TOTAL_INLINE_AUDIO_BYTES = 120 * 1024 * 1024`, `MAX_INLINE_DURATION_SEC = 7200`, `DOUBAO_CHUNK_MIN_DURATION = 180.0`, `DOUBAO_TARGET_CHUNK_SEC = 150.0`, `DOUBAO_MAX_CHUNKS = 6`.
- `_probe_wav_info(path)`: uses stdlib `wave.open` to check 16k/mono/16-bit PCM and return `(nframes, framerate, duration)` or `None` for non-WAV/fake files.
- `_find_wav_silence_splits(wav_path, target_chunk_sec=150.0, max_chunks=6, search_window=15.0)`: streams 10-second frame blocks via `wave.readframes`, computes 100ms-frame RMS energy with numpy, picks midpoint of longest low-energy silence band within `±search_window` of each target boundary (falling back to lowest-RMS frame), returns `[(start_sec, end_sec), ...]`.
- `_compress_wav_to_mp3(wav_path, start_sec=None, duration_sec=None, out_path=...)`: runs `ffmpeg -hide_banner -loglevel error -y [-ss ... -t ...] -i wav_path -ar 16000 -ac 1 -b:a 64k out.mp3`; returns `out_path` on success or `None` if ffmpeg missing/fails.
- `_doubao_poll_delays(max_interval)`: yields `1.0, 1.5, 2.0, 3.0` capped at `max(2, int(max_interval))`, then repeats `max_interval`.
- `_transcribe_doubao`:
  - If `audio_public_url` set, keep single URL submission with adaptive polling.
  - Otherwise check `_probe_wav_info(audio_path)`:
    - If `None` (fake/non-WAV file): keep exact existing single-file path (`os.path.getsize > MAX_INLINE_AUDIO_BYTES` raises `ASRConfigUnrecoverable` upfront).
    - If `duration > MAX_INLINE_DURATION_SEC`: raise `ASRConfigUnrecoverable`.
    - Decide chunking: `bool(conf.get("chunk_enabled", True)) and not bool(conf.get("enable_speaker_info", False)) and duration >= float(conf.get("chunk_min_duration", DOUBAO_CHUNK_MIN_DURATION))`.
    - Prepare encoded payload(s) in a `TemporaryDirectory` (compress to MP3 if chunked or WAV > 1 MB; fall back to WAV slice/file if ffmpeg unavailable). Validate EVERY payload `<= MAX_INLINE_AUDIO_BYTES` and total `<= MAX_TOTAL_INLINE_AUDIO_BYTES` BEFORE sending any `_post` (raising `ASRConfigUnrecoverable` if exceeded).
    - Submit/poll chunks with `ThreadPoolExecutor(max_workers=concurrency)` (`concurrency` bounded 1–5, default 3) and shared `rate_limit_lock`/dynamic semaphore backoff on HTTP `429` or Volcengine throttle status codes; cancel remaining futures on `ASRCancelled` or permanent chunk error; merge utterances with exact `start_sec` offset.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.\.venv\Scripts\python.exe -m unittest tests/test_asr_dispatch.py tests/test_doubao_language.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add asr_backends.py tests/test_asr_dispatch.py
git commit -m "perf(doubao): add MP3 compression, adaptive polling, and streaming silence-guided chunk concurrency"
```

---

### Task 8: Full Regression Verification, Packaging Compliance Audit & Real-Video End-to-End Benchmark

**Files:**
- Verify: `packaging/ai_video_studio.spec`, `packaging/compliance_filters.py`
- Test: full offline test suite + real-video benchmark script (scratch-only, no DB mutation)

**Interfaces:**
- Consumes: all Tasks 1–7 deliverables
- Produces: verified test pass report + measured before/after benchmark numbers on `work/ddda3584ab31`

- [ ] **Step 1: Run packaging & compliance test suites**

Run: `.\.venv\Scripts\python.exe -m unittest tests/test_packaging_assets.py tests/test_dist_audit.py tests/test_config_example_defaults.py -v`
Expected: PASS. If `ai_video_studio.spec` needs any adjustment to ensure `onnxruntime_providers_cuda.dll` is collected under `AIVIDEO_CPU_ONLY=0` and stripped under `AIVIDEO_CPU_ONLY=1`, apply minimal fix and re-run.

- [ ] **Step 2: Run full project test suite**

Run: `.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"`
Expected: ALL tests PASS (zero regressions).

- [ ] **Step 3: Run real-machine end-to-end benchmark on `work/ddda3584ab31` (5m06s video, read-only into temp dir)**

Measure wall-clock timings & inspect quality outputs on `d:/AI-video/work/ddda3584ab31/source.mp4`:
1. `extract_audio` (default fast path): expect `≤ 1.0s` (was `14.7s`).
2. `sample_frames` (`scene_detect=True, scene_threshold=0.15, min_scene_interval=1.0, hwaccel="auto"`): expect `≤ 4s` (was `6.9s`), frame count bounded.
3. `transcribe_local` (CUDA `BatchedInferencePipeline(bs=8, beam=5)`): expect `≤ 8s` warm (was `25.9s`).
4. `run_ocr` (CUDA GPU 1280px + 2×2 grid dHash + `dt_boxes` layout + watermark filter): expect `≤ 15s` (was `75.7s`), `filtered_watermarks` captures `Bilibili@卡普迪姆`/`CARPEDTEM`, and sample OCR blocks show clean multi-line structure without watermark spam.
5. Total simulated local GPU pipeline (`ASR + OCR`, excluding download): expect **`≤ 25–30s`** (vs baseline **116.3s** = **4–5× speedup**).

- [ ] **Step 4: Final status check**

Run: `git status --short` and verify no temporary/scratch files polluted the workspace.
