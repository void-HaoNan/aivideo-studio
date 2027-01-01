# -*- coding: utf-8 -*-
"""ASR 工程化回归：CUDA 自动降级、HF 镜像可配置、PyAV 解耦与长段断句。

全部离线：faster-whisper / ctranslate2 / 文件系统均以替身或临时 WAV 验证，
不加载真实模型、不联网。
"""
import json
import os
import struct
import sys
import tempfile
import types
import unittest
import wave
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import asr_backends


class _FakeSegment:
    def __init__(self, start, end, text):
        self.start = start
        self.end = end
        self.text = text


class _FakeInfo:
    language = "zh"
    duration = 12.0


class _FakeModel:
    def __init__(self, segments, holder=None):
        self.segments = segments
        self.holder = holder

    def transcribe(self, audio_input, **kwargs):
        if self.holder is not None:
            self.holder["audio_input"] = audio_input
            self.holder["kwargs"] = kwargs
        return iter(self.segments), _FakeInfo()


def _fake_module(segments, holder=None):
    model = _FakeModel(segments, holder)
    module = types.ModuleType("faster_whisper")
    module.WhisperModel = lambda *args, **kwargs: model
    return module, model


def _write_wav(path, rate=16000, channels=1, samples=(0, 16384, -32768)):
    with wave.open(path, "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        if channels == 1:
            wav.writeframes(struct.pack("<" + "h" * len(samples), *samples))
        else:
            interleaved = [sample for sample in samples for _ in range(channels)]
            wav.writeframes(struct.pack("<" + "h" * len(interleaved), *interleaved))


class DecodeAudioTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-decode-")
        self.addCleanup(self.temp.cleanup)
        self.path = os.path.join(self.temp.name, "audio.16k.wav")

    def test_16k_mono_pcm_is_decoded_to_float32(self):
        _write_wav(self.path, samples=(0, 16384, -32768))
        data = asr_backends.decode_audio_pcm16_float32(self.path)
        self.assertIsNotNone(data)
        self.assertEqual(str(data.dtype), "float32")
        self.assertAlmostEqual(float(data[0]), 0.0, places=6)
        self.assertAlmostEqual(float(data[1]), 0.5, places=6)
        self.assertAlmostEqual(float(data[2]), -1.0, places=6)

    def test_non_16k_wav_returns_none_for_path_fallback(self):
        _write_wav(self.path, rate=8000)
        self.assertIsNone(asr_backends.decode_audio_pcm16_float32(self.path))

    def test_stereo_wav_returns_none(self):
        _write_wav(self.path, channels=2, samples=(1, 2))
        self.assertIsNone(asr_backends.decode_audio_pcm16_float32(self.path))

    def test_invalid_file_returns_none(self):
        with open(self.path, "wb") as file:
            file.write(b"not a wave file")
        self.assertIsNone(asr_backends.decode_audio_pcm16_float32(self.path))


class LocalTranscribeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-local-")
        self.addCleanup(self.temp.cleanup)
        self.audio = os.path.join(self.temp.name, "audio.16k.wav")
        _write_wav(self.audio)

    def test_wav_array_bypasses_pyav(self):
        holder = {}
        fake, _ = _fake_module([_FakeSegment(0.0, 1.0, "第一段")], holder)
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"):
            result = asr_backends.transcribe_local(
                self.audio, {"model": "fake", "device": "cpu", "compute_type": "int8"},
                "models")

        self.assertIsNotNone(result)
        self.assertEqual(result["segments"][0]["text"], "第一段")
        self.assertTrue(hasattr(holder["audio_input"], "dtype"))
        self.assertEqual(result["meta"]["audio_input"], "array")
        self.assertTrue(result["meta"]["av_bypassed"])

    def test_default_config_leaves_local_language_for_auto_detection(self):
        with open(os.path.join(ROOT, "config.example.json"), encoding="utf-8") as file:
            config = json.load(file)
        self.assertIsNone(config["asr"]["local"]["language"],
                          "本地 Whisper 默认必须自动识别，不能固定成 zh")

    def test_local_whisper_receives_none_language_when_unset(self):
        holder = {}
        fake, _ = _fake_module([_FakeSegment(0.0, 1.0, "第一段")], holder)
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"):
            asr_backends.transcribe_local(
                self.audio, {"model": "fake", "device": "cpu", "compute_type": "int8"},
                "models")
        self.assertIsNone(holder["kwargs"]["language"])

    def test_default_feeds_terms_as_initial_prompt_with_context(self):
        terms = os.path.join(self.temp.name, "terms.txt")
        with open(terms, "w", encoding="utf-8") as file:
            file.write("RVC\n大肥鱼\n")
        holder = {}
        fake, _ = _fake_module([_FakeSegment(0.0, 1.0, "第一段")], holder)
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"):
            result = asr_backends.transcribe_local(
                self.audio, {"model": "fake", "device": "cpu", "term_file": terms},
                "models")

        self.assertTrue(holder["kwargs"]["condition_on_previous_text"],
                        "默认用上下文连贯解码（第一代行为），找回标点/防丢字")
        self.assertNotIn("hotwords", holder["kwargs"],
                         "hotwords 机制会吞标点，已弃用")
        self.assertIn("RVC", holder["kwargs"]["initial_prompt"],
                      "术语表改作 initial_prompt 注入，与上下文共存")
        self.assertIsNone(result["meta"]["hotwords"])
        self.assertIn("RVC", result["meta"]["initial_prompt"])

    def test_terms_initial_prompt_coexists_with_previous_context(self):
        terms = os.path.join(self.temp.name, "terms.txt")
        with open(terms, "w", encoding="utf-8") as file:
            file.write("RVC\n大肥鱼\n")
        holder = {}
        fake, _ = _fake_module([_FakeSegment(0.0, 1.0, "第一段")], holder)
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"):
            result = asr_backends.transcribe_local(
                self.audio,
                {"model": "fake", "device": "cpu", "term_file": terms,
                 "condition_on_previous_text": True}, "models")

        self.assertTrue(holder["kwargs"]["condition_on_previous_text"])
        self.assertNotIn("hotwords", holder["kwargs"],
                         "hotwords 与前文叠加会超 448 Token 且吞标点，已弃用")
        self.assertIn("RVC", holder["kwargs"]["initial_prompt"],
                      "initial_prompt 计入前文上下文，与 cond_prev=True 共存不溢出")
        self.assertIsNone(result["meta"]["hotwords"])

    def test_terms_prompt_is_capped_to_short_curated_length(self):
        # 过长术语表偏置解码：按字符预算保留整词截断（短而精效果最佳）。
        terms = os.path.join(self.temp.name, "terms.txt")
        with open(terms, "w", encoding="utf-8") as file:
            file.write("\n".join("术语%d" % i for i in range(200)))
        holder = {}
        fake, _ = _fake_module([_FakeSegment(0.0, 1.0, "第一段")], holder)
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"):
            asr_backends.transcribe_local(
                self.audio, {"model": "fake", "device": "cpu", "term_file": terms},
                "models")
        prompt = holder["kwargs"]["initial_prompt"]
        self.assertLessEqual(len(prompt), 150, "术语提示须精简到预算内")
        self.assertGreater(len(prompt), 0)
        self.assertNotIn("术语199", prompt, "超出预算的尾部术语应被截断")

    def test_default_chinese_punctuation_prompt_injected_when_terms_empty(self):
        holder = {}
        fake, _ = _fake_module([_FakeSegment(0.0, 1.0, "测试句子。")], holder)
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"):
            asr_backends.transcribe_local(
                self.audio, {"model": "fake", "device": "cpu"}, "models")
        self.assertIn("标点", holder["kwargs"].get("initial_prompt", ""))

    def test_terms_prompt_ends_with_punctuated_chinese_guidance(self):
        terms = os.path.join(self.temp.name, "terms.txt")
        with open(terms, "w", encoding="utf-8") as file:
            file.write("Claude Code\nAGENTS.md\nDeepSeek\n")
        holder = {}
        fake, _ = _fake_module([_FakeSegment(0.0, 1.0, "测试。")], holder)
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"):
            asr_backends.transcribe_local(
                self.audio, {"model": "fake", "device": "cpu", "term_file": terms},
                "models")
        prompt = holder["kwargs"]["initial_prompt"]
        self.assertIn("Claude Code", prompt, "含空格的多词术语应完整保留")
        self.assertTrue(prompt.endswith(asr_backends._DEFAULT_ZH_PUNCT_PROMPT),
                        "带标点的中文引导句必须置于末尾，防止英文热词压制标点：%r" % prompt)

    def test_local_decode_defaults_to_no_repetition_suppression(self):
        holder = {}
        fake, _ = _fake_module([_FakeSegment(0.0, 1.0, "第一段")], holder)
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"):
            asr_backends.transcribe_local(
                self.audio, {"model": "fake", "device": "cpu"}, "models")
        self.assertEqual(holder["kwargs"]["repetition_penalty"], 1.0,
                         "默认关闭重复惩罚（第一代行为）：上下文已防复读，抑制会吞标点")
        self.assertEqual(holder["kwargs"]["no_repeat_ngram_size"], 0,
                         "默认关闭 n-gram 阻断，避免压制重复出现的标点 token")

    def test_repetition_controls_are_configurable(self):
        holder = {}
        fake, _ = _fake_module([_FakeSegment(0.0, 1.0, "第一段")], holder)
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"):
            asr_backends.transcribe_local(
                self.audio, {"model": "fake", "device": "cpu",
                             "repetition_penalty": 1.3, "no_repeat_ngram_size": 4},
                "models")
        self.assertEqual(holder["kwargs"]["repetition_penalty"], 1.3)
        self.assertEqual(holder["kwargs"]["no_repeat_ngram_size"], 4)

    def test_cuda_uses_batched_pipeline_by_default_and_filters_unsupported_kwargs(self):
        holder = {"batched_calls": 0, "std_calls": 0}
        segments = [_FakeSegment(0.0, 2.0, "批处理转写文本。")]

        class _StdModel:
            def transcribe(self, audio_input, **kwargs):
                holder["std_calls"] += 1
                holder["std_kwargs"] = kwargs
                return iter(segments), _FakeInfo()

        class _BatchedPipeline:
            def __init__(self, model):
                holder["batched_model"] = model

            def transcribe(self, audio_input, **kwargs):
                holder["batched_calls"] += 1
                holder["batched_kwargs"] = kwargs
                return iter(segments), _FakeInfo()

        fake = types.ModuleType("faster_whisper")
        fake.WhisperModel = lambda *args, **kwargs: _StdModel()
        fake.BatchedInferencePipeline = _BatchedPipeline

        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"), \
                mock.patch.object(asr_backends, "_cuda_available", return_value=True), \
                mock.patch.object(asr_backends, "probe_cuda",
                                  return_value={"available": True, "reason": "",
                                                "device": "cuda", "compute": "float16"}):
            result = asr_backends.transcribe_local(
                self.audio, {"model": "fake", "asr_device": "cuda", "compute_type": "float16"},
                "models")

        self.assertEqual(holder["batched_calls"], 1)
        self.assertEqual(holder["std_calls"], 0)
        bkw = holder["batched_kwargs"]
        self.assertEqual(bkw["batch_size"], 8)
        self.assertEqual(bkw["beam_size"], 5)
        self.assertTrue(bkw["word_timestamps"])
        self.assertIn("vad_parameters", bkw)
        self.assertNotIn("vad_filter", bkw)
        self.assertNotIn("condition_on_previous_text", bkw)
        self.assertTrue(result["meta"]["batched"])
        self.assertEqual(result["meta"]["batch_size"], 8)

    def test_cpu_stays_non_batched_even_when_batched_enabled(self):
        holder = {"batched_created": 0, "std_calls": 0}
        segments = [_FakeSegment(0.0, 1.0, "CPU转写")]

        class _StdModel:
            def transcribe(self, audio_input, **kwargs):
                holder["std_calls"] += 1
                return iter(segments), _FakeInfo()

        class _BatchedPipeline:
            def __init__(self, model):
                holder["batched_created"] += 1

        fake = types.ModuleType("faster_whisper")
        fake.WhisperModel = lambda *args, **kwargs: _StdModel()
        fake.BatchedInferencePipeline = _BatchedPipeline

        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"):
            result = asr_backends.transcribe_local(
                self.audio, {"model": "fake", "asr_device": "cpu", "batched": True},
                "models")

        self.assertEqual(holder["batched_created"], 0)
        self.assertEqual(holder["std_calls"], 1)
        self.assertFalse(result["meta"]["batched"])
        self.assertIsNone(result["meta"]["batch_size"])

    def test_batched_runtime_error_falls_back_to_standard_cuda_before_cpu(self):
        holder = {"std_devices": [], "batched_calls": 0}
        segments = [_FakeSegment(0.0, 1.0, "标准CUDA回退成功")]

        class _StdModel:
            def __init__(self, dev):
                self.dev = dev

            def transcribe(self, audio_input, **kwargs):
                holder["std_devices"].append(self.dev)
                return iter(segments), _FakeInfo()

        class _BatchedPipeline:
            def __init__(self, model):
                pass

            def transcribe(self, audio_input, **kwargs):
                holder["batched_calls"] += 1
                raise RuntimeError("batched cuDNN glitch")

        fake = types.ModuleType("faster_whisper")
        fake.WhisperModel = lambda *args, **kwargs: _StdModel(kwargs.get("device"))
        fake.BatchedInferencePipeline = _BatchedPipeline

        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"), \
                mock.patch.object(asr_backends, "_cuda_available", return_value=True), \
                mock.patch.object(asr_backends, "probe_cuda",
                                  return_value={"available": True, "reason": "",
                                                "device": "cuda", "compute": "float16"}):
            result = asr_backends.transcribe_local(
                self.audio, {"model": "fake", "asr_device": "auto", "compute_type": "float16"},
                "models")

        self.assertEqual(holder["batched_calls"], 1)
        self.assertEqual(holder["std_devices"], ["cuda"])
        self.assertEqual(result["meta"]["device"], "cuda")
        self.assertFalse(result["meta"]["batched"])
        self.assertEqual(result["segments"][0]["text"], "标准CUDA回退成功")

    def test_word_timestamps_enable_precise_segmentation(self):
        seg = _FakeSegment(0.0, 10.0, "甲" * 25 + "乙" * 25)
        seg.words = [types.SimpleNamespace(word="甲" * 25, start=0.0, end=1.0),
                     types.SimpleNamespace(word="乙" * 25, start=3.0, end=4.0)]
        holder = {}
        fake, _ = _fake_module([seg], holder)
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"):
            result = asr_backends.transcribe_local(
                self.audio, {"model": "fake", "device": "cpu"}, "models")
        self.assertTrue(holder["kwargs"]["word_timestamps"],
                        "开启拆分时默认启用词时间戳")
        self.assertTrue(result["meta"]["word_timestamps"])
        self.assertEqual([s["text"] for s in result["segments"]],
                         ["甲" * 25, "乙" * 25], "词间停顿 2 秒应断成两段")
        self.assertEqual(result["segments"][1]["start"], 3.0,
                         "时间戳取词的真实时刻，而非字符比例估算")

    def test_short_whisper_segments_merge_into_coherent_subtitles(self):
        # VAD 把口语切成多个短段：跨段合并后不应仍是 2-8 字碎段。
        pieces = ["我就是这样", "写完再打开", "让它找找", "找出问题",
                  "我还得回到", "让接着改", "后来我发现", "这样很麻烦"]
        segs = []
        t = 0.0
        for piece in pieces:
            s = _FakeSegment(t, t + 0.5, piece)
            s.words = [types.SimpleNamespace(word=piece, start=t, end=t + 0.5)]
            segs.append(s)
            t += 1.3
        holder = {}
        fake, _ = _fake_module(segs, holder)
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"):
            result = asr_backends.transcribe_local(
                self.audio, {"model": "fake", "device": "cpu"}, "models")
        texts = [s["text"] for s in result["segments"]]
        self.assertEqual("".join(texts), "".join(pieces))
        self.assertGreater(len(texts), 1)
        for text in texts[:-1]:
            self.assertGreaterEqual(len(text), 12,
                                    "短段应跨段合并，不得过度碎片化：%r" % text)

    def test_non_16k_audio_falls_back_to_file_path(self):
        other = os.path.join(self.temp.name, "audio.8k.wav")
        _write_wav(other, rate=8000)
        holder = {}
        fake, _ = _fake_module([_FakeSegment(0.0, 1.0, "第一段")], holder)
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"):
            result = asr_backends.transcribe_local(
                other, {"model": "fake", "device": "cpu", "compute_type": "int8"},
                "models")
        self.assertEqual(holder["audio_input"], other)
        self.assertEqual(result["meta"]["audio_input"], "path")
        self.assertFalse(result["meta"]["av_bypassed"])


class CudaFallbackTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-cuda-")
        self.addCleanup(self.temp.cleanup)
        self.audio = os.path.join(self.temp.name, "audio.16k.wav")
        _write_wav(self.audio)
        self.segment = _FakeSegment(0.0, 1.0, "第一段")

    def test_no_cuda_falls_back_to_cpu_before_loading(self):
        calls = []
        model = _FakeModel([self.segment])

        def factory(*args, **kwargs):
            calls.append(kwargs)
            return model

        fake = types.ModuleType("faster_whisper")
        fake.WhisperModel = factory
        statuses = []
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"), \
                mock.patch.object(asr_backends, "_cuda_available", return_value=False):
            result = asr_backends.transcribe_local(
                self.audio, {"model": "fake", "device": "cuda", "compute_type": "float16"},
                "models", on_status=statuses.append)

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["device"], "cpu")
        self.assertEqual(calls[0]["compute_type"], "int8")
        self.assertEqual(result["meta"]["device"], "cpu")
        self.assertEqual(result["meta"]["device_fallback_from"], "cuda")
        self.assertIn("CUDA", result["meta"]["device_fallback_reason"])
        self.assertTrue(statuses and "CPU" in statuses[0])

    def test_cuda_load_failure_retries_cpu(self):
        calls = []
        model = _FakeModel([self.segment])

        class Factory:
            def __call__(self, *args, **kwargs):
                calls.append(kwargs)
                if len(calls) == 1:
                    raise RuntimeError("CUDA driver not found")
                return model

        fake = types.ModuleType("faster_whisper")
        fake.WhisperModel = Factory()
        statuses = []
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"), \
                mock.patch.object(asr_backends, "_cuda_available", return_value=True):
            result = asr_backends.transcribe_local(
                self.audio, {"model": "fake", "device": "cuda", "compute_type": "float16"},
                "models", on_status=statuses.append)

        self.assertEqual([(c["device"], c["compute_type"]) for c in calls],
                         [("cuda", "float16"), ("cpu", "int8")])
        self.assertEqual(result["meta"]["device_fallback_from"], "cuda")
        self.assertIn("CUDA 初始化失败", result["meta"]["device_fallback_reason"])
        self.assertEqual(result["meta"]["device"], "cpu")
        self.assertTrue(statuses and "回退" in statuses[0])

    def test_status_callback_exception_never_breaks_transcription(self):
        fake, _ = _fake_module([self.segment])

        def explode(message):
            raise RuntimeError("ui exploded")

        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"), \
                mock.patch.object(asr_backends, "_cuda_available", return_value=False):
            result = asr_backends.transcribe_local(
                self.audio, {"model": "fake", "device": "cuda"}, "models",
                on_status=explode)
        self.assertEqual(result["segments"][0]["text"], "第一段")


class HfEndpointTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-hf-")
        self.addCleanup(self.temp.cleanup)
        self.audio = os.path.join(self.temp.name, "audio.16k.wav")
        _write_wav(self.audio)

    def _run(self, conf):
        fake, _ = _fake_module([_FakeSegment(0.0, 1.0, "第一段")])
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"):
            asr_backends.transcribe_local(self.audio, conf, "models")

    def test_configured_endpoint_is_applied(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self._run({"model": "hf-a", "device": "cpu",
                       "hf_endpoint": "https://mirror.example.com"})
            self.assertEqual(os.environ.get("HF_ENDPOINT"), "https://mirror.example.com")

    def test_no_endpoint_does_not_force_mirror(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self._run({"model": "hf-b", "device": "cpu"})
            self.assertNotIn("HF_ENDPOINT", os.environ)

    def test_existing_environment_endpoint_is_kept(self):
        with mock.patch.dict(os.environ, {"HF_ENDPOINT": "https://env.example.com"},
                             clear=True):
            self._run({"model": "hf-c", "device": "cpu"})
            self.assertEqual(os.environ.get("HF_ENDPOINT"), "https://env.example.com")


class WordSegmentTest(unittest.TestCase):
    def test_pause_breaks_with_accurate_timestamps(self):
        # 段长达到最小段长后，停顿处断刀，时间戳取词真实时刻。
        words = [{"word": "甲" * 25, "start": 0.0, "end": 1.0},
                 {"word": "乙" * 8, "start": 2.5, "end": 3.5}]
        parts = asr_backends.segment_by_words(words, max_chars=80, pause_gap=0.6)
        self.assertEqual(len(parts), 2)
        self.assertEqual(parts[0], {"start": 0.0, "end": 1.0, "text": "甲" * 25})
        self.assertEqual(parts[1], {"start": 2.5, "end": 3.5, "text": "乙" * 8})

    def test_char_budget_breaks(self):
        words = [{"word": "甲" * 10, "start": float(i), "end": float(i + 1)}
                 for i in range(6)]
        parts = asr_backends.segment_by_words(words, max_chars=25, pause_gap=5.0)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(p["text"]) <= 25 for p in parts))
        self.assertEqual("".join(p["text"] for p in parts), "甲" * 60)

    def test_sentence_punctuation_breaks(self):
        # 句长达到最小段长后，句末标点处断刀（短句会先合并）。
        s1 = "第一句话的内容相当长包含了非常多的细节信息。"
        s2 = "第二句话的内容同样很长也包含了许多细节信息！"
        s3 = "第三句话的内容依旧很长细节信息也非常丰富？"
        words = [{"word": s1, "start": 0.0, "end": 2.0},
                 {"word": s2, "start": 2.0, "end": 4.0},
                 {"word": s3, "start": 4.0, "end": 6.0}]
        parts = asr_backends.segment_by_words(words, max_chars=80, pause_gap=5.0)
        self.assertEqual([p["text"] for p in parts], [s1, s2, s3])
        self.assertEqual(parts[0]["end"], 2.0)
        self.assertEqual(parts[1]["start"], 2.0)

    def test_break_prefers_word_boundary_not_mid_word(self):
        # 长连读中文超预算时应在分词词边界断，不把「结果」切成「结」「果」。
        text = ("如果没有Orca的话那么多Agent它共用一个目录而且状态不透明"
                "依赖靠顺序记忆结果难以比较")
        words = [{"word": ch, "start": i * 0.2, "end": (i + 1) * 0.2}
                 for i, ch in enumerate(text)]
        parts = asr_backends.segment_by_words(words, max_chars=40, pause_gap=5.0)
        self.assertEqual("".join(p["text"] for p in parts), text)
        for before, after in zip(parts, parts[1:]):
            self.assertFalse(before["text"].endswith("结")
                             and after["text"].startswith("果"),
                             "「结果」被切到两段：%r | %r" % (before["text"], after["text"]))

    def test_decimal_word_stays_intact(self):
        words = [{"word": "拿了", "start": 0.0, "end": 0.5},
                 {"word": "77.0", "start": 0.5, "end": 1.0},
                 {"word": "分", "start": 1.0, "end": 1.5}]
        parts = asr_backends.segment_by_words(words, max_chars=80, pause_gap=5.0)
        self.assertEqual("".join(p["text"] for p in parts), "拿了77.0分")
        for before, after in zip(parts, parts[1:]):
            self.assertFalse(before["text"].endswith(".") and after["text"][:1].isdigit())

    def test_timestamps_use_real_word_times_not_char_ratio(self):
        # 第一词很长但说得快，第二词短但说得慢：时间戳必须取词的真实时刻。
        words = [{"word": "甲" * 30, "start": 0.0, "end": 1.0},
                 {"word": "乙", "start": 1.0, "end": 9.0}]
        parts = asr_backends.segment_by_words(words, max_chars=80, pause_gap=5.0)
        self.assertEqual(len(parts), 1)
        self.assertEqual(parts[0]["start"], 0.0)
        self.assertEqual(parts[0]["end"], 9.0)

    def test_merge_never_exceeds_char_budget(self):
        # 极小尾段并入前段时不得突破字符预算（旧实现会把 3 字尾并进 18 字头成 21 字）。
        words = [{"word": "甲", "start": i * 0.2, "end": (i + 1) * 0.2}
                 for i in range(21)]
        parts = asr_backends.segment_by_words(words, max_chars=20,
                                              max_duration=15.0, pause_gap=5.0)
        self.assertEqual("".join(p["text"] for p in parts), "甲" * 21)
        self.assertTrue(all(len(p["text"]) <= 20 for p in parts),
                        [len(p["text"]) for p in parts])

    def test_merge_never_absorbs_stretched_word(self):
        # 末词时间戳被拉长（跨静音）时，合并不得把它吞进前段而继承超时长尾。
        words = [{"word": "甲", "start": i * 0.2, "end": (i + 1) * 0.2}
                 for i in range(28)]
        words.append({"word": "乙", "start": 5.6, "end": 30.0})
        words.append({"word": "丙", "start": 30.02, "end": 30.2})
        parts = asr_backends.segment_by_words(words, max_chars=40,
                                              max_duration=7.0, pause_gap=0.6)
        self.assertEqual("".join(p["text"] for p in parts), "甲" * 28 + "乙丙")
        stretched = next(p for p in parts if "乙" in p["text"])
        self.assertLess(len(stretched["text"]), 10,
                        "拉长词被合并进长前段：%r" % stretched["text"])

    def test_overlapping_parts_are_clamped(self):
        # 相邻词时间戳交错时，前段 end 须钳到后段 start，避免字幕重叠。
        words = [{"word": "甲", "start": i * 0.2, "end": (i + 1) * 0.2}
                 for i in range(20)]
        words[17]["end"] = 4.0
        words.append({"word": "乙", "start": 3.8, "end": 4.5})
        parts = asr_backends.segment_by_words(words, max_chars=20,
                                              max_duration=15.0, pause_gap=5.0)
        for a, b in zip(parts, parts[1:]):
            self.assertLessEqual(a["end"], b["start"] + 1e-6,
                                 "重叠：%r -> %r" % (a, b))

    def test_repair_moves_orphaned_chinese_and_ascii_leading_chars_across_pauses(self):
        # 复现真实视频问题：Whisper 错位把「下」「C」吸附到停顿前，断句后应自动归位成「下载」「Comfy」。
        w1 = [{"word": ch, "start": i * 0.2, "end": (i + 1) * 0.2}
              for i, ch in enumerate("浏览器插件在视频页直接提交当前视频下")]
        w2 = [{"word": ch, "start": 5.6 + i * 0.2, "end": 5.8 + i * 0.2}
              for i, ch in enumerate("载完成后自动播放任务状态就在左侧列表里")]
        parts = asr_backends.segment_by_words(w1 + w2, max_chars=40, pause_gap=0.6)
        self.assertEqual(len(parts), 2)
        self.assertTrue(parts[0]["text"].endswith("当前视频"), parts)
        self.assertTrue(parts[1]["text"].startswith("下载完成后"), parts)
        self.assertGreaterEqual(parts[1]["start"], 5.0, "归位孤字不应把下句起始时间拉早几秒")

        e1 = [{"word": ch, "start": i * 0.2, "end": (i + 1) * 0.2}
              for i, ch in enumerate("包极快从此告别装一个炸全家")] + [
              {"word": "C", "start": 2.8, "end": 3.0}]
        e2 = [{"word": "omfy", "start": 7.5, "end": 7.9},
              {"word": " UI玩家最爽的来了", "start": 7.9, "end": 9.0}]
        eparts = asr_backends.segment_by_words(e1 + e2, max_chars=40, pause_gap=0.6)
        self.assertEqual(len(eparts), 2)
        self.assertFalse(eparts[0]["text"].endswith("C"), eparts)
        self.assertTrue(eparts[1]["text"].startswith("Comfy"), eparts)

    def test_sentence_end_punctuation_preferred_over_early_comma(self):
        # 14 字处遇到逗号不应过早碎切，应继续等到完整句末标点再断。
        words = [
            {"word": "在设置里可以改画质和字幕语言，", "start": 0.0, "end": 2.0},
            {"word": "然后切到画面转写查看结果。", "start": 2.0, "end": 4.0},
            {"word": "下一句从这里重新开始。", "start": 4.0, "end": 6.0},
        ]
        parts = asr_backends.segment_by_words(words, max_chars=40, pause_gap=5.0)
        self.assertEqual(len(parts), 2)
        self.assertEqual(parts[0]["text"], "在设置里可以改画质和字幕语言，然后切到画面转写查看结果。")
        self.assertEqual(parts[1]["text"], "下一句从这里重新开始。")


class RefineSegmentsTest(unittest.TestCase):
    def test_short_segment_is_unchanged(self):
        segments = [{"start": 0.0, "end": 5.0, "text": "短句。", "speaker": "1"}]
        refined = asr_backends.refine_segments(segments, max_chars=80)
        self.assertEqual(len(refined), 1)
        self.assertEqual(refined[0], segments[0])

    def test_long_segment_splits_on_sentence_endings_with_proportional_time(self):
        text = "第一句话比较长。第二句话也比较长！第三句话同样很长？"
        segments = [{"start": 10.0, "end": 40.0, "text": text, "speaker": "2"}]
        refined = asr_backends.refine_segments(segments, max_chars=10)
        self.assertGreater(len(refined), 1)
        self.assertEqual("".join(item["text"] for item in refined), text)
        self.assertEqual(refined[0]["start"], 10.0)
        self.assertEqual(refined[-1]["end"], 40.0)
        for before, after in zip(refined, refined[1:]):
            self.assertLessEqual(before["end"], after["start"] + 0.001)
        self.assertTrue(all(item["speaker"] == "2" for item in refined))

    def test_hard_split_when_single_sentence_exceeds_budget(self):
        text = "甲" * 25
        refined = asr_backends.refine_segments(
            [{"start": 0.0, "end": 25.0, "text": text}], max_chars=10)
        self.assertEqual("".join(item["text"] for item in refined), text)
        self.assertTrue(all(len(item["text"]) <= 10 for item in refined))

    def test_decimal_and_version_numbers_not_split_across_segments(self):
        # 真实输出里「77.0分」「Terminal Bench 4.0」「V4.1」被英文句点拆成两段。
        text = "拿了77.0分这些模型都压住了Terminal Bench 4.0考的是全流程DeepSeek V4.1技术报告写过" * 3
        refined = asr_backends.refine_segments(
            [{"start": 0.0, "end": 60.0, "text": text}], max_chars=80)
        self.assertEqual("".join(item["text"] for item in refined), text)
        for before, after in zip(refined, refined[1:]):
            self.assertFalse(
                before["text"].endswith(".") and after["text"][:1].isdigit(),
                "小数/版本号的点不得被当作句末拆开：%r | %r" % (before["text"], after["text"]))

    def test_split_balances_parts_without_tiny_leftover(self):
        # 167 字无标点：旧逻辑贪心切成 80+80+7，留下极小尾巴；均衡拆分应近似等长。
        text = "字" * 167
        refined = asr_backends.refine_segments(
            [{"start": 0.0, "end": 30.0, "text": text}], max_chars=80)
        self.assertEqual("".join(item["text"] for item in refined), text)
        lens = [len(item["text"]) for item in refined]
        self.assertTrue(all(length <= 80 for length in lens))
        self.assertGreaterEqual(min(lens), 40, "不得产生极小尾巴片段")
        self.assertLessEqual(max(lens) - min(lens), 20, "各段长度应均衡")

    def test_split_switch_can_be_disabled(self):
        temp = tempfile.TemporaryDirectory(prefix="video-asr-split-")
        self.addCleanup(temp.cleanup)
        audio = os.path.join(temp.name, "audio.16k.wav")
        _write_wav(audio)
        fake, _ = _fake_module([_FakeSegment(0.0, 30.0, "第一句话比较长。第二句话也比较长！")])
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"):
            result = asr_backends.transcribe_local(
                audio, {"model": "fake", "device": "cpu", "split_long_segments": False,
                        "max_segment_chars": 5}, "models")
        self.assertEqual(len(result["segments"]), 1)
        self.assertFalse(result["meta"]["split_long_segments"])


class HotwordThreeLayerTest(unittest.TestCase):
    def test_is_dirty_term_and_parse_terms_clean_urls_licenses_and_parse_pairs(self):
        raw = [
            "Claude Code",
            "https://firecrawl.dev",
            "http://127.0.0.1.7801",
            "https://space.bilibili.com/386992101",
            "CC BY-NC-SA 4.0",
            "BY-NC-SA",
            "C:\\Users\\demo\\file.txt",
            "123456",
            "a",
            "# comment line",
            "这是一个超过四十个字的超长无意义整句热词条目不应该被放进热词表里去污染模型解码和提示词质量",
            "Cano => Kano",
            "抽正 => 抽帧",
            "visa => Visa",
            "Kano => Kano",
            "DeepSeek",
        ]
        plain, rules = asr_backends.parse_terms(raw)
        self.assertEqual(plain, ["Claude Code", "Kano", "抽帧", "Visa", "DeepSeek"])
        self.assertIn(("Cano", "Kano"), rules)
        self.assertIn(("抽正", "抽帧"), rules)
        self.assertIn(("visa", "Visa"), rules)
        self.assertNotIn(("Kano", "Kano"), rules)

    def test_select_prompt_terms_scopes_to_video_context(self):
        pool = ["Claude Code", "Matt Pocock", "MyGO", "DeepSeek", "Kano", "ComfyUI"]
        visa_ctx = "Visa是什么？不存钱，不放贷，凭什么躺着赚钱？\n聊聊国际卡组织商业模式"
        chosen_visa = asr_backends.select_prompt_terms(pool, video_context=visa_ctx)
        self.assertEqual(chosen_visa, ["Visa"])
        self.assertNotIn("Claude Code", chosen_visa)
        self.assertNotIn("Matt Pocock", chosen_visa)

        kano_ctx = "【AI绘画】绘世全新升级！Kano启动器正式发布！一键安装ComfyUI"
        chosen_kano = asr_backends.select_prompt_terms(pool, video_context=kano_ctx)
        self.assertIn("Kano", chosen_kano)
        self.assertIn("ComfyUI", chosen_kano)
        self.assertNotIn("Matt Pocock", chosen_kano)
        self.assertNotIn("MyGO", chosen_kano)

    def test_apply_term_corrections_exact_and_camel_case_without_collateral_damage(self):
        plain = ["ComfyUI", "DeepSeek", "Visa", "key", "env"]
        rules = [("Cano", "Kano"), ("抽正", "抽帧")]
        text = "使用 Cano 启动器打开 comfy ui 和 deepseek，用 VISA 付款，按场景抽正，别误伤 Volcano。"
        fixed = asr_backends.apply_term_corrections(text, plain, rules)
        self.assertEqual(
            fixed,
            "使用 Kano 启动器打开 ComfyUI 和 DeepSeek，用 Visa 付款，按场景抽帧，别误伤 Volcano。",
        )

    def test_transcribe_local_and_doubao_apply_scoped_prompt_and_post_correction(self):
        temp = tempfile.TemporaryDirectory(prefix="video-asr-terms-")
        self.addCleanup(temp.cleanup)
        audio = os.path.join(temp.name, "audio.16k.wav")
        _write_wav(audio)
        terms_file = os.path.join(temp.name, "terms.txt")
        with open(terms_file, "w", encoding="utf-8") as f:
            f.write("\n".join([
                "Claude Code",
                "Matt Pocock",
                "https://firecrawl.dev",
                "ComfyUI",
                "Cano => Kano",
                "抽正 => 抽帧",
            ]) + "\n")

        fake, _ = _fake_module([
            _FakeSegment(0.0, 4.0, "今天试试 Cano 启动器和 comfy ui，以及按场景抽正和 VISA 支付。")
        ])
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"):
            result = asr_backends.transcribe_local(
                audio,
                {
                    "model": "fake",
                    "device": "cpu",
                    "term_file": terms_file,
                    "video_context": "Visa 是什么？不存钱不放贷",
                },
                "models",
            )
        prompt = result["meta"]["initial_prompt"]
        self.assertIn("Visa", prompt)
        self.assertNotIn("Claude Code", prompt)
        self.assertNotIn("Matt Pocock", prompt)
        self.assertNotIn("firecrawl.dev", prompt)
        self.assertTrue(prompt.endswith(asr_backends._DEFAULT_ZH_PUNCT_PROMPT))
        self.assertEqual(
            result["segments"][0]["text"],
            "今天试试 Kano 启动器和 ComfyUI，以及按场景抽帧和 Visa 支付。",
        )

        # 云端 doubao 后端同样享受事后确定性纠错
        doubao_res = {
            "backend": "doubao",
            "model": "bigmodel",
            "language": "zh",
            "duration": 4.0,
            "elapsed": 0.5,
            "meta": {},
            "segments": [{"start": 0.0, "end": 4.0, "text": "用 Cano 跑 comfy ui 按场景抽正"}],
        }
        with mock.patch.object(asr_backends, "transcribe_doubao", return_value=doubao_res):
            cloud_out = asr_backends.transcribe(
                audio,
                {
                    "backend": "doubao",
                    "doubao": {"api_key": "k"},
                    "local": {"term_file": terms_file, "video_context": "测试"},
                },
                "models",
                effective_backend="doubao",
            )
        self.assertEqual(cloud_out["segments"][0]["text"], "用 Kano 跑 ComfyUI 按场景抽帧")

    def test_llm_summary_prompt_injects_only_matched_user_glossary(self):
        import db
        import llm_summary
        import runtime_paths

        temp = tempfile.TemporaryDirectory(prefix="video-summary-terms-")
        self.addCleanup(temp.cleanup)
        tpath = os.path.join(temp.name, "terms.txt")
        with open(tpath, "w", encoding="utf-8") as f:
            f.write("\n".join([
                "DeepSeek",
                "MCP",
                "MyGO",
                "https://firecrawl.dev",
                "Cano => Kano",
            ]) + "\n")
        tl = {
            "video": {"title": "DeepSeek 与 Kano 实战", "description": "", "duration": 60},
            "segments": [{"start": 0.0, "end": 5.0, "text": "今天介绍 DeepSeek 和 MCP 以及 Cano 启动器。"}],
            "ocr": [],
            "visual": [],
            "entities": [],
        }
        with mock.patch.object(runtime_paths, "terms_path", return_value=tpath), \
                mock.patch.object(db, "DB_PATH", os.path.join(temp.name, "empty.db")), \
                mock.patch.object(db, "get_timeline", return_value=tl), \
                mock.patch.object(db, "get", return_value=tl["video"]), \
                mock.patch.object(db, "get_setting", return_value=False):
            prompt, _ = llm_summary._build_prompt("v1")
        self.assertIn("【用户术语拼写参考", prompt)
        self.assertIn("DeepSeek", prompt)
        self.assertIn("MCP", prompt)
        self.assertIn("Cano→Kano", prompt)
        self.assertNotIn("MyGO", prompt)
        self.assertNotIn("firecrawl.dev", prompt)


if __name__ == "__main__":
    unittest.main()
