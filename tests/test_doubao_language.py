# -*- coding: utf-8 -*-
"""豆包录音文件识别语言字段回归：官方 25 语种、自动识别与默认行为。

全部离线：只替换 _post 并检查提交 payload，不访问火山引擎。
"""
import base64
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

from fastapi import HTTPException

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import asr_backends
import asr_config
import db
import main

OFFICIAL_LANGUAGES = (
    "zh-CN", "en-US", "ja-JP", "id-ID", "es-MX", "pt-BR", "de-DE", "fr-FR",
    "ko-KR", "fil-PH", "ms-MY", "th-TH", "ar-SA", "it-IT", "bn-BD", "el-GR",
    "nl-NL", "ru-RU", "tr-TR", "vi-VN", "pl-PL", "ro-RO", "ne-NP", "uk-UA",
    "yue-CN",
)


class _DoubaoPayloadTestBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-doubao-lang-")
        self.addCleanup(self.temp.cleanup)
        self.audio = os.path.join(self.temp.name, "audio.wav")
        self.audio_bytes = b"RIFF0000WAVE"
        with open(self.audio, "wb") as file:
            file.write(self.audio_bytes)
        self.audio_b64 = base64.b64encode(self.audio_bytes).decode("ascii")

    def _expected_audio(self):
        return {"data": self.audio_b64, "format": "wav", "rate": 16000,
                "bits": 16, "channel": 1}

    def _expected_request(self):
        return {"model_name": "bigmodel", "enable_speaker_info": False,
                "show_utterances": True, "ssd_version": "300",
                "enable_itn": True, "enable_punc": True, "enable_ddc": False}

    def _submit_payload(self, **conf_extra):
        conf = {"api_key": "test-key", "poll_interval": 2, "timeout_sec": 30}
        conf.update(conf_extra)
        responses = [
            ({"X-Api-Status-Code": asr_backends.OK_CODE}, "{}"),
            ({"X-Api-Status-Code": asr_backends.OK_CODE}, "{}"),
        ]
        with mock.patch.object(asr_backends, "_post",
                               side_effect=responses) as post, \
                mock.patch.object(asr_backends.time, "sleep"):
            asr_backends.transcribe_doubao(self.audio, conf)
        self.assertEqual(post.call_count, 2)
        return post.call_args_list[0].args[1]


class DoubaoLanguagePayloadTest(_DoubaoPayloadTestBase):
    def test_default_missing_language_sends_no_language_field(self):
        payload = self._submit_payload()
        self.assertEqual(payload, {
            "user": {"uid": "video-asr-local"},
            "audio": self._expected_audio(),
            "request": self._expected_request(),
        })
        self.assertNotIn("language", payload["audio"])
        self.assertNotIn("enable_auto_lang", payload["audio"])
        self.assertNotIn("language", payload["request"])

    def test_empty_language_sends_no_language_field(self):
        payload = self._submit_payload(language="")
        self.assertEqual(payload["audio"], self._expected_audio())
        self.assertNotIn("language", payload["request"])

    def test_auto_language_enables_auto_detection_without_language(self):
        payload = self._submit_payload(language="auto")
        expected_audio = self._expected_audio()
        expected_audio["enable_auto_lang"] = True
        self.assertEqual(payload, {
            "user": {"uid": "video-asr-local"},
            "audio": expected_audio,
            "request": self._expected_request(),
        })
        self.assertNotIn("language", payload["audio"])
        self.assertNotIn("language", payload["request"])

    def test_explicit_language_goes_to_audio_language(self):
        for language in ("zh-CN", "en-US", "yue-CN"):
            with self.subTest(language=language):
                payload = self._submit_payload(language=language)
                expected_audio = self._expected_audio()
                expected_audio["language"] = language
                self.assertEqual(payload, {
                    "user": {"uid": "video-asr-local"},
                    "audio": expected_audio,
                    "request": self._expected_request(),
                })
                self.assertNotIn("enable_auto_lang", payload["audio"])
                self.assertNotIn("language", payload["request"])

    def test_request_language_is_never_sent(self):
        for language in ("", "auto", "zh-CN", "yue-CN"):
            with self.subTest(language=language):
                payload = self._submit_payload(language=language)
                self.assertNotIn("language", payload["request"])


class DoubaoProbePayloadTest(_DoubaoPayloadTestBase):
    def test_probe_keeps_minimal_payload_and_never_polls(self):
        expected = {
            "user": {"uid": "video-asr-local"},
            "audio": self._expected_audio(),
            "request": {"model_name": "bigmodel", "show_utterances": True},
        }
        for extra in ({}, {"language": "auto"}, {"language": "en-US"}):
            with self.subTest(extra=extra), \
                    mock.patch.object(
                        asr_backends, "_post",
                        return_value=({"X-Api-Status-Code": asr_backends.OK_CODE},
                                      "{}")) as post:
                conf = {"api_key": "test-key"}
                conf.update(extra)
                self.assertTrue(asr_backends.doubao_submit_probe(self.audio, conf))
                post.assert_called_once()
                self.assertEqual(post.call_args.args[1], expected)

    def test_probe_does_not_add_auto_language(self):
        with mock.patch.object(
                asr_backends, "_post",
                return_value=({"X-Api-Status-Code": asr_backends.OK_CODE}, "{}")) as post:
            asr_backends.doubao_submit_probe(self.audio, {"api_key": "k",
                                                          "language": "auto"})
        payload = post.call_args.args[1]
        self.assertNotIn("enable_auto_lang", payload["audio"])
        self.assertNotIn("language", payload["audio"])
        self.assertNotIn("language", payload["request"])


class DoubaoLanguageSettingTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-doubao-setting-")
        self.addCleanup(self.temp.cleanup)
        self.old_path = db.DB_PATH
        db.DB_PATH = os.path.join(self.temp.name, "app.db")
        self.addCleanup(setattr, db, "DB_PATH", self.old_path)
        db.init()

    def test_default_setting_is_empty(self):
        self.assertIn("asr_doubao_language", db.DEFAULT_SETTINGS)
        self.assertEqual(db.DEFAULT_SETTINGS["asr_doubao_language"], "")
        self.assertEqual(db.get_setting("asr_doubao_language"), "")

    def test_backend_language_list_matches_official_25(self):
        self.assertEqual(asr_backends.DOUBAO_LANGUAGES, OFFICIAL_LANGUAGES)
        self.assertEqual(len(asr_backends.DOUBAO_LANGUAGES), 25)

    def test_validation_accepts_empty_auto_and_all_official_codes(self):
        for value in ("", "auto") + OFFICIAL_LANGUAGES:
            with self.subTest(value=value):
                main._validate_settings({"asr_doubao_language": value})

    def test_validation_rejects_unsupported_codes(self):
        for value in ("zh", "en", "zh-cn", "xx-XX", "auto-detect"):
            with self.subTest(value=value):
                with self.assertRaises(HTTPException) as caught:
                    main._validate_settings({"asr_doubao_language": value})
                self.assertEqual(caught.exception.status_code, 400)

    def test_save_roundtrip_keeps_language(self):
        saved = main.put_settings(main.SettingsReq(
            values={"asr_doubao_language": "yue-CN"}))
        self.assertEqual(saved["asr_doubao_language"], "yue-CN")
        self.assertEqual(db.get_setting("asr_doubao_language"), "yue-CN")
        saved = main.put_settings(main.SettingsReq(
            values={"asr_doubao_language": "auto"}))
        self.assertEqual(saved["asr_doubao_language"], "auto")

    def test_resolve_maps_setting_to_doubao_language(self):
        for value in ("auto", "en-US", "yue-CN"):
            with self.subTest(value=value):
                db.save_settings({"asr_doubao_language": value})
                conf = asr_config.resolve(
                    {"asr": {"doubao": {"language": "zh-CN"}}})
                self.assertEqual(conf["doubao"]["language"], value)

    def test_empty_default_does_not_keep_legacy_config_language(self):
        conf = asr_config.resolve(
            {"asr": {"doubao": {"language": "zh-CN"}}})
        self.assertEqual(conf["doubao"]["language"], "")

    def test_language_setting_does_not_touch_local_backend(self):
        conf = asr_config.resolve(
            {"asr": {"local": {}}},
            overrides={"asr_doubao_language": "auto"})
        self.assertNotIn("language", conf["local"])

    def test_draft_test_asr_forwards_language_to_probe(self):
        with mock.patch.object(main.pipeline, "load_config",
                               return_value={"asr": {}}), \
                mock.patch.object(asr_backends, "doubao_submit_probe") as probe:
            result = main.test_asr(main.SettingsReq(values={
                "asr_backend": "doubao",
                "asr_doubao_key": "draft-key",
                "asr_doubao_language": "yue-CN",
            }))
        self.assertTrue(result["ok"], result)
        self.assertEqual(probe.call_args.args[1]["language"], "yue-CN")
        self.assertFalse(db.has_setting("asr_doubao_language"))


if __name__ == "__main__":
    unittest.main()
