# -*- coding: utf-8 -*-
"""复核修复契约：热词刷新失败保护、本地文件批量上限、正式停止路径说明。

行为场景复用 test_frontend_v2 的 Node vm 夹具；不联网、不读写真实数据。
"""
import json
import os
import re
import subprocess
import tempfile
import unittest

from tests.test_frontend_v2 import (
    APP_JS, BASE_SETTINGS, FIXTURE_DATA, FIXTURE_ITEMS, NODE, ROOT,
    V2_HARNESS,
)

with open(APP_JS, encoding="utf-8") as _file:
    JS = _file.read()
with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as _file:
    HTML = _file.read()
with open(os.path.join(ROOT, "web", "app.css"), encoding="utf-8") as _file:
    CSS = _file.read()

REVIEW_SCENARIOS_JS = r"""
Object.assign(globalThis.__v2scenarios, {
  async review_terms_refresh_failure_then_reload() {
    await v2flush(120);
    const editor = v2q('#termsEditor');
    editor.open = true;
    v2fire(editor, 'toggle', {});
    await v2flush();
    const initial = v2q('#termsText').value;

    // 首次读取成功后注入一次刷新失败，验证不会沿用上一次的 loaded 状态。
    const realFetch = globalThis.fetch;
    let failOnce = true;
    globalThis.fetch = function(url, opts) {
      const method = (opts && opts.method) || 'GET';
      if (failOnce && method === 'GET' && String(url).indexOf('/api/terms') === 0) {
        failOnce = false;
        return errorResponse(503, '热词表刷新失败（模拟）');
      }
      return realFetch(url, opts);
    };
    await loadTerms();
    await v2flush();
    const failedCount = v2q('#termsCount').textContent;
    const textAfterFailure = v2q('#termsText').value;
    v2q('#termsText').value = '刷新失败后的输入';
    const putsBefore = v2records().filter(url => url === 'PUT /api/terms').length;
    await v2q('#termsSave').onclick();
    await v2flush();
    const blocked = {
      puts: v2records().filter(url => url === 'PUT /api/terms').length - putsBefore,
      toast: v2q('#toast').textContent,
      text: v2q('#termsText').value
    };

    // 重新加载成功后必须恢复保存能力。
    globalThis.fetch = realFetch;
    await loadTerms();
    await v2flush();
    v2q('#termsText').value = '重载成功的词';
    await v2q('#termsSave').onclick();
    await v2flush();
    return {
      initial,
      failedCount,
      textAfterFailure,
      blocked,
      retryCount: v2q('#termsCount').textContent,
      savedPuts: v2records().filter(url => url === 'PUT /api/terms').length - putsBefore,
      saveBody: v2body('PUT', '/api/terms'),
      savedToast: v2q('#toast').textContent
    };
  },

  async review_local_file_batch_cap() {
    await v2flush(120);
    v2q('#batchBtn').onclick();
    const files = Array.from({length: 55}, (_, index) => ({
      name: `clip-${index + 1}.mp4`
    }));
    v2fire(v2q('#batchDrop'), 'drop', {
      preventDefault() {},
      dataTransfer: {files}
    });
    for (let i = 0; i < 50; i++) await v2flush(20);
    const uploads = v2details().filter(row => row.method === 'POST' &&
      row.url.indexOf('/api/uploads?filename=') === 0);
    const names = uploads.map(row => decodeURIComponent(
      (row.url.split('filename=')[1] || '').split('&')[0]));
    const urls = v2q('#batchUrls').value.split('\n')
      .map(line => line.trim()).filter(Boolean);
    return {
      uploadCount: uploads.length,
      names,
      urlCount: urls.length,
      urls,
      toast: (v2q('#toast') || {}).textContent || '',
      status: v2q('#uploadStatus').textContent,
      rows: v2all('#uploadStatus .upload-row').length
    };
  },

  async review_native_picker_cap() {
    await v2flush(120);
    v2q('#batchBtn').onclick();
    const picked = Array.from({length: 55}, (_, index) =>
      `D:\\videos\\pick-${index + 1}.mp4`);
    window.pywebview = {
      api: {pick_media_files: async () => picked}
    };
    await v2q('#batchPick').onclick();
    await v2flush(120);
    const urls = v2q('#batchUrls').value.split('\n')
      .map(line => line.trim()).filter(Boolean);
    return {
      urlCount: urls.length,
      urls,
      toast: (v2q('#toast') || {}).textContent || '',
      uploads: v2records().filter(url => url.indexOf('/api/uploads') >= 0)
    };
  }
});
"""

assert V2_HARNESS.count("const V2_SCENARIOS_JS = ") == 1
assert V2_HARNESS.count("${V2_SCENARIOS_JS}") == 1
REVIEW_HARNESS = V2_HARNESS.replace(
    "const V2_SCENARIOS_JS = ",
    "const REVIEW_SCENARIOS_JS = " +
    json.dumps(REVIEW_SCENARIOS_JS, ensure_ascii=False) +
    ";\nconst V2_SCENARIOS_JS = ",
    1,
).replace(
    "${V2_SCENARIOS_JS}",
    "${V2_SCENARIOS_JS}\n${REVIEW_SCENARIOS_JS}",
    1,
)
assert "Object.assign(globalThis.__v2scenarios" in REVIEW_HARNESS


UNIFIED_STOP_TEXT = (
    "从右下角托盘退出，或从开始菜单点击「视频信息提取台 停止服务」。"
    "关闭浏览器窗口不会停止后台服务。"
)


class StopPathContractTest(unittest.TestCase):
    def _paragraph(self, element_id):
        match = re.search(
            r'<p[^>]*id="%s"[^>]*>(.*?)</p>' % element_id, HTML, re.S)
        self.assertIsNotNone(match, "缺少停止路径说明：#%s" % element_id)
        return match.group(0), re.sub(r"<[^>]+>", "", match.group(1)).strip()

    def test_license_and_extension_sections_state_official_stop_paths(self):
        start = HTML.index('id="settingsSection-account"')
        account = HTML[start:HTML.index("</section>", start)]
        self.assertIn('id="licenseStopPath"', account,
                      "授权/赞助区必须说明正式停止路径")
        self.assertIn('id="extensionStopPath"', account,
                      "插件配对区必须说明正式停止路径")

        license_block, license_text = self._paragraph("licenseStopPath")
        extension_block, extension_text = self._paragraph("extensionStopPath")
        self.assertEqual(license_text, UNIFIED_STOP_TEXT,
                         "授权/赞助区必须使用统一停止说明")
        self.assertEqual(extension_text, "插件配对本机服务。" + UNIFIED_STOP_TEXT,
                         "插件配对区保留配对说明并复用统一停止说明")
        for block, label in ((license_block, "授权/赞助区"),
                             (extension_block, "插件配对区")):
            self.assertNotIn("<button", block,
                             "%s不得放置无法执行的停止按钮" % label)
        self.assertLess(account.index('id="licenseStopPath"'),
                        account.index('id="extensionGate"'))
        gate_start = account.index('id="extensionGate"')
        gate_end = account.index("</div>", account.index(
            'id="extensionStopPath"', gate_start))
        gate = account[gate_start:gate_end]
        self.assertIn('id="extensionStopPath"', gate)
        self.assertRegex(CSS, r"\.stop-path\{")

    def test_business_terms_and_stop_path_share_a_collapsible_block(self):
        start = HTML.index('id="settingsSection-account"')
        account = HTML[start:HTML.index("</section>", start)]
        before_gate = account[:account.index('id="extensionGate"')]
        self.assertIsNotNone(
            re.search(
                r"<details\b[^>]*>\s*<summary>.*?商业授权.*?</summary>.*?"
                r'id="licenseStopPath"', before_gate, re.S),
            "商业授权说明与停止路径应合并进可折叠区")
        self.assertIn("具体条款以授权合同为准", before_gate)
        self.assertNotIn("价格单独沟通", before_gate)

    def test_unified_copy_replaces_cli_and_duplicate_stop_hints(self):
        self.assertEqual(HTML.count("关闭浏览器窗口不会停止后台服务。"), 2,
                         "两个停止说明都应只包含一次关闭浏览器提示")
        for source, name in ((HTML, "index.html"), (JS, "app.js")):
            self.assertNotIn("官方停止路径", source,
                             "%s 不应再出现旧停止标题" % name)
            self.assertNotIn("AIVideoStudio.exe --stop", source,
                             "%s 的界面文案不应再给出命令行停止方式" % name)
            self.assertNotIn("界面不提供网页内停止按钮", source,
                             "%s 不应再出现旧停止入口说明" % name)


class EnvironmentReadabilityContractTest(unittest.TestCase):
    """环境行用绿/黄/红三档着色，且 UI 不再出现 GPL 许可建议。"""

    @classmethod
    def setUpClass(cls):
        start = JS.index("function renderEnvironment(env){")
        end = JS.index("\n}\nfunction renderStorage", start) + 3
        cls.render_block = JS[start:end]

    @staticmethod
    def _rule_body(css, selector):
        match = re.search(
            r"(?m)^" + re.escape(selector) + r"\s*\{([^}]*)\}", css)
        if not match:
            raise AssertionError("缺少规则 %s" % selector)
        return match.group(1)

    def test_environment_classes_map_to_three_semantic_colors(self):
        self.assertIn(".env-ok{color:var(--ok)}", CSS)
        self.assertIn(".env-warn{color:var(--warn-text)}", CSS)
        self.assertIn(".env-err{color:var(--err)}", CSS)
        root = self._rule_body(CSS, ":root")
        dark = self._rule_body(CSS, '[data-theme="dark"]')
        self.assertIn("--warn-text:#8a6500", root,
                      "浅色主题的警告文字必须使用可读的黄色令牌")
        self.assertIn("--warn-text:#fbbf24", dark,
                      "深色主题的警告文字必须使用可读的黄色令牌")

    def test_ffmpeg_row_keeps_only_a_neutral_component_note(self):
        self.assertIn('" · 音视频处理组件"', self.render_block,
                      "ffmpeg 行应统一显示中性的组件说明")
        for forbidden in ("GPL", "LGPL", "is_gpl", "license_hint"):
            self.assertNotIn(forbidden, self.render_block,
                             "环境行不应再展示 GPL/LGPL 许可建议：%s" % forbidden)

    def test_missing_components_are_warnings_not_errors(self):
        self.assertIn('item.ok?"env-ok":"env-warn"', self.render_block,
                      "未安装的可选组件应显示黄色警告而非红色错误")
        self.assertIn('ffmpeg.ok?"env-ok":"env-warn"', self.render_block,
                      "缺少 ffmpeg 属于未安装警告，不应标红")
        self.assertIn('diaCorrupt?"env-err":"env-warn"', self.render_block,
                      "只有校验失败等真实错误才标红")


@unittest.skipUnless(NODE, "需要本机 Node.js 才能执行前端行为测试")
class ReviewFixBehaviorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.harness = os.path.join(cls.tmp.name, "harness_review.js")
        with open(cls.harness, "w", encoding="utf-8") as file:
            file.write(REVIEW_HARNESS)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_scenario(self, name, config=None):
        cmd = [NODE, self.harness, APP_JS, name]
        if config is not None:
            cmd.append(json.dumps(config, ensure_ascii=False))
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=120, cwd=ROOT)
        lines = [line for line in (proc.stdout or "").splitlines()
                 if line.strip()]
        if not lines:
            self.fail("harness 无输出：rc=%s stderr=%s" % (
                proc.returncode, proc.stderr))
        try:
            payload = json.loads(lines[-1])
        except ValueError:
            self.fail("harness 输出不是 JSON：%r stderr=%s" % (
                lines[-1], proc.stderr))
        if not payload.get("ok"):
            self.fail("场景 %s 执行失败：%s" % (name, payload.get("error")))
        return payload["result"]

    def config(self, **overrides):
        cfg = {
            "data": FIXTURE_DATA,
            "items": FIXTURE_ITEMS,
            "settings": dict(BASE_SETTINGS),
            "summary": {"status": "none"},
        }
        cfg.update(overrides)
        return cfg

    def test_terms_refresh_failure_forces_reload_before_save(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/terms",
             "response": {"terms": ["甲词", "乙词"], "count": 2}},
            {"method": "PUT", "url": "/api/terms",
             "response": {"ok": True, "terms": ["重载成功的词"], "count": 1}},
        ])
        r = self.run_scenario("review_terms_refresh_failure_then_reload", cfg)
        self.assertEqual(r["initial"], "甲词\n乙词")
        self.assertIn("加载失败", r["failedCount"])
        self.assertEqual(r["textAfterFailure"], "甲词\n乙词",
                         "刷新失败不得清空编辑框")
        self.assertEqual(r["blocked"]["puts"], 0,
                         "刷新失败后必须禁止保存，避免覆盖服务器热词表")
        self.assertIn("取消保存", r["blocked"]["toast"])
        self.assertEqual(r["blocked"]["text"], "刷新失败后的输入")
        self.assertEqual(r["savedPuts"], 1,
                         "重新加载成功后应恢复保存能力")
        self.assertEqual(r["saveBody"], {"terms": ["重载成功的词"]})
        self.assertIn("热词表已保存", r["savedToast"])

    def test_local_file_batch_stops_after_50_uploads_and_tells_user(self):
        cfg = self.config(v2Routes=[
            {"method": "POST", "url": "/api/uploads", "responses": [
                {"ok": True, "path": "D:\\uploads\\clip-%d.mp4" % index}
                for index in range(1, 51)
            ]},
        ])
        r = self.run_scenario("review_local_file_batch_cap", cfg)
        self.assertEqual(r["uploadCount"], 50,
                         "超过 50 个本地文件时不得继续发送多余上传")
        self.assertEqual(r["names"][0], "clip-1.mp4")
        self.assertEqual(r["names"][-1], "clip-50.mp4")
        self.assertNotIn("clip-51.mp4", r["names"])
        self.assertEqual(r["urlCount"], 50,
                         "只应把实际处理成功的 50 个路径加入批量列表")
        self.assertIn("最多 50", r["toast"])
        self.assertIn("已忽略多出的 5 个", r["toast"])
        self.assertEqual(r["rows"], 50)

    def test_native_picker_also_caps_local_file_batch_at_50(self):
        r = self.run_scenario("review_native_picker_cap", self.config())
        self.assertEqual(r["urlCount"], 50,
                         "原生选择器一次也不能把超过 50 个本地文件塞进批量")
        self.assertTrue(r["urls"][-1].endswith("pick-50.mp4"))
        self.assertNotIn("D:\\videos\\pick-51.mp4", r["urls"])
        self.assertIn("最多 50", r["toast"])
        self.assertIn("已忽略多出的 5 个", r["toast"])
        self.assertEqual(r["uploads"], [],
                         "原生选择器直接拿本机路径，不应触发上传")


if __name__ == "__main__":
    unittest.main()
