# -*- coding: utf-8 -*-
"""转写设备适配层：设置项、CUDA 探测与 auto/cpu/cuda 决策矩阵。

全部离线：ctranslate2 / faster-whisper / DLL 加载均以替身或临时 WAV 验证，
不加载真实模型、不跑 GPU 转写、不联网。
"""
import os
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
import db
import env_check
import main


# ---------------------------------------------------------------- 替身
class _Seg:
    def __init__(self, start, end, text):
        self.start, self.end, self.text = start, end, text


class _Info:
    duration = 1.0
    language = "zh"


class _Model:
    def __init__(self, fail_first=False):
        self.fail_first = fail_first
        self.calls = 0

    def transcribe(self, audio, **kwargs):
        self.calls += 1
        if self.fail_first and self.calls == 1:
            raise RuntimeError("decode failed")
        return iter([_Seg(0.0, 1.0, "成功")]), _Info()


def _write_wav(path):
    with wave.open(path, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"\x00\x00" * 1600)


def _probe(available, reason="", compute="float16"):
    return {"available": available, "reason": reason,
            "device": "cuda" if available else "cpu",
            "compute": compute if available else "int8"}


class _SettingsBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-device-")
        self.addCleanup(self.temp.cleanup)
        self.old_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(self.temp.name, "data", "app.db")
        self.addCleanup(self._restore)
        db.init()

    def _restore(self):
        db.DB_PATH = self.old_db_path


class AsrDeviceSettingTest(_SettingsBase):
    def test_default_is_auto(self):
        self.assertEqual(db.DEFAULT_SETTINGS["asr_device"], "auto")
        self.assertEqual(db.get_settings()["asr_device"], "auto")
        self.assertEqual(db.get_setting("asr_device"), "auto")

    def test_valid_values_persist(self):
        for value in ("auto", "cpu", "cuda"):
            with self.subTest(value=value):
                saved = main.put_settings(main.SettingsReq(
                    values={"asr_device": value}))
                self.assertEqual(saved["asr_device"], value)
                self.assertEqual(db.get_setting("asr_device"), value)

    def test_invalid_values_rejected_and_not_persisted(self):
        for value in ("gpu", "CUDA", "nvidia", "", "auto "):
            with self.subTest(value=value):
                with self.assertRaises(main.HTTPException) as ctx:
                    main._validate_settings({"asr_device": value})
                self.assertEqual(ctx.exception.status_code, 400)
                with self.assertRaises(main.HTTPException):
                    main.put_settings(main.SettingsReq(values={"asr_device": value}))
                self.assertEqual(db.get_setting("asr_device"), "auto")

    def test_wrong_types_rejected(self):
        for value in (1, True, None, ["cuda"]):
            with self.subTest(value=value):
                with self.assertRaises(main.HTTPException) as ctx:
                    main._validate_settings({"asr_device": value})
                self.assertEqual(ctx.exception.status_code, 400)


class SavedSettingTranscribeTest(_SettingsBase):
    """真实设置经 transcribe 注入本地配置，覆盖 config.json 的旧 device。"""

    def test_saved_cpu_setting_wins_over_config_device(self):
        main.put_settings(main.SettingsReq(values={"asr_device": "cpu"}))
        constructed = []

        def factory(name, device, compute_type, download_root):
            constructed.append((device, compute_type))
            return _Model()

        fake = types.ModuleType("faster_whisper")
        fake.WhisperModel = factory
        self.audio = os.path.join(self.temp.name, "a.wav")
        _write_wav(self.audio)
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"), \
                mock.patch.object(asr_backends, "probe_cuda",
                                  side_effect=AssertionError("cpu 不应探测 GPU")):
            asr_backends.transcribe(
                self.audio, {"backend": "local",
                             "local": {"model": "fake", "device": "cuda"}},
                "models")
        self.assertEqual(constructed, [("cpu", "int8")],
                         "已保存的 asr_device=cpu 必须覆盖 config.json 的 device")


class CudaProbeTest(unittest.TestCase):
    def test_no_device(self):
        with mock.patch.object(asr_backends, "_cuda_device_count", return_value=0):
            probe = asr_backends.probe_cuda()
        self.assertFalse(probe["available"])
        self.assertEqual(probe["device"], "cpu")
        self.assertEqual(probe["compute"], "int8")
        self.assertIn("未检测到", probe["reason"])

    def test_missing_libraries(self):
        with mock.patch.object(asr_backends, "_cuda_device_count", return_value=1), \
                mock.patch.object(asr_backends, "_cuda_libraries_status",
                                  return_value=(False, ["cuBLAS", "cuDNN"])):
            probe = asr_backends.probe_cuda()
        self.assertFalse(probe["available"])
        self.assertIn("运行库", probe["reason"])
        self.assertIn("cuBLAS", probe["reason"])

    def test_compute_types_unavailable(self):
        with mock.patch.object(asr_backends, "_cuda_device_count", return_value=1), \
                mock.patch.object(asr_backends, "_cuda_libraries_status",
                                  return_value=(True, [])), \
                mock.patch.object(asr_backends, "_cuda_compute_types", return_value=set()):
            probe = asr_backends.probe_cuda()
        self.assertFalse(probe["available"])
        self.assertIn("计算类型", probe["reason"])

    def test_available_prefers_float16(self):
        with mock.patch.object(asr_backends, "_cuda_device_count", return_value=1), \
                mock.patch.object(asr_backends, "_cuda_libraries_status",
                                  return_value=(True, [])), \
                mock.patch.object(asr_backends, "_cuda_compute_types",
                                  return_value={"float16", "int8"}):
            probe = asr_backends.probe_cuda()
        self.assertTrue(probe["available"])
        self.assertEqual(probe["device"], "cuda")
        self.assertEqual(probe["compute"], "float16")
        self.assertEqual(probe["reason"], "")

    def test_ctranslate2_missing_is_reported(self):
        with mock.patch.object(asr_backends, "_cuda_device_count",
                               side_effect=ImportError("no ctranslate2")):
            probe = asr_backends.probe_cuda()
        self.assertFalse(probe["available"])
        self.assertIn("ctranslate2", probe["reason"])


class EnvGpuStatusTest(unittest.TestCase):
    def _gpu(self, count, setting="auto", libraries=(True, []),
             name="NVIDIA GeForce RTX 4090"):
        with mock.patch.object(env_check, "_cuda_device_count", return_value=count), \
                mock.patch.object(env_check, "_cuda_libraries_status",
                                  return_value=libraries), \
                mock.patch.object(env_check, "_asr_device_setting",
                                  return_value=setting), \
                mock.patch.object(env_check, "_gpu_device_name",
                                  return_value=name):
            return env_check._check_gpu()

    def test_auto_with_gpu_is_green_and_uses_cuda(self):
        gpu = self._gpu(1)
        self.assertTrue(gpu["cuda_available"])
        self.assertEqual(gpu["requested_device"], "auto")
        self.assertEqual(gpu["effective_device"], "cuda")
        self.assertEqual(gpu["effective_compute"], "float16")
        self.assertEqual(gpu["status"], "ok")
        self.assertTrue(gpu["usable"])

    def test_auto_without_gpu_is_yellow_and_uses_cpu(self):
        gpu = self._gpu(0)
        self.assertFalse(gpu["cuda_available"])
        self.assertEqual(gpu["effective_device"], "cpu")
        self.assertEqual(gpu["effective_compute"], "int8")
        self.assertEqual(gpu["status"], "warn")
        self.assertIn("未检测到", gpu["fallback_reason"])

    def test_auto_with_missing_libraries_reports_reason(self):
        gpu = self._gpu(1, libraries=(False, ["cuBLAS"]))
        self.assertFalse(gpu["cuda_available"])
        self.assertEqual(gpu["effective_device"], "cpu")
        self.assertEqual(gpu["status"], "warn")
        self.assertIn("cuBLAS", gpu["fallback_reason"])

    def test_forced_cuda_unavailable_is_red(self):
        gpu = self._gpu(0, setting="cuda")
        self.assertEqual(gpu["requested_device"], "cuda")
        self.assertFalse(gpu["usable"])
        self.assertEqual(gpu["status"], "error")
        self.assertIn("强制", gpu["fallback_reason"])

    def test_explicit_cpu_is_green_and_uses_cpu(self):
        gpu = self._gpu(1, setting="cpu")
        self.assertEqual(gpu["requested_device"], "cpu")
        self.assertEqual(gpu["effective_device"], "cpu")
        self.assertEqual(gpu["status"], "ok")
        self.assertTrue(gpu["usable"])


class TranscribeDeviceMatrixTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-matrix-")
        self.addCleanup(self.temp.cleanup)
        self.audio = os.path.join(self.temp.name, "a.wav")
        _write_wav(self.audio)

    def _run(self, conf, probe, model=None):
        constructed = []

        def factory(name, device, compute_type, download_root):
            constructed.append((device, compute_type))
            return model or _Model()

        fake = types.ModuleType("faster_whisper")
        fake.WhisperModel = factory
        statuses = []
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"), \
                mock.patch.object(asr_backends, "probe_cuda", return_value=probe):
            result = asr_backends.transcribe_local(
                self.audio, dict({"model": "fake"}, **conf), "models",
                on_status=statuses.append)
        return result, constructed, statuses

    def test_auto_without_gpu_uses_cpu_and_reports_reason(self):
        probe = _probe(False, "未检测到可用的 NVIDIA CUDA 设备")
        result, constructed, statuses = self._run({"asr_device": "auto"}, probe)
        self.assertEqual(constructed, [("cpu", "int8")])
        self.assertEqual(result["meta"]["device"], "cpu")
        self.assertEqual(result["meta"]["device_fallback_from"], "cuda")
        self.assertIn("未检测到", result["meta"]["device_fallback_reason"])
        self.assertTrue(any("CPU" in text for text in statuses))

    def test_auto_with_missing_libraries_uses_cpu_with_reason(self):
        probe = _probe(False, "CUDA 运行库缺失：cuBLAS")
        result, constructed, _ = self._run({"asr_device": "auto"}, probe)
        self.assertEqual(constructed, [("cpu", "int8")])
        self.assertIn("运行库", result["meta"]["device_fallback_reason"])

    def test_auto_with_gpu_uses_cuda(self):
        result, constructed, _ = self._run({"asr_device": "auto"}, _probe(True))
        self.assertEqual(constructed, [("cuda", "float16")])
        self.assertEqual(result["meta"]["device"], "cuda")
        self.assertNotIn("device_fallback_from", result["meta"])

    def test_forced_cuda_unavailable_raises_clear_error(self):
        probe = _probe(False, "CUDA 运行库缺失：cuDNN")
        with self.assertRaises(asr_backends.ASRConfigError) as ctx:
            self._run({"asr_device": "cuda"}, probe)
        message = str(ctx.exception)
        self.assertIn("GPU", message)
        self.assertIn("cuDNN", message)
        self.assertIn("auto", message)

    def test_forced_cpu_does_not_probe_gpu(self):
        fake = types.ModuleType("faster_whisper")
        constructed = []
        fake.WhisperModel = lambda name, device, compute_type, download_root: (
            constructed.append((device, compute_type)) or _Model())
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"), \
                mock.patch.object(asr_backends, "probe_cuda",
                                  side_effect=AssertionError("不应探测 GPU")):
            asr_backends.transcribe_local(
                self.audio,
                {"model": "fake", "asr_device": "cpu", "compute_type": "float16"},
                "models")
        self.assertEqual(constructed, [("cpu", "int8")],
                         "强制 CPU 时不能沿用 config 的 float16")

    def test_forced_cuda_load_failure_does_not_silently_fall_back(self):
        calls = []

        def factory(name, device, compute_type, download_root):
            calls.append((device, compute_type))
            raise RuntimeError("CUDA driver not found")

        fake = types.ModuleType("faster_whisper")
        fake.WhisperModel = factory
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"), \
                mock.patch.object(asr_backends, "probe_cuda",
                                  return_value=_probe(True)):
            with self.assertRaises(asr_backends.ASRConfigError) as ctx:
                asr_backends.transcribe_local(
                    self.audio, {"model": "fake", "asr_device": "cuda"}, "models")
        self.assertEqual(calls, [("cuda", "float16")],
                         "强制 cuda 时加载失败不得悄悄改用 CPU")
        self.assertIn("GPU", str(ctx.exception))

    def test_auto_decode_failure_retries_cpu_and_succeeds(self):
        model = _Model(fail_first=True)
        result, constructed, statuses = self._run(
            {"asr_device": "auto"}, _probe(True), model=model)
        self.assertEqual(constructed, [("cuda", "float16"), ("cpu", "int8")])
        self.assertEqual(result["segments"][0]["text"], "成功")
        self.assertEqual(result["meta"]["device"], "cpu")
        self.assertEqual(result["meta"]["device_fallback_from"], "cuda")
        self.assertTrue(any("回退" in text for text in statuses))

    def test_transcribe_injects_saved_setting(self):
        constructed = []

        def factory(name, device, compute_type, download_root):
            constructed.append((device, compute_type))
            return _Model()

        fake = types.ModuleType("faster_whisper")
        fake.WhisperModel = factory
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"), \
                mock.patch.object(asr_backends, "_read_device_setting",
                                  return_value="cpu"), \
                mock.patch.object(asr_backends, "probe_cuda",
                                  side_effect=AssertionError("cpu 不应探测 GPU")):
            asr_backends.transcribe(
                self.audio, {"backend": "local",
                             "local": {"model": "fake", "device": "cuda"}},
                "models")
        self.assertEqual(constructed, [("cpu", "int8")])

    def test_legacy_device_cuda_unavailable_still_falls_back(self):
        model = _Model()
        constructed = []

        def factory(name, device, compute_type, download_root):
            constructed.append((device, compute_type))
            return model

        fake = types.ModuleType("faster_whisper")
        fake.WhisperModel = factory
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"), \
                mock.patch.object(asr_backends, "_cuda_available",
                                  return_value=False):
            result = asr_backends.transcribe_local(
                self.audio,
                {"model": "fake", "device": "cuda", "compute_type": "float16"},
                "models")
        self.assertEqual(constructed, [("cpu", "int8")])
        self.assertEqual(result["meta"]["device_fallback_from"], "cuda")


class CudaLibraryPathTest(unittest.TestCase):
    """冻结态 CUDA 运行库搜索路径：purelib 冻结后失效，必须回退 _MEIPASS。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-cudadll-")
        self.addCleanup(self.temp.cleanup)
        self.base = self.temp.name
        os.makedirs(os.path.join(self.base, "nvidia", "cublas", "bin"))
        os.makedirs(os.path.join(self.base, "nvidia", "cudnn", "bin"))
        os.makedirs(os.path.join(self.base, "ctranslate2"))

    def test_source_mode_uses_purelib(self):
        import sysconfig
        with mock.patch.object(sys, "frozen", False, create=True):
            self.assertEqual(asr_backends._runtime_lib_base(),
                             sysconfig.get_paths()["purelib"])

    def test_frozen_mode_uses_meipass(self):
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "_MEIPASS", self.base, create=True):
            self.assertEqual(asr_backends._runtime_lib_base(), self.base)
            dirs = asr_backends._cuda_library_dirs()
        self.assertIn(os.path.join(self.base, "nvidia", "cublas", "bin"), dirs)
        self.assertIn(os.path.join(self.base, "nvidia", "cudnn", "bin"), dirs)
        self.assertIn(os.path.join(self.base, "ctranslate2"), dirs)

    def test_frozen_setup_registers_nvidia_bin_dirs(self):
        added = []
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "_MEIPASS", self.base, create=True), \
                mock.patch.dict(os.environ), \
                mock.patch.object(os, "add_dll_directory",
                                  side_effect=lambda p: added.append(p)):
            asr_backends._setup_cuda_dlls()
            path_dirs = os.environ["PATH"].split(os.pathsep)
        cublas = os.path.join(self.base, "nvidia", "cublas", "bin")
        cudnn = os.path.join(self.base, "nvidia", "cudnn", "bin")
        self.assertIn(cublas, added)
        self.assertIn(cudnn, added)
        self.assertIn(cublas, path_dirs)
        self.assertIn(cudnn, path_dirs)

    def test_setup_cuda_dlls_is_idempotent_and_never_bloats_path(self):
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "_MEIPASS", self.base, create=True), \
                mock.patch.dict(os.environ), \
                mock.patch.object(os, "add_dll_directory"):
            asr_backends._setup_cuda_dlls()
            len_after_first = len(os.environ["PATH"])
            for _ in range(50):
                asr_backends._setup_cuda_dlls()
            len_after_many = len(os.environ["PATH"])
        self.assertEqual(len_after_many, len_after_first)


if __name__ == "__main__":
    unittest.main()
