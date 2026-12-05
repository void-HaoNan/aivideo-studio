# -*- coding: utf-8 -*-
"""跨平台 SecretStore 回归：DPAPI 向后兼容 + Keychain/Secret Service 存取。

Windows 上不真正调用 Keychain/secret-tool；用模拟命令验证命令行契约、
前缀格式与“不可用时拒绝明文”的安全底线。
"""
import os
import sys
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import secretbox


def _completed(returncode=0, stdout="", stderr=""):
    return types.SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


class DpapiCompatibilityTest(unittest.TestCase):
    def test_dpapi_prefix_is_preserved(self):
        if not secretbox.available():
            self.skipTest("当前环境没有 DPAPI")
        sealed = secretbox.seal("sk-dpapi-roundtrip")
        self.assertTrue(sealed.startswith(secretbox.DPAPI_PREFIX))
        self.assertEqual(secretbox.unseal(sealed), "sk-dpapi-roundtrip")

    def test_dpapi_ciphertext_is_empty_when_backend_disabled(self):
        with mock.patch.object(secretbox, "available", return_value=False):
            self.assertEqual(secretbox.unseal("dpapi:v1:Zm9v"), "")

    def test_plaintext_is_still_refused_when_no_backend(self):
        store = secretbox.SecretStore()
        with mock.patch.object(secretbox, "available", return_value=False):
            with self.assertRaises(RuntimeError):
                secretbox.seal("sk-secret")
            with self.assertRaises(RuntimeError):
                store.seal("sk-secret")


class KeychainStoreTest(unittest.TestCase):
    def _run(self, returncode=0, stdout="", stderr=""):
        return mock.Mock(return_value=_completed(returncode, stdout, stderr))

    def test_keychain_roundtrip_keeps_password_out_of_argv(self):
        calls = []
        stored = {}

        def fake_run(cmd, **kwargs):
            calls.append((cmd, kwargs))
            if cmd[-1] == "-i":
                command = kwargs.get("input") or ""
                self.assertIn("add-generic-password", command)
                stored["value"] = command.split("-w ", 1)[1].strip()
                return _completed(0)
            return _completed(0, stored.get("value", "") + "\n")

        store = secretbox.SecretStore("keychain")
        with mock.patch.object(secretbox, "_keychain_available", return_value=True), \
                mock.patch.object(secretbox.subprocess, "run", side_effect=fake_run):
            sealed = store.seal("sk-keychain secret")
            self.assertTrue(sealed.startswith(secretbox.KEYCHAIN_PREFIX))
            self.assertEqual(store.unseal(sealed), "sk-keychain secret")

        self.assertTrue(calls[0][0] == [secretbox._KEYCHAIN_BIN, "-i"])
        self.assertNotIn("sk-keychain secret", " ".join(calls[0][0]))
        self.assertNotIn("sk-keychain secret", calls[0][1]["input"])
        self.assertIn("find-generic-password", calls[1][0])
        self.assertEqual(calls[0][1]["capture_output"], True)

    def test_keychain_legacy_v1_plain_value_still_unseals(self):
        legacy = secretbox.LEGACY_KEYCHAIN_PREFIX + "abcdef"
        with mock.patch.object(secretbox, "_keychain_available", return_value=True), \
                mock.patch.object(secretbox.subprocess, "run",
                                  return_value=_completed(0, "old-plain\n")):
            self.assertEqual(secretbox._keychain_unseal(legacy), "old-plain")

    def test_keychain_unavailable_refuses_plaintext(self):
        store = secretbox.SecretStore("keychain")
        with mock.patch.object(secretbox, "_keychain_available", return_value=False):
            with self.assertRaises(RuntimeError):
                store.seal("sk-secret")

    def test_keychain_write_failure_refuses_plaintext(self):
        store = secretbox.SecretStore("keychain")
        with mock.patch.object(secretbox, "_keychain_available", return_value=True), \
                mock.patch.object(secretbox.subprocess, "run",
                                  return_value=_completed(1, stderr="denied")):
            with self.assertRaises(RuntimeError):
                store.seal("sk-secret")


class SecretServiceStoreTest(unittest.TestCase):
    def test_secret_tool_roundtrip_uses_service_attributes(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append((cmd, kwargs))
            if "store" in cmd:
                return _completed(0)
            return _completed(0, "sk-linux\n")

        store = secretbox.SecretStore("secretservice")
        with mock.patch.object(secretbox, "_secret_tool_available", return_value=True), \
                mock.patch.object(secretbox.subprocess, "run", side_effect=fake_run):
            sealed = store.seal("sk-linux")
            self.assertTrue(sealed.startswith(secretbox.SECRETSERVICE_PREFIX))
            self.assertEqual(store.unseal(sealed), "sk-linux")

        self.assertEqual(calls[0][0][0], "secret-tool")
        self.assertIn("store", calls[0][0])
        self.assertEqual(calls[0][1]["input"], "sk-linux")
        self.assertIn("lookup", calls[1][0])

    def test_secret_tool_unavailable_refuses_plaintext(self):
        store = secretbox.SecretStore("secretservice")
        with mock.patch.object(secretbox, "_secret_tool_available", return_value=False):
            with self.assertRaises(RuntimeError):
                store.seal("sk-secret")


class SecretStoreMetadataTest(unittest.TestCase):
    def test_prefix_matches_backend(self):
        self.assertEqual(secretbox.SecretStore("dpapi").prefix, secretbox.DPAPI_PREFIX)
        self.assertEqual(secretbox.SecretStore("keychain").prefix, secretbox.KEYCHAIN_PREFIX)
        self.assertEqual(secretbox.SecretStore("secretservice").prefix,
                         secretbox.SECRETSERVICE_PREFIX)

    def test_unknown_platform_never_returns_plaintext(self):
        with mock.patch.object(secretbox, "_platform_backend", return_value="unsupported"):
            with self.assertRaises(RuntimeError):
                secretbox.seal("sk-secret")


if __name__ == "__main__":
    unittest.main()
