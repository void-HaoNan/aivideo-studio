# -*- coding: utf-8 -*-
import os
import re
import unittest
from html.parser import HTMLParser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
with open(os.path.join(ROOT, "web", "app.js"), encoding="utf-8") as file:
    JS = file.read()
with open(os.path.join(ROOT, "web", "app.css"), encoding="utf-8") as file:
    CSS = file.read()
with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as file:
    HTML = file.read()


class _Node:
    def __init__(self, tag, attrs=None, parent=None):
        self.tag = tag
        self.attrs = dict(attrs or ())
        self.children = []
        self.text = []
        self.parent = parent

    def content(self):
        return "".join(self.text) + "".join(child.content() for child in self.children)

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()

    def classes(self):
        return self.attrs.get("class", "").split()


_VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
}


class _TreeParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node("document")
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, attrs, self.stack[-1])
        self.stack[-1].children.append(node)
        if tag not in _VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        node = _Node(tag, attrs, self.stack[-1])
        self.stack[-1].children.append(node)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data):
        self.stack[-1].text.append(data)


def _parse_html(source):
    parser = _TreeParser()
    parser.feed(source)
    parser.close()
    return parser.root


DOCUMENT = _parse_html(HTML)


def _by_id(root, element_id):
    return next((node for node in root.walk()
                 if node.attrs.get("id") == element_id), None)


def _normalized_text(node):
    return " ".join(node.content().split())


class ElapsedDisplayTest(unittest.TestCase):
    def test_elapsed_is_computed_without_ellipsis_and_survives_pause(self):
        start = JS.index("const elapsedChip")
        block = JS[start:JS.index("let elapsedTimer", start)]
        self.assertNotIn("⏱ …", block)
        self.assertIn('paused', block)
        self.assertIn('awaiting_confirm', block)
        self.assertIn("fmtElapsed(Date.now()-st)", block)
        self.assertIn("1000-(Date.now()%1000)", JS)
        self.assertRegex(JS, r"let listSeq\s*=\s*0")
        self.assertNotIn("setInterval(()=>{if(current&&data)loadList();},4000)", JS)


class DiarizationSwitchContractTest(unittest.TestCase):
    def test_switch_exists_and_is_loaded_and_saved(self):
        self.assertIn('id="taskDiarization"', HTML)
        self.assertNotIn('id="setDiarization"', HTML)
        self.assertIn('diarization_enabled:!!s.diarization_enabled', JS)
        self.assertIn('diarization_enabled:$("#taskDiarization").checked', JS)


class TranscriptLayoutContractTest(unittest.TestCase):
    def test_video_and_transcript_are_independently_resizable_cards(self):
        self.assertIn('class="center center-stack"', HTML)
        self.assertIn('class="panel video-card glass-panel"', HTML)
        self.assertIn('class="panel transcript-card glass-panel"', HTML)
        self.assertIn('id="stackSplit"', HTML)
        self.assertRegex(CSS, r"\.center-stack\{[^}]*grid-template-rows:minmax\(180px,var\(--h-video,1\.15fr\)\) 10px minmax\(220px,1fr\)")
        self.assertRegex(CSS, r"\.center-stack\{[^}]*overflow:hidden")
        self.assertRegex(CSS, r"\.player-wrap\{[^}]*flex:1;min-height:clamp\(")
        self.assertRegex(CSS, r"video\{position:absolute;inset:0;[^}]*height:100%")
        self.assertRegex(CSS, r"#pane\{[^}]*min-height:0")
        self.assertNotRegex(CSS, r"#pane\{[^}]*min-height:360px",
                            "#pane 不得再以 360px 最小高度撑出卡片底边")

    def test_tags_have_symmetric_vertical_spacing(self):
        self.assertIn("padding:var(--s2) var(--s4)", CSS)
        self.assertIn("overflow-y:auto", CSS)

    def test_active_subtitle_centers_only_during_normal_follow_playback(self):
        start = JS.index('function centerActiveSubtitle()')
        block = JS[start:JS.index("function switchTab", start)]
        self.assertIn("el.dataset.i", block)
        self.assertIn("searchActive", block)
        self.assertIn("pane.scrollTo", block)
        self.assertIn("followEnabled", block)
        self.assertIn("player.paused", block)
        self.assertIn("player.seeking", block)
        self.assertIn("followSuppressedUntil", block)
        self.assertNotIn("scrollIntoView", block)
        self.assertIn("pane.clientHeight", block, "居中必须使用实际滚动视口高度")
        self.assertIn("rowRect.height", block, "居中必须使用真实行高")
        self.assertIn("syncPaneBuffers", block, "居中前需同步首/末段滚动缓冲")
        self.assertIn("pane-buffer", JS)
        self.assertIn('addEventListener("seeking"', JS)
        self.assertIn('addEventListener("seeked"', JS)
        self.assertIn('$("#followCurrent")', JS)

    def test_transcript_scrolls_inside_card_without_clipped_last_rows(self):
        self.assertRegex(CSS, r"\.speaker-bar\{[^}]*flex-shrink:0")
        self.assertRegex(CSS, r"#pane\{[^}]*min-height:0")
        self.assertRegex(CSS, r"#pane\{[^}]*overflow-x:hidden")
        self.assertRegex(CSS, r"\.scroll\{[^}]*overflow-y:auto")
        self.assertRegex(CSS, r"\.row\{[^}]*grid-template-columns:52px minmax\(0,1fr\)")
        self.assertRegex(CSS, r"\.txt\{[^}]*overflow-wrap:anywhere")
        self.assertIn(".pane-buffer", CSS)
        # 不允许用 max-height 裁掉纵向内容；滚动由 pane 自身承担
        self.assertNotRegex(CSS, r"#pane\{[^}]*max-height")
        self.assertNotRegex(CSS, r"#pane\{[^}]*overflow-y:hidden")


class ResponsiveLayoutContractTest(unittest.TestCase):
    def test_narrow_layout_is_single_column_without_fixed_780px_or_horizontal_overflow(self):
        self.assertRegex(CSS, r"@media \(max-width:899px\)\{")
        block = CSS[CSS.index("@media (max-width:899px){"):]
        self.assertIn("grid-template-areas:\"list\" \"center\" \"right\"", block)
        self.assertIn("grid-template-rows:auto", block)
        self.assertNotIn("780px", block)
        self.assertIn("dvh", block)
        self.assertIn("clamp(", block)
        self.assertIn("overflow-x:hidden", block)
        self.assertNotIn("--w-left", block)
        self.assertRegex(CSS, r"main\{[^}]*overflow-x:hidden")
        self.assertRegex(CSS, r"\.player-wrap,\.player-wrap\.carousel-active\{[^}]*aspect-ratio:16/9")
        self.assertRegex(CSS, r"\.player-wrap,\.player-wrap\.carousel-active\{[^}]*min-height:clamp\(")
        self.assertRegex(CSS, r"\.transcript-card\{height:clamp\(")
        self.assertRegex(CSS, r"\.right\{height:clamp\(")

    def test_desktop_three_columns_use_clamp_and_center_has_no_scrollbar(self):
        self.assertRegex(CSS, r"main\{[^}]*grid-template-columns:clamp\(200px")
        self.assertRegex(CSS, r"main\{[^}]*clamp\(280px")
        self.assertRegex(CSS, r"\.center-stack\{[^}]*overflow:hidden")
        self.assertRegex(CSS, r"\.center-stack\.carousel-active\{[^}]*dvh")

    def test_header_actions_wrap_for_extremely_narrow_viewport(self):
        self.assertRegex(CSS, r"header\{[^}]*flex-wrap:wrap")
        self.assertRegex(CSS, r"\.top-actions\{[^}]*flex-wrap:wrap")
        self.assertRegex(CSS, r"\.import-group\{[^}]*min-width:0")
        self.assertRegex(CSS, r"@media \(max-width:899px\)\{[\s\S]*\.top-actions\{flex:1 1 100%")
        self.assertNotIn("min-width:780px", CSS)


def _css_rule(selector):
    # 选择器可能与其他选择器共享同一条规则（如 hover + focus-within）
    match = re.search(re.escape(selector) + r"[^{}]*\{([^}]*)\}", CSS)
    return match.group(1) if match else ""


def _css_media(condition):
    start = CSS.find(condition)
    if start < 0:
        return ""
    depth = 0
    for index in range(start, len(CSS)):
        if CSS[index] == "{":
            depth += 1
        elif CSS[index] == "}":
            depth -= 1
            if depth == 0:
                return CSS[start:index + 1]
    return ""


CENTER_LAYOUT_SECTION_MARKER = "/* ============ 21."


def _css_section(marker):
    start = CSS.find(marker)
    return CSS[start:] if start >= 0 else ""


class JobCardLayoutContractTest(unittest.TestCase):
    """任务列表方案 A：固定行高、大封面左置、操作按钮 hover 浮层。"""

    def test_job_rows_have_one_fixed_height_and_a_96x72_cover(self):
        job = _css_rule(".job")
        self.assertIn("position:relative", job)
        self.assertIn("height:96px", job)
        self.assertIn("box-sizing:border-box", job)
        self.assertIn("grid-template-columns:96px minmax(0,1fr)", job)
        cover = _css_rule(".job-cover")
        self.assertIn("width:96px", cover)
        self.assertIn("height:72px", cover)
        self.assertIn("box-sizing:border-box", cover)
        self.assertIn("align-self:start", cover)
        self.assertIn("object-fit:cover", _css_rule(".job-cover img"))

    def test_title_metadata_and_live_status_never_grow_the_fixed_row(self):
        title = _css_rule(".job .t")
        self.assertIn("-webkit-line-clamp:2", title)
        self.assertIn("overflow:hidden", title)
        meta = _css_rule(".job .m")
        for declaration in ("white-space:nowrap", "overflow:hidden",
                            "text-overflow:ellipsis", "flex-wrap:nowrap"):
            self.assertIn(declaration, meta)
        live = _css_rule(".job-live")
        for declaration in ("white-space:nowrap", "overflow:hidden", "text-overflow:ellipsis"):
            self.assertIn(declaration, live)
        self.assertRegex(CSS, r"\.job-main\{[^}]*overflow:hidden")

    def test_job_actions_overlay_reveals_on_hover_and_keyboard_focus(self):
        acts = _css_rule(".job-acts")
        for declaration in ("position:absolute", "right:8px", "bottom:8px",
                            "opacity:0", "flex-wrap:nowrap"):
            self.assertIn(declaration, acts)
        self.assertNotIn("margin-top", acts, "浮层操作区不得再占一行高度")
        self.assertIn("opacity:1", _css_rule(".job:hover .job-acts"))
        self.assertIn(".job:focus-within .job-acts", CSS)
        self.assertIn("opacity:1", _css_rule(".job:focus-within .job-acts"))

    def test_narrow_viewport_uses_88px_rows_and_80x60_covers(self):
        media = _css_media("@media (max-width:1100px)")
        self.assertTrue(media, "缺少窄侧栏断点")
        self.assertRegex(media, r"\.job\{[^}]*height:88px")
        self.assertRegex(media, r"\.job-cover\{[^}]*width:80px")
        self.assertRegex(media, r"\.job-cover\{[^}]*height:60px")


class TaskLiveStatusContractTest(unittest.TestCase):
    def test_processing_status_lives_only_in_the_task_row(self):
        for removed in ('id="stage"', 'id="stageText"', 'id="moduleStatus"'):
            self.assertNotIn(removed, HTML, "播放器下方不得保留状态栏：%s" % removed)
        self.assertNotIn("#stage{", CSS)
        self.assertNotIn("module-status", CSS)
        self.assertNotIn('$("#stageText")', JS)
        self.assertNotIn("renderModuleStatus", JS)
        self.assertIn('class="player-overlays"', HTML)
        self.assertIn('id="liveBadge"', HTML)
        self.assertIn('id="rateChip"', HTML)
        self.assertRegex(CSS, r"\.job-live\{[^}]*white-space:nowrap")
        self.assertRegex(CSS, r"\.job-live\{[^}]*text-overflow:ellipsis")
        self.assertRegex(CSS, r"\.job-live\{[^}]*overflow:hidden")
        self.assertIn(".job-live:empty{display:none}", CSS)
        self.assertNotIn(".job-stages", CSS)
        self.assertNotIn(".job-stage", CSS)

    def test_job_live_status_text_includes_stage_progress_and_model_download(self):
        self.assertIn("function jobLiveStatus(", JS)
        self.assertIn("function jobModuleStatusParts(", JS)
        for text in ("画面文字转写", "画面语义转写", "本地模型下载中", "队列第 "):
            self.assertIn(text, JS)
        self.assertIn("function updateCurrentTaskRowStatus(", JS)
        self.assertIn("applyJobLiveStatus(", JS)


class JobStageTimingDisplayContractTest(unittest.TestCase):
    def test_task_row_stage_timing_stays_inside_single_line(self):
        self.assertIn("function jobStageTimings(", JS)
        for text in ("本地字幕转写", "云端字幕转写", "画面文字转写", "画面语义转写", "说话人分离"):
            self.assertIn(text, JS)
        self.assertNotIn("stageTimingSummary", JS)
        self.assertIn("parts.push(...jobStageTimings(v))", JS)
        self.assertIn("jobLiveStatus", JS)

    def test_task_row_durations_use_minutes_and_seconds_not_bare_s(self):
        self.assertIn("function fmtDurationSeconds(", JS)
        self.assertIn("分", JS)
        self.assertIn("秒", JS)
        start = JS.index("function jobStageTimings(")
        block = JS[start:JS.index("function jobModuleStatusParts", start)]
        self.assertIn("fmtDurationSeconds(", block)
        self.assertNotIn('+"s"', block)
        self.assertNotIn(".toFixed(1)+'s'", block)

    def test_settings_engine_options_use_customer_facing_labels(self):
        self.assertIn('<option value="local">本地字幕转写</option>', HTML)
        self.assertIn('<option value="doubao">云端字幕转写</option>', HTML)
        self.assertNotIn("本地 faster-whisper", HTML)
        self.assertNotIn("豆包云 ASR", HTML)


class PlatformAndSettingsContractTest(unittest.TestCase):
    def test_dynamic_platform_and_status_filters(self):
        for token in ('id="taskSearch"', 'id="platformFilter"', 'id="statusFilter"'):
            self.assertIn(token, HTML)
        self.assertIn("new Set", JS)
        self.assertIn("taskPlatform", JS)
        self.assertIn("taskStatus", JS)

    def test_reprocess_has_distinct_circular_arrow(self):
        self.assertIn('id="i-refresh"', HTML)
        self.assertIn('href="#i-refresh"', JS)
        self.assertNotIn('data-act="reprocess" data-id="${v.id}"\n          title="重新识别（可换引擎）" aria-label="重新识别">\n          <svg class="ico"><use href="#i-play"/>', JS)

    def test_settings_sections_and_model_test_buttons(self):
        for title in ("处理方式", "AI 总结模型", "字幕转写模型", "画面处理模型", "联网搜索模型", "主题外观"):
            self.assertIn(title, HTML)
        self.assertLess(HTML.index("处理方式"), HTML.index("AI 总结模型"))
        ai = HTML.index("AI 总结模型")
        asr = HTML.index('class="settings-detail-title">字幕转写模型')
        self.assertLess(ai, HTML.index('id="setTest"'))
        self.assertLess(HTML.index('id="setTest"'), asr)
        self.assertLess(asr, HTML.index('id="setAsrTest"'))
        self.assertIn("hint-icon", HTML)
        self.assertIn("width:100%", CSS)

    def test_video_player_uses_global_background_without_cropping(self):
        # 播放器留白不再使用独立中性底色，改用全局渐变背景，与整面板观感一致。
        self.assertRegex(CSS, r"\.player-wrap\{[^}]*background:transparent")
        self.assertIn("object-fit:contain", CSS)
        # 播放器不得再有独立的流动光斑/磨砂背景层，否则仍遮住全局背景、观感不一致。
        self.assertNotIn(".player-wrap::before", CSS)
        self.assertNotIn(".player-wrap::after", CSS)

    def test_global_gradient_not_hidden_by_opaque_body(self):
        # 全局渐变在 body::before/::after（负 z-index），会画在 body 自身背景之下；
        # body 若带不透明底色就会盖住渐变，面板 backdrop-filter 只能模糊到纯色。
        # 底色只放在 html 作 canvas，body 透明，全局壁纸才能透出来。
        self.assertNotRegex(CSS, r"html,body\{[^}]*background:var\(--bg\)")
        self.assertRegex(CSS, r"html\{[^}]*background:var\(--bg\)")

    def test_app_update_settings_controls_present(self):
        for element_id in ("appUpdateCheck", "appUpdateDownload", "setAutoUpdate",
                           "appUpdateStatus", "appVersionCurrent", "appUpdateProgress",
                           "appUpdateBox", "appUpdateNotes"):
            self.assertIn(f'id="{element_id}"', HTML)
        self.assertIn('name="auto_update_enabled"', HTML)
        self.assertIn("auto_update_enabled", JS)
        self.assertIn("/api/system/app-update", JS)
        self.assertIn("function downloadAppUpdate", JS)
        self.assertIn("function loadAppUpdate", JS)

    def test_task_list_reveal_delete_all_and_export_video(self):
        self.assertIn('id="deleteAllBtn"', HTML)
        self.assertIn('data-act="reveal"', JS)
        self.assertIn('id="i-folder"', HTML)
        # 一键删除悬停样式与任务删除一致：图标变红 + 背景透明，边框不变色。
        self.assertRegex(CSS, r"\.icon-btn\.danger:hover\{[^}]*color:var\(--err\)")
        self.assertRegex(CSS, r"\.icon-btn\.danger:hover\{[^}]*background:transparent")
        danger_rule = re.search(r"\.icon-btn\.danger:hover\{[^}]*\}", CSS).group(0)
        self.assertNotIn("border-color:var(--err)", danger_rule,
                         "悬停不得让边框变红")
        self.assertIn("border-color:var(--glass-line-strong)", danger_rule)
        self.assertIn('data-act="video"', HTML)
        self.assertIn('/export-video', JS)
        self.assertIn('function deleteAllTasks', JS)
        self.assertIn('function exportVideo', JS)
        self.assertIn('视频导出(.mp4)', HTML)
        self.assertNotIn('与 Markdown 相同内容', HTML)
        self.assertIn('总结导出', HTML)
        self.assertIn('字幕导出', HTML)
        self.assertLess(HTML.index('data-fmt="md"'), HTML.index('data-fmt="txt"'),
                        "MD 与 TXT 应排在一起")
        self.assertLess(HTML.index('data-fmt="txt"'), HTML.index('data-fmt="srt"'),
                        "总结导出组应排在字幕导出组之前")
        self.assertLess(HTML.index('data-fmt="srt"'), HTML.index('data-fmt="vtt"'))

    def test_delete_all_button_matches_glass_design(self):
        # 全局删除按钮须与玻璃卡片一致：细玻璃边框 + 柔和内高光，无突出投影。
        rule = re.search(r"#deleteAllBtn\{[^}]*\}", CSS).group(0)
        self.assertIn("border:1px solid var(--glass-line-strong)", rule)
        self.assertIn("background:var(--glass-card)", rule)
        self.assertIn("box-shadow:inset 0 1px 0 var(--glass-hi-soft)", rule)

    def test_export_menu_no_default_highlight_on_click(self):
        # 点击打开时 setExportMenuOpen 会聚焦第一项；裸 :focus 会把第一项高亮成
        # 已选中。高亮只能由 :hover 或 :focus-visible（键盘导航）触发。
        rule = re.search(
            r'\.export-menu \[role="menuitem"\]:hover,[^{]*\{', CSS)
        self.assertIsNotNone(rule)
        self.assertNotIn(":focus,", rule.group(0),
                         "菜单项高亮不得使用裸 :focus（会导致点击打开默认高亮第一项）")
        self.assertIn(":focus-visible", rule.group(0))

    def test_player_volume_thumb_keeps_glossy_glow(self):
        # 音量滑块拇指的泛光（径向渐变高光）不得被抹平成纯色。
        self.assertRegex(CSS, r"\.vol-range::-webkit-slider-thumb\{[^}]*radial-gradient")
        self.assertRegex(CSS, r"\.vol-range::-moz-range-thumb\{[^}]*radial-gradient")


class SettingsConditionalContractTest(unittest.TestCase):
    def test_cloud_settings_are_hidden_unless_doubao_is_selected(self):
        self.assertIn('<div id="asrCloudBox" hidden>', HTML)
        start = JS.index("function updateAsrCloudBox()")
        block = JS[start:JS.index('$("#setAsrBackend").addEventListener', start)]
        self.assertIn('box.hidden=$("#setAsrBackend").value!=="doubao"', block)
        self.assertNotIn('classList.toggle("muted"', block)
        self.assertRegex(CSS, r"#asrCloudBox\[hidden\]\{display:none")

    def test_ocr_model_info_uses_a_single_row(self):
        self.assertRegex(CSS, r"\.settings \.card\.model-info\{flex-direction:row")

    def test_field_label_hints_use_a_body_level_fixed_layer(self):
        self.assertIn('id="hintTooltip"', HTML)
        self.assertIn('popover="manual"', HTML)
        self.assertRegex(CSS, r"\.hint-tooltip\{[^}]*position:fixed")
        self.assertNotIn("attr(data-tip)", CSS,
                         "提示不得再由会被 overflow 裁剪的伪元素绘制")
        self.assertNotRegex(CSS, r"\.hint-icon[^,{]*::after")

    def test_vision_status_and_visual_evidence_have_a_frontend_consumer(self):
        self.assertIn("case 'vision_status'", JS)
        self.assertIn("function onVisionStatus", JS)
        self.assertIn("data.visual", JS)

    def test_vision_has_draft_test_and_asr_advanced_is_removed(self):
        self.assertIn('id="setVisionTest"', HTML)
        self.assertIn("/api/settings/test-vision", JS)
        self.assertNotIn("高级选项", HTML)
        self.assertNotIn("setAsrBoosting", HTML)
        self.assertNotIn("setAsrBoosting", JS)
        self.assertNotIn("setAsrCorrect", JS)

    def test_vision_scope_hint_explains_config_does_not_enable_or_bill(self):
        self.assertNotIn("仅处理用户明确选择", HTML, "视觉模型卡片不应再重复说明选择性执行")
        box = HTML.index('id="visionBox"')
        test_btn = HTML.index('id="setVisionTest"')
        hint = HTML[box:test_btn]
        self.assertIn("配置只保存与测试，不会自动启用或扣费", hint)
        self.assertIn("实际执行由处理方式中的画面语义转写决定", hint)
        self.assertLess(HTML.index('id="setVisionKeyClear"'), test_btn)

    def test_vision_settings_are_always_visible_and_editable(self):
        self.assertIn('id="taskVision"', HTML)
        self.assertIn('id="visionBox"', HTML)
        self.assertNotIn('id="visionBox" hidden', HTML, "视觉配置不应再由开关隐藏")
        for element_id in ("setVisionBase", "setVisionModel", "setVisionKey"):
            self.assertIn(f'id="{element_id}"', HTML)
        self.assertNotIn("updateVisionBox", JS)
        self.assertNotIn('box.hidden=!$("#taskVision").checked', JS)
        self.assertNotIn('#taskVision").addEventListener("change",updateVisionBox', JS)
        self.assertNotIn("#visionBox[hidden]", CSS)
        self.assertIn('vision_enabled:!!s.vision_enabled', JS)
        self.assertIn('vision_enabled:$("#taskVision").checked', JS)
        self.assertIn('id="setVisionTest"', HTML)
        self.assertIn('id="setVisionKeyClear"', HTML)


class SettingsReorgContractTest(unittest.TestCase):
    """设置页重组为四 tab，模型页用四个原生 details 卡片收纳配置。"""

    TABS = ("常规", "模型与 API", "本机环境", "赞助与插件")

    @classmethod
    def setUpClass(cls):
        cls.settings = _by_id(DOCUMENT, "settings")
        assert cls.settings is not None, "缺少设置面板 #settings"
        cls.tabs = [node for node in cls.settings.walk()
                    if node.tag in ("button", "a")
                    and node.attrs.get("id", "").startswith("settingsTab-")]
        cls.sections = [node for node in cls.settings.walk()
                        if node.attrs.get("id", "").startswith("settingsSection-")]

    def _section(self, label):
        tab = next((node for node in self.tabs
                    if _normalized_text(node) == label), None)
        self.assertIsNotNone(tab, "缺少设置分类 %s" % label)
        section_id = tab.attrs.get("aria-controls", "")
        section = _by_id(self.settings, section_id)
        self.assertIsNotNone(section, "%s 未指向对应分区" % label)
        return section

    def test_there_are_exactly_four_tabs_without_a_separate_appearance_tab(self):
        self.assertEqual(len(self.tabs), 4)
        self.assertEqual(tuple(_normalized_text(tab) for tab in self.tabs), self.TABS)
        self.assertEqual(len(self.sections), 4, "每个设置 tab 必须恰好对应一个分区")
        self.assertIsNone(_by_id(self.settings, "settingsTab-appearance"))
        self.assertIsNone(_by_id(self.settings, "settingsSection-appearance"))
        self.assertNotIn("外观", [ _normalized_text(tab) for tab in self.tabs ])

    def test_tabs_and_sections_keep_aria_roving_tabindex_and_one_to_one_mapping(self):
        selected = [tab for tab in self.tabs
                    if tab.attrs.get("aria-selected") == "true"]
        self.assertEqual(len(selected), 1, "初始只能选中一个设置 tab")
        self.assertEqual(sum(tab.attrs.get("tabindex") == "0" for tab in self.tabs), 1,
                         "设置 tabs 必须使用 roving tabindex")
        controls = []
        for tab in self.tabs:
            self.assertEqual(tab.attrs.get("role"), "tab")
            target = tab.attrs.get("aria-controls", "")
            controls.append(target)
            section = _by_id(self.settings, target)
            self.assertIsNotNone(section, "tab 缺少目标分区：%s" % target)
            self.assertEqual(section.attrs.get("role"), "tabpanel")
            self.assertEqual(section.attrs.get("aria-labelledby"), tab.attrs.get("id"))
            self.assertEqual("hidden" in section.attrs,
                             tab.attrs.get("aria-selected") != "true",
                             "分区 hidden 状态必须与 tab 选中状态一致")
        self.assertEqual(len(set(controls)), len(controls), "两个 tab 不得指向同一分区")

    def test_general_tab_keeps_processing_summary_tokens_and_appearance(self):
        general = self._section("常规")
        for element_id in ("taskPreset", "taskCustom", "taskAsr", "taskOcr",
                           "taskVision", "taskDiarization", "setAutoSummary",
                           "setTokenBudget", "darkToggle"):
            self.assertIsNotNone(_by_id(general, element_id),
                                 "常规页缺少 #%s" % element_id)
        self.assertEqual(len([node for node in general.walk()
                              if node.attrs.get("data-a")]), 7,
                         "强调色色块应随外观并入常规页")

    def test_general_page_exposes_default_download_quality_dropdown(self):
        general = self._section("常规")
        select = _by_id(general, "setDownloadQuality")
        self.assertIsNotNone(select, "常规页缺少默认下载画质下拉")
        self.assertEqual(select.tag, "select")
        self.assertEqual(select.attrs.get("name"), "download_quality")
        options = [node for node in select.walk() if node.tag == "option"]
        self.assertEqual(
            [(node.attrs.get("value"), _normalized_text(node)) for node in options],
            [("480p", "480P"), ("720p", "720P"), ("1080p", "1080P"),
             ("1080p60", "1080P60"), ("4k", "4K")])
        self.assertEqual([node.attrs.get("value") for node in options
                          if "selected" in node.attrs], ["720p"],
                         "默认下载画质必须是 720P")
        self.assertIn("当前视频不支持所选画质时自动逐级回退到可用画质",
                      _normalized_text(general))

    def test_models_system_and_account_tabs_keep_their_controls(self):
        expected = {
            "模型与 API": ("setKey", "setTest", "setAsrBackend", "setAsrKey",
                            "setAsrTest", "setOcrDedup", "setOcrScene",
                            "setVisionBase", "setVisionKey", "setVisionTest",
                            "setWeb", "setSearchKey", "setSearchTest"),
            "本机环境": ("envRefresh", "envStatus", "diaDownload", "diaHint",
                          "storageStats", "storageCleanup"),
            "赞助与插件": ("sponsorConfirm", "sponsorHint", "setExtensionToken"),
        }
        for label, element_ids in expected.items():
            section = self._section(label)
            for element_id in element_ids:
                self.assertIsNotNone(_by_id(section, element_id),
                                     "%s 页缺少 #%s" % (label, element_id))

    def test_models_tab_uses_four_native_details_cards_with_first_open(self):
        models = self._section("模型与 API")
        cards = [node for node in models.walk()
                 if node.tag == "details" and "terms-editor" not in node.classes()]
        self.assertEqual(len(cards), 4, "模型页应由四个 details 卡片组成")
        summaries = []
        for index, card in enumerate(cards):
            self.assertEqual(card.children[0].tag, "summary",
                             "summary 必须是 details 的第一个子元素")
            direct_summaries = [child for child in card.children
                                if child.tag == "summary"]
            self.assertEqual(len(direct_summaries), 1)
            summary = direct_summaries[0]
            summaries.append(_normalized_text(summary))
            if index == 0:
                self.assertIn("open", card.attrs, "首卡默认展开")
            else:
                self.assertNotIn("open", card.attrs, "其余卡片默认折叠")
            for node in summary.walk():
                self.assertNotIn(node.tag, ("button", "input", "select", "textarea", "a"),
                                 "summary 内不得嵌交互控件")
                self.assertNotIn("tabindex", node.attrs,
                                 "summary 内不得再建独立焦点")
                self.assertNotIn("hidden", node.attrs, "summary 内不得隐藏内容")
            self.assertNotIn("hidden", summary.attrs, "summary 本身必须可见")
            self.assertNotEqual(summary.attrs.get("aria-hidden"), "true")
        for text in summaries:
            keyword = next((item for item in ("总结", "字幕", "画面", "联网")
                            if item in text), None)
            self.assertIsNotNone(keyword, "折叠摘要缺少用途：%s" % text)
            self.assertGreaterEqual(len(text), len(keyword) + 3,
                                    "折叠状态下仍需保留状态/用途摘要：%s" % text)

    def test_model_controls_stay_present_and_enabled_when_cards_are_closed(self):
        models = self._section("模型与 API")
        for element_id in ("setProvider", "setModel", "setBase", "setKey",
                           "setModelFetch", "setAsrBackend", "setAsrKey",
                           "setAsrTest", "setOcrDedup", "setOcrScene",
                           "setVisionBase", "setVisionModel", "setVisionKey",
                           "setVisionTest", "setWeb", "setSearchKey"):
            node = _by_id(models, element_id)
            self.assertIsNotNone(node, "模型页缺少 #%s" % element_id)
            self.assertNotIn("disabled", node.attrs,
                             "#%s 不得因折叠被禁用" % element_id)

    def test_immediate_actions_are_not_drafts(self):
        start = JS.index("const SETTINGS_DRAFT_FIELDS=[")
        block = JS[start:JS.index("];", start)]
        for selector in ("#setTest", "#setAsrTest", "#setVisionTest",
                         "#setSearchTest", "#setModelFetch", "#termsSave",
                         "#setExtensionToken"):
            self.assertNotIn(selector, block,
                             "即时测试/操作不得计入设置草稿：%s" % selector)


class SettingsPageLayoutContractTest(unittest.TestCase):
    """四 tab、折叠卡片、窄屏与 sticky 保存条的纯 CSS 回归。"""

    def test_four_tabs_use_a_min_width_safe_grid_without_horizontal_overflow(self):
        self.assertRegex(CSS, r"\.settings-nav\{[^}]*display:grid")
        self.assertRegex(CSS, r"\.settings-nav\{[^}]*grid-template-columns:repeat\(4,minmax\(0,1fr\)\)")
        self.assertRegex(CSS, r"\.settings-tab\{[^}]*min-width:0")
        self.assertRegex(CSS, r"\.settings-tab\{[^}]*white-space:normal")
        self.assertRegex(CSS, r"\.settings-tab\{[^}]*overflow-wrap:anywhere")
        self.assertRegex(CSS, r"\.settings\{[^}]*overflow-x:hidden")
        self.assertRegex(CSS, r"@media \(max-width:420px\)\{[\s\S]*?\.settings-nav\{[^}]*grid-template-columns:repeat\(2,minmax\(0,1fr\)\)")

    def test_details_cards_have_a_tappable_summary_and_do_not_duplicate_native_hiding(self):
        self.assertRegex(CSS, r"\.settings details:not\(\.terms-editor\)\{[^}]*border:1px solid var\(--line\)")
        self.assertRegex(CSS, r"\.settings details:not\(\.terms-editor\)\{[^}]*border-radius:var\(--ctrl-r\)")
        self.assertRegex(CSS, r"\.settings details:not\(\.terms-editor\)\{[^}]*background:var\(--surface-2\)")
        self.assertRegex(CSS, r"\.settings details:not\(\.terms-editor\)\{[^}]*min-width:0")
        summary = r"\.settings details:not\(\.terms-editor\)>summary"
        self.assertRegex(CSS, summary + r"\{[^}]*display:flex")
        self.assertRegex(CSS, summary + r"\{[^}]*align-items:center")
        self.assertRegex(CSS, summary + r"\{[^}]*gap:var\(--s2\)")
        self.assertRegex(CSS, summary + r"\{[^}]*cursor:pointer")
        self.assertRegex(CSS, summary + r"\{[^}]*list-style:none")
        self.assertRegex(CSS, summary + r"\{[^}]*min-width:0")
        self.assertRegex(CSS, summary + r"\{[^}]*white-space:normal")
        self.assertRegex(CSS, summary + r"\{[^}]*overflow-wrap:anywhere")
        self.assertIn("summary::-webkit-details-marker{display:none}", CSS)
        self.assertRegex(CSS, summary + r"::after\{")
        self.assertRegex(CSS, summary + r" \.settings-detail-title\{[^}]*flex:none")
        self.assertRegex(CSS, summary + r" \.sub\{[^}]*min-width:0")
        self.assertRegex(CSS, summary + r" \.sub\{[^}]*overflow-wrap:anywhere")
        self.assertRegex(CSS, summary + r" \.hintline\{[^}]*margin:0")
        self.assertRegex(CSS, r"\.settings details:not\(\.terms-editor\)\[open\]>summary\{[^}]*border-bottom")
        self.assertNotIn("details:not([open])", CSS,
                         "折叠内容应交给原生 details 隐藏，不得再叠加 display:none")
        self.assertNotRegex(CSS, r"\.settings details[^{]*>summary\{[^}]*display:none")
        self.assertNotRegex(CSS, r"\.settings details[^{]*>summary\{[^}]*visibility:hidden")

    def test_narrow_settings_cards_shrink_instead_of_overflowing(self):
        self.assertRegex(CSS, r"\.settings \.card\{[^}]*min-width:0")
        self.assertRegex(CSS, r"\.settings details:not\(\.terms-editor\)\{[^}]*min-width:0")
        self.assertRegex(CSS, r"@media \(max-width:899px\)\{[\s\S]*?\.settings\{[^}]*left:var\(--s4\);right:var\(--s4\);width:auto")
        self.assertRegex(CSS, r"\.settings-nav\{[^}]*min-width:0")
        self.assertNotRegex(CSS, r"\.settings-nav\{[^}]*white-space:nowrap")
        self.assertNotRegex(CSS, r"\.settings details:not\(\.terms-editor\)\{[^}]*width:[0-9]+px")

    def test_sticky_save_bar_reserves_scroll_room_for_every_section(self):
        self.assertRegex(CSS, r"\.settings\{[^}]*scroll-padding-bottom:calc\(")
        self.assertRegex(CSS, r"\.settings-section\{[^}]*padding-bottom:calc\(")
        self.assertRegex(CSS, r"\.set-sticky\{[^}]*position:sticky")
        self.assertRegex(CSS, r"\.set-sticky\{[^}]*background:var\(--glass-solid\)")
        self.assertNotRegex(CSS, r"\.set-sticky\{[^}]*position:fixed")


class SubtitleOverflowDesignContractTest(unittest.TestCase):
    """悬浮字幕固定两行高度，溢出只用平滑滚动（含超速自动分段）。"""

    @classmethod
    def setUpClass(cls):
        cls.compact = re.sub(r"\s+", "", CSS)

    def _rule(self, selector):
        match = re.search(r"(?m)^" + re.escape(selector) + r"\{([^}]*)\}", CSS)
        self.assertIsNotNone(match, "缺少规则 %s" % selector)
        return re.sub(r"\s+", "", match.group(1))

    def test_panel_height_is_always_two_line_boxes_plus_padding(self):
        body = self._rule(".player-subs")
        self.assertIn("--subs-line-box", body)
        self.assertIn("height:calc(var(--subs-line-box)*2", body)
        self.assertIn("var(--subs-pad-y)*2", body)
        self.assertIn("overflow:hidden", body)
        row = self._rule(".player-subs .subs-row")
        self.assertIn("height:var(--subs-line-box)", row)
        self.assertIn("overflow:hidden", row)
        self.assertRegex(
            CSS,
            r'\.player-subs\[data-has-trans="0"\]\[data-subs-next="0"\] \.subs-src\{'
            r'[^}]*height:calc\(var\(--subs-line-box\) \* 2\)',
            "既无译文也无下一句时原文必须占满固定两行窗口")

    def test_old_four_line_clamp_is_gone_and_two_line_rules_are_explicit(self):
        self.assertNotIn(
            ".player-subs .subs-line,.player-subs .txt-trans{display:-webkit-box",
            self.compact, "旧的两行 clamp 叠加规则必须删除")
        self.assertNotRegex(
            CSS, r'\.player-subs\[data-overflow',
            "字幕只保留平滑滚动，不得再按 data-overflow 模式分支")
        self.assertRegex(
            CSS,
            r'\.player-subs\[data-has-trans="0"\]\[data-subs-next="0"\] \.subs-src\{'
            r'[^}]*height:calc\(var\(--subs-line-box\) \* 2\)')

    def test_scroll_uses_nowrap_window_and_transform_track(self):
        self.assertRegex(
            CSS,
            r'(?m)^\.player-subs \.subs-row\{[^}]*white-space:nowrap')
        self.assertRegex(
            CSS,
            r'(?m)^\.player-subs \.subs-track\{[^}]*display:inline-block')
        self.assertIn("will-change:transform", self.compact)
        self.assertRegex(
            CSS,
            r'\.player-subs\[data-has-trans="0"\]\[data-subs-next="0"\] '
            r'\.subs-src \.subs-track\{[^}]*white-space:normal')

    def test_next_segment_line_stays_single_line_and_dimmed(self):
        body = self._rule(".player-subs .subs-next")
        self.assertIn("--subs-trans-font-size", body,
                      "下一句行使用与译文行一致的次级字号")
        self.assertIn("color:rgba(255,255,255", body)
        self.assertNotRegex(
            CSS,
            r'\.player-subs\[data-has-trans="0"\] \.subs-src\{',
            "两行折行必须同时要求“没有下一句”，否则下一句会挤掉原文")

    def test_fit_and_ellipsis_subtitle_paths_are_removed(self):
        self.assertNotIn("自动缩字", HTML)
        self.assertNotIn("截断省略", HTML)
        self.assertNotIn("fitSubsFont", JS)
        self.assertNotRegex(
            CSS,
            r'\.player-subs[^{]*\{[^}]*text-overflow:ellipsis',
            "字幕条不得再使用截断省略")

    def test_chunk_mode_uses_static_blocks_without_new_animation(self):
        self.assertNotRegex(CSS, r"\.player-subs[^{]*\{[^}]*animation:",
                            "分段模式是静态块，不得给字幕加 CSS 动画")
        self.assertNotRegex(CSS, r"\.player-subs[^{]*\{[^}]*transition:",
                            "块间硬切，不得给字幕轨道加过渡")
        self.assertIn("@keyframes spin", CSS, "既有 spinner 动画必须保留")

    def test_mobile_no_longer_overrides_the_subtitle_font_size(self):
        self.assertNotIn(".player-subs{font-size:13px}", self.compact)

    def test_subtitle_bar_leaves_two_percent_margins(self):
        body = self._rule(".player-subs")
        self.assertIn("left:2%", body, "字幕条左侧回退边距为画面宽度的 2%")
        self.assertIn("right:2%", body, "字幕条右侧回退边距为画面宽度的 2%")

    def test_settings_expose_size_and_opacity_without_overflow_mode(self):
        font = re.search(r'<input[^>]*id="setSubsFontSize"[^>]*>', HTML)
        self.assertIsNotNone(font, "缺少字幕字号输入框")
        self.assertIn('name="subs_font_size"', font.group(0))
        self.assertIn('type="number"', font.group(0))
        self.assertIn('min="12"', font.group(0))
        self.assertIn('max="28"', font.group(0))
        self.assertIn('value="15"', font.group(0))
        fullscreen = re.search(
            r'<input[^>]*id="setSubsFontSizeFullscreen"[^>]*>', HTML)
        self.assertIsNotNone(fullscreen, "缺少全屏字幕字号输入框")
        self.assertIn('name="subs_font_size_fullscreen"', fullscreen.group(0))
        self.assertIn('type="number"', fullscreen.group(0))
        self.assertIn('min="12"', fullscreen.group(0))
        self.assertIn('max="48"', fullscreen.group(0))
        self.assertIn('value="25"', fullscreen.group(0))
        opacity = re.search(r'<input[^>]*id="setSubsBgOpacity"[^>]*>', HTML)
        self.assertIsNotNone(opacity, "缺少字幕背景透明度滑杆")
        self.assertIn('name="subs_bg_opacity"', opacity.group(0))
        self.assertIn('type="range"', opacity.group(0))
        self.assertIn('min="0"', opacity.group(0))
        self.assertIn('max="100"', opacity.group(0))
        self.assertIn('value="62"', opacity.group(0))
        self.assertRegex(HTML, r'id="setSubsBgOpacityValue"[^>]*>62%<')
        self.assertNotIn('id="setSubsOverflow"', HTML,
                         "溢出模式下拉框必须删除，只保留平滑滚动")
        self.assertNotIn("subs_overflow", HTML)
        self.assertNotIn("subs_overflow", JS)


class SpeakerTabsContractTest(unittest.TestCase):
    def test_speaker_views_use_horizontal_tabs_and_one_segment_source(self):
        self.assertIn('id="speakerTabs"', HTML)
        self.assertIn("完整字幕", JS)
        self.assertIn("speakerFilter", JS)
        self.assertIn("renderSpeakerTabs", JS)
        self.assertRegex(CSS, r"\.speaker-tabs\{[^}]*overflow-x:auto")
        self.assertRegex(CSS, r"\.speaker-tabs\{[^}]*white-space:nowrap")

    def test_speaker_tabs_use_roving_tabindex_and_arrow_keys(self):
        self.assertIn('aria-controls="pane"', JS)
        self.assertIn('tabindex="${active?0:-1}"', JS)
        self.assertIn('"ArrowLeft"', JS)
        self.assertIn('"ArrowRight"', JS)

    def test_speaker_tabs_restore_focus_after_redraw(self):
        start = JS.index("function renderSpeakerTabs(){")
        block = JS[start:JS.index('$("#speakerTabs").addEventListener', start)]
        self.assertIn("document.activeElement", block,
                      "重绘前必须记住当前焦点所在的说话人 tab")
        self.assertIn("focusedSpeaker", block)
        self.assertIn(".focus()", block, "重绘后必须把焦点还给新按钮节点")
        self.assertIn('role="tab"', block, "说话人筛选仍应使用原生 button + tab 角色")


class TaskCoverRefreshContractTest(unittest.TestCase):
    def test_cover_and_title_changes_force_row_refresh_and_bust_image_cache(self):
        start = JS.index("async function loadList(){")
        block = JS[start:JS.index("$('#refresh')", start) if "$('#refresh')" in JS[start:] else len(JS)]
        patch = block[:block.index("}else box.innerHTML")]
        self.assertIn("v.cover_path", patch)
        self.assertIn("v.title", patch)
        self.assertIn("encodeURIComponent(v.cover_path", block)


class InteractionContractTest(unittest.TestCase):
    def test_splitter_supports_pointer_capture_keyboard_and_cancel(self):
        for token in ('"pointerdown"', "setPointerCapture", '"pointercancel"', '"keydown"',
                      "aria-valuenow"):
            self.assertIn(token, JS)
        self.assertIn("touch-action:pan-y", CSS)

    def test_vertical_card_splitter_supports_pointer_and_keyboard(self):
        self.assertIn('$("#stackSplit")', JS)
        self.assertIn('row-resize', CSS)
        self.assertIn('"ArrowUp"', JS)
        self.assertIn('"ArrowDown"', JS)

    def test_settings_escape_focus_and_trigger_state(self):
        self.assertIn('aria-expanded="false"', HTML)
        self.assertIn('aria-haspopup="dialog"', HTML)
        self.assertIn('aria-modal="true"', HTML)
        self.assertIn('aria-labelledby="settingsTitle"', HTML)
        self.assertIn('id="settingsTitle"', HTML)
        self.assertIn('"Escape"', JS)
        self.assertIn("trigger.focus()", JS)
        self.assertIn("activateSettingsTab", JS)
        self.assertIn("settingsTab-", JS)
        self.assertIn("settingsTab-", HTML, "设置页应提供分类 tabs")
        self.assertIn("trapSettingsFocus", JS)
        self.assertIn("settingsReturnFocus", JS)

    def test_settings_tabs_use_roving_tabindex_and_hidden_panels(self):
        tabs = re.findall(r'<(?:button|a)[^>]*id="settingsTab-[^"]+"[^>]*>', HTML)
        self.assertGreaterEqual(len(tabs), 2, "设置页应拆分为至少两个分类 tab")
        sections = re.findall(r'<[^>]*id="settingsSection-[^"]+"[^>]*>', HTML)
        self.assertEqual(len(sections), len(tabs), "每个设置 tab 都应对应一个分区")
        selected = [tag for tag in tabs if 'aria-selected="true"' in tag]
        self.assertEqual(len(selected), 1, "初始只能选中一个设置 tab")
        self.assertEqual(sum('tabindex="0"' in tag for tag in tabs), 1,
                         "设置 tabs 必须使用 roving tabindex")
        section_ids = set(re.findall(r'id="(settingsSection-[^"]+)"', HTML))
        for tag in tabs:
            self.assertIn('role="tab"', tag)
            matched = re.search(r'aria-controls="([^"]+)"', tag)
            self.assertIsNotNone(matched, "设置 tab 缺少 aria-controls：%s" % tag)
            self.assertIn(matched.group(1), section_ids)
        for tag in sections:
            self.assertIn('role="tabpanel"', tag)
            self.assertIn("aria-labelledby=", tag)
        self.assertIn("function activateSettingsTab(", JS)
        self.assertIn("settingsSection-", JS)
        self.assertIn("settingsDirty", JS)
        self.assertIn("保存设置（有未保存修改）", JS)
        self.assertIn("function markSettingsClean(", JS)

    def test_tooltip_escape_suppresses_current_hover_until_pointer_leaves(self):
        self.assertIn("tip-dismissed", JS)
        self.assertIn("tip-dismissed", CSS)
        self.assertIn("mouseenter", JS)
        self.assertIn("mouseleave", JS, "悬停状态需显式跟踪，避免用 :hover 误判展开")
        start = JS.index("function expandedHintIcon(){")
        block = JS[start:JS.index("document.querySelectorAll(\".hint-icon\")", start)]
        self.assertIn("document.activeElement", block,
                      "Esc 必须先看当前焦点上的提示，而不是任意 hover/focus 选择器")
        self.assertIn('contains("tip-dismissed")', block,
                      "已收起的提示不能被下一次 Esc 再次命中")
        esc_start = JS.index('if(e.key!=="Escape")return;', start)
        esc = JS[esc_start:JS.index("document.querySelectorAll(\".hint-icon\")", esc_start)]
        self.assertIn("expandedHintIcon()", esc)
        self.assertNotIn(".blur()", esc, "收起提示不得把焦点丢到 body")
        self.assertNotIn('querySelector(".hint-icon.tip-open, .hint-icon:hover',
                         JS, "不得用 :hover 查询判断提示是否展开")

    def test_entity_filter_restores_focus_after_redraw(self):
        start = JS.index("function renderEntityView(){")
        block = JS[start:JS.index("function renderSearchResults", start)]
        self.assertIn("document.activeElement", block,
                      "实体筛选重绘前必须记住焦点来源")
        self.assertIn("focusedFilter", block)
        self.assertRegex(block, r"\.focus\(\s*\{\s*preventScroll:\s*true\s*\}\s*\)",
                         "重绘后必须把焦点还给新的筛选按钮，且不得滚动视口")

    def test_nested_task_buttons_do_not_trigger_row_keyboard_selection(self):
        self.assertIn("if(e.target!==el)return", JS)
        self.assertIn('role="listitem"', JS,
                      "任务行不应再用 role=button 包裹内部按钮")
        self.assertIn('id="list" role="list"', HTML)

    def test_cross_task_search_waits_for_target_player_instead_of_fixed_timeout(self):
        self.assertNotIn("setTimeout(()=>seek(t),300)", JS,
                         "跨任务搜索不得用固定 300ms 猜测播放器就绪")
        self.assertIn("pendingSeek", JS)
        self.assertIn("consumePendingSeek", JS)

    def test_settings_test_buttons_are_disabled_while_in_flight(self):
        self.assertIn("withDisabled", JS)
        for selector in ("#setModelFetch", "#setVisionTest", "#setAsrTest", "#setTest"):
            self.assertIn(f'withDisabled("{selector}"', JS,
                          f"{selector} 缺少在途禁用，连点可能重复请求上游")

    def test_result_tabs_are_linked_to_the_tabpanel(self):
        self.assertIn('id="pane" role="tabpanel"', HTML)
        self.assertIn('aria-controls="pane"', HTML)
        self.assertIn('aria-labelledby","tab-"', JS)


class TopExportAndStreamingContractTest(unittest.TestCase):
    def test_export_uses_top_button_and_role_menu(self):
        header = re.search(r"<header[^>]*>(.*?)</header>", HTML, re.S).group(1)
        self.assertNotIn('id="exportFmt"', HTML, "顶部导出格式下拉框应删除")
        self.assertIn('id="exportBtn"', header, "导出按钮应位于顶部")
        self.assertIn('id="exportMenu"', header, "导出菜单应挂在顶部按钮之后")
        self.assertLess(header.index('id="go"'), header.index('id="exportBtn"'))
        menu = re.search(r'<[^>]*id="exportMenu"[^>]*>(.*?)</(?:div|ul|section)>',
                         header, re.S)
        self.assertIsNotNone(menu, "缺少导出菜单容器")
        self.assertIn('role="menu"', header)
        items = re.findall(r'<(?:button|a)[^>]*role="menuitem"[^>]*>', menu.group(1))
        self.assertEqual(len(items), 5, "导出菜单应提供视频导出与四种格式")
        self.assertTrue(any('data-act="video"' in item for item in items),
                        "缺少视频导出菜单项")
        formats = []
        for item in items:
            matched = re.search(r'data-(?:export-)?fmt="([^"]+)"', item)
            if matched:
                formats.append(matched.group(1))
        self.assertEqual(set(formats), {"md", "srt", "vtt", "txt"})
        self.assertNotIn("#exportFmt", JS, "脚本仍引用已删除的导出格式下拉框")
        self.assertNotIn("playlistBtn", JS, "脚本仍绑定已删除的分 P 按钮")
        self.assertIn("function syncExportControls(", JS)
        self.assertIn("setExportMenuOpen(", JS)
        self.assertIn('setAttribute("aria-expanded"', JS)
        self.assertIn('window.location.href=url', JS)
        self.assertIn("exportMenuKeydown", JS)
        for key in ('"ArrowDown"', '"ArrowUp"', '"Home"', '"End"'):
            self.assertIn(key, JS, "导出菜单缺少键盘行为：%s" % key)

    def test_summary_template_controls_are_removed_everywhere(self):
        for token in ("sumTemplateBar", "sumTemplate", "sumCustomPrompt",
                      "summary-template", "summary_templates"):
            self.assertNotIn(token, HTML, "页面仍残留模板控件：%s" % token)
        for token in ("renderSummaryTemplates", "loadSummaryTemplates",
                      "summaryOptionsPayload", "SUMMARY_TEMPLATE_FALLBACK",
                      "sumTemplate", "sumCustomPrompt"):
            self.assertNotIn(token, JS, "脚本仍残留模板/补充要求逻辑：%s" % token)
        self.assertNotIn(".sum-template-bar", CSS)

    def test_qa_has_independent_status_actions(self):
        for element_id in ("qaStatus", "qaStatusText", "qaStatusTime",
                           "qaCancel", "qaRetry", "qaClearStatus"):
            self.assertIn('id="%s"' % element_id, HTML)
        self.assertIn("/qa/stream", JS)
        self.assertIn("readStreamResponse(", JS)
        self.assertIn("qaStatusHistory", JS)
        self.assertIn("qa-cursor", CSS)
        self.assertIn("prefers-reduced-motion", CSS)

    def test_search_settings_only_expose_deepseek(self):
        self.assertIn('<option value="deepseek">DeepSeek</option>', HTML)
        for provider in ("bocha", "tavily", "brave", "serper"):
            self.assertNotIn(provider, JS, "搜索设置仍包含旧服务商：%s" % provider)
        self.assertIn('search_provider:"deepseek"', JS)

    def test_local_uploads_use_octet_stream_and_never_filename_as_path(self):
        block = JS[JS.index("async function uploadLocalFile("):]
        block = block[:block.index("\n}\n") + 3]
        self.assertIn("/api/uploads?filename=", block)
        self.assertIn('"Content-Type":"application/octet-stream"', block)
        self.assertIn("uploadedPath(", block)
        self.assertIn("function desktopBridgePath(", JS)
        self.assertIn("file.path", JS)
        self.assertIn("pick_media_files", JS, "WebView2 原生文件桥接未接入")
        self.assertNotIn("file.path||file.webkitRelativePath||file.name", JS)


class NamingConsistencyContractTest(unittest.TestCase):
    def test_reprocess_and_pause_wording_avoid_retired_terms(self):
        self.assertIn("重新处理（可换引擎）", JS)
        self.assertIn("已暂停", JS)
        self.assertIn("继续处理", JS)
        self.assertNotIn("重新识别", JS)
        self.assertNotIn("检查点", JS)
        self.assertIn("生成总结", HTML)
        self.assertIn("重新生成总结", JS)

    def test_result_tab_short_names(self):
        for text in (">字幕转写</div>", ">画面转写</div>", ">关键实体</div>"):
            self.assertIn(text, HTML)


class BrandTitleLayoutContractTest(unittest.TestCase):
    """品牌标识进入标题后仍不撑破顶栏：图标固定、文字可换行收缩。"""

    def test_header_title_uses_brand_svg_as_decorative_mark(self):
        title = re.search(r"<h1[^>]*>(.*?)</h1>", HTML, re.S)
        self.assertIsNotNone(title, "网页缺少 h1")
        inner = title.group(1)
        self.assertRegex(inner, r'<img[^>]*src="/brand\.svg"[^>]*alt=""')
        self.assertNotIn("style=", inner)
        self.assertIn("视频信息提取台", re.sub(r"<[^>]+>", "", inner))

    def test_narrow_header_title_shrinks_instead_of_overflowing(self):
        rule = re.search(r"(?m)^header h1\{([^}]*)\}", CSS)
        self.assertIsNotNone(rule, "缺少 header h1 规则")
        body = rule.group(1)
        self.assertIn("display:flex", body)
        self.assertIn("align-items:center", body)
        self.assertIn("min-width:0", body)
        self.assertNotIn("nowrap", body, "标题整体禁止换行会在窄屏撑出顶栏")
        self.assertRegex(CSS, r"\.brand-mark\{[^}]*width:24px")
        self.assertRegex(CSS, r"\.brand-mark\{[^}]*height:24px")
        self.assertRegex(CSS, r"\.brand-mark\{[^}]*flex:none")
        text = re.search(r"(?m)^header h1 \.brand-text\{([^}]*)\}", CSS)
        self.assertIsNotNone(text, "标题文字缺少独立收缩规则")
        self.assertIn("min-width:0", text.group(1))
        self.assertIn("overflow-wrap:anywhere", text.group(1))


class HeaderAndJobActionsLayoutContractTest(unittest.TestCase):
    def test_task_options_live_in_settings_not_the_header_row(self):
        header = re.search(r"<header[^>]*>(.*?)</header>", HTML, re.S)
        self.assertIsNotNone(header, "缺少顶栏")
        for token in ('taskPreset', 'taskCustom', 'taskCloud', 'taskOptionSummary',
                      'taskAsr', 'taskOcr', 'taskVision', 'taskDiarization',
                      'task-options', 'task-custom', 'task-cloud'):
            self.assertNotIn(token, header.group(1), "顶栏仍出现处理方式控件：%s" % token)
        settings = HTML[HTML.index('id="settings"'):]
        for token in ('id="taskPreset"', 'id="taskCustom"', 'id="taskOptionSummary"'):
            self.assertIn(token, settings)
        self.assertRegex(CSS, r"\.import-group\{[^}]*flex:1 1 260px")
        self.assertRegex(CSS, r"\.import-group\{[^}]*min-width:min\(220px,100%\)",
                         "顶栏允许换行后，导入组仍需可读的最小宽度")
        self.assertRegex(CSS, r"#url\{[^}]*width:100%",
                         "URL 输入框应铺满导入组")
        self.assertRegex(CSS, r"\.settings \.task-custom\{[^}]*grid-template-columns",
                         "四个处理项应在设置面板内用网格铺开，不挤压顶栏")

    def test_job_actions_stay_on_one_overlay_row_without_clipping_buttons(self):
        self.assertRegex(CSS, r"\.job-acts\{[^}]*flex-wrap:nowrap",
                         "浮层操作区应保持单行，避免向上叠高盖住标题")
        self.assertRegex(CSS, r"\.job-acts\{[^}]*position:absolute",
                         "操作区应脱离文档流，不占额外行高")
        self.assertRegex(CSS, r"\.job-act\{[^}]*flex:none",
                         "操作按钮不应被压缩到不可点击")
        self.assertNotRegex(CSS, r"\.job-acts\{[^}]*overflow:hidden",
                            "操作区不得用裁剪隐藏按钮")


class NonFlowFeedbackContractTest(unittest.TestCase):
    def test_save_and_test_feedback_use_toasts_not_inline_message_rows(self):
        self.assertNotIn('id="setMsg"', HTML)
        self.assertNotIn('id="sumTestMsg"', HTML)
        self.assertNotIn('id="asrTestMsg"', HTML)
        self.assertNotIn('id="visionTestMsg"', HTML)
        self.assertNotRegex(CSS, r"\.set-msg\{")
        for token in ('toast("已保存', 'toast("测试中', 'toast("连接成功',
                      'toast("画面语义模型可用'):
            self.assertIn(token, JS)
        self.assertIn('setAttribute("role","status")', JS,
                      "toast 需要状态角色以播报非文档流提示")


class ThemePaletteContractTest(unittest.TestCase):
    """七套中文强调色：key、默认值、旧值回退与浅色按钮前景。"""

    THEMES = (
        ("mint", "品牌蓝", "#2563eb"),
        ("orange", "暖橙", "#ff9f43"),
        ("sky", "天蓝", "#6ec6f0"),
        ("cream", "奶油黄", "#f7d06b"),
        ("lavender", "薰衣草", "#b39ddb"),
        ("sakura", "樱花粉", "#ff9eb5"),
        ("rose", "玫瑰红", "#ff6b81"),
    )
    RETIRED = ("blue", "violet", "teal", "amber")

    @staticmethod
    def _rule_body(css, selector):
        match = re.search(r"(?m)^" + re.escape(selector) + r"\s*\{([^}]*)\}", css)
        if not match:
            raise AssertionError("缺少主题规则 %s" % selector)
        return match.group(1)

    def test_root_defaults_to_mint_and_exposes_exactly_seven_named_swatches(self):
        self.assertIn('<html lang="zh-CN" data-theme="light" data-accent="mint">', HTML)
        tags = re.findall(r'<button class="swatch"[^>]*>', HTML)
        self.assertEqual(len(tags), len(self.THEMES), "强调色色块数量与七套主题不一致")
        actual = []
        for tag, (key, label, _) in zip(tags, self.THEMES):
            match = re.search(r'data-a="([^"]+)"', tag)
            self.assertIsNotNone(match, "色块缺少 data-a：%s" % tag)
            actual.append(match.group(1))
            self.assertIn('aria-label="%s"' % label, tag,
                          "色块 %s 的可访问标签必须是中文名「%s」" % (key, label))
        self.assertEqual(actual, [key for key, _, _ in self.THEMES])
        for key in self.RETIRED:
            self.assertNotIn('data-a="%s"' % key, HTML)
            self.assertNotIn('[data-accent="%s"]' % key, CSS)
            self.assertNotIn('"%s"' % key, JS)
            self.assertNotIn("'%s'" % key, JS)

    def test_each_theme_defines_light_and_dark_accent_tokens(self):
        required = ("--accent", "--accent-weak", "--accent-deep", "--accent-fg", "--glow")
        for key, _, expected in self.THEMES:
            light = self._rule_body(CSS, '[data-accent="%s"]' % key)
            dark = self._rule_body(CSS, '[data-theme="dark"][data-accent="%s"]' % key)
            for name in required:
                self.assertIn(name + ":", light, "浅色主题 %s 缺少 %s" % (key, name))
                self.assertIn(name + ":", dark, "深色主题 %s 缺少 %s" % (key, name))
            dark_expected = "#3b82f6" if key == "mint" else expected
            for body, accent_expected in ((light, expected), (dark, dark_expected)):
                accent = re.search(r"--accent:\s*(#[0-9a-fA-F]{6})", body)
                self.assertIsNotNone(accent, "主题 %s 的 accent 必须是十六进制" % key)
                self.assertEqual(accent.group(1).lower(), accent_expected,
                                 "主题 %s 的 accent 必须使用指定品牌色" % key)
            self.assertRegex(light, r"--glow:rgba\(")
            self.assertRegex(dark, r"--glow:rgba\(")

    def test_keyboard_focus_uses_the_readable_ink_instead_of_the_pastel_fill(self):
        self.assertIn(":focus-visible{outline:2px solid var(--accent-ink)", CSS)

    def test_swatches_paint_the_specified_brand_colors(self):
        for key, _, expected in self.THEMES:
            self.assertRegex(
                CSS, r'\.swatch\[data-a="%s"\]\{background:%s\}' % (key, expected),
                "色块 %s 未使用指定颜色 %s" % (key, expected))

    def test_light_buttons_use_a_readable_foreground(self):
        for key, _, _ in self.THEMES:
            light = self._rule_body(CSS, '[data-accent="%s"]' % key)
            fg = re.search(r"--accent-fg:\s*(#[0-9a-fA-F]{6})", light)
            self.assertIsNotNone(fg, "浅色主题 %s 缺少前景色" % key)
            if key == "mint":
                self.assertEqual(fg.group(1).lower(), "#ffffff",
                                 "品牌蓝按钮使用白色前景")
            else:
                self.assertNotIn(fg.group(1).lower(), ("#fff", "#ffffff"),
                                 "浅色主题 %s 仍在使用白字" % key)
            dark = self._rule_body(CSS, '[data-theme="dark"][data-accent="%s"]' % key)
            dark_fg = re.search(r"--accent-fg:\s*(#[0-9a-fA-F]{6})", dark)
            self.assertIsNotNone(dark_fg, "深色主题 %s 缺少前景色" % key)
            self.assertNotIn(dark_fg.group(1).lower(), ("#fff", "#ffffff"),
                             "深色主题 %s 仍在使用白字" % key)


class LinkAndModelPickerLayoutContractTest(unittest.TestCase):
    """链接/搜索输入不弹密码与历史建议，模型工具保持紧凑且反馈不挤布局。"""

    def _input(self, element_id):
        match = re.search(r'<input[^>]*id="%s"[^>]*>' % re.escape(element_id), HTML)
        self.assertIsNotNone(match, "缺少输入框 #%s" % element_id)
        return match.group(0)

    def test_url_and_search_inputs_never_offer_password_or_history_suggestions(self):
        for element_id, input_type in (("url", "url"), ("taskSearch", "search"),
                                       ("search", "search")):
            tag = self._input(element_id)
            self.assertIn('type="%s"' % input_type, tag)
            self.assertIn('autocomplete="off"', tag)
            self.assertIn('autocorrect="off"', tag)
            self.assertIn('autocapitalize="none"', tag)
            self.assertIn('spellcheck="false"', tag)
            self.assertNotIn("current-password", tag,
                             "#%s 不得触发密码管理器历史建议" % element_id)

    def test_key_fields_have_independent_identity_and_keep_current_password(self):
        summary = self._input("setKey")
        doubao = self._input("setAsrKey")
        self.assertIn('name="summary_api_key"', summary)
        self.assertIn('name="doubao_api_key"', doubao)
        self.assertIn('autocomplete="current-password"', summary)
        self.assertIn('autocomplete="current-password"', doubao)
        self.assertNotEqual(
            re.search(r'<label for="setKey">([^<]+)</label>', HTML).group(1),
            re.search(r'<label for="setAsrKey">([^<]+)</label>', HTML).group(1),
            "AI 总结与豆包密钥必须使用独立 label，避免密码管理器串填")

    def test_model_tools_are_compact_inline_controls(self):
        self.assertIn('id="setModelFetch"', HTML)
        for token in ('id="setModelManual"', 'id="setModelAdd"',
                      "手动添加模型 ID"):
            self.assertNotIn(token, HTML,
                             "自动获取已覆盖全部模型，手动添加入口必须删除")
        self.assertIn('id="setModelHint"', HTML)
        self.assertIn("请先获取模型列表", HTML)
        self.assertRegex(CSS, r"\.field-inline\{[^}]*display:flex")
        self.assertRegex(CSS, r"\.field-inline\{[^}]*gap:var\(--s2\)")
        self.assertRegex(CSS, r"\.field-inline input\{[^}]*flex:1")
        self.assertRegex(CSS, r"#setModelFetch\{[^}]*width:100%")
        self.assertNotIn("#setModelAdd", CSS)

    def test_model_picker_feedback_never_adds_an_inline_status_row(self):
        for element_id in ("setModelMsg", "modelStatus", "providerStatus",
                           "modelFeedback"):
            self.assertNotIn('id="%s"' % element_id, HTML,
                             "模型选择反馈只允许 toast，不得新增布局节点")
        self.assertIn('toast(`已获取 ${models.length} 个模型`', JS)
        self.assertNotIn('已添加模型：', JS,
                         "手动添加入口已删除，不得保留对应提示")


class DescriptionExpandContractTest(unittest.TestCase):
    def test_long_description_can_collapse_with_bounded_height_and_synced_state(self):
        self.assertRegex(CSS, r"\.video-description-text\{[^}]*max-height:calc\(1\.6em \* 3\)")
        self.assertRegex(CSS, r"\.video-description\.expanded \.video-description-text\{[^}]*max-height:min\(34dvh,320px\)")
        self.assertIn("function applyDescriptionExpansion(", JS)
        self.assertIn("text.style.maxHeight", JS)
        self.assertIn('toggle.textContent=expanded?"收起":"展开"', JS)
        self.assertIn('setAttribute("aria-expanded",String(expanded))', JS)
        self.assertIn("descriptionState.expanded=!descriptionState.expanded", JS)


class NarrowDescriptionAndLightboxContractTest(unittest.TestCase):
    def test_description_wraps_and_is_never_display_none_at_narrow_breakpoints(self):
        self.assertRegex(CSS, r"\.video-description-text\{[^}]*overflow-wrap:anywhere")
        self.assertRegex(CSS, r"\.video-description\{[^}]*flex:0 0 auto",
                         "简介不得被播放器压缩到 0 高")
        self.assertRegex(CSS, r"\.video-description\{[^}]*min-height:calc\(1\.6em")
        self.assertRegex(CSS, r"\.video-description-toggle\{[^}]*flex:none")
        self.assertRegex(
            CSS,
            r"\.video-description\.is-clamped \.video-description-text\{[^}]*mask-image:linear-gradient")
        self.assertIn('classList.toggle("is-clamped"', JS)
        self.assertNotRegex(
            CSS,
            r"\.video-description(?![\w-])(?!\[hidden\])[^{]*\{[^}]*display:none",
            "小断点不得用 display:none 隐藏简介")

    def test_lightbox_fits_viewport_and_keeps_dark_background_without_new_library(self):
        self.assertRegex(CSS, r"\.media-lightbox-img\{[^}]*max-width:90vw")
        self.assertRegex(CSS, r"\.media-lightbox-img\{[^}]*max-height:90vh")
        self.assertRegex(CSS, r"\.media-lightbox-img\{[^}]*object-fit:contain")
        self.assertRegex(CSS, r"\.media-lightbox\{[^}]*background:rgba\(")
        self.assertIn("function openMediaLightbox(", JS)
        self.assertIn("function closeMediaLightbox(", JS)
        self.assertIn("lightboxStep", JS)
        self.assertIn("ArrowLeft", JS)
        self.assertIn("ArrowRight", JS)
        self.assertNotIn("lightbox.js", JS.lower())
        self.assertNotIn("lightbox.js", CSS.lower())


class DouyinOfficialImportCardLayoutTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.card = _by_id(DOCUMENT, "douyinCard")
        cls.status = _by_id(DOCUMENT, "douyinStatus")
        cls.actions = _by_id(DOCUMENT, "douyinActions")

    def test_collapsible_card_sits_beside_header_import(self):
        self.assertIsNotNone(self.card, "缺少“从抖音账号导入”折叠卡片")
        self.assertEqual(self.card.tag, "details")
        self.assertEqual(self.card.parent.tag, "header",
                         "折叠卡片应位于现有导入面板所在顶栏")
        header_ids = {node.attrs.get("id") for node in self.card.parent.walk()}
        self.assertIn("url", header_ids)
        self.assertIn("go", header_ids)
        summaries = [node for node in self.card.walk() if node.tag == "summary"]
        self.assertEqual(len(summaries), 1)
        self.assertIn("从抖音账号导入", _normalized_text(summaries[0]))

    def test_status_line_and_account_actions_are_wired(self):
        self.assertIsNotNone(self.status)
        self.assertEqual(self.status.attrs.get("role"), "status")
        self.assertIn("aria-live", self.status.attrs)
        self.assertIsNotNone(self.actions)
        self.assertIn("hidden", self.actions.attrs,
                      "未确认已登录前不得显示作品/收藏按钮")
        own = _by_id(DOCUMENT, "douyinOwn")
        favorites = _by_id(DOCUMENT, "douyinFav")
        self.assertIsNotNone(own)
        self.assertIsNotNone(favorites)
        self.assertIn("我的作品", _normalized_text(own))
        self.assertIn("我的收藏", _normalized_text(favorites))
        self.assertIsNotNone(_by_id(DOCUMENT, "douyinList"))

    def test_card_has_no_rights_notice_copy(self):
        text = _normalized_text(self.card)
        for word in ("版权", "授权", "权利", "合规"):
            self.assertNotIn(word, text,
                             "用户已否决权利提示/声明文案：%s" % word)

    def test_card_uses_blue_theme_tokens_and_dropdown_panel(self):
        self.assertRegex(CSS, r"\.douyin-import\{[^}]*position:relative")
        self.assertRegex(CSS, r"\.douyin-panel\{[^}]*position:absolute")
        self.assertRegex(CSS, r"\.douyin-panel\{[^}]*width:min\(")
        self.assertRegex(CSS, r"\.douyin-item:hover\{[^}]*var\(--accent\)")
        self.assertRegex(CSS, r"\.douyin-item-import")
        self.assertNotRegex(HTML, r'id="douyinCard"[^>]*\sstyle=')

    def test_card_has_independent_download_browser_status_row(self):
        state = _by_id(self.card, "douyinBrowserState")
        self.assertIsNotNone(state, "抖音卡片缺少下载浏览器登录态行")
        self.assertIn("下载浏览器", _normalized_text(state))
        login = _by_id(self.card, "douyinBrowserLogin")
        self.assertIsNotNone(login, "下载浏览器缺少“登录浏览器”按钮")
        self.assertIn("登录浏览器", _normalized_text(login))
        self.assertIn("hidden", login.attrs, "已登录时按钮初始应隐藏")
        refresh = _by_id(self.card, "douyinBrowserRefresh")
        self.assertIsNotNone(refresh, "下载浏览器状态行缺少刷新按钮")
        self.assertIn("刷新", refresh.attrs.get("aria-label", ""))
        self.assertRegex(
            CSS, r"\.douyin-browser-state(?:,\.account-browser-state)?\{")
        self.assertRegex(
            CSS, r"\.douyin-browser-state\.ok,\.account-browser-state\.ok"
                 r"\{[^}]*var\(--ok\)")
        self.assertRegex(
            CSS, r"\.douyin-browser-state\.warn,\.account-browser-state\.warn"
                 r"\{[^}]*var\(--warn\)")
        # 官方 CLI 授权行仍独立存在，不能被下载浏览器行替代。
        self.assertIsNotNone(self.status)
        self.assertIn("CLI", _normalized_text(self.status))


class DouyinScanLoginAndBatchLayoutTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.card = _by_id(DOCUMENT, "douyinCard")
        cls.dialog = _by_id(DOCUMENT, "accountLoginDialog")

    def test_qr_modal_reuses_the_existing_dialog_shell(self):
        self.assertIsNotNone(self.dialog, "缺少扫码登录模态框")
        self.assertEqual(self.dialog.tag, "dialog")
        self.assertIn("app-dialog", self.dialog.attrs.get("class", ""),
                      "扫码模态框必须沿用现有 dialog 外观")
        self.assertIn("aria-labelledby", self.dialog.attrs)
        self.assertIn("aria-describedby", self.dialog.attrs)
        qr = _by_id(DOCUMENT, "accountQrImage")
        self.assertIsNotNone(qr)
        self.assertEqual(qr.tag, "img")
        self.assertIn("二维码", qr.attrs.get("alt", ""))
        hint = _by_id(DOCUMENT, "accountLoginHint")
        text = _normalized_text(hint)
        self.assertIn("扫一扫", text)
        self.assertIn("二维码", text)
        self.assertIn("登录", text)
        countdown = _by_id(DOCUMENT, "accountLoginCountdown")
        self.assertEqual(countdown.attrs.get("role"), "status")
        self.assertIn("aria-live", countdown.attrs)
        retry = _by_id(DOCUMENT, "accountLoginRetry")
        self.assertIn("重新获取二维码", _normalized_text(retry))
        self.assertIn("hidden", retry.attrs, "重试按钮只在过期/失败后出现")
        cancel = _by_id(DOCUMENT, "accountLoginCancel")
        self.assertIn("取消", _normalized_text(cancel))
        self.assertIn("autofocus", cancel.attrs, "打开模态框后焦点应落在可操作按钮上")

    def test_tabs_load_more_and_batch_controls_exist(self):
        tabs = _by_id(DOCUMENT, "douyinActions")
        self.assertEqual(tabs.attrs.get("role"), "tablist")
        own = _by_id(DOCUMENT, "douyinOwn")
        favorites = _by_id(DOCUMENT, "douyinFav")
        self.assertEqual(own.attrs.get("role"), "tab")
        self.assertEqual(favorites.attrs.get("role"), "tab")
        self.assertEqual(own.attrs.get("aria-selected"), "true")
        self.assertEqual(favorites.attrs.get("aria-selected"), "false")
        body = _by_id(DOCUMENT, "douyinBody")
        self.assertEqual(body.attrs.get("role"), "tabpanel")
        self.assertIn("hidden", body.attrs, "未登录时不得展示作品面板")
        more = _by_id(DOCUMENT, "douyinMore")
        self.assertIn("加载更多", _normalized_text(more))
        self.assertIn("hidden", more.attrs)
        end = _by_id(DOCUMENT, "douyinEnd")
        self.assertIn("已全部加载", _normalized_text(end))
        self.assertIn("hidden", end.attrs)
        select_all = _by_id(DOCUMENT, "douyinSelectAll")
        self.assertIn("全选", _normalized_text(select_all))
        self.assertEqual(select_all.attrs.get("aria-pressed"), "false")
        batch = _by_id(DOCUMENT, "douyinImportSelected")
        self.assertIn("导入所选", _normalized_text(batch))
        self.assertIn("disabled", batch.attrs, "未选中时批量按钮不可点")
        self.assertIsNotNone(_by_id(DOCUMENT, "douyinProgress"))
        login = _by_id(DOCUMENT, "douyinLogin")
        self.assertIn("扫码登录", _normalized_text(login))
        self.assertIn("hidden", login.attrs)

    def test_panel_and_modal_carry_no_rights_notice_copy(self):
        for node in (self.card, self.dialog):
            text = _normalized_text(node)
            for word in ("版权", "授权", "权利", "合规"):
                self.assertNotIn(word, text,
                                 "用户已否决权利提示/声明文案：%s" % word)

    def test_row_template_has_checkbox_and_single_import_button(self):
        start = JS.index("function douyinItemRow(item,index){")
        block = JS[start:JS.index("\n}\n", start)]
        self.assertIn("douyin-item-select", block)
        self.assertIn('type="checkbox"', block)
        self.assertIn("douyin-item-import", block)
        self.assertIn('target="_blank"', block,
                      "条目标题应是可点击原始链接")
        self.assertIn('rel="noopener noreferrer"', block)
        self.assertIn("douyin-item-kind", block, "图文条目需要小徽标")
        self.assertIn("图文", block)

    def test_bili_row_template_links_to_original_video(self):
        start = JS.index("function biliItemRow(item,index){")
        block = JS[start:JS.index("\n}\n", start)]
        self.assertIn('target="_blank"', block)
        self.assertIn('rel="noopener noreferrer"', block)
        self.assertIn("douyin-item-title", block)

    def test_images_badge_and_title_link_use_blue_tokens(self):
        self.assertIn("--badge-blue:", CSS, "图文徽标需要独立蓝色令牌")
        self.assertRegex(CSS, r"\.douyin-item-kind\{[^}]*color:var\(--badge-blue\)")
        self.assertRegex(CSS, r"a\.douyin-item-title\{[^}]*text-decoration:none")
        self.assertRegex(CSS, r"\.douyin-item-title-row\{[^}]*display:flex")

    def test_blue_theme_styles_for_tabs_selection_and_qr(self):
        self.assertRegex(CSS, r'\.douyin-tab\[aria-selected="true"\]\{[^}]*var\(--accent')
        self.assertRegex(CSS, r"\.douyin-item\.failed\{[^}]*var\(--err\)")
        self.assertRegex(CSS, r"\.douyin-item-select\{[^}]*accent-color:var\(--accent\)")
        self.assertRegex(CSS, r"\.account-qr\{[^}]*display:flex")
        self.assertRegex(CSS, r"\.account-qr-img\{[^}]*width:")
        self.assertRegex(CSS, r"\.douyin-more\{")
        self.assertRegex(CSS, r"\.douyin-end\{")
        self.assertRegex(CSS, r"\.douyin-progress\{")
        self.assertRegex(CSS, r"\.account-login-countdown\{")
        self.assertNotRegex(HTML, r'id="accountLoginDialog"[^>]*\sstyle=')


class BiliDiscoveryCardLayoutTest(unittest.TestCase):
    """B站发现列表复用抖音卡片版式，走同一套作业/分页/批量导入控件。"""

    @classmethod
    def setUpClass(cls):
        cls.card = _by_id(DOCUMENT, "biliCard")

    def test_card_is_a_header_dropdown_with_two_source_tabs(self):
        self.assertIsNotNone(self.card, "缺少“从 B站账号导入”折叠卡片")
        self.assertEqual(self.card.tag, "details")
        self.assertEqual(self.card.parent.tag, "header")
        tabs = _by_id(DOCUMENT, "biliActions")
        self.assertIsNotNone(tabs)
        self.assertEqual(tabs.attrs.get("role"), "tablist")
        expected = {"biliOwn": "我的作品", "biliFav": "我的收藏"}
        for element_id, label in expected.items():
            tab = _by_id(DOCUMENT, element_id)
            self.assertIsNotNone(tab, "缺少 #%s" % element_id)
            self.assertEqual(tab.attrs.get("role"), "tab")
            self.assertIn(label, _normalized_text(tab))
        self.assertIsNone(_by_id(DOCUMENT, "biliLater"),
                          "B站“稍后再看”tab 必须从面板删除")
        self.assertIsNone(_by_id(DOCUMENT, "biliHistory"),
                          "B站“观看历史”tab 必须从面板删除")
        self.assertEqual(_by_id(DOCUMENT, "biliOwn").attrs.get("aria-selected"),
                         "true")
        self.assertEqual(_by_id(DOCUMENT, "biliFav").attrs.get("aria-selected"),
                         "false")
        self.assertEqual(len(tabs.children), 2,
                         "B站来源 tabs 与抖音统一为我的作品与我的收藏")

    def test_later_and_history_tab_loading_logic_is_removed_from_panel(self):
        self.assertNotIn('#biliLater', JS, "面板不得再绑定稍后再看入口")
        self.assertNotIn('"稍后再看"', JS, "面板文案不得再出现稍后再看")
        self.assertNotIn('#biliHistory', JS, "面板不得再绑定观看历史入口")
        self.assertNotIn('biliSelectSource("history")', JS)
        self.assertIn('const BILI_SOURCES=["own","fav"]', JS)
        start = JS.index("async function biliPrefetchBoth(){")
        block = JS[start:JS.index("\n}\n", start)]
        self.assertIn('const sources=["own"]', block,
                      "展开 B站卡片只预取我的作品")
        self.assertNotIn('"later"', block)
        self.assertNotIn('"history"', block)

    def test_body_has_list_pagination_batch_progress_and_login(self):
        body = _by_id(DOCUMENT, "biliBody")
        self.assertEqual(body.attrs.get("role"), "tabpanel")
        self.assertIn("hidden", body.attrs)
        self.assertIsNotNone(_by_id(DOCUMENT, "biliList"))
        folder_bar = _by_id(DOCUMENT, "biliFolderBar")
        self.assertIsNotNone(folder_bar, "收藏夹 tab 缺少收藏夹下拉容器")
        self.assertIn("hidden", folder_bar.attrs)
        folder_select = _by_id(DOCUMENT, "biliFolderSelect")
        self.assertEqual(folder_select.tag, "select")
        self.assertIn("收藏夹", folder_select.attrs.get("aria-label", ""))
        end = _by_id(DOCUMENT, "biliEnd")
        self.assertIn("已全部加载", _normalized_text(end))
        self.assertIn("hidden", end.attrs)
        more = _by_id(DOCUMENT, "biliMore")
        self.assertIn("加载更多", _normalized_text(more))
        self.assertIn("hidden", more.attrs)
        select_all = _by_id(DOCUMENT, "biliSelectAll")
        self.assertEqual(select_all.attrs.get("aria-pressed"), "false")
        self.assertIn("全选", _normalized_text(select_all))
        batch = _by_id(DOCUMENT, "biliImportSelected")
        self.assertIn("导入所选", _normalized_text(batch))
        self.assertIn("disabled", batch.attrs)
        self.assertIsNotNone(_by_id(DOCUMENT, "biliProgress"))
        login = _by_id(DOCUMENT, "biliLogin")
        self.assertIn("扫码登录", _normalized_text(login))
        self.assertIn("hidden", login.attrs)
        for element_id in ("biliStatus", "biliAccountBar", "biliAccountId",
                           "biliAccountSwitch"):
            self.assertIsNotNone(_by_id(DOCUMENT, element_id),
                                 "缺少 #%s" % element_id)

    def test_card_uses_douyin_tokens_and_has_no_inline_style(self):
        self.assertRegex(CSS, r"\.bili-import\{[^}]*position:relative")
        self.assertNotRegex(HTML, r'id="biliCard"[^>]*\sstyle=')
        for word in ("版权", "授权", "权利", "合规"):
            self.assertNotIn(word, _normalized_text(self.card),
                             "B站发现卡片不得加入权利提示文案：%s" % word)

    def test_row_template_has_checkbox_and_single_import_button(self):
        start = JS.index("function biliItemRow(item,index){")
        block = JS[start:JS.index("\n}\n", start)]
        self.assertIn("douyin-item-select", block)
        self.assertIn('type="checkbox"', block)
        self.assertIn("douyin-item-import", block)


class AccountPlatformUiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.system = _by_id(DOCUMENT, "settingsSection-system")

    def test_system_page_has_two_platform_account_rows(self):
        self.assertIsNotNone(self.system)
        card = _by_id(self.system, "accountCard")
        self.assertIsNotNone(card, "本机环境页缺少“平台账号”卡片")
        for platform, name in (("douyin", "抖音"), ("bili", "B站")):
            row = _by_id(card, "accountRow-%s" % platform)
            self.assertIsNotNone(row, "缺少 %s 账号行" % name)
            self.assertIn(name, _normalized_text(row))
            for suffix in ("Badge", "Meta", "Update", "Incompat", "Actions",
                           "Install"):
                self.assertIsNotNone(
                    _by_id(card, "account%s-%s" % (suffix, platform)),
                    "%s 行缺少 account%s-%s" % (name, suffix, platform))
        self.assertIn("抖音", _normalized_text(card))
        self.assertIn("B站", _normalized_text(card))

    def test_generic_login_and_switch_confirmation_dialogs(self):
        dialog = _by_id(DOCUMENT, "accountLoginDialog")
        self.assertIsNotNone(dialog)
        self.assertEqual(dialog.tag, "dialog")
        self.assertIn("app-dialog", dialog.attrs.get("class", ""))
        self.assertIn("aria-labelledby", dialog.attrs)
        self.assertIn("aria-describedby", dialog.attrs)
        confirm = _by_id(DOCUMENT, "accountConfirmDialog")
        self.assertIsNotNone(confirm, "缺少切换/退出确认框")
        self.assertEqual(confirm.tag, "dialog")
        self.assertIn("app-dialog", confirm.attrs.get("class", ""))
        self.assertIn("aria-labelledby", confirm.attrs)
        self.assertIn("aria-describedby", confirm.attrs)
        self.assertIn("退出", _normalized_text(_by_id(DOCUMENT, "accountConfirmMessage")))
        self.assertIn("取消", _normalized_text(_by_id(DOCUMENT, "accountConfirmCancel")))
        self.assertTrue(_normalized_text(_by_id(DOCUMENT, "accountConfirmOk")))

    def test_douyin_logged_in_card_exposes_account_and_switch_entry(self):
        bar = _by_id(DOCUMENT, "douyinAccountBar")
        self.assertIsNotNone(bar, "抖音卡片缺少账号标识行")
        self.assertIn("hidden", bar.attrs, "未登录时账号行必须隐藏")
        self.assertIsNotNone(_by_id(DOCUMENT, "douyinAccountId"))
        switch = _by_id(DOCUMENT, "douyinAccountSwitch")
        self.assertIn("切换账号", _normalized_text(switch))

    def test_douyin_account_row_has_separate_download_browser_controls(self):
        row = _by_id(DOCUMENT, "accountRow-douyin")
        self.assertIsNotNone(row)
        state = _by_id(row, "accountBrowserState-douyin")
        self.assertIsNotNone(state, "抖音账号卡缺少下载浏览器登录态行")
        self.assertIn("下载浏览器", _normalized_text(state))
        login = _by_id(row, "accountBrowserLogin-douyin")
        self.assertIsNotNone(login, "抖音账号卡缺少“登录浏览器”按钮")
        self.assertIn("登录浏览器", _normalized_text(login))
        self.assertIn("hidden", login.attrs)
        refresh = _by_id(row, "accountBrowserRefresh-douyin")
        self.assertIsNotNone(refresh, "抖音账号卡缺少下载浏览器刷新按钮")
        self.assertIn("刷新", refresh.attrs.get("aria-label", ""))
        self.assertRegex(CSS, r"\.account-browser\{")
        self.assertRegex(CSS, r"\.account-browser-state\{")
        self.assertIsNone(_by_id(row, "accountBrowserState-bili"),
                          "B站账号卡不应出现下载浏览器登录态行")

    def test_account_styles_cover_badges_update_and_incompatible_notice(self):
        self.assertRegex(CSS, r"\.account-row\{")
        self.assertRegex(CSS, r"\.account-badge\{")
        self.assertRegex(CSS, r"\.account-update\{[^}]*var\(--warn")
        self.assertRegex(CSS, r"\.account-incompat\{[^}]*var\(--err\)")
        self.assertRegex(CSS, r"\.douyin-status\.error\{[^}]*var\(--err\)")
        self.assertRegex(CSS, r"\.account-install\{")
        self.assertRegex(CSS, r"\.account-install a\{")
        self.assertRegex(CSS, r"\.account-install-note\{")
        self.assertRegex(CSS, r"\.account-install-progress\{")
        self.assertRegex(CSS, r"\.account-install-progress \.dl-bar\{")
        for platform in ("douyin", "bili"):
            self.assertIsNotNone(
                _by_id(DOCUMENT, "accountInstallNote-%s" % platform),
                "缺少一键安装副标 %s" % platform)
            self.assertIsNotNone(
                _by_id(DOCUMENT, "accountInstallProgress-%s" % platform),
                "缺少一键安装进度 %s" % platform)
            self.assertIsNotNone(
                _by_id(DOCUMENT, "accountInstallBar-%s" % platform),
                "缺少一键安装进度条 %s" % platform)
        self.assertNotRegex(HTML, r'id="accountLoginDialog"[^>]*\sstyle=')
    def test_pending_highlight_is_separate_from_settled_aria_and_counter(self):
        self.assertIn("pendingIndex", JS)
        self.assertIn("settledIndex", JS)
        self.assertIn("carouselAtTarget", JS)
        self.assertIn('"scrollend"', JS)
        self.assertIn("scrollsnapchanging", JS)
        self.assertRegex(CSS, r"\.carousel-dot\.pending")
        self.assertRegex(CSS, r"\.asset-thumb\.pending")

    def test_asset_strip_is_compact_and_keeps_player_min_height(self):
        self.assertRegex(CSS, r"\.asset-preview\{[^}]*max-height:1[01][0-9]px")
        self.assertRegex(CSS, r"\.asset-thumb img,\.asset-thumb-ph\{[^}]*width:72px;height:40px")
        self.assertRegex(CSS, r"\.asset-thumb-fail\{[^}]*width:72px;height:40px")
        self.assertRegex(CSS, r"\.player-wrap\.carousel-active\{[^}]*min-height:clamp\(")
        self.assertRegex(CSS, r"\.center-stack\{[^}]*grid-template-rows:minmax\(180px,var\(--h-video,1\.15fr\)\) 10px minmax\(220px,1fr\)")

    def test_frame_preview_is_positioned_in_js_and_supports_motion(self):
        self.assertIn("function positionFramePreview(", JS)
        self.assertIn("dataset.placement", JS)
        self.assertIn("framePreviewVideo", HTML)
        self.assertIn("motion_url", JS)
        self.assertRegex(CSS, r"\.frame-preview\{[^}]*right:auto")
        self.assertRegex(CSS, r"\.frame-preview video\{[^}]*width:100%")
        self.assertRegex(CSS, r"\.frame-preview video\{[^}]*object-fit:contain")
        self.assertRegex(CSS, r"\.frame-preview\{[^}]*z-index:10000",
                         "预览必须盖过所有面板，不得再被高层级卡片遮挡")

    def test_frame_preview_is_body_level_outside_backdrop_filter_containing_block(self):
        node = _by_id(DOCUMENT, "framePreview")
        self.assertIsNotNone(node)
        self.assertEqual(node.parent.tag, "body",
                         "fixed 预览必须挂在 body 顶层，避免 backdrop-filter 改写包含块")
        ancestor = node.parent
        while ancestor is not None:
            self.assertNotIn("transcript-card", ancestor.classes(),
                             "预览不得位于 backdrop-filter 卡片内部")
            ancestor = ancestor.parent
        self.assertIn('<script src="/config.js"></script>', HTML)

    def test_live_slide_has_manual_autoplay_fallback(self):
        self.assertIn("playCarouselMotion", JS)
        self.assertIn("media-autoplay", JS)
        self.assertRegex(CSS, r"\.media-autoplay\[hidden\]\{display:none\}")


if __name__ == "__main__":
    unittest.main()


class ProgressThumbLayeringTest(unittest.TestCase):
    def test_playhead_thumb_is_above_chapter_dots(self):
        thumb = re.search(r"\.pb-thumb\{([^}]*)\}", CSS).group(1)
        chapters = re.search(r"\.pb-chapters\{([^}]*)\}", CSS).group(1)
        self.assertIn("z-index:2", thumb)
        self.assertIn("z-index:1", chapters,
                      "播放圆点必须高于章节圆点，不能被章节层盖住")


class CenterColumnDockingAndDescriptionLayoutTest(unittest.TestCase):
    """中栏停靠：单一玻璃底板、可收缩行高、图片 contain、简介按钮常驻。"""

    @classmethod
    def setUpClass(cls):
        cls.section = _css_section(CENTER_LAYOUT_SECTION_MARKER)

    def test_center_column_uses_one_glass_surface_so_card_corners_cannot_show_dark_triangles(self):
        section = self.section
        self.assertTrue(section, "缺少中心列停靠/简介布局的新样式段")
        self.assertRegex(section, r"@media \(min-width:\s*900px\)\{")
        stack = re.search(r"\.center-stack\{([^}]*)\}", section)
        self.assertIsNotNone(stack, "中栏必须有自己的玻璃底板")
        self.assertIn("background:var(--glass-panel)", stack.group(1))
        self.assertIn("border-radius:var(--radius-lg)", stack.group(1))
        cards = re.search(
            r"\.center-stack>\.video-card,\s*"
            r"\.center-stack>\.transcript-card\{([^}]*)\}", section)
        self.assertIsNotNone(cards, "两张停靠卡片必须在同一段里取消独立底板")
        for token in ("background:transparent", "box-shadow:none",
                      "-webkit-backdrop-filter:none", "backdrop-filter:none"):
            self.assertIn(token, cards.group(1),
                          "卡片独立底板/投影会重新露出圆角接缝：%s" % token)

    def test_grid_rows_shrink_on_short_windows_instead_of_clipping_card_corners(self):
        section = self.section
        self.assertRegex(
            section,
            r"\.center-stack\{[^}]*grid-template-rows:minmax\(min\(180px,42%\),"
            r"var\(--h-video,1\.15fr\)\) 10px minmax\(min\(220px,48%\),1fr\)")
        self.assertRegex(
            section,
            r"\.center-stack\.carousel-active\{[^}]*grid-template-rows:"
            r"minmax\(min\(clamp\(240px,38dvh,460px\),52%\),1\.4fr\)")

    def test_player_and_asset_strip_can_shrink_so_content_is_not_clipped(self):
        section = self.section
        self.assertRegex(section,
                         r"\.video-card>\.player-wrap\{[^}]*min-height:min\(clamp\(")
        self.assertRegex(section,
                         r"\.video-card>\.player-wrap\.carousel-active\{[^}]*min-height:min\(")
        self.assertRegex(section,
                         r"\.video-card>\.asset-preview\{[^}]*flex:0 1 auto")
        self.assertRegex(section,
                         r"\.video-card>\.asset-preview\{[^}]*overflow-y:auto")

    def test_carousel_images_are_always_contained(self):
        section = self.section
        self.assertNotIn("object-fit:cover", section,
                         "轮播图片/实况不得再切 cover 裁切")
        self.assertRegex(
            section,
            r"\.carousel-slide img,\.carousel-slide video\{[^}]*object-fit:contain\}")
        self.assertRegex(
            section,
            r"\.carousel-slide img\.fit-cover[^{]*\{[^}]*object-fit:contain\}")
        self.assertNotRegex(CSS, r"\.carousel-slide \.fit-cover\{[^}]*object-fit:cover\}")

    def test_expanded_description_keeps_toggle_outside_the_scrollable_text(self):
        section = self.section
        self.assertRegex(section, r"\.video-card>\.video-description\{[^}]*height:auto")
        self.assertRegex(section,
                         r"\.video-card>\.video-description\{[^}]*max-height:var\(--desc-h\)")
        self.assertRegex(section, r"\.video-card>\.video-description\{[^}]*flex:0 1 auto")
        self.assertRegex(section,
                         r"\.video-card>\.video-description\{[^}]*min-height:calc\(1\.6em",
                         "简介至少保留一行正文加按钮高度，不能被压缩到 0")
        self.assertRegex(
            section,
            r"\.video-card>\.video-description\.expanded\{[^}]*max-height:min\(30dvh,280px\)")
        self.assertRegex(
            section,
            r"\.video-card>\.video-description\.expanded \.video-description-text\{"
            r"[^}]*flex:1 1 auto")
        self.assertRegex(
            section,
            r"\.video-card>\.video-description\.expanded \.video-description-text\{"
            r"[^}]*min-height:0")
        self.assertRegex(
            section,
            r"\.video-card>\.video-description\.expanded \.video-description-text\{"
            r"[^}]*overflow-y:auto")
        self.assertRegex(
            section,
            r"\.video-card>\.video-description \.video-description-toggle\{[^}]*flex:0 0 auto")
        self.assertRegex(CSS, r"\.video-description\{[^}]*overflow:hidden")

    def test_description_toggle_is_a_later_sibling_of_the_scrollable_text(self):
        box = _by_id(DOCUMENT, "videoDescription")
        text = _by_id(DOCUMENT, "videoDescriptionText")
        toggle = _by_id(DOCUMENT, "videoDescriptionToggle")
        self.assertIsNotNone(box)
        self.assertIsNotNone(text)
        self.assertIsNotNone(toggle)
        self.assertIs(toggle.parent, box)
        self.assertIs(text.parent, box)
        self.assertLess(box.children.index(text), box.children.index(toggle))
        self.assertFalse(any(node is toggle for node in text.walk()),
                         "按钮不能放在会滚动的文本节点里")


class RootBackgroundContractTest(unittest.TestCase):
    def test_root_background_uses_theme_token(self):
        # 底色放在 html（canvas）并跟随主题令牌；body 透明以透出全局渐变。
        self.assertRegex(CSS, r"html\{[^}]*background:var\(--bg\)")
        self.assertNotRegex(CSS, r"html\{[^}]*background:#000")

    def test_light_theme_declares_light_color_scheme(self):
        self.assertRegex(CSS, r'\[data-theme="light"\]\{[^}]*color-scheme:light')
        self.assertRegex(CSS, r'\[data-theme="dark"\]\{[^}]*color-scheme:dark')


class DiscoveryProgressUiContractTest(unittest.TestCase):
    """后台更新徽标、面板互斥与面板内小徽标的静态契约。"""

    def test_job_badges_exist_hidden_and_share_one_style(self):
        for element_id in ("douyinJobBadge", "biliJobBadge"):
            node = _by_id(DOCUMENT, element_id)
            self.assertIsNotNone(node, "缺少 #%s" % element_id)
            self.assertIn("hidden", node.attrs, "#%s 默认必须隐藏" % element_id)
            self.assertIn("后台正在更新…", _normalized_text(node))
            self.assertIn("douyin-job-badge", node.classes())
        self.assertRegex(
            CSS,
            r"\.douyin-job-badge\{[^}]*display:inline-flex[^}]*align-items:center")

    def test_badge_cleanup_is_wired_to_tab_close_task_and_cancel(self):
        for token in ("discoveryBadgeShow", "discoveryBadgeHide",
                      "discoveryBadgeReset", "discoveryBadgeSync"):
            self.assertIn(token, JS, "缺少徽标状态函数 %s" % token)
        cancel_start = JS.index("function cliJobCancelPlatform(platform){")
        cancel_block = JS[cancel_start:JS.index("\n}\n", cancel_start)]
        self.assertIn("discoveryBadgeReset(platform)", cancel_block,
                      "取消平台作业必须清理平台徽标")
        all_start = JS.index("function cliJobCancelAll(){")
        all_block = JS[all_start:JS.index("\n}\n", all_start)]
        self.assertIn('discoveryBadgeReset("douyin")', all_block)
        self.assertIn('discoveryBadgeReset("bili")', all_block)
        invalidation = JS[JS.index("function douyinInvalidateCache(){"):
                          JS.index("function biliInvalidateCache(){")]
        self.assertIn("discoveryBadgeReset", invalidation,
                      "退出/失效缓存必须清理徽标")

    def test_opening_one_card_closes_the_other_details_element(self):
        helper_start = JS.index("function closeOtherDiscoveryCard(")
        helper = JS[helper_start:JS.index("\n}\n", helper_start)]
        self.assertIn('$("#douyinCard")', helper)
        self.assertIn('$("#biliCard")', helper)
        self.assertIn("open=false", helper.replace(" ", ""))
        for header, keep in (("async function douyinOpenCard(){", "douyin"),
                             ("async function biliOpenCard(){", "bili")):
            start = JS.index(header)
            block = JS[start:JS.index("\n}\n", start)]
            self.assertIn(
                'closeOtherDiscoveryCard("%s")' % keep, block,
                "%s 必须先关闭另一个发现面板" % header)


class HintIconGeometryContractTest(unittest.TestCase):
    """提示图标：外层圆框与内层图标共用规格并严格居中。"""

    def test_hint_icon_ring_and_glyph_use_shared_tokens(self):
        self.assertRegex(CSS, r"--hint-icon-size:18px")
        self.assertRegex(CSS, r"--hint-icon-glyph:14px")
        ring = re.search(r"\.hint-icon\{([^}]*)\}", CSS)
        self.assertIsNotNone(ring)
        body = ring.group(1)
        for declaration in ("width:var(--hint-icon-size)",
                            "height:var(--hint-icon-size)",
                            "display:inline-flex",
                            "align-items:center",
                            "justify-content:center",
                            "box-sizing:border-box",
                            "padding:0"):
            self.assertIn(declaration, body.replace(" ", ""),
                          "提示图标外框缺少统一规格：%s" % declaration)
        glyph = re.search(r"\.hint-icon\s*>\s*\.ico\{([^}]*)\}", CSS)
        self.assertIsNotNone(glyph, "内层图标必须由同一选择器统一尺寸")
        glyph_body = glyph.group(1)
        self.assertIn("width:var(--hint-icon-glyph)", glyph_body.replace(" ", ""))
        self.assertIn("height:var(--hint-icon-glyph)", glyph_body.replace(" ", ""))
        self.assertIn("display:block", glyph_body.replace(" ", ""))

    def test_every_hint_button_uses_the_same_sm_glyph(self):
        buttons = re.findall(r'<button class="hint-icon"[\s\S]*?</button>', HTML)
        self.assertGreaterEqual(len(buttons), 10,
                                "提示图标数量异常，契约需要覆盖所有提示按钮")
        for button in buttons:
            self.assertEqual(button.count('class="ico sm"'), 1,
                             "每个提示图标必须恰好包含一个 .ico.sm：%s" % button[:80])


class SettingsActionLayoutContractTest(unittest.TestCase):
    """设置页操作按钮：成组一行、36px 高、右对齐、上下/左右留白一致。"""

    def _rule(self, selector):
        match = re.search(re.escape(selector) + r"\{([^}]*)\}", CSS)
        self.assertIsNotNone(match, "缺少规则 %s" % selector)
        return match.group(1).replace(" ", "")

    def test_action_group_tokens_and_alignment(self):
        self.assertRegex(CSS, r"--action-gap:var\(--s2\)")
        self.assertRegex(CSS, r"--action-pad:var\(--s3\)")
        pair = self._rule(".btn-pair")
        self.assertIn("display:flex", pair)
        self.assertIn("flex-wrap:nowrap", pair)
        self.assertIn("justify-content:flex-end", pair)
        self.assertIn("gap:var(--action-gap)", pair)
        self.assertIn("padding:var(--action-pad)00", pair,
                      "按钮组顶部留白必须使用统一变量")
        self.assertIn("flex:00auto", self._rule(".btn-pair .btn"))
        self.assertIn("height:var(--ctrl-h)", self._rule(".btn-pair .btn"))
        details_pair = self._rule(
            ".settings details:not(.terms-editor)>.btn-pair")
        self.assertIn("padding:var(--action-pad)var(--action-pad)0", details_pair)

    def test_setting_rows_and_sponsor_actions_push_buttons_right(self):
        row = self._rule(".settings .setting-row>.btn")
        self.assertIn("height:var(--ctrl-h)", row)
        self.assertIn("margin-left:auto", row)
        sponsor = self._rule(".sponsor-actions")
        self.assertIn("display:flex", sponsor)
        self.assertIn("justify-content:flex-end", sponsor)
        self.assertIn("gap:var(--action-gap)", sponsor)
        self.assertIn("height:var(--ctrl-h)",
                      self._rule(".sponsor-actions .btn"))

    def test_browser_login_and_refresh_share_one_36px_row(self):
        actions = self._rule(".douyin-browser-actions,.account-browser-actions")
        self.assertIn("display:inline-flex", actions)
        self.assertIn("align-items:center", actions)
        self.assertIn("gap:var(--action-gap)", actions)
        self.assertIn("height:var(--ctrl-h)",
                      self._rule(".douyin-browser-login,.account-browser-login"))
        refresh = self._rule(".douyin-browser-refresh,.account-browser-refresh")
        self.assertIn("width:var(--ctrl-h)", refresh)
        self.assertIn("height:var(--ctrl-h)", refresh)
        for panel, login_id, refresh_id in (
                ("douyinCard", "douyinBrowserLogin", "douyinBrowserRefresh"),
                ("accountBrowser-douyin", "accountBrowserLogin-douyin",
                 "accountBrowserRefresh-douyin")):
            login = _by_id(DOCUMENT, login_id)
            refresh_btn = _by_id(DOCUMENT, refresh_id)
            self.assertIsNotNone(login)
            self.assertIsNotNone(refresh_btn)
            self.assertIs(login.parent, refresh_btn.parent,
                          "%s 的登录浏览器与刷新图标必须在同一操作组" % panel)
            self.assertEqual(login.parent.attrs.get("class"),
                             refresh_btn.parent.attrs.get("class"))
