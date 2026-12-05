# -*- coding: utf-8 -*-
"""转写阶段 GPU→CPU 回退：解码失败不得直接判任务失败。"""
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import asr_backends
import faster_whisper


class _Seg:
    def __init__(self, start, end, text):
        self.start, self.end, self.text = start, end, text


class _Info:
    duration = 1.0
    language = "zh"


class _Model:
    def __init__(self, fail_first):
        self.fail_first = fail_first
        self.calls = 0

    def transcribe(self, audio, **kwargs):
        self.calls += 1
        if self.fail_first and self.calls == 1:
            raise RuntimeError("The maximum decoding length must be > 0")
        return iter([_Seg(0.0, 1.0, "回退成功")]), _Info()


class TranscribeStageFallbackTests(unittest.TestCase):
    def test_decode_error_falls_back_to_cpu_and_succeeds(self):
        constructed = []

        def factory(name, device, compute_type, download_root):
            model = _Model(fail_first=(device != "cpu"))
            constructed.append((device, compute_type))
            return model

        with tempfile.TemporaryDirectory(prefix="asr-fallback-") as tmp, \
                mock.patch.object(faster_whisper, "WhisperModel", factory), \
                mock.patch.object(asr_backends, "probe_cuda", return_value={
                    "available": True, "reason": "", "device": "cuda",
                    "compute": "float16"}):
            wav = os.path.join(tmp, "a.wav")
            with open(wav, "wb") as file:
                file.write(b"RIFF" + b"\x00" * 64)
            result = asr_backends.transcribe_local(
                wav, {"model": "large-v3-turbo", "asr_device": "auto"}, tmp)

        self.assertEqual(len(result["segments"]), 1)
        self.assertEqual(result["segments"][0]["text"], "回退成功")
        self.assertEqual(constructed, [("cuda", "float16"), ("cpu", "int8")],
                         "auto 先在 GPU 上尝试，解码失败必须回退到 CPU/int8 重试")
        self.assertEqual(result["meta"]["device_fallback_from"], "cuda")
        self.assertIn("转写失败", result["meta"]["device_fallback_reason"])


if __name__ == "__main__":
    unittest.main()