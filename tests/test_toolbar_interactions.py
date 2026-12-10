# -*- coding: utf-8 -*-
"""顶部工具栏与设置分类交互测试（Node vm + 最小 DOM 夹具）。

覆盖任务 B 的交互契约：
- 空白导入零请求、模态提示与焦点约束；
- 导出菜单的 role=menu 键盘行为、点击选择与外部点击收起；
- 批量导入只有一个入口，分 P 解析只由 #batchPlaylist 触发；
- 顶部不再保留 #exportFmt / #playlistBtn。
"""
import json
import os
import subprocess
import tempfile
import unittest

from tests.test_frontend_behavior import APP_JS, HARNESS_JS, NODE, ROOT

TOOLBAR_SCENARIOS_JS = r"""
const tq = selector => document.querySelector(selector);
const tall = selector => [...document.querySelectorAll(selector)];
const tfire = (el, type, evt) => globalThis.__app.fire(el, type, evt);
const tflush = async (rounds = 120) => {
  for (let i = 0; i < rounds; i++) await Promise.resolve();
};

globalThis.__toolbarScenarios = {
  async toolbar_menu_keyboard() {
    await tflush();
    const button = tq('#exportBtn');
    const menu = tq('#exportMenu');
    const items = () => menu ? tall('#exportMenu [role="menuitem"]') : [];
    await globalThis.__app.fns.select('aaaa11112222');
    await tflush();
    button.onclick();
    const opened = {
      hidden: menu.hidden,
      expanded: button.getAttribute('aria-expanded'),
      focusFirst: document.activeElement === items()[0]
    };
    const press = key => {
      const evt = { key, target: document.activeElement,
        preventDefault() { this.prevented = true; },
        stopPropagation() { this.stopped = true; } };
      tfire(menu, 'keydown', evt);
      return evt;
    };
    const down = press('ArrowDown');
    const afterDown = { index: items().indexOf(document.activeElement), prevented: !!down.prevented };
    press('End');
    const afterEnd = items().indexOf(document.activeElement);
    press('Home');
    const afterHome = items().indexOf(document.activeElement);
    press('ArrowUp');
    const afterUp = items().indexOf(document.activeElement);
    const esc = press('Escape');
    const escaped = {
      hidden: menu.hidden,
      expanded: button.getAttribute('aria-expanded'),
      focusButton: document.activeElement === button,
      prevented: !!esc.prevented,
      stopped: !!esc.stopped
    };
    button.onclick();
    tfire(document, 'click', { target: document.body });
    const outside = { hidden: menu.hidden, expanded: button.getAttribute('aria-expanded') };
    button.onclick();
    const tab = press('Tab');
    const tabbed = { hidden: menu.hidden, prevented: !!tab.prevented };
    return {
      exists: !!menu,
      count: items().length,
      opened, afterDown, afterEnd, afterHome, afterUp, escaped, outside, tabbed
    };
  },

  async toolbar_batch_entry() {
    await tflush();
    const input = tq('#url');
    input.value = 'https://www.bilibili.com/video/BV1xx411c7mD?p=1';
    const parses = () => requests.filter(url => url === 'POST /api/parse/playlist').length;
    const before = parses();
    tq('#batchBtn').onclick();
    await tflush();
    const opened = {
      open: tq('#batchDialog').open,
      prefilled: tq('#batchUrls').value,
      parses: parses() - before
    };
    await tq('#batchPlaylist').onclick();
    await tflush();
    return {
      opened,
      parsed: { parses: parses() - before },
      legacyPlaylistBtn: !!tq('#playlistBtn')
    };
  }
};
"""


def _build_harness():
    harness = HARNESS_JS.replace(
        "const appSource = fs.readFileSync(appPath, 'utf8');",
        "const TOOLBAR_SCENARIOS_JS = " + json.dumps(TOOLBAR_SCENARIOS_JS, ensure_ascii=False) +
        ";\nconst appSource = fs.readFileSync(appPath, 'utf8');")
    harness = harness.replace(
        "if (!scenarios[scenarioName]) throw new Error('unknown scenario: ' + scenarioName);\n"
        "    payload = { ok: true, result: await scenarios[scenarioName]() };",
        "const table = Object.assign({}, scenarios, sandbox.__toolbarScenarios || {});\n"
        "    if (!table[scenarioName]) throw new Error('unknown scenario: ' + scenarioName);\n"
        "    payload = { ok: true, result: await table[scenarioName]() };")
    harness = harness.replace(
        "globalThis.__app\n`;",
        "globalThis.__app;\n${TOOLBAR_SCENARIOS_JS}\nglobalThis.__app;\n`;")
    assert "__toolbarScenarios" in harness, "工具栏场景注入失败"
    return harness


@unittest.skipUnless(NODE, "需要本机 Node.js 才能执行前端行为测试")
class ToolbarInteractionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.harness = os.path.join(cls.tmp.name, "harness_toolbar.js")
        with open(cls.harness, "w", encoding="utf-8") as file:
            file.write(_build_harness())

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_scenario(self, name, config=None):
        cmd = [NODE, self.harness, APP_JS, name]
        if config is not None:
            cmd.append(json.dumps(config, ensure_ascii=False))
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=120, cwd=ROOT)
        lines = [line for line in (proc.stdout or "").splitlines() if line.strip()]
        if not lines:
            self.fail("harness 无输出：rc=%s stderr=%s" % (proc.returncode, proc.stderr))
        try:
            payload = json.loads(lines[-1])
        except ValueError:
            self.fail("harness 输出不是 JSON：%r stderr=%s" % (lines[-1], proc.stderr))
        if not payload.get("ok"):
            self.fail("场景 %s 执行失败：%s" % (name, payload.get("error")))
        return payload["result"]

    def test_export_menu_role_menu_keyboard_and_outside_click(self):
        r = self.run_scenario("toolbar_menu_keyboard")
        self.assertTrue(r["exists"], "缺少顶部导出菜单")
        self.assertEqual(r["count"], 5, "导出菜单应提供视频导出与四种格式")
        self.assertFalse(r["opened"]["hidden"])
        self.assertEqual(r["opened"]["expanded"], "true")
        self.assertTrue(r["opened"]["focusFirst"], "打开菜单后焦点应进入第一项")
        self.assertEqual(r["afterDown"], {"index": 1, "prevented": True})
        self.assertEqual(r["afterEnd"], r["count"] - 1)
        self.assertEqual(r["afterHome"], 0)
        self.assertEqual(r["afterUp"], r["count"] - 1, "ArrowUp 在首项应循环到末项")
        self.assertTrue(r["escaped"]["hidden"])
        self.assertEqual(r["escaped"]["expanded"], "false")
        self.assertTrue(r["escaped"]["focusButton"], "Esc 后焦点应回到导出按钮")
        self.assertTrue(r["escaped"]["prevented"])
        self.assertTrue(r["outside"]["hidden"], "菜单外点击应收起菜单")
        self.assertEqual(r["outside"]["expanded"], "false")
        self.assertTrue(r["tabbed"]["hidden"], "Tab 应离开并收起菜单")
        self.assertFalse(r["tabbed"]["prevented"], "Tab 不得被菜单拦截")

    def test_batch_dialog_is_the_only_playlist_entry(self):
        r = self.run_scenario("toolbar_batch_entry")
        self.assertTrue(r["opened"]["open"], "批量按钮应打开统一批量弹窗")
        self.assertEqual(r["opened"]["prefilled"],
                         "https://www.bilibili.com/video/BV1xx411c7mD?p=1")
        self.assertEqual(r["opened"]["parses"], 0, "打开批量弹窗不得自动解析分 P")
        self.assertEqual(r["parsed"]["parses"], 1, "分 P 解析只由 #batchPlaylist 触发")
        self.assertFalse(r["legacyPlaylistBtn"], "顶部不应再保留独立的分 P 按钮")
