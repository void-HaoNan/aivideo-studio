# -*- coding: utf-8 -*-
"""前端契约回归：请求代次守卫生效、SSE 事件隔离、错误体解析。

项目无前端测试框架，因此对 web/app.js 做静态契约断言：不联网、不启动服务、
不读写真实配置或数据库。断言只锁定行为特征，不约束具体排版。
其中 DeepLinkAndSourceLinkContractTest 锁定 ?vid= 深链与任务行原链接的安全契约。
"""
import importlib.util
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_JS = os.path.join(ROOT, "web", "app.js")


def _read_source():
    with open(APP_JS, encoding="utf-8") as f:
        return f.read()


def _function_block(src, header):
    """截取顶层函数：从 header 到下一个顶格 `}` 行（app.js 的排版约定）。"""
    start = src.index(header)
    end = src.index("\n}\n", start) + 3
    return src[start:end]


def _arrow_block(src, header):
    """截取顶层箭头处理器：从 header 到下一个顶格 `};` 行。"""
    start = src.index(header)
    end = src.index("\n};", start) + 3
    return src[start:end]


class RaceGuardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()

    def test_select_discards_response_after_task_switch(self):
        block = _function_block(self.src, "async function select(id, opts={}){")
        self.assertRegex(block, r"(?:\+\+\s*selectSeq|selectSeq\s*\+\+)")
        guard = re.search(
            r"if\s*\(\s*seq\s*!==\s*selectSeq\s*\|\|\s*current\s*!==\s*id\s*\)\s*return;",
            block)
        self.assertIsNotNone(guard, "select 缺少代次+任务守卫")
        self.assertLess(block.index("/timeline"), guard.start())
        self.assertLess(guard.start(), block.index("data=d"))
        # 不允许把响应直接赋给 data 后再校验（校验必须发生在落库之前）
        self.assertNotIn("data=await", block)

    def test_load_summary_binds_request_to_task_and_generation(self):
        block = _function_block(self.src, "async function loadSummary(pending=false){")
        self.assertIn("const id=current", block)
        self.assertRegex(block, r"(?:\+\+\s*summarySeq|summarySeq\s*\+\+)")
        self.assertIn("${id}/summary", block)
        await_pos = block.index("const s=await api(")
        guard_pos = block.index("seq!==summarySeq||current!==id")
        self.assertLess(await_pos, guard_pos)
        self.assertLess(guard_pos, block.index("summary=s"))
        self.assertLess(guard_pos, block.index("renderSummary()"))
        # catch 分支同样丢弃过期响应
        catch_pos = block.index("}catch(e){")
        self.assertLess(guard_pos, catch_pos)
        self.assertIn("seq!==summarySeq||current!==id", block[catch_pos:])

    def test_summary_refresh_streams_real_stages_and_discards_stale(self):
        block = _arrow_block(self.src, "refreshBtn.onclick=async()=>{")
        self.assertIn("const id=current", block)
        self.assertIn("summarizeViaStream(id,seq)", block)
        self.assertNotIn("/summarize?force=1", block)
        stream = _function_block(self.src, "async function summarizeViaStream(id,seq){")
        self.assertIn("/summarize/stream?force=1", stream)
        self.assertIn("showSummaryStage(", stream)
        self.assertIn("readStreamResponse(", stream)
        self.assertNotIn("template=", stream)
        self.assertNotIn("custom_prompt", stream)
        self.assertIn("renderSummary(true)", block)
        guard_pos = block.index("seq!==summarySeq||current!==id")
        self.assertLess(block.index("await summarizeViaStream"), guard_pos + 200)
        self.assertLess(guard_pos, block.index("summary=s"))
        self.assertLess(guard_pos, block.index("renderSummary(true)"))

    def test_summary_poll_discards_stale_response(self):
        stop = _function_block(self.src, "function stopSummaryWatch(){")
        self.assertRegex(stop, r"(?:\+\+\s*summaryWatch|summaryWatch\s*\+\+)")
        block = _function_block(self.src, "function watchSummary(id){")
        self.assertIn("stopSummaryWatch()", block)
        await_pos = block.index("const s=await api(")
        guard_pos = block.index("watch!==summaryWatch||current!==id", await_pos)
        self.assertLess(await_pos, guard_pos)
        self.assertLess(guard_pos, block.index("summary=s"))
        self.assertLess(guard_pos, block.index("renderSummary()"))


class StreamIsolationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()

    def test_stream_handlers_ignore_events_when_task_switched(self):
        block = _function_block(self.src, "function openStream(id, since, after){")
        self.assertRegex(block, r"const\s+source\s*=\s*new EventSource")
        self.assertRegex(
            block,
            r"if\s*\(\s*es\s*!==\s*source\s*\|\|\s*!streamOn\s*\|\|\s*current\s*!==\s*id\s*\)\s*return;")
        guard_pos = block.index("current!==id")
        self.assertLess(guard_pos, block.index("switch(m.type)"))
        # onerror 也只处理当前连接，旧连接不得触发重连
        err_pos = block.index("es.onerror")
        self.assertLess(err_pos, block.index("if(es!==source) return;"))

    def test_done_handler_discards_after_task_switch(self):
        block = _function_block(self.src, "async function onDone(id){")
        await_pos = block.index("await api(")
        guard_pos = block.index("if(current!==id) return;", await_pos)
        self.assertLess(await_pos, guard_pos)
        self.assertLess(guard_pos, block.index("showSummaryPending()"))
        self.assertLess(guard_pos, block.index("watchSummary(id)"))

    def test_failed_status_closes_stream(self):
        block = _function_block(self.src, "function onStatus(m){")
        branch = re.search(
            r"if\s*\(\s*m\.status\s*===\s*['\"]failed['\"]\s*\)\s*\{(?P<body>[^}]*)\}",
            block, re.S)
        self.assertIsNotNone(branch, "failed 终态分支缺失")
        body = branch.group("body").replace(" ", "")
        self.assertIn("closeStream()", body)
        self.assertIn("streamOn=false", body)
        self.assertNotIn("openStream(", body)

    def test_continue_resets_cursor_and_reconnects_stream(self):
        block = _arrow_block(self.src, '$("#continueBtn").onclick=async()=>{')
        self.assertIn("const id=current", block)
        await_pos = block.index("await api(")
        self.assertLess(await_pos, block.index("if(current!==id) return;"))
        self.assertRegex(block, r"lastIdx\s*=\s*-1")
        self.assertRegex(block, r"lastSeq\s*=\s*0")
        self.assertIn("data.segments=[]", block)
        self.assertIn("closeStream()", block)
        self.assertRegex(block, r"openStream\(id\s*,\s*0\s*,\s*0\)")
        # 成功后也必须刷新列表；catch 里还有一次 loadList，取最后一次（成功路径）
        self.assertLess(block.index("openStream(id,0,0)"), block.rindex("loadList()"))
        # 清空数据后必须重绘，再关旧流、关 streamOn、开新流——顺序错会残留旧行或误吞新段
        self.assertLess(block.index("data.segments=[]"), block.index("render()"))
        self.assertLess(block.index("render()"), block.index("openStream(id,0,0)"))
        self.assertLess(block.index("closeStream()"), block.index("openStream(id,0,0)"))
        self.assertLess(block.index("streamOn=false"), block.index("openStream(id,0,0)"))
        self.assertLess(block.index("openStream(id,0,0)"),
                        block.index("streamOn=true", block.index("openStream(id,0,0)")))

    def test_continue_clears_ocr_entities_summary_and_handles_errors(self):
        block = _arrow_block(self.src, '$("#continueBtn").onclick=async()=>{')
        self.assertIn("try{", block)
        self.assertIn("}catch(e){", block)
        self.assertIn("toast(", block)
        self.assertIn("data.ocr=[]", block)
        self.assertIn("data.llm_entities=[]", block)
        self.assertIn('$("#sumBody").innerHTML', block)
        self.assertIn('$("#sumModel").textContent', block)
        # catch 分支必须刷新列表，恢复按钮与任务状态
        catch = block[block.index("catch(e)"):]
        self.assertIn("loadList()", catch)

    def test_reprocess_clears_ocr_entities_summary_and_reconnects(self):
        body = _function_block(self.src, "async function submitReprocess(){")
        self.assertIn("data.ocr=[]", body)
        self.assertIn("data.llm_entities=[]", body)
        self.assertIn('$("#sumBody").innerHTML', body)
        self.assertIn('$("#sumModel").textContent', body)
        self.assertLess(body.index("data.segments=[]"), body.index("render()"))
        self.assertLess(body.index("render()"), body.index("openStream(id,0,0)"))
        self.assertLess(body.index("closeStream()"), body.index("openStream(id,0,0)"))
        self.assertLess(body.index("streamOn=false"), body.index("openStream(id,0,0)"))


class ResumeAndSummaryContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()

    def test_resume_sets_wait_marker_and_reconnects_with_cursor(self):
        block = _function_block(self.src, "async function jobAction(act,id){")
        m = re.search(
            r"if\s*\(\s*act\s*===\s*['\"]pause['\"]\s*\)\s*\{(?P<body>.*?)\}\s*else\s+if\s*\(\s*act\s*===\s*['\"]reprocess['\"]",
            block, re.S)
        self.assertIsNotNone(m, "pause 分支缺失")
        body = m.group("body")
        self.assertIn("resumeWaitId=id", body)
        self.assertIn("openStream(id,lastIdx+1,lastSeq)", body)
        # 绝不能按 0/0 重连，否则服务端回放旧段会让首个 idx=0 误判成从头重跑
        self.assertNotIn("openStream(id,0,0)", body)

    def test_on_segment_distinguishes_restart_from_inplace_continue(self):
        block = _function_block(self.src, "function onSegment(m){")
        self.assertIn("resumeWaitId===current", block)
        self.assertIn("m.idx===0 && lastIdx>=0", block)
        self.assertIn("m.idx>lastIdx", block)
        # 从头重跑：清空旧段、重置游标、清除等待标记并重绘，再接受当前段
        self.assertRegex(
            block,
            r"data\.segments\s*=\s*\[\];\s*lastIdx\s*=\s*-1;\s*resumeWaitId\s*=\s*null;\s*render\(\)")
        # updateProgress 必须在重复段早退之前，重复段不能阻断进度条刷新
        self.assertLess(block.index("updateProgress(m.progress)"),
                        block.index("if(m.idx<=lastIdx) return"))

    def test_other_tab_new_round_stages_share_the_same_reset_guard(self):
        block = _function_block(self.src, "function onStatus(m){")
        self.assertIn("noteStreamStage(m.stage,m.status)", block,
                      "状态事件必须先经过统一的新轮次判定")
        self.assertIn("isNewRoundStage(m.stage)", block,
                      "继续/重试/重新处理都应进入同一新轮次分支")
        self.assertNotIn("resumeWaitId=current", block,
                         "新轮次不能只设置等待标记而保留旧段")

    def test_remote_new_round_clears_stale_summary_timer_and_entities(self):
        block = _function_block(self.src, "function restartRoundFromRemote(){")
        self.assertIn("summary=null", block,
                      "跨标签页新轮次必须丢弃旧总结对象")
        self.assertIn('summaryPhase="none"', block)
        self.assertIn('summaryError=""', block)
        self.assertIn("stopSummaryWatch()", block,
                      "新轮次必须停止上一轮总结轮询")
        self.assertIn("hideSummaryElapsed()", block,
                      "新轮次必须隐藏上一轮总结计时")
        self.assertIn("setSummaryButtonLabel()", block)
        self.assertIn("data.llm_entities=[]", block,
                      "新轮次必须清理旧实体结果")
        self.assertIn('$("#sumBody").innerHTML', block)
        self.assertIn('$("#sumModel").textContent', block)
        self.assertIn('$("#sumState").textContent', block)

    def test_open_stream_reconnect_carries_stream_id(self):
        block = _function_block(self.src, "function openStream(id, since, after){")
        self.assertIn("lastStreamId", block,
                      "重连必须带上上次的 stream_id，服务端才能识别旧进程游标")
        self.assertIn("stream_id=", block)

    def test_summary_skipped_is_not_reported_as_running_and_stops_polling(self):
        block = _function_block(self.src, "function onSummary(m){")
        branch = re.search(
            r"else\s+if\s*\(\s*m\.status\s*===\s*['\"]skipped['\"]\s*\)\s*\{(?P<body>[^}]*)\}",
            block, re.S)
        self.assertIsNotNone(branch, "skipped 分支缺失")
        body = branch.group("body")
        self.assertIn("showSummarySkipped(m.error)", body)
        self.assertNotIn("watchSummary(m.id)", body,
                         "skipped 不是生成中，不得继续轮询 3 分钟")
        self.assertNotIn("showSummaryPending()", body)
        self.assertNotIn("loadSummary()", body)
        skipped = _function_block(self.src, "function showSummarySkipped(msg){")
        self.assertIn("summaryPhase=\"skipped\"", skipped)
        self.assertIn("hideSummaryElapsed()", skipped)
        self.assertNotIn("生成中", skipped)
        load = _function_block(self.src, "async function loadSummary(pending=false){")
        self.assertIn("showSummarySkipped(s.error)", load)
        self.assertNotIn("showSummarySkipped(); watchSummary(id)", load)

    def test_watch_summary_stops_when_status_becomes_skipped(self):
        block = _function_block(self.src, "function watchSummary(id){")
        self.assertIn("s.status==='skipped'", block)
        self.assertIn("showSummarySkipped(s.error)", block)
        self.assertIn("stopSummaryWatch()", block)

    def test_manual_stream_success_syncs_llm_entities(self):
        block = _arrow_block(self.src, "refreshBtn.onclick=async()=>{")
        self.assertIn("const s=await summarizeViaStream(id,seq)", block)
        self.assertLess(block.index("await summarizeViaStream"), block.index("summary=s"))
        self.assertIn("data.llm_entities=s.entities||[]", block)
        self.assertIn("renderPane()", block)


class ApiErrorDetailTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()

    def test_api_surfaces_fastapi_detail(self):
        block = _arrow_block(self.src, "const api = async (p,o) => {")
        self.assertIn("JSON.parse", block)
        self.assertIn(".detail", block)
        self.assertRegex(block, r"typeof\s+d\s*===\s*['\"]string['\"]")
        self.assertIn("Array.isArray(d)", block)
        self.assertIn("new Error(msg", block)
        self.assertNotIn("new Error(raw", block)


class DeepLinkAndSourceLinkContractTest(unittest.TestCase):
    """控制台双向跳转：?vid= 深链自动选中任务 + 任务行原链接（仅 http/https）。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()
        with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as file:
            cls.html = file.read()

    def test_deep_link_parses_vid_and_validates_id_format(self):
        block = _function_block(self.src, "function deepLinkVid(){")
        self.assertIn("location.search", block)
        self.assertIn("URLSearchParams", block)
        self.assertIn(r"/^[0-9a-f]{12}$/i", block, "深链 id 未按任务 id 格式校验")
        self.assertIn("let pendingVid=deepLinkVid()", self.src)

    def test_deep_link_is_consumed_once_without_list_dependency(self):
        block = _function_block(self.src, "async function loadList(){")
        self.assertIn("const openId=pendingVid; pendingVid=null;", block, "深链应在首屏列表消费一次")
        self.assertNotIn("d.items.some(x=>x.id===openId)", block,
                         "深链不得依赖最新 100 条列表判定任务是否存在")
        self.assertIn("select(openId", block)
        self.assertIn("deepLink:true", block)
        # 深链在渲染前发起选中，任务行才能拿到 active 高亮
        self.assertLess(block.index("select(openId"), block.index("box.innerHTML=d.items.map"))

    def test_deep_link_404_is_judged_from_timeline_and_clears_ghost_selection(self):
        block = _function_block(self.src, "async function select(id, opts={}){")
        self.assertIn("opts.deepLink", block)
        self.assertIn("e.status===404", block, "深链缺失必须由 timeline 404 判定")
        self.assertIn("未找到链接中的任务", block, "深链 404 应给出任务缺失提示")
        self.assertIn("current=null", block[block.index("opts.deepLink"):],
                      "404 后不应保留幽灵选中任务")

    def test_selected_job_row_state_is_shared_by_patch_and_redraw_paths(self):
        block = _function_block(self.src, "async function loadList(){")
        helper = _function_block(self.src, "function syncJobActive(box){")
        self.assertIn('setAttribute("aria-current","true")', helper,
                      "选中任务行缺少不依赖颜色的 aria-current 状态")
        self.assertIn('classList.toggle("active",on)', helper,
                      "选中任务行的 .active 应与其他行统一按 current 判定")
        self.assertEqual(block.count("syncJobActive(box)"), 2,
                         "canPatch 局部更新与全量重绘都必须同步选中态")
        self.assertLess(block.index("syncJobActive(box)"),
                        block.index('box.querySelectorAll(".job").forEach'),
                        "全量重绘后应先标记选中行再绑定行事件")

    def test_source_link_is_http_only_and_rendered_before_delete(self):
        block = _function_block(self.src, "function openJobActionMenu(id, x, y){")
        self.assertIn(r"const externalUrl = u => /^https?:\/\//i.test(", self.src)
        self.assertIn("const srcUrl=externalUrl(v.source)", block)
        self.assertIn('href="${esc(srcUrl)}"', block, "原链接必须转义后再写入 href")
        self.assertIn('target="_blank"', block)
        self.assertIn('rel="noopener noreferrer"', block)
        self.assertLess(block.index('class="job-menu-item job-link"'),
                        block.index('class="job-menu-item danger"'),
                        "原链接应位于删除按钮之前")

    def test_source_link_is_not_bound_to_job_action(self):
        block = _function_block(self.src, "function openJobActionMenu(id, x, y){")
        # 原链接是 <a>：不得进 button.job-menu-item 绑定被当成删除/暂停操作
        self.assertIn('querySelectorAll("button.job-menu-item")', block)
        self.assertIn('querySelectorAll("a.job-menu-item")', block)
        self.assertIn("a.onclick=e=>{ e.stopPropagation(); closeJobActionMenu(); }", block,
                      "点击原链接不得冒泡触发行选中")

    def test_source_link_icon_symbol_exists(self):
        self.assertIn('id="i-link"', self.html)
        self.assertIn('href="#i-link"', self.src)


class TranscriptGeometryContractTest(unittest.TestCase):
    """字幕必须在卡片内部滚动：视口等于剩余高度，首/末段靠缓冲仍可居中。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()
        with open(os.path.join(ROOT, "web", "app.css"), encoding="utf-8") as file:
            cls.css = file.read()

    def test_pane_is_the_only_vertical_scroller_inside_transcript_card(self):
        self.assertRegex(self.css, r"#pane\{[^}]*min-height:0")
        self.assertRegex(self.css, r"#pane\{[^}]*overflow-x:hidden")
        self.assertNotRegex(self.css, r"#pane\{[^}]*min-height:360px")
        self.assertIn(".pane-buffer", self.css)
        self.assertNotIn("scrollIntoView", _function_block(self.src, "function centerActiveSubtitle(){"))

    def test_follow_center_uses_real_viewport_and_row_height_with_half_viewport_buffers(self):
        center = _function_block(self.src, "function centerActiveSubtitle(){")
        self.assertIn("pane.clientHeight", center)
        self.assertIn("rowRect.height", center)
        self.assertIn("syncPaneBuffers", center)
        sync = _function_block(self.src, "function syncPaneBuffers(){")
        self.assertIn("pane.clientHeight", sync)
        self.assertIn("/2", sync)
        self.assertIn(".pane-buffer", sync)
        self.assertIn("querySelectorAll(\".row\")", sync)
        self.assertIn("getBoundingClientRect().height", sync)
        self.assertIn("style.height", sync)


class PanelViewContractTest(unittest.TestCase):
    """结果面板拆成三个独立视图：各自管理搜索/滚动/空态，互不串状态。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()
        with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as file:
            cls.html = file.read()

    def test_tabs_use_short_business_labels_with_descriptions(self):
        for text in (">字幕转写</div>", ">画面转写</div>", ">关键实体</div>"):
            self.assertIn(text, self.html)
        self.assertIn('aria-label="字幕转写：', self.html)
        self.assertIn('aria-label="画面转写：', self.html)
        self.assertIn('aria-label="关键实体：', self.html)
        self.assertNotRegex(self.html, r'data-tab="asr"[^>]*>转写<')
        self.assertNotRegex(self.html, r'data-tab="ent"[^>]*>实体<')

    def test_each_view_has_its_own_state_and_render_entry(self):
        for name in ("renderTranscriptView", "renderVisualView", "renderEntityView"):
            self.assertIn("function %s(){" % name, self.src)
        self.assertRegex(self.src, r"const viewState\s*=\s*\{")
        for key in ("asr", "ocr", "ent"):
            self.assertRegex(self.src, r"\b%s:\{query:\"\",active:false,items:\[\]" % key)
        self.assertIn("renderSearchResults()", self.src)
        self.assertIn("view.seq++", self.src, "各视图应独立使在途搜索失效")

    def test_switch_tab_restores_own_query_scroll_and_hides_follow(self):
        block = _function_block(self.src, "function switchTab(el){")
        self.assertIn("savePaneScroll()", block)
        self.assertIn("const view=viewState[tab]", block)
        self.assertIn("searchActive=!!view.active", block)
        self.assertIn("input.value=view.query||\"\"", block)
        self.assertIn('$("#followCurrent").hidden=true', block)

    def test_visual_timeline_merges_and_labels_source_and_frame(self):
        block = _function_block(self.src, "function visualTimeline(){")
        self.assertIn("data.ocr", block)
        self.assertIn("data.visual", block)
        self.assertIn(".sort(", block)
        row = _function_block(self.src, "function visualRowHtml(b){")
        self.assertIn("画面语义", row)
        self.assertIn("画面文字", row)
        self.assertIn("frame-tag", row)
        self.assertIn("verbatim", row)

    def test_summary_timing_reuses_one_tick_scheduler_and_only_done_shows_total(self):
        self.assertIn('id="sumElapsed"', self.html)
        pending = _function_block(self.src, "function showSummaryPending(opts={}){")
        self.assertIn("setSummaryElapsed(", pending)
        self.assertIn("summaryPhase=\"running\"", pending)
        total = _function_block(self.src, "function setSummaryTotal(s){")
        self.assertIn("scoring&&s.scoring.total_ms", total)
        self.assertIn("summaryPhase=\"done\"", _function_block(self.src, "function renderSummary(animate){"))
        tick = _function_block(self.src, "function tickElapsed(){")
        self.assertIn(".chip-elapsed.live", tick)
        self.assertNotIn("setInterval", tick, "实时耗时仍使用统一 setTimeout 调度")


class ObservabilityContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()

    def test_visual_view_distinguishes_pending_failure_partial_and_skipped(self):
        block = _function_block(self.src, "function renderVisualView(){")
        self.assertIn("v.ocr_status", block)
        for text in ("正在转写", "画面文字转写失败", "部分", "已关闭", "暂无画面文字"):
            self.assertIn(text, block)
        self.assertIn("ocr_error", block)
        self.assertIn("visualTimeline()", block)
        self.assertIn("visualErrorText(", block, "画面错误前缀应去重")
        row = _function_block(self.src, "function visualRowHtml(b){")
        self.assertIn('src-${b._kind}', row, "画面时间轴应显示来源")
        self.assertIn("frame-tag", row, "画面时间轴应显示帧名")

    def test_ocr_status_event_is_scoped_and_rerenders_ocr_tab(self):
        block = _function_block(self.src, "function onOcrStatus(m){")
        self.assertIn("current!==m.id", block)
        self.assertIn("data.video.ocr_status=m.status", block)
        self.assertIn("data.video.ocr_error", block)
        self.assertIn("tab==='ocr'", block)
        self.assertIn("case 'ocr_status':onOcrStatus(m)", self.src)

    def test_ocr_status_event_carries_real_frame_progress(self):
        block = _function_block(self.src, "function onOcrStatus(m){")
        for key in ("frames_total", "frames_done", "frames_reused"):
            self.assertIn(key, block, "OCR 事件必须落库真实帧进度字段")
        render = _function_block(self.src, "function jobModuleStatusParts(v,stage){")
        self.assertIn("frames_total", render)
        self.assertIn("已完成", render)
        self.assertIn("复用", render)
        # 只有在真实总帧数可用时才展示明细，缺字段不得退化成 0/0
        self.assertIn(">0", render)
        self.assertNotIn("已完成 0/0", self.src)
        self.assertIn("case 'ocr_progress'", self.src, "SSE 的 ocr_progress 事件必须接入进度显示")
        self.assertIn("onOcrProgress", self.src)

    def test_stage_timings_and_live_progress_stay_in_one_task_row_line(self):
        block = _function_block(self.src, "async function loadList(){")
        self.assertIn("function jobStageTimings(", self.src)
        self.assertIn("jobLiveStatus(sv)", block)
        self.assertIn('class="job-live"', block)
        self.assertIn("jobModeGridHtml(sv)", block)
        self.assertIn("jobTimeButtonHtml(sv", block)
        self.assertIn("applyJobLiveStatus(", block)
        self.assertIn("title=", block)
        self.assertNotIn("job-stages", block)
        # 耗时仅保留在左侧任务卡，播放器下方不得出现耗时栏或悬停遮挡浮卡
        self.assertIn("function jobLiveStatus(", self.src)
        self.assertIn("parts.push(...jobStageTimings(v))", self.src)
        self.assertNotIn("#stageText", self.src)
        self.assertNotIn("#taskMetricsBar", self.src)
        self.assertNotIn("#jobMetricsPopover", self.src)
        self.assertNotIn("renderModuleStatus", self.src)

    def test_processing_status_is_not_rendered_below_player(self):
        with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as file:
            html = file.read()
        self.assertNotIn('id="stage"', html)
        self.assertNotIn('id="stageText"', html)
        self.assertNotIn('id="moduleStatus"', html)
        self.assertIn('class="player-overlays"', html)
        self.assertIn('id="liveBadge"', html)
        self.assertIn('id="rateChip"', html)


class TaskSettingsContractTest(unittest.TestCase):
    """处理方式：顶栏只保留导入，四开关与预设收进设置面板并随保存提交。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()
        with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as file:
            cls.html = file.read()
        with open(os.path.join(ROOT, "web", "app.css"), encoding="utf-8") as file:
            cls.css = file.read()

    def test_header_no_longer_owns_task_options_controls(self):
        header = re.search(r"<header[^>]*>(.*?)</header>", self.html, re.S).group(1)
        for token in ('id="taskPreset"', 'id="taskCustom"', 'id="taskCloud"',
                      'id="taskAsr"', 'id="taskOcr"', 'id="taskVision"',
                      'id="taskDiarization"', 'id="taskOptionSummary"',
                      'class="task-options"', 'class="task-custom"', 'class="task-cloud"'):
            self.assertNotIn(token, header, "顶栏仍保留处理方式控件：%s" % token)
        settings = re.search(r'<div class="settings[^"]*" id="settings".*?</div>\s*</div>',
                             self.html, re.S)
        self.assertIsNotNone(settings, "缺少设置面板")
        block = settings.group(0)
        for token in ('id="taskPreset"', 'id="taskCustom"', 'id="taskAsr"',
                      'id="taskOcr"', 'id="taskVision"', 'id="taskDiarization"'):
            self.assertIn(token, block, "设置面板缺少处理方式控件：%s" % token)
        for name in ("task_preset", "asr_enabled", "ocr_enabled",
                     "vision_enabled", "diarization_enabled"):
            self.assertIn('name="%s"' % name, block, "处理方式控件缺少原生 name：%s" % name)

    def test_presets_are_fixed_five_plus_custom_and_exactly_matched(self):
        for key in ('asr:', 'asr_ocr:', 'ocr_vision:', 'interview:', 'full:', 'custom:'):
            self.assertIn(key, self.src, "缺少处理方式预设：%s" % key)
        for title in ('字幕转写', '字幕图文', '画面理解', '访谈对话', '全量分析', '自定义'):
            self.assertIn(title, self.src)
        self.assertIn("function presetForOptions(", self.src)
        self.assertIn("function syncTaskOptionInputs(", self.src)

    def test_import_uses_saved_globals_without_inline_options(self):
        block = _function_block(self.src, "async function submitVideoUrl(raw){")
        self.assertIn("JSON.stringify({url})", block)
        self.assertIn('$("#go").onclick=()=>submitVideoUrl()', self.src)
        self.assertNotIn("selectedTaskOptions", block)
        self.assertNotIn("asr_enabled", block)
        self.assertNotIn("ocr_enabled", block)
        self.assertNotIn("vision_enabled", block)

    def test_settings_save_submits_four_switches_and_preset(self):
        block = _arrow_block(self.src, '$("#setSave").onclick=async()=>{')
        self.assertIn("task_preset", block)
        for key in ("asr_enabled", "ocr_enabled", "vision_enabled", "diarization_enabled"):
            self.assertIn(key, block)
        self.assertIn("toast(", block, "保存反馈应使用非文档流提示")

    def test_task_rows_have_no_ocr_local_override_and_reprocess_checks_marker(self):
        self.assertNotIn('data-act="ocr"', self.src)
        self.assertNotIn("else if(act==='ocr')", self.src)
        block = _function_block(self.src, "async function openReprocessDialog(id){")
        self.assertIn("options_customized", block)
        self.assertIn("===1", block.replace(" ", ""))

    def test_stage_durations_use_minutes_and_seconds_not_bare_s(self):
        self.assertIn("function fmtDurationSeconds(", self.src)
        block = _function_block(self.src, "function jobStageTimings(v){")
        self.assertIn("fmtDurationSeconds(", block)
        self.assertNotIn('+"s"', block)


class TopExportAndQaStreamContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()
        with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as file:
            cls.html = file.read()
        with open(os.path.join(ROOT, "web", "app.css"), encoding="utf-8") as file:
            cls.css = file.read()

    def test_top_export_controls_replace_the_right_side_menu(self):
        header = re.search(r"<header[^>]*>(.*?)</header>", self.html, re.S).group(1)
        self.assertNotIn('id="exportFmt"', self.html, "导出格式下拉框应删除")
        self.assertNotIn('id="playlistBtn"', self.html, "独立分 P 按钮应删除")
        self.assertIn('id="exportBtn"', header)
        self.assertIn('id="exportMenu"', header)
        self.assertIn('role="menu"', header)
        self.assertLess(header.index('id="go"'), header.index('id="exportBtn"'))
        self.assertIn("function syncExportControls(", self.src)
        self.assertIn("btn.disabled=!enabled", self.src)
        self.assertIn('setAttribute("aria-expanded"', self.src)
        self.assertIn("window.location.href=url", self.src)
        self.assertNotIn("#exportFmt", self.src, "脚本仍引用已删除的格式下拉框")
        self.assertNotIn("playlistBtn", self.src, "脚本仍绑定已删除的分 P 按钮")
        self.assertNotIn("renderExportLinks", self.src)

    def test_settings_tabs_and_dirty_draft_contract(self):
        tabs = re.findall(r'id="settingsTab-[^"]+"', self.html)
        sections = re.findall(r'id="settingsSection-[^"]+"', self.html)
        self.assertTrue(tabs, "设置页缺少分类 tabs")
        self.assertEqual(len(tabs), len(sections), "设置 tab 与分区数量应一致")
        self.assertIn("function activateSettingsTab(", self.src)
        self.assertIn("settingsDirty", self.src)
        self.assertIn("function markSettingsClean(", self.src)
        self.assertIn("保存设置（有未保存修改）", self.src)
        self.assertIn('btn.textContent=settingsDirty', self.src)
        for key in ('"ArrowRight"', '"ArrowLeft"', '"Home"', '"End"'):
            self.assertIn(key, self.src, "设置 tabs 缺少键盘行为：%s" % key)

    def test_qa_stream_endpoint_handles_status_delta_done_error_and_abort(self):
        block = _function_block(self.src, "async function submitQa(){")
        self.assertIn("/qa/stream", block)
        self.assertIn("readStreamResponse(", block)
        for token in ('type==="status"', 'type==="delta"', 'type==="done"', 'type==="error"'):
            self.assertIn(token, block)
        self.assertIn("AbortController", block)
        self.assertIn("abort()", self.src)
        self.assertIn("qaCancelRequested", block)
        self.assertIn("setQaStatus(\"failed\"", block)
        self.assertIn("input.value=question", block, "失败时必须保留草稿")
        self.assertNotIn("追问失败：\"+(e.message||\"未知错误\"));\n    renderQa", block,
                         "失败信息不得追加成 AI 消息")
        for selector in ("#qaCancel", "#qaRetry", "#qaClearStatus"):
            self.assertIn(selector, self.src)
        self.assertIn("prefers-reduced-motion", self.css)

    def test_summary_stream_has_no_fake_token_or_percent_progress(self):
        pending = _function_block(self.src, "function showSummaryPending(opts={}){")
        self.assertNotIn("10–40", pending)
        self.assertNotIn("%", pending)
        self.assertNotIn("token", pending.lower())
        block = _function_block(self.src, "async function summarizeViaStream(id,seq){")
        self.assertIn("showSummaryStage(", block)
        self.assertIn("/summarize/stream?force=1", block)
        self.assertNotIn("template", block)
        self.assertNotIn("custom_prompt", block)
        self.assertIn(".sum-body.sum-enter", self.css)
        self.assertIn("animation:none", self.css)

    def test_local_upload_contract_uses_real_path_and_per_file_status(self):
        upload = _function_block(self.src, "async function uploadLocalFile(file){")
        self.assertIn("/api/uploads?filename=", upload)
        self.assertIn('"Content-Type":"application/octet-stream"', upload)
        self.assertIn("uploadedPath(payload)", upload)
        bridge = _function_block(self.src, "function desktopBridgePath(file){")
        self.assertIn("file.path", bridge, "桌面桥接优先读取绝对路径")
        add = _function_block(self.src, "async function addLocalFiles(files,opts={}){")
        self.assertIn("updateUploadRow(row,\"busy\"", add)
        self.assertIn("updateUploadRow(row,\"error\"", add)
        self.assertIn("appendBatchLines(paths)", add)
        self.assertNotIn("file.name||", self.src,
                         "不得用文件名冒充本地路径")

    def test_search_provider_options_are_deepseek_only(self):
        self.assertIn('search_provider:"deepseek"', self.src)
        for provider in ("bocha", "tavily", "brave", "serper", "/api/search-providers"):
            self.assertNotIn(provider, self.src, "搜索服务商仍残留：%s" % provider)
        self.assertIn("SEARCH_PROVIDER_OPTIONS=[{key:\"deepseek\",label:\"DeepSeek\"}]", self.src)


class NativeDialogContractTest(unittest.TestCase):
    """改名与删除使用原生 dialog：无原生 prompt/confirm/alert，取消不发请求。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()
        with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as file:
            cls.html = file.read()

    def _dialog_block(self, dialog_id):
        m = re.search(r'<dialog[^>]*id="%s"[^>]*>(.*?)</dialog>' % dialog_id,
                      self.html, re.S)
        self.assertIsNotNone(m, "缺少原生对话框 #%s" % dialog_id)
        return m.group(0)

    def test_production_script_has_no_native_prompt_confirm_alert(self):
        self.assertNotRegex(self.src, r"(?<![\w.$])prompt\s*\(",
                            "生产脚本仍在调用原生 prompt")
        self.assertNotRegex(self.src, r"(?<![\w.$])confirm\s*\(",
                            "生产脚本仍在调用原生 confirm")
        self.assertNotRegex(self.src, r"(?<![\w.$])alert\s*\(",
                            "生产脚本仍在调用原生 alert")

    def test_speaker_rename_dialog_is_native_and_accessible(self):
        block = self._dialog_block("renameDialog")
        self.assertIn('class="app-dialog"', block)
        self.assertIn('aria-labelledby="renameTitle"', block)
        self.assertIn('aria-describedby="renameHint"', block)
        self.assertNotIn('role="dialog"', block, "原生 dialog 不应再补 role=dialog")
        self.assertNotIn("aria-modal", block, "原生 dialog 不应手写 aria-modal")
        self.assertIn('id="renameForm"', block)
        self.assertIn('id="renameTitle"', block)
        self.assertIn('for="renameSpeakerName"', block, "改名输入框缺少关联 label")
        self.assertIn('id="renameSpeakerName"', block)
        self.assertIn('name="speaker_name"', block)
        self.assertIn('id="renameCancel"', block)
        self.assertIn('id="renameSubmit"', block)
        self.assertIn('id="renameError"', block)
        open_fn = _function_block(self.src, "function openRenameDialog(){")
        self.assertIn("showModal()", open_fn)
        self.assertIn("speaker?speaker.label", open_fn, "打开改名对话框未回填当前姓名")
        self.assertIn("renameTarget", open_fn)
        self.assertIn('$("#renameSpeaker").onclick=openRenameDialog', self.src,
                      "改名入口未改为打开原生对话框")
        submit_fn = _function_block(self.src, "async function submitRename(){")
        self.assertIn(".trim()", submit_fn)
        self.assertIn("if(!name)", submit_fn, "空白姓名必须直接返回")
        self.assertIn("请输入说话人姓名", submit_fn)
        self.assertIn('method:"PUT"', submit_fn)
        self.assertIn("改名失败", submit_fn)
        self.assertIn("renderSpeakerTabs();renderPane();", submit_fn)
        self.assertIn('$("#renameCancel").onclick=', self.src)
        self.assertIn('$("#renameForm").addEventListener("submit"', self.src)

    def test_delete_dialog_defers_delete_until_confirmed(self):
        block = self._dialog_block("deleteDialog")
        self.assertIn('class="app-dialog"', block)
        self.assertIn('aria-labelledby="deleteTitle"', block)
        self.assertIn('aria-describedby="deleteMessage"', block)
        self.assertNotIn('role="dialog"', block, "原生 dialog 不应再补 role=dialog")
        self.assertNotIn("aria-modal", block, "原生 dialog 不应手写 aria-modal")
        self.assertIn('id="deleteMessage"', block)
        self.assertIn('id="deleteCancel"', block)
        self.assertIn('id="deleteConfirm"', block)
        open_fn = _function_block(self.src, "function openDeleteDialog(id,name){")
        self.assertIn("showModal()", open_fn)
        self.assertIn("此操作不可撤销", open_fn, "不可撤销文案被改写")
        self.assertIn("字幕转写", open_fn)
        self.assertIn("画面文字", open_fn)
        self.assertNotIn("DELETE", open_fn, "打开确认对话框不得删除")
        self.assertNotIn("fetch", open_fn)
        job = _function_block(self.src, "async function jobAction(act,id){")
        self.assertIn("openDeleteDialog(id,name)", job)
        self.assertNotIn("confirm(", job)
        submit_fn = _function_block(self.src, "async function submitDelete(){")
        self.assertIn("method:'DELETE'", submit_fn)
        self.assertIn("current===id", submit_fn)
        self.assertIn("任务已删除", submit_fn)
        self.assertIn("clearDeletedTaskView", submit_fn)
        self.assertIn("toast('操作失败：'+e.message,'warn')", submit_fn)
        self.assertIn('$("#deleteConfirm").onclick=submitDelete', self.src)
        self.assertIn('$("#deleteCancel").onclick=', self.src)

    def test_failure_alerts_are_replaced_by_warn_toasts(self):
        job = _function_block(self.src, "async function jobAction(act,id){")
        self.assertIn("toast('操作失败：'+e.message,'warn')", job)
        go = _function_block(self.src, "async function submitVideoUrl(raw){")
        self.assertIn('toast("创建失败："+e.message,\'warn\')', go)
        self.assertIn('$("#go").onclick=()=>submitVideoUrl()', self.src)


class EntityLinkContractTest(unittest.TestCase):
    """总结实体可点击跳转：只对白名单 url 渲染外链，且链接不绑定时间点跳转。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()
        with open(os.path.join(ROOT, "web", "app.css"), encoding="utf-8") as file:
            cls.css = file.read()

    @staticmethod
    def _line(block, marker):
        return next(line for line in block.splitlines() if marker in line)

    def test_entity_chip_uses_safe_url_whitelist(self):
        chip = _function_block(self.src, "function entityChip(e, cls){")
        self.assertIn("safeUrl(e.url)", chip, "实体 url 必须先过 safeUrl 白名单")
        self.assertIn('href="${esc(target)}"', chip, "链接动作 href 写入前必须转义")
        self.assertIn('href="${esc(search)}"', chip, "搜索动作 href 写入前必须转义")
        self.assertIn('target="_blank"', chip)
        self.assertIn('rel="noopener noreferrer"', chip)
        self.assertIn('class="ent-chip ent-${type}', chip,
                      "实体容器必须沿用同一套分类样式")
        self.assertIn('class="ent-act ent-link"', chip)
        self.assertIn('class="ent-act ent-search"', chip)
        self.assertIn('class="ent-act ent-play"', chip)
        self.assertIn("const aria=label(type)+' '+name", chip,
                      "aria 文本必须保持未转义，属性写入时再统一 esc 一次")
        self.assertIn('aria-label="${esc(linkLabel)}"', chip,
                      "链接 aria-label 必须单次转义后写入")
        self.assertIn("esc(aria+'，搜索（新标签页）')", chip)
        self.assertIn("esc(aria+'，播放 '+fmt(e.t||0))", chip)
        self.assertIn('<svg class="ent-ico ent-ext"', chip)
        self.assertIn("<use href=\"#i-external\"", chip)
        self.assertIn("<use href=\"#i-search\"", chip)
        self.assertIn("<use href=\"#i-seek\"", chip)
        safe = re.search(r"const safeUrl = .*?;\n", self.src)
        self.assertIsNotNone(safe, "缺少 safeUrl 白名单")
        self.assertIn(r"/^https?:\/\/[^\s]+$/i", safe.group(0),
                      "safeUrl 必须只放行 http/https")
        self.assertNotIn("javascript", chip.lower(), "实体 chip 不得自行放行伪协议")

    def test_entity_link_never_carries_seek_binding(self):
        chip = _function_block(self.src, "function entityChip(e, cls){")
        link = self._line(chip, 'class="ent-act ent-link"')
        play = self._line(chip, 'class="ent-act ent-play"')
        self.assertNotIn("data-t", link, "链接动作带 data-t 会同时触发 seek")
        self.assertIn('data-t="${e.t||0}"', play, "播放动作必须携带时间点")
        self.assertIn('pane.querySelectorAll(".ent-play[data-t]")', self.src,
                      "seek 绑定必须只选播放动作")
        self.assertIn('$("#sumBody").querySelectorAll("[data-t]")', self.src,
                      "总结面板同样只能绑定带 data-t 的元素")

    def test_entity_action_css_keeps_chip_colors_and_icon_size(self):
        self.assertRegex(self.css, r"\.ent-act\{[^}]*text-decoration:none",
                         "实体动作应去掉下划线、沿用 chip 外观")
        self.assertRegex(self.css, r"\.ent-act\{[^}]*color:inherit",
                         "动作按钮应继承分类配色")
        self.assertRegex(self.css, r"\.ent-ico\{[^}]*width:12px",
                         "三个动作图标必须统一 12px")
        self.assertRegex(self.css, r"\.ent-act\{[^}]*width:16px",
                         "三个动作必须有统一点击区")
        self.assertRegex(self.css, r"\.ent-act\{[^}]*height:16px",
                         "三个动作点击区必须同时是 16px 高")


class EntityTypeContractTest(unittest.TestCase):
    """固定九类实体：前端类型表、中文标签与胶囊配色必须齐全，不接受自由类型。"""

    EXPECTED = ["person", "company", "ai", "tool", "term",
                "game", "music", "media", "resource"]

    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()
        with open(os.path.join(ROOT, "web", "app.css"), encoding="utf-8") as file:
            cls.css = file.read()

    def test_entity_types_are_fixed_nine_with_new_four_appended(self):
        m = re.search(r"const ENTITY_TYPES\s*=\s*\[([^\]]*)\]", self.src)
        self.assertIsNotNone(m, "缺少 ENTITY_TYPES 常量")
        types = re.findall(r"[\"']([A-Za-z]+)[\"']", m.group(1))
        self.assertEqual(types, self.EXPECTED, "实体类型必须是固定九类且顺序稳定")
        self.assertNotIn("五类", self.src, "脚本注释仍在描述旧的五类集合")

    def test_entity_labels_cover_new_four_classes(self):
        m = re.search(r"const ENTITY_LABELS\s*=\s*\{(?P<body>.*?)\};", self.src, re.S)
        self.assertIsNotNone(m, "缺少 ENTITY_LABELS 常量")
        body = m.group("body")
        for etype, label in (("game", "游戏"), ("music", "音乐"),
                             ("media", "影视书籍"), ("resource", "资料课程")):
            self.assertIn('%s:"%s"' % (etype, label), body,
                          "%s 缺少中文标签「%s」" % (etype, label))

    def test_css_has_light_and_dark_pills_for_every_entity_type(self):
        for etype in self.EXPECTED:
            self.assertRegex(self.css, r"\.ent-%s\{[^}]*background:" % etype,
                             "缺少 .ent-%s 浅色胶囊配色" % etype)
            self.assertRegex(self.css,
                             r"\[data-theme=dark\]\s+\.ent-%s\{[^}]*background:" % etype,
                             "缺少 .ent-%s 深色胶囊配色" % etype)


class NamingContractTest(unittest.TestCase):
    """命名规范化：tab 短名、设置分区、状态/平台、总结按钮与退役旧称。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()
        with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as file:
            cls.html = file.read()

    def _tab(self, key):
        m = re.search(r'<div class="tab[^>]*data-tab="%s"[^>]*>(.*?)</div>' % key,
                      self.html, re.S)
        self.assertIsNotNone(m, "缺少 %s tab" % key)
        return m.group(0), re.sub(r"<[^>]+>", "", m.group(1)).strip()

    def test_tab_labels_are_short_and_descriptions_move_to_aria(self):
        expected = {"asr": ("字幕转写", "说话人"), "ocr": ("画面转写", "画面"),
                    "ent": ("关键实体", "实体")}
        for key, (label, detail) in expected.items():
            node, text = self._tab(key)
            self.assertEqual(text, label, "tab 应使用短名")
            self.assertIn('aria-label="%s：' % label, node, "tab 短名需在 aria 中保留面板说明")
            self.assertIn(detail, node, "tab 说明应包含该面板的职责关键词")
            self.assertIn("title=", node, "tab 说明还应通过 title 提供")

    def test_settings_sections_and_engine_options_use_agreed_names(self):
        # 模型页四张卡片统一命名为“XX模型”（2026-12 调整）：AI 总结模型 / 字幕转写模型 / 画面处理模型 / 联网搜索模型
        for text in ("字幕转写模型", "画面处理模型", "联网搜索模型", "画面转写模型"):
            self.assertIn(text, self.html)
        for old in ("画面识别模型", "画面文字识别", "视觉大模型增强"):
            self.assertNotIn(old, self.html, "设置页仍残留旧名称：%s" % old)
        self.assertIn('<option value="local">本地字幕转写</option>', self.html)
        self.assertIn('<option value="doubao">云端字幕转写</option>', self.html)
        self.assertIn("画面语义转写", self.html)

    def test_summary_button_switches_to_regenerate_when_summary_exists(self):
        self.assertIn('id="sumRefreshLabel"', self.html)
        self.assertIn("生成总结", self.html)
        block = _function_block(self.src, "function setSummaryButtonLabel(){")
        self.assertIn("summary&&summary.overview", block)
        self.assertIn("SUMMARY_LABEL_REDO", block)
        self.assertIn("重新生成总结", self.src)

    def test_status_and_platform_labels_use_agreed_names(self):
        status_block = self.src[self.src.index("const STATUS"):self.src.index("const ACTIVE")]
        for label in ("排队中", "下载中", "处理中", "等待确认", "已暂停", "已中断",
                      "已完成", "失败"):
            self.assertIn(label, status_block, "状态文案缺少：%s" % label)
        self.assertIn('<option value="active">进行中</option>', self.html)
        self.assertIn('<option value="done">已完成</option>', self.html)
        self.assertIn("const PLATFORM_LABELS", self.src)
        for label in ("B站", "抖音", "YouTube", "X/Twitter", "本地文件"):
            self.assertIn(label, self.src, "平台显示缺少：%s" % label)

    def test_speaker_fallback_uses_chinese_numerals(self):
        block = _function_block(self.src, "function speakerLabel(id){")
        self.assertIn("CN_NUMERALS", block)
        self.assertIn("说话人${CN_NUMERALS", block, "说话人编号应使用中文数字")

    def test_retired_visible_terms_are_gone(self):
        for token in ("画面文字识别", "画面识别模型", "浏览器插件",
                      "语音内容与说话人", "画面文字与视觉事实", "总结提取的关键实体"):
            self.assertNotIn(token, self.html, "页面仍显示旧称：%s" % token)
        for token in ("重新识别", "检查点", "视觉事实", "语音内容", "控制台"):
            self.assertNotIn(token, self.src, "脚本仍显示旧称：%s" % token)


class StreamSequenceContractTest(unittest.TestCase):
    """SSE 事件定序：快照携带 seq，早于快照的迟到事件不得覆盖新状态。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()

    def test_snapshot_seq_is_recorded_and_stale_events_are_dropped_before_dispatch(self):
        block = _function_block(self.src, "function openStream(id, since, after){")
        self.assertIn("acceptStreamEvent(m)", block, "SSE 消息分发前缺少 seq 守卫")
        self.assertLess(block.index("acceptStreamEvent(m)"), block.index("switch(m.type)"),
                        "seq 守卫必须发生在 switch 分发之前")
        self.assertNotIn("lastSeq=Math.max(lastSeq,m.seq)", block,
                         "逐事件无条件推进游标会让迟到事件覆盖快照")
        guard = _function_block(self.src, "function acceptStreamEvent(m){")
        self.assertIn('m.type==="snapshot"', guard, "快照分支缺失")
        self.assertIn("lastSeq=seq", guard,
                      "快照携带的 seq 必须成为新游标（服务端 after>current_seq 补发时可能更低）")
        self.assertNotIn("lastSeq=Math.max(lastSeq,seq)", guard,
                         "不能用 Math.max 保留旧游标，否则新进程补发事件会被吞")
        self.assertIn("seq<=lastSeq", guard, "迟到的旧事件没有被丢弃")
        self.assertIn("STREAM_STATE_EVENTS.has(m.type)", guard,
                      "状态类事件与握手补发的一次性事件必须区分")
        self.assertIn("m.seq===null", guard, "无 seq 的补发事件应继续放行")

    def test_stream_id_change_resets_seq_cursor_before_snapshot(self):
        guard = _function_block(self.src, "function acceptStreamEvent(m){")
        self.assertIn("m.stream_id", guard, "快照缺少 stream_id 处理")
        self.assertIn("lastStreamId", guard)
        self.assertIn("lastSeq=0", guard, "stream_id 变化时必须重置 lastSeq")
        self.assertLess(guard.index("lastSeq=0"), guard.index('if(m.type==="snapshot"){'),
                        "stream_id 变化必须在快照写入新 seq 之前生效")
        self.assertRegex(self.src, r"let es\s*=\s*null,[^\n]*lastStreamId\s*=\s*null")

    def test_snapshot_contains_current_seq(self):
        """SSE 首帧快照必须携带订阅时的事件序号，供前端丢弃旧重放。"""
        import asyncio
        import json
        import sys
        import tempfile
        from unittest import mock

        for path in (ROOT, os.path.join(ROOT, "app")):
            if path not in sys.path:
                sys.path.insert(0, path)
        import db
        import events
        import main

        temp = tempfile.TemporaryDirectory(prefix="video-asr-snapshot-")
        self.addCleanup(temp.cleanup)
        old_db_path, old_base = db.DB_PATH, main.BASE
        db.DB_PATH = os.path.join(temp.name, "data", "app.db")
        main.BASE = temp.name
        self.addCleanup(lambda: (setattr(db, "DB_PATH", old_db_path),
                                 setattr(main, "BASE", old_base)))
        db.init()
        vid = db.create_video("local://snapshot-seq", "local")
        self.addCleanup(events.clear, vid)
        events.publish(vid, {"type": "stage", "stage": "字幕转写"})
        request = mock.Mock()
        request.is_disconnected = mock.AsyncMock(return_value=True)

        async def collect():
            response = await main.video_events(vid, request)
            return [chunk async for chunk in response.body_iterator]

        chunks = asyncio.run(collect())
        payloads = [json.loads(line[6:]) for chunk in chunks
                    for line in chunk.splitlines() if line.startswith("data: ")]
        self.assertEqual(payloads[0]["type"], "snapshot")
        self.assertIn("seq", payloads[0],
                      "SSE 快照缺少 seq：客户端无法丢弃早于快照的迟到事件")
        self.assertEqual(payloads[0]["seq"], events.recent(vid)[-1]["seq"],
                         "快照 seq 必须等于订阅时的最新事件序号")


class SubtitleOverflowContractTest(unittest.TestCase):
    """悬浮字幕：平滑滚动（含超速分段）数学、rAF 生命周期与外观设置契约。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()

    def test_scroll_curve_is_pure_hold_eased_and_speed_capped(self):
        plan = _function_block(self.src, "function subsScrollPlan(options){")
        for token in ("holdIn", "holdOut", "scrollWindow", "maxSpeed",
                      "chunks", "SUBS_MIN_CHUNK_SECONDS"):
            self.assertIn(token, plan)
        self.assertIn("SUBS_MIN_CHUNK_SECONDS=0.833", self.src, "单块最短 0.833 秒")
        self.assertIn("20*", plan, "阅读速度封顶必须基于 20 CPS")
        self.assertIn("subsSplitChunks(", plan)
        offset = _function_block(self.src, "function subsScrollOffset(plan,time){")
        self.assertIn("Math.min(1", offset)
        self.assertIn("Math.max(0", offset)
        self.assertIn("3-2*progress", offset)
        self.assertIn("return -total*ease", offset)
        chunk = _function_block(self.src, "function subsChunkIndex(plan,time){")
        self.assertIn("chunks", chunk)
        self.assertIn("chunks.length-1", chunk)
        self.assertNotIn("subsFitSize", self.src,
                         "自动缩字已删除，不得保留缩字实现")
        self.assertNotIn("SUBS_OVERFLOW_MODES", self.src,
                         "溢出模式枚举已删除，只保留平滑滚动")
        self.assertNotIn("subsState.overflow", self.src,
                         "字幕状态不得再保留 overflow 模式字段")
        self.assertNotIn("dataset.overflow", self.src,
                         "字幕条不得再写 data-overflow 模式属性")
        font = _function_block(self.src, "function subsBaseFontPx(size){")
        self.assertIn("Math.round(", font)
        self.assertIn("Math.max(12", font)
        self.assertIn("Math.min(28", font)
        self.assertNotIn("480", font, "字号不得再按画面高度自动缩放")

    def test_render_applies_inline_background_and_scroll(self):
        block = _function_block(self.src, "function initChaptersAndSubs(ctx){")
        self.assertIn('subs.dataset.hasTrans=', block)
        self.assertNotIn('subs.dataset.overflow=', block)
        self.assertNotIn("fitSubsFont", block, "自动缩字渲染分支必须删除")
        self.assertNotIn("subsFitSize(", block)
        self.assertIn("subs.style.background=", block)
        self.assertIn("rgba(17,24,32,", block)
        self.assertIn('querySelectorAll(".subs-row")', block)
        self.assertIn("subsScrollOffset(", block)
        self.assertIn("subsScrollPlan(", block)
        self.assertIn("subsChunkIndex(", block)
        self.assertIn("syncSubsScroll()", block)

    def test_second_line_falls_back_to_the_next_segment(self):
        block = _function_block(self.src, "function initChaptersAndSubs(ctx){")
        self.assertIn("const nextSeg=", block)
        self.assertIn("segmentInCurrentScope(seg,scope)", block,
                      "下一句必须与当前句共用素材隔离 scope")
        self.assertIn('subs.dataset.subsNext=', block)
        self.assertIn("subs-next", block)
        self.assertIn("const nextHit=hasTrans?null:nextSeg(hit);", block,
                      "第二行决策顺序必须是译文优先、其次下一句")
        self.assertGreater(block.index("const nextSeg="),
                           block.index("const currentSeg="),
                           "下一句计算必须建立在当前句之上")

    def test_chunk_mode_swaps_track_text_without_rebuilding_panel(self):
        block = _function_block(self.src, "function initChaptersAndSubs(ctx){")
        self.assertIn("track.textContent=", block,
                      "分段切换只替换轨道文本，避免重建字幕条闪烁")
        self.assertIn("__subsFullText", block,
                      "必须保留完整原文用于重新测算与块切分")

    def test_subtitle_raf_is_owned_and_stopped_with_the_app(self):
        stop = _function_block(self.src, "function stopSubsRaf(){")
        self.assertIn("cancelAnimationFrame", stop)
        self.assertIn("subsRafId=0", stop)
        shutdown = _function_block(self.src, "function stopAllAppActivity(){")
        self.assertIn("stopSubsRaf()", shutdown)
        switch = _function_block(self.src, "function clearSelectedTaskView(){")
        self.assertIn("stopSubsRaf()", switch, "切换任务必须取消旧字幕动画")
        block = _function_block(self.src, "function initChaptersAndSubs(ctx){")
        self.assertIn("startSubsRaf()", block)
        self.assertIn("stopSubsRaf()", block)
        self.assertNotIn("subsState.overflow", block)

    def test_appearance_settings_are_loaded_saved_and_drafted(self):
        draft = self.src[self.src.index("const SETTINGS_DRAFT_FIELDS=["):
                         self.src.index("];", self.src.index("const SETTINGS_DRAFT_FIELDS=["))]
        for selector in ("#setSubsFontSize", "#setSubsFontSizeFullscreen",
                         "#setSubsBgOpacity"):
            self.assertIn(selector, draft)
        self.assertNotIn("#setSubsOverflow", draft,
                         "溢出模式下拉框已删除，草稿字段不得残留")
        load = _function_block(self.src, "async function loadSettings(){")
        self.assertIn("applySubsSettings(s)", load)
        save = _arrow_block(self.src, '$("#setSave").onclick=async()=>{')
        self.assertIn("subs_font_size:", save)
        self.assertIn("subs_font_size_fullscreen:", save)
        self.assertIn("subs_bg_opacity:", save)
        self.assertNotIn("subs_overflow", save,
                         "保存载荷不得携带已删除的 subs_overflow")
        self.assertIn("applySubsSettings(values,{applyLive:true})", save)
        self.assertNotIn("applyDefaultPlayerToggles", save,
                         "保存设置不得重置当前任务的字幕/译文字开关")
        apply = _function_block(self.src, "function applySubsSettings(source,opts={}){")
        self.assertIn("subsState.fontSize=", apply)
        self.assertIn("subsState.fullscreenFontSize=", apply)
        self.assertIn("subsState.bgOpacity=", apply)
        self.assertNotIn("subsState.overflow=", apply)
        self.assertIn("Math.min(28", apply)
        self.assertIn("Math.min(48", apply)
        self.assertIn("Math.min(100", apply)
        self.assertIn("playerSettingsApply({subs:true})", apply,
                      "保存后必须把新外观实时应用到当前播放器")

    def test_subtitle_layout_switches_between_preview_and_fullscreen(self):
        block = _function_block(self.src, "function initChaptersAndSubs(ctx){")
        self.assertIn("document.fullscreenElement", block,
                      "字幕布局必须按全屏状态分流")
        self.assertIn("subsState.fullscreenFontSize", block,
                      "全屏必须使用独立字号")
        self.assertIn('"84px"', block, "全屏保持标准字幕位")
        self.assertIn('"8px"', block, "预览窗口字幕贴近预览进度条")
        self.assertIn('addEventListener("fullscreenchange"', block)
        self.assertIn('addEventListener("seeked"', block)
        self.assertIn("ResizeObserver", block)
        with open(os.path.join(ROOT, "web", "app.css"), encoding="utf-8") as file:
            css = re.sub(r"\s+", "", file.read())
        self.assertRegex(css, r"\.player-subs\{[^}]*bottom:8px")
        self.assertRegex(css, r"\.player-wrap:fullscreen\.player-subs\{[^}]*bottom:84px")

    def test_save_live_applies_translation_without_resetting_toggles(self):
        save = _arrow_block(self.src, '$("#setSave").onclick=async()=>{')
        self.assertIn("applyTranslateSettings(values,{applyLive:true,render:true})",
                      save)
        apply = _function_block(self.src, "function applyTranslateSettings(source,opts={}){")
        self.assertNotIn("applyDefaultPlayerToggles", apply,
                         "保存设置不得把开关重置回默认值")
        self.assertIn("playerSettingsApply({translation:true})", apply,
                      "目标语言变化后必须立即按新语言重新翻译")
        select = _function_block(self.src, "async function select(id, opts={}){")
        self.assertIn("applyDefaultPlayerToggles();", select,
                      "默认开关只允许在打开任务时恢复")

    def test_subtitle_bar_spans_96_percent_of_the_picture(self):
        block = _function_block(self.src, "function initChaptersAndSubs(ctx){")
        self.assertIn("Math.round(cwFinal*0.96)", block,
                      "字幕条宽度必须约为画面宽度的 96%")
        self.assertIn("Math.round(cwFinal*0.02)", block,
                      "字幕条左右各留约 2% 边距")
        self.assertNotIn("0.84", block, "旧的 84% 宽度必须删除")
        self.assertIn('subs.style.left="2%";subs.style.right="2%"', block,
                      "拿不到画面尺寸时 CSS 回退边距同样为 2%")


class SelectionCleanupContractTest(unittest.TestCase):
    """切换任务先清空旧视图；timeline 失败显示错误并回到安全空态。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()

    def test_select_clears_old_view_before_timeline_and_recovers_on_failure(self):
        block = _function_block(self.src, "async function select(id, opts={}){")
        self.assertIn("clearSelectedTaskView()", block, "select 缺少旧视图清理入口")
        self.assertLess(block.index("clearSelectedTaskView()"), block.index("/timeline"),
                        "旧视图必须在请求时间线前清空")
        clear = _function_block(self.src, "function clearSelectedTaskView(){")
        self.assertIn("data=null", clear, "切换任务时必须丢弃上一任务的数据")
        self.assertIn("try{", block)
        self.assertIn("}catch(e){", block)
        catch = block[block.index("}catch(e){"):]
        self.assertIn("clearSelectedTaskView()", catch,
                      "timeline 失败后必须回到安全空态")
        self.assertIn("加载任务失败", catch)

    def test_row_and_search_clicks_handle_select_failures(self):
        block = _function_block(self.src, "async function loadList(){")
        self.assertGreaterEqual(
            block.count("select(el.dataset.id).catch("), 2,
            "任务行点击与键盘选中都必须 catch 选中失败")
        search = _function_block(self.src, "function renderSearchResults(){")
        self.assertIn("select(vid).", search, "搜索结果行跳转未处理选中失败")
        self.assertIn(".catch(", search)


class BrandMarkContractTest(unittest.TestCase):
    """品牌标识：64 网格 SVG 是唯一构图来源，网页 favicon 与标题共用同一文件。"""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as file:
            cls.html = file.read()
        with open(os.path.join(ROOT, "web", "brand.svg"), encoding="utf-8") as file:
            cls.svg = file.read()

    def _tags(self, name):
        tags = re.findall(r"<%s\b[^>]*>" % name, self.svg)
        self.assertTrue(tags, "brand.svg 缺少 <%s>" % name)
        return tags

    def test_svg_is_blue_rounded_badge_with_play_and_two_caption_lines(self):
        self.assertIn('viewBox="0 0 64 64"', self.svg)
        badge = [tag for tag in self._tags("rect")
                 if 'width="64"' in tag and 'height="64"' in tag]
        self.assertEqual(len(badge), 1, "徽章底应为唯一的 64×64 圆角矩形")
        self.assertIn('rx="14"', badge[0])
        self.assertRegex(badge[0], r'fill="#2563eb"')
        play = [tag for tag in self._tags("path") if "#fff" in tag]
        self.assertEqual(len(play), 1, "播放三角应为唯一白色 path")
        self.assertRegex(play[0], r'd="M\d+ \d+ \d+ \d+ \d+ \d+Z?"')
        bars = [tag for tag in self._tags("rect") if 'width="64"' not in tag]
        self.assertEqual(len(bars), 2, "双字幕线应为两条白色圆角矩形")
        for bar in bars:
            self.assertRegex(bar, r'fill="#fff"')
            self.assertIn('height="5"', bar)
            self.assertIn('rx="2.5"', bar)
        self.assertNotRegex(self.svg, r"<text[\s>]")
        self.assertNotRegex(self.svg, r"<tspan[\s>]")

    def test_index_uses_brand_svg_for_favicon_and_header_title(self):
        icon = re.search(r'<link[^>]*rel="icon"[^>]*>', self.html)
        self.assertIsNotNone(icon, "网页缺少 favicon 链接")
        self.assertIn('href="/brand.svg"', icon.group(0))
        self.assertIn('type="image/svg+xml"', icon.group(0))
        title = re.search(r"<h1[^>]*>(.*?)</h1>", self.html, re.S)
        self.assertIsNotNone(title, "网页缺少 h1")
        inner = title.group(1)
        self.assertRegex(inner, r'<img[^>]*src="/brand\.svg"')
        self.assertRegex(inner, r'alt=""')
        self.assertNotIn("style=", inner)
        self.assertIn("视频信息提取台", re.sub(r"<[^>]+>", "", inner))

    def test_brand_svg_route_serves_the_real_file(self):
        import asyncio
        import sys

        for path in (ROOT, os.path.join(ROOT, "app")):
            if path not in sys.path:
                sys.path.insert(0, path)
        import main

        async def get():
            messages = []
            request_sent = False
            response_done = asyncio.Event()

            async def receive():
                nonlocal request_sent
                if not request_sent:
                    request_sent = True
                    return {"type": "http.request", "body": b"", "more_body": False}
                # 等待响应真正结束，再回报断开；既不能忙循环，也不能提前截断文件体
                await response_done.wait()
                return {"type": "http.disconnect"}

            async def send(message):
                messages.append(message)
                if message["type"] == "http.response.body" and not message.get("more_body", False):
                    response_done.set()

            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "GET",
                "scheme": "http",
                "path": "/brand.svg",
                "raw_path": b"/brand.svg",
                "query_string": b"",
                "root_path": "",
                "headers": [(b"host", b"127.0.0.1:8000")],
                "server": ("127.0.0.1", 8000),
                "client": ("127.0.0.1", 12345),
            }
            await main.app(scope, receive, send)
            return messages

        messages = asyncio.run(get())
        start = next(m for m in messages if m["type"] == "http.response.start")
        self.assertEqual(start["status"], 200)
        headers = dict(start["headers"])
        self.assertEqual(headers[b"content-type"].split(b";")[0], b"image/svg+xml")
        body = b"".join(m.get("body", b"") for m in messages
                        if m["type"] == "http.response.body")
        with open(os.path.join(ROOT, "web", "brand.svg"), "rb") as file:
            self.assertEqual(body, file.read(), "路由返回的不是 brand.svg 本体")


class AccentContrastContractTest(unittest.TestCase):
    """七套强调色在浅/深两种模式下的按钮前景对比度必须达到 4.5:1。"""

    THEMES = ("mint", "orange", "sky", "cream", "lavender", "sakura", "rose")

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(ROOT, "web", "app.css"), encoding="utf-8") as file:
            cls.css = file.read()

    @staticmethod
    def _rule_body(css, selector):
        match = re.search(r"(?m)^" + re.escape(selector) + r"\s*\{([^}]*)\}", css)
        if not match:
            raise AssertionError("缺少主题规则 %s" % selector)
        return match.group(1)

    @staticmethod
    def _token(body, name):
        match = re.search(r"--" + re.escape(name) +
                          r"\s*:\s*(#[0-9a-fA-F]{6}|rgba\([^)]*\))", body)
        if not match:
            raise AssertionError("缺少颜色令牌 --%s" % name)
        return match.group(1)

    @staticmethod
    def _rgba(value):
        if value.startswith("rgba"):
            parts = [part.strip() for part in value[5:-1].split(",")]
            return (int(round(float(parts[0]))), int(round(float(parts[1]))),
                    int(round(float(parts[2]))), float(parts[3]))
        value = value.lstrip("#")
        return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4)) + (1.0,)

    @classmethod
    def _flatten(cls, value, background):
        red, green, blue, alpha = cls._rgba(value)
        base_red, base_green, base_blue, _ = cls._rgba(background)
        return "#%02x%02x%02x" % (
            round(red * alpha + base_red * (1 - alpha)),
            round(green * alpha + base_green * (1 - alpha)),
            round(blue * alpha + base_blue * (1 - alpha)))

    @classmethod
    def _luminance(cls, value):
        channels = []
        for channel in cls._rgba(value)[:3]:
            channel = channel / 255
            channels.append(channel / 12.92 if channel <= 0.04045
                            else ((channel + 0.055) / 1.055) ** 2.4)
        red, green, blue = channels
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue

    @classmethod
    def _contrast(cls, foreground, background):
        high, low = sorted((cls._luminance(foreground), cls._luminance(background)),
                           reverse=True)
        return (high + 0.05) / (low + 0.05)

    def test_accent_and_hover_deep_keep_button_text_at_least_4_5_to_1(self):
        for mode, selector in (
                ("light", '[data-accent="%s"]'),
                ("dark", '[data-theme="dark"][data-accent="%s"]')):
            for key in self.THEMES:
                body = self._rule_body(self.css, selector % key)
                accent = self._token(body, "accent")
                deep = self._token(body, "accent-deep")
                foreground = self._token(body, "accent-fg")
                with self.subTest(mode=mode, theme=key, state="default"):
                    ratio = self._contrast(accent, foreground)
                    self.assertGreaterEqual(ratio, 4.5,
                                            "%s/%s 默认按钮对比度仅 %.2f:1" %
                                            (mode, key, ratio))
                with self.subTest(mode=mode, theme=key, state="hover"):
                    ratio = self._contrast(deep, foreground)
                    self.assertGreaterEqual(ratio, 4.5,
                                            "%s/%s hover 按钮对比度仅 %.2f:1" %
                                            (mode, key, ratio))

    def test_accent_foreground_follows_the_brand_blue_rule(self):
        for mode, selector in (
                ("light", '[data-accent="%s"]'),
                ("dark", '[data-theme="dark"][data-accent="%s"]')):
            for key in self.THEMES:
                foreground = self._token(self._rule_body(self.css, selector % key),
                                         "accent-fg")
                if mode == "light" and key == "mint":
                    self.assertEqual(foreground.lower(), "#ffffff",
                                     "品牌蓝在浅色模式使用白字")
                    continue
                self.assertLess(self._luminance(foreground), 0.2,
                                "%s/%s 的按钮前景不够深" % (mode, key))

    def test_every_theme_has_a_light_tint_and_a_dark_tint(self):
        for mode, selector in (
                ("light", '[data-accent="%s"]'),
                ("dark", '[data-theme="dark"][data-accent="%s"]')):
            for key in self.THEMES:
                body = self._rule_body(self.css, selector % key)
                self.assertNotEqual(self._token(body, "accent-weak"),
                                    self._token(body, "accent"))
                self.assertNotEqual(self._token(body, "accent-deep"),
                                    self._token(body, "accent"))

    def test_accent_ink_stays_readable_on_panels_and_tints(self):
        for mode, selector, surface in (
                ("light", '[data-accent="%s"]', "#ffffff"),
                ("dark", '[data-theme="dark"][data-accent="%s"]', "#161b22")):
            for key in self.THEMES:
                body = self._rule_body(self.css, selector % key)
                ink = self._token(body, "accent-ink")
                weak = self._token(body, "accent-weak")
                for background in (surface, self._flatten(weak, surface)):
                    ratio = self._contrast(ink, background)
                    self.assertGreaterEqual(
                        ratio, 4.5,
                        "%s/%s 的文字强调色在 %s 上仅 %.2f:1" %
                        (mode, key, background, ratio))


class BrandBlueAccentContractTest(unittest.TestCase):
    """默认强调色与品牌图标底色统一为蓝色，禁止旧青绿令牌回潮。"""

    LIGHT = {
        "accent": "#2563eb",
        "accent-weak": "#eff6ff",
        "accent-deep": "#1d4ed8",
        "accent-ink": "#1e40af",
        "accent-fg": "#ffffff",
        "glow": "rgba(37,99,235,.20)",
        "ring": "rgba(37,99,235,.35)",
    }
    DARK = {
        "accent": "#3b82f6",
        "accent-weak": "rgba(59,130,246,.16)",
        "accent-deep": "#60a5fa",
        "accent-ink": "#93c5fd",
        "accent-fg": "#0b1220",
        "glow": "rgba(59,130,246,.26)",
        "ring": "rgba(59,130,246,.4)",
    }
    LEGACY_TEAL = (
        "#39c5bb", "#2aa89f", "#0c6b64", "#e6f8f6", "#103c38",
        "#061a18", "#08201d", "#6ee7dd", "rgba(57,197,187",
        "rgba(42,168,159", "rgba(12,107,100",
    )

    @classmethod
    def setUpClass(cls):
        def read(*parts):
            with open(os.path.join(ROOT, *parts), encoding="utf-8") as file:
                return file.read()
        cls.css = read("web", "app.css")
        cls.html = read("web", "index.html")
        cls.svg = read("web", "brand.svg")
        cls.popup = read("extension", "popup.css")
        cls.worker = read("extension", "service-worker.js")

    @staticmethod
    def _body(css, selector):
        match = re.search(r"(?m)^" + re.escape(selector) + r"\s*\{([^}]*)\}", css)
        if not match:
            raise AssertionError("缺少主题规则 %s" % selector)
        return match.group(1)

    @staticmethod
    def _decl(body, name):
        match = re.search(r"--" + re.escape(name) + r"\s*:\s*([^;}+]+)", body)
        if not match:
            raise AssertionError("缺少颜色令牌 --%s" % name)
        return match.group(1).strip().lower().replace(" ", "")

    def _assert_palette(self, css, label, selectors, palette):
        for selector, expected in zip(selectors, palette):
            body = self._body(css, selector)
            for name, value in expected.items():
                self.assertEqual(
                    self._decl(body, name), value,
                    "%s %s 的 --%s 必须为 %s" % (label, selector, name, value))

    def test_web_defaults_use_the_brand_blue_palette(self):
        self._assert_palette(
            self.css, "web",
            ('[data-accent="mint"]', '[data-theme="dark"][data-accent="mint"]'),
            (self.LIGHT, self.DARK))

    def test_extension_popup_mirrors_the_web_palette(self):
        self._assert_palette(
            self.popup, "popup",
            ('[data-accent="mint"]', '[data-theme="dark"][data-accent="mint"]'),
            (self.LIGHT, self.DARK))

    def test_root_tokens_share_the_light_accent(self):
        root = self._body(self.css, ":root")
        self.assertEqual(self._decl(root, "accent"), "#2563eb")
        self.assertEqual(self._decl(root, "accent-weak"), "#eff6ff")
        self.assertEqual(self._decl(root, "accent-deep"), "#1d4ed8")
        self.assertIn("--flow-a:rgba(37,99,235,.32)", self.css)
        self.assertIn("--flow-a:rgba(59,130,246,.26)", self.css)

    def test_brand_swatch_and_focus_ring_paint_brand_blue(self):
        self.assertIn('.swatch[data-a="mint"]{background:#2563eb}', self.css)
        self.assertIn("box-shadow:0 0 0 3px var(--ring)", self.css)

    def test_service_worker_badge_uses_the_blue_palette(self):
        self.assertIn('processed ? "#1d4ed8" : null', self.worker)

    def test_brand_svg_documents_the_tint_mechanism_without_hue_rotate(self):
        self.assertNotIn("hue-rotate", self.css)
        self.assertNotIn("hue-rotate", self.html)
        self.assertNotIn("hue-rotate", self.svg)
        self.assertIn("filter:url(#brandTint)", self.css)
        self.assertIn("brandTint", self.svg)
        self.assertIn("feColorMatrix", self.svg)

    def test_no_legacy_teal_values_survive_in_shipped_ui_assets(self):
        for name, text in (
                ("web/app.css", self.css), ("web/index.html", self.html),
                ("extension/popup.css", self.popup),
                ("extension/service-worker.js", self.worker)):
            low = text.lower()
            for legacy in self.LEGACY_TEAL:
                self.assertNotIn(legacy, low, "%s 仍残留旧青绿值 %s" % (name, legacy))


class DeletedCleanupContractTest(unittest.TestCase):
    """SSE deleted 与本地删除共用清理：含横幅、播放器与总结计数。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()

    def test_deleted_cleanup_is_shared_and_stops_player_and_banner(self):
        helper = _function_block(self.src, "function clearDeletedTaskView(reason){")
        for token in ('$("#banner").classList.remove("show")',
                      '$("#bannerText").textContent=""',
                      'removeAttribute("src")',
                      ".pause()",
                      '$("#sumState").textContent=""',
                      "$(\"#pane\").innerHTML"):
            self.assertIn(token, helper, "删除清理缺少：%s" % token)
        submit = _function_block(self.src, "async function submitDelete(){")
        self.assertIn("clearDeletedTaskView(", submit, "本地删除未走共享清理")
        deleted = _function_block(self.src, "function onDeleted(id){")
        self.assertIn("clearDeletedTaskView(", deleted, "SSE deleted 未走共享清理")
        self.assertNotIn("current=null", deleted, "清理逻辑不应在两条路径里各自复制")


class InputIdentityAndModelPickerContractTest(unittest.TestCase):
    """链接/搜索输入的身份语义、密钥身份区分与服务商/模型选择契约。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()
        with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as file:
            cls.html = file.read()

    def _tag(self, tag, element_id):
        match = re.search(r"<%s[^>]*id=\"%s\"[^>]*>" % (tag, re.escape(element_id)),
                          self.html)
        self.assertIsNotNone(match, "缺少 <%s id=\"%s\">" % (tag, element_id))
        return match.group(0)

    def _handler(self, marker):
        start = self.src.index(marker)
        end = self.src.index("\n});", start) + 4
        return self.src[start:end]

    def test_url_input_uses_url_semantics_without_password_or_history_affordance(self):
        tag = self._tag("input", "url")
        self.assertIn('type="url"', tag)
        self.assertIn('inputmode="url"', tag)
        self.assertIn('autocomplete="off"', tag)
        self.assertIn('autocorrect="off"', tag)
        self.assertIn('autocapitalize="none"', tag)
        self.assertIn('spellcheck="false"', tag)
        self.assertIn('name="url"', tag)
        self.assertNotIn("password", tag.lower(),
                         "视频链接框不得被密码管理器识别为密码或历史字段")

    def test_task_and_result_search_disable_history_and_submit_on_enter_only(self):
        for element_id in ("taskSearch", "search"):
            tag = self._tag("input", element_id)
            self.assertIn('type="search"', tag)
            self.assertIn('autocomplete="off"', tag)
            self.assertIn('autocorrect="off"', tag)
            self.assertIn('autocapitalize="none"', tag)
            self.assertIn('spellcheck="false"', tag)
            self.assertNotIn("name=", tag,
                             "%s 不应带 name，避免浏览器把搜索词写入表单历史" % element_id)
        result = self._handler('$("#search").addEventListener("keydown"')
        self.assertIn("preventDefault()", result)
        self.assertIn("doSearch()", result)
        task = self._handler('$("#taskSearch").addEventListener("keydown"')
        self.assertIn("preventDefault()", task)
        self.assertIn("loadList()", task)

    def test_summary_and_doubao_keys_have_distinct_names_labels_and_current_password(self):
        summary = self._tag("input", "setKey")
        doubao = self._tag("input", "setAsrKey")
        self.assertIn('name="summary_api_key"', summary)
        self.assertIn('name="doubao_api_key"', doubao)
        self.assertNotEqual(summary, doubao)
        for tag in (summary, doubao):
            self.assertIn('type="password"', tag)
            self.assertIn('autocomplete="current-password"', tag,
                          "密钥框必须保留密码管理器可识别的 current-password")
            self.assertNotIn('name="url"', tag,
                             "密钥不得串成视频 URL 字段")
        self.assertIn('<label for="setKey">AI 总结 API Key</label>', self.html)
        self.assertIn('<label for="setAsrKey">豆包 API Key</label>', self.html)
        self.assertIn("AI 总结密钥说明", self.html)
        self.assertIn("豆包密钥说明", self.html)

    def test_provider_and_model_controls_use_selects_and_fetched_list_only(self):
        provider = self._tag("select", "setProvider")
        model = self._tag("select", "setModel")
        self.assertIn('name="provider"', provider)
        self.assertIn('name="model"', model)
        self.assertIn('id="setModelFetch"', self.html)
        self.assertIn("获取模型列表", self.html)
        self.assertIn('id="setModelHint"', self.html)
        self.assertIn("请先获取模型列表", self.html)
        for token in ('id="setModelManual"', 'id="setModelAdd"',
                      "手动添加模型 ID"):
            self.assertNotIn(token, self.html,
                             "自动获取已覆盖全部模型，手动添加入口必须删除")
        self.assertNotIn('id="setModelManual"', self.src)
        self.assertNotIn('id="setModelAdd"', self.src)

    def test_provider_presets_are_fetched_and_include_domestic_providers(self):
        self.assertIn('api("/api/providers")', self.src,
                      "服务商下拉必须从 GET /api/providers 读取预设")
        for label in ("DeepSeek", "月之暗面", "智谱", "通义千问", "火山方舟", "硅基流动"):
            self.assertIn(label, self.src, "缺少国产服务商预设：%s" % label)
        self.assertIn("function normalizeProviders(", self.src)
        self.assertIn("function renderProviderOptions(", self.src)
        handler = self._handler('$("#setProvider").addEventListener("change"')
        self.assertIn('$("#setBase").value=preset.api_base', handler,
                      "切换服务商必须自动填 API 地址")
        self.assertIn("setModelOptions(", handler,
                      "切换服务商应回到真实列表空态，等待用户获取")
        for token in ("preset.models", "preset.default_model", "default_model"):
            self.assertNotIn(token, handler,
                             "切换服务商不得再注入预设旗舰模型")
        self.assertNotIn("preset.models&&preset.models.length", self.src,
                         "必须删除按预设注入模型列表的硬编码回退")
        init = _function_block(self.src, "async function loadSettings(){")
        self.assertIn("renderProviderOptions(", init)
        self.assertIn("setModelValue(", init,
                      "初始化必须保留已保存的自定义模型")
        self.assertNotIn('dispatchEvent(new Event("change"))', init,
                         "初始化不得触发切换默认值，否则会覆盖已保存的自定义配置")

    def test_summary_draft_and_test_connection_carry_the_typed_key(self):
        draft = _function_block(self.src, "function summaryDraft(){")
        self.assertIn('$("#setKey").value.trim()', draft,
                      "summaryDraft 必须读取输入框中的密钥草稿")
        self.assertIn("values.api_key=key", draft,
                      "非空草稿密钥应随 summaryDraft 提交")
        start = self.src.index('$("#setTest").onclick=()=>withDisabled("#setTest",async()=>{')
        test = self.src[start:self.src.index("\n});", start) + 4]
        self.assertIn('"/api/settings/test"', test)
        self.assertIn("values:summaryDraft()", test,
                      "测试连接必须提交包含密钥草稿的统一 values")

    def test_model_list_is_requested_only_on_click_with_the_current_draft(self):
        self.assertEqual(self.src.count("/api/settings/models"), 2,
                         "AI 总结与画面语义都只能在各自显式点击路径中请求模型列表")
        block = _arrow_block(self.src, '$("#setModelFetch").onclick=()=>withDisabled("#setModelFetch",async()=>{')
        self.assertIn('method:"POST"', block)
        self.assertIn('"/api/settings/models"', block)
        self.assertIn("const values=summaryDraft()", block)
        self.assertIn("values.api_key", block,
                      "获取模型列表应提交当前输入框中的密钥草稿")
        self.assertIn("JSON.stringify({values})", block)
        self.assertIn("raw.ok===false", block,
                      "后端 ok:false 的具体错误必须转成 toast")
        self.assertIn("raw.error", block)
        self.assertIn("setModelOptions(", block)
        self.assertIn("normalizeModelIds(", block)
        self.assertIn("toast(", block, "获取模型结果必须走 toast")
        self.assertIn("setModelOptions([],", block,
                      "空列表必须回到禁用占位，避免静默改配置")
        self.assertNotIn("setModelValue(", block,
                         "获取列表路径不得再手动追加模型")
        self.assertNotIn("setModelAdd", self.src)

    def test_model_options_keep_actual_order_and_annotate_current_config(self):
        block = _function_block(self.src, "function setModelOptions(models,selected){")
        self.assertIn("normalizeModelIds(models)", block)
        self.assertIn("ids.map(", block,
                      "下拉选项必须按接口返回顺序生成")
        self.assertNotIn("sort(", block,
                         "模型顺序由后端按顺位返回，前端不得重排")
        self.assertIn("!ids.includes(current)", block)
        self.assertIn("（当前配置）", block,
                      "不在真实列表中的当前配置必须标注")
        self.assertIn("unshift(", block,
                      "当前配置项只能置顶补充，不能覆盖真实列表顺序")
        self.assertIn("sel.disabled", block)
        self.assertIn("请先获取模型列表", block)
        self.assertIn("updateModelHint", block,
                      "空态必须给出获取模型列表的引导")
        hint = _function_block(self.src, "function updateModelHint(show){")
        self.assertIn("#setModelHint", hint)

    def test_model_css_keeps_tools_inline_without_feedback_rows(self):
        with open(os.path.join(ROOT, "web", "app.css"), encoding="utf-8") as file:
            css = file.read()
        self.assertRegex(css, r"\.field-inline\{[^}]*display:flex")
        self.assertRegex(css, r"\.field-inline input\{[^}]*flex:1")
        self.assertRegex(css, r"#setModelFetch\{[^}]*width:100%")
        self.assertNotIn("#setModelAdd", css,
                         "手动添加按钮样式必须随入口一起删除")
        for element_id in ("modelMsg", "providerMsg", "setModelMsg"):
            self.assertNotIn('id="%s"' % element_id, self.html,
                             "模型/服务商反馈应使用 toast，不得新增文档流提示行")


class AssetCarouselAndDescriptionContractTest(unittest.TestCase):
    """二代播放器素材翻页、实况播放与简介展示的结构/可访问性契约。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()
        with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as file:
            cls.html = file.read()
        with open(os.path.join(ROOT, "web", "app.css"), encoding="utf-8") as file:
            cls.css = file.read()

    def test_player_area_exposes_carousel_with_accessible_controls(self):
        for token in ('id="playerCarousel"', 'id="playerTrack"',
                      'id="carouselPrev"', 'id="carouselNext"',
                      'id="carouselCounter"', 'id="carouselDots"'):
            self.assertIn(token, self.html)
        self.assertIn('aria-roledescription="carousel"', self.html)
        self.assertIn('aria-label="上一张"', self.html)
        self.assertIn('aria-label="下一张"', self.html)
        self.assertIn('role="group"', self.html)

    def test_carousel_uses_native_horizontal_scroll_and_scroll_snap(self):
        self.assertRegex(self.css, r"\.player-track\{[^}]*overflow-x:auto")
        self.assertRegex(self.css, r"\.player-track\{[^}]*scroll-snap-type:x mandatory")
        self.assertRegex(self.css, r"\.carousel-slide\{[^}]*scroll-snap-align:center")
        self.assertRegex(self.css, r"\.carousel-slide\{[^}]*flex:0 0 100%")
        self.assertIn("scrollLeft", self.src)
        self.assertIn("scrollTo({left", self.src)
        self.assertIn("prefers-reduced-motion", self.css)
        self.assertIn("overscroll-behavior-x:contain", self.css)
        self.assertIn("touch-action:manipulation", self.css)
        self.assertLess(self.html.index('id="carouselPrev"'),
                        self.html.index('id="playerTrack"'),
                        "上一张/下一张控件应在 track 之前进入焦点顺序")
        self.assertIn('aria-roledescription","slide"', self.src)
        self.assertIn("next.focus({preventScroll:true})", self.src)

    def test_carousel_buttons_have_focus_visible_and_reduced_motion(self):
        self.assertRegex(self.css, r"\.carousel-btn:focus-visible\{")
        self.assertRegex(
            self.css,
            r"@media \(prefers-reduced-motion: reduce\)\{[^}]*scroll-behavior:auto")
        self.assertIn("#player[hidden]{display:none}", self.css)
        self.assertIn(".player-carousel[hidden]{display:none}", self.css)

    def test_images_and_live_photo_use_different_players(self):
        self.assertIn("carousel-img", self.src)
        self.assertIn("carousel-motion", self.src)
        self.assertIn("motion_url", self.src)
        motion = _function_block(self.src, "function assetMotionUrl(asset){")
        self.assertIn("motion_url", motion)
        self.assertNotIn("live_video_url", motion,
                         "无本地 motion_url 时不得依赖远端 live_video_url")
        self.assertIn("location.origin", motion,
                      "只有同源 motion_url 才视为本地可播放资源")
        self.assertIn("playsinline", self.src)
        self.assertIn("controls", self.src)
        self.assertIn("pauseCarouselMedia", self.src)

    def test_active_image_is_eager_and_errors_offer_retry(self):
        self.assertIn('setAttribute("loading",active?"eager":"lazy")', self.src)
        self.assertIn("图片加载失败，点击重试", self.src)
        self.assertIn("实况视频加载失败，点击重试", self.src)
        self.assertIn("asset-thumb-fail", self.src)
        self.assertIn("retryMediaSrc", self.src)
        self.assertIn("选择素材：", self.src)
        self.assertNotIn('img.style.display="none"', self.src,
                         "图片失败不得再永久 display:none")

    def test_caption_overlay_and_legacy_image_modal_are_removed(self):
        self.assertNotIn('id="imagePreviewDialog"', self.html,
                         "旧大图弹窗 DOM 必须删除")
        self.assertNotIn("openImagePreview", self.src)
        self.assertNotIn("closeImagePreview", self.src)
        self.assertNotIn(".carousel-caption", self.css,
                         "图片上不得再覆盖 caption 文字")
        self.assertNotIn(".image-preview-body", self.css)
        self.assertIn(".carousel-notice", self.css)
        self.assertIn('id="carouselNotice"', self.html)
        self.assertLess(self.html.index('id="carouselNotice"'),
                        self.html.index('id="playerTrack"'),
                        "不可用提示应放在轨道外，不遮挡图片主体")
        self.assertLess(self.html.index('id="playerTrack"'),
                        self.html.index('class="carousel-hud"'),
                        "页码/圆点应放在轨道之后，不覆盖图片主体")
        self.assertNotRegex(self.css, r"\.carousel-hud\{[^}]*position:absolute")
        self.assertIn("function selectAsset(", self.src)
        self.assertIn("assetIndexForItem", self.src)

    def test_keyboard_ignores_media_controls_and_reset_pauses_main_video(self):
        focus = _function_block(self.src, "function isInteractiveTarget(target){")
        self.assertIn('tag==="VIDEO"||tag==="AUDIO"', focus,
                      "VIDEO/AUDIO 焦点下必须让原生键盘处理")
        reset = _function_block(self.src, "function resetPlayerCarousel(){")
        self.assertIn("player.pause()", reset, "reset 必须兜底暂停主视频")

    def test_carousel_signature_includes_label_and_caption(self):
        block = _function_block(self.src, "function renderPlayerCarousel(assets){")
        signature = block[block.index("const signature="):block.index("if(track.dataset.signature!==signature)")]
        self.assertIn("slide.asset.label", signature)
        self.assertIn("slide.asset.caption", signature)

    def test_description_toggle_recomputes_after_resize(self):
        self.assertIn("function refreshDescriptionToggle(){", self.src)
        self.assertIn("ResizeObserver", self.src)
        self.assertIn('window.addEventListener("resize",refreshDescriptionToggle)', self.src)

    def test_description_sits_between_player_and_tags_and_is_safe(self):
        player_end = self.html.index('class="panel video-card glass-panel"')
        desc_at = self.html.index('id="videoDescription"')
        tags_at = self.html.index('id="videoTags"')
        self.assertLess(player_end, desc_at)
        self.assertLess(desc_at, tags_at,
                        "简介应位于播放器下方、标签之前")
        self.assertIn('id="videoDescriptionText"', self.html)
        self.assertIn('id="videoDescriptionToggle"', self.html)
        block = _function_block(self.src, "function renderDescription(){")
        self.assertIn("textContent", block)
        self.assertNotIn("innerHTML", block,
                         "简介必须使用 textContent 安全渲染，不得拼接 HTML")
        self.assertIn("hidden", block)

    def test_media_lightbox_is_body_level_viewport_fitted_and_keyboard_closable(self):
        for token in ('id="mediaLightbox"', 'id="mediaLightboxImg"',
                      'id="mediaLightboxClose"', 'id="mediaLightboxPrev"',
                      'id="mediaLightboxNext"', 'id="mediaLightboxCounter"'):
            self.assertIn(token, self.html)
        self.assertIn('aria-label="图片放大查看"', self.html)
        self.assertLess(self.html.index('id="framePreview"'),
                        self.html.index('id="mediaLightbox"'),
                        "lightbox 必须挂在 body 顶层，避免 backdrop-filter 包含块裁剪")
        self.assertIn("function openMediaLightbox(", self.src)
        self.assertIn("function closeMediaLightbox(", self.src)
        self.assertIn("function lightboxStep(", self.src)
        self.assertIn("e.target===box", self.src,
                      "点击背景必须关闭 lightbox")
        self.assertIn('e.key==="Escape"', self.src)
        self.assertIn('e.key==="ArrowLeft"', self.src)
        self.assertIn('e.key==="ArrowRight"', self.src)
        self.assertIn('lightbox-open', self.src)
        self.assertRegex(self.css, r"\.media-lightbox-img\{[^}]*max-width:90vw")
        self.assertRegex(self.css, r"\.media-lightbox-img\{[^}]*max-height:90vh")
        self.assertRegex(self.css, r"\.media-lightbox-img\{[^}]*object-fit:contain")
        self.assertRegex(self.css, r"\.media-lightbox\{[^}]*background:rgba\(")
        self.assertRegex(self.css, r"\.media-lightbox::backdrop\{[^}]*background:rgba\(")
        self.assertIn("body.lightbox-open", self.css,
                      "lightbox 打开时必须锁定页面滚动")

    def test_description_clamp_masks_overflow_without_hiding_text(self):
        self.assertIn('classList.toggle("is-clamped"', self.src)
        self.assertRegex(
            self.css,
            r"\.video-description\.is-clamped \.video-description-text\{[^}]*mask-image:linear-gradient",
            "折叠超限简介必须使用渐变遮罩而不是隐藏")
        self.assertRegex(self.css, r"\.video-description-text\{[^}]*overflow-wrap:anywhere")
        self.assertRegex(self.css, r"\.video-description\{[^}]*flex:0 0 auto")
        self.assertRegex(self.css, r"\.video-description\{[^}]*min-height:calc\(1\.6em")
        self.assertNotRegex(
            self.css,
            r"\.video-description(?![\w-])(?!\[hidden\])[^{]*\{[^}]*display:none",
            "任何断点都不得用 display:none 隐藏简介正文")

    def test_carousel_active_layout_keeps_player_visible_without_stage_bar(self):
        self.assertRegex(self.css,
                         r"\.player-wrap\.carousel-active\{[^}]*min-height:clamp\(",
                         "轮播激活时 .player-wrap 需要视口相关的最小高度")
        self.assertRegex(self.css,
                         r"\.center-stack\.carousel-active\{[^}]*grid-template-rows:minmax\(clamp\(",
                         "轮播激活时应给视频卡预留足够网格行高")
        self.assertRegex(self.css,
                         r"\.player-wrap\{[^}]*flex:1;min-height:clamp\(")
        self.assertNotIn('id="stage"', self.html)
        self.assertIn("setCarouselLayout(", self.src)
        self.assertIn('classList.toggle("carousel-active"', self.src)

    def test_asset_title_is_motion_aware_and_never_says_static(self):
        self.assertNotIn("静态素材", self.html)
        self.assertNotIn("静态素材", self.src)
        self.assertIn("图片素材", self.src)
        self.assertIn("图片与实况素材", self.src)

    def test_last_vid_is_persisted_and_url_is_kept_in_sync(self):
        self.assertRegex(self.src, r'LAST_VID_KEY\s*=\s*"last_vid"')
        self.assertIn("history.replaceState", self.src)
        self.assertIn("store.remove(LAST_VID_KEY)", self.src)
        self.assertIn("pendingVid=restoreVid()", self.src,
                      "无 ?vid= 深链时才应恢复 last_vid")
        self.assertIn("rememberVid(id)", self.src)
        self.assertIn("forgetVid(id)", self.src)


class SettingsPageStructureContractTest(unittest.TestCase):
    """设置页四页重组：常规 / 模型与 API / 本机环境 / 赞助与插件。

    tab 与 section 一一对应；模型页用四个原生 details 卡片折叠，
    既有字段 ID/name 与 SETTINGS_DRAFT_FIELDS 引用必须继续可用。
    """

    TABS = [("process", "常规"), ("models", "模型与 API"),
            ("platforms", "平台账号"), ("system", "本机环境"),
            ("storage", "存储与更新"), ("account", "赞助与插件")]
    MODELS_CARDS = ["settingsDetailSummary", "settingsDetailAsr",
                    "settingsDetailVisual", "settingsDetailWeb"]
    SECTION_FIELDS = {
        "process": [
            "taskPreset", "taskCustom", "taskAsr", "taskOcr", "taskVision",
            "taskDiarization", "taskOptionSummary", "setAutoSummary",
            "setSpeakerAutoName", "setTokenBudget", "darkToggle",
        ],
        "models": [
            "setProvider", "setModel", "setBase", "setModelFetch",
            "setKey", "setKeyClear", "setTest",
            "setAsrBackend", "setAsrDevice", "asrCloudBox", "asrLanguageField",
            "setAsrLanguage", "asrLanguageHint", "setAsrKey", "setAsrKeyClear",
            "setAsrTest",
            "termsEditor", "termsText", "termsCount", "termsSave",
            "setOcrDedup", "setOcrScene", "visionBox", "visionScopeHint",
            "setVisionBase", "setVisionModel", "setVisionKey", "setVisionKeyClear",
            "setVisionTest", "setWeb", "searchBox", "setSearchProvider",
            "setSearchKey", "setSearchKeyClear", "setSearchTest",
        ],
        "platforms": [
            "accountCard", "accountRow-douyin", "accountRow-bili",
        ],
        "system": [
            "envRefresh", "envStatus", "diaBox", "diaHint", "diaConsent",
            "diaDownload", "diaProgressBar", "diaProgressText",
            "setupWizardReopen", "setupWizardStatus",
        ],
        "storage": [
            "storageStats", "storageCleanup", "appVersionCurrent",
            "appUpdateCheck", "setAutoUpdate",
        ],
        "account": [
            "sponsorConfirm", "sponsorReset", "sponsorHint", "extensionGate",
            "setExtensionToken", "extensionPairField", "extensionPairCode",
        ],
    }
    NAMES = {
        "taskPreset": "task_preset",
        "taskAsr": "asr_enabled",
        "taskOcr": "ocr_enabled",
        "taskVision": "vision_enabled",
        "taskDiarization": "diarization_enabled",
        "setSpeakerAutoName": "speaker_auto_name_enabled",
        "setTokenBudget": "token_budget_per_task",
        "setProvider": "provider",
        "setModel": "model",
        "setBase": "api_base",
        "setKey": "summary_api_key",
        "setAsrLanguage": "asr_doubao_language",
        "setAsrKey": "doubao_api_key",
        "setOcrDedup": "ocr_dedup_phash",
        "setOcrScene": "ocr_scene_detect",
        "setSearchProvider": "search_provider",
        "setSearchKey": "search_api_key",
    }
    IMMEDIATE_ACTIONS = [
        "setModelFetch", "setKeyClear", "setTest",
        "setAsrKeyClear", "setAsrTest", "setVisionKeyClear", "setVisionTest",
        "setSearchKeyClear", "setSearchTest", "termsSave", "envRefresh",
        "diaDownload", "storageCleanup", "setupWizardReopen", "sponsorConfirm",
        "sponsorReset", "setExtensionToken", "darkToggle",
    ]

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as file:
            cls.html = file.read()
        with open(APP_JS, encoding="utf-8") as file:
            cls.src = file.read()
        with open(os.path.join(ROOT, "web", "app.css"), encoding="utf-8") as file:
            cls.css = file.read()
        start = cls.html.index('id="settings"')
        end = cls.html.index('<div class="set-sticky"')
        cls.panel = cls.html[start:end]

    def _section(self, key):
        match = re.search(
            r'<section[^>]*id="settingsSection-%s"[^>]*>(.*?)</section>' % key,
            self.panel, re.S)
        self.assertIsNotNone(match, "缺少设置分区 settingsSection-%s" % key)
        return match.group(0)

    def _draft_selectors(self):
        match = re.search(r"const SETTINGS_DRAFT_FIELDS=\[(.*?)\];", self.src, re.S)
        self.assertIsNotNone(match, "SETTINGS_DRAFT_FIELDS 定义丢失")
        return re.findall(r'"#([A-Za-z0-9_-]+)"', match.group(1))

    def test_four_tabs_pair_with_four_sections(self):
        tabs = re.findall(r'<button[^>]*id="settingsTab-([^"]+)"[^>]*>', self.panel)
        self.assertEqual(tabs, [key for key, _ in self.TABS],
                         "设置页应只剩四页：常规 / 模型与 API / 本机环境 / 赞助与插件")
        sections = re.findall(r'<section[^>]*id="settingsSection-([^"]+)"', self.panel)
        self.assertEqual(sections, tabs, "tab 与 section 必须一一对应且顺序一致")
        self.assertEqual(self.panel.count('role="tablist"'), 1)
        for key, label in self.TABS:
            match = re.search(
                r'<button[^>]*id="settingsTab-%s"[^>]*>(.*?)</button>' % key,
                self.panel, re.S)
            self.assertIsNotNone(match, "缺少设置 tab：%s" % key)
            opening = re.match(r"<button[^>]*>", match.group(0)).group(0)
            self.assertIn('role="tab"', opening)
            self.assertIn('aria-controls="settingsSection-%s"' % key, opening)
            self.assertEqual(re.sub(r"<[^>]+>", "", match.group(1)).strip(), label)
            section = self._section(key)
            self.assertIn('role="tabpanel"', section)
            self.assertIn('aria-labelledby="settingsTab-%s"' % key, section)
        tag_list = re.findall(r'<button[^>]*id="settingsTab-[^"]+"[^>]*>', self.panel)
        self.assertEqual(sum('aria-selected="true"' in tag for tag in tag_list), 1,
                         "初始只能选中一个设置 tab")
        self.assertIn('aria-selected="true"', tag_list[0], "常规页应为默认页")
        self.assertEqual(sum('tabindex="0"' in tag for tag in tag_list), 1,
                         "设置 tabs 必须使用 roving tabindex")
        self.assertIn('tabindex="0"', tag_list[0])
        for tag in tag_list[1:]:
            self.assertIn('tabindex="-1"', tag)

    def test_appearance_lives_in_general_page_without_its_own_tab(self):
        self.assertNotIn("settingsTab-appearance", self.html,
                         "外观不应再占用独立 tab")
        self.assertNotIn("settingsSection-appearance", self.html)
        process = self._section("process")
        self.assertIn("主题外观", process)
        self.assertIn('id="darkToggle"', process)
        swatches = re.findall(r'<button class="swatch"[^>]*data-a="([^"]+)"', process)
        self.assertEqual(swatches,
                         ["mint", "orange", "sky", "cream", "lavender", "sakura", "rose"],
                         "七套强调色应跟随常规页")

    def test_general_page_keeps_processing_then_appearance_order(self):
        process = self._section("process")
        order = ['id="taskPreset"', 'id="taskCustom"', 'id="taskAsr"',
                 'id="taskOcr"', 'id="taskVision"', 'id="taskDiarization"',
                 'id="setAutoSummary"', 'id="setSpeakerAutoName"',
                 'id="setTokenBudget"', 'id="darkToggle"']
        positions = [process.index(token) for token in order]
        self.assertEqual(positions, sorted(positions),
                         "常规页顺序：默认处理方式 → 四处理项 → 自动总结 → 说话人自动命名 → Token → 外观")
        self.assertIn('<fieldset class="task-custom" id="taskCustom">', process,
                      "四处理项应保持原生 fieldset + legend")

    def test_all_existing_fields_stay_reachable_in_their_page(self):
        seen = []
        for key, field_ids in self.SECTION_FIELDS.items():
            section = self._section(key)
            for field_id in field_ids:
                self.assertEqual(self.html.count('id="%s"' % field_id), 1,
                                 "字段 ID 缺失或重复：%s" % field_id)
                self.assertIn('id="%s"' % field_id, section,
                              "字段 %s 应留在 %s 页" % (field_id, key))
                seen.append(field_id)
        self.assertEqual(len(seen), len(set(seen)), "同一字段不得出现在两个页面")

    def test_existing_name_attributes_are_kept(self):
        for field_id, name in self.NAMES.items():
            tag = re.search(r'<(?:input|select|textarea)[^>]*id="%s"[^>]*>' % field_id,
                            self.html)
            self.assertIsNotNone(tag, "缺少字段：%s" % field_id)
            self.assertIn('name="%s"' % name, tag.group(0),
                          "字段 %s 的 name 必须保持 %s" % (field_id, name))

    def test_speaker_auto_name_switch_is_loaded_and_saved(self):
        self.assertIn("setSpeakerAutoName", self._draft_selectors())
        self.assertRegex(
            self.src,
            r'\$\("#setSpeakerAutoName"\)\.checked\s*=\s*!!s\.speaker_auto_name_enabled')
        self.assertRegex(
            self.src,
            r'speaker_auto_name_enabled\s*:\s*\$\("#setSpeakerAutoName"\)\.checked')
        self.assertIn("默认关闭", self.html)

    def test_settings_draft_fields_still_resolve_inside_the_panel(self):
        selectors = self._draft_selectors()
        self.assertTrue(selectors, "SETTINGS_DRAFT_FIELDS 不应为空")
        for field_id in selectors:
            self.assertIn('id="%s"' % field_id, self.panel,
                          "SETTINGS_DRAFT_FIELDS 引用的字段已移出设置面板：%s" % field_id)
            self.assertEqual(self.html.count('id="%s"' % field_id), 1,
                             "SETTINGS_DRAFT_FIELDS 字段重复：%s" % field_id)

    def test_immediate_actions_are_buttons_not_draft_fields(self):
        selectors = self._draft_selectors()
        for action in self.IMMEDIATE_ACTIONS:
            tag = re.search(r'<button[^>]*id="%s"[^>]*>' % action, self.html)
            self.assertIsNotNone(tag, "缺少即时操作按钮：%s" % action)
            self.assertIn('type="button"', tag.group(0),
                          "%s 必须显式声明 type=button，不能提交表单" % action)
            self.assertNotIn(action, selectors,
                             "即时操作 %s 不得混入设置草稿字段" % action)
        self.assertIn('id="setSave"', self.html, "保存按钮必须保留在设置面板")

    def test_model_page_uses_four_native_details_cards(self):
        models = self._section("models")
        tags = list(re.finditer(r"<details\b[^>]*>|</details>", models))
        depth = 0
        top_level = []
        for match in tags:
            if match.group(0).startswith("</"):
                depth -= 1
                continue
            if depth == 0:
                top_level.append(match.group(0))
            depth += 1
        self.assertEqual(len(top_level), len(self.MODELS_CARDS),
                         "模型页顶层应为四个 details 卡片")
        card_ids = [re.search(r'id="([^"]+)"', tag).group(1) for tag in top_level]
        self.assertEqual(card_ids, self.MODELS_CARDS)
        starts = [models.index(tag) for tag in top_level]
        ends = starts[1:] + [len(models)]
        blocks = {card_id: models[start:end]
                  for card_id, start, end in zip(card_ids, starts, ends)}
        for index, (tag, card_id) in enumerate(zip(top_level, card_ids)):
            self.assertIn("settings-detail", tag, "四个卡片应共用 settings-detail 样式")
            self.assertNotIn("hidden", tag, "%s 不得用 hidden 折叠" % card_id)
            self.assertNotIn(" open", tag, "模型页四张卡片（含 AI 总结模型）应默认折叠")
            body_start = starts[index] + len(tag)
            self.assertIsNotNone(re.match(r"\s*<summary\b", models[body_start:]),
                                 "%s 的 summary 必须是第一个子元素" % card_id)
            summary = re.search(r"<summary\b[^>]*>(.*?)</summary>",
                                models[body_start:], re.S)
            self.assertIsNotNone(summary)
            inner = summary.group(1)
            for forbidden in ("<button", "<input", "<select", "<textarea",
                              "<a ", 'role="button"', "tabindex="):
                self.assertNotIn(forbidden, inner,
                                 "%s 的 summary 内不得内嵌交互控件" % card_id)
            self.assertIn('class="sub"', inner,
                          "%s 的 summary 摘要应使用 .sub 呈现为次要信息" % card_id)
            text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", inner)).strip()
            self.assertGreater(len(text), 6,
                               "%s 的 summary 需要简短的用途/状态摘要" % card_id)

        expected = {
            "settingsDetailSummary": [
                'id="setProvider"', 'id="setModel"', 'id="setBase"',
                'id="setModelFetch"', 'id="setKey"', 'id="setKeyClear"',
                'id="setTest"',
            ],
            "settingsDetailAsr": [
                'id="setAsrBackend"', 'id="asrCloudBox"', 'id="setAsrLanguage"',
                'id="setAsrKey"', 'id="setAsrKeyClear"', 'id="setAsrTest"',
                'id="termsEditor"', 'id="termsText"', 'id="termsSave"',
            ],
            "settingsDetailVisual": [
                'id="setOcrDedup"', 'id="setOcrScene"', 'id="visionBox"',
                'id="setVisionBase"', 'id="setVisionModel"', 'id="setVisionKey"',
                'id="setVisionKeyClear"', 'id="setVisionTest"', "画面转写模型",
            ],
            "settingsDetailWeb": [
                'id="setWeb"', 'id="searchBox"', 'id="setSearchProvider"',
                'id="setSearchKey"', 'id="setSearchKeyClear"', 'id="setSearchTest"',
                "联网搜索模型",
            ],
        }
        for card_id, needles in expected.items():
            for needle in needles:
                self.assertIn(needle, blocks[card_id],
                              "%s 缺少：%s" % (card_id, needle))

    def test_model_page_only_hides_conditional_boxes(self):
        models = re.sub(r"^<section[^>]*>", "", self._section("models"))
        hidden_ids = set(re.findall(r'id="([^"]+)"[^>]*\shidden\b', models))
        self.assertEqual(hidden_ids,
                         {"asrCloudBox", "asrLanguageField", "setAsrLanguage",
                          "searchBox"},
                         "除云端引擎/检索的既有条件容器外，模型页不得隐藏可填控件")

    def test_system_page_keeps_environment_models_and_storage(self):
        system = self._section("system")
        order = ['id="envStatus"', 'id="diaBox"', 'id="setupWizardReopen"']
        positions = [system.index(token) for token in order]
        self.assertEqual(positions, sorted(positions),
                         "本机环境顺序：环境体检 → 本地模型/说话人模型 → 设置向导")
        for text in ("本机能力体检", "说话人"):
            self.assertIn(text, system)
        storage = self._section("storage")
        self.assertIn('id="storageStats"', storage)
        self.assertIn('id="appUpdateCheck"', storage)
        platforms = self._section("platforms")
        self.assertIn('id="accountCard"', platforms)

    def test_model_tests_disclose_real_request_cost(self):
        """“测试连接”会真实调用服务商，文案不得再宣称不产生费用。"""
        models = self._section("models")
        self.assertIn("会发起一次真实 API 请求，可能产生少量费用", models)
        self.assertNotIn("不产生费用", models)
        self.assertNotIn("也不会产生费用", models)

    def test_account_page_keeps_voluntary_payment_and_pairing(self):
        """授权功能已移除：账户页改为自愿赞助 + 插件配对，并内嵌两张收款码。"""
        account = self._section("account")
        for text in ("自愿支持", "插件配对", "我已完成赞助", "微信支付", "支付宝",
                     "¥19.9", "¥29.9", "¥49.9"):
            self.assertIn(text, account)
        for image in ('src="/pay-wechat.png"', 'src="/pay-alipay.png"'):
            self.assertIn(image, account)
        for removed in ("licenseKey", "licenseActivate", "licenseDeactivate", "授权码"):
            self.assertNotIn(removed, account, "授权相关控件应已移除：%s" % removed)
        self.assertLess(account.index('id="sponsorConfirm"'),
                        account.index('id="setExtensionToken"'))
        self.assertNotIn("/api/system/license", self.html, "授权接口应已从前端移除")

    def test_account_page_tiers_are_maintenance_support_with_default_19_9(self):
        account = self._section("account")
        tiers = (
            ("19.9", "日常维护", "支持问题修复与兼容性维护"),
            ("29.9", "测试与文档", "支持测试、示例和文档改进"),
            ("49.9", "长期迭代", "支持长期维护与功能打磨，含作者联系方式"),
        )
        for amount, name, note in tiers:
            self.assertIn('data-amount="%s"' % amount, account)
            self.assertIn(name, account)
            self.assertIn(note, account)
        self.assertRegex(
            account,
            r'<button[^>]*class="tier on"[^>]*aria-checked="true"[^>]*'
            r'data-amount="19\.9"',
            "¥19.9 日常维护应为默认选中档")
        self.assertIn("推荐", account, "默认档应带推荐标记")
        self.assertIn("赞助是对维护工作的自愿支持，不解锁任何功能", account)
        for banned in ("所有档位权益相同", "不开发票", "不退款"):
            self.assertNotIn(banned, account)

    def test_account_page_limits_contact_to_top_tier_without_payment_gate(self):
        account = self._section("account")
        self.assertNotIn("公开支持渠道待发布", account)
        self.assertIn('id="sponsorContact"', account)
        self.assertIn("tel:13402897089", account)
        self.assertIn("13402897089", account)
        self.assertIn("2190344209", account)
        self.assertIn("wpa.qq.com/msgrd?v=3&uin=2190344209", account)
        self.assertIn("感谢你的深度支持。以下是作者联系方式，可用于问题反馈与交流", account)
        self.assertIn("已记录你的支持。该记录仅保存在本机，不上传服务器。", account)
        self.assertNotIn("mailto:", self.html, "赞助页不得提供邮件联系方式")
        self.assertNotIn('id="sponsorStep"', self.html)
        self.assertNotIn('id="sponsorSupport"', self.html)
        self.assertNotIn("付好后点这里", account)
        # 旧付款门槛的类名、锁态元素和死样式都必须彻底消失
        for dead in ("premium-gate", "premium-lock"):
            self.assertNotIn(dead, self.html)
            self.assertNotIn(dead, self.src)
            self.assertNotIn(dead, self.css)
        for dead_css in (".sponsor-head", ".sponsor-badge", ".sponsor-title",
                         ".sponsor-price", ".sponsor-copy", ".sponsor-intro",
                         ".sponsor-note", ".ct-copy"):
            self.assertNotIn(dead_css, self.css, "赞助页死样式应删除：%s" % dead_css)

    def test_system_page_offers_setup_wizard_reopen(self):
        system = self._section("system")
        self.assertIn('id="setupWizardReopen"', system)
        self.assertIn("重新打开向导", system)
        self.assertIn("/api/system/setup-wizard/reopen", self.src)
        self.assertIn("已请求打开设置向导，请留意桌面窗口", self.src)

    def test_storage_cleanup_copy_mentions_audio(self):
        storage = self._section("storage")
        self.assertIn(
            "清理已完成任务的原视频、音频与抽帧（保留字幕与总结）", storage)
        self.assertIn("remove_audio:true", self.src.replace(" ", ""))

    def test_dead_layout_styles_are_removed(self):
        for dead in (".set-actions", ".license-status", ".runtime-head",
                     ".qa-error", ".player-card", ".sec-sum", ".ico.lg"):
            self.assertNotIn(dead, self.css, "死样式应删除：%s" % dead)
        self.assertNotIn(".task-custom[hidden]", self.css,
                         "全局 [hidden] 已覆盖，task-custom 专用规则是死样式")

    def test_setup_confirmation_posts_both_acknowledgements(self):
        self.assertIn('api("/api/system/setup-wizard")', self.src,
                      "web 确认页必须读取并提交向导状态")
        compact = re.sub(r"\s+", "", self.src)
        self.assertIn('privacy_accepted:true', compact)
        self.assertIn('copyright_accepted:true', compact)
        self.assertIn('api("/api/system/setup-wizard/reopen"', self.src)

    def test_setup_confirmation_reuses_wizard_text_and_blocks(self):
        path = os.path.join(ROOT, "packaging", "setup_wizard.py")
        spec = importlib.util.spec_from_file_location(
            "aivideo_setup_wizard_contract", path)
        wizard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(wizard)
        compact = lambda value: re.sub(r"\s+", "", value)
        dialog = re.search(
            r'<dialog[^>]*id="setupConfirmDialog".*?</dialog>', self.html, re.S)
        self.assertIsNotNone(dialog, "缺少 web 隐私与版权确认框")
        block = dialog.group(0)
        for paragraph in wizard.COMPLIANCE_TEXT.split("\n\n"):
            self.assertIn(compact(paragraph), compact(block),
                          "确认框必须复用设置向导的合规说明")
        self.assertIn(wizard.PRIVACY_ACK, block)
        self.assertIn(wizard.COPYRIGHT_ACK, block)
        self.assertIn('id="setupConfirmPrivacy"', block)
        self.assertIn('id="setupConfirmCopyright"', block)
        self.assertIn('id="setupConfirmSubmit"', block)
        system = self._section("system")
        self.assertIn('id="setupWizardStatus"', system,
                      "设置页必须可见确认状态")
        self.assertNotIn('id="complianceDialog"', self.html,
                         "旧 compliance 弹窗不得回归")
        self.assertIn("showModal", self.src)

    def test_global_app_events_stream_and_fixed_shutdown_terminal(self):
        self.assertIn('"/api/app/events"', self.src)
        self.assertIn('"app_shutdown"', self.src)
        self.assertIn("视频信息提取台已退出", self.src)
        self.assertIn("服务已停止，可手动关闭此标签页。", self.src)
        self.assertIn('addEventListener("pageshow"', self.src)
        self.assertNotIn('id="complianceDialog"', self.html,
                         "旧的 compliance 弹窗不得与新的确认框并存")
        self.assertNotIn("complianceDialog", self.src)
        self.assertIn('id="setupConfirmDialog"', self.html)

    def test_setting_pages_do_not_duplicate_ids(self):
        ids = re.findall(r'\bid="([^"]+)"', self.panel)
        duplicates = sorted({item for item in ids if ids.count(item) > 1})
        self.assertEqual(duplicates, [], "设置页出现重复 ID：%s" % duplicates)

    def test_narrow_screen_rules_still_apply(self):
        self.assertRegex(self.css,
                         r"\.settings-nav\{[^}]*grid-template-columns:repeat\(3,",
                         "六分类设置页应采用 3×2 顶部紧凑胶囊导航")
        self.assertRegex(self.css,
                         r"@media \(max-width:420px\)\{[^}]*\.settings-nav\{"
                         r"grid-template-columns:repeat\(2,",
                         "超窄屏下导航应改为 2 列")
        self.assertRegex(self.css, r"\.settings-tab\{[^}]*white-space:normal",
                         "窄屏下 tab 标签必须可换行")
        self.assertRegex(self.css, r"\.settings\{[^}]*max-width:calc\(100vw - 32px\)",
                         "窄屏下设置面板必须贴合视口")
        self.assertNotRegex(self.panel, r'\sstyle="',
                            "设置页不得用内联样式破坏窄屏布局")


class DouyinOfficialImportContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()

    def test_status_endpoint_and_three_states_are_consumed(self):
        block = _function_block(
            self.src, "async function loadDouyinStatus(force=false){")
        self.assertIn("/api/douyin/official/status", block)
        self.assertIn("installed", block)
        self.assertIn("logged_in", block)
        self.assertIn("auth login", block)
        self.assertIn("douyin-open-cli", block)
        ready = _function_block(self.src, "function douyinReadyText(){")
        self.assertIn("cli_version", ready)

    def test_works_endpoint_passes_source_and_count(self):
        block = _function_block(
            self.src, "async function douyinFetchWorks(source,cursor=null){")
        self.assertIn('platform:"douyin"', block)
        self.assertIn('action:"works"', block)
        self.assertIn("source:wanted", block)
        self.assertIn("count:DOUYIN_PAGE_SIZE", block)
        self.assertIn("const DOUYIN_PAGE_SIZE=30;", self.src)
        self.assertIn("own", self.src)
        self.assertIn("favorites", self.src)
        # 旧后端兜底仍走同步发现端点，且共享同一套 source/count 参数
        fallback = _function_block(
            self.src, "async function douyinFetchWorksSync(source,cursor=null){")
        self.assertIn("/api/douyin/official/works?source=", fallback)
        self.assertIn("count=${DOUYIN_PAGE_SIZE}", fallback)
        failure = _function_block(self.src, "function douyinFailureText(kind,e){")
        self.assertIn("auth login", failure)
        self.assertIn("未命名作品", self.src)

    def test_tabs_prefetch_in_parallel_and_reuse_cache(self):
        prefetch = _function_block(
            self.src, "async function douyinPrefetchBoth(){")
        self.assertIn("Promise.allSettled", prefetch,
                      "双 tab 必须并发发起而不是串行 await")
        self.assertIn("douyinFetchWorks", prefetch)
        self.assertIn("douyinCache", self.src)
        self.assertIn('["own","favorites"]', prefetch)
        render = _function_block(
            self.src, "function douyinRenderCached(source){")
        self.assertIn("douyinAppendRows", render)
        self.assertIn("douyinNextMaxTime", render)

    def test_item_row_renders_title_time_and_import_button(self):
        block = _function_block(self.src, "function douyinItemRow(item,index){")
        self.assertIn("douyin-item-title", block)
        self.assertIn("douyin-item-time", block)
        self.assertIn("douyin-item-import", block)
        self.assertIn("导入", block)
        self.assertIn("esc(", block)

    def test_import_reuses_existing_single_video_flow(self):
        block = _function_block(self.src, "function importDouyinItem(item){")
        self.assertIn('$("#url").value', block)
        self.assertIn('$("#go").click()', block)
        self.assertNotIn("fetch(", block, "导入不得绕过现有单条添加流程")
        self.assertNotIn("/api/videos", block, "创建请求只能由现有 #go 流程发出")

    def test_login_begin_posts_and_maps_the_qr_payload(self):
        platforms = _arrow_block(self.src, "const ACCOUNT_PLATFORMS={")
        for token in ("/api/douyin/official/login/begin",
                      "/api/bili/login/begin",
                      "/api/douyin/official/login/complete",
                      "/api/bili/login/complete",
                      "/api/douyin/official/logout",
                      "/api/bili/logout"):
            self.assertIn(token, platforms, "平台映射缺少 %s" % token)
        block = _function_block(
            self.src, "async function accountLoginBegin(platform,opts={}){")
        self.assertIn("api(p.begin,{method:\"POST\"}", block)
        self.assertIn("qr_data_url", block, "必须消费后端 data URL 二维码")
        self.assertIn("data:image/", block, "只接受 data URL 图片")
        self.assertIn("expires_at", block)
        self.assertIn("retry_after_seconds", block)
        self.assertIn("accountLoginOpen(platform)", block)
        self.assertIn("logged_in", block, "已登录时必须直接进入完成态")

    def test_login_complete_polls_serially_with_retry_floor(self):
        poll = _function_block(self.src, "async function accountLoginPoll(seq){")
        self.assertIn("api(p.complete", poll)
        self.assertIn("seq!==st.seq", poll, "迟到的登录查询不得覆盖新会话")
        self.assertIn("retry_after_seconds", poll, "pending 必须透传重试间隔")
        self.assertIn("accountLoginSchedule", poll)
        schedule = _function_block(
            self.src, "function accountLoginSchedule(seq,ms){")
        self.assertIn("setTimeout", schedule, "轮询必须串行：上一次结束后再排下一次")
        self.assertIn("Math.max(2000", schedule, "轮询间隔下限 2 秒")
        self.assertIn("clearTimeout", schedule)
        self.assertNotIn("setInterval", poll, "登录查询不得并发轮询")

    def test_works_consumes_next_max_time_and_appends_pages(self):
        block = _function_block(
            self.src, "async function douyinFetchWorks(source,cursor=null){")
        self.assertIn("max_time:cursor", block,
                      "加载更多必须把 next_max_time 作为作业游标")
        self.assertIn("count:DOUYIN_PAGE_SIZE", block)
        state = _function_block(self.src, "function douyinCacheState(payload,error){")
        self.assertIn("douyinCursor", state, "分页游标必须取自响应 next_max_time")
        self.assertIn("has_more", state)
        more = _function_block(self.src, "async function douyinLoadMore(){")
        self.assertIn("nextMaxTime", more)
        self.assertIn("douyinWorksSeq", more, "加载更多不得覆盖新一次列表加载")
        self.assertIn("douyinFetchWorks", more)

    def test_account_display_prefers_display_account_and_keeps_title(self):
        display = _function_block(
            self.src, "function douyinDisplayAccount(status){")
        self.assertIn("display_account", display)
        short = _function_block(
            self.src, "function shortAccountId(value){")
        self.assertIn("slice(0,8)", short)
        self.assertIn("slice(-4)", short)
        self.assertIn("title=", self.src)
        row = _function_block(self.src, "function renderAccountRow(platform){")
        self.assertIn("display_account", row)
        self.assertIn("shortAccountId", row)
        card = _function_block(self.src, "function douyinShowAccount(show,status){")
        self.assertIn("title", card)

    def test_batch_import_reuses_single_add_flow_and_reports_progress(self):
        block = _function_block(self.src, "async function douyinImportSelected(){")
        self.assertIn("submitVideoUrl", block, "批量导入必须复用单条添加流程")
        self.assertIn("正在导入", block)
        self.assertIn("douyinImportSeq", block)
        self.assertNotIn("/api/videos", block, "创建请求只能由单条添加流程发出")
        add = _function_block(self.src, "async function submitVideoUrl(raw){")
        self.assertIn('api("/api/videos"', add)
        self.assertIn("goSubmitting", add, "单条提交的在途去重必须保留")
        self.assertIn("e.status===409", add, "409 门禁必须沿用现有处理")
        self.assertIn('$("#go").onclick=()=>submitVideoUrl()', self.src)

    def test_login_polling_is_cleared_on_cancel_task_switch_and_shutdown(self):
        clear = _function_block(self.src, "function accountLoginClearTimers(){")
        self.assertIn("clearTimeout", clear)
        self.assertIn("clearInterval", clear)
        cancel = _function_block(self.src, "function accountLoginStop(){")
        self.assertIn("accountLoginClearTimers()", cancel)
        self.assertIn("dialog.close()", cancel)
        all_off = _function_block(self.src, "function accountCancelAll(){")
        self.assertIn("accountConfirmCancel()", all_off,
                      "清理必须关闭待确认的切换/退出框")
        self.assertIn("accountLoginStop()", all_off)
        select = _function_block(self.src, "async function select(id, opts={}){")
        self.assertIn("accountCancelAll()", select, "切换任务必须清理扫码轮询")
        stop = _function_block(self.src, "function stopAllAppActivity(){")
        self.assertIn("accountCancelAll()", stop, "终态页必须清理扫码轮询")
        self.assertIn("douyinImportSeq", stop, "终态页必须中断批量导入")
        self.assertIn('$("#accountLoginCancel").onclick', self.src)
        self.assertIn('addEventListener("close"', self.src)

    def test_switch_and_logout_are_confirmed_before_clearing_session(self):
        block = _function_block(self.src, "async function accountSwitch(platform){")
        self.assertIn("accountConfirmOpen", block)
        self.assertIn("退出将清除本机该平台登录态", block)
        self.assertIn("accountLogoutRequest", block)
        self.assertIn("accountLoginBegin", block)
        self.assertLess(block.index("accountLogoutRequest"),
                        block.index("accountLoginBegin"),
                        "切换账号必须先退出再获取新二维码")
        logout = _function_block(self.src, "async function accountLogout(platform){")
        self.assertIn("accountConfirmOpen", logout)
        self.assertIn("accountLogoutRequest", logout)

    def test_cli_updates_are_fetched_at_startup_and_rendered(self):
        block = _function_block(self.src, "async function loadCliUpdates(force=false){")
        self.assertIn("/api/system/cli-updates", block)
        self.assertIn("cliUpdatesLoaded", block)
        self.assertIn("update_available", self.src)
        self.assertIn("新版 ", self.src)
        self.assertIn("CLI 大版本不兼容", self.src)
        startup = self.src[self.src.index("loadList(); loadSettings();"):]
        self.assertIn("loadCliUpdates();", startup,
                      "启动时必须拉一次版本检查")
        self.assertIn("loadBiliStatus();", startup)

    def test_download_browser_session_has_its_own_status_and_login_flow(self):
        block = _function_block(
            self.src, "async function loadDouyinBrowserStatus(force=false){")
        self.assertIn("/api/douyin/browser/status", block)
        self.assertIn("douyinBrowserStatus", block)
        self.assertIn("logged_in", block)
        label = _function_block(
            self.src, "function douyinBrowserStateText(status){")
        self.assertIn("下载浏览器：已登录", label)
        self.assertIn("下载浏览器：未登录", label)
        self.assertIn("下载浏览器：检测中", label)
        render = _function_block(
            self.src, "function renderDouyinBrowserStatus(){")
        self.assertIn('"#douyinBrowserState"', render)
        self.assertIn('"#accountBrowserState-douyin"', render)
        self.assertIn('"#douyinBrowserLogin"', render)
        self.assertIn('"#accountBrowserLogin-douyin"', render)
        login = _function_block(
            self.src, "async function douyinBrowserLogin(){")
        self.assertIn("/api/douyin/browser/login", login)
        self.assertIn('method:"POST"', login)
        self.assertIn("已在浏览器打开抖音", login)
        self.assertIn("登录态保存在本机，无需重复登录", login)
        self.assertIn("douyinBrowserLogin", self.src)
        self.assertIn("accountBrowserRefresh-douyin", self.src)
        self.assertIn("loadDouyinBrowserStatus(true)", self.src)
        startup = self.src[self.src.index("loadList(); loadSettings();"):]
        self.assertIn("loadDouyinBrowserStatus();", startup,
                      "启动时必须读取下载浏览器登录态")
        # 两套会话必须在代码层保持独立：浏览器登录不得调用官方 CLI 的 logout/begin。
        self.assertNotIn("douyin/official/logout", login)
        self.assertNotIn("douyin/official/login/begin", login)


class AppTokenContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()

    def test_api_uses_shared_app_token_header(self):
        self.assertIn("withAppToken", self.src)
        block = _arrow_block(self.src, "const api = async (p,o) => {")
        self.assertIn("withAppToken", block)
        self.assertIn("APP_TOKEN_HINT", block)
        self.assertIn("访问令牌", self.src)

    def test_sse_and_upload_carry_app_token(self):
        stream = _function_block(self.src, "function openStream(id, since, after){")
        self.assertIn("appTokenUrl", stream)
        upload = _function_block(self.src, "async function uploadLocalFile(file){")
        self.assertIn("withAppToken", upload)
        summary = _function_block(self.src, "async function summarizeViaStream(id,seq){")
        self.assertIn("withAppToken", summary)
        qa = _function_block(self.src, "async function submitQa(){")
        self.assertIn("withAppToken", qa)

    def test_page_config_supplies_token_and_missing_token_is_explained(self):
        self.assertIn("window.__AIVIDEO_CONFIG__", self.src)
        self.assertIn("appTokenRequired", self.src)
        self.assertIn("X-App-Token", self.src)


class TranslateFeedbackContractTest(unittest.TestCase):
    """播放器「译文」开关的反馈契约：启动提示 / 进度 / 成功失败 / 轮询清理。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()
        with open(os.path.join(ROOT, "web", "app.css"), encoding="utf-8") as css:
            cls.css = css.read()

    def _region(self, start, end):
        begin = self.src.index(start)
        finish = self.src.index(end, begin)
        return self.src[begin:finish]

    def test_translation_runs_in_background_and_polls_every_two_seconds(self):
        self.assertRegex(self.src, r"const\s+TRANSLATE_POLL_MS\s*=\s*2000;")
        starter = self._region("const startTranslationPoll=",
                               "async function ensureTranslation(){")
        self.assertIn("setInterval(", starter)
        self.assertIn("TRANSLATE_POLL_MS", starter)
        stopper = self._block("function stopTranslationPoll(){")
        self.assertIn("clearInterval(", stopper)
        self.assertIn("pollTimer=null", stopper)

    def test_ensure_translation_submits_once_and_follows_the_job(self):
        block = self._region("const startTranslation=async(vid,force)=>{",
                             "const applyTranslate=")
        self.assertIn("/translate?target=", block)
        self.assertIn('method:"POST"', block)
        self.assertIn("startTranslationPoll", block)
        self.assertIn("if(translateState.loading)return;", block,
                      "重复点击不得重复提交翻译")

    def test_ensure_translation_explains_every_not_needed_branch(self):
        block = self._region("async function ensureTranslation(){",
                             "const applyTranslate=")
        notice = self._region("const translationNotNeededNotice=(cached)=>{",
                              "async function ensureTranslation(){")
        self.assertIn("translationNotNeededNotice(cached)", block,
                      "needed=false 不得静默返回")
        self.assertIn("无需翻译", notice, "已是目标语言必须明确提示")
        self.assertIn("该任务还没有字幕", notice, "无字幕必须说明原因")
        self.assertIn("未能识别字幕语种", notice, "语种识别为空必须说明原因")
        self.assertIn("已加载本机缓存译文", block, "命中缓存必须给出反馈")
        self.assertIn("正在翻译字幕…", self.src, "启动翻译必须有一条开始提示")

    def test_completion_and_failure_are_reported_with_counts_and_reason(self):
        poll = self._region("const pollTranslation=async vid=>{",
                            "async function ensureTranslation(){")
        self.assertIn("字幕翻译完成（", poll)
        self.assertIn("字幕翻译失败：", poll)
        self.assertIn("syncTranslateBusy()", poll, "终态必须恢复按钮状态")
        self.assertIn("stopTranslationPoll()", poll, "终态必须停止轮询")
        self.assertIn("translateState.items", poll)

    def test_translate_button_exposes_loading_state(self):
        busy = self._region("function translateProgressTip(){",
                            "function resetTranslationCache(){")
        self.assertIn('classList.toggle("loading"', busy)
        self.assertIn('setAttribute("aria-busy","true")', busy)
        self.assertIn('removeAttribute("aria-busy")', busy)
        self.assertIn("翻译中", busy)
        self.assertIn("data-tip", busy)
        css = re.sub(r"\s+", "", self.css)
        self.assertIn(".pc-btn.loading::after", css,
                      "加载态必须由 CSS 提供旋转指示器")
        self.assertRegex(css, r"\.pc-btn\.loading::after\{[^}]*var\(--accent\)")
        self.assertIn("@keyframesspin", css)
        self.assertIn("width:12px", css, "spinner 必须是 12px 内嵌圆环")
        self.assertIn("height:12px", css)
        self.assertNotIn("inset:-3px", css,
                         "spinner 不得使用负 inset 溢出按钮盒")
        self.assertNotIn("pcPulse", self.css,
                         "外圈光晕呼吸动画必须删除")
        self.assertNotIn("@keyframespcPulse", css)
        loading = re.search(r"\.pc-btn\.loading\{([^}]*)\}", css)
        self.assertIsNotNone(loading)
        self.assertIn("padding", loading.group(1),
                      "加载态必须预留内边距，避免文字与 spinner 重叠")

    def test_translation_poll_is_cleaned_up_with_the_view(self):
        reset = self._block("function resetTranslationCache(){")
        self.assertIn("stopTranslationPoll()", reset,
                      "切换任务/新轮次必须停止翻译轮询")
        shutdown = _function_block(self.src, "function stopAllAppActivity(){")
        self.assertIn("stopTranslationPoll()", shutdown,
                      "app 退出终态必须停止翻译轮询")
        apply = self._region("const applyTranslate=async on=>{",
                             "const applySubs=on=>{")
        self.assertRegex(apply, r"(?:stop|suspend)TranslationPoll\(\)",
                         "关闭译文开关必须停止轮询")

    def _block(self, header):
        start = self.src.index(header)
        end = self.src.index("\n}\n", start) + 3
        return self.src[start:end]


class CliManagedInstallContractTest(unittest.TestCase):
    """平台账号卡一键安装（受控副本）的前端静态契约。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()
        with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as f:
            cls.html = f.read()
        with open(os.path.join(ROOT, "web", "app.css"), encoding="utf-8") as f:
            cls.css = f.read()

    def test_install_endpoints_and_progress_are_consumed(self):
        self.assertIn("/api/douyin/official/install", self.src)
        self.assertIn("/api/bili/install", self.src)
        self.assertIn("/api/douyin/official/install/progress", self.src)
        self.assertIn("/api/bili/install/progress", self.src)
        start = _function_block(
            self.src, "async function accountInstallStart(platform){")
        self.assertIn('method:"POST"', start)
        self.assertIn("409", start,
                      "409 表示已有安装进行中，应接管轮询而不是报错")
        poll = _function_block(
            self.src, "function accountInstallPoll(platform,seq){")
        self.assertIn("setTimeout", poll, "安装进度必须串行轮询")
        self.assertIn("st.seq", poll)

    def test_supported_and_managed_versions_drive_the_button(self):
        for token in ("supported_version", "managed_version",
                      "install_in_progress"):
            self.assertIn(token, self.src)
        render = _function_block(self.src, "function renderAccountRow(platform){")
        self.assertIn("cli_install", render)
        install_pos = render.index('["cli_install"')
        guide_pos = render.index('["install","安装指引"]')
        self.assertLess(install_pos, guide_pos,
                        "一键安装必须排在安装指引之前")
        self.assertIn("一键切换到支持版本", self.src)
        self.assertIn("安装本软件支持版本", self.src)

    def test_failure_state_exposes_retry_label_and_error(self):
        render = _function_block(self.src, "function renderAccountRow(platform){")
        self.assertIn("cli_install", render)
        self.assertIn("重试安装", self.src)
        self.assertIn("st.state===\"error\"", self.src)
        status = _function_block(
            self.src, "function renderAccountInstallStatus(platform,installed,updates){")
        self.assertIn("error", status)
        self.assertIn("downloaded", status)

    def test_card_markup_has_note_progress_and_retry_elements(self):
        for platform in ("douyin", "bili"):
            self.assertIn('id="accountInstallNote-%s"' % platform, self.html)
            self.assertIn('id="accountInstallProgress-%s"' % platform, self.html)
            self.assertIn('id="accountInstallText-%s"' % platform, self.html)
            self.assertIn('id="accountInstallBar-%s"' % platform, self.html)
        self.assertRegex(self.css, r"\.account-install-note\{")
        self.assertRegex(self.css, r"\.account-install-progress\{")
        self.assertRegex(self.css, r"\.account-install-progress \.dl-bar\{")


class CliJobAndDiscoveryContractTest(unittest.TestCase):
    """CLI 发现作业、设置一键安装与导出菜单 hover-intent 的静态契约。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()
        with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as f:
            cls.html = f.read()
        with open(os.path.join(ROOT, "web", "app.css"), encoding="utf-8") as f:
            cls.css = f.read()

    def test_jobs_endpoint_posts_shared_contract_then_polls_every_second(self):
        block = _function_block(self.src, "async function cliJobRun(options){")
        self.assertIn('api("/api/cli-jobs"', block)
        self.assertIn("method:\"POST\"", block)
        for key in ("platform:task.platform", "action:task.action", "source:task.source"):
            self.assertIn(key, block)
        self.assertIn("/api/cli-jobs/${encodeURIComponent(task.jobId)}", block)
        self.assertIn("const CLI_JOB_POLL_MS=1000", self.src)
        self.assertIn("CLI_JOB_POLL_MS", block)
        self.assertIn('||"running"', block)
        self.assertIn("status===\"error\"", block)
        self.assertIn("initialState===\"done\"", block,
                      "POST 直接返回 done 快照（后端缓存命中）必须立即渲染")
        self.assertIn("queued", self.src, "作业阶段必须映射成可读中文")
        self.assertIn("CLI_JOB_STAGE_LABELS", self.src)

    def test_running_text_reports_elapsed_seconds_and_terminal_stops_polling(self):
        loading = _function_block(self.src, "function douyinLoadingText(source,task,state){")
        self.assertIn("正在读取", loading)
        self.assertIn("已用", loading)
        self.assertIn("cliJobElapsedSeconds(task,state)", loading)
        self.assertIn("state.stage", loading, "running 阶段必须进入进度文案")
        self.assertIn("秒", loading)
        self.assertIn("settle({ok:true,result:cliJobResult(state),raw:state})", self.src)
        self.assertIn("cliJobTasks.delete(task.id)", self.src)

    def test_cache_ttl_matches_backend_platform_windows(self):
        self.assertIn("const DOUYIN_CACHE_TTL_MS=120000", self.src)
        self.assertIn("const BILI_CACHE_TTL_MS=60000", self.src)
        source = _function_block(self.src, "function douyinSelectSource(source){")
        self.assertIn("douyinCacheFresh(cached)", source)
        bili = _function_block(self.src, "function biliSelectSource(source){")
        self.assertIn("biliCacheFresh(cached)", bili)
        self.assertIn("dataset.fromCache", self.src,
                      "from_cache 必须进入渲染状态，而不是丢弃字段")
        self.assertIn("from_cache", self.src)

    def test_both_discovery_lists_send_platform_and_source_to_jobs(self):
        dy = _function_block(self.src, "async function douyinFetchWorks(source,cursor=null){")
        self.assertIn('platform:"douyin"', dy)
        self.assertIn('action:"works"', dy)
        self.assertIn("count:DOUYIN_PAGE_SIZE", dy)
        self.assertIn("max_time:cursor", dy)
        bili = _function_block(
            self.src, "async function biliFetchOwnPage(page){")
        self.assertIn('platform:"bili"', bili)
        self.assertIn('action:"own"', bili)
        self.assertIn("source:\"own\"", bili)
        self.assertIn("page:pageNo", bili)
        self.assertIn("page_size:BILI_OWN_PAGE_SIZE", bili)
        self.assertNotIn("max_time", bili,
                         "作业层的 B站契约不提供抖音式翻页游标")
        self.assertIn('const BILI_SOURCES=["own","fav"]', self.src,
                      "B站面板与抖音统一为 own/fav 两个来源")
        self.assertIn('const BILI_SOURCE_LABELS={own:"作品",fav:"收藏"}',
                      self.src)
        self.assertNotIn('const BILI_SOURCES=["history","fav"]', self.src,
                         "观看历史不再作为 UI 来源")

    def test_bili_own_tab_uses_page_jobs_and_load_more(self):
        self.assertIn('id="biliOwn"', self.html)
        self.assertIn("我的作品", self.html)
        self.assertNotIn("观看历史", _function_block(
            self.src, "function biliIdleText(){"))
        fetch = _function_block(
            self.src, "async function biliFetchOwnPage(page){")
        self.assertIn('action:"own"', fetch)
        self.assertIn("page:pageNo", fetch)
        self.assertIn("page_size:BILI_OWN_PAGE_SIZE", fetch)
        load = _function_block(
            self.src, "async function biliLoadOwnPage(page,opts={}){")
        self.assertIn("biliOwnNextPage", load)
        self.assertIn("next_page", load)
        more = _function_block(self.src, "function biliLoadMore(){")
        self.assertIn("biliLoadOwnPage", more)
        self.assertIn("biliLoadFavPage", more)
        invalidate = _function_block(self.src, "function biliInvalidateCache(){")
        self.assertIn("biliOwnNextPage=null", invalidate)

    def test_discovery_jobs_are_cancelled_on_task_switch_and_terminal_page(self):
        select = _function_block(self.src, "async function select(id, opts={}){")
        self.assertIn("cliJobCancelAll()", select)
        stop = _function_block(self.src, "function stopAllAppActivity(){")
        self.assertIn("cliJobCancelAll()", stop)
        invalidate = _function_block(self.src, "function douyinInvalidateCache(){")
        self.assertIn('cliJobCancelPlatform("douyin")', invalidate)
        bili_invalidate = _function_block(self.src, "function biliInvalidateCache(){")
        self.assertIn('cliJobCancelPlatform("bili")', bili_invalidate)

    def test_account_action_click_cannot_close_settings_after_innerhtml_rebuild(self):
        self.assertIn("!document.body.contains(e.target)", self.src,
                      "外侧点击判定必须忽略已脱离 DOM 的账号动作 target")
        self.assertIn('e.target.closest("[data-account-action]")', self.src)
        self.assertIn("if(ev&&typeof ev.stopPropagation===\"function\")ev.stopPropagation();",
                      self.src)
        row = _function_block(self.src, "function renderAccountRow(platform){")
        self.assertIn("activeAction", row)
        self.assertIn("focus({preventScroll:true})", row)

    def test_export_menu_has_200ms_hover_intent_and_keeps_other_close_paths(self):
        self.assertIn("const EXPORT_MENU_HOVER_DELAY=200", self.src)
        self.assertIn("function scheduleExportHoverClose(){", self.src)
        self.assertIn("function cancelExportHoverClose(){", self.src)
        self.assertRegex(self.src, r'#exportMenu"\)\.addEventListener\("mouseenter"')
        self.assertRegex(self.src, r'#exportMenu"\)\.addEventListener\("mouseleave"')
        self.assertRegex(self.src, r'#exportBtn"\)\.addEventListener\("mouseleave"')
        self.assertIn("closeExportMenu(true)", self.src)
        # 外侧点击、Esc 与 Tab 路径保留
        self.assertIn("document.addEventListener(\"click\",e=>{", self.src)
        self.assertIn('if(e.key==="Escape"){ e.preventDefault(); e.stopPropagation(); closeExportMenu(true); return; }',
                      self.src)
        self.assertIn('if(e.key==="Tab")closeExportMenu(true);', self.src)

    def test_bili_discovery_card_shares_the_douyin_layout_and_styles(self):
        for element_id in ("biliCard", "biliStatus", "biliActions",
                           "biliOwn", "biliFav", "biliBody", "biliList",
                           "biliEnd", "biliSelectAll",
                           "biliImportSelected", "biliProgress"):
            self.assertIn('id="%s"' % element_id, self.html,
                          "B站发现列表缺少 #%s" % element_id)
        self.assertNotIn('id="biliLater"', self.html,
                         "B站“稍后再看”tab 必须从面板删除")
        self.assertNotIn('id="biliLater"', self.src)
        self.assertNotIn('id="biliHistory"', self.html,
                         "B站“观看历史”tab 必须从面板删除")
        self.assertNotIn('id="biliHistory"', self.src)
        self.assertNotIn('biliSelectSource("later")', self.src)
        self.assertNotIn('biliSelectSource("history")', self.src)
        self.assertRegex(self.css, r"\.bili-import\{[^}]*position:relative")
        self.assertIn("function biliItemRow(", self.src)
        self.assertIn("douyin-item-select", _function_block(
            self.src, "function biliItemRow(item,index){"))

    def test_discovery_item_titles_render_as_original_links_with_images_badge(self):
        for header, label in (
                ("function douyinItemRow(item,index){", "抖音"),
                ("function biliItemRow(item,index){", "B站")):
            block = _function_block(self.src, header)
            self.assertIn('target="_blank"', block,
                          "%s条目标题必须在新窗口打开原内容" % label)
            self.assertIn('rel="noopener noreferrer"', block,
                          "%s原始链接必须带 noopener noreferrer" % label)
            self.assertIn("href=", block)
            self.assertIn("douyin-item-title", block)
            self.assertIn('item.kind==="images"', block,
                          "%s条目必须按 kind 识别图文" % label)
            self.assertIn("图文", block)
            self.assertIn("douyin-item-kind", block)
        self.assertIn("--badge-blue:", self.css, "图文徽标必须使用蓝色令牌")
        self.assertRegex(
            self.css,
            r"\.douyin-item-kind\{[^}]*color:var\(--badge-blue\)",
            "图文小徽标必须使用蓝色令牌着色")

    def test_download_quality_setting_loads_default_and_saves_enum(self):
        self.assertIn('id="setDownloadQuality"', self.html)
        self.assertIn('name="download_quality"', self.html)
        for value, label in (("480p", "480P"), ("720p", "720P"),
                             ("1080p", "1080P"), ("1080p60", "1080P60"),
                             ("4k", "4K")):
            self.assertRegex(
                self.html,
                r'<option value="%s"[^>]*>%s</option>' % (value, label),
                "缺失画质选项 %s" % label)
        self.assertIn('value="720p" selected', self.html, "默认画质必须是 720P")
        self.assertIn("当前视频不支持所选画质时自动逐级回退到可用画质", self.html)
        self.assertIn('const DOWNLOAD_QUALITY_VALUES=["480p","720p","1080p",'
                      '"1080p60","4k"]', self.src)
        load = _function_block(self.src, "async function loadSettings(){")
        self.assertIn('$("#setDownloadQuality").value=normalizeDownloadQuality(',
                      load)
        save = _arrow_block(self.src, '$("#setSave").onclick=async()=>{')
        self.assertIn("download_quality:normalizeDownloadQuality(", save,
                      "保存载荷必须携带归一化后的 download_quality")
        self.assertIn("SETTINGS_DRAFT_FIELDS", self.src)
        self.assertIn('"#setDownloadQuality"', self.src)

    def test_bili_favorites_tab_uses_folders_and_fav_jobs(self):
        for element_id in ("biliFav", "biliFolderBar", "biliFolderSelect",
                           "biliMore"):
            self.assertIn('id="%s"' % element_id, self.html,
                          "收藏夹 tab 缺少 #%s" % element_id)
        folders = _function_block(
            self.src, "async function biliLoadFavFolders(force=false){")
        self.assertIn('/api/bili/folders', folders)
        render = _function_block(self.src, "function biliRenderFolders(items){")
        self.assertIn("media_id", render)
        self.assertIn("count", render)
        fetch = _function_block(
            self.src, "async function biliFetchFavPage(folderId,page){")
        self.assertIn('platform:"bili"', fetch)
        self.assertIn('action:"fav"', fetch)
        self.assertIn("media_id:folderId", fetch)
        self.assertIn("page,", fetch)
        self.assertIn("page_size:BILI_FAV_PAGE_SIZE", fetch)
        self.assertIn("const BILI_FAV_PAGE_SIZE=20", self.src)
        page = _function_block(
            self.src, "async function biliLoadFavPage(folderId,page,opts={}){")
        self.assertIn("biliFavCache", page)
        apply = _function_block(
            self.src, "function biliApplyFavPage(folderId,page,state,reset){")
        self.assertIn("biliFavNextPage", apply)
        self.assertIn("next_page", apply)
        invalidate = _function_block(self.src, "function biliInvalidateCache(){")
        self.assertIn("biliFavCache.clear()", invalidate)
        self.assertIn("biliFavFolders=null", invalidate)
        self.assertIn('cliJobCancelPlatform("bili")', invalidate)
        self.assertIn("biliFav", self.src)
        self.assertIn("biliFolderSelect", self.src)
        self.assertIn("biliMore", self.src)


class EnvironmentAndShutdownCopyContractTest(unittest.TestCase):
    """环境行三档配色与统一关闭说明的前端静态契约。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()
        with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as f:
            cls.html = f.read()
        with open(os.path.join(ROOT, "web", "app.css"), encoding="utf-8") as f:
            cls.css = f.read()

    def test_environment_rows_have_three_semantic_classes(self):
        self.assertIn(".env-ok{color:var(--ok)}", self.css)
        self.assertIn(".env-warn{color:var(--warn-text)}", self.css)
        self.assertIn(".env-err{color:var(--err)}", self.css)
        self.assertRegex(self.css, r":root\{[^}]*--warn-text:#8a6500")
        self.assertRegex(self.css,
                         r'\[data-theme="dark"\]\{[^}]*--warn-text:#fbbf24')

        block = _function_block(self.src, "function renderEnvironment(env){")
        self.assertIn("音视频处理组件", block)
        for forbidden in ("GPL", "LGPL", "is_gpl", "license_hint"):
            self.assertNotIn(forbidden, block,
                             "UI 不得展示许可建议：%s" % forbidden)

    def test_both_stop_paths_share_the_same_short_copy(self):
        unified = ("从右下角托盘退出，或从开始菜单点击「视频信息提取台 停止服务」。"
                   "关闭浏览器窗口不会停止后台服务。")
        license_match = re.search(
            r'id="licenseStopPath"[^>]*>(.*?)</p>', self.html, re.S)
        extension_match = re.search(
            r'id="extensionStopPath"[^>]*>(.*?)</p>', self.html, re.S)
        self.assertIsNotNone(license_match)
        self.assertIsNotNone(extension_match)
        self.assertEqual(license_match.group(1).strip(), unified)
        self.assertEqual(extension_match.group(1).strip(),
                         "插件配对本机服务。" + unified)
        self.assertNotIn("AIVideoStudio.exe --stop", self.html)
        self.assertNotIn("官方停止路径", self.html)


class AsrDeviceContractTest(unittest.TestCase):
    """转写设备设置项与环境 GPU 行的前后端契约。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()
        with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as f:
            cls.html = f.read()
        with open(os.path.join(ROOT, "web", "app.css"), encoding="utf-8") as f:
            cls.css = f.read()

    def test_device_select_has_three_choices_and_default_auto(self):
        match = re.search(r'<select id="setAsrDevice"[^>]*>(.*?)</select>',
                          self.html, re.S)
        self.assertIsNotNone(match, "设置页缺少转写设备下拉框")
        values = re.findall(r'<option value="([^"]+)"', match.group(1))
        self.assertEqual(values, ["auto", "cpu", "cuda"])
        self.assertRegex(match.group(1), r'<option value="auto"[^>]*selected',
                         "默认选中自动")

    def test_device_is_in_draft_signature_and_save_payload(self):
        self.assertRegex(self.src,
                         r'SETTINGS_DRAFT_FIELDS=\[[^\]]*"#setAsrDevice"',
                         "转写设备必须参与未保存修改检测")
        block = _function_block(self.src, "function asrDraft(){")
        self.assertIn("asr_device", block,
                      "保存载荷必须携带 asr_device")
        self.assertRegex(block, r'#setAsrDevice')

    def test_device_setting_is_restored_from_server(self):
        block = _function_block(self.src, "async function loadSettings(")
        self.assertRegex(block, r'#setAsrDevice"\)\.value\s*=')

    def test_env_gpu_row_uses_three_state_status_from_probe(self):
        block = _function_block(self.src, "function renderEnvironment(env){")
        self.assertIn("gpu.status", block,
                      "GPU 行应按探测结果三档着色")
        self.assertIn("env-err", block)
        self.assertIn("effective_device", block)
        self.assertIn("使用 CPU", block,
                      "回退文案必须说明当前实际使用的设备")
        self.assertIn("不可用", block)
        # 旧后端只给 cuda_available 时仍要能展示
        self.assertIn("cuda_available", block)

    def test_probe_reason_is_surfaced(self):
        block = _function_block(self.src, "function renderEnvironment(env){")
        for token in ("fallback_reason", "requested_device"):
            self.assertIn(token, block)


class CenterTabsAndMediaFitContractTest(unittest.TestCase):
    """默认 tab、高亮同步与轮播裁切共用同一条实现路径。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()
        with open(os.path.join(ROOT, "web", "app.css"), encoding="utf-8") as file:
            cls.css = file.read()

    def test_select_switch_and_render_share_one_tab_highlight_sync(self):
        select = _function_block(self.src, "async function select(id, opts={}){")
        self.assertRegex(select, r"tab\s*=\s*\(?\s*taskContentKind\(\)")
        self.assertIn("hasAnimatedImageContent()", select)
        self.assertIn("syncTabSelection();", select)
        switch = _function_block(self.src, "function switchTab(el){")
        self.assertIn("syncTabSelection();", switch)
        self.assertNotIn('querySelectorAll(".tab").forEach', switch,
                         "高亮同步必须复用同一函数，不能在 switchTab 里复制一份")
        render = _function_block(self.src, "function render(){")
        self.assertIn("syncTabSelection();", render,
                      "重绘必须让高亮跟随 tab 变量")
        sync = _function_block(self.src, "function syncTabSelection(){")
        for token in ('classList.toggle("on"', 'setAttribute("aria-selected"',
                      "tabIndex", "aria-labelledby", "updateSearchPlaceholder()"):
            self.assertIn(token, sync)

    def test_fit_media_only_covers_the_main_video(self):
        start = self.src.index("const fitMedia=()=>{")
        end = self.src.index('player.addEventListener("resize",fitMedia)', start)
        block = self.src[start:end]
        self.assertIn('classList.toggle("fit-cover"', block)
        self.assertNotIn(".carousel-slide img", block,
                         "轮播图片不得再参与 cover 判定")
        self.assertNotIn(".carousel-slide video", block,
                         "轮播实况不得再参与 cover 判定")
        self.assertRegex(self.css,
                         r"\.carousel-slide img\.fit-cover[^{]*\{[^}]*object-fit:contain")


class DiscoveryBackgroundRefreshTest(unittest.TestCase):
    """发现列表作业：先渲染缓存再后台刷新，徽标随作业起止。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read_source()

    def test_open_card_renders_cached_items_before_waiting_for_status(self):
        for header, render_call, sync_call in (
                ("async function douyinOpenCard(){",
                 "douyinRenderCached(douyinSource)", 'discoveryBadgeSync("douyin")'),
                ("async function biliOpenCard(){",
                 "biliRenderCached(biliSource)", 'discoveryBadgeSync("bili")')):
            block = _function_block(self.src, header)
            self.assertIn(render_call, block,
                          "%s 必须先渲染已有缓存" % header)
            self.assertIn(sync_call, block,
                          "%s 展开时必须同步已有作业徽标" % header)
            first_render = block.index(render_call)
            first_await = block.index("await ")
            self.assertLess(first_render, first_await,
                            "%s 的缓存渲染不得排在首个 await 之后" % header)

    def test_works_job_badge_is_cleared_in_finally(self):
        cases = (
            ("async function douyinFetchWorks(source,cursor=null){", "douyin"),
            ("async function biliFetchOwnPage(page){", "bili"),
            ("async function biliFetchFavPage(folderId,page){", "bili"),
        )
        for header, platform in cases:
            block = _function_block(self.src, header)
            marker_show = 'discoveryBadgeShow("%s"' % platform
            marker_hide = 'discoveryBadgeHide("%s"' % platform
            self.assertIn(marker_show, block)
            self.assertIn(marker_hide, block)
            show = block.index(marker_show)
            hide = block.index(marker_hide)
            self.assertLess(show, hide)
            self.assertIn("finally", block[show:hide])


if __name__ == "__main__":
    unittest.main()
