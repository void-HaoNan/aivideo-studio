# AIVideoStudio 全链路「质速双优」转写与画面解析设计文档

- **日期**：2027-01-01
- **方案路线**：方案 1（全链路分环节最优加速）+ 质速双优 A（两级视觉协同：本地高清 GPU OCR + 智能云端视觉深解）
- **状态**：待最终审核批准

---

## 1. 意图与背景（Intent & Why）

用户希望将「视频信息提取台」（AIVideoStudio）的整体转写处理速度提升 **2–3 倍以上**，同时**显著提升画面内容的解析质量**（做到“既快，又能足够深入、干净地解析画面内容”）。

### 现状审计与实测基线

基于当前仓库源码（`app/pipeline.py`、`asr_backends.py`、`ocr_frames.py`、`app/vision_understanding.py`、`app/diarize_cli.py`）、`data/app.db` 历史任务记录（5 分 06 秒 B站技术视频 `ddda3584ab31`，配置为本地 ASR + 本地 OCR），以及本机硬件（**24 线程 Intel CPU + NVIDIA RTX 5060 Laptop 8 GB VRAM**，已安装 CUDA 12.9 + cuDNN 9.28）的基准实测，真实瓶颈分为**速度瓶颈**与**画质/解析质量瓶颈**两类：

#### 速度瓶颈（5m06s 视频，不含下载总耗时 116.3s）
| 阶段 | 实测耗时 | 根因分析 |
| --- | --- | --- |
| 下载 (`download`) | 8.0s | 网络 I/O（不在本次优化范围） |
| 抽帧 (`frames`) | 6.9s | 软解 ffmpeg，与抽音频并行 |
| 抽音频 (`extract_audio`) | 14.7s | `-af highpass=f=80,loudnorm=...` 中 `loudnorm` 为单线程重计算（单独实测 5.94s，去掉后仅 **0.30s**） |
| 本地 ASR (`asr`) | 25.9s | 使用串行 `WhisperModel.transcribe`，未启用 `faster-whisper 1.2.1` 内置 `BatchedInferencePipeline`（实测 `batch_size=8, beam=5` 从 **20.18s → 6.51s，3.1× 提速**，且标点密度更高） |
| OCR 排队等待 (`ocr_wait_ms`) | **26.0s** | `pipeline.py` 的单一 `_CpuGate` 把本地 ASR、OCR、说话人分离锁在一起；即便 ASR 跑在 CUDA GPU 上，CPU OCR 仍被迫白等 26 秒 |
| 本地 OCR (`ocr`) | **75.7s（占 65%）** | 当前装的是 CPU 版 `onnxruntime`；77% 时间花在 `det` 检测且默认 `limit_type: min, limit_side_len: 736` 把 720p 帧反向放大到 1312×736；实测把 CPU worker 从 4 提到 8/12/16 反而从 11.63s 恶化到 14.06s/15.55s/16.41s（内存带宽与大小核争抢） |
| 说话人分离 (`diarize`) | 未开启 | `diarize_cli.py` 未配置 `sherpa-onnx` 的 `num_threads`，默认单线程，且与 GPU ASR 互斥 |
| 云端视觉 (`vision`) | 未开启 | `vision_understanding.py` 严格单路串行，且 `pipeline.py` 死等慢速 CPU OCR 完成才发第 1 批 |
| 云端 ASR（豆包 AUC） | 未开启 | 上传未压缩 WAV base64（20 MB ≈ 10.4 分钟）、单请求无切片、固定 5s 轮询 |

#### 画面解析质量短板（实测 `ddda3584ab31` 的 54 条 OCR 结果）
1. **固定水印持续污染并打断合并**：几乎每条 OCR 块都包含边缘固定水印（如 `Bilibili@卡普迪姆` / `CARPEDTEM`），且偶发误识为 `卡普通姆 / 卡普道`，既污染时间轴与 AI 总结，又导致相邻相同画面无法合并。
2. **丢弃空间坐标，图表/表格被拍扁成乱序碎词**：`ocr_frames.py` 直接丢弃 RapidOCR 返回的 `dt_boxes` 四点坐标，将架构图、双栏对比表强行用 `" | "` 扁平拼接，丢失标题/正文层级与列对应关系。
3. **抽帧阈值过粗 + 全局哈希漏检局部变化**：`scene_threshold=0.3` 对 PPT 翻页、弹窗、代码切换过钝；8×8 全局 dHash 在全屏大背景静止、仅局部聊天框/代码区文字变化时易误判为重复帧而漏检。
4. **云端视觉预算浪费且与 OCR 重复劳动**：默认最多 24 帧、6 批串行，大量预算消耗在重复口播人脸帧；且 Prompt 未利用 OCR 已知文本、仍要求输出大段 `verbatim`，既容易触发 `max_tokens` 截断，又缺乏对图表箭头关系、UI 操作变化和 OCR 错别字（如 `OpenAl → OpenAI`）的深度解析。

---

## 2. 目标、非目标与反目标

### 目标（Goals）
1. **本地 GPU 速度目标**：5 分钟实测视频（原 116.3s）：
   - 仅本地 ASR + 高清 GPU OCR：总耗时压至 **≤ 25–30s（约 4–6× 提速）**；
   - 叠加开启云端视觉深度解析：总耗时压至 **≤ 35–40s（仍比原不开视觉快 3–4×）**；
   - 纯本地 ASR：压至 **≤ 9s**。
2. **画面解析质量目标**：
   - 本地 GPU OCR 保持 **1280px 高清检测**不降分辨率，支持灵敏场景抓帧（`scene_threshold=0.15`）、2×2 分块感知去重（不漏局部变化）、空间阅读序排版还原、跨帧固定边缘水印自动过滤；
   - 云端视觉引入场景聚类去冗余（剔除重复口播/静态帧）+ 自适应帧预算（最高 48 帧）+ **OCR 上下文协同融合**（聚焦图表逻辑、UI 操作、代码/表格结构与 OCR 纠偏，减少截断）。
3. **本地 CPU-only 兼容与降级**：在无 NVIDIA GPU 或默认 CPU 发行包上自动无缝降级，不崩溃、不报错，同时享受快速抽音频、OCR 空间排序/水印过滤/CPU 960px 加速、说话人多线程和云端并发。
4. **云端 ASR（豆包 AUC）加速**：压缩音频上传 + 自适应轮询 + 长音频流式静音切段受控并发，长视频提速 **2–3×**，直传时长上限从 ~10 分钟扩展至 40 分钟以上（受总安全上限保护）。
5. **保持全部既有产品契约**：流式字幕推送、协作暂停/恢复/取消、重跑备份回滚、用量账本、DB 表结构（`ocr_blocks` / `visual_blocks` 零破坏性 schema 变更）、阶段耗时落库、配置一致性护栏全部兼容。

### 非目标（Non-Goals）
- 不接入付费云端 OCR 替代本地 RapidOCR。
- 不修改 `app/worker.py` 的单任务串行队列模型。
- 不优化视频下载器（`yt-dlp` / `douyin_grab` / `bit`）或任务完成后的 LLM 总结耗时。
- 不在流水线入口把原始视频物理切分为 N 个独立子任务，不新增 Web UI 设置控件。

### 反目标（Anti-Goals）
- **绝不触发 8 GB GPU OOM**：不同时加载多个 Whisper 实例，不让 GPU Whisper 与 GPU OCR 无协调并行抢显存。
- **绝不为提速牺牲 GPU 场景的画面小字清晰度**：GPU 模式下不将检测边长压缩到 960px 以下，不因激进去重丢弃局部文字变化。
- **绝不误删非水印正文**：水印过滤必须同时满足「跨全片高频出现 + 位于画面边缘/固定坐标区域」，对短视频/极少帧任务（如 < 10 帧或纯图片任务）不启用水印过滤，绝不误伤标题或固定章节栏。
- **绝不破坏字幕质量或豆包跨段说话人 ID 一致性**：`enable_speaker_info=True` 时严禁切分豆包音频。
- **绝不引发云端 429 风暴或失控计费**：所有云端并发有硬上限、429 指数退避，以及单段/总直传上限保护。

---

## 3. 约束条件（Constraints）

1. **硬件与双发行变体**：
   - 开发/主测环境：Windows，Python 3.12.10，24 逻辑核 CPU，RTX 5060 Laptop 8 GB VRAM，CUDA 12.9 + cuDNN 9.28。
   - 双打包变体：`AIVIDEO_CPU_ONLY=1`（默认，干净 CPU 环境使用 `onnxruntime`）与 `AIVIDEO_CPU_ONLY=0`（CUDA 环境使用 `onnxruntime-gpu` + `nvidia-*-cu12`）。`packaging/compliance_filters.py` 已内置 `onnxruntime_providers_(cuda|tensorrt).dll` 过滤规则。
2. **既有测试与配置契约**：
   - `config.example.json` 与代码常量一致性由 `tests/test_config_example_defaults.py` 守卫，所有新增/变更默认值须两端同步。
   - `db.save_ocr` 与 `db.save_visual` 表结构不变（`visual_blocks` 仍保留 `text`、`verbatim`、`frame`、`model` 等列）。
   - 既有离线测试集必须全部通过（涉及新默认并发/解耦语义的个别断言同步演进并补充新回归测试）。
3. **安全与合规**：
   - 云端 HTTP 请求统一走 `http_redirect.open_same_origin`，绝不跨源发送密钥。
   - 标准 16k WAV 仍经 `decode_audio_pcm16_float32` 绕过 PyAV 喂入 Whisper。

---

## 4. 方案对比与决策（Approaches）

| 维度 | 选定方案 | 放弃方案与原因 |
| --- | --- | --- |
| 整体提速架构 | **方案 1：全链路分环节最优加速**（本机 GPU 优先 + CPU 自动降级） | 放弃入口物理切 5–10 段（8 GB 显存多实例 OOM、CPU OCR 踩踏更慢、状态机侵入过深）；放弃仅做本地（不覆盖豆包长视频提速） |
| 画面解析质量 | **质速双优 A：两级视觉协同**（本地 1280px 高清 GPU OCR + 排版/水印去噪 + 云端视觉场景去冗余/OCR 上下文深解） | 放弃仅做本地 OCR 提质（无法深度解析流程图、箭头、界面操作与纠偏错字） |

---

## 5. 详细设计

### 5.1 音视频预处理加速（`app/pipeline.py`、`ocr_frames.py`）

1. **抽音频去除默认 `loudnorm`**（`app/pipeline.py:extract_audio`）：
   - 默认滤镜改为 `highpass=f=80`（实测 5.94s → 0.30s）；新增可选配置 `asr.audio_loudnorm`（默认 `false`），`config.example.json` 同步。
2. **抽帧硬解加速 + 灵敏且有界的场景检测**（`ocr_frames.py:sample_frames`）：
   - 新增 `ocr.hwaccel`（默认 `"auto"`，可选 `"none"` / `"d3d11va"` / `"cuda"` / `"auto"`）：首次探测可用硬解后端并缓存，在 `-i` 前插入 `-hwaccel <mode>`；若非零退出自动透明回退软解重试并标记该硬解不可用（`_Cancelled` 优先上抛不回退）。
   - **场景检测开关与阈值（已定决策）**：`db.DEFAULT_SETTINGS` 中 `ocr_scene_detect` 与 `ocr_dedup_phash` 保持默认 `False`（不改变既有设置页默认勾选契约；你的本机库已开启两者，会直接生效），同时改进 `pipeline._ocr_runtime_config()` 改按 `db.has_setting(...)` 判定覆盖，确保用户显式关闭时能覆盖配置文件。`config.example.json` 中 `ocr.scene_threshold` 设为 **`0.15`**（`sample_frames` 函数签名默认 `0.3` 保持向后兼容，由配置与 `pipeline.py` 传入 `0.15`）。
   - **防场景帧爆炸双重保护（已定决策）**：
     1. 在 `select` 滤镜内给场景触发增加最小冷却间隔 `min_scene_interval`（默认 `1.0s`，配置 `ocr.min_scene_interval`）：`select='isnan(prev_selected_t)+gte(t-prev_selected_t,<interval>)+(gt(scene,<thr>)*gte(t-prev_selected_t,<min_gap>))'`，避免转场/滚动代码 1 秒炸出几十帧，同时仍可在 1 秒内捕获真实翻页与弹窗（同步更新 `test_ocr_improvements.py:test_scene_filter_combines_scene_and_interval`）；
     2. 抽帧后兜底封顶：若实际抽出帧数仍超过 `max_frames`，在保留首尾帧与真实 `pts_time` 的前提下均匀抽样压回 `max_frames` 并清理多余 `.jpg`。

### 5.2 本地 ASR GPU 批处理（`asr_backends.py`、`config.example.json`）

1. **触发条件**：实际设备 `device == "cuda"`、`conf.get("batched", True)` 为真，且 `faster_whisper` 导出 `BatchedInferencePipeline` 时启用；CPU 模式保持原 `WhisperModel.transcribe`。
2. **缓存与参数**：复用已缓存的 `WhisperModel` 构造并缓存 `BatchedInferencePipeline(model=model)`（零额外显存）；默认 `batch_size = 8`（范围 1–32）。动态过滤 `BatchedInferencePipeline.transcribe` 不接受的 `vad_filter` / `condition_on_previous_text`，保留 `batch_size`、`beam_size`、`word_timestamps`、`vad_parameters`、`initial_prompt`、`language`、`repetition_penalty`、`no_repeat_ngram_size`。
3. **回退与流式消费**：批处理运行失败（非取消/非段回调失败）时先回退同 GPU 标准 `model.transcribe`，再走既有 GPU→CPU 回退链；消费端沿用 `_consume` + `segment_by_words` 流式推送与 `should_stop` 取消。`meta` 记录 `batched`、`batch_size`。
4. **`config.example.json` 同步**：`asr.local` 新增 `"batched": true`、`"batch_size": 8`（既有 `condition_on_previous_text: true` 等解码默认值保持不变）。

### 5.3 本地 OCR GPU 高清加速与质量增强（`ocr_frames.py`、`requirements.clean.txt`、`packaging/`、`app/env_check.py`）

1. **依赖与打包边界（已定决策）**：
   - `.venv`（CUDA 环境）及 `AIVIDEO_CPU_ONLY=0` 变体用 `onnxruntime-gpu` 替代 CPU `onnxruntime`（复用已有 CUDA 12.9 + cuDNN 9.28；导入前调用 `_setup_cuda_dlls()` 注册 `nvidia/*/bin`）。
   - `requirements.clean.txt` 在 `[CUDA 12]` 区块注明 CUDA 变体替换 `onnxruntime-gpu`；默认 CPU-only 商业发布构建在干净 CPU 虚拟环境使用 CPU `onnxruntime`。本次实施更新依赖声明并跑全部离线打包/合规单测（`test_packaging_assets.py` / `test_dist_audit.py`），不执行完整 PyInstaller 安装包构建。
2. **设备探测、层级联动与体检诊断（已定决策）**：
   - 新增配置 `ocr.device`（默认 `"auto"`，可选 `"auto"` / `"cuda"` / `"cpu"`），全部为配置文件技术键，**不新增 Web UI 设置控件**。
   - **与 `asr_device` 联动**：当用户设置 `asr_device == "cpu"` 且 `ocr.device == "auto"` 时，OCR 自动降级为 CPU（确保用户“禁用 GPU”开关对全部本地 ML 推理生效；显式 `ocr.device = "cuda"` 仍可单独覆盖）。`ocr.hwaccel` 使用独立视频硬解引擎，默认独立于 `asr_device`。
   - **环境体检只读字段**：`app/env_check.py` 的 `gpu` 字典新增只读字段 `ocr_gpu_available`（检测 `CUDAExecutionProvider` 是否可用），不破坏既有结构。
   - GPU 初始化或推理失败自动回退 CPU 并记录 `device_fallback_reason`，不导致任务失败。
3. **高清参数与引擎常驻**：
   - `use_cls` 默认 `False`（配置 `ocr.use_cls`，默认 `false`）。
   - **分辨率分级保质（关键）**：
     - **GPU 模式**：`det_limit_type="max"`、`det_limit_side_len=1280`（配置 `ocr.det_limit_side_len_gpu`，默认 `1280`）——既修正原 `min=736` 把 720p 放大的浪费，又**完整保留 1280px 清晰度**不丢小字与代码。
     - **CPU 模式**：`det_limit_type="max"`、`det_limit_side_len=960`（配置 `ocr.det_limit_side_len_cpu`，默认 `960`），在 CPU 上提速 30–40% 且可读性可控。
   - **GPU 常驻缓存**：进程级 `_GPU_ENGINE_CACHE` 缓存单实例（带锁保护），`workers=1` 串行喂入 GPU 避免 8 GB 显存争抢，消除反复 `init_ms`；CPU 模式维持实测最优 `max_workers <= 4, num_threads=2` 并复用引擎缓存。
4. **2×2 分块感知去重（不漏局部变化）**：
   - 新增 `frame_grid_dhash(path, grid=(2, 2), hash_size=8)`：将图像等分为 2×2 四个象限，分别计算 64-bit dHash（返回 4 元组）。
   - 相邻帧去重条件从“全图单 dHash 距离 ≤ 4”升级为“**4 个象限中每一个象限的汉明距离均 ≤ `phash_threshold`**”——只要任一局部区域（如右下角聊天窗、右侧代码栏、底部卡片）发生实质文字变化，即视为新帧送入 OCR；保留原有 `frame_dhash()` 与 `hamming_distance()` 函数签名兼容既有单测（`test_ocr_improvements.py`）。
5. **空间阅读序排版还原与展示保真（利用 `dt_boxes`，含导出/UI 联动）**：
   - RapidOCR 每条识别结果为 `[box, text, score]`，其中 `box` 为 4 个顶点 `[[x0,y0], [x1,y1], [x2,y2], [x3,y3]]`。
   - 依据每个框的中心 `cy`、高度 `h` 与左边界 `x_left`：
     1. 将纵向重叠（`|cy_a - cy_b| <= 0.5 * min(h_a, h_b)`）的框聚为同一逻辑行，行内按 `x_left` 从左到右排序，横向间距较大（如超过平均字宽的 2.5 倍，常见于双栏/表格）用 `" | "` 分隔，紧邻词段用空格连接；
     2. 不同逻辑行按 `cy` 从上到下排序，行间用换行符 `"\n"` 连接（当识别项缺少有效 `box` 坐标——如离线单测构造的简化 mock 数据——平滑回退为原有 `" | "` 拼接，不破坏既有单测）。
   - **展示与导出同步保真（已定决策）**：
     - `web/app.css` 为 `.visual-row .txt` 增加 `white-space: pre-line`，让前端时间轴真实呈现 OCR 多行排版；
     - `app/exporter.py` 的 `_ocr_lines` 对含 `\n` 的多行块按首行 `- [MM:SS] 首行` + 后续行两空格缩进输出（单行 OCR 块输出与原实现字节级完全一致，兼容 `test_exporter.py`）。
   - 每条 line 对象可选保留轻量归一化 bbox（`[x0, y0, x1, y1]`，归一化到 `0–1`），供下一步固定水印检测使用。
6. **跨帧固定边缘水印自动过滤**：
   - 配置 `ocr.filter_watermarks`（默认 `true`，`config.example.json` 同步）。
   - **安全触发门槛**：仅在视频任务有效识别帧数 `>= 10` 时启用（纯图片/极短视频不启用，防止误杀）。
   - **判定条件（双重严格约束，防误删正文）**：
     1. **位置约束**：文本框中心落于画面边缘带（顶部 15%、底部 15%、左侧 15% 或右侧 15%）；
     2. **高频稳定约束**：归一化文本（去空白、小写；并允许高相似度 `>= 0.75` 归簇以捕获 `卡普迪姆 / 卡普通姆 / 卡普道` 这类水印轻微误识抖动）在 `>= 60%` 的有文字帧中出现在相近坐标区域（位置漂移 `< 8%` 画面宽/高）。
   - 命中水印的行在块合并前被剔除（并把检出的水印文本记录在 `result["filtered_watermarks"]` 便于审计/调试），彻底消除水印污染并恢复相邻静态画面的正常合并。

### 5.4 资源感知调度与多线程说话人分离（`app/pipeline.py`、`app/diarize_cli.py`）

1. **双资源门控 `_ResourceGates`**：
   - 任务内维护独立的 `cpu_gate` 与 `gpu_gate`（各为 1 槽信号量）：
     - 本地 CUDA ASR → `gpu_gate`（与 CPU OCR、CPU 说话人分离完全并发重叠）；
     - 本地 CPU ASR（或 CUDA 动态降级 CPU）→ `cpu_gate`（与 CPU OCR、说话人分离严格互斥，保持既有 CPU 单测契约）；
     - 本地 CUDA OCR → `gpu_gate`（与 GPU ASR 串行防 8 GB OOM，与 CPU 说话人分离完全并发重叠）；
     - 本地 CPU OCR → `cpu_gate`（与 GPU ASR 完全并发重叠，消除 26s 白等）；
     - 说话人分离（CPU 子进程）→ `cpu_gate`（与 GPU ASR / GPU OCR 重叠）；
     - 云端 ASR / 视觉 → 无门控（云端 ASR 回退本地时经 `local_context` 按解析出的本地设备取 `gpu_gate` 或 `cpu_gate`）。
   - 保留 `ocr_wait_ms` 真实等待计时语义（≥ 100ms 才落库）。
2. **说话人分离多线程**（`app/diarize_cli.py`）：
   - `OfflineSpeakerSegmentationModelConfig` 与 `SpeakerEmbeddingExtractorConfig` 显式设置 `num_threads`（默认 `min(8, max(2, (os.cpu_count() or 4) // 2))`，支持 `diarization.num_threads` 覆盖；CLI 参数向后兼容既有 5 参数调用）。

### 5.5 云端视觉：场景聚类去冗余 + OCR 上下文融合 + 受控并发（`app/vision_understanding.py`、`app/pipeline.py`）

1. **自适应 OCR 协同模式（已定决策）**：
   - 新增配置 `vision.wait_for_ocr`（默认 `"auto"`，可选 `"auto"` / `true` / `false`，`config.example.json` 同步）：
     - `"auto"`：当 `ocr_on` 启用且 OCR 走 **GPU**（耗时仅 ~6–12s）时，视觉等待 GPU OCR 完成后携带干净的 OCR 块启动，实现最佳选帧与 OCR 上下文融合；当 OCR 走 **CPU**（慢速）时，不阻塞等待（仅在 `ocr_future.done()` 已完成时复用），立即以纯像素+场景聚类选帧并发启动视觉，保住速度；
     - `true` / `false`：显式覆盖（`tests/test_pipeline_desktop.py:test_vision_receives_completed_ocr_blocks` 更新为覆盖显式 `true` 与 `"auto"`+GPU 场景，并新增 `"auto"`+CPU 不阻塞测试）。
2. **连续场景聚类去冗余 + 自适应帧预算（已定决策）**：
   - 新增配置 `vision.scene_cluster`（默认 `true`，`config.example.json` 同步）：
     - **范围**：采用 **`O(N)` 连续帧游程聚类**（合并连续停留的重复口播/静态页面，同时保留 `A → B → A` 切回画面时的时间轴变化记录）。
     - **双判据防误并**：相邻两帧仅在**同时满足**「2×2 分块 dHash 各象限最大汉明距离 ≤ 4 **且** 32×32 缩略图 L1 像素差 `< 0.03`」时才并入同一簇（因此单测中不同颜色的纯色图或不可解码假字节帧绝不会被误合并，完全兼容 `test_vision_budget.py` 与 `test_vision_improvements.py`）；传入数值分数列表时自动跳过聚类。
     - **代表帧与时间跨度**：每簇选取 OCR 文字最丰富（无 OCR 时取簇中点/清晰帧）的帧作为送检代表帧；**该视觉块的 `start` 仍取簇首帧时间戳、`end` 取下一保留簇首帧时间戳**（时间轴无空洞），且首簇与尾簇始终保留。
   - 保留原有 `_budget_frames(frames, limit)`（无 `ocr_blocks` 且 `pixel_weight=False`）时的均匀采样旧契约，兼容 `tests/test_vision_improvements.py:test_uniform_fallback_is_unchanged`。
   - **自适应帧预算与常量同步**：`vision_understanding.DEFAULT_MAX_FRAMES = 32`、`DEFAULT_MAX_BATCHES = 8`、`config.example.json` 同步 `max_frames = 32`、`max_batches = 8`、`batch_size = 4`（遵守 `test_config_example_defaults.py` 一致性护栏，且不超过硬上限 48/8）；当聚类后独特场景数少于 `max_frames` 时只送独特场景帧，**短视频更省钱、干货长视频覆盖更全**。
3. **OCR 上下文融合与升级 Prompt（提质且防截断）**：
   - 当存在对应帧的干净 OCR 文本时，在发给视觉模型的 `content` 中紧随 `帧名：f_xxxxx.jpg` 附上精简的 `OCR参考文字：...`（单帧截断上限如 400 字，防止撑爆 prompt）。
   - 升级 `PROMPT`：
     - 引导模型把重点放在 **OCR 看不懂或易出错的信息**：画面类型（架构图/流程图/表格/代码/软件操作/演示对比）、元素间的逻辑与箭头关系、界面操作步骤与状态变化、关键数值/结论，以及**纠正 OCR 中的明显错别字或漏字**；
     - 明确说明：**OCR 参考文字已完整正确覆盖的普通段落无需重复抄录到 `verbatim`**，`verbatim` 仅保留 OCR 漏识/误识的关键原文或极短核心标语/命令/网址。这既保持 `visual_blocks` 的 DB schema 与 `{"observations":[{"frame","text","verbatim"}]}` 解析契约 100% 兼容，又大幅缩短单批输出 token、显著降低 `finish_reason=length` 截断率。
4. **受控并发与 429 退避**：
   - 新增 `vision.concurrency`（默认 `4`，范围 `1–6`，`config.example.json` 同步），使用 `ThreadPoolExecutor(max_workers=concurrency)` 并发处理批次（`concurrency == 1` 或单批走同步路径）。
   - 锁保护 `usage`、流式统计、`split_calls`、错误收集与取消传播；输出 `blocks` 按时间轴与原始帧顺序确定性排序；HTTP `429` / `5xx` 执行可中断指数退避（尊重 `Retry-After`），`400/401/403` 保持零重试立即失败。
   - 更新 `tests/test_vision_understanding.py` 中依赖串行 `side_effect` 列表顺序的用例使其在并发下具备确定性（或显式测 `concurrency=1` 与并发场景）。

### 5.6 云端 ASR（豆包 AUC）：压缩上传 + 自适应轮询 + 流式静音切段并发（`asr_backends.py`、`config.example.json`）

1. **上传音频压缩与双重直传上限（已定决策）**：
   - 无 `audio_public_url` 且输入为可被 `wave` 解析的合法 WAV（体积 `> 1 MB`）时，用本地 `ffmpeg` 转为 **16 kHz 单声道 64 kbps MP3**（体积缩小 ~4×），请求体 `audio.format = "mp3"`；`ffmpeg` 不可用或非标准 WAV（含离线单测假文件）自动回退原文件直传。
   - **单次请求上限**：`MAX_INLINE_AUDIO_BYTES = 20 MB` 对每次实际编码上传严格生效（单段未切片或不可压缩的假 WAV 超 20 MB 仍在首次 `_post` 前抛出 `ASRConfigUnrecoverable`，完全兼容 `tests/test_asr_dispatch.py:test_oversized_inline_audio_*`）。
   - **跨切片总上限**：`MAX_TOTAL_INLINE_AUDIO_BYTES = 120 MB`（最多 6 片 × 20 MB）且 `MAX_INLINE_DURATION_SEC = 7200`（2 小时）；任一超限均直接抛 `ASRConfigUnrecoverable`。
2. **自适应轮询**：渐进间隔 `[1.0, 1.5, 2.0, 3.0, max_interval]`（`max_interval = max(2, int(conf.get("poll_interval", 5)))`），全程走 `_sleep_interruptibly`。
3. **流式静音切段受控并发（已定决策）**：
   - **触发条件**：`chunk_enabled=True`（默认）且无 `audio_public_url` 且 **`enable_speaker_info=False`** 且为可解析 WAV 且 `180s <= duration <= 7200s`。
   - **流式 RMS 切分**：通过 `wave` 按 10 秒窗口流式读取 PCM 帧计算短时能量（2 小时音频内存峰值 < 5 MB、零外部进程依赖、完全离线可测）；目标片长 `150s`，上限 `max_chunks = 6`；在每个目标切点 ±15s 窗口寻找最长静音段中点（无静音则取最低能量点）。
   - **受控并发与流控降级**：默认 `concurrency = 3`（范围 `1–5`）；遇 429 或火山流控码时可中断退避并动态下调共享并发度。
   - **合并与错误处理**：各片 `utterances` 时间戳精准叠加片起始偏移后按序合并；取消立即中止所有切片；永久失败由现有 `transcribe()` 统一自动回退本地 ASR。`meta` 记录 `chunked`、`chunk_count`、`audio_format`。

---

## 6. 预期端到端效果（以 5m06s 实测视频 `ddda3584ab31` 为基准）

| 模式 | 优化前 | 优化后（预期） | 提速倍率 | 质量变化 |
| --- | --- | --- | --- | --- |
| 本地 ASR + 本地 OCR（GPU） | **116.3s** | **~18–25s** | **4.5–6×** | GPU 1280px 高清 OCR + 0.15 灵敏抓帧 + 2×2 去重 + 空间排版 + 自动去水印 + ASR 标点提升 |
| 本地 ASR + OCR + 云端视觉（GPU） | **~200–250s** | **~28–38s** | **5–7×**（仍比原不开视觉快 3–4×） | 场景聚类去口播冗余 + OCR 上下文注入视觉模型 + 图表/UI/纠偏深解 + 减少截断 |
| 纯本地 ASR（GPU） | **40.6s** | **~7–9s** | **4.5–5×** | `BatchedInferencePipeline(bs=8, beam=5)` 标点密度实测更高 |
| 豆包云端 ASR（长视频 15–30 min） | 20 MB 报错或整段慢轮询 | MP3 + 3 路静音切片并发 | **2–3×**（且突破 10 min 直传限制） | 静音边界切分不截字；开说话人分离时自动整段保 ID 一致 |

---

## 7. 留给构建者决定的细节（What's Left to the Builder）

1. **`onnxruntime-gpu` 版本选择与 DLL 预加载**：在当前 `.venv`（Python 3.12.10 + CUDA 12.9 + cuDNN 9.28 + RTX 5060）上实测锁定稳定支持 `CUDAExecutionProvider` 的版本及所需 DLL 路径加载逻辑。
2. **水印过滤与空间排版参数微调**：在真实样本 `work/ddda3584ab31/frames` 上实测验证水印去噪（确保清掉 `Bilibili@卡普迪姆 / CARPEDTEM` 且零误杀正文）与多栏/分行排序效果，微调行聚类与列间距阈值。
3. **`ffmpeg -hwaccel` Windows 探测顺序**：实测 `d3d11va` / `cuda` / `auto` 与 `select+scale+showinfo` 滤镜链的兼容性与速度。
4. **本地 ASR CUDA→CPU 动态降级时的门控切换实现**：确保无死锁地释放 `gpu_gate` 并转取 `cpu_gate`。
5. **静音切分能量阈值与最小静音窗口调优**：确保对口语、背景音乐与全静音极端音频都安全。
6. **端到端实测对比验证**：实施完毕后在真实样本 `ddda3584ab31` 上跑全套单测与真实耗时/输出质量前后对比验收。
