const $ = s => document.querySelector(s);
// localStorage 在禁用存储/配额异常时会抛错；顶层初始化不能因此整体中断。
const store = {
  get(key){ try{ return localStorage.getItem(key); }catch(e){ return null; } },
  set(key,value){ try{ localStorage.setItem(key,value); }catch(e){} },
  remove(key){ try{ localStorage.removeItem(key); }catch(e){} }
};
const isImeEnter = e => e.isComposing || e.keyCode === 229;
// 轻量提示条：短暂显示一条消息，不打断操作（P1 磁盘清理失败 / P5 重复提交复用）
let toastTimer = null;
function toast(msg, kind){
  let el = $("#toast");
  if(!el){ el=document.createElement("div"); el.id="toast"; el.className="toast";
    el.setAttribute("role","status"); el.setAttribute("aria-live","polite");
    try{ if("popover" in el) el.setAttribute("popover","manual"); }catch(e){}
    document.body.appendChild(el); }
  el.textContent = msg;
  el.className = "toast show" + (kind ? " "+kind : "");
  try{ if(typeof el.showPopover==="function" && !el.matches(":popover-open")) el.showPopover(); }catch(e){}
  clearTimeout(toastTimer);
  toastTimer = setTimeout(()=>{
    el.className = "toast";
    try{ if(typeof el.hidePopover==="function" && el.matches(":popover-open")) el.hidePopover(); }catch(e){}
  }, 3200);
}
let current = null, data = null, tab = "asr", timer = null, summary = null, speakerFilter = null;
// 请求代次：切换任务/重新发起后，晚到的旧响应一律丢弃，避免 A 的数据写进 B
let selectSeq = 0, summarySeq = 0;
// 新轮次恢复代次：时间线拉取期间若有更新的轮次/任务切换，旧响应不得回写
let roundSeq = 0, roundPending = false;
// 终态标签页低频探活：其他标签页开启新轮次时仍能发现，不长期停更
const IDLE_POLL_MS = 12000;
const IDLE_STATUSES = new Set(["done", "failed", "interrupted"]);
let idleTimer = null;
// 实时流状态：es=EventSource, lastIdx=已收最大段号, lastSeq=当前连接的事件游标
let es = null, lastIdx = -1, lastSeq = 0, lastStreamId = null, reconnectTimer = null, streamOn = false;
// resume 后待判定的任务 id：首个真正新段决定「原地继续」还是「让出后从头重新处理」
let resumeWaitId = null;
// 步骤7b：搜索模式——只属于当前视图，切面板不清空其他视图的搜索与滚动
let searchActive = false;
// 三个结果视图各自持有搜索词、搜索结果、滚动位置；切换面板互不串状态
const VIEW_KEYS = ["asr", "ocr", "ent"];
const VIEW_LABELS = {asr:"字幕转写", ocr:"画面转写", ent:"关键实体"};
const SEARCH_PLACEHOLDER = {
  asr:"搜索字幕转写…",
  ocr:"搜索画面文字与画面语义…",
  ent:"搜索关键实体…"
};
const viewState = {
  asr:{query:"",active:false,items:[],seq:0,scrollTop:0,error:""},
  ocr:{query:"",active:false,items:[],seq:0,scrollTop:0,error:""},
  ent:{query:"",active:false,items:[],seq:0,scrollTop:0,error:"",filter:"all"}
};
let lastActiveIdx = null, followEnabled = true, followSuppressedUntil = 0, followScroll = false;
let pendingSeek = null;   // 跨任务搜索点击后，等目标任务播放器就绪再跳，避免 300ms 猜测
let listSeq = 0;
let settingsLoaded = false;                  // 设置读取成功前禁止保存，避免默认值覆盖真实配置
let lastLoadedSettings = {};
let summaryTimer = null, summaryWatch = 0;   // 自动总结兜底轮询（SSE 断线时仍能自动呈现）
let summaryAbort = null, summaryStageHistory = [];   // 手动总结流：abort + 真实阶段记录（仅由服务端事件写入）
let searchTimer = null;                      // 当前视图搜索防抖
// 总结阶段只由真实事件驱动：running 显示实时耗时，done 才显示总耗时，失败/跳过不冒充成功
let summaryPhase = "none", summaryError = "";
// 自动总结关闭时，任务完成不进入“生成中”；后台也不会启动总结。
let autoSummaryEnabled = true;
// 章节标记 / 自动翻译 / 悬浮字幕 的共享状态（提前声明：首屏渲染会读取）
const chapterState={items:[],duration:0};
// 翻译状态：on 由播放器“译文”开关控制；items 为 {字幕序号: 译文}；target 来自设置中的默认翻译语言
// translating/progress/error 跟随后端后台作业：POST 只负责启动，之后每 2s 轮询一次快照。
const translateState={on:false,target:"zh",items:{},detected:"",loading:false,vid:null,defaultOn:false,
  translating:false,progress:null,error:null,pollTimer:null,pollBusy:false,pendingPoll:false};
const SUBS_DEFAULT_FONT_SIZE=15,SUBS_DEFAULT_FULLSCREEN_FONT_SIZE=25,SUBS_DEFAULT_BG_OPACITY=62;
const subsState={on:false,defaultOn:false,fontSize:SUBS_DEFAULT_FONT_SIZE,
  fullscreenFontSize:SUBS_DEFAULT_FULLSCREEN_FONT_SIZE,
  bgOpacity:SUBS_DEFAULT_BG_OPACITY};
// 控制条上的“译文 / 字幕”只对当次生效：每次打开任务都回到设置里的默认开关
let playerTogglesApply=null;
// 设置保存后的实时应用：只刷新当前播放器的外观/译文，绝不改动用户手动选择的开关。
let playerSettingsApply=null;
// 长视频翻译可达分钟级：前端每 2s 拉一次作业快照，边翻边显示部分译文与进度。
const TRANSLATE_POLL_MS=2000;
const TRANSLATE_TIP="字幕语种与设置中的默认翻译语言不同时，在原文下方显示一行译文";
function stopTranslationPoll(){
  if(translateState.pollTimer){ clearInterval(translateState.pollTimer); translateState.pollTimer=null; }
}
function translateBtnEl(){
  try{ return document.querySelector(".pc-trans"); }catch(e){ return null; }
}
function translateProgressTip(){
  const p=translateState.progress||{};
  const done=Number(p.done)||0, total=Number(p.total)||0;
  return total>0?`翻译中 ${done}/${total} 段`:"翻译中…";
}
// 按钮加载态：文字保留，按钮内嵌 12px 小圆环；提示改成真实批次进度，完成后恢复原说明。
function syncTranslateBusy(){
  const btn=translateBtnEl();
  if(!btn)return;
  const busy=!!translateState.translating;
  btn.classList.toggle("loading",busy);
  if(busy){
    btn.setAttribute("aria-busy","true");
    btn.setAttribute("data-tip",translateProgressTip());
  }else{
    btn.removeAttribute("aria-busy");
    btn.setAttribute("data-tip",btn.dataset.defaultTip||TRANSLATE_TIP);
  }
}
function resetTranslationCache(){
  stopTranslationPoll();
  translateState.vid=null; translateState.items={}; translateState.detected="";
  translateState.translating=false; translateState.progress=null; translateState.error=null;
  translateState.pendingPoll=false; translateState.loading=false;
  syncTranslateBusy();
}
function applyDefaultPlayerToggles(){
  translateState.on=Boolean(translateState.defaultOn);
  subsState.on=Boolean(subsState.defaultOn);
  if(playerTogglesApply)playerTogglesApply();
}
// 二代：画面帧预览、模型下载提示、总结/追问视图、本地目录与自愿付费状态
let framesState = {vid:null, items:[]};
// 播放器素材翻页：图片/实况共用同一舞台；description 只做纯文本展示
// 桌面壳/启动器通过 /config.js 注入进程级访问令牌；未注入时保持本机回环零摩擦。
const APP_CONFIG=(()=>{try{return (typeof window!=="undefined"&&window.__AIVIDEO_CONFIG__)||{};}catch(e){return {};}})();
const APP_TOKEN=String(APP_CONFIG.appToken||"").trim();
const APP_TOKEN_HINT="访问令牌缺失或无效：请从桌面启动器重新打开页面，并确认 AIVIDEO_APP_TOKEN 未变更";
function withAppToken(headers){
  const out=Object.assign({},headers||{});
  if(APP_TOKEN&&out["X-App-Token"]===undefined)out["X-App-Token"]=APP_TOKEN;
  return out;
}
// EventSource 无法自定义请求头：同一令牌改由查询参数携带，服务端等价校验。
function appTokenUrl(url){
  if(!APP_TOKEN)return url;
  return `${url}${url.indexOf("?")>=0?"&":"?"}app_token=${encodeURIComponent(APP_TOKEN)}`;
}
if(APP_CONFIG.appTokenRequired&&!APP_TOKEN)toast(APP_TOKEN_HINT,"warn");
const LAST_VID_KEY = "last_vid";
const TASK_ID_RE = /^[0-9a-f]{12}$/i;
let carouselState = {active:false, index:0, settledIndex:0, pendingIndex:null,
  count:0, slides:[], signature:"", vid:null, scrollSeq:0, mediaIndex:null,
  programmatic:false, settleTimer:null};
let descriptionState = {vid:null, text:"", expanded:false};
let lightboxState = {open:false, index:null, lastFocus:null, mode:"carousel", items:[]};
let modelDownloadNote = "";
let sumView = "summary", qaSeq = 0, qaMessages = [], qaPending = false;
// Q&A 独立运行态：status 只描述本次请求，失败不落成一条 AI 消息
let qaStream = null, qaAbort = null, qaLastQuestion = "", qaCancelRequested = false;
let qaStatusHistory = [];
let lastLocalDir = "";
const STATUS = {pending:"排队中", downloading:"下载中", processing:"处理中", awaiting_confirm:"等待确认",
                paused:"已暂停", interrupted:"已中断", done:"已完成", failed:"失败",
                LOGIN_REQUIRED:"需要登录抖音", CAPTCHA_REQUIRED:"需要完成验证码"};
const ACTIVE = ["pending","downloading","processing"];
// 平台内部值保持不变（local/douyin/bilibili/youtube/twitter/generic），只在这里映射显示名
const PLATFORM_LABELS = {local:"本地文件", douyin:"抖音", bilibili:"B站", youtube:"YouTube", twitter:"X/Twitter"};
const platformLabel = p => PLATFORM_LABELS[String(p||"").toLowerCase()] || p || "";
const CN_NUMERALS = "一二三四五六七八九十";
const fmt = t => { t = Math.max(0,t|0); const h=(t/3600)|0,m=((t%3600)/60)|0,s=t%60;
  return h?`${h}:${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`:`${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`; };
// 处理时长：started_at/finished_at 由后端在状态流转时写入；进行中的用每秒本地计时
const _parseTs = s => s ? new Date(String(s).replace(" ","T")) : null;
const fmtElapsed = ms => { const t=Math.max(0,(ms/1000)|0);
  return t>=3600?`${(t/3600)|0}小时${((t%3600)/60)|0}分`:t>=60?`${(t/60)|0}分${t%60}秒`:`${t}秒`; };
// 任务行阶段耗时：只列实际发生且显示值大于 0.0秒 的阶段，ASR 标签随实际引擎区分本地/云端
const JOB_STAGE_LABELS = {diarize:"说话人分离", ocr:"画面文字转写", vision:"画面语义转写",
  LOGIN_REQUIRED:"需要登录抖音", CAPTCHA_REQUIRED:"需要完成验证码"};
// 后端阶段可能带抖音机器码前缀（LOGIN_REQUIRED/CAPTCHA_REQUIRED），任务行只显示中文说明。
const STAGE_CODE_RE = /\b(LOGIN_REQUIRED|CAPTCHA_REQUIRED)\b/g;
function stageDisplay(value){
  const raw=String(value||"");
  if(!raw)return "";
  return raw
    .replace(STAGE_CODE_RE,code=>STATUS[code]||JOB_STAGE_LABELS[code]||code)
    .replace(/重新处理中\s*·\s*local\b/gi,"重新处理中 · 本地字幕转写")
    .replace(/重新处理中\s*·\s*doubao\b/gi,"重新处理中 · 云端字幕转写");
}
// 统一的分秒格式：不足一分钟只显示秒，超过一分钟显示 X分Y秒；整数秒不补 .0
function fmtDurationSeconds(value){
  const total=Math.max(0,Math.round((Number(value)||0)*10));
  if(total<600){
    const seconds=total/10;
    return `${Number.isInteger(seconds)?seconds:seconds.toFixed(1)}秒`;
  }
  const minutes=Math.floor(total/600), rest=(total-minutes*600)/10;
  return `${minutes}分${Number.isInteger(rest)?rest:rest.toFixed(1)}秒`;
}
function jobStageTimings(v){
  const timings=v.stage_timings||{};
  const secs=k=>{const n=Number(timings[k]); if(!Number.isFinite(n)||n<=0) return "";
    const tenths=Math.round(n/100); if(tenths<=0) return "";
    return fmtDurationSeconds(tenths/10);};
  const out=[], asr=secs("asr");
  if(asr){
    const isDoubao=String(v.backend||"").toLowerCase()==="doubao";
    let tag=isDoubao?"云端字幕转写":"本地字幕转写";
    if(!isDoubao&&Number(timings.asr_gpu)===1)tag+=Number(timings.asr_batch_size)>1?`(GPU×${timings.asr_batch_size})`:"(GPU)";
    else if(isDoubao&&Number(timings.doubao_chunks)>1)tag+=`(${timings.doubao_chunks}分片)`;
    out.push(`${tag} ${asr}`);
  }
  [["diarize",JOB_STAGE_LABELS.diarize],["ocr",JOB_STAGE_LABELS.ocr],["vision",JOB_STAGE_LABELS.vision],
   ["image_ocr","图片文字"],["image_vision","图片语义"],["live_asr","实况字幕"]].forEach(([k,label])=>{
    const s=secs(k); if(!s)return;
    let name=label;
    if(k==="ocr"&&timings.ocr_gpu!==undefined){
      const side=Number(timings.ocr_det_side)||((Number(timings.ocr_gpu)===1)?1280:960);
      name+=Number(timings.ocr_gpu)===1?`(GPU ${side}px)`:`(CPU ${side}px)`;
    }
    out.push(`${name} ${s}`);
  });
  return out;
}
function jobTimingTooltip(v, baseText){
  const timings=(v&&v.stage_timings)||{};
  const secs=k=>{const n=Number(timings[k]); if(!Number.isFinite(n)||n<=0) return "";
    const tenths=Math.round(n/100); return tenths>0?fmtDurationSeconds(tenths/10):"";};
  const extras=[];
  [["download","下载"],["extract_audio","抽音频"],["frames","抽帧"],["ocr_wait_ms","OCR排队"],
   ["ocr_init_ms","OCR初始化"],["ocr_inference_ms","OCR推理"],["live_extract_audio","实况抽音频"]].forEach(([k,label])=>{
    const s=secs(k); if(s)extras.push(`${label} ${s}`);
  });
  if(Number(timings.ocr_frames_total)>0){
    const reused=Number(timings.ocr_reused_frames)||0;
    extras.push(`抽帧 ${timings.ocr_frames_total} 张${reused>0?`（复用 ${reused}）`:""}`);
  }
  if(Number(timings.ocr_watermarks_filtered)>0)
    extras.push(`已过滤 ${timings.ocr_watermarks_filtered} 处固定水印`);
  if(v&&v.error&&v.status==="done")extras.push(`提示：${stageDisplay(v.error)}`);
  if(!extras.length)return baseText;
  return baseText?`${baseText}\n明细：${extras.join(" · ")}`:extras.join(" · ");
}
function jobModuleStatusParts(v,stage){
  if(!v||v.status!=="processing")return [];
  const modules=[["ocr_status","画面文字转写"],["vision_status","画面语义转写"]];
  let labels=modules.flatMap(([key,name])=>{
    if(v[key]==="pending")return [name+"等待中"];
    if(v[key]!=="running")return [];
    if(key==="ocr_status"){
      const total=Number(v.frames_total), done=Number(v.frames_done), reused=Number(v.frames_reused);
      if(v.frames_total!=null&&v.frames_done!=null&&Number.isFinite(total)&&Number.isFinite(done)&&total>0&&done>=0){
        const reuse=Number.isFinite(reused)&&reused>0?`（复用 ${reused}）`:"";
        return [`${name}中 已完成 ${done}/${total}${reuse}`];
      }
    }
    return [name+"中"];
  });
  const stageValue=String(stage||"");
  return labels.map(label=>{
    const match=String(label).match(/^(画面文字转写|画面语义转写)(?:等待中|中)(.*)$/);
    if(!match||!stageValue.includes(match[1]))return label;
    return String(match[2]||"").trim();
  }).filter(Boolean);
}
// 任务行唯一实时状态：下载/字幕/画面/模型进度都在这一行内；完整内容写入 title。
function jobLiveStatus(v){
  if(!v)return "";
  const id=v.id!==undefined?v.id:"";
  const isCurrent=id!==""&&String(id)===String(current);
  const status=String(v.status||"");
  const parts=[];
  if(isCurrent&&modelDownloadNote&&ACTIVE.includes(status))parts.push(modelDownloadNote);
  const st=stageDisplay(v.stage);
  if(status==="failed"){
    parts.push("失败");
    if(st&&st!=="失败")parts.push(st);
    if(v.error)parts.push(stageDisplay(v.error));
  }else if(status==="interrupted"){
    parts.push("已中断");
    if(st&&st!=="已中断"&&!st.includes("中断"))parts.push(st);
    else if(st&&st!=="已中断")parts.push(st);
    if(v.error)parts.push(stageDisplay(v.error));
  }else if(status==="paused"){
    parts.push("已暂停");
    if(st&&st!=="已暂停")parts.push(st);
  }else if(status==="awaiting_confirm"){
    if(st&&st.includes("等待确认"))parts.push(st);
    else{ parts.push("等待确认"); if(st)parts.push(st); }
  }else if(status==="done"){
    parts.push(...jobStageTimings(v));
    if(v.ocr_status==="failed")parts.push("⚠ 画面文字失败");
    else if(v.ocr_status==="partial")parts.push("⚠ 画面文字部分完成");
    if(v.vision_status==="failed")parts.push("⚠ 画面语义失败");
    else if(v.vision_status==="partial")parts.push("⚠ 画面语义部分完成");
    if(v.error)parts.push(`⚠ ${stageDisplay(v.error)}`);
  }else{
    const label=STATUS[status]||status;
    if(label)parts.push(label);
    if(st&&st!==label)parts.push(st);
    if(status==="pending"&&Number.isInteger(Number(v.queue_position))&&Number(v.queue_position)>0)
      parts.push(`队列第 ${v.queue_position} 位`);
    parts.push(...jobModuleStatusParts(v,v.stage));
    const progress=Number(v.progress);
    if(v.progress!==null&&v.progress!==undefined&&Number.isFinite(progress))
      parts.push(`${Math.round(progress)}%`);
    if(v.error)parts.push(`⚠ ${stageDisplay(v.error)}`);
  }
  return parts.filter(Boolean).join(" · ");
}
function findJobRow(id){
  return [...document.querySelectorAll("#list .job")].find(el=>el.dataset.id===String(id))||null;
}
function jobLiveStatusKey(v){
  return [v.status,v.stage,v.ocr_status,v.vision_status,
    v.error,v.queue_position].map(value=>value===undefined||value===null?"":String(value)).join("|");
}
function applyJobLiveStatus(v,row,announce){
  const el=row&&row.querySelector(".job-live");
  if(!el)return;
  const text=jobLiveStatus(v);
  if(el.textContent!==text)el.textContent=text;
  const tip=jobTimingTooltip(v,text);
  if(tip)el.setAttribute("title",tip); else el.removeAttribute("title");
  el.hidden=!text;
  const key=jobLiveStatusKey(v);
  const changed=el.dataset.statusKey!==key;
  el.dataset.statusKey=key;
  el.setAttribute("aria-live",announce||changed?"polite":"off");
}
function setJobRowStatusText(id,text,announce){
  const row=findJobRow(id),el=row&&row.querySelector(".job-live");
  if(!el)return;
  const value=String(text||"");
  if(el.textContent!==value)el.textContent=value;
  if(value)el.setAttribute("title",value); else el.removeAttribute("title");
  el.hidden=!value;
  el.setAttribute("aria-live",announce?"polite":"off");
}
function fmtSpeedRatio(videoSeconds, elapsedMs){
  const dur=Number(videoSeconds)||0, ms=Number(elapsedMs)||0;
  if(dur<=0||ms<200)return "";
  const ratio=dur/(ms/1000);
  if(!Number.isFinite(ratio)||ratio<=0)return "";
  return ratio>=10?`${Math.round(ratio)}× 实时`:`${ratio.toFixed(1)}× 实时`;
}
function buildTaskMetrics(v){
  if(!v)return null;
  const timings=(v.stage_timings&&typeof v.stage_timings==="object")?v.stage_timings:{};
  const dur=Number(v.duration)||0;
  const st=_parseTs(v.started_at), fin=_parseTs(v.finished_at);
  const status=String(v.status||"");
  const isActive=ACTIVE.includes(status);
  let totalMs=0;
  if(st&&fin&&fin>st) totalMs=fin-st;
  else if(st&&isActive) totalMs=Math.max(0,Date.now()-st);
  const num=k=>{const n=Number(timings[k]); return Number.isFinite(n)&&n>0?n:0;};
  const stages=[];
  const addStage=(key,label,tone,opts={})=>{
    const ms=num(key);
    if(ms<=0)return;
    const secText=fmtDurationSeconds(Math.max(0.1,Math.round(ms/100)/10));
    stages.push({key,label,tone,ms,secText,badge:opts.badge||"",speed:opts.speed||"",note:opts.note||"",primary:!!opts.primary});
  };
  addStage("download","下载","prep");
  addStage("extract_audio","抽音频","prep");
  const framesTotal=num("ocr_frames_total"), reused=num("ocr_reused_frames");
  const framesNote=framesTotal>0?`共 ${framesTotal} 帧${reused>0?`（智能复用 ${reused} 帧）`:""}`:"";
  addStage("frames","抽帧","prep",{note:framesNote});
  const asrMs=num("asr");
  if(asrMs>0){
    const isDoubao=String(v.backend||"").toLowerCase()==="doubao";
    let badge=isDoubao?"云端豆包":"本地";
    if(!isDoubao&&Number(timings.asr_gpu)===1)
      badge=Number(timings.asr_batch_size)>1?`GPU×${timings.asr_batch_size}`:"GPU";
    else if(!isDoubao&&timings.asr_gpu!==undefined&&Number(timings.asr_gpu)===0)
      badge="CPU";
    else if(isDoubao&&Number(timings.doubao_chunks)>1)
      badge=`云端 ${timings.doubao_chunks}分片`;
    addStage("asr","字幕转写","asr",{badge,speed:fmtSpeedRatio(dur,asrMs),primary:true});
  }
  const diarMs=num("diarize");
  if(diarMs>0) addStage("diarize","说话人分离","diarize",{speed:fmtSpeedRatio(dur,diarMs),primary:true});
  const ocrMs=num("ocr");
  if(ocrMs>0){
    let badge="";
    if(timings.ocr_gpu!==undefined){
      const side=Number(timings.ocr_det_side)||(Number(timings.ocr_gpu)===1?1280:960);
      badge=Number(timings.ocr_gpu)===1?`GPU ${side}px`:`CPU ${side}px`;
    }
    const fpsSpeed=(framesTotal>0&&ocrMs>=200)?`${(framesTotal/(ocrMs/1000)).toFixed(1)} 帧/秒`:"";
    const sub=[];
    const waitMs=num("ocr_wait_ms"), initMs=num("ocr_init_ms"), infMs=num("ocr_inference_ms");
    if(initMs>0)sub.push(`初始化 ${fmtDurationSeconds(Math.round(initMs/100)/10)}`);
    if(infMs>0)sub.push(`推理 ${fmtDurationSeconds(Math.round(infMs/100)/10)}`);
    if(waitMs>0)sub.push(`排队 ${fmtDurationSeconds(Math.round(waitMs/100)/10)}`);
    if(framesTotal>0)sub.push(`${framesTotal} 帧${reused>0?`（复用 ${reused}）`:""}`);
    const wm=num("ocr_watermarks_filtered");
    if(wm>0)sub.push(`过滤 ${wm} 处固定水印`);
    addStage("ocr","画面文字","ocr",{badge,speed:fpsSpeed,note:sub.join(" · "),primary:true});
  }
  addStage("vision","画面语义","vision",{primary:true});
  addStage("image_ocr","图片文字","ocr",{primary:true});
  addStage("image_vision","图片语义","vision",{primary:true});
  addStage("live_extract_audio","实况抽音频","prep");
  addStage("live_asr","实况字幕","asr",{primary:true});
  addStage("finalize","整理结果","prep");
  const sumMs=stages.reduce((acc,s)=>acc+s.ms,0);
  if(totalMs<=0&&sumMs>0) totalMs=sumMs;
  const maxMs=stages.reduce((m,s)=>Math.max(m,s.ms),1);
  stages.forEach(s=>{ s.barPct=Math.max(6,Math.min(100,Math.round((s.ms/maxMs)*100))); });
  const warnings=[];
  if(v.error)warnings.push(stageDisplay(v.error));
  if(v.ocr_status==="failed"||v.ocr_status==="partial")
    warnings.push(visualErrorText(v.ocr_status==="failed"?"画面文字失败":"画面文字部分完成",v.ocr_error));
  if(v.vision_status==="failed"||v.vision_status==="partial")
    warnings.push(visualErrorText(v.vision_status==="failed"?"画面语义失败":"画面语义部分完成",v.vision_error));
  const totalText=totalMs>=1000?fmtElapsed(totalMs):(totalMs>0?fmtDurationSeconds(totalMs/1000):"");
  const overallSpeed=(status==="done"&&dur>0&&totalMs>=500)?fmtSpeedRatio(dur,totalMs):"";
  return {status,isActive,dur,totalMs,totalText,overallSpeed,stages,warnings,
    progress:v.progress,stage:stageDisplay(v.stage)};
}
function metricsDetailRowsHtml(m){
  if(!m)return "";
  const parts=[];
  const meta=[];
  if(m.dur>0)meta.push(`视频时长 <strong>${esc(fmt(m.dur))}</strong>`);
  if(m.totalText)meta.push(`总耗时 <strong>${esc(m.totalText)}</strong>`);
  if(m.overallSpeed)meta.push(`综合效率 <strong>${esc(m.overallSpeed)}</strong>`);
  if(m.isActive&&m.stage)meta.push(`当前阶段 <strong>${esc(m.stage)}</strong>`);
  if(meta.length) parts.push(`<div class="tm-meta-row">${meta.join("<span>·</span>")}</div>`);
  if(m.stages.length){
    parts.push('<div class="tm-stage-list">'+m.stages.map(s=>`
      <div class="tm-stage-row tone-${s.tone}">
        <span class="tm-stage-name">${esc(s.label)}</span>
        <span class="tm-stage-bar"><i style="width:${s.barPct}%"></i></span>
        <span class="tm-stage-val">${s.badge?`<span class="tm-pill-tag">${esc(s.badge)}</span>`:""}<span>${esc(s.secText)}</span>${s.speed?`<span class="tm-stage-sub">(${esc(s.speed)})</span>`:""}</span>
        ${s.note?`<div class="tm-stage-note">${esc(s.note)}</div>`:""}
      </div>`).join("")+'</div>');
  }
  if(m.warnings.length){
    parts.push(`<div class="tm-warn-line">⚠ ${esc(m.warnings.join("；"))}</div>`);
  }
  return parts.join("");
}
function fmtCompactMs(ms){
  const sec=Number(ms)/1000;
  if(!Number.isFinite(sec)||sec<=0)return "";
  if(sec<60) return `${(Math.max(0.1,Math.round(sec*10)/10)).toFixed(sec>=10?1:1)}s`;
  const m=Math.floor(sec/60), s=Math.round(sec%60);
  return s>0?`${m}m${s}s`:`${m}m`;
}
function extractFrameProgress(stageText){
  const m=String(stageText||"").match(/(\d+\s*\/\s*\d+\s*帧)/);
  return m?m[1].replace(/\s+/g,""):"";
}
function buildJobModeTiles(v){
  const timings=(v&&v.stage_timings&&typeof v.stage_timings==="object")?v.stage_timings:{};
  const opts=(v&&v.task_options&&typeof v.task_options==="object")?v.task_options:{};
  const status=String(v&&v.status||"");
  const stageStr=String(v&&v.stage||"");
  const isActive=ACTIVE.includes(status);
  const num=k=>{const n=Number(timings[k]); return Number.isFinite(n)&&n>0?n:0;};
  const isImageOnly=String(v&&v.content_kind||"")==="image";

  // 1. 字幕
  const asrMs=num("asr")||num("live_asr");
  let asr={key:"asr",label:"字幕",tone:"asr",state:"off",value:"未处理"};
  if(asrMs>0) asr={...asr,state:"done",value:fmtCompactMs(asrMs)};
  else if(isImageOnly||opts.asr_enabled===false) asr={...asr,state:"off",value:"未处理"};
  else if(isActive&&/transcrib|asr|字幕|语音/i.test(stageStr)) asr={...asr,state:"running",value:"转写中"};
  else if(status==="failed") asr={...asr,state:"failed",value:"失败"};
  else if(isActive||status==="pending"||status==="paused"||status==="awaiting_confirm") asr={...asr,state:"pending",value:status==="paused"?"已暂停":"等待中"};
  else if(status==="done") asr={...asr,state:"done",value:"已完成"};

  // 2. 画面文字
  const ocrMs=num("ocr")||num("image_ocr");
  const os=String(v&&v.ocr_status||"");
  let ocr={key:"ocr",label:"画面文字",tone:"ocr",state:"off",value:"未处理"};
  if(os==="failed") ocr={...ocr,state:"failed",value:"失败"};
  else if(os==="running"||(isActive&&/ocr|画面文字|抽帧/i.test(stageStr)))
    ocr={...ocr,state:"running",value:extractFrameProgress(stageStr)||"识别中"};
  else if(ocrMs>0) ocr={...ocr,state:"done",value:fmtCompactMs(ocrMs)};
  else if(os==="ok"||os==="partial") ocr={...ocr,state:"done",value:"已完成"};
  else if(os==="skipped"||os==="cancelled"||opts.ocr_enabled===false) ocr={...ocr,state:"off",value:"未处理"};
  else if(os==="pending"||(isActive&&opts.ocr_enabled===true)) ocr={...ocr,state:"pending",value:"等待中"};

  // 3. 画面语义
  const visMs=num("vision")||num("image_vision");
  const vs=String(v&&v.vision_status||"");
  let vision={key:"vision",label:"画面语义",tone:"vision",state:"off",value:"未处理"};
  if(vs==="failed") vision={...vision,state:"failed",value:"失败"};
  else if(vs==="running"||(isActive&&/vision|画面语义|视觉/i.test(stageStr))) vision={...vision,state:"running",value:"理解中"};
  else if(visMs>0) vision={...vision,state:"done",value:fmtCompactMs(visMs)};
  else if(vs==="ok"||vs==="partial") vision={...vision,state:"done",value:"已完成"};
  else if(vs==="skipped"||vs==="cancelled"||opts.vision_enabled===false||!vs) vision={...vision,state:"off",value:"未处理"};
  else if(vs==="pending"||(isActive&&opts.vision_enabled===true)) vision={...vision,state:"pending",value:"等待中"};

  // 4. 说话人
  const diaMs=num("diarize");
  const diaOn=opts.diarization_enabled===true||v&&v.diarization_enabled===true;
  let diarize={key:"diarize",label:"说话人",tone:"diarize",state:"off",value:"未处理"};
  if(diaMs>0) diarize={...diarize,state:"done",value:fmtCompactMs(diaMs)};
  else if(isActive&&/diariz|说话人/i.test(stageStr)) diarize={...diarize,state:"running",value:"分离中"};
  else if(diaOn) diarize={...diarize,state:status==="done"?"done":"pending",value:status==="done"?"已完成":"等待中"};

  return [asr,ocr,vision,diarize];
}
function jobModeGridHtml(v){
  const tiles=buildJobModeTiles(v);
  return `<div class="job-mode-grid" aria-label="处理方式与耗时">${tiles.map(t=>`
    <div class="job-mode-tile is-${t.state} tone-${t.tone}" data-mode="${t.key}">
      <span class="job-mode-label">${t.label}</span>
      <span class="job-mode-val">${t.state==="running"?'<i class="job-mode-dot" aria-hidden="true"></i>':""}${esc(t.value)}</span>
    </div>`).join("")}</div>`;
}
function jobTimeButtonHtml(v, expanded){
  const m=buildTaskMetrics(v);
  const hasDetail=!!(m&&(m.stages.length||m.warnings.length));
  const st=_parseTs(v.started_at);
  const isLive=ACTIVE.includes(v.status)&&!!st;
  const totalLabel=m&&m.totalText?m.totalText:"";
  const speedShort=m&&m.overallSpeed?m.overallSpeed.replace(/\s*实时$/,""):"";
  if(!totalLabel&&!hasDetail) return "";
  return `<button type="button" class="job-time-btn${isLive?" live":""}" data-toggle-stage="${esc(v.id)}"
    aria-expanded="${String(!!expanded)}" title="${hasDetail?"点击展开/收起全阶段耗时明细":"本次处理总耗时"}">
    ${totalLabel?`<span class="chip-elapsed${isLive?" live":""}"${isLive?` data-start="${esc(v.started_at)}"`:""}>⏱ ${esc(totalLabel)}</span>`:""}
    ${speedShort?`<span class="job-speed">${esc(speedShort)}</span>`:""}
    ${hasDetail?`<span class="job-time-caret" aria-hidden="true">${expanded?"▴":"▾"}</span>`:""}
  </button>`;
}
const jobItemsById=new Map();
const expandedJobStages=new Set();
let activeJobMenuId=null;
function closeJobActionMenu(){
  activeJobMenuId=null;
  const menu=$("#jobActionMenu");
  if(menu){ menu.hidden=true; menu.innerHTML=""; }
}
function openJobActionMenu(id, x, y){
  const raw=jobItemsById.get(String(id));
  const menu=$("#jobActionMenu");
  if(!raw||!menu)return;
  const v=statusVideoForList(raw);
  const canPause=ACTIVE.includes(v.status), isPaused=v.status==="paused";
  const canReprocess=["done","failed","interrupted","awaiting_confirm"].includes(v.status);
  const srcUrl=externalUrl(v.source);
  const m=buildTaskMetrics(v);
  const hasDetail=!!(m&&(m.stages.length||m.warnings.length));
  const isExp=expandedJobStages.has(String(v.id));
  const items=[];
  if(canPause||isPaused){
    items.push(`<button type="button" class="job-menu-item" role="menuitem" data-act="pause" data-id="${esc(v.id)}"><svg class="ico"><use href="#${isPaused?"i-play":"i-pause"}"/></svg> ${isPaused?"继续任务":"暂停任务"}</button>`);
  }
  if(canReprocess){
    items.push(`<button type="button" class="job-menu-item" role="menuitem" data-act="reprocess" data-id="${esc(v.id)}"><svg class="ico"><use href="#i-refresh"/></svg> 重新处理（可换引擎）</button>`);
  }
  if(hasDetail){
    items.push(`<button type="button" class="job-menu-item" role="menuitem" data-act="toggle-stage" data-id="${esc(v.id)}"><svg class="ico"><use href="#i-list"/></svg> ${isExp?"收起阶段明细":"展开阶段明细"}</button>`);
  }
  if(srcUrl){
    items.push(`<a class="job-menu-item job-link" role="menuitem" href="${esc(srcUrl)}" target="_blank" rel="noopener noreferrer" aria-label="打开原始页面（新标签）"><svg class="ico"><use href="#i-link"/></svg> 打开原始页面</a>`);
  }
  items.push(`<button type="button" class="job-menu-item" role="menuitem" data-act="reveal" data-id="${esc(v.id)}"><svg class="ico"><use href="#i-folder"/></svg> 打开所在文件夹</button>`);
  items.push('<div class="job-menu-sep" role="separator"></div>');
  items.push(`<button type="button" class="job-menu-item danger" role="menuitem" data-act="del" data-id="${esc(v.id)}"><svg class="ico"><use href="#i-trash"/></svg> 删除任务</button>`);
  menu.innerHTML=items.join("");
  menu.hidden=false;
  activeJobMenuId=String(v.id);
  try{
    const vw=window.innerWidth||1280, vh=window.innerHeight||800;
    const mw=menu.offsetWidth||184, mh=menu.offsetHeight||180;
    const left=Math.min(Math.max(8,x),Math.max(8,vw-mw-8));
    const top=Math.min(Math.max(8,y),Math.max(8,vh-mh-8));
    menu.style.left=Math.round(left)+"px";
    menu.style.top=Math.round(top)+"px";
  }catch(e){}
  menu.querySelectorAll("button.job-menu-item").forEach(btn=>{
    btn.onclick=e=>{
      e.stopPropagation();
      const act=btn.dataset.act, tid=btn.dataset.id;
      closeJobActionMenu();
      if(act==="toggle-stage"){ toggleJobStageDetail(tid); return; }
      jobAction(act,tid);
    };
  });
  menu.querySelectorAll("a.job-menu-item").forEach(a=>{
    a.onclick=e=>{ e.stopPropagation(); closeJobActionMenu(); };
  });
}
function toggleJobStageDetail(id){
  const key=String(id);
  if(expandedJobStages.has(key)) expandedJobStages.delete(key);
  else expandedJobStages.add(key);
  const row=findJobRow(key);
  const raw=jobItemsById.get(key);
  if(!row||!raw)return;
  const v=statusVideoForList(raw);
  const isExp=expandedJobStages.has(key);
  const detail=row.querySelector(".job-stage-detail");
  if(detail){
    detail.hidden=!isExp;
    detail.innerHTML=isExp?metricsDetailRowsHtml(buildTaskMetrics(v)):"";
  }
  const tbtn=row.querySelector(".job-time-btn");
  if(tbtn){
    tbtn.setAttribute("aria-expanded",String(isExp));
    const caret=tbtn.querySelector(".job-time-caret");
    if(caret) caret.textContent=isExp?"▴":"▾";
  }
}
if($("#list")){
  $("#list").addEventListener("scroll",closeJobActionMenu,{passive:true});
}
document.addEventListener("click",e=>{
  if(!activeJobMenuId)return;
  if(e.target&&e.target.closest&&(e.target.closest("#jobActionMenu")||e.target.closest(".job-menu-btn")))return;
  closeJobActionMenu();
});
document.addEventListener("keydown",e=>{ if(e&&e.key==="Escape")closeJobActionMenu(); });
function updateCurrentTaskRowStatus(opts={}){
  if(!data||!data.video)return;
  const v=Object.assign({},data.video,{id:data.video.id||current});
  const row=findJobRow(v.id);
  applyJobLiveStatus(v,row,opts.announce===true);
  if(row){
    const grid=row.querySelector(".job-mode-grid");
    if(grid)grid.outerHTML=jobModeGridHtml(v);
    if(expandedJobStages.has(String(v.id))){
      const detail=row.querySelector(".job-stage-detail");
      if(detail)detail.innerHTML=metricsDetailRowsHtml(buildTaskMetrics(v));
    }
  }
}
function statusVideoForList(v){
  if(data&&data.video&&String(v.id)===String(current))
    return Object.assign({},v,data.video,{id:v.id});
  return v;
}
const queueChip = v => v.status==="pending"&&Number.isInteger(v.queue_position)&&v.queue_position>0
  ? `<span class="queue-position">队列第 ${v.queue_position} 位</span>` : "";
const elapsedChip = v => {
  const st=_parseTs(v.started_at); if(!st) return "";
  const active=["downloading","processing"].includes(v.status);
  if(active) return `<span class="chip-elapsed live" data-start="${esc(v.started_at)}">⏱ ${fmtElapsed(Date.now()-st)}</span>`;
  if(v.status==="paused"||v.status==="awaiting_confirm") return "";
  const fin=_parseTs(v.finished_at); if(!fin) return "";
  const ms=fin-st; return ms>0?`<span class="chip-elapsed" title="本次处理总耗时">⏱ ${fmtElapsed(ms)}</span>`:"";
};
let elapsedTimer=null;
function tickElapsed(){
  clearTimeout(elapsedTimer);
  document.querySelectorAll(".chip-elapsed.live").forEach(el=>{
    const st=_parseTs(el.dataset.start); if(!st)return;
    el.textContent=`⏱ ${fmtElapsed(Date.now()-st)}`;
  });
  elapsedTimer=setTimeout(tickElapsed,1000-(Date.now()%1000)+20);
}
document.addEventListener("visibilitychange",()=>{if(!document.hidden)tickElapsed();});
tickElapsed();
// 步骤7：补引号转义——esc 也被用在双引号属性里（title/href/aria-label），
// 不转义引号会导致属性注入。补上 " 和 ' 的实体编码。
const esc = s => (s===null||s===undefined?"":String(s)).replace(/[<>&"']/g,c=>({'<':'&lt;','>':'&gt;','&':'&amp;','"':'&quot;',"'":'&#39;'}[c]));
// URL 白名单：只允许完整的 http/https；相对路径、协议相对 //host、#锚点与伪协议一律拒绝。
const safeUrl = u => { const s=String(u||'').trim(); return /^https?:\/\/[^\s]+$/i.test(s)?s:''; };
// 任务行「原链接」：只认 http/https，本地文件（D:\... 或 /path）不显示跳转
const externalUrl = u => /^https?:\/\//i.test(String(u||'').trim()) ? String(u).trim() : '';
// 步骤：统一实体分类体系——全站只认以下固定类别（与 LLM schema 对齐），一处定义处处使用
const ENTITY_TYPES = ["person","company","ai","tool","term","game","music","media","resource"];
const ENTITY_LABELS = {person:"人物",company:"公司",ai:"AI",tool:"工具",term:"术语",
                       game:"游戏",music:"音乐",media:"影视书籍",resource:"资料课程",
                       link:"链接",method:"方法"};  // link/method 仅旧规则数据兼容
const label = t => ENTITY_LABELS[t] || t;
// 实体播放按钮把定位所需字段写入 dataset，实体面板与总结面板共用同一解析。
const ENTITY_PLAY_SOURCE_KEYS=["source_ref","source_label","asset_index","image_index",
  "image_no","asset_id","image_id"];
function entityPlayAttrs(e){
  const attrs=[];
  const add=(name,value)=>{
    if(value===undefined||value===null||value==="")return;
    attrs.push(`data-${name}="${esc(String(value))}"`);
  };
  add("ent-name",String(e.name||e.value||""));
  add("ent-type",String(e.type||""));
  add("ent-context",String(e.context||""));
  add("ent-evidence",String(e.evidence||""));
  for(const key of ENTITY_PLAY_SOURCE_KEYS){
    const raw=e[key];
    if(raw===undefined||raw===null||raw==="")continue;
    const value=typeof raw==="object"
      ?(raw.index!==undefined?raw.index:(raw.id!==undefined?raw.id:
        (raw.source_ref!==undefined?raw.source_ref:raw.label)))
      :raw;
    add("ent-"+key.replace(/_/g,"-"),value);
  }
  return attrs.length?" "+attrs.join(" "):"";
}
function entityFromPlayButton(button){
  const ds=button&&button.dataset||{};
  const entity={name:ds.entName||"",type:ds.entType||"",context:ds.entContext||"",
    evidence:ds.entEvidence||"",t:Number(ds.t)||0};
  const binding=[["entSourceRef","source_ref"],["entSourceLabel","source_label"],
    ["entAssetIndex","asset_index"],["entImageIndex","image_index"],
    ["entImageNo","image_no"],["entAssetId","asset_id"],["entImageId","image_id"]];
  binding.forEach(([from,to])=>{
    if(ds[from]!==undefined&&ds[from]!=="")entity[to]=ds[from];
  });
  return entity;
}
function playEntity(entity){
  if(!entity||!data){ toast("请先选择任务","warn"); return; }
  const t=Math.max(0,Number(entity.t)||0);
  const kind=taskContentKind();
  if(kind==="video"){ seek(t); return; }
  const asset=taskAssets().find(candidate=>entityMatchesCurrentScope(entity,{
    kind:"asset",asset:candidate,index:candidate.index,
    key:`asset:${candidate.index}:${candidate.motion}`}));
  if(asset){
    if(asset.motion==="live"&&asset.motionUrl){ playLiveSubtitle(asset.index,t); return; }
    selectAsset(asset.index);
    return;
  }
  if(kind==="mixed"&&mainVideoPath()){
    const sourceKind=String(entity.source_kind||"").toLowerCase();
    if(sourceKind==="video"||
       entityMatchesCurrentScope(entity,{kind:"video",key:"video"})||t>0){
      seek(t); return;
    }
  }
  // 无法确认是主视频还是某个素材时明确提示，绝不静默 seek 到主视频 0。
  toast("未找到该实体对应的图片或实况素材","warn");
}
function playEntityFromButton(button){
  playEntity(entityFromPlayButton(button));
}
// 实体动作：链接（仅有效 http/https 官网）、独立搜索、播放时间点；三者都是独立可聚焦控件。
const ENTITY_SEARCH_BASE = "https://www.bing.com/search?q=";
const entitySearchUrl = name => ENTITY_SEARCH_BASE + encodeURIComponent(String(name || "").trim());
function entityChip(e, cls){
  const type=ENTITY_TYPES.includes(e.type)?e.type:'term';
  const name=String(e.name||e.value||'');
  const href=safeUrl(e.url);
  const search=entitySearchUrl(name);
  const target=href||search;
  const matched=Boolean(href&&e.linkSource&&e.linkSource!=="official");
  const action=href?(matched?'打开联网匹配的页面（新标签页）':'打开官网（新标签页）'):'暂无官网链接';
  const title=esc(e.context||'')+(e.evidence?'｜原文：'+esc(e.evidence):'')+`｜${action}`;
  const aria=label(type)+' '+name;
  const linkLabel=href?`${aria}，打开官网（新标签页）`:`${aria}，暂无官网链接`;
  // 无有效 http/https 时不退回重复搜索：链接图标灰显且不可点击，搜索由右侧独立图标承担。
  const linkAction=href
    ?`<a class="ent-act ent-link" href="${esc(target)}" target="_blank" rel="noopener noreferrer" title="${esc(label(type)+' '+name+'，打开官网')}" aria-label="${esc(linkLabel)}"><svg class="ent-ico ent-ext" aria-hidden="true"><use href="#i-external"/></svg></a>`
    :`<span class="ent-act ent-link is-disabled" aria-disabled="true" title="${esc(label(type)+' '+name+'，暂无官网链接')}" aria-label="${esc(linkLabel)}"><svg class="ent-ico ent-ext" aria-hidden="true"><use href="#i-external"/></svg></span>`;
  return `<span class="ent-chip ent-${type} ${cls||''}" title="${title}">`+
    `<span class="k">${label(type)}</span>${esc(name)}<span class="escore">${e.score||''}</span>`+
    linkAction+
    `<a class="ent-act ent-search" href="${esc(search)}" target="_blank" rel="noopener noreferrer" title="${esc('用 Bing 搜索 '+name)}" aria-label="${esc(aria+'，搜索（新标签页）')}"><svg class="ent-ico" aria-hidden="true"><use href="#i-search"/></svg></a>`+
    `<button type="button" class="ent-act ent-play"${entityPlayAttrs(e)} data-t="${e.t||0}" title="${esc('播放 '+fmt(e.t||0))}" aria-label="${esc(aria+'，播放 '+fmt(e.t||0))}"><svg class="ent-ico ent-seek" aria-hidden="true"><use href="#i-seek"/></svg></button>`+
    `</span>`;
}
// FastAPI 错误体是 {"detail": "..."}：解析出 detail 文案，别把原始 JSON 糊到界面
const api = async (p,o) => {
  const opts=o?Object.assign({},o,{headers:withAppToken(o.headers)})
    :(APP_TOKEN?{headers:withAppToken()}:o);
  const r=await fetch(p,opts);
  if(!r.ok){
    const raw=(await r.text()).slice(0,2000);
    let msg=raw;
    try{
      const d=JSON.parse(raw).detail;
      if(typeof d==='string' && d) msg=d;
      else if(Array.isArray(d)) msg=d.map(x=>x&&x.msg?x.msg:JSON.stringify(x)).join('；');
    }catch(e){}
    if(r.status===403&&/X-App-Token/i.test(msg))msg=APP_TOKEN_HINT;
    const er=new Error(msg.slice(0,200)); er.status=r.status; throw er;
  }
  return r.json();
};
const seek = t => { const p=$("#player"); if(!p.src)return; p.currentTime=Math.max(0,t); p.play().catch(()=>{}); };
/* ---- 静态图片素材：timeline 可带 content_kind/manifest/assets；图片不占用视频时间轴 ---- */
function contentKindOf(value){
  const v=value||data||{};
  const raw=v.content_kind!==undefined?v.content_kind:
    (v.video&&v.video.content_kind!==undefined?v.video.content_kind:
      (v.manifest&&v.manifest.kind));
  const kind=String(raw||"").toLowerCase();
  if(["image","images","photo","picture","gallery","album","image_text"].includes(kind))return "image";
  if(["mixed","video_image","image_video"].includes(kind))return "mixed";
  return kind||"video";
}
const taskContentKind = () => contentKindOf(data);
function hasAnimatedImageContent(){
  // 只有动图（animation）或实况（live/附属视频）才沿用视频逻辑的字幕视图；
  // 纯静态图片默认打开画面转写。
  if(taskContentKind()!=="image")return false;
  return rawAssetList().some(asset=>{
    const kind=String(asset.kind||asset.type||"").toLowerCase();
    return kind==="video"||["animation","live"].includes(assetMotionKind(asset));
  });
}
function rawAssetList(value){
  const v=value||data||{};
  if(Array.isArray(v.assets))return v.assets;
  if(Array.isArray(v.manifest))return v.manifest;
  if(v.manifest&&Array.isArray(v.manifest.assets))return v.manifest.assets;
  if(v.manifest&&Array.isArray(v.manifest.items))return v.manifest.items;
  if(v.video&&Array.isArray(v.video.assets))return v.video.assets;
  return [];
}
// 素材地址只接受 http(s) 与本机绝对路径；相对 path 一律走安全素材端点，避免暴露磁盘路径。
const safeMediaSrc = u => {
  const s=String(u||"").trim();
  if(/^https?:\/\/[^\s]+$/i.test(s))return s;
  if(/^\/(?!\/)[^\s]*$/.test(s))return s;
  return "";
};
function assetEndpoint(index){
  const vid=String((data&&data.video&&data.video.id)||current||"").trim();
  const n=Number(index);
  return vid&&Number.isFinite(n)&&n>0
    ?`/api/videos/${encodeURIComponent(vid)}/assets/${Math.round(n)}`:"";
}
function assetPreviewUrl(asset,index){
  const raw=String(asset.url||asset.preview_url||asset.thumb_url||asset.thumbnail_url||
    asset.src||"").trim();
  const endpoint=assetEndpoint(index);
  if(raw){
    const safe=safeMediaSrc(raw);
    if(safe)return safe;
    return endpoint;
  }
  const path=String(asset.path||"").trim();
  if(/^https?:\/\//i.test(path))return safeMediaSrc(path);
  return path?endpoint:"";
}
// motion 只描述「图片素材如何动」：still/animation 仍用 img，live 才换 video 播放器。
function assetMotionKind(asset){
  const raw=String(asset.motion||asset.motion_kind||"").toLowerCase();
  return ["still","animation","live","unknown"].includes(raw)?raw:"still";
}
// 实况只播放同源 motion_url；远端 live_video_url 会被 CSP 拦截，不能作为兜底。
function assetMotionUrl(asset){
  const raw=String(asset.motion_url||"").trim();
  if(!raw)return "";
  if(/^\/(?!\/)[^\s]*$/.test(raw))return raw;
  if(/^https?:\/\//i.test(raw)){
    try{
      const origin=typeof location!=="undefined"?String(location.origin||""):"";
      if(origin&&new URL(raw).origin===origin){
        const url=new URL(raw);
        return url.pathname+url.search;
      }
    }catch(e){}
  }
  return "";
}
function mainVideoPath(){
  const v=data||{};
  return String(v.main_video_path||(v.video&&v.video.video_path)||
    (v.manifest&&v.manifest.main_video_path)||"").trim();
}
function descriptionOf(value){
  const v=value||data||{};
  const rows=[v.video&&v.video.description,v.description,
    v.manifest&&v.manifest.description];
  for(const raw of rows){
    const text=String(raw||"").trim();
    if(text)return text;
  }
  return "";
}
function isImageAsset(asset){
  const kind=String(asset.kind||"").toLowerCase();
  if(kind&&!["image","images","photo","picture","thumbnail","cover"].includes(kind))return false;
  if(kind)return true;
  const name=String(asset.name||"")||assetPreviewUrl(asset);
  return /\.(png|jpe?g|webp|gif|bmp)$/i.test(name);
}
function taskAssets(){
  const raw=rawAssetList(data);
  if(!raw.length)return [];
  const assets=raw.map((item,i)=>{
    const a=typeof item==="string"?{url:item}:Object.assign({},item||{});
    const label=String(a.label||"").trim();
    const labelNumber=Number((label.match(/(\d+)\s*$/)||[])[1]);
    const rawIndex=Number(a.index!==undefined?a.index:
      (a.asset_index!==undefined?a.asset_index:
        (a.image_index!==undefined?a.image_index:a.image_no!==undefined?a.image_no:
          (Number.isFinite(labelNumber)?labelNumber:
            (a.order!==undefined?a.order:a.display_order)))));
    const index=Number.isFinite(rawIndex)&&rawIndex>0?Math.round(rawIndex):i+1;
    const motion=assetMotionKind(a);
    const motionUrl=motion==="live"?assetMotionUrl(a):"";
    return {
      index,
      label,
      id:a.id!==undefined?String(a.id):"",
      sourceRef:String(a.source_ref||a.asset_ref||a.ref||""),
      kind:String(a.kind||a.type||a.content_kind||"image").toLowerCase(),
      name:String(a.name||a.filename||""),
      caption:String(a.caption||a.title||a.name||""),
      url:assetPreviewUrl(a,index),
      motion,
      motionUrl,
      motionUnavailable:motion==="live"&&!motionUrl,
      motionFrames:Number(a.motion_frames)||0,
      duration:Number(a.duration)||0,
      hasAudio:!!a.has_audio,
      liveVideoPath:String(a.live_video_path||"")
    };
  }).filter(isImageAsset);
  // 静态图与动图各自按自身顺序编号；id/index 保持后端原值以兼容旧引用。
  let stillNo=0, motionNo=0;
  assets.forEach(asset=>{
    const auto=!asset.label||/^(图|动图)\s*\d+$/.test(asset.label);
    if(asset.motion==="still"||asset.motion==="unknown"){
      stillNo++;
      if(auto)asset.label=`图${stillNo}`;
    }else{
      motionNo++;
      if(auto)asset.label=`动图${motionNo}`;
    }
  });
  return assets;
}
function resolveAsset(ref){
  const text=String(ref===undefined||ref===null?"":ref).trim();
  if(!text)return null;
  const assets=taskAssets();
  const numeric=Number(text);
  if(Number.isFinite(numeric))return assets.find(a=>a.index===numeric)||null;
  const base=text.replace(/\\/g,"/").split("/").pop();
  return assets.find(a=>a.id===text||a.sourceRef===text||a.name===text||
    a.name===base||a.label===text)||null;
}
function assetRefOf(item){
  if(!item||typeof item!=="object")return null;
  const sourceLabel=String(item.source_label||"").trim();
  const sourceFallback=String(item.source_ref||"").trim()||sourceLabel||null;
  for(const key of ["asset_index","image_index","image_no","asset","image","image_id","asset_id"]){
    const raw=item[key];
    if(raw===undefined||raw===null||raw==="")continue;
    if(typeof raw==="object"){
      if(raw.index!==undefined&&raw.index!==null)return raw.index;
      if(raw.id!==undefined&&raw.id!==null)return raw.id;
      continue;
    }
    return raw;
  }
  return sourceFallback;
}
// 图片行只认素材编号；纯图片任务只有一张素材时才可安全推断为图1
function assetIndexForItem(item){
  const ref=assetRefOf(item);
  if(ref!==null){
    const asset=resolveAsset(ref);
    if(asset)return asset.index;
  }
  if(taskContentKind()==="image"){
    const assets=taskAssets();
    if(assets.length===1)return assets[0].index;
  }
  return null;
}
// 全局搜索结果可能来自其他任务：后端已给出素材编号时直接信任，切换任务后再解析。
function directAssetIndex(item){
  if(!item||typeof item!=="object")return null;
  for(const key of ["asset_index","image_index","image_no"]){
    const raw=item[key];
    if(raw===undefined||raw===null||raw==="")continue;
    const n=Number(typeof raw==="object"?raw.index:raw);
    if(Number.isFinite(n)&&n>0)return Math.round(n);
  }
  if(item.asset&&typeof item.asset==="object"){
    const n=Number(item.asset.index);
    if(Number.isFinite(n)&&n>0)return Math.round(n);
  }
  return null;
}
function searchAssetIndex(item){
  const resolved=assetIndexForItem(item);
  return resolved!==null?resolved:directAssetIndex(item);
}
/* ---- 中间面板素材隔离：字幕/画面/实体只认当前轮播素材 ---- */
let paneScopeKey="all";
// settledIndex 才是用户看到的当前页；平滑滚动期间 pane 仍跟随旧素材，避免 pending 抖动。
function carouselScope(){
  if(!carouselActive())return {kind:"all",key:"all"};
  const slide=carouselState.slides[carouselState.settledIndex]||null;
  if(!slide)return {kind:"none",key:"none"};
  if(slide.type==="video")return {kind:"video",key:"video"};
  if(slide.asset){
    return {kind:"asset",asset:slide.asset,index:slide.asset.index,
      key:`asset:${slide.asset.index}:${slide.asset.motion}`};
  }
  return {kind:"none",key:"none"};
}
function itemHasImageSource(item){
  if(!item||typeof item!=="object")return false;
  if(String(item.source_kind||"").toLowerCase()==="image")return true;
  return ["source_ref","source_label","asset_index","image_index","image_no",
    "asset_id","image_id","asset","image"].some(key=>{
      const value=item[key];
      return value!==undefined&&value!==null&&value!=="";
    });
}
function segmentInCurrentScope(seg,scope){
  scope=scope||carouselScope();
  if(scope.kind==="all")return true;
  if(scope.kind==="video")return !isDynamicSubtitle(seg);
  if(scope.kind==="asset"){
    if(!scope.asset)return false;
    const motion=String(scope.asset.motion||"still");
    // 静态图没有可播放的动图片段，绝不显示其他动图的字幕。
    if(motion==="still"||motion==="unknown")return false;
    return assetIndexForItem(seg)===scope.index;
  }
  return false;
}
function visualInCurrentScope(item,scope){
  scope=scope||carouselScope();
  if(scope.kind==="all")return true;
  const assetIndex=assetIndexForItem(item);
  if(scope.kind==="video")return assetIndex===null&&!itemHasImageSource(item);
  if(scope.kind==="asset")return assetIndex===scope.index;
  return false;
}
const SCOPE_MATCH_STRIP=/[\s，。！？、；：,.!?;:'"“”‘’（）()【】\[\]{}—…·\-_/\\]+/g;
function scopeMatchText(value){
  return String(value||"").toLowerCase().replace(SCOPE_MATCH_STRIP,"");
}
function currentScopeTextBlob(scope){
  scope=scope||carouselScope();
  const parts=[];
  const push=(...values)=>values.forEach(value=>{
    if(value!==undefined&&value!==null&&value!=="")parts.push(String(value));
  });
  if(scope.kind==="asset"&&scope.asset){
    push(scope.asset.label,scope.asset.caption,scope.asset.name);
    if(taskContentKind()==="image")push(descriptionOf(data));
    (data&&data.segments||[]).forEach(seg=>{
      if(segmentInCurrentScope(seg,scope))push(seg.text);
    });
    (data&&data.ocr||[]).forEach(item=>{
      if(visualInCurrentScope(item,scope))push(item.text,item.verbatim);
    });
    (data&&data.visual||[]).forEach(item=>{
      if(visualInCurrentScope(item,scope))push(item.text,item.verbatim);
    });
  }else if(scope.kind==="video"){
    push(descriptionOf(data));
    (data&&data.segments||[]).forEach(seg=>{
      if(segmentInCurrentScope(seg,scope))push(seg.text);
    });
    (data&&data.ocr||[]).forEach(item=>{
      if(visualInCurrentScope(item,scope))push(item.text,item.verbatim);
    });
    (data&&data.visual||[]).forEach(item=>{
      if(visualInCurrentScope(item,scope))push(item.text,item.verbatim);
    });
  }else if(scope.kind==="all"){
    push(descriptionOf(data));
    (data&&data.segments||[]).forEach(seg=>push(seg.text));
    (data&&data.ocr||[]).forEach(item=>push(item.text,item.verbatim));
    (data&&data.visual||[]).forEach(item=>push(item.text,item.verbatim));
    ((data&&data.llm_entities)||[]).forEach(ent=>push(ent.name));
  }
  return scopeMatchText(parts.join(" "));
}
// 实体优先直接来源字段；没有来源字段时才用 name/evidence/context 与当前素材文本可靠匹配。
function entityMatchesCurrentScope(entity,scope,blob){
  scope=scope||carouselScope();
  if(scope.kind==="all")return true;
  if(scope.kind==="none"||!entity)return false;
  let directPresent=false;
  for(const key of ["source_ref","source_label","asset_index","image_index",
    "image_no","asset_id","image_id","asset","image"]){
    const raw=entity[key];
    if(raw===undefined||raw===null||raw==="")continue;
    directPresent=true;
    const ref=typeof raw==="object"
      ?(raw.index!==undefined?raw.index:(raw.id!==undefined?raw.id:
        (raw.source_ref!==undefined?raw.source_ref:raw.label)))
      :raw;
    if(ref===undefined||ref===null||ref==="")continue;
    const asset=resolveAsset(ref);
    if(asset)return scope.kind==="asset"&&asset.index===scope.index;
  }
  if(directPresent)return false;
  const text=blob!==undefined?blob:currentScopeTextBlob(scope);
  if(!text)return false;
  return [entity.name,entity.evidence,entity.context]
    .map(scopeMatchText).filter(value=>value.length>=2)
    .some(value=>text.includes(value));
}
function entitiesInCurrentScope(){
  const rows=(data&&data.llm_entities)||[];
  const scope=carouselScope();
  if(scope.kind==="all")return rows;
  const blob=currentScopeTextBlob(scope);
  return rows.filter(entity=>entityMatchesCurrentScope(entity,scope,blob));
}
function refreshCarouselScopeViews(){
  if(!data)return;
  const key=carouselScope().key;
  if(key===paneScopeKey)return;
  paneScopeKey=key;
  if(searchActive)return;
  if(tab==="ocr")hideFramePreview();
  if(tab==="asr"){ renderSpeakerTabs(); renderPane(); }
  else if(tab==="ocr"||tab==="ent")renderPane();
}
// 实况/动图音频字幕：来源指向图片素材，时间轴是附属视频片段内的真实时刻。
function isDynamicSubtitle(seg){
  return !!seg&&String(seg.source_kind||"").toLowerCase()==="image"
    &&!!(seg.source_ref||seg.source_label);
}
function dynamicSubtitleAsset(seg){
  return isDynamicSubtitle(seg)?resolveAsset(seg.source_ref||seg.source_label):null;
}
function dynamicSubtitleRowHtml(seg,fallback){
  const asset=dynamicSubtitleAsset(seg);
  const label=String(seg.source_label||(asset&&asset.label)||"").trim();
  const ref=asset?asset.index:(seg.source_ref||seg.source_label||"");
  const idx=seg.idx!=null?seg.idx:fallback;
  return `<div class="row" data-live-asset="${esc(String(ref))}" data-live-start="${Number(seg.start)||0}" data-i="${idx}"><div class="ts"><span class="asset-ref">${esc(label)}</span><span class="seg-time">${fmt(seg.start)}</span></div><div class="txt">${esc(seg.text)}</div></div>`;
}
// 点击动态字幕：切到对应动图，并把其实况视频 seek 到片段内真实起点后播放。
// 没有本地实况视频（如动画图片/资源不可用）时只切素材，绝不拿主视频冒充。
function playLiveSubtitle(ref,start){
  const asset=resolveAsset(ref);
  if(!asset){ toast("未找到对应的动图素材","warn"); return false; }
  const index=carouselActive()
    ? carouselState.slides.findIndex(slide=>
        slide.asset&&String(slide.asset.index)===String(asset.index))
    : -1;
  if(index<0){ selectAsset(asset.index); return false; }
  // 字幕点击先切素材但不要触发自动播放归零；随后 seek 到字幕时间再播放。
  setCarouselIndex(index,{user:true,autoplay:false});
  const track=$("#playerTrack");
  const video=track?track.querySelector(
    `.carousel-slide[data-slide-index="${index}"] .carousel-motion`):null;
  if(!video){ selectAsset(asset.index); return false; }
  const target=Math.max(0,Number(start)||0);
  const apply=()=>{ try{ video.currentTime=target; }catch(e){} };
  apply();
  if(video.readyState===0)video.addEventListener("loadedmetadata",apply,{once:true});
  // 字幕点击的 target 是权威时间：这里的 play 不得再做 ended 归零。
  playCarouselMotion(video,video.closest(".carousel-slide"),{resetEnded:false});
  return true;
}
// 所有图片引用统一落到播放器轮播：只切换/滚动到对应素材，不再单开大图弹窗。
function selectAsset(ref){
  const asset=resolveAsset(ref);
  if(!asset){ toast("未找到对应的图片素材","warn"); return false; }
  if(carouselActive()){
    carouselGoAsset(asset.index);
    return true;
  }
  const thumb=document.querySelector(
    `#assetStrip .asset-thumb[data-asset-index="${asset.index}"]`);
  if(thumb&&typeof thumb.scrollIntoView==="function"){
    try{ thumb.scrollIntoView({block:"nearest",inline:"nearest"}); }catch(e){}
  }
  return false;
}
function consumePendingSeek(id){
  if(!pendingSeek || pendingSeek.vid!==id) return;
  const p=$("#player"); if(!p.src) return;
  const target=pendingSeek.t;
  const run=()=>{
    if(!pendingSeek || pendingSeek.vid!==id) return;
    pendingSeek=null; seek(target);
  };
  if(p.readyState>0) run();
  else p.addEventListener("loadedmetadata",run,{once:true});
}

/* ---- 主题 ---- */
const THEME_ACCENTS=["mint","orange","sky","cream","lavender","sakura","rose"];
// 旧版强调色 key（miku）已不再提供；读取到旧值时回退到默认品牌蓝 mint，避免主题设置失效。
const LEGACY_ACCENTS={miku:"mint"};
function applyTheme(){
  const savedTheme=store.get("theme");
  let savedAccent=store.get("accent");
  if(LEGACY_ACCENTS[savedAccent]){ savedAccent=LEGACY_ACCENTS[savedAccent]; store.set("accent",savedAccent); }
  const t=savedTheme==="dark"?"dark":"light";
  const a=THEME_ACCENTS.includes(savedAccent)?savedAccent:"mint";
  if(savedAccent!==a) store.set("accent",a);
  document.documentElement.dataset.theme=t; document.documentElement.dataset.accent=a;
  document.querySelectorAll(".swatch").forEach(b=>b.setAttribute("aria-pressed",b.dataset.a===a));
  tintBrandMark();
  persistConsoleTheme(t,a);
}
// 主题同步给插件：主题只在用户切换时写入服务端一次（启动时不写），插件每次打开读取一次即可跟随。
// 写入失败静默忽略，不影响本机主题切换。
let persistedTheme="";
function persistConsoleTheme(t,a){
  const key=t+"/"+a;
  if(key===persistedTheme)return;
  if(!persistedTheme){ persistedTheme=key; return; }
  persistedTheme=key;
  try{
    fetch("/api/settings",{method:"PUT",headers:withAppToken({"Content-Type":"application/json"}),
      body:JSON.stringify({values:{ui_theme:t,ui_accent:a}})}).catch(()=>{});
  }catch(e){}
}
// 液态玻璃品牌标识随强调色换色：feColorMatrix 把 brand.svg 的蓝色徽章底精确映射到当前 --accent。
// 图标只由“蓝底 / 白 / 黑”混合而成，因此只约束两点——蓝底→强调色、白→白（黑→黑由零偏移保证）——
// 其余方向取最小范数解，避免对近似共线的颜色做约束导致数值放大。白色字形与透明度保持不变。
function tintBrandMark(){
  try{
    const node=document.getElementById("brandTintMatrix"); if(!node)return;
    const accent=(getComputedStyle(document.documentElement).getPropertyValue("--accent")||"").trim();
    const m=/^#([0-9a-f]{6})$/i.exec(accent); if(!m)return;
    const hex=m[1], acc=[0,2,4].map(i=>parseInt(hex.slice(i,i+2),16)/255);
    const base=[0x25,0x99,0xeb].map(v=>v/255);
    const dot=base.reduce((s,v)=>s+v*v,0), sum=base.reduce((s,v)=>s+v,0), det=3*dot-sum*sum;
    if(!det)return;
    // 最小二乘正规方程 G=[u·u,Σu;Σu,3] 的逆，按行拼出 3×3 矩阵
    const g00=3/det, g01=-sum/det, g10=-sum/det, g11=dot/det;
    const rows=acc.map(a=>base.map(b=>a*(g00*b+g01)+(g10*b+g11)));
    // 每行 5 个值：R/G/B/A 系数 + 常量偏移（alpha 行保持原样）
    node.setAttribute("values",[...rows.map(r=>[...r,0,0]),[0,0,0,1,0]].flat().map(v=>(Math.abs(v)<1e-5?0:v).toFixed(4)).join(" "));
  }catch(e){ /* 着色失败时保留 SVG 原始蓝色，不影响其它功能 */ }
}
document.querySelectorAll(".swatch").forEach(b=>b.onclick=()=>{store.set("accent",b.dataset.a);applyTheme();});
$("#darkToggle").onclick=()=>{const t=document.documentElement.dataset.theme==="dark"?"light":"dark";store.set("theme",t);applyTheme();};
applyTheme();

/* ---- 可拖拽分栏 ---- */
(function initSplit(){
  const root=document.documentElement;
  const savedL=store.get("wLeft"), savedR=store.get("wRight");
  if(savedL) root.style.setProperty("--w-left",savedL+"px");
  if(savedR) root.style.setProperty("--w-right",savedR+"px");
  function bind(el,which,min,max,invert){
    const prop=which==="left"?"--w-left":"--w-right";
    const storage=which==="left"?"wLeft":"wRight";
    let pointerId=null;
    el.tabIndex=0; el.setAttribute("aria-valuemin",min); el.setAttribute("aria-valuemax",max);
    function current(){return parseFloat(getComputedStyle(root).getPropertyValue(prop))||min;}
    function persist(){store.set(storage,Math.round(current()));}
    function setValue(value){
      const rect=$("main").getBoundingClientRect();
      const other=parseFloat(getComputedStyle(root).getPropertyValue(
        which==="left"?"--w-right":"--w-left"))||0;
      const dynamicMax=Math.max(min,Math.min(max,rect.width-other-360-24));
      const valueClamped=Math.max(min,Math.min(dynamicMax,value));
      root.style.setProperty(prop,valueClamped+"px");
      el.setAttribute("aria-valuenow",Math.round(valueClamped));
    }
    el.setAttribute("aria-valuenow",Math.round(current()));
    el.addEventListener("pointerdown",e=>{
      if(e.button!==0)return;
      e.preventDefault(); pointerId=e.pointerId; el.setPointerCapture(pointerId);
      el.classList.add("drag"); document.body.style.cursor="col-resize";
    });
    el.addEventListener("pointermove",e=>{
      if(e.pointerId!==pointerId)return;
      setValue(invert?$("main").getBoundingClientRect().right-e.clientX:
        e.clientX-$("main").getBoundingClientRect().left);
    });
    function finish(e){
      if(e.pointerId!==pointerId)return;
      if(el.hasPointerCapture(pointerId))el.releasePointerCapture(pointerId);
      pointerId=null; el.classList.remove("drag"); document.body.style.cursor=""; persist();
    }
    el.addEventListener("pointerup",finish);
    el.addEventListener("pointercancel",finish);
    el.addEventListener("keydown",e=>{
      if(e.key!=="ArrowLeft"&&e.key!=="ArrowRight")return;
      e.preventDefault();
      const delta=(e.key==="ArrowRight"?10:-10)*(invert?-1:1);
      setValue(current()+delta); persist();
    });
  }
  bind($("#s1"),"left",190,460,false);
  bind($("#s2"),"right",260,620,true);
})();

/* ---- 视频/字幕停靠卡片的垂直分隔 ---- */
(function initStackSplit(){
  const el=$("#stackSplit"), root=document.documentElement;
  const saved=store.get("hVideo");
  if(saved) root.style.setProperty("--h-video",saved+"px");
  let pointerId=null;
  el.setAttribute("aria-valuemin","160");
  function current(){return $(".video-card").getBoundingClientRect().height;}
  function setValue(value){
    const rect=$(".center-stack").getBoundingClientRect();
    const max=Math.max(160,rect.height-310);
    const next=Math.max(160,Math.min(max,value));
    root.style.setProperty("--h-video",next+"px");
    el.setAttribute("aria-valuemax",Math.round(max));
    el.setAttribute("aria-valuenow",Math.round(next));
  }
  function persist(){store.set("hVideo",Math.round(current()));}
  el.addEventListener("pointerdown",e=>{
    if(e.button!==0)return;
    e.preventDefault(); pointerId=e.pointerId; el.setPointerCapture(pointerId); el.classList.add("drag");
  });
  el.addEventListener("pointermove",e=>{
    if(e.pointerId!==pointerId)return;
    const rect=$(".center-stack").getBoundingClientRect();
    setValue(e.clientY-rect.top);
  });
  function finish(e){
    if(e.pointerId!==pointerId)return;
    if(el.hasPointerCapture(pointerId))el.releasePointerCapture(pointerId);
    pointerId=null; el.classList.remove("drag"); persist();
  }
  el.addEventListener("pointerup",finish); el.addEventListener("pointercancel",finish);
  el.addEventListener("keydown",e=>{
    if(e.key!=="ArrowUp"&&e.key!=="ArrowDown")return;
    e.preventDefault(); setValue(current()+(e.key==="ArrowDown"?10:-10)); persist();
  });
  el.setAttribute("aria-valuenow",Math.round(current()));
})();

/* ---- 设置面板 ---- */
let settingsReturnFocus=null;
let hoverTip=null;   // 只有真正悬停的提示才算展开；不能用 :hover 查询，避免误吞 Esc
/* ---- 设置分类 tabs：roving tabindex + hidden 面板同步（不依赖具体分类文案） ---- */
const SETTINGS_TAB_PREFIX="settingsTab-";
const SETTINGS_SECTION_PREFIX="settingsSection-";
let settingsActiveTabId="";
function settingsTabs(){
  return [...document.querySelectorAll("#settings [role='tab']")]
    .filter(tab=>String(tab.id||"").indexOf(SETTINGS_TAB_PREFIX)===0);
}
function settingsTabPanel(tab){
  if(!tab)return null;
  const controls=tab.getAttribute("aria-controls");
  if(controls)return $("#"+controls);
  const key=String(tab.id||"").slice(SETTINGS_TAB_PREFIX.length);
  return key?$("#"+SETTINGS_SECTION_PREFIX+key):null;
}
function activateSettingsTab(tab,opts={}){
  const tabs=settingsTabs(); if(!tabs.length)return null;
  const target=tab&&tabs.includes(tab)?tab:
    tabs.find(item=>item.id===settingsActiveTabId)||
    tabs.find(item=>item.getAttribute("aria-selected")==="true")||tabs[0];
  // 用户切换分类时回到右侧内容顶部，避免从长页面中部开始浏览新分类
  if(target.id!==settingsActiveTabId){
    const panels=$("#settingsPanels"); if(panels)panels.scrollTop=0;
    const host=$("#settings"); if(host)host.scrollTop=0;
  }
  settingsActiveTabId=target.id;
  tabs.forEach(item=>{
    const on=item===target;
    item.classList.toggle("on",on);
    item.classList.toggle("active",on);
    item.setAttribute("aria-selected",String(on));
    item.tabIndex=on?0:-1;
    const panel=settingsTabPanel(item);
    if(panel)panel.hidden=!on;
  });
  syncSettingsSaveBarVisibility();
  if(opts.focus)target.focus({preventScroll:true});
  return target;
}
function syncSettingsSaveBarVisibility(){
  const bar=document.querySelector("#settings .set-sticky");
  if(!bar)return;
  const noSaveTab=settingsActiveTabId==="settingsTab-account"||settingsActiveTabId==="settingsTab-platforms";
  bar.hidden=noSaveTab&&!settingsDirty;
}
function initSettingsTabs(){
  const tabs=settingsTabs(); if(!tabs.length)return;
  activateSettingsTab(tabs.find(item=>item.getAttribute("aria-selected")==="true")||tabs[0]);
}
function settingsTabKeydown(e){
  const tab=e.target&&e.target.closest?e.target.closest('[role="tab"]'):null;
  if(!tab||String(tab.id||"").indexOf(SETTINGS_TAB_PREFIX)!==0)return;
  const tabs=settingsTabs(), index=tabs.indexOf(tab);
  if(index<0)return;
  let next=null;
  if(e.key==="ArrowRight"||e.key==="ArrowDown")next=tabs[(index+1)%tabs.length];
  else if(e.key==="ArrowLeft"||e.key==="ArrowUp")next=tabs[(index-1+tabs.length)%tabs.length];
  else if(e.key==="Home")next=tabs[0];
  else if(e.key==="End")next=tabs[tabs.length-1];
  if(!next)return;
  e.preventDefault();
  activateSettingsTab(next,{focus:true});
}
initSettingsTabs();
$("#settings").addEventListener("keydown",settingsTabKeydown);
$("#settings").addEventListener("click",e=>{
  const tab=e.target&&e.target.closest?e.target.closest('[role="tab"]'):null;
  if(tab&&String(tab.id||"").indexOf(SETTINGS_TAB_PREFIX)===0)activateSettingsTab(tab,{focus:true});
});
/* ---- 设置草稿 dirty：只比较会进入 PUT /api/settings 的字段；测试连接/模型列表不清除 ---- */
const DOWNLOAD_QUALITY_VALUES=["480p","720p","1080p","1080p60","4k"];
function normalizeDownloadQuality(value){
  const text=String(value||"").trim().toLowerCase();
  return DOWNLOAD_QUALITY_VALUES.includes(text)?text:"720p";
}
const ASR_DEVICE_VALUES=["auto","cpu","cuda"];
function normalizeAsrDevice(value){
  const text=String(value||"").trim().toLowerCase();
  return ASR_DEVICE_VALUES.includes(text)?text:"auto";
}
const SETTINGS_DRAFT_FIELDS=[
  "#taskPreset","#taskAsr","#taskOcr","#taskVision","#taskDiarization",
  "#setWeb","#setSearchProvider","#setSearchKey","#setAutoSummary","#setSpeakerAutoName","#setTokenBudget",
  "#setDownloadQuality",
  "#setProvider","#setModel","#setBase","#setKey",
  "#setAsrBackend","#setAsrDevice","#setAsrLanguage","#setAsrKey","#setVisionProvider","#setVisionBase","#setVisionModel",
  "#setVisionKey","#setOcrDedup","#setOcrScene","#setTranslateLang","#setAutoTranslate","#setAutoSubs",
  "#setSubsFontSize","#setSubsFontSizeFullscreen","#setSubsBgOpacity",
  "#setAutoUpdate"
];
let settingsDirty=false, settingsBaseline="";
function settingsDraftSignature(){
  return SETTINGS_DRAFT_FIELDS.map(selector=>{
    const el=$(selector);
    if(!el)return selector+"=";
    const checkbox=el.type==="checkbox"||el.getAttribute("type")==="checkbox";
    const value=checkbox?String(!!el.checked):String(el.value);
    return selector+"="+value;
  }).join("\u0000");
}
function updateSettingsSaveLabel(){
  const btn=$("#setSave"); if(!btn)return;
  btn.textContent=settingsDirty?"保存设置（有未保存修改）":"保存设置";
  btn.dataset.dirty=settingsDirty?"1":"0";
  syncSettingsSaveBarVisibility();
  if(typeof updateSettingsSectionBadges==="function")updateSettingsSectionBadges();
}
function markSettingsClean(){
  settingsBaseline=settingsDraftSignature();
  settingsDirty=false;
  updateSettingsSaveLabel();
}
function refreshSettingsDirty(){
  settingsDirty=settingsDraftSignature()!==settingsBaseline;
  updateSettingsSaveLabel();
}
SETTINGS_DRAFT_FIELDS.forEach(selector=>{
  const el=$(selector); if(!el)return;
  el.addEventListener("input",refreshSettingsDirty);
  el.addEventListener("change",refreshSettingsDirty);
});
$("#settings").addEventListener("input",refreshSettingsDirty);
$("#settings").addEventListener("change",refreshSettingsDirty);
function syncRangeControl(input,ariaText){
  if(!input)return;
  const min=Number(input.min)||0, max=Number(input.max)||100, value=Number(input.value)||0;
  const percent=max>min?Math.max(0,Math.min(100,(value-min)/(max-min)*100)):0;
  input.style.setProperty("--slider-progress",percent+"%");
  input.setAttribute("aria-valuetext",ariaText||String(input.value));
}
document.querySelectorAll('input[type="range"]').forEach(input=>{
  syncRangeControl(input);
  input.addEventListener("input",()=>syncRangeControl(input));
});
const subsOpacityInput=$("#setSubsBgOpacity");
if(subsOpacityInput)subsOpacityInput.addEventListener("input",()=>{
  const value=Math.max(0,Math.min(100,Math.round(Number(subsOpacityInput.value)||0)));
  const label=$("#setSubsBgOpacityValue");
  if(label)label.textContent=value+"%";
  syncRangeControl(subsOpacityInput,value+"%");
});
updateSettingsSaveLabel();
function settingsFocusables(){
  const panel=$("#settings"); if(!panel)return [];
  return [...panel.querySelectorAll(
    'button:not([disabled]),a[href],summary,input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])'
  )].filter(el=>!el.hidden &&
    (typeof el.getClientRects!=="function" || el.getClientRects().length>0));
}
function trapSettingsFocus(e){
  if(e.key!=="Tab")return;
  const panel=$("#settings");
  if(!panel||!panel.classList.contains("show"))return;
  // 原生模态框自己管理焦点，设置面板不得把 Tab 抢回背景。
  if(document.querySelector&&document.querySelector("dialog[open]"))return;
  const items=settingsFocusables();
  if(!items.length)return;
  const first=items[0], last=items[items.length-1];
  if(e.shiftKey&&document.activeElement===first){
    e.preventDefault(); last.focus();
  }else if(!e.shiftKey&&document.activeElement===last){
    e.preventDefault(); first.focus();
  }
}
// 设置面板是模态区域：打开时把页头、横幅与主内容设为 inert，
// 键盘/读屏不会落到被面板遮住的背景控件上；关闭时恢复。
const SETTINGS_BG_SELECTOR="header.glass-nav, #banner, main";
function setSettingsBackgroundInert(on){
  document.querySelectorAll(SETTINGS_BG_SELECTOR).forEach(el=>{
    if(on){ el.setAttribute("inert",""); el.setAttribute("aria-hidden","true"); }
    else { el.removeAttribute("inert"); el.removeAttribute("aria-hidden"); }
  });
}
function setSettingsOpen(open,restoreFocus=true){
  const panel=$("#settings"), trigger=$("#settingsBtn");
  const wasOpen=panel.classList.contains("show");
  if(open&&!wasOpen) settingsReturnFocus=document.activeElement;
  if(open)setSettingsBackgroundInert(true);
  panel.classList.toggle("show",open);
  trigger.setAttribute("aria-expanded",String(open));
  if(open){
    document.addEventListener("keydown",trapSettingsFocus);
    // 打开设置先把焦点放到当前分类 tab；没有 tabs 的旧页面退回服务商控件
    const tab=activateSettingsTab(null,{focus:true});
    if(!tab){ const fallback=$("#setProvider"); if(fallback)fallback.focus(); }
    if(!searchProvidersLoaded)loadSearchProviders();
    if(!envLoaded)loadEnvironment();
    if(!storageLoaded)loadStorage();
    if(!diaLoaded)loadDiarizationStatus();
    if(typeof loadLocalWhisperStatus==="function")loadLocalWhisperStatus();
    loadAppUpdate(false);
    if(!biliStatus)loadBiliStatus();
    if(!cliUpdatesLoaded)loadCliUpdates();
  }else{
    if(wasOpen&&settingsDirty)
      toast("你有未保存的设置修改，再次打开设置后可继续保存","warn");
    setSettingsBackgroundInert(false);
    document.removeEventListener("keydown",trapSettingsFocus);
    const target=settingsReturnFocus; settingsReturnFocus=null;
    if(restoreFocus){
      const focusTarget=target&&target.focus&&target!==document.body?target:trigger;
      try{ focusTarget.focus(); }
      catch(e){ trigger.focus(); }
    }
  }
}
$("#settingsBtn").onclick=()=>setSettingsOpen(!$("#settings").classList.contains("show"));
$("#settingsClose").onclick=()=>setSettingsOpen(false);
const sponsorTierEls=[...document.querySelectorAll(".sponsor-tiers .tier")];
sponsorTierEls.forEach((el,idx)=>{
  el.onclick=()=>{ if(sponsorAcknowledged)return; sponsorTier=el.dataset.amount; renderSponsorFlow(); };
  el.addEventListener("keydown",e=>{
    if(sponsorAcknowledged)return;
    if(e.key!=="ArrowLeft"&&e.key!=="ArrowRight"&&e.key!=="ArrowUp"&&e.key!=="ArrowDown")return;
    e.preventDefault();
    const delta=(e.key==="ArrowRight"||e.key==="ArrowDown")?1:-1;
    const next=sponsorTierEls[(idx+delta+sponsorTierEls.length)%sponsorTierEls.length];
    if(next){ sponsorTier=next.dataset.amount; renderSponsorFlow(); next.focus(); }
  });
});
$("#sponsorConfirm").onclick=()=>{
  if(sponsorTier===null)sponsorTier=DEFAULT_SPONSOR_TIER;
  store.set("sponsorTier",String(sponsorTier));
  store.set("sponsorAcknowledged","1");
  sponsorAcknowledged=true;
  applySponsorState();
  const hint=$("#sponsorHint"); if(hint)hint.textContent="已在本机记录赞助标记，所有功能始终可用。";
  toast("已记录你的赞助，所有功能不受影响","ok");
};
$("#sponsorReset").onclick=()=>{
  store.remove("sponsorTier");
  store.remove("sponsorAcknowledged");
  sponsorTier=DEFAULT_SPONSOR_TIER;
  sponsorAcknowledged=false;
  applySponsorState();
  const hint=$("#sponsorHint"); if(hint)hint.textContent="已撤回本机赞助记录，所有功能始终可用。";
  toast("已撤回本机赞助记录，所有功能不受影响","ok");
};
if($("#openExtensionStore"))$("#openExtensionStore").onclick=async e=>{
  // 桌面壳（WebView2）或想优先唤起 Edge 时走后端打开系统浏览器；普通浏览器直接新标签打开商店页。
  if(typeof window!=="undefined"&&window.pywebview){
    e.preventDefault();
    try{
      const r=await api("/api/system/open-extension-store",{method:"POST"});
      if(r&&r.ok){ toast("已在浏览器打开 Microsoft Edge 官方插件商店","ok"); return; }
    }catch(_err){}
    window.open($("#openExtensionStore").href,"_blank","noopener,noreferrer");
  }
};
$("#setExtensionToken").onclick=async()=>{
  try{
    const result=await api("/api/settings/extension-token",{method:"POST"});
    $("#extensionPairField").hidden=false;
    $("#extensionPairCode").value=result.token;
    $("#extensionPairCode").focus();$("#extensionPairCode").select();
    toast("插件配对码仅本次显示；生成新码会使旧插件配对失效","ok");
  }catch(e){toast("生成插件配对码失败："+e.message,"warn");}
};
if($("#extensionPairCopy"))$("#extensionPairCopy").onclick=()=>{
  const code=$("#extensionPairCode")?$("#extensionPairCode").value:"";
  if(!code){ toast("请先生成插件配对码","warn"); return; }
  copyTextToClipboard(code,"插件配对码");
};
document.addEventListener("click",e=>{
  const panel=$("#settings");
  // 设置上方弹出的原生模态对话框不属于“点击设置外部”，不能顺手关掉设置。
  if(e.target&&e.target.closest&&e.target.closest("dialog"))return;
  // 账号动作在处理过程中会重建按钮（innerHTML）；事件继续冒泡到 document 时
  // target 已脱离 DOM。浏览器不会因此把点击改判为“设置外部”，这里必须同样忽略，
  // 否则“一键安装”会在启动安装后顺手关闭设置页。
  if(e.target&&typeof document.body.contains==="function"&&!document.body.contains(e.target))return;
  if(e.target&&e.target.closest&&e.target.closest("[data-account-action]"))return;
  if(panel.classList.contains("show") && !panel.contains(e.target) && !e.target.closest("#settingsBtn"))
    setSettingsOpen(false,false);
});
const hintTipEl=$("#hintTooltip");
let hintTipTrigger=null, hintTipPinned=false, hintTipFocused=false;
const HINT_TIP_MARGIN=8, HINT_TIP_GAP=6;
function hintTipText(el){
  return String(el&&(el.getAttribute("data-tip")||el.getAttribute("aria-label"))||"").trim();
}
function hintTipViewport(){
  const doc=document.documentElement||{};
  const vw=Number(typeof window!=="undefined"&&window.innerWidth)||Number(doc.clientWidth)||1024;
  const vh=Number(typeof window!=="undefined"&&window.innerHeight)||Number(doc.clientHeight)||768;
  return {vw,vh};
}
function hintTipSize(){
  const rect=hintTipEl&&hintTipEl.getBoundingClientRect
    ?hintTipEl.getBoundingClientRect():null;
  return {
    width:Number(hintTipEl&&hintTipEl.offsetWidth)||Number(rect&&rect.width)||220,
    height:Number(hintTipEl&&hintTipEl.offsetHeight)||Number(rect&&rect.height)||80
  };
}
// 固定浮层按 trigger 与视口双向翻转：先优先下方/左对齐，越界则翻到上方/右对齐，最后 clamp。
function positionHintTip(){
  if(!hintTipTrigger||!hintTipEl||hintTipEl.hidden)return;
  const triggerRect=hintTipTrigger.getBoundingClientRect();
  const {width,height}=hintTipSize();
  const {vw,vh}=hintTipViewport();
  const margin=HINT_TIP_MARGIN, gap=HINT_TIP_GAP;
  let left=Number(triggerRect.left)||0;
  if(left+width>vw-margin)left=(Number(triggerRect.right)||left)-width;
  left=Math.min(Math.max(margin,left),Math.max(margin,vw-width-margin));
  let top=(Number(triggerRect.bottom)||0)+gap;
  let placement="below";
  // 触发元素声明 data-tip-place="above"（如播放器进度条上的章节标记）时优先显示在上方，空间不足再回到下方
  const preferAbove=!!(hintTipTrigger.getAttribute&&hintTipTrigger.getAttribute("data-tip-place")==="above");
  if(preferAbove){
    const above=(Number(triggerRect.top)||0)-gap-height;
    if(above>=margin){ top=above; placement="above"; }
  }
  if(placement==="below"&&top+height>vh-margin){
    const above=(Number(triggerRect.top)||0)-gap-height;
    if(above>=margin){ top=above; placement="above"; }
    else{
      const belowRoom=vh-(Number(triggerRect.bottom)||0)-gap-margin;
      const aboveRoom=(Number(triggerRect.top)||0)-gap-margin;
      placement=belowRoom>=aboveRoom?"below":"above";
      top=placement==="below"?(Number(triggerRect.bottom)||0)+gap
        :(Number(triggerRect.top)||0)-gap-height;
      top=Math.min(Math.max(margin,top),Math.max(margin,vh-height-margin));
    }
  }
  hintTipEl.style.left=Math.round(left)+"px";
  hintTipEl.style.top=Math.round(top)+"px";
  if(hintTipEl.setAttribute)hintTipEl.setAttribute("data-placement",placement);
}
function mountHintTip(trigger){
  if(!hintTipEl||!trigger)return;
  // 支持 Popover 时浮层留在 body 的 top layer；不支持时把 fixed 兜底挪进 dialog，避免被 modal 盖住。
  const host=typeof hintTipEl.showPopover==="function"
    ?document.body
    :((trigger.closest&&trigger.closest("dialog[open]"))||document.body);
  if(hintTipEl.parentNode!==host){
    if(hintTipEl.parentNode&&hintTipEl.parentNode.removeChild)
      hintTipEl.parentNode.removeChild(hintTipEl);
    host.appendChild(hintTipEl);
  }
}
function showHintTip(trigger){
  if(!hintTipEl||!trigger)return;
  const text=hintTipText(trigger);
  if(!text){ hideHintTip(); return; }
  if(hintTipTrigger&&hintTipTrigger!==trigger)
    hintTipTrigger.removeAttribute("aria-describedby");
  mountHintTip(trigger);
  hintTipTrigger=trigger;
  const richTitle=trigger.getAttribute&&trigger.getAttribute("data-tip-title");
  if(richTitle&&typeof document.createElement==="function"){
    // 两段式内容（章节标记使用）：标题一行，正文最多 4 行，超出以省略号截断
    hintTipEl.textContent="";
    const title=document.createElement("b");title.className="tip-title";title.textContent=richTitle;
    const body=document.createElement("p");body.className="tip-body";body.textContent=trigger.getAttribute("data-tip-body")||"";
    hintTipEl.append(title,body);
  }else hintTipEl.textContent=text;
  hintTipEl.hidden=false;
  hintTipEl.style.display="block";   // Popover 不可用或被拒绝时仍保留 fixed 兜底
  trigger.setAttribute("aria-describedby",hintTipEl.id);
  // 支持 Popover 的浏览器把浮层放进 top layer，模态对话框内也不会被裁剪。
  try{
    if(typeof hintTipEl.showPopover==="function"&&
       (!hintTipEl.matches||!hintTipEl.matches(":popover-open")))
      hintTipEl.showPopover();
  }catch(e){}
  positionHintTip();
  if(typeof requestAnimationFrame==="function")requestAnimationFrame(positionHintTip);
}
function hideHintTip(){
  if(hintTipEl){
    try{ if(typeof hintTipEl.hidePopover==="function")hintTipEl.hidePopover(); }
    catch(e){}
    hintTipEl.hidden=true;
    hintTipEl.textContent="";
    hintTipEl.style.display="";
    hintTipEl.removeAttribute("data-placement");
  }
  if(hintTipTrigger){
    hintTipTrigger.removeAttribute("aria-describedby");
    hintTipTrigger.classList.remove("tip-open");
  }
  hintTipPinned=false;
  hintTipTrigger=null;
}
function hintTipIsOpen(){
  return !!(hintTipEl&&!hintTipEl.hidden&&hintTipTrigger);
}
function repositionVisibleHintTip(){
  if(!hintTipIsOpen())return;
  const rect=hintTipTrigger.getBoundingClientRect();
  const {vw,vh}=hintTipViewport();
  if(rect.bottom<0||rect.top>vh||rect.right<0||rect.left>vw){ hideHintTip(); return; }
  positionHintTip();
}
function expandedHintIcon(){
  const active=document.activeElement;
  const isHint=el=>!!(el&&el.classList&&el.classList.contains("hint-icon"));
  const dismissed=el=>!!(el&&el.classList&&el.classList.contains("tip-dismissed"));
  if(isHint(active)) return dismissed(active)?null:active;
  if(hintTipTrigger&&!dismissed(hintTipTrigger)) return hintTipTrigger;
  const open=document.querySelector(".hint-icon.tip-open");
  if(open&&!dismissed(open)) return open;
  if(hoverTip&&!dismissed(hoverTip)) return hoverTip;
  return null;
}
document.addEventListener("keydown",e=>{
  if(e.key!=="Escape")return;
  const openTip=expandedHintIcon();
  if(openTip){
    if(e.preventDefault)e.preventDefault();
    openTip.classList.remove("tip-open");openTip.classList.add("tip-dismissed");
    hintTipPinned=false; hintTipFocused=false;
    hideHintTip();
    // 焦点留在原控件：blur 会把焦点丢到 body，下一次 Esc 也无法继续关设置
    return;
  }
  // 原生对话框自己处理 Esc；不能顺手把背后的设置也关掉。
  if(document.querySelector&&document.querySelector("dialog[open]"))return;
  if($("#settings").classList.contains("show")) setSettingsOpen(false);
});
document.querySelectorAll(".hint-icon").forEach(button=>{
  button.addEventListener("mouseenter",()=>{
    hoverTip=button; button.classList.remove("tip-dismissed");
    if(hintTipTrigger&&hintTipTrigger!==button){
      hintTipPinned=false; hintTipTrigger.classList.remove("tip-open");
    }
    showHintTip(button);
  });
  button.addEventListener("mouseleave",()=>{
    if(hoverTip===button)hoverTip=null;
    if(hintTipTrigger===button&&!hintTipPinned&&!hintTipFocused)hideHintTip();
  });
  button.addEventListener("focus",()=>{
    if(button.classList.contains("tip-dismissed"))return;
    hintTipFocused=true;
    if(hintTipTrigger&&hintTipTrigger!==button){
      hintTipPinned=false; hintTipTrigger.classList.remove("tip-open");
    }
    showHintTip(button);
  });
  button.addEventListener("blur",()=>{
    hintTipFocused=false;
    button.classList.remove("tip-dismissed");   // 键盘移开后再次聚焦应能重新展开
    if(hintTipTrigger===button&&!hintTipPinned)hideHintTip();
  });
  button.onclick=e=>{
    e.stopPropagation();
    const same=hintTipTrigger===button&&hintTipPinned&&hintTipIsOpen();
    if(same){
      hintTipPinned=false; button.classList.remove("tip-open"); hideHintTip(); return;
    }
    document.querySelectorAll(".hint-icon.tip-open").forEach(el=>el.classList.remove("tip-open"));
    button.classList.remove("tip-dismissed");
    button.classList.add("tip-open");
    hintTipPinned=true; hintTipFocused=true;
    showHintTip(button);
  };
});
document.addEventListener("click",e=>{
  if(e.target&&e.target.closest&&e.target.closest(".hint-icon"))return;
  document.querySelectorAll(".hint-icon.tip-open").forEach(el=>el.classList.remove("tip-open"));
  if(hintTipIsOpen()){ hintTipPinned=false; hintTipFocused=false; hideHintTip(); }
});
if(document&&document.addEventListener){
  document.addEventListener("scroll",repositionVisibleHintTip,true);
  document.addEventListener("resize",repositionVisibleHintTip);
}
if(typeof window!=="undefined"&&window.addEventListener){
  window.addEventListener("resize",repositionVisibleHintTip);
  window.addEventListener("scroll",repositionVisibleHintTip,true);
}
/* ---- 字幕转写引擎说明：只在用户主动切换时弹出，程序化加载静默 ---- */
const ASR_LANGUAGE_STORAGE_KEY="asr_doubao_language";
let asrLanguageSettingSupported=false;
let lastAsrBackend=$("#setAsrBackend")?String($("#setAsrBackend").value||"local"):"local";
let lastReprocessBackend=$("#reprocessBackend")?String($("#reprocessBackend").value||"local"):"local";
const ENGINE_NOTICES={
  doubao:{
    title:"云端字幕转写",
    body:"云端字幕转写会自动将音频压缩为 64kbps MP3 并按静音分片 3 路并发识别，默认支持中文、英文及上海话、闽南语、四川话、陕西话、粤语等方言；其他语种可手动指定或自动识别（25 种语言）。注意：同时开启说话人分离时，为保持说话人编号全局一致会自动退回整段提交，耗时相对更长。"
  },
  local:{
    title:"本地字幕转写",
    body:"本地字幕转写自动识别多语言，无需选择语言，完全在本机离线完成；具备可用 NVIDIA GPU 时自动启用批处理（batch_size=8）大幅提速，否则自动使用 CPU/int8。"
  }
};
function showEngineNotice(backend){
  const info=ENGINE_NOTICES[String(backend||"").toLowerCase()];
  const dialog=$("#engineNoticeDialog");
  if(!info||!dialog)return;
  const title=$("#engineNoticeTitle"), body=$("#engineNoticeBody");
  if(title)title.textContent=info.title;
  if(body)body.textContent=info.body;
  if(!dialog.open)dialog.showModal();
}
function currentAsrLanguage(){
  const select=$("#setAsrLanguage");
  return select?String(select.value||""):"";
}
function setAsrLanguage(value){
  const select=$("#setAsrLanguage"); if(!select)return;
  let raw=String(value===undefined||value===null?"":value);
  if(raw==="__auto__"||raw==="enable_auto_lang")raw="auto";
  const options=[...select.querySelectorAll("option")].map(option=>option.value);
  select.value=options.includes(raw)?raw:"";
}
function summaryDraft(){
  const values={provider:$("#setProvider").value,model:$("#setModel").value.trim(),
    api_base:$("#setBase").value.trim()};
  // 测试连接/获取模型必须带上输入框里的草稿密钥；空白不提交，掩码交给后端识别后回退
  const key=$("#setKey").value.trim(); if(key)values.api_key=key;
  return values;
}
/* ---- 服务商预设与模型选择 ---- */
// 国产服务商优先；/api/providers 不可用时仍保留可用的本地预设
const PROVIDER_PRESETS = [
  {id:"deepseek",label:"DeepSeek",api_base:"https://api.deepseek.com/v1",default_model:"deepseek-v4-pro"},
  {id:"kimi",label:"月之暗面 Kimi（Moonshot）",api_base:"https://api.moonshot.cn/v1",default_model:"kimi-k3.1-pro"},
  {id:"zhipu",label:"智谱 GLM",api_base:"https://open.bigmodel.cn/api/paas/v4",default_model:"glm-4.6"},
  {id:"bailian",label:"阿里百炼（通义千问）",api_base:"https://dashscope.aliyuncs.com/compatible-mode/v1",default_model:"qwen3-max"},
  {id:"siliconflow",label:"硅基流动",api_base:"https://api.siliconflow.cn/v1",default_model:"deepseek-ai/DeepSeek-V3"},
  {id:"minimax",label:"MiniMax",api_base:"https://api.minimax.chat/v1",default_model:"MiniMax-M2"},
  {id:"volcengine",label:"火山方舟",api_base:"https://ark.cn-beijing.volces.com/api/v3",default_model:"doubao-seed-1-6"},
  {id:"qianfan",label:"百度千帆",api_base:"https://qianfan.baidubce.com/v2",default_model:"ernie-4.5-8k-preview"},
  {id:"stepfun",label:"阶跃星辰",api_base:"https://api.stepfun.com/v1",default_model:"step-2-16k"},
  {id:"spark",label:"讯飞星火",api_base:"https://spark-api-open.xf-yun.com/v1",default_model:"generalv3.5"},
  {id:"openai",label:"OpenAI 兼容自定义",api_base:"https://api.openai.com/v1",default_model:"gpt-4.1"}
];
let providerPresets = PROVIDER_PRESETS.slice();
function normalizeProviders(raw){
  let rows=[];
  if(Array.isArray(raw)) rows=raw;
  else if(raw&&Array.isArray(raw.providers)) rows=raw.providers;
  else if(raw&&Array.isArray(raw.items)) rows=raw.items;
  else if(raw&&typeof raw==="object")
    rows=Object.entries(raw).filter(([,v])=>v&&typeof v==="object"&&!Array.isArray(v))
      .map(([id,v])=>Object.assign({id},v));
  return rows.map(row=>{
    if(typeof row==="string") return {id:row,label:row,api_base:"",default_model:"",models:[]};
    if(!row||typeof row!=="object") return null;
    const id=String(row.id||row.value||row.provider||"").trim();
    if(!id) return null;
    return {id,label:String(row.label||row.name||id),
      api_base:String(row.api_base||row.base_url||row.baseURL||""),
      default_model:String(row.default_model||row.model||""),
      models:Array.isArray(row.models)?row.models.map(m=>typeof m==="string"?m:String(m&&(m.id||m.name)||"")).filter(Boolean):[]};
  }).filter(Boolean);
}
function providerPreset(id){
  return providerPresets.find(p=>String(p.id)===String(id))||null;
}
function renderProviderOptions(selected){
  const sel=$("#setProvider"); if(!sel)return;
  const current=selected===undefined?sel.value:String(selected||"");
  const rows=providerPresets.slice();
  if(current&&!rows.some(p=>String(p.id)===current))
    rows.unshift({id:current,label:current,api_base:"",default_model:"",models:[]});
  sel.innerHTML=rows.map(p=>`<option value="${esc(p.id)}">${esc(p.label)}</option>`).join("");
  sel.value=current||(rows[0]&&rows[0].id)||"";
}
function normalizeModelIds(raw){
  let rows=[];
  if(Array.isArray(raw)) rows=raw;
  else if(raw&&Array.isArray(raw.models)) rows=raw.models;
  else if(raw&&Array.isArray(raw.data)) rows=raw.data;
  return rows.map(m=>typeof m==="string"?m:String(m&&(m.id||m.name)||""))
    .map(id=>id.trim()).filter((id,index,all)=>id&&all.indexOf(id)===index);
}
// 模型下拉只展示模型列表接口实际返回的模型；初始化不再注入预设旗舰款。
function updateModelHint(show){
  const hint=$("#setModelHint"); if(hint)hint.hidden=!show;
}
function setModelOptions(models,selected){
  const sel=$("#setModel"); if(!sel)return;
  const current=selected===undefined?String(sel.value||""):String(selected||"");
  const ids=normalizeModelIds(models);
  const options=ids.map(id=>({id,label:id}));
  // 当前配置不在真实列表中时置顶补充并标注，保证接口按顺位返回的顺序原样保留。
  if(current&&!ids.includes(current))
    options.unshift({id:current,label:`${current}（当前配置）`});
  if(!options.length){
    sel.innerHTML=`<option value="" disabled selected>请先获取模型列表</option>`;
    sel.disabled=true;
    updateModelHint(true);
    return;
  }
  sel.innerHTML=options.map(option=>
    `<option value="${esc(option.id)}">${esc(option.label)}</option>`).join("");
  sel.value=current||ids[0]||"";
  sel.disabled=ids.length===0;
  updateModelHint(ids.length===0);
}
function setModelValue(model){
  // 已保存配置只作为“当前配置”占位，不冒充已获取的模型列表。
  setModelOptions([], model);
}
async function loadProviders(){
  try{
    const list=normalizeProviders(await api("/api/providers"));
    if(list.length) providerPresets=list;
  }catch(e){}
  renderProviderOptions();
}
const providersReady=loadProviders();
renderProviderOptions("deepseek");
setModelOptions([],"");
$("#setProvider").addEventListener("change",()=>{
  const preset=providerPreset($("#setProvider").value);
  if(!preset) return;
  if(preset.api_base) $("#setBase").value=preset.api_base;
  // 切换服务商只更新地址；模型列表等用户点击“获取模型列表”后按真实接口展示。
  setModelOptions([],$("#setModel").value);
});
async function withDisabled(selector, task){
  const button=$(selector);
  if(!button||button.disabled) return;   // 连点只发一次请求，避免重复计费
  button.disabled=true;
  try{ await task(); }
  finally{ button.disabled=false; }
}
$("#setModelFetch").onclick=()=>withDisabled("#setModelFetch",async()=>{
  toast("正在获取模型列表…");
  try{
    const values=summaryDraft();
    const key=$("#setKey").value.trim();
    if(key) values.api_key=key;
    const raw=await api("/api/settings/models",{method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({values})});
    if(raw&&raw.ok===false){ toast(String(raw.error||"获取模型列表失败"),"warn"); return; }
    const models=normalizeModelIds(raw);
    if(!models.length){
      setModelOptions([],$("#setModel").value);
      toast("未获取到模型，请检查服务商、API 地址与密钥","warn");
      return;
    }
    setModelOptions(models,$("#setModel").value);
    refreshSettingsDirty();
    toast(`已获取 ${models.length} 个模型`,"ok");
  }catch(e){ toast("获取模型失败："+e.message,"warn"); }
});
function asrDraft(){
  const values={asr_backend:$("#setAsrBackend").value};
  const device=$("#setAsrDevice");
  if(device)values.asr_device=normalizeAsrDevice(device.value);
  if(asrLanguageSettingSupported)values.asr_doubao_language=currentAsrLanguage();
  const key=$("#setAsrKey").value.trim(); if(key)values.asr_doubao_key=key;
  return values;
}
const VISION_PROVIDER_PRESETS={
  qwen:{api_base:"https://dashscope.aliyuncs.com/compatible-mode/v1"},
  openai:{api_base:""}
};
function normalizeVisionProvider(value,base){
  const provider=String(value||"").trim().toLowerCase();
  if(provider==="relay"||provider==="openai")return "openai";
  if(provider==="qwen")return "qwen";
  return String(base||"").includes("dashscope.aliyuncs.com")?"qwen":"openai";
}
function visionModelSupported(model){
  const text=String(model||"").trim().toLowerCase();
  if(!text)return false;
  if(text.includes("gpt-4o")||text.includes("internvl"))return true;
  const tokens=new Set(text.replace(/_/g,"-").split("-").filter(Boolean));
  if(["vl","vision","omni","gemini","claude"].some(token=>tokens.has(token)))return true;
  return [...tokens].some(token=>/^\d+(?:\.\d+)?v$/.test(token));
}
function pickVisionModel(models){
  const ids=normalizeModelIds(models).filter(visionModelSupported);
  for(const preferred of ["qwen3.8-omni-flash","qwen-vl-plus","qwen-vl-max","qwen3-omni-flash"]){
    const found=ids.find(id=>id.toLowerCase()===preferred);
    if(found)return found;
  }
  return ids[0]||"";
}
function syncVisionModelHint(){
  const sel=$("#setVisionModel"), hint=$("#setVisionModelHint");
  if(!sel||!hint)return;
  hint.hidden=false;
  if(sel.disabled){
    hint.textContent="请先获取模型列表：下拉只显示接口返回且支持视觉理解的模型；当前配置会保留到获取成功。";
  }else if(!visionModelSupported(sel.value)){
    hint.textContent="该模型可能不支持视觉理解，请确认它支持图片输入后再保存或测试。";
  }else hint.hidden=true;
}
function setVisionModelOptions(models,selected){
  const sel=$("#setVisionModel"); if(!sel)return;
  const current=selected===undefined?String(sel.value||""):String(selected||"");
  const ids=normalizeModelIds(models).filter(visionModelSupported);
  const options=ids.map(id=>({id,label:id}));
  if(current&&!ids.includes(current))
    options.unshift({id:current,label:`${current}（当前配置）`});
  if(!options.length){
    sel.innerHTML='<option value="" disabled selected>请先获取视觉模型列表</option>';
    sel.disabled=true;
  }else{
    sel.innerHTML=options.map(option=>`<option value="${esc(option.id)}">${esc(option.label)}</option>`).join("");
    sel.value=current||ids[0]||"";
    sel.disabled=false;
  }
  syncVisionModelHint();
}
function visionDraft(){
  const values={vision_provider:normalizeVisionProvider($("#setVisionProvider").value,$("#setVisionBase").value),
    vision_api_base:$("#setVisionBase").value.trim(),
    vision_model:$("#setVisionModel").value.trim()};
  const key=$("#setVisionKey").value.trim(); if(key)values.vision_api_key=key;
  return values;
}
$("#setVisionProvider").addEventListener("change",()=>{
  const provider=normalizeVisionProvider($("#setVisionProvider").value);
  const preset=VISION_PROVIDER_PRESETS[provider];
  if(preset)$("#setVisionBase").value=preset.api_base;
  setVisionModelOptions([],$("#setVisionModel").value);
});
$("#setVisionModel").addEventListener("change",syncVisionModelHint);
$("#setVisionModelFetch").onclick=()=>withDisabled("#setVisionModelFetch",async()=>{
  toast("正在获取视觉模型列表…");
  try{
    const raw=await api("/api/settings/models",{method:"POST",
      headers:{"Content-Type":"application/json"},body:JSON.stringify({values:visionDraft()})});
    if(raw&&raw.ok===false){ toast(String(raw.error||"获取模型列表失败"),"warn"); return; }
    const models=normalizeModelIds(raw).filter(visionModelSupported);
    if(!models.length){
      setVisionModelOptions([],$("#setVisionModel").value);
      toast("未获取到支持视觉理解的模型，请检查服务商、API 地址与密钥","warn");
      return;
    }
    setVisionModelOptions(models,pickVisionModel(models));
    refreshSettingsDirty();
    toast(`已获取 ${models.length} 个视觉模型`,"ok");
  }catch(e){ toast("获取视觉模型失败："+e.message,"warn"); }
});
const TASK_OPTION_KEYS = ["asr_enabled","ocr_enabled","vision_enabled","diarization_enabled"];
// 网页与插件共用 extension/presets.js（经 /presets.js 加载）；这里的 fallback
// 只用于脚本加载失败时保持可用，不再维护第二份可编辑预设表。
const TASK_PRESETS = (typeof VideoPresets === "object" && VideoPresets) ? VideoPresets : {
  asr: {title:"字幕转写", options:{asr_enabled:true, ocr_enabled:false,
    vision_enabled:false, diarization_enabled:false}},
  asr_ocr: {title:"字幕图文", options:{asr_enabled:true, ocr_enabled:true,
    vision_enabled:false, diarization_enabled:false}},
  ocr_vision: {title:"画面理解", options:{asr_enabled:false, ocr_enabled:true,
    vision_enabled:true, diarization_enabled:false}},
  interview: {title:"访谈对话", options:{asr_enabled:true, ocr_enabled:true,
    vision_enabled:false, diarization_enabled:true}},
  full: {title:"全量分析", options:{asr_enabled:true, ocr_enabled:true,
    vision_enabled:true, diarization_enabled:true}},
  custom: {title:"自定义", options:null}
};
function syncTaskOptionInputs(value){
  $("#taskAsr").checked=!!value.asr_enabled;
  $("#taskOcr").checked=!!value.ocr_enabled;
  $("#taskVision").checked=!!value.vision_enabled;
  $("#taskDiarization").checked=!!value.diarization_enabled;
  $("#taskDiarization").disabled=!value.asr_enabled;
}
function taskOptionsFromInputs(){
  return {
    asr_enabled:$("#taskAsr").checked,
    ocr_enabled:$("#taskOcr").checked,
    vision_enabled:$("#taskVision").checked,
    diarization_enabled:$("#taskDiarization").checked
  };
}
function presetForOptions(value){
  for(const [key,preset] of Object.entries(TASK_PRESETS)){
    if(key==="custom"||!preset.options) continue;
    if(TASK_OPTION_KEYS.every(
      k=>!!preset.options[k]===!!value[k])) return key;
  }
  return "custom";
}
function updateTaskOptionSummary(){
  const value=taskOptionsFromInputs();
  $("#taskDiarization").disabled=!value.asr_enabled;
  const enabled=[value.asr_enabled&&"字幕转写",value.ocr_enabled&&"画面文字转写",
    value.vision_enabled&&"画面语义转写",value.diarization_enabled&&"说话人分离"].filter(Boolean);
  const cloudAsr=String($("#setAsrBackend")&&$("#setAsrBackend").value||"local")==="doubao";
  const billed=[value.vision_enabled&&"云端视觉（上限32帧）",
    value.asr_enabled&&cloudAsr&&"云端字幕"].filter(Boolean);
  const costLabel=billed.length?`含云端计费：${billed.join(" + ")}`:"纯本地计算（免费）";
  $("#taskOptionSummary").textContent=`${enabled.join(" · ")||"未选择处理项"}｜${costLabel}`;
}
function applyTaskPreset(key,syncInputs=true){
  if(syncInputs && key!=="custom" && TASK_PRESETS[key])
    syncTaskOptionInputs(TASK_PRESETS[key].options);
  updateTaskOptionSummary();
}
function applyGlobalTaskOptions(s){
  const value={asr_enabled:s.asr_enabled!==false, ocr_enabled:s.ocr_enabled!==false,
    vision_enabled:!!s.vision_enabled, diarization_enabled:!!s.diarization_enabled};
  syncTaskOptionInputs(value);
  $("#taskPreset").value=presetForOptions(value);
  updateTaskOptionSummary();
}
// 翻译三项设置：读取/保存后同步到播放器默认开关；语言变化时丢弃旧目标的缓存译文。
// 默认开关只用于之后打开的新任务；保存时通过 applyLive 把新语言实时应用给当前任务。
function applyTranslateSettings(source,opts={}){
  const s=source||{};
  const target=String(s.translate_target_language!==undefined
    ?s.translate_target_language:($("#setTranslateLang").value||"zh"));
  const translateDefault=s.translate_default_on!==undefined
    ?!!s.translate_default_on:!!$("#setAutoTranslate").checked;
  const subsDefault=s.subs_default_on!==undefined
    ?!!s.subs_default_on:!!$("#setAutoSubs").checked;
  let targetChanged=false;
  if(translateState.target!==target){
    targetChanged=true;
    translateState.target=target;
    translateState.vid=null;translateState.items={};translateState.detected="";
    // 目标语言变了：旧作业的进度不再属于当前视图，停掉轮询，下次打开按新目标重查。
    stopTranslationPoll();
    translateState.translating=false;translateState.progress=null;
    translateState.pendingPoll=false;translateState.loading=false;
    syncTranslateBusy();
  }
  translateState.defaultOn=translateDefault;
  subsState.defaultOn=subsDefault;
  $("#setTranslateLang").value=target;
  $("#setAutoTranslate").checked=translateDefault;
  $("#setAutoSubs").checked=subsDefault;
  // 实时应用：保留当前任务的译文/字幕开关，只按新目标语言重新取译文。
  if(opts.applyLive&&targetChanged&&typeof playerSettingsApply==="function")
    playerSettingsApply({translation:true});
  if(opts.render&&typeof renderPane==="function")renderPane();
}
function applySubsSettings(source,opts={}){
  const s=source||{};
  const rawSize=s.subs_font_size,rawFullscreen=s.subs_font_size_fullscreen,
    rawOpacity=s.subs_bg_opacity;
  const size=(rawSize===undefined||rawSize===null||rawSize==="")
    ?NaN:Number(rawSize);
  const fullscreen=(rawFullscreen===undefined||rawFullscreen===null||rawFullscreen==="")
    ?NaN:Number(rawFullscreen);
  const opacity=(rawOpacity===undefined||rawOpacity===null||rawOpacity==="")
    ?NaN:Number(rawOpacity);
  subsState.fontSize=Number.isFinite(size)
    ?Math.max(12,Math.min(28,Math.round(size))):SUBS_DEFAULT_FONT_SIZE;
  subsState.fullscreenFontSize=Number.isFinite(fullscreen)
    ?Math.max(12,Math.min(48,Math.round(fullscreen))):SUBS_DEFAULT_FULLSCREEN_FONT_SIZE;
  subsState.bgOpacity=Number.isFinite(opacity)
    ?Math.max(0,Math.min(100,Math.round(opacity))):SUBS_DEFAULT_BG_OPACITY;
  const fontInput=$("#setSubsFontSize");
  if(fontInput)fontInput.value=String(subsState.fontSize);
  const fullscreenInput=$("#setSubsFontSizeFullscreen");
  if(fullscreenInput)fullscreenInput.value=String(subsState.fullscreenFontSize);
  const opacityInput=$("#setSubsBgOpacity");
  if(opacityInput)opacityInput.value=String(subsState.bgOpacity);
  const opacityValue=$("#setSubsBgOpacityValue");
  if(opacityValue)opacityValue.textContent=subsState.bgOpacity+"%";
  syncRangeControl(opacityInput,subsState.bgOpacity+"%");
  // 实时应用：字号/不透明度立即作用到当前已打开的字幕，不改变开关状态。
  if(opts.applyLive&&typeof playerSettingsApply==="function")
    playerSettingsApply({subs:true});
}
function syncSecretHints(s){
  if(!s||typeof s!=="object")return;
  const reentry=new Set(Array.isArray(s.secret_reentry_required)?s.secret_reentry_required:[]);
  const apply=(settingKey, hintSel, statusSel, emptyTip, presentPrefix)=>{
    const val=s[settingKey];
    const needsReentry=reentry.has(settingKey);
    const hint=$(hintSel), badge=$(statusSel);
    if(needsReentry){
      if(hint)hint.dataset.tip="旧密钥无法解密（可能更换了系统用户或目录），请重新填写并保存";
      if(badge){ badge.textContent="⚠ 需重新填写"; badge.className="key-status warn"; }
      return;
    }
    if(val){
      if(hint)hint.dataset.tip=presentPrefix+val;
      if(badge){ badge.textContent=`已配置 ${val}`; badge.className="key-status ok"; }
    }else{
      if(hint)hint.dataset.tip=emptyTip;
      if(badge){ badge.textContent="未配置"; badge.className="key-status"; }
    }
  };
  apply("api_key","#keyHint","#keyStatus","未配置密钥，总结将失败","当前密钥：");
  apply("asr_doubao_key","#asrKeyHint","#asrKeyStatus","未配置豆包密钥，云端字幕转写不可用","当前密钥：");
  apply("vision_api_key","#visionKeyHint","#visionKeyStatus","未配置画面语义模型密钥","当前密钥：");
  apply("search_api_key","#searchKeyHint","#searchKeyStatus","未配置搜索 API 密钥","当前密钥：");
  if(reentry.size)toast("检测到部分已保存密钥无法解密，请在设置中重新填写","warn");
}
function updateSettingsSectionBadges(){
  const sumBadge=$("#settingsBadgeSummary");
  if(sumBadge){
    const prov=$("#setProvider")&&$("#setProvider").selectedOptions&&$("#setProvider").selectedOptions[0]
      ?$("#setProvider").selectedOptions[0].textContent:($("#setProvider")?$("#setProvider").value:"");
    const hasKey=!!(lastLoadedSettings&&lastLoadedSettings.api_key);
    sumBadge.textContent=[prov,hasKey?"已配密钥":"未配密钥"].filter(Boolean).join(" · ");
  }
  const asrBadge=$("#settingsBadgeAsr");
  if(asrBadge){
    const bk=String($("#setAsrBackend")&&$("#setAsrBackend").value||"local");
    const dev=String($("#setAsrDevice")&&$("#setAsrDevice").value||"auto");
    const devTxt=dev==="cuda"?"GPU强制":dev==="cpu"?"CPU":"自动";
    asrBadge.textContent=bk==="doubao"?"云端豆包":`本地 · ${devTxt}`;
  }
  const visBadge=$("#settingsBadgeVisual");
  if(visBadge){
    const ocrSub=$("#ocrRuntimeSub")?$("#ocrRuntimeSub").dataset.device||"":"";
    const visOn=!!($("#taskVision")&&$("#taskVision").checked);
    visBadge.textContent=[ocrSub?`OCR ${ocrSub}`:"RapidOCR",visOn?"语义已启":"语义待启用"].join(" · ");
  }
  const webBadge=$("#settingsBadgeWeb");
  if(webBadge)webBadge.textContent=($("#setWeb")&&$("#setWeb").checked)?"已开启":"已关闭";
}
function openActionConfirm(title, message, okLabel, onConfirm){
  if(typeof accountConfirmOpen==="function"){
    accountConfirmOpen(title,message,okLabel||"确认").then(ok=>{ if(ok)onConfirm(); });
    return;
  }
  onConfirm();
}
async function loadSettings(){
  const saveBtn=$("#setSave");
  settingsLoaded=false;
  if(saveBtn) saveBtn.disabled=true;
  try{
    const [s]=await Promise.all([api("/api/settings"),providersReady]);
    lastLoadedSettings=Object.assign({},s);
    renderProviderOptions(s.provider||"deepseek");
    setModelValue(s.model||"");
    $("#setBase").value=s.api_base||"";
    $("#setWeb").checked=!!s.web_search;
    updateSearchBox();
    renderSearchProviderOptions(s.search_provider||"");
    $("#setSearchKey").value="";
    $("#setAutoSummary").checked=s.auto_summarize_enabled!==false;
    $("#setSpeakerAutoName").checked=!!s.speaker_auto_name_enabled;
    $("#setAutoUpdate").checked=!!s.auto_update_enabled;
    const budget=Number(s.token_budget_per_task);
    $("#setTokenBudget").value=Number.isFinite(budget)&&budget>0?Math.round(budget):0;
    $("#setDownloadQuality").value=normalizeDownloadQuality(s.download_quality);
    if($("#setDownloadProxy"))$("#setDownloadProxy").value=String(s.download_proxy||"");
    if($("#setDownloadCookiesBrowser"))$("#setDownloadCookiesBrowser").value=String(s.download_cookies_browser||"");
    $("#setOcrDedup").checked=!!s.ocr_dedup_phash;
    $("#setOcrScene").checked=!!s.ocr_scene_detect;
    applyTranslateSettings(s);
    applySubsSettings(s);
    autoSummaryEnabled=s.auto_summarize_enabled!==false;
    lastLocalDir=s.last_local_dir||"";
    renderLastDir();
    applyGlobalTaskOptions(s);
    $("#setVisionProvider").value=normalizeVisionProvider(s.vision_provider,s.vision_api_base);
    $("#setVisionBase").value=s.vision_api_base||"";
    setVisionModelOptions([],s.vision_model||"qwen3.8-omni-flash");
    // ASR 配置（step44：无云开关/回退开关，引擎选择 + Key + 进阶词表）
    $("#setAsrBackend").value=s.asr_backend||"local";
    lastAsrBackend=String($("#setAsrBackend").value||"local");
    $("#setAsrDevice").value=normalizeAsrDevice(s.asr_device);
    asrLanguageSettingSupported=Object.prototype.hasOwnProperty.call(s,"asr_doubao_language");
    setAsrLanguage(asrLanguageSettingSupported
      ?s.asr_doubao_language:store.get(ASR_LANGUAGE_STORAGE_KEY));
    syncSecretHints(s);
    updateAsrCloudBox();
    updateTaskOptionSummary();
    updateSettingsSectionBadges();
    applySponsorState();
    settingsLoaded=true;
    if(saveBtn) saveBtn.disabled=false;
    markSettingsClean();
  }catch(e){
    settingsLoaded=false;
    if(saveBtn) saveBtn.disabled=true;
    updateSettingsSaveLabel();
    toast("读取设置失败，请刷新页面后重试："+(e.message||"未知错误"),"warn");
  }
}
// 选中本地引擎时隐藏豆包配置与语言选择，避免误操作云端参数
function updateAsrCloudBox(){
  const box=$("#asrCloudBox"); if(!box) return;
  box.hidden=$("#setAsrBackend").value!=="doubao";
  const language=$("#asrLanguageField");
  if(language)language.hidden=box.hidden;
  const languageSelect=$("#setAsrLanguage");
  if(languageSelect)languageSelect.hidden=box.hidden;
}
$("#setAsrBackend").addEventListener("change",()=>{
  const next=String($("#setAsrBackend").value||"local");
  updateAsrCloudBox();
  if(next!==lastAsrBackend)showEngineNotice(next);
  lastAsrBackend=next;
});
if($("#setAsrLanguage"))
  $("#setAsrLanguage").addEventListener("change",()=>{
    store.set(ASR_LANGUAGE_STORAGE_KEY,currentAsrLanguage());
    refreshSettingsDirty();
  });
if($("#engineNoticeClose"))
  $("#engineNoticeClose").onclick=()=>$("#engineNoticeDialog").close();
if($("#reprocessBackend"))
  $("#reprocessBackend").addEventListener("change",()=>{
    const next=String($("#reprocessBackend").value||"local");
    if(next!==lastReprocessBackend)showEngineNotice(next);
    lastReprocessBackend=next;
  });
$("#setSave").onclick=async()=>{
  if(!settingsLoaded){ toast("设置尚未读取成功，请刷新页面后重试","warn"); return; }
  const options=taskOptionsFromInputs();
  if(!options.asr_enabled&&!options.ocr_enabled&&!options.vision_enabled){
    toast("保存失败：字幕转写、画面文字转写和画面语义转写不能同时关闭","warn");
    return;
  }
  if(options.diarization_enabled&&!options.asr_enabled){
    toast("保存失败：开启说话人分离前，请先开启字幕转写","warn");
    return;
  }
  const subsFontValue=$("#setSubsFontSize").value;
  const subsFullscreenValue=$("#setSubsFontSizeFullscreen").value;
  const subsBgValue=$("#setSubsBgOpacity").value;
  const subsFontRaw=subsFontValue===""?NaN:Number(subsFontValue);
  const subsFullscreenRaw=subsFullscreenValue===""?NaN:Number(subsFullscreenValue);
  const subsBgRaw=subsBgValue===""?NaN:Number(subsBgValue);
  const values={...summaryDraft(),...asrDraft(),task_preset:presetForOptions(options),
    web_search:$("#setWeb").checked,...options,
    search_provider:"deepseek",
    auto_summarize_enabled:$("#setAutoSummary").checked,
    speaker_auto_name_enabled:$("#setSpeakerAutoName").checked,
    auto_update_enabled:$("#setAutoUpdate").checked,
    translate_target_language:$("#setTranslateLang").value,
    translate_default_on:$("#setAutoTranslate").checked,
    subs_default_on:$("#setAutoSubs").checked,
    subs_font_size:Number.isFinite(subsFontRaw)
      ?Math.max(12,Math.min(28,Math.round(subsFontRaw))):SUBS_DEFAULT_FONT_SIZE,
    subs_font_size_fullscreen:Number.isFinite(subsFullscreenRaw)
      ?Math.max(12,Math.min(48,Math.round(subsFullscreenRaw))):SUBS_DEFAULT_FULLSCREEN_FONT_SIZE,
    subs_bg_opacity:Number.isFinite(subsBgRaw)
      ?Math.max(0,Math.min(100,Math.round(subsBgRaw))):SUBS_DEFAULT_BG_OPACITY,
    token_budget_per_task:Math.max(0,Math.min(10000000,parseInt($("#setTokenBudget").value,10)||0)),
    download_quality:normalizeDownloadQuality($("#setDownloadQuality").value),
    download_proxy:$("#setDownloadProxy")?$("#setDownloadProxy").value.trim():"",
    download_cookies_browser:$("#setDownloadCookiesBrowser")?$("#setDownloadCookiesBrowser").value:"",
    ocr_dedup_phash:$("#setOcrDedup").checked,
    ocr_scene_detect:$("#setOcrScene").checked,
    ...visionDraft()};
  const k=$("#setKey").value.trim(); if(k) values.api_key=k;
  const ak=$("#setAsrKey").value.trim(); if(ak) values.asr_doubao_key=ak;
  const vk=$("#setVisionKey").value.trim(); if(vk) values.vision_api_key=vk;
  const sk=$("#setSearchKey").value.trim(); if(sk) values.search_api_key=sk;
  const prevAsrDevice=String((lastLoadedSettings&&lastLoadedSettings.asr_device)||"auto");
  try{ const saved=await api("/api/settings",{method:"PUT",headers:{"Content-Type":"application/json"},body:JSON.stringify({values})});
    $("#setKey").value=""; $("#setAsrKey").value=""; $("#setVisionKey").value=""; $("#setSearchKey").value="";
    if(saved&&typeof saved==="object"){
      lastLoadedSettings=Object.assign({},lastLoadedSettings,saved);
      syncSecretHints(saved);
    }
    if(saved&&saved.vision_warning){
      toast("已保存（注意："+saved.vision_warning+"）","warn");
    }else{
      toast("已保存：字幕外观与翻译语言立即生效，默认开关与转写设置影响之后新打开的任务","ok");
    }
    autoSummaryEnabled=values.auto_summarize_enabled;
    applySubsSettings(values,{applyLive:true});
    applyTranslateSettings(values,{applyLive:true,render:true});
    if(saved&&typeof saved==="object"&&"asr_enabled" in saved) applyGlobalTaskOptions(saved);
    updateSettingsSectionBadges();
    markSettingsClean();
    if(String(values.asr_device||"auto")!==prevAsrDevice) loadEnvironment();
    if(!(saved&&typeof saved==="object"&&"asr_enabled" in saved)) loadSettings(); }
  catch(e){ toast("保存失败："+e.message,"warn"); }
};
$("#setVisionTest").onclick=()=>withDisabled("#setVisionTest",async()=>{
  toast("测试中…");
  try{ const r=await api("/api/settings/test-vision",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({values:visionDraft()})});
    if(r.ok){
      toast("画面语义模型可用："+r.model+(r.warning?"（提示："+r.warning+"）":""),r.warning?"warn":"ok");
    }else{
      toast("画面语义模型不可用："+r.error,"warn");
    } }
  catch(e){
    toast("画面语义模型测试失败："+e.message,"warn");
  }
});
async function clearSecretField(key, inputSel, label){
  try{
    const saved=await api("/api/settings",{method:"PUT",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({values:{[key]:"__CLEAR__"}})});
    const inp=$(inputSel); if(inp)inp.value="";
    if(saved&&typeof saved==="object"){
      lastLoadedSettings=Object.assign({},lastLoadedSettings,saved);
      syncSecretHints(saved);
    }else{
      lastLoadedSettings[key]="";
      syncSecretHints(lastLoadedSettings);
    }
    updateSettingsSectionBadges();
    toast(`已清除${label}`,"ok");
  }catch(e){ toast("清除失败："+e.message,"warn"); }
}
function runWithTrustConfirm(e, title, msg, okLabel, fn){
  if(e&&e.isTrusted) openActionConfirm(title,msg,okLabel,fn);
  else return fn();
}
$("#setVisionKeyClear").onclick=e=>runWithTrustConfirm(e,"清除画面语义密钥","清除后将移除已保存的画面语义 API Key（保留你的其他未保存设置）。","清除密钥",
  ()=>clearSecretField("vision_api_key","#setVisionKey","画面语义模型密钥"));
$("#setAsrKeyClear").onclick=e=>runWithTrustConfirm(e,"清除豆包密钥","清除后将移除已保存的豆包 API Key（保留你的其他未保存设置）。","清除密钥",
  ()=>clearSecretField("asr_doubao_key","#setAsrKey","豆包密钥"));
$("#setAsrTest").onclick=()=>withDisabled("#setAsrTest",async()=>{
  toast("测试中…");
  try{ const r=await api("/api/settings/test-asr",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({values:asrDraft()})});
    if(r.ok) toast("连接成功："+r.message,"ok");
    else toast("连接失败："+r.error,"warn"); }
  catch(e){ toast("连接失败："+e.message,"warn"); }
});
$("#setKeyClear").onclick=e=>runWithTrustConfirm(e,"清除 AI 总结密钥","清除后将移除已保存的 AI 总结 API Key，改用环境变量（保留你的其他未保存设置）。","清除密钥",
  ()=>clearSecretField("api_key","#setKey","密钥，改用环境变量"));
$("#setTest").onclick=()=>withDisabled("#setTest",async()=>{
  toast("测试中…");
  try{ const r=await api("/api/settings/test",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({values:summaryDraft()})});
    if(r.ok) toast("连接成功："+r.model+" → "+r.reply,"ok");
    else toast("连接失败："+r.error,"warn"); }
  catch(e){ toast("连接失败："+e.message,"warn"); }
});

/* ---- 任务操作：暂停/继续、OCR 开关、删除 ---- */
let reprocessId="";
function updateReprocessOptions(){
  const asr=$("#reprocessAsr").checked;
  $("#reprocessDiarization").disabled=!asr;
}
async function openReprocessDialog(id){
  const pendingSettings=api("/api/settings");
  const video=current===id&&data&&data.video?data.video:(await api(`/api/videos/${id}/timeline`)).video;
  const settings=await pendingSettings;
  // 旧任务的非空处理项不是主动定制：只有 options_customized=1 才作为局部覆盖带入
  const customized=Number(video.options_customized)===1;
  const option=(key,fallback)=>customized&&video[key]!==null&&video[key]!==undefined
    ?!!Number(video[key]):!!fallback;
  const actual=["local","doubao"].includes(video.backend)?video.backend:
    ["local","doubao"].includes(video.asr_backend_override)?video.asr_backend_override:
    settings.asr_backend||"local";
  $("#reprocessBackend").value=actual;
  lastReprocessBackend=String($("#reprocessBackend").value||"local");
  $("#reprocessAsr").checked=option("asr_enabled",settings.asr_enabled!==false);
  $("#reprocessOcr").checked=option("ocr_enabled",settings.ocr_enabled!==false);
  $("#reprocessVision").checked=option("vision_enabled",!!settings.vision_enabled);
  $("#reprocessDiarization").checked=option("diarization_enabled",!!settings.diarization_enabled);
  $("#reprocessError").textContent="";
  reprocessId=id;
  updateReprocessOptions();
  const dialog=$("#reprocessDialog");
  if(!dialog.open)dialog.showModal();
}
async function submitReprocess(){
  const id=reprocessId;
  if(!id)return;
  const backend=$("#reprocessBackend").value;
  const values={
    asr_enabled:$("#reprocessAsr").checked,
    ocr_enabled:$("#reprocessOcr").checked,
    vision_enabled:$("#reprocessVision").checked,
    diarization_enabled:$("#reprocessDiarization").checked
  };
  if(!values.asr_enabled&&!values.ocr_enabled&&!values.vision_enabled){
    $("#reprocessError").textContent="至少开启字幕转写、画面文字转写或画面语义转写中的一项";
    return;
  }
  if(values.diarization_enabled&&!values.asr_enabled){
    $("#reprocessError").textContent="开启说话人分离前，请先开启字幕转写";
    return;
  }
  $("#reprocessSubmit").disabled=true;
  $("#reprocessError").textContent="";
  try{
    await api(`/api/videos/${id}/reprocess`,{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({backend,...values})});
  }catch(e){
    $("#reprocessError").textContent="操作失败："+e.message;
    $("#reprocessSubmit").disabled=false;
    return;
  }
  $("#reprocessDialog").close();
  reprocessId="";
  $("#reprocessSubmit").disabled=false;
  if(current===id){
    // 重新处理后 idx 从 0 开始：必须清零守卫并重连 SSE，否则新段落被 lastIdx 吞掉。
    // 本地先预置 processing：首个 snapshot 到达时不会被误判成「跨标签页新轮次」再清空重连。
    roundSeq++; roundPending=false; stopIdlePoll();   // 作废可能在途的跨标签页时间线恢复
    if(data&&data.video){data.video.status='processing';data.video.stage='重新处理中';}
    lastIdx=-1; lastSeq=0; resumeWaitId=null;
    resetViewState();
    speakerFilter=null; lastActiveIdx=null; followEnabled=true; followSuppressedUntil=0; pendingSeek=null;
    summary=null; summaryPhase="none"; summaryError=""; stopSummaryWatch(); abortSummaryStream();
    ++summarySeq;   // 在途的旧总结响应不得回填新轮次
    stopEntityLinks(); resetTranslationCache(); summaryStageHistory=[];
    hideSummaryElapsed(); setSummaryButtonLabel();
    if(data){ data.segments=[]; data.ocr=[]; data.visual=[]; data.speakers=[]; data.llm_entities=[]; }
    $("#followCurrent").hidden=true;
    render();
    $("#sumBody").innerHTML='<div class="empty">重新处理中…</div>';
    $("#sumModel").textContent='';
    closeStream(); streamOn=false;
    openStream(id,0,0); streamOn=true;
    updateCurrentTaskRowStatus({announce:true});
    $("#sumState").textContent='重新处理中…';
  }
  await loadList();
}
$("#reprocessForm").addEventListener("submit",e=>{e.preventDefault();submitReprocess();});
$("#reprocessCancel").onclick=()=>{$("#reprocessDialog").close();reprocessId="";};
if($("#entityOverviewClose"))$("#entityOverviewClose").onclick=()=>{ if($("#entityOverviewDialog").open)$("#entityOverviewDialog").close(); };
$("#reprocessDialog").addEventListener("close",()=>{
  reprocessId=""; $("#reprocessSubmit").disabled=false; $("#reprocessError").textContent="";
});
$("#reprocessAsr").addEventListener("change",()=>{
  if(!$("#reprocessAsr").checked)$("#reprocessDiarization").checked=false;
});
["#reprocessAsr","#reprocessOcr","#reprocessVision","#reprocessDiarization"].forEach(selector=>{
  $(selector).addEventListener("change",updateReprocessOptions);
});
/* ---- 删除任务：原生确认对话框，打开不删除，确认后才执行 ---- */
let deleteTarget="";
let deleteAllTarget=false;
function openDeleteDialog(id,name){
  deleteTarget=id;
  deleteAllTarget=false;
  $("#deleteTitle").textContent="删除任务";
  $("#deleteMessage").textContent=
    `确定删除任务「${name}」及其全部字幕转写、画面文字与总结结果？此操作不可撤销。`;
  const btn=$("#deleteConfirm"); btn.disabled=false;
  const dialog=$("#deleteDialog");
  if(!dialog.open)dialog.showModal();
}
function openDeleteAllDialog(){
  deleteTarget="";
  deleteAllTarget=true;
  $("#deleteTitle").textContent="删除所有任务";
  $("#deleteMessage").textContent=
    "确定删除全部任务及其字幕转写、画面文字、总结与磁盘产物？此操作不可撤销。";
  const btn=$("#deleteConfirm"); btn.disabled=false;
  const dialog=$("#deleteDialog");
  if(!dialog.open)dialog.showModal();
}
// 删除任务（本地确认与 SSE deleted）共用：停流、清总结/视图、隐藏横幅并停止播放器
function clearDeletedTaskView(reason){
  const deletedId=current;
  closeStream(); streamOn=false;
  roundSeq++; roundPending=false; stopIdlePoll();
  stopSummaryWatch(); abortSummaryStream();
  current=null; data=null; speakerFilter=null; summary=null;
  if(deletedId){
    forgetVid(deletedId);   // 删除当前任务后不再把失效 id 留在 URL/localStorage
    setJobRowStatusText(deletedId,reason,true);
  }
  summaryPhase="none"; summaryError="";
  resetViewState(); hideSummaryElapsed(); setSummaryButtonLabel();
  renderSpeakerTabs();
  $("#followCurrent").hidden=true;
  $("#videoTags").hidden=true; $("#videoTags").innerHTML="";
  $("#assetPreview").hidden=true; $("#assetStrip").innerHTML="";
  $("#assetStrip").dataset.signature="";
  resetPlayerCarousel(); resetDescription();
  $("#banner").classList.remove("show");
  $("#bannerText").textContent=""; $("#bannerHint").textContent="";
  const player=$("#player");
  player.pause(); player.removeAttribute("src"); player.load();
  $("#pane").innerHTML=`<div class="empty">${esc(reason)}</div>`;
  $("#sumBody").innerHTML=`<div class="empty">${esc(reason)}</div>`;
  $("#sumModel").textContent="";
  $("#sumState").textContent="";
  $("#speakerBar").hidden=true; $("#speakerTabs").innerHTML=""; $("#renameSpeaker").hidden=true;
  framesState={vid:null,items:[]}; modelDownloadNote="";
  resetQaRuntime(true); renderQa();
  hideFramePreview(); closeJobActionMenu(); syncExportControls();
}
async function submitDelete(){
  const id=deleteTarget;
  const all=deleteAllTarget;
  if(!all&&!id)return;
  const btn=$("#deleteConfirm");
  btn.disabled=true;
  try{
    if(all){
      const r=await api("/api/videos",{method:'DELETE'});
      toast(`已删除 ${Number(r&&r.deleted)||0} 个任务`,"ok");
    }else{
      const delResult=await api(`/api/videos/${id}`,{method:'DELETE'});
      // 任务已删成功；仅当磁盘产物清理失败时提示（P1：不能因磁盘失败就报整体失败）
      if(delResult && delResult.disk_error) toast('任务已删除，但磁盘文件清理失败，可手动删除 work/'+id+' 目录','warn');
    }
  }catch(e){
    // 失败先关对话框：toast 永远在模态层之下，开着 dialog 用户看不到提示
    $("#deleteDialog").close(); deleteTarget=""; deleteAllTarget=false;
    btn.disabled=false;
    toast('操作失败：'+e.message,'warn');
    await loadList();
    return;
  }
  deleteTarget="";
  deleteAllTarget=false;
  btn.disabled=false;
  $("#deleteDialog").close();
  if(all){ if(data&&current)clearDeletedTaskView('任务已删除'); }
  else if(current===id) clearDeletedTaskView('任务已删除');
  await loadList();
}
$("#deleteCancel").onclick=()=>{$("#deleteDialog").close();deleteTarget="";deleteAllTarget=false;};
$("#deleteDialog").addEventListener("close",()=>{
  deleteTarget=""; deleteAllTarget=false; $("#deleteConfirm").disabled=false;
});
$("#deleteConfirm").onclick=submitDelete;
$("#deleteAllBtn").onclick=deleteAllTasks;
async function jobAction(act,id){
  const job=$(`.job[data-id="${id}"]`);
  const name=job?job.querySelector('.t').textContent:id;
  try{
    if(act==='pause'){
      const paused=job&&job.dataset.status==='paused';
      await api(`/api/videos/${id}/${paused?'resume':'pause'}`,{method:'POST'});
      if(current===id){
        if(data&&data.video){
          data.video.status=paused?'processing':'paused';
          data.video.stage=paused?'继续处理':'已暂停';
        }
        updateCurrentTaskRowStatus({announce:true});
        if(paused){
          resumeWaitId=id;   // 等首个新段判断原地继续/从头重新处理，不得在 resume 时盲目清空
          if(!streamOn){ streamOn=true; openStream(id,lastIdx+1,lastSeq); }
        }
      }
    }else if(act==='reprocess'){
      await openReprocessDialog(id);
      return;
    }else if(act==='del'){
      openDeleteDialog(id,name);
      return;
    }else if(act==='reveal'){
      await api(`/api/videos/${id}/reveal`,{method:'POST'});
      toast('已打开所在文件夹','ok');
      return;
    }
    await loadList();
  }catch(e){ toast('操作失败：'+e.message,'warn'); await loadList(); }
}

function deleteAllTasks(){
  openDeleteAllDialog();
}

/* ---- 列表 ---- */
let taskPlatform="all", taskStatus="all", taskQuery="", taskFilterTimer=null;
/* ---- 上次任务恢复：last_vid 与 ?vid= 双向同步，刷新后总结不再看似丢失 ---- */
function syncVidUrl(id){
  try{
    const params=new URLSearchParams(location.search||"");
    if(id)params.set("vid",id); else params.delete("vid");
    const query=params.toString();
    const path=String(location.pathname||"/")||"/";
    const hash=String(location.hash||"");
    const next=path+(query?`?${query}`:"")+hash;
    if(typeof history!=="undefined"&&history&&typeof history.replaceState==="function")
      history.replaceState(history.state||null,"",next);
  }catch(e){}
}
function restoreVid(){
  const raw=String(store.get(LAST_VID_KEY)||"").trim();
  if(!raw)return "";
  if(!TASK_ID_RE.test(raw)){ store.remove(LAST_VID_KEY); return ""; }
  return raw;
}
function rememberVid(id){
  const text=String(id||"").trim();
  if(!TASK_ID_RE.test(text))return;
  store.set(LAST_VID_KEY,text);
  syncVidUrl(text);
}
function forgetVid(id){
  const text=String(id||"").trim();
  if(!text||store.get(LAST_VID_KEY)===text)store.remove(LAST_VID_KEY);
  syncVidUrl("");
}

/* ---- 深链：地址带 ?vid=<id> 时首屏自动选中该任务（插件「在视频信息提取台打开」入口） ---- */
// 任务 id 由 db.new_id() 生成为 12 位十六进制；严格校验，避免任意字符串拼进 API 路径
function deepLinkVid(){
  try{
    const vid=(new URLSearchParams(location.search||"").get("vid")||"").trim();
    return /^[0-9a-f]{12}$/i.test(vid)?vid:"";
  }catch(e){ return ""; }   // 旧浏览器没有 URLSearchParams：当作没有深链
}
let pendingVid=deepLinkVid();   // 首屏列表就绪后消费一次，轮询不会重复选中
if(!pendingVid)pendingVid=restoreVid();   // 深链优先；没有深链才恢复上次任务
function syncTaskFilters(items){
  const select=$("#platformFilter");
  const platforms=[...new Set(items.map(v=>v.platform).filter(Boolean))].sort();
  if(taskPlatform!=="all"&&!platforms.includes(taskPlatform))taskPlatform="all";
  const options=["all",...platforms];
  const nextKey=options.join("\u0000");
  const currentKey=[...select.querySelectorAll("option")].map(option=>option.value).join("\u0000");
  // 轮询期间选项没变就不重建 innerHTML，避免打断正在展开的下拉与丢焦点。
  if(currentKey!==nextKey){
    select.innerHTML=options.map(p=>`<option value="${esc(p)}">${p==="all"?"全部平台":esc(platformLabel(p))}</option>`).join("");
  }
  select.value=taskPlatform;
}
// 选中行只按 current 判定：整体重绘与局部轮询共用同一规则，
// 否则切换两个同状态任务时 canPatch 分支不会改 active，旧高亮会残留。
// aria-current 给选中行一个不依赖颜色的可访问状态。
function syncJobActive(box){
  box.querySelectorAll(".job").forEach(el=>{
    const on=el.dataset.id===current;
    el.classList.toggle("active",on);
    if(on)el.setAttribute("aria-current","true"); else el.removeAttribute("aria-current");
  });
}
// 终态任务没有实时流：保留低频探活，另一个标签页开始新一轮时由 loadList 统一识别。
function stopIdlePoll(){
  if(idleTimer){ clearInterval(idleTimer); idleTimer=null; }
}
function syncIdlePoll(){
  if(appShutdown){ stopIdlePoll(); return; }
  const v=data&&data.video&&data.video.id===current?data.video:null;
  const terminal=!!v&&!streamOn&&IDLE_STATUSES.has(v.status);
  // 列表本身已有 2 秒轮询时不再叠加低频探活，避免重复请求
  if(terminal&&!timer){
    if(!idleTimer)
      idleTimer=setInterval(()=>{ loadList().catch(()=>{}); },IDLE_POLL_MS);
  }else stopIdlePoll();
}
async function loadList(){
  if(appShutdown)return;
  const seq=++listSeq;
  const d=await api("/api/videos");
  if(appShutdown||seq!==listSeq)return;
  const openId=pendingVid; pendingVid=null;   // 深链只消费一次
  // 深链不依赖「最新 100 条」列表：直接按 id 请求 timeline，404 再判定任务不存在。
  if(openId)
    select(openId,{deepLink:true}).catch(e=>toast("打开任务失败："+e.message,"warn"));
  syncTaskFilters(d.items);
  const total=d.items.length;
  const allItems=d.items;   // 选中任务的状态不受列表筛选影响，必须从原始列表取
  jobItemsById.clear();
  allItems.forEach(item=>{ if(item&&item.id)jobItemsById.set(String(item.id),item); });
  d.items=d.items.filter(v=>(taskPlatform==="all"||v.platform===taskPlatform)&&
    (taskStatus==="all"||(taskStatus==="active"?ACTIVE.includes(v.status):v.status===taskStatus))&&
    (!taskQuery||(v.title||v.source||"").toLowerCase().includes(taskQuery)));
  const box=$("#list");
  $("#taskCount").textContent=d.items.length===total?`${total} 条`:`${d.items.length}/${total} 条`;
  const delAll=$("#deleteAllBtn"); if(delAll)delAll.hidden=allItems.length===0;
  // 轮询开关必须在空列表提前返回之前收口，否则筛到空列表后定时器永不停止。
  // 用未筛选的完整列表判断：筛选只影响渲染，不能停掉后台任务轮询。
  const busy=allItems.some(x=>ACTIVE.includes(x.status));
  if(busy&&!timer&&!appShutdown) timer=setInterval(loadList,2000);
  if(!busy&&timer){clearInterval(timer);timer=null;}
  syncIdlePoll();
  if(!d.items.length){
    if(allItems.length>0&&(taskPlatform!=="all"||taskStatus!=="all"||taskQuery)){
      box.innerHTML='<div class="empty">没有匹配的任务<br><button type="button" class="btn ghost" id="clearTaskFilters" style="margin-top:8px">清除筛选</button></div>';
      const clearBtn=$("#clearTaskFilters");
      if(clearBtn)clearBtn.onclick=()=>{
        taskPlatform="all"; taskStatus="all"; taskQuery="";
        if($("#platformFilter"))$("#platformFilter").value="all";
        if($("#statusFilter"))$("#statusFilter").value="all";
        if($("#taskSearch"))$("#taskSearch").value="";
        loadList().catch(()=>{});
      };
    }else{
      box.innerHTML='<div class="empty">暂无任务</div>';
    }
    return;
  }
  const existing=[...box.querySelectorAll(".job")];
  const canPatch=existing.length===d.items.length&&d.items.every((v,i)=>{
    const el=existing[i];
    return el&&el.dataset.id===v.id&&el.dataset.status===v.status&&
      el.dataset.queuePosition===String(v.queue_position||"")&&
      el.dataset.cover===(v.cover_path||"")&&
      el.querySelector('.t')?.textContent===(v.title||v.source);
  });
  if(canPatch){
    d.items.forEach((v,i)=>{
      const el=existing[i];
      const sv=statusVideoForList(v);
      const isExp=expandedJobStages.has(String(v.id));
      const oldTimeBtn=el.querySelector(".job-time-btn");
      const nextTimeHtml=jobTimeButtonHtml(sv,isExp);
      if(oldTimeBtn){
        if(nextTimeHtml) oldTimeBtn.outerHTML=nextTimeHtml;
        else oldTimeBtn.remove();
      }else if(nextTimeHtml){
        const rightSlot=el.querySelector(".job-top-right");
        if(rightSlot) rightSlot.insertAdjacentHTML("afterbegin",nextTimeHtml);
      }
      const grid=el.querySelector(".job-mode-grid");
      if(grid) grid.outerHTML=jobModeGridHtml(sv);
      applyJobLiveStatus(sv,el,false);
      const bar=el.querySelector(".bar i"); if(bar)bar.style.width=`${v.progress||0}%`;
      if(isExp){
        const detail=el.querySelector(".job-stage-detail");
        if(detail)detail.innerHTML=metricsDetailRowsHtml(buildTaskMetrics(sv));
      }
      const tbtn=el.querySelector(".job-time-btn");
      if(tbtn)tbtn.onclick=e=>{ e.stopPropagation(); toggleJobStageDetail(v.id); };
    });
    syncJobActive(box);
  }else box.innerHTML=d.items.map(v=>{
    const sv=statusVideoForList(v);
    const canPause=ACTIVE.includes(v.status), isPaused=v.status==="paused";
    const statusText=jobLiveStatus(sv);
    const isExp=expandedJobStages.has(String(v.id));
    const metaSub=[platformLabel(v.platform),v.duration?fmt(v.duration):""].filter(Boolean).join(" · ");
    const quickPause=(canPause||isPaused)?`<button type="button" class="job-act ${isPaused?"paused":""}" data-act="pause" data-id="${v.id}"
      title="${isPaused?"继续任务":"暂停任务"}" aria-label="${isPaused?"继续任务":"暂停任务"}">
      <svg class="ico"><use href="#${isPaused?"i-play":"i-pause"}"/></svg></button>`:"";
    const stageDetailHtml=isExp?metricsDetailRowsHtml(buildTaskMetrics(sv)):"";
    return `<div class="job" data-id="${v.id}" data-status="${v.status}" data-queue-position="${v.queue_position||""}" data-cover="${esc(v.cover_path||"")}" role="listitem" tabindex="0"
         aria-label="打开任务 ${esc(v.title||v.source)}">
      <div class="job-top">
        <div class="job-meta-left m">
          <span class="chip ${v.status}">${STATUS[v.status]||v.status}</span>${queueChip(v)}
          <span class="job-meta-sub">${esc(platformLabel(v.platform))}</span>${v.duration?`<span class="job-meta-sub">${fmt(v.duration)}</span>`:""}
        </div>
        <div class="job-top-right">
          ${jobTimeButtonHtml(sv,isExp)}
          ${quickPause}
          <button type="button" class="job-act job-menu-btn" data-menu-id="${v.id}" title="更多操作（或右键卡片）" aria-label="更多操作" aria-haspopup="menu">
            <svg class="ico"><use href="#i-more"/></svg>
          </button>
        </div>
      </div>
      <div class="job-mid">
        <div class="job-cover"><img src="/api/videos/${v.id}/cover?v=${encodeURIComponent(v.cover_path||"placeholder")}" alt="" loading="lazy" /></div>
        <div class="job-main">
          <div class="t" title="${esc(v.title||v.source)}">${esc(v.title||v.source)}</div>
          <div class="job-live" title="${esc(statusText)}" aria-live="off"${statusText&&ACTIVE.includes(v.status)?"":" hidden"}>${esc(statusText)}</div>
        </div>
      </div>
      ${jobModeGridHtml(sv)}
      ${v.status==="done"?"":`<div class="bar"><i style="width:${v.progress||0}%"></i></div>`}
      <div class="job-stage-detail"${isExp?"":" hidden"}>${stageDetailHtml}</div>
    </div>`;
  }).join("");
  syncJobActive(box);
  box.querySelectorAll(".job").forEach(el=>{
    el.onclick=()=>{ closeJobActionMenu(); select(el.dataset.id).catch(e=>toast("打开任务失败："+e.message,"warn")); };
    el.onkeydown=e=>{if(e.target!==el)return;if(e.key==="Enter"||e.key===" "){e.preventDefault();
      closeJobActionMenu();
      select(el.dataset.id).catch(err=>toast("打开任务失败："+err.message,"warn"));}};
    el.oncontextmenu=e=>{
      e.preventDefault();
      openJobActionMenu(el.dataset.id,e.clientX,e.clientY);
    };
  });
  box.querySelectorAll("button.job-time-btn").forEach(btn=>{
    btn.onclick=e=>{ e.stopPropagation(); toggleJobStageDetail(btn.dataset.toggleStage); };
  });
  box.querySelectorAll("button.job-menu-btn").forEach(btn=>{
    btn.onclick=e=>{
      e.stopPropagation();
      const id=btn.dataset.menuId;
      if(activeJobMenuId===String(id)){ closeJobActionMenu(); return; }
      const rect=btn.getBoundingClientRect();
      openJobActionMenu(id,rect.right-184,rect.bottom+4);
    };
  });
  box.querySelectorAll("button.job-act[data-act]").forEach(btn=>{
    btn.onclick=e=>{ e.stopPropagation(); closeJobActionMenu(); jobAction(btn.dataset.act,btn.dataset.id); };
  });
  // CSP 清理：封面加载失败只降透明度，保留元素，不在模板里写内联 onerror
  box.querySelectorAll(".job-cover img").forEach(img=>{
    img.addEventListener("error",()=>{ img.classList.add("is-missing"); },{once:true});
  });
  const v=allItems.find(x=>x.id===current);
  if(v){
    if(data&&data.video&&data.video.id===current){
      // 列表轮询也可能先看到其他标签页触发的新轮次阶段（如重试中）
      noteStreamStage(v.stage,v.status);
      Object.assign(data.video,{
        status:v.status,stage:v.stage,progress:v.progress,ocr_status:v.ocr_status,
        vision_status:v.vision_status,ocr_error:v.ocr_error,vision_error:v.vision_error});
    }
    updateCurrentTaskRowStatus({announce:false});
    const waiting=v.status==="awaiting_confirm", broken=v.status==="interrupted", failed=v.status==="failed";
    $("#banner").classList.toggle("show",waiting||broken||failed);
    $("#bannerText").textContent=waiting?`该视频时长 ${(v.duration/3600).toFixed(1)} 小时，超过 2 小时提醒线。`:broken?"上次处理因服务重启中断。":failed?`上次处理失败${v.error?`：${stageDisplay(v.error).slice(0,120)}`:""}`:"";
    $("#bannerHint").textContent=waiting?"继续处理会显著增加耗时与显存占用。":broken?"将重新处理该视频；处理期间旧结果有备份，失败时自动恢复，成功后旧结果将被新结果替换。":failed?"可点击右侧按钮重试或切换字幕转写引擎。":"";
    $("#continueBtn").textContent=waiting?"继续处理":failed?"重新处理 / 换引擎":"重新处理";
    $("#continueBtn").dataset.action=failed?"reprocess":"continue";
  }
  syncIdlePoll();
}

// step34 P3：视频/封面未就绪时的占位控制
// 首次启动/服务预热时视频流常尚未就绪，不能把“还没准备好”说成“加载失败”。
const VIDEO_NOT_READY_TEXT="视频尚未就绪，可稍后重试或先查看素材预览/其他内容";
function showPlayerPh(text,opts={}){
  const ph=$("#playerPh");
  if(!ph)return;
  const retry=$("#playerRetry");
  if(retry)retry.hidden=!(text&&opts.retry);
  if(text){
    const spin=ph.querySelector(".ph-spin");
    if(spin)spin.hidden=opts.spinning===false;
    $("#playerPhText").textContent=text;
    ph.hidden=false;
  }
  else ph.hidden=true;
}
// 主视频加载失败后的显式重试：强制绕过缓存重新请求同一条流。
function retryMainVideo(){
  const id=current, p=$("#player");
  if(!id||!p||taskContentKind()==="image")return;
  // timeline 都还没拿到（首次启动/服务预热）时，重试的是整个任务加载。
  if(!(data&&data.video&&mainVideoPath())){ select(id); return; }
  const wrap=p.closest(".player-wrap");
  if(wrap)wrap.classList.remove("has-media");
  p.src=`/api/videos/${id}/stream?retry=${Date.now()}`;
  try{ p.load(); }catch(e){}
  showPlayerPh("视频准备中…");
  if(playerControlsSync)playerControlsSync();
}
// 倍率属于单次任务：切换任务时回到 1×，不把上一任务的速度/角标带过来。
function resetPlaybackRate(){
  const p=$("#player"); if(!p)return;
  try{ p.playbackRate=1; }catch(e){}
  try{ p.defaultPlaybackRate=1; }catch(e){}
  const chip=$("#rateChip");
  if(chip){ chip.hidden=true; chip.textContent=""; }
}
// 切任务先清空上一任务的视图：旧段落/总结/说话人/阶段/横幅绝不残留到新任务
function clearSelectedTaskView(){
  data=null; summary=null; summaryPhase="none"; summaryError="";
  speakerFilter=null; lastActiveIdx=null; lastIdx=-1; lastSeq=0; resumeWaitId=null;
  stopEntityLinks(); resetTranslationCache(); summaryStageHistory=[];
  stopSubsRaf();
  resetPlaybackRate();
  roundSeq++; roundPending=false; stopIdlePoll();
  followEnabled=true; followSuppressedUntil=0; pendingSeek=null;
  hideSummaryElapsed();
  renderSpeakerTabs();
  $("#videoTags").hidden=true; $("#videoTags").innerHTML="";
  $("#assetPreview").hidden=true; $("#assetStrip").innerHTML="";
  $("#assetStrip").dataset.signature="";
  resetPlayerCarousel();
  resetDescription();
  $("#banner").classList.remove("show");
  $("#bannerText").textContent=""; $("#bannerHint").textContent="";
  $("#pane").innerHTML='<div class="empty">加载任务中…</div>';
  $("#sumBody").innerHTML='<div class="empty">加载总结…</div>';
  $("#sumModel").textContent="未生成";
  $("#sumState").textContent="";
  $("#followCurrent").hidden=true;
  $("#speakerBar").hidden=true; $("#speakerTabs").innerHTML=""; $("#renameSpeaker").hidden=true;
  framesState={vid:null,items:[]}; modelDownloadNote="";
  resetQaRuntime(true); renderQa();
  hideFramePreview(); closeJobActionMenu(); syncExportControls();
  showPlayerPh("视频准备中…");
}
async function select(id, opts={}){
  const seq=++selectSeq;   // 选择代次：晚到的旧 timeline 不得覆盖当前任务
  pendingSeek=null;        // 手动切换任务时丢弃上一任务未消费的跳转
  closeStream(); streamOn=false;
  accountCancelAll();      // 切换任务即离开导入/账号流程：收起扫码窗口并停掉轮询
  cliJobCancelAll();      // 作业轮询同样随任务切换取消，旧结果不得落到新任务视图
  stopSummaryWatch(); abortSummaryStream();
  savePaneScroll();
  resetViewState();                        // 切换任务：三个视图的搜索/滚动全部归零
  clearSelectedTaskView();                 // 旧 pane/总结/说话人/阶段/横幅全部清空
  current=id;
  applyDefaultPlayerToggles();              // 译文/字幕开关只按新任务的默认设置恢复
  setJobRowStatusText(id,'加载中…',true);
  setSummaryButtonLabel();
  // 先不盲目加载视频流：任务刚建好时还没有 video_path，加载会 404 黑屏（step34 P3）
  $("#player").pause(); $("#player").removeAttribute("src");
  try{ $("#player").currentTime=0; }catch(e){}
  $("#player").load();
  let d;
  try{
    d=await api(`/api/videos/${id}/timeline`);
  }catch(e){
    if(seq!==selectSeq||current!==id) return;   // 用户已切走：丢弃过期失败
    clearSelectedTaskView();                     // 回到安全空态，不保留旧任务内容
    if(e.status===404)forgetVid(id);             // 失效的 last_vid / ?vid= 一并清理
    if(opts.deepLink&&e.status===404){
      // 深链以 timeline 404 为准：目标已删除时不留下幽灵选中任务。
      // 列表可能先于 timeline 渲染并点亮了该行，这里必须同步清掉 active/aria-current。
      current=null;
      syncJobActive($("#list"));
      setJobRowStatusText(id,"任务不存在",true);
      $("#pane").innerHTML='<div class="empty">未找到链接中的任务，可能已删除</div>';
      $("#sumBody").innerHTML='<div class="empty">未找到链接中的任务，可能已删除</div>';
      $("#sumModel").textContent="未生成";
      showPlayerPh("未找到链接中的任务，可能已删除",{spinning:false});
      toast("未找到链接中的任务，可能已删除","warn");
      return;
    }
    setJobRowStatusText(id,"加载任务失败",true);
    $("#pane").innerHTML=`<div class="empty">加载任务失败：${esc(e.message)}</div>`;
    $("#sumBody").innerHTML='<div class="empty">无法加载任务，请刷新后重试</div>';
    showPlayerPh(VIDEO_NOT_READY_TEXT,{spinning:false,retry:true});
    toast("加载任务失败："+e.message,"warn");
    return;
  }
  if(seq!==selectSeq||current!==id) return;   // 用户已切走：丢弃过期响应
  data=d;
  // 纯静态图片默认画面转写；动图/实况/视频/图文默认字幕转写。默认视图与高亮/aria/占位符共用同一同步函数。
  tab = (taskContentKind()==="image" && !hasAnimatedImageContent()) ? "ocr" : "asr";
  syncTabSelection();
  rememberVid(id);   // 刷新/重启后恢复同一任务；同时同步地址栏 ?vid=
  // 断点位置：已有段的最后 idx；实时流从这里之后补发，不重复
  lastIdx=data.segments.length
    ? Math.max(...data.segments.map(s=>s.idx!=null?s.idx:0)) : -1;
  lastSeq=0;
  framesState={vid:id,items:[]}; modelDownloadNote="";
  resetQaRuntime(true); renderQa();
  syncExportControls();
  if(sumView==="qa") loadQa();
  if(tab==="ocr"||(data.ocr||[]).length||(data.visual||[]).length) loadFrames(id);
  render(); loadList(); loadSummary();
  const st=data.video.status;
  // 静态图片任务没有视频时间轴：素材预览承担浏览，播放器只显示说明
  if(taskContentKind()==="image"){
    showPlayerPh("静态图片任务：请在素材预览中查看",{spinning:false});
    if(carouselActive())showPlayerPh(null);
  }else if(mainVideoPath()){
    $("#player").src=`/api/videos/${id}/stream`; $("#player").load(); showPlayerPh(null);
  }else{
    showPlayerPh(ACTIVE.includes(st)?'视频下载中，完成后自动播放':VIDEO_NOT_READY_TEXT);
    if(carouselActive())showPlayerPh(null);
  }
  if(playerControlsSync)playerControlsSync();
  if(ACTIVE.includes(st)||st==='paused'){
    streamOn=true; openStream(id, lastIdx+1, 0);
  }
  syncIdlePoll();   // 终态任务选中后保持低频探活，等待其他标签页开启新轮次
}

/* ---- 播放器素材翻页：原生横向滚动 + CSS scroll snap ---- */
function carouselSlidesFor(assets){
  const kind=taskContentKind();
  if(kind!=="image"&&kind!=="mixed")return [];
  const slides=[];
  if(kind==="mixed"&&mainVideoPath())slides.push({type:"video",label:"主视频"});
  assets.forEach(asset=>slides.push({
    type:asset.motion==="live"&&asset.motionUrl?"live":"image", asset}));
  return slides;
}
function retryMediaSrc(src){
  const base=String(src||"").trim();
  if(!base)return "";
  return base+(base.indexOf("?")>=0?"&":"?")+`retry=${Date.now()}`;
}
function carouselReducedMotion(){
  try{
    const mw=typeof window!=="undefined"&&window.matchMedia;
    return !!(mw&&mw("(prefers-reduced-motion: reduce)").matches);
  }catch(e){ return false; }
}
function pauseCarouselMedia(except){
  document.querySelectorAll(".carousel-motion").forEach(node=>{
    if(node!==except){ try{ node.pause(); }catch(e){} }
  });
}
function scrollCarouselTo(index){
  const track=$("#playerTrack"); if(!track)return;
  const width=Number(track.clientWidth)||0;
  if(!width)return;
  const left=carouselDesiredLeft(index);
  let snap=false;
  try{ snap=!!(typeof CSS!=="undefined"&&CSS.supports&&CSS.supports("scroll-snap-type","x mandatory")); }catch(e){}
  if(snap&&typeof track.scrollTo==="function")
    track.scrollTo({left,behavior:carouselReducedMotion()?"auto":"smooth"});
  else track.scrollLeft=left;
}
function carouselDesiredLeft(index){
  const track=$("#playerTrack"); if(!track)return 0;
  const width=Number(track.clientWidth)||0;
  const slide=track.querySelectorAll(".carousel-slide")[index];
  const trackLeft=Number.isFinite(track.offsetLeft)?track.offsetLeft:0;
  return slide&&Number.isFinite(slide.offsetLeft)
    ?Math.max(0,slide.offsetLeft-trackLeft):index*width;
}
function carouselAtTarget(index){
  const track=$("#playerTrack"); if(!track)return true;
  if(!Number(track.clientWidth))return true;
  return Math.abs(Number(track.scrollLeft||0)-carouselDesiredLeft(index))<=2;
}
function carouselIndexFromScroll(){
  const track=$("#playerTrack"); if(!track)return 0;
  const width=Number(track.clientWidth)||0;
  if(!width)return carouselState.index;
  return Math.max(0,Math.min(Math.max(0,carouselState.count-1),
    Math.round(Number(track.scrollLeft||0)/width)));
}
function activeCarouselSlide(){
  return carouselState.slides[carouselState.index]||null;
}
function carouselAssetIndex(){
  const slide=activeCarouselSlide();
  return slide&&slide.asset?slide.asset.index:null;
}
function showAutoplayFallback(slideEl){
  if(!slideEl)slideEl=document.querySelector(
    `#playerTrack .carousel-slide[data-slide-index="${carouselState.index}"]`);
  if(!slideEl)return;
  const button=slideEl.querySelector(".media-autoplay");
  if(button)button.hidden=false;
  slideEl.classList.add("needs-play");
}
function hideAutoplayFallback(slideEl){
  if(!slideEl)return;
  const button=slideEl.querySelector(".media-autoplay");
  if(button)button.hidden=true;
  slideEl.classList.remove("needs-play");
}
// 实况片段已播完（ended 或停在末尾）时，用户再次切入应从头播放；未完成则续播。
function liveMediaAtEnd(video){
  if(!video)return false;
  if(video.ended)return true;
  const duration=Number(video.duration);
  const time=Number(video.currentTime)||0;
  return Number.isFinite(duration)&&duration>0&&time>=duration-0.05;
}
// 只有用户切换或用户滚动落定时才自动播放实况；初次渲染保持暂停。
function playCarouselMotion(video, slideEl, opts={}){
  if(!video)return;
  if(opts.resetEnded&&liveMediaAtEnd(video)){
    try{ video.currentTime=0; }catch(e){}
  }
  hideAutoplayFallback(slideEl);
  let result=null;
  try{ result=video.play(); }catch(e){ showAutoplayFallback(slideEl); return; }
  if(result&&typeof result.catch==="function")
    result.catch(()=>showAutoplayFallback(slideEl));
}
function activateCarouselMedia(index, opts={}){
  const slide=carouselState.slides[index]||null;
  const track=$("#playerTrack");
  const motion=slide&&slide.type==="live"&&track
    ?track.querySelector(`.carousel-slide[data-slide-index="${index}"] .carousel-motion`)
    :null;
  pauseCarouselMedia(motion);
  const player=$("#player");
  if(player){
    if(slide&&slide.type==="video")player.hidden=false;
    else{ try{ player.pause(); }catch(e){} player.hidden=true; }
  }
  carouselState.mediaIndex=index;
  if(motion&&opts.autoplay){
    const slideEl=track.querySelector(`.carousel-slide[data-slide-index="${index}"]`);
    playCarouselMotion(motion,slideEl,{resetEnded:true});
  }
}
function syncCarouselUi(){
  const prev=$("#carouselPrev"), next=$("#carouselNext"), counter=$("#carouselCounter");
  const dots=$("#carouselDots"), track=$("#playerTrack");
  carouselState.count=carouselState.slides.length;
  const limit=Math.max(0,carouselState.count-1);
  const index=Math.max(0,Math.min(limit,carouselState.index));
  const settled=Math.max(0,Math.min(limit,carouselState.settledIndex));
  const pending=carouselState.pendingIndex;
  carouselState.index=index;
  carouselState.settledIndex=settled;
  if(prev)prev.disabled=index<=0;
  if(next)next.disabled=index>=carouselState.count-1;
  // 到达端点时禁用按钮会把焦点丢到 body：把焦点交给另一侧仍可用的按钮
  const active=document.activeElement;
  if(prev&&prev.disabled&&active===prev&&next&&!next.disabled)next.focus({preventScroll:true});
  else if(next&&next.disabled&&active===next&&prev&&!prev.disabled)prev.focus({preventScroll:true});
  if(counter)counter.textContent=`${carouselState.count?settled+1:0}/${carouselState.count}`;
  const notice=$("#carouselNotice");
  if(notice){
    const slide=activeCarouselSlide();
    const text=slide&&slide.asset&&slide.asset.motionUnavailable
      ?"实况资源不可用，已显示静态图":"";
    notice.textContent=text;
    notice.hidden=!text;
  }
  if(dots)dots.querySelectorAll("[data-dot-index]").forEach(button=>{
    const i=Number(button.dataset.dotIndex);
    const on=i===settled;
    button.classList.toggle("on",on);
    button.classList.toggle("pending",pending===i&&!on);
    if(on)button.setAttribute("aria-current","true"); else button.removeAttribute("aria-current");
  });
  const settledAsset=carouselState.slides[settled]&&carouselState.slides[settled].asset
    ?carouselState.slides[settled].asset.index:null;
  const pendingAsset=pending!==null&&carouselState.slides[pending]&&carouselState.slides[pending].asset
    ?carouselState.slides[pending].asset.index:null;
  document.querySelectorAll("#assetStrip .asset-thumb").forEach(button=>{
    const assetIndex=button.dataset.assetIndex;
    const on=settledAsset!==null&&assetIndex===String(settledAsset);
    const isPending=pendingAsset!==null&&assetIndex===String(pendingAsset)&&!on;
    button.classList.toggle("active",on);
    button.classList.toggle("pending",isPending);
    if(on)button.setAttribute("aria-current","true"); else button.removeAttribute("aria-current");
  });
  if(track)track.querySelectorAll(".carousel-slide").forEach((slide,i)=>{
    const active=i===index;
    const isPending=pending===i&&pending!==settled;
    slide.classList.toggle("on",active);
    slide.classList.toggle("pending",isPending);
    if(active)slide.removeAttribute("aria-hidden"); else slide.setAttribute("aria-hidden","true");
    slide.querySelectorAll("button,video").forEach(node=>{
      if(active)node.removeAttribute("tabindex"); else node.setAttribute("tabindex","-1");
    });
    slide.querySelectorAll("img.carousel-img").forEach(img=>{
      img.setAttribute("loading",active?"eager":"lazy");
      if(active)img.setAttribute("fetchpriority","high"); else img.removeAttribute("fetchpriority");
    });
  });
  const carousel=$("#playerCarousel");
  if(carousel)carousel.setAttribute("aria-label",
    `图片与实况素材，第 ${settled+1} 张，共 ${carouselState.count} 张`);
  syncMediaLightbox();
  if(playerControlsSync)playerControlsSync();
}
function settleCarouselAt(index,opts={}){
  if(!carouselState.active||!carouselState.count)return;
  const target=Math.max(0,Math.min(carouselState.count-1,Number(index)||0));
  carouselState.index=target;
  carouselState.settledIndex=target;
  carouselState.pendingIndex=null;
  carouselState.programmatic=false;
  if(opts.activate&&carouselState.mediaIndex!==target)
    activateCarouselMedia(target,{autoplay:true});
  hideAutoplayFallback();
  syncCarouselUi();
  refreshCarouselScopeViews();
}
function armCarouselSettleTimer(){
  clearTimeout(carouselState.settleTimer);
  carouselState.settleTimer=setTimeout(()=>{
    if(!carouselState.active)return;
    const target=carouselState.programmatic?carouselState.pendingIndex:carouselIndexFromScroll();
    if(target===null||target===undefined)return;
    if(carouselAtTarget(target)){ settleCarouselAt(target,{activate:true}); return; }
    // 平滑滚动被中断/浏览器不支持 scrollend：停稳后落定到最近的可见页，避免 pending 永远悬空。
    const nearest=carouselIndexFromScroll();
    if(carouselAtTarget(nearest))settleCarouselAt(nearest,{activate:true});
  },140);
}
function scheduleCarouselSettle(target,token){
  const check=()=>{
    if(!carouselState.active||token!==carouselState.scrollSeq)return;
    if(!carouselAtTarget(target)){ armCarouselSettleTimer(); return; }
    settleCarouselAt(target);
  };
  if(typeof requestAnimationFrame==="function")requestAnimationFrame(check);
  else check();
}
function setCarouselIndex(index,opts={}){
  if(!carouselState.active||!carouselState.count)return;
  const target=Math.max(0,Math.min(carouselState.count-1,Number(index)||0));
  const changed=target!==carouselState.index;
  carouselState.index=target;
  if(opts.scroll===false){
    // 滚动中的重绘不得把 pending 目标提前落定，否则序号会在中间帧跳变。
    if(carouselState.programmatic&&carouselState.pendingIndex!==null){
      syncCarouselUi();
      return;
    }
    carouselState.pendingIndex=null;
    carouselState.settledIndex=target;
    carouselState.programmatic=false;
    activateCarouselMedia(target,{autoplay:false});
    showPlayerPh(null);
    syncCarouselUi();
    if(!opts.silent)refreshCarouselScopeViews();
    return;
  }
  const token=++carouselState.scrollSeq;
  carouselState.pendingIndex=target;
  carouselState.programmatic=true;
  scrollCarouselTo(target);
  const autoplay=opts.autoplay!==undefined?!!opts.autoplay:!!opts.user;
  activateCarouselMedia(target,{autoplay:autoplay&&changed});
  showPlayerPh(null);
  syncCarouselUi();
  scheduleCarouselSettle(target,token);
}
function carouselStep(delta){
  if(!carouselState.active)return;
  setCarouselIndex(carouselState.index+delta,{user:true});
}
function carouselGo(index){ setCarouselIndex(index,{user:true}); }
function carouselGoAsset(assetIndex){
  if(!carouselState.active)return;
  const i=carouselState.slides.findIndex(slide=>
    slide.asset&&String(slide.asset.index)===String(assetIndex));
  if(i>=0)setCarouselIndex(i,{user:true});
}
function carouselActive(){ return !!(carouselState.active&&carouselState.count>0); }
// 轮播不依赖视频的固有比例，纯图片任务需要专用最小高度，避免被其它卡片压扁
function setCarouselLayout(active){
  document.querySelectorAll(".player-wrap,.video-card,.center-stack").forEach(el=>{
    el.classList.toggle("carousel-active",!!active);
  });
}
function resetPlayerCarousel(){
  if(lightboxState.open)closeMediaLightbox();
  pauseCarouselMedia();
  const track=$("#playerTrack"), box=$("#playerCarousel");
  const wrap=$(".player-wrap"), player=$("#player");
  if(player&&wrap&&player.parentNode!==wrap)
    wrap.insertBefore(player,$("#playerPh")||null);
  if(track){ track.innerHTML=""; track.dataset.signature=""; }
  if(box){ box.hidden=true; box.setAttribute("aria-label","图片与实况素材"); }
  if(player){
    try{ player.pause(); }catch(e){}   // 轮播退场时兜底暂停主视频
    player.hidden=false;
  }
  carouselState={active:false,index:0,settledIndex:0,pendingIndex:null,count:0,
    slides:[],signature:"",vid:null,scrollSeq:0,mediaIndex:null,
    programmatic:false,settleTimer:null};
  paneScopeKey="all";
  const dots=$("#carouselDots"); if(dots)dots.innerHTML="";
  const counter=$("#carouselCounter"); if(counter)counter.textContent="1/1";
  const notice=$("#carouselNotice");
  if(notice){ notice.textContent=""; notice.hidden=true; }
  const prev=$("#carouselPrev"), next=$("#carouselNext");
  if(prev)prev.disabled=true; if(next)next.disabled=true;
  setCarouselLayout(false);
}
function renderPlayerCarousel(assets){
  const box=$("#playerCarousel"), track=$("#playerTrack");
  if(!box||!track)return;
  const slides=carouselSlidesFor(assets||taskAssets());
  if(!slides.length){
    // 纯视频任务每次 render 都会走到这里；只有真的离开轮播时才 reset，避免暂停正在播放的视频
    if(carouselState.active)resetPlayerCarousel();
    else{
      box.hidden=true;
      const player=$("#player"); if(player)player.hidden=false;
      setCarouselLayout(false);
    }
    // 普通视频任务不经过轮播同步：这里必须把控制条重新绑定回 #player，
    // 否则从静态图片/动图任务切过来会没有控制条。
    if(typeof playerControlsSync==="function")playerControlsSync();
    return;
  }
  setCarouselLayout(true);
  const player=$("#player"), wrap=$(".player-wrap");
  const signature=[taskContentKind()].concat(slides.map(slide=>slide.type==="video"
    ?"video":`${slide.type}:${slide.asset.index}:${slide.asset.label}:${slide.asset.caption}:${slide.asset.url}:${slide.asset.motionUrl||""}:${slide.asset.motionUnavailable?1:0}`))
    .join("\u0000");
  box.hidden=false;   // 先让容器可见，首张 eager 图不会因 hidden 容器被延迟
  if(track.dataset.signature!==signature){
    if(player&&wrap&&player.parentNode!==wrap)
      wrap.insertBefore(player,$("#playerPh")||null);
    track.innerHTML="";
    slides.forEach((slide,i)=>{
      const el=document.createElement("div");
      el.className="carousel-slide";
      el.setAttribute("data-slide-index",String(i));
      el.setAttribute("data-slide-kind",slide.type);
      el.setAttribute("role","group");
      el.setAttribute("aria-roledescription","slide");
      const detail=slide.asset
        ?`：${slide.asset.label}${slide.asset.caption?` · ${slide.asset.caption}`:""}`
        :"";
      el.setAttribute("aria-label",`第 ${i+1} 张，共 ${slides.length} 张${detail}`);
      if(slide.type==="video"){
        el.classList.add("carousel-slide-video");
        if(player){ el.appendChild(player); player.hidden=false; }
      }else if(slide.type==="live"){
        const video=document.createElement("video");
        video.className="carousel-motion";
        video.setAttribute("playsinline","");
        video.setAttribute("preload","metadata");
        video.setAttribute("aria-label",`${slide.asset.label} 实况`);
        if(slide.asset.motionUrl)video.setAttribute("src",slide.asset.motionUrl);
        el.appendChild(video);
        const retry=document.createElement("button");
        retry.type="button";
        retry.className="media-retry";
        retry.textContent="实况视频加载失败，点击重试";
        retry.hidden=true;
        video.addEventListener("error",()=>{
          hideAutoplayFallback(el);
          retry.hidden=false;
          el.classList.add("is-broken");
        });
        video.addEventListener("loadeddata",()=>{
          retry.hidden=true;
          el.classList.remove("is-broken");
        });
        video.addEventListener("playing",()=>hideAutoplayFallback(el));
        const autoplay=document.createElement("button");
        autoplay.type="button";
        autoplay.className="media-autoplay";
        autoplay.textContent="点击播放实况";
        autoplay.hidden=true;
        autoplay.onclick=e=>{
          if(e&&e.stopPropagation)e.stopPropagation();
          playCarouselMotion(video,el,{resetEnded:true});
        };
        el.appendChild(autoplay);
        retry.onclick=e=>{
          if(e&&e.stopPropagation)e.stopPropagation();
          const next=retryMediaSrc(video.getAttribute("src"));
          if(next){ video.setAttribute("src",next); try{ video.load(); }catch(err){} }
          retry.hidden=true;
          el.classList.remove("is-broken");
        };
        el.appendChild(retry);
      }else{
        const assetName=`${slide.asset.label}${slide.asset.caption?` · ${slide.asset.caption}`:""}`;
        const open=document.createElement("button");
        open.type="button";
        open.className="carousel-open";
        open.setAttribute("data-asset-index",String(slide.asset.index));
        open.setAttribute("aria-haspopup","dialog");
        open.setAttribute("aria-label",`选择素材：${assetName}`);
        const error=document.createElement("span");
        error.className="media-error";
        error.setAttribute("role","status");
        error.textContent="图片加载失败，点击重试";
        error.hidden=true;
        let img=null;
        let failed=false;
        const setFailed=value=>{
          failed=value;
          error.hidden=!value;
          open.classList.toggle("is-broken",value);
          open.setAttribute("aria-label",value
            ?`${assetName}：图片加载失败，点击重试`
            :`选择素材：${assetName}`);
          if(value)img&&img.setAttribute("aria-hidden","true");
          else if(img)img.removeAttribute("aria-hidden");
        };
        if(slide.asset.url){
          img=document.createElement("img");
          img.className="carousel-img";
          img.alt=slide.asset.caption||slide.asset.label;
          img.setAttribute("loading",i===0?"eager":"lazy");
          img.setAttribute("src",slide.asset.url);
          img.addEventListener("error",()=>setFailed(true));
          img.addEventListener("load",()=>setFailed(false));
          open.appendChild(img);
        }else{
          const ph=document.createElement("span");
          ph.className="asset-thumb-ph";
          ph.setAttribute("aria-hidden","true");
          open.appendChild(ph);
          error.textContent="素材暂无预览地址";
          error.hidden=false;
        }
        open.appendChild(error);
        open.onclick=()=>{
          if(failed){
            const next=retryMediaSrc(img&&img.getAttribute("src"));
            if(next){
              img.setAttribute("src",next);
              img.setAttribute("loading","eager");
              setFailed(false);
            }
            return;
          }
          openMediaLightbox(i);
        };
        el.appendChild(open);
      }
      track.appendChild(el);
    });
    const dots=$("#carouselDots");
    if(dots)dots.innerHTML=slides.map((slide,i)=>
      `<button type="button" class="carousel-dot" data-dot-index="${i}" aria-label="第 ${i+1} 张"></button>`
    ).join("");
    track.dataset.signature=signature;
    carouselState.index=0;
    carouselState.settledIndex=0;
    carouselState.pendingIndex=null;
    carouselState.programmatic=false;
  }
  carouselState.active=true;
  carouselState.slides=slides;
  carouselState.count=slides.length;
  carouselState.vid=String((data&&data.video&&data.video.id)||current||"");
  carouselState.signature=signature;
  box.hidden=false;
  setCarouselIndex(Math.min(carouselState.index,slides.length-1),{scroll:false,silent:true});
}

/* ---- 视频简介：播放器下方纯文本展示，空值不占位 ---- */
const DESCRIPTION_CLAMP=160;
function descriptionOverflows(el){
  return !!(el&&Number.isFinite(el.scrollHeight)&&Number.isFinite(el.clientHeight)
    &&el.scrollHeight>el.clientHeight+1);
}
function applyDescriptionExpansion(){
  const box=$("#videoDescription"), text=$("#videoDescriptionText"), toggle=$("#videoDescriptionToggle");
  const expanded=!!descriptionState.expanded;
  if(box){
    box.classList.toggle("expanded",expanded);
    box.dataset.expanded=String(expanded);
  }
  if(text)text.style.maxHeight=expanded?"min(34dvh, 320px)":"";
  if(toggle){
    toggle.setAttribute("aria-expanded",String(expanded));
    toggle.textContent=expanded?"收起":"展开";
  }
}
function resetDescription(){
  descriptionState={vid:null,text:"",expanded:false};
  const box=$("#videoDescription"), text=$("#videoDescriptionText"), toggle=$("#videoDescriptionToggle");
  if(text){ text.textContent=""; text.style.maxHeight=""; }
  if(box){ box.hidden=true; box.classList.remove("expanded","is-clamped"); box.dataset.expanded="false"; }
  if(toggle){ toggle.hidden=true; toggle.setAttribute("aria-expanded","false"); toggle.textContent="展开"; }
}
function refreshDescriptionToggle(){
  const box=$("#videoDescription"), text=$("#videoDescriptionText"), toggle=$("#videoDescriptionToggle");
  if(!box||!text||!toggle)return;
  const value=descriptionState.text;
  if(!value||box.hidden){ box.classList.remove("is-clamped"); toggle.hidden=true; return; }
  const expanded=descriptionState.expanded;
  const overflow=descriptionOverflows(text);
  const clamped=!expanded&&(value.length>DESCRIPTION_CLAMP||overflow);
  box.classList.toggle("is-clamped",clamped);
  toggle.hidden=!expanded&&value.length<=DESCRIPTION_CLAMP&&!overflow;
  applyDescriptionExpansion();
}
function renderDescription(){
  const box=$("#videoDescription"), text=$("#videoDescriptionText"), toggle=$("#videoDescriptionToggle");
  if(!box||!text)return;
  const value=descriptionOf(data);
  const vid=String((data&&data.video&&data.video.id)||current||"");
  if(!value){ resetDescription(); return; }
  // 只有任务或简介内容变化才回到收起态；重绘/resize 必须保留用户当前展开选择。
  if(descriptionState.vid!==vid||descriptionState.text!==value)
    descriptionState={vid,text:value,expanded:false};
  if(text.textContent!==value)text.textContent=value;
  box.hidden=false;
  applyDescriptionExpansion();
  refreshDescriptionToggle();
}
function toggleDescription(){
  if(!descriptionState.text)return;
  descriptionState.expanded=!descriptionState.expanded;
  applyDescriptionExpansion();
  refreshDescriptionToggle();
}

/* ---- 图片放大查看：复用轮播素材列表与当前索引，不引入第三方库 ---- */
function lightboxImageSlides(){
  return carouselState.slides.map((slide,i)=>({slide,i}))
    .filter(item=>item.slide&&item.slide.type!=="video"
      &&item.slide.asset&&item.slide.asset.url);
}
function carouselSlideIndexForAsset(assetIndex){
  return carouselState.slides.findIndex(slide=>
    slide.asset&&String(slide.asset.index)===String(assetIndex));
}
function renderMediaLightbox(){
  if(!lightboxState.open)return;
  const box=$("#mediaLightbox"), img=$("#mediaLightboxImg");
  const counter=$("#mediaLightboxCounter"), cap=$("#mediaLightboxCaption");
  const prev=$("#mediaLightboxPrev"), next=$("#mediaLightboxNext");
  if(lightboxState.mode==="frames"){
    const items=Array.isArray(lightboxState.items)?lightboxState.items:[];
    if(!items.length){ closeMediaLightbox(); return; }
    const idx=Math.max(0,Math.min(items.length-1,Number(lightboxState.index)||0));
    lightboxState.index=idx;
    const item=items[idx];
    if(img){
      const src=item.src||"";
      if(img.getAttribute("src")!==src)img.setAttribute("src",src);
      img.alt=item.caption||"画面截图";
    }
    if(cap){
      const text=String(item.caption||"").trim();
      cap.textContent=text;
      cap.hidden=!text;
    }
    if(counter)counter.textContent=`${idx+1}/${items.length}${item.ts?` · ${item.ts}`:""}`;
    if(prev)prev.disabled=idx<=0;
    if(next)next.disabled=idx>=items.length-1;
    if(box)box.setAttribute("aria-label",
      `图片放大查看，第 ${idx+1} 张，共 ${items.length} 张`);
    return;
  }
  const order=lightboxImageSlides();
  const item=order.find(entry=>entry.i===lightboxState.index)||order[0];
  if(!item){ closeMediaLightbox(); return; }
  lightboxState.index=item.i;
  const asset=item.slide.asset;
  if(img){
    const src=asset.url||"";
    if(img.getAttribute("src")!==src)img.setAttribute("src",src);
    img.alt=asset.caption||asset.label||"素材图片";
  }
  if(cap){ cap.textContent=""; cap.hidden=true; }
  const total=carouselState.count||order.length;
  if(counter)counter.textContent=`${item.i+1}/${total}`;
  const pos=order.findIndex(entry=>entry.i===item.i);
  if(prev)prev.disabled=pos<=0;
  if(next)next.disabled=pos<0||pos>=order.length-1;
  if(box)box.setAttribute("aria-label",
    `图片放大查看，第 ${item.i+1} 张，共 ${total} 张`);
}
function syncMediaLightbox(){
  if(lightboxState.open&&lightboxState.mode!=="frames")renderMediaLightbox();
}
function openFrameLightbox(items, startIndex){
  if(!Array.isArray(items)||!items.length)return false;
  const idx=Math.max(0,Math.min(items.length-1,Number(startIndex)||0));
  const wasOpen=lightboxState.open;
  lightboxState.open=true;
  lightboxState.mode="frames";
  lightboxState.items=items;
  lightboxState.index=idx;
  const box=$("#mediaLightbox");
  if(!box){ lightboxState.open=false; return false; }
  if(!wasOpen){
    lightboxState.lastFocus=document.activeElement||null;
    renderMediaLightbox();
    if(typeof box.showModal==="function"&&!box.open){
      try{ box.showModal(); }catch(e){ box.setAttribute("open",""); }
    }else if(!box.open)box.setAttribute("open","");
    const close=$("#mediaLightboxClose");
    if(close&&typeof close.focus==="function")
      try{ close.focus({preventScroll:true}); }catch(e){}
  }else renderMediaLightbox();
  box.classList.add("show");
  document.body.classList.add("lightbox-open");
  return true;
}
function openMediaLightbox(index){
  if(!carouselActive())return false;
  const order=lightboxImageSlides();
  if(!order.length)return false;
  const item=order.find(entry=>entry.i===Number(index))||order[0];
  const target=item.i;
  const wasOpen=lightboxState.open;
  lightboxState.open=true;
  lightboxState.mode="carousel";
  lightboxState.items=[];
  lightboxState.index=target;
  if(target!==carouselState.index)setCarouselIndex(target,{user:true});
  else syncCarouselUi();
  const box=$("#mediaLightbox");
  if(!box){ lightboxState.open=false; return false; }
  if(!wasOpen){
    lightboxState.lastFocus=document.activeElement||null;
    renderMediaLightbox();
    if(typeof box.showModal==="function"&&!box.open){
      try{ box.showModal(); }catch(e){ box.setAttribute("open",""); }
    }else if(!box.open)box.setAttribute("open","");
    const close=$("#mediaLightboxClose");
    if(close&&typeof close.focus==="function")
      try{ close.focus({preventScroll:true}); }catch(e){}
  }else renderMediaLightbox();
  box.classList.add("show");
  document.body.classList.add("lightbox-open");
  return true;
}
function closeMediaLightbox(){
  const box=$("#mediaLightbox");
  if(!lightboxState.open&&(!box||!box.open))return;
  lightboxState.open=false;
  lightboxState.index=null;
  lightboxState.mode="carousel";
  lightboxState.items=[];
  const cap=$("#mediaLightboxCaption");
  if(cap){ cap.textContent=""; cap.hidden=true; }
  if(box){
    if(typeof box.close==="function"&&box.open){
      try{ box.close(); }catch(e){ box.removeAttribute("open"); }
    }else box.removeAttribute("open");
    box.classList.remove("show");
  }
  document.body.classList.remove("lightbox-open");
  const last=lightboxState.lastFocus;
  lightboxState.lastFocus=null;
  if(last&&typeof last.focus==="function")
    try{ last.focus({preventScroll:true}); }catch(e){}
  const img=$("#mediaLightboxImg");
  if(img){ img.removeAttribute("src"); img.alt=""; }
}
function lightboxStep(delta){
  if(!lightboxState.open)return;
  if(lightboxState.mode==="frames"){
    const items=Array.isArray(lightboxState.items)?lightboxState.items:[];
    if(!items.length)return;
    const nextIdx=Math.max(0,Math.min(items.length-1,(Number(lightboxState.index)||0)+delta));
    if(nextIdx===lightboxState.index)return;
    lightboxState.index=nextIdx;
    renderMediaLightbox();
    return;
  }
  const order=lightboxImageSlides();
  const pos=order.findIndex(entry=>entry.i===lightboxState.index);
  if(pos<0)return;
  const next=order[Math.max(0,Math.min(order.length-1,pos+delta))];
  if(!next||next.i===lightboxState.index)return;
  lightboxState.index=next.i;
  setCarouselIndex(next.i,{user:true});
  renderMediaLightbox();
}
function mediaLightboxKeydown(e){
  if(!e||!lightboxState.open)return;
  if(e.key==="Escape"){
    if(e.preventDefault)e.preventDefault();
    closeMediaLightbox();
    return;
  }
  if(e.key!=="ArrowLeft"&&e.key!=="ArrowRight")return;
  if(e.preventDefault)e.preventDefault();
  lightboxStep(e.key==="ArrowRight"?1:-1);
}

function renderAssetPreview(){
  const box=$("#assetPreview"), strip=$("#assetStrip");
  if(!box||!strip)return;
  const assets=taskAssets();
  box.hidden=!assets.length;
  renderPlayerCarousel(assets);
  if(!assets.length){ strip.innerHTML=""; strip.dataset.signature=""; return; }
  const title=$("#assetPreviewTitle");
  const hasLive=assets.some(asset=>asset.motion==="live");
  if(title){
    title.textContent=hasLive
      ?`图片与实况素材（${assets.length}）`
      :`图片素材（${assets.length}）`;
  }
  box.setAttribute("aria-label",hasLive?"图片与实况素材预览":"图片素材预览");
  // 实时字幕每来一段都会重绘：素材没变化时不重建缩略图，避免滚动位置与焦点丢失
  const signature=assets.map(asset=>
    `${asset.index}|${asset.label}|${asset.url}|${asset.caption}|${asset.motion}|${asset.motionUrl}`).join("\u0000");
  if(strip.dataset.signature===signature){
    syncCarouselUi();
    return;
  }
  strip.dataset.signature=signature;
  strip.innerHTML=assets.map(asset=>{
    const thumb=asset.url
      ? `<img src="${esc(asset.url)}" alt="" loading="lazy" />`
      : '<span class="asset-thumb-ph" aria-hidden="true"></span>';
    const caption=asset.caption?` title="${esc(asset.caption)}"`:"";
    return `<button type="button" class="asset-thumb" data-asset-index="${asset.index}" aria-haspopup="dialog" aria-label="选择素材：${esc(asset.label)}${asset.caption?"，"+esc(asset.caption):""}"${caption}>`+
      `${thumb}<span class="asset-thumb-label">${esc(asset.label)}</span></button>`;
  }).join("");
  strip.querySelectorAll("[data-asset-index]").forEach(button=>{
    const img=button.querySelector("img");
    let fail=null, failed=false;
    const setFailed=value=>{
      failed=value;
      if(value&&!fail){
        fail=document.createElement("span");
        fail.className="asset-thumb-fail";
        fail.textContent="加载失败，点击重试";
        button.appendChild(fail);
      }
      if(fail)fail.hidden=!value;
      button.classList.toggle("failed",value);
      if(value&&img)img.setAttribute("aria-hidden","true");
      else if(img)img.removeAttribute("aria-hidden");
    };
    if(img){
      img.addEventListener("error",()=>setFailed(true));
      img.addEventListener("load",()=>setFailed(false));
    }
    button.onclick=()=>{
      if(failed){
        const next=retryMediaSrc(img&&img.getAttribute("src"));
        if(next){ img.setAttribute("src",next); setFailed(false); }
        return;
      }
      const assetIndex=button.dataset.assetIndex;
      const slideIndex=carouselSlideIndexForAsset(assetIndex);
      if(slideIndex<0||!openMediaLightbox(slideIndex))selectAsset(assetIndex);
    };
  });
  syncCarouselUi();
}
function render(){
  syncTabSelection();          // 高亮/aria/占位符始终跟随 tab，重绘不得留下旧视图高亮
  updateCurrentTaskRowStatus();
  if(!data)return;
  renderAssetPreview();
  renderDescription();
  const v=data.video;
  const box=$("#videoTags");
  const tags=v.tags||[];
  box.hidden=!tags.length;
  box.innerHTML=tags.slice(0,6).map(t=>`<span class="chip">#${esc(t)}</span>`).join("");
  renderSpeakerTabs();
  renderPane();
  paneScopeKey=carouselScope().key;
  if(!searchActive) updateCounts();
}

function speakerLabel(id){
  const speaker=(data&&data.speakers||[]).find(s=>String(s.id)===String(id));
  if(speaker) return speaker.label;
  const n=Number(id)+1;
  return `说话人${CN_NUMERALS[n-1]||String(n)}`;
}
// AI 自动推断的姓名：标签上给一个轻量徽标，提示可通过改名确认或清除
const AI_SPEAKER_TIP="AI 自动推断，点击改名可确认或清除";
function speakerAiBadge(speaker){
  if(!speaker||speaker.source!=="auto") return "";
  return `<span class="ai-badge" title="${esc(AI_SPEAKER_TIP)}">AI</span>`;
}
function activeView(){ return viewState[tab] || viewState.asr; }
function savePaneScroll(){
  const pane=$("#pane");
  if(pane && viewState[tab]) viewState[tab].scrollTop=pane.scrollTop||0;
}
function resetViewState(){
  VIEW_KEYS.forEach(key=>{
    const view=viewState[key];
    view.seq++;                 // 使在途搜索响应失效
    view.query=""; view.active=false; view.items=[]; view.scrollTop=0; view.error="";
    if(key==="ent") view.filter="all";
  });
  searchActive=false;
  clearTimeout(searchTimer); searchTimer=null;
  const input=$("#search"); if(input) input.value="";
  updateSearchPlaceholder();
}
function updateSearchPlaceholder(){
  const input=$("#search"); if(input) input.placeholder=SEARCH_PLACEHOLDER[tab]||SEARCH_PLACEHOLDER.asr;
}
function updateCounts(){
  if(!data)return;
  $("#sumState").textContent=`分段 ${data.segments.length} · 实体 ${(data.llm_entities||[]).length}`;
}
function renderSpeakerTabs(){
  const scope=carouselScope();
  const allSpeakers=data&&data.speakers||[];
  const scopedSegments=(data&&data.segments||[])
    .filter(seg=>segmentInCurrentScope(seg,scope));
  const speakerIds=new Set(scopedSegments
    .map(seg=>seg.speaker)
    .filter(value=>value!==null&&value!==undefined&&value!=="")
    .map(value=>String(value)));
  const speakers=scope.kind==="all"
    ?allSpeakers
    :allSpeakers.filter(speaker=>speakerIds.has(String(speaker.id)));
  const visible=tab==="asr"&&!searchActive&&speakers.length>0;
  // 当前素材没有该说话人时先解除筛选，避免切到无说话人素材后残留旧过滤。
  if(speakerFilter!==null&&!speakers.some(s=>String(s.id)===String(speakerFilter)))speakerFilter=null;
  // 重绘会销毁当前按钮：先记住焦点所在的说话人 key，重建后把焦点还给新节点
  const focusedEl=document.activeElement;
  const inside=focusedEl&&focusedEl.closest?focusedEl.closest("#speakerTabs"):null;
  const focusedSpeaker=inside&&focusedEl.dataset&&focusedEl.dataset.speaker!==undefined
    ? focusedEl.dataset.speaker:null;
  $("#speakerBar").hidden=!visible;
  if(!visible)return;
  $("#speakerTabs").innerHTML=`<button type="button" class="speaker-tab ${speakerFilter===null?'on':''}" data-speaker="" role="tab" aria-controls="pane" aria-selected="${speakerFilter===null}" tabindex="${speakerFilter===null?0:-1}">完整字幕</button>`+
    speakers.map(s=>{
      const active=String(speakerFilter)===String(s.id);
      const autoTip=s.source==="auto"?` title="${esc(AI_SPEAKER_TIP)}"`:"";
      return `<button type="button" class="speaker-tab ${active?'on':''}" data-speaker="${esc(s.id)}" role="tab" aria-controls="pane" aria-selected="${active}" tabindex="${active?0:-1}"${autoTip}>${esc(s.label)}${speakerAiBadge(s)}</button>`;
    }).join("");
  $("#renameSpeaker").hidden=speakerFilter===null;
  if(focusedSpeaker!==null){
    const tabs=[...$("#speakerTabs").querySelectorAll('[role="tab"]')];
    const target=tabs.find(tab=>tab.dataset.speaker===focusedSpeaker)||
      tabs.find(tab=>tab.getAttribute("aria-selected")==="true");
    if(target)target.focus();
  }
}
$("#speakerTabs").addEventListener("keydown",e=>{
  if(e.key!=="ArrowLeft"&&e.key!=="ArrowRight")return;
  const tabs=[...$("#speakerTabs").querySelectorAll('[role="tab"]')];
  const index=tabs.indexOf(document.activeElement);
  if(index<0)return;
  e.preventDefault();
  const next=tabs[(index+(e.key==="ArrowRight"?1:-1)+tabs.length)%tabs.length];
  next.focus();
});
$("#speakerTabs").onclick=e=>{
  const button=e.target.closest("[data-speaker]");if(!button)return;
  speakerFilter=button.dataset.speaker===""?null:button.dataset.speaker;
  lastActiveIdx=null;renderSpeakerTabs();renderPane();
  // 点击/键盘激活后把焦点明确放到新的选中 tab：Safari 或脚本点击不会自动聚焦
  const selected=$("#speakerTabs").querySelector('[aria-selected="true"]');
  if(selected)selected.focus();
};
/* ---- 说话人改名：原生对话框；取消不发 PUT，空白不提交 ---- */
let renameTarget=null;
function openRenameDialog(){
  const explicitSpeakerId=arguments[0];
  const targetId=(explicitSpeakerId!==undefined&&explicitSpeakerId!==null&&explicitSpeakerId!=="")
    ?String(explicitSpeakerId):(speakerFilter!==null?String(speakerFilter):null);
  if(targetId===null||!data)return;
  const speaker=(data.speakers||[]).find(s=>String(s.id)===targetId);
  renameTarget=targetId;
  const input=$("#renameSpeakerName");
  input.value=speaker?speaker.label:"";
  $("#renameError").textContent="";
  const dialog=$("#renameDialog");
  if(!dialog.open)dialog.showModal();
  input.focus(); input.select();
}
async function submitRename(){
  const target=renameTarget, name=$("#renameSpeakerName").value.trim();
  if(target===null||!current)return;
  if(!name){ $("#renameError").textContent="请输入说话人姓名"; return; }
  const speaker=(data&&data.speakers||[]).find(s=>String(s.id)===String(target));
  const submit=$("#renameSubmit");
  submit.disabled=true;
  $("#renameError").textContent="";
  try{
    await api(`/api/videos/${current}/speakers/${encodeURIComponent(target)}`,{method:"PUT",headers:{"Content-Type":"application/json"},body:JSON.stringify({name})});
  }catch(e){
    $("#renameError").textContent="改名失败："+e.message;
    submit.disabled=false;
    return;
  }
  if(speaker){speaker.name=name;speaker.label=name;speaker.confirmed=true;speaker.source="manual";}
  renameTarget=null;
  submit.disabled=false;
  $("#renameDialog").close();
  renderSpeakerTabs();renderPane();
}
$("#renameSpeaker").onclick=openRenameDialog;
$("#renameForm").addEventListener("submit",e=>{e.preventDefault();submitRename();});
// 一键撤销：清除自动/手动姓名，恢复默认的中文编号标签
async function submitRenameReset(){
  const target=renameTarget, id=current;
  if(target===null||!id)return;
  const btn=$("#renameReset"); if(btn)btn.disabled=true;
  try{
    await api(`/api/videos/${id}/speakers/${encodeURIComponent(target)}`,{method:"DELETE"});
  }catch(e){
    $("#renameError").textContent="清除失败："+e.message;
    if(btn)btn.disabled=false;
    return;
  }
  if(data){
    const speaker=(data.speakers||[]).find(s=>String(s.id)===String(target));
    if(speaker){
      const index=(data.speakers||[]).indexOf(speaker);
      speaker.name=""; speaker.confirmed=false; speaker.source="";
      speaker.label=`说话人${CN_NUMERALS[index]||String(index+1)}`;
    }
  }
  renameTarget=null;
  if(btn)btn.disabled=false;
  $("#renameDialog").close();
  renderSpeakerTabs();renderPane();
}
$("#renameReset").onclick=submitRenameReset;
$("#renameCancel").onclick=()=>{$("#renameDialog").close();renameTarget=null;$("#renameError").textContent="";};
function bindRowAction(el, activate){
  if(!el||typeof activate!=="function")return;
  el.setAttribute("role","button");
  el.setAttribute("tabindex","0");
  el.onclick=()=>activate();
  el.addEventListener("keydown",e=>{
    if(e.key!=="Enter"&&e.key!==" "&&e.key!=="Spacebar")return;
    if(e.preventDefault)e.preventDefault();
    activate();
  });
}
function bindRows(){
  $("#pane").querySelectorAll(".row").forEach(el=>{
    const assetIndex=el.dataset.assetIndex;
    if(el.dataset.liveAsset!==undefined&&el.dataset.liveAsset!=="")
      bindRowAction(el,()=>playLiveSubtitle(el.dataset.liveAsset,+el.dataset.liveStart));
    else if(assetIndex!==undefined&&assetIndex!=="")
      bindRowAction(el,()=>selectAsset(assetIndex));
    else bindRowAction(el,()=>seek(+el.dataset.t));
  });
}
// 首/末段滚动缓冲：半视口减半行高，顶/底滚动位置也能让首/末行完整居中
const PANE_BUFFER='<div class="pane-buffer" aria-hidden="true"></div>';
function paneFrame(html){ return PANE_BUFFER+html+PANE_BUFFER; }
function syncPaneBuffers(){
  const pane=$("#pane"); if(!pane)return;
  const buffers=pane.querySelectorAll(".pane-buffer"); if(!buffers.length)return;
  const rows=pane.querySelectorAll(".row"), half=Math.max(0,pane.clientHeight/2);
  // 缓冲 = 半视口 - 半行高：顶/底滚动位置本身就能让首/末行完整居中
  const pad=row=>row?Math.max(0,half-row.getBoundingClientRect().height/2):0;
  buffers[0].style.height=pad(rows[0])+"px";
  buffers[buffers.length-1].style.height=pad(rows[rows.length-1])+"px";
}
// 各视图只写自己的内容，并在重绘后恢复自己的滚动位置
function setPaneContent(key, html, bind){
  const pane=$("#pane");
  pane.innerHTML=html;
  if(bind)bind(pane);
  followScroll=true;
  pane.scrollTop=(viewState[key]&&viewState[key].scrollTop)||0;
  if(typeof requestAnimationFrame==="function") requestAnimationFrame(()=>{ followScroll=false; });
  else followScroll=false;
}
let dismissedTaskWarnKey="";
function renderTaskWarnBanner(){
  const box=$("#taskWarnBanner"); if(!box)return;
  const v=data&&data.video;
  if(!v||(v.status!=="done"&&v.status!=="processing")){ box.hidden=true; return; }
  const notes=[];
  if(v.error)notes.push(stageDisplay(v.error));
  if(v.status==="done"){
    if(v.ocr_status==="failed"||v.ocr_status==="partial")
      notes.push(visualErrorText(v.ocr_status==="failed"?"画面文字转写失败":"画面文字转写部分完成",v.ocr_error));
    if(v.vision_status==="failed"||v.vision_status==="partial")
      notes.push(visualErrorText(v.vision_status==="failed"?"画面语义转写失败":"画面语义转写部分完成",v.vision_error));
  }
  const msg=notes.filter(Boolean).join("；");
  const key=`${v.id}|${msg}`;
  if(!msg||dismissedTaskWarnKey===key){ box.hidden=true; return; }
  box.hidden=false;
  box.innerHTML=`<span>⚠ ${esc(msg)}</span><button type="button" class="task-warn-close" aria-label="关闭提示">×</button>`;
  const close=box.querySelector(".task-warn-close");
  if(close)close.onclick=()=>{ dismissedTaskWarnKey=key; box.hidden=true; };
}
function transcriptEmptyHtml(){
  const v=data.video||{};
  if(taskContentKind()==="image")
    return '<div class="empty">静态图片任务没有字幕；请在「画面转写」或素材预览中查看</div>';
  if(v.status==="failed")
    return `<div class="empty">字幕转写失败${v.error?`：${esc(v.error)}`:""}</div>`;
  if(v.status==="paused")
    return '<div class="empty">任务已暂停，点击左侧「继续」恢复转写</div>';
  if(v.status==="pending")
    return '<div class="empty">任务排队中，等待前序任务完成…</div>';
  if(v.status==="downloading")
    return '<div class="empty">正在下载视频素材…</div>';
  if(v.status==="awaiting_confirm")
    return '<div class="empty">超长视频等待确认，请在上方横幅点击「继续处理」</div>';
  if(ACTIVE.includes(v.status))
    return '<div class="empty">正在转写字幕…</div>';
  return '<div class="empty">暂无字幕内容（可能仍在处理中，或为纯音乐/静音）</div>';
}
function transcriptScopedEmpty(scope){
  if(scope.kind==="asset"){
    const motion=String(scope.asset&&scope.asset.motion||"still");
    if(motion==="still"||motion==="unknown")
      return taskContentKind()==="image"
        ?transcriptEmptyHtml()
        :'<div class="empty">当前素材为静态图，暂无字幕</div>';
    return '<div class="empty">当前素材暂无字幕</div>';
  }
  if(scope.kind==="video")return '<div class="empty">当前主视频暂无字幕</div>';
  return transcriptEmptyHtml();
}
function renderTranscriptView(){
  const view=viewState.asr;
  if(view.active) return renderSearchResults();
  const scope=carouselScope();
  const source=speakerFilter===null?data.segments
    :data.segments.filter(s=>String(s.speaker)===String(speakerFilter));
  const segments=source.filter(s=>segmentInCurrentScope(s,scope));
  let html;
  if(!segments.length) html=speakerFilter===null
    ?transcriptScopedEmpty(scope):'<div class="empty">该说话人暂无字幕</div>';
  else html=segments.map((s,i)=>isDynamicSubtitle(s)
    ?dynamicSubtitleRowHtml(s,i)
    :`<div class="row" data-t="${s.start}" data-i="${s.idx!=null?s.idx:i}"><div class="ts">${fmt(s.start)}</div>
     <div class="txt">${s.speaker!==null&&s.speaker!==undefined?`<span class="spk" data-speaker-id="${esc(String(s.speaker))}" title="点击改名">${esc(speakerLabel(s.speaker))}</span>`:''}${esc(s.text)}${translateLineHtml(s,i)}</div></div>`).join("");
  setPaneContent("asr",paneFrame(html),()=>{ bindRows(); syncPaneBuffers(); });
}
// 画面文字与画面语义共用一条画面时间轴：按 start 归并，保留各自来源与帧名
function visualTimeline(){
  const items=[];
  (data.ocr||[]).forEach((b,i)=>items.push(Object.assign({},b,{_kind:"ocr",_i:i})));
  (data.visual||[]).forEach((b,i)=>items.push(Object.assign({},b,{_kind:"visual",_i:i})));
  items.sort((a,b)=>Number(a.start||0)-Number(b.start||0)||
    (a._kind===b._kind?a._i-b._i:(a._kind==="ocr"?-1:1)));
  return items;
}
// 画面转写时间轴：优先按帧文件名精确匹配，否则取时间上最接近的抽帧
function nearestFrame(t, frameName){
  const items=framesState.items||[];
  if(frameName){
    const exact=items.find(it=>it&&it.name===frameName);
    if(exact)return exact;
  }
  let best=null, delta=Infinity;
  for(const item of items){
    const d=Math.abs(Number(item.t||0)-(Number(t)||0));
    if(d<delta){ delta=d; best=item; }
  }
  return best;
}
const visualExpandedKeys=new Set();
let visualExpandAll=false;
function visualRowKey(b){
  return `${b._kind||"ocr"}:${b._i!=null?b._i:""}:${b.frame||""}:${b.start!=null?b.start:""}`;
}
function visualRowHtml(b){
  const opts=arguments[1]||{};
  const source=b._kind==="visual"?"画面语义":"画面文字";
  const assetIndex=assetIndexForItem(b);
  const image=assetIndex!==null;
  const asset=image?resolveAsset(assetIndex):null;
  const assetLabel=asset?asset.label:`图${assetIndex}`;
  // 图片条目绝不显示伪造的 00:00，也不提供 seek：点击选择播放器对应素材
  const frame=image?"":`<span class="frame-tag">帧 ${esc(b.frame||"—")}</span>`;
  const verbatim=b.verbatim?`<span class="sub"> 原文：${esc(b.verbatim)}</span>`:"";
  const thumb=image?null:nearestFrame(b.start,b.frame);
  const previewEnd=Number(b.end);
  let thumbImgSrc="", frameUrl="", frameKind="image", thumbLabel="";
  let previewAttr="";
  if(image&&asset){
    thumbImgSrc=asset.url||"";
    frameUrl=asset.motion==="live"?(asset.motionUrl||asset.url):asset.url;
    frameKind=asset.motion==="live"&&asset.motionUrl?"motion":"image";
    thumbLabel=assetLabel;
    if(frameUrl) previewAttr=` data-frame="${esc(frameUrl)}" data-frame-kind="${frameKind}"`;
  }else if(thumb&&thumb.url){
    thumbImgSrc=thumb.url;
    frameUrl=thumb.url;
    thumbLabel=thumb.name||"";
    previewAttr=` data-frame="${esc(thumb.url)}"${Number.isFinite(previewEnd)?` data-frame-end="${previewEnd}"`:""}`;
  }
  const hasStart=b.start!==null&&b.start!==undefined&&b.start!==""&&Number.isFinite(Number(b.start));
  const endAttr=Number.isFinite(previewEnd)?` data-end="${previewEnd}"`:"";
  const position=image?`data-asset-index="${assetIndex}"`:(hasStart?`data-t="${b.start}"${endAttr}`:"");
  const tsText=image?assetLabel:(hasStart?fmt(b.start):"—");
  const ts=image?`<span class="asset-ref">${esc(assetLabel)}</span>`:
    (hasStart?fmt(b.start):'<span class="asset-ref">—</span>');
  const rawText=String(b.text||"");
  const capSnippet=rawText.replace(/\s+/g," ").trim().slice(0,90);
  const thumbCaption=`${tsText} · ${source}${capSnippet?`：${capSnippet}`:""}`;
  const rowKey=visualRowKey(b);
  const isLong=rawText.length>90||rawText.split("\n").length>4;
  const isExpanded=visualExpandAll||visualExpandedKeys.has(rowKey);
  const expandBtn=isLong?`<button type="button" class="visual-expand-btn" data-expand-key="${esc(rowKey)}" aria-expanded="${String(isExpanded)}">${isExpanded?"收起 ▴":"展开全部 ▾"}</button>`:"";
  const thumbBtn=thumbImgSrc
    ?`<button type="button" class="visual-thumb" data-lightbox-src="${esc(thumbImgSrc)}" data-lightbox-ts="${esc(tsText)}" data-lightbox-caption="${esc(thumbCaption)}" title="点击放大查看画面" aria-label="点击放大查看 ${esc(tsText)} 画面"><img src="${esc(thumbImgSrc)}" alt="${esc(thumbLabel||tsText)}" loading="lazy" /><span class="visual-thumb-zoom" aria-hidden="true"><svg class="ico sm"><use href="#i-maximize"/></svg></span></button>`
    :"";
  const textBody=`<div class="txt"><div class="visual-meta"><span class="src-tag src-${b._kind}">${source}</span>${frame}</div><span class="visual-text${isLong&&!isExpanded?" clamped":""}">${esc(rawText)}</span>${verbatim?`<span class="visual-verbatim">${verbatim}</span>`:""}${expandBtn}</div>`;
  if(opts.fused){
    return `<div class="row fused-visual-row" ${position} data-src="${b._kind}"${previewAttr}>
      <div class="ts">${ts}</div>
      <div class="fused-visual-card">${thumbBtn}${textBody}</div>
    </div>`;
  }
  const leftCol=thumbBtn
    ?`<div class="visual-thumb-col">${thumbBtn}<div class="ts">${ts}</div></div>`
    :`<div class="ts">${ts}</div>`;
  return `<div class="row visual-row${thumbBtn?" has-thumb":""}" ${position} data-src="${b._kind}"${previewAttr}>
    ${leftCol}
    ${textBody}</div>`;
}
let visualFilterMode="ocr";
let visualFilterVid=null;
let visualFilterManual=false;
let visualScopeAll=false;
function fusedTimeline(scope){
  const items=[];
  (data.segments||[]).filter(s=>segmentInCurrentScope(s,scope)).forEach((s,i)=>{
    items.push(Object.assign({},s,{start:Number(s.start)||0,_kind:"asr",_i:i,text:s.text||"",speaker:s.speaker}));
  });
  visualTimeline().filter(it=>visualInCurrentScope(it,scope)).forEach(it=>items.push(it));
  items.sort((a,b)=>Number(a.start||0)-Number(b.start||0));
  return items;
}
function fusedRowHtml(item){
  if(item._kind==="asr"){
    if(isDynamicSubtitle(item)) return dynamicSubtitleRowHtml(item, item._i);
    const endAttr=Number.isFinite(Number(item.end))?` data-end="${Number(item.end)}"`:"";
    return `<div class="row" data-t="${item.start}"${endAttr}><div class="ts">${fmt(item.start)}</div>
      <div class="txt"><span class="src-tag">语音</span>${item.speaker!==null&&item.speaker!==undefined?`<span class="spk" data-speaker-id="${esc(String(item.speaker))}" title="点击改名">${esc(speakerLabel(item.speaker))}</span>`:""}${esc(item.text)}</div></div>`;
  }
  return visualRowHtml(item,{fused:true});
}
// 画面类错误前缀去重：后端错误可能已带新旧术语的失败前缀，前端不再重复拼接
const VISUAL_ERROR_RENAMES = [
  ["画面识别失败","画面文字转写失败"], ["画面识别","画面文字转写"],
  ["视觉增强失败","画面语义转写失败"], ["视觉增强","画面语义转写"]
];
function visualErrorText(prefix, err){
  let text=String(err||"").trim();
  for(const [oldName,newName] of VISUAL_ERROR_RENAMES){
    if(text.startsWith(oldName)){ text=newName+text.slice(oldName.length); break; }
  }
  if(!text) return prefix;
  const root=prefix.replace(/(失败|部分完成)$/,"");
  return text.startsWith(root) ? text : `${prefix}：${text}`;
}
function renderVisualView(){
  const view=viewState.ocr;
  if(view.active) return renderSearchResults();
  const v=data.video||{};
  const os=v.ocr_status||((data.ocr||[]).length?"ok":"pending");
  const vs=v.vision_status||"skipped";
  const parts=[];
  const taskIdle=v.status==="paused"||v.status==="pending"||v.status==="downloading"||v.status==="awaiting_confirm";
  if(os==="cancelled") parts.push('<div class="empty">画面文字转写已取消</div>');
  else if(os==="running") parts.push('<div class="empty">正在转写画面文字…</div>');
  else if(os==="pending"){
    parts.push(`<div class="empty">${v.status==="paused"?"任务已暂停，画面文字待恢复":v.status==="awaiting_confirm"?"等待确认后开始画面文字转写":taskIdle?"画面文字转写等待前序步骤完成…":"正在转写画面文字…"}</div>`);
  }
  else if(os==="skipped"){
    const canQuickOcr=v.status==="done"&&current&&taskContentKind()!=="audio";
    parts.push(`<div class="empty">画面文字转写已关闭或已跳过${canQuickOcr?'<br><button type="button" class="btn ghost" id="quickRunOcrBtn" style="margin-top:8px">一键补跑画面文字</button>':""}</div>`);
  }
  else if(os==="failed") parts.push(`<div class="empty">${esc(visualErrorText("画面文字转写失败", v.ocr_error))}</div>`);
  else if(os==="partial") parts.push(`<div class="empty">${esc(visualErrorText("画面文字转写部分完成", v.ocr_error))}</div>`);
  if(vs==="cancelled") parts.push('<div class="empty">画面语义转写已取消</div>');
  else if(vs==="running") parts.push('<div class="empty">画面语义转写进行中…</div>');
  else if(vs==="failed"||vs==="partial")
    parts.push(`<div class="empty">${esc(visualErrorText(vs==="failed"?"画面语义转写失败":"画面语义转写部分完成", v.vision_error))}</div>`);
  const multiSlide=carouselActive();
  const scopeToggle=$("#visualScopeToggle");
  if(scopeToggle){
    scopeToggle.hidden=!multiSlide;
    scopeToggle.textContent=visualScopeAll?"全部素材":"仅当前素材";
    scopeToggle.classList.toggle("on",visualScopeAll);
    scopeToggle.setAttribute("aria-pressed",String(visualScopeAll));
  }
  const scope=(multiSlide&&visualScopeAll)?{kind:"all",key:"all"}:carouselScope();
  const vfBar=$("#visualFilterBar");
  const allVisual=visualTimeline().filter(item=>visualInCurrentScope(item,scope));
  const ocrItems=allVisual.filter(it=>it._kind==="ocr");
  const visItems=allVisual.filter(it=>it._kind==="visual");
  const fusedItems=fusedTimeline(scope);
  if(visualFilterVid!==current){
    visualFilterVid=current;
    visualFilterManual=false;
    visualFilterMode="ocr";
  }
  if(visualFilterMode!=="ocr"&&visualFilterMode!=="visual"&&visualFilterMode!=="fused"){
    visualFilterMode="ocr";
  }
  if(!visualFilterManual&&visualFilterMode==="ocr"&&!ocrItems.length&&visItems.length){
    visualFilterMode="visual";
  }else if(!visualFilterManual&&visualFilterMode==="visual"&&!visItems.length&&ocrItems.length){
    visualFilterMode="ocr";
  }
  if(vfBar){
    vfBar.hidden=false;
    const labels={
      ocr:`画面文字 (${ocrItems.length})`,
      visual:`画面语义 (${visItems.length})`,
      fused:`语音+画面 (${fusedItems.length})`
    };
    vfBar.querySelectorAll(".vf-pill[data-vf]").forEach(btn=>{
      const m=btn.dataset.vf;
      if(labels[m]) btn.textContent=labels[m];
      const on=m===visualFilterMode;
      btn.classList.toggle("on",on);
      btn.setAttribute("aria-pressed",String(on));
    });
    const expAllBtn=$("#visualExpandAllBtn");
    if(expAllBtn){
      expAllBtn.textContent=visualExpandAll?"全部收起":"全部展开";
      expAllBtn.classList.toggle("on",visualExpandAll);
      expAllBtn.setAttribute("aria-pressed",String(visualExpandAll));
    }
  }
  if(visualFilterMode==="fused"){
    if(fusedItems.length) parts.push(fusedItems.map(fusedRowHtml).join(""));
    else if(!parts.length) parts.push('<div class="empty">暂无语音或画面内容</div>');
  }else{
    const timeline=visualFilterMode==="visual"?visItems:ocrItems;
    if(timeline.length) parts.push(timeline.map(it=>visualRowHtml(it)).join(""));
    else if(!parts.length){
      const empty=visualFilterMode==="visual"
        ?"暂无画面语义内容（未开启画面语义或当前素材无结果）"
        :(scope.kind==="asset"?"当前素材暂无画面文字":(scope.kind==="video"?"当前主视频暂无画面文字":"暂无画面文字"));
      parts.push(`<div class="empty">${empty}</div>`);
    }
  }
  setPaneContent("ocr",paneFrame(parts.join("")),pane=>{
    bindRows(); bindFramePreview(pane); syncPaneBuffers();
    const quickOcr=pane.querySelector("#quickRunOcrBtn");
    if(quickOcr)quickOcr.onclick=async()=>{
      await openReprocessDialog(current);
      if($("#reprocessOcr"))$("#reprocessOcr").checked=true;
    };
  });
}
function renderEntityView(){
  const view=viewState.ent;
  if(view.active) return renderSearchResults();
  // 筛选按钮会在重绘中重建：记住焦点来源，重建后把焦点还给同值按钮
  const focusedEl=document.activeElement;
  const inside=focusedEl&&focusedEl.closest?focusedEl.closest("#pane"):null;
  const focusedFilter=inside&&focusedEl.dataset&&focusedEl.dataset.entFilter!==undefined
    ? focusedEl.dataset.entFilter:null;
  const allEnts=data.llm_entities||[];
  const scope=carouselScope();
  const ents=entitiesInCurrentScope();
  const tools=ents.filter(e=>e.type==="tool");
  // 固定九类筛选：全部/工具保持固定在前，其余类别按当前视频实际出现的类型动态追加
  const dynamicTypes=ENTITY_TYPES.filter(type=>type!=="tool"&&ents.some(e=>e.type===type));
  const allowedFilters=["all","tool",...dynamicTypes];
  const filter=allowedFilters.includes(view.filter)?view.filter:"all";
  let html="";
  if(summaryPhase==="running") html+='<div class="empty">AI 正在提取关键实体…</div>';
  else if(summaryPhase==="skipped")
    html+=`<div class="empty">${esc(summaryError||"自动总结已跳过：已有总结正在生成，完成后会自动更新")}</div>`;
  else if(summaryPhase==="failed")
    html+=`<div class="empty">${errHtml(summaryError||"总结生成失败")}</div>`;
  if(ents.length){
    html+='<div class="ent-filters" role="group" aria-label="实体筛选">'
      +`<button type="button" class="ent-filter" data-ent-filter="all" aria-pressed="${filter==="all"}">全部 ${ents.length}</button>`
      +`<button type="button" class="ent-filter" data-ent-filter="tool" aria-pressed="${filter==="tool"}">工具 ${tools.length}</button>`
      +dynamicTypes.map(type=>{
        const count=ents.filter(e=>e.type===type).length;
        return `<button type="button" class="ent-filter" data-ent-filter="${esc(type)}" aria-pressed="${filter===type}">${label(type)} ${count}</button>`;
      }).join("")
      +`<button type="button" class="ent-terms-add" id="entityTermsAdd" title="把本视频的关键实体批量加入字幕热词表">加入热词库</button>`
      +`<button type="button" class="ent-terms-add" id="entityOverviewOpen" title="汇总全部视频的关键实体，按类型查看跳转方式">实体总览</button>`
      +'</div>';
    html+='<div class="ent-legend" aria-hidden="true"><svg class="ent-ico ent-ext"><use href="#i-external"/></svg> 链接 · <svg class="ent-ico"><use href="#i-search"/></svg> 搜索 · <svg class="ent-ico ent-seek"><use href="#i-seek"/></svg> 播放</div>';
    if(filter==="tool"){
      html+=tools.length
        ? `<div class="ent-group">工具 · ${tools.length}</div>`+tools.map(e=>entityChip(e,'')).join("")
        : `<div class="empty">${scope.kind==="all"?"本视频":"当前素材"}没有识别到工具</div>`;
    }else if(filter!=="all"){
      const arr=ents.filter(e=>e.type===filter);
      html+=arr.length
        ? `<div class="ent-group">${label(filter)} · ${arr.length}</div>`+arr.map(e=>entityChip(e,'')).join("")
        : `<div class="empty">${scope.kind==="all"?"本视频":"当前素材"}没有识别到${label(filter)}</div>`;
    }else{
      for(const type of ENTITY_TYPES){
        const arr=ents.filter(e=>e.type===type); if(!arr.length)continue;
        html+=`<div class="ent-group">${label(type)} · ${arr.length}</div>`;
        html+=arr.map(e=>entityChip(e,'')).join("");
      }
    }
  }else if(summaryPhase!=="running"&&summaryPhase!=="failed"&&summaryPhase!=="skipped"){
    html+=allEnts.length&&scope.kind!=="all"
      ?'<div class="empty">当前素材暂无关键实体</div>'
      :'<div class="empty">尚未生成关键实体，请先在右侧生成总结</div>';
  }
  setPaneContent("ent",paneFrame('<div class="ent-wrap">'+html+'</div>'),pane=>{
    const ov=pane.querySelector("#entityOverviewOpen"); if(ov)ov.onclick=()=>openEntityOverview();
    pane.querySelectorAll(".ent-play[data-t]").forEach(el=>{
      el.onclick=()=>playEntityFromButton(el);
    });
    pane.querySelectorAll("[data-ent-filter]").forEach(button=>{
      button.onclick=()=>{
        const next=button.dataset.entFilter||"all";
        viewState.ent.filter=allowedFilters.includes(next)?next:"all";
        viewState.ent.scrollTop=0;
        renderEntityView();
        // 与说话人 tab 一致：重绘后显式把焦点放到新的选中筛选按钮
        const selected=$("#pane").querySelector(`[data-ent-filter="${viewState.ent.filter}"]`);
        if(selected)selected.focus({preventScroll:true});
      };
    });
    const termsBtn=pane.querySelector("#entityTermsAdd");
    if(termsBtn)termsBtn.onclick=()=>addVideoEntitiesToTerms(termsBtn);
  });
  if(focusedFilter!==null){
    const target=$("#pane").querySelector(`[data-ent-filter="${focusedFilter}"]`)||
      $("#pane").querySelector(`[data-ent-filter="${filter}"]`);
    // 焦点恢复不能把 setPaneContent 已恢复的滚动位置滚回顶部
    if(target)target.focus({preventScroll:true});
    const pane=$("#pane");
    if(pane)pane.scrollTop=(viewState.ent&&viewState.ent.scrollTop)||0;
  }
}
function renderSearchResults(){
  const view=viewState[tab];
  const p=$("#pane");
  if(!view)return;
  if(view.error){
    p.innerHTML=`<div class="empty">搜索失败：${esc(view.error)}</div>`;
    $("#sumState").textContent=`搜索失败 · ${VIEW_LABELS[tab]||""}`;
    return;
  }
  const items=view.items||[];
  const hq=esc(view.query||"");
  const srcName={asr:"字幕",ocr:"画面文字",visual:"画面语义",ent:"实体"};
  const html=items.length?items.map(it=>{
    const sname=srcName[it.src]||'结果';
    const txt=esc(it.text||'').replace(new RegExp(hq.replace(/[.*+?^${}()|[\]\\]/g,'\\$&'),'gi'),m=>`<mark>${m}</mark>`);
    const assetIndex=searchAssetIndex(it);
    const asset=assetIndex!==null?resolveAsset(assetIndex):null;
    const assetLabel=asset?asset.label:`图${assetIndex}`;
    const hasStart=it.start!==null&&it.start!==undefined&&it.start!==""&&Number.isFinite(Number(it.start));
    const position=assetIndex!==null?`data-asset-index="${assetIndex}"`:(hasStart?`data-t="${it.start}"`:"");
    const ts=assetIndex!==null?`<span class="asset-ref">${esc(assetLabel)}</span>`:
      (hasStart?fmt(it.start):'<span class="asset-ref">—</span>');
    return `<div class="row search-row" ${position} data-v="${esc(it.video_id)}" data-src="${esc(it.src)}">
      <div class="ts">${ts} <span class="chip">${sname}</span></div><div class="txt">${txt}</div></div>`;
  }).join(''):`<div class="empty">在「${VIEW_LABELS[tab]||""}」中未找到“${hq}”</div>`;
  p.innerHTML=paneFrame(html);
  p.querySelectorAll(".search-row").forEach(el=>{
    const hasTarget=(el.dataset.assetIndex!==undefined&&el.dataset.assetIndex!=="")
      ||(el.dataset.t!==undefined&&el.dataset.t!=="");
    if(!hasTarget)return;   // 无素材定位也无时间：信息行，不伪装成按钮
    bindRowAction(el,()=>{
      if(el.dataset.assetIndex!==undefined&&el.dataset.assetIndex!==""){
        if(el.dataset.v&&el.dataset.v!==current){
          select(el.dataset.v).then(()=>{
            if(current!==el.dataset.v)return;
            selectAsset(el.dataset.assetIndex);
          }).catch(e=>toast("打开任务失败："+e.message,"warn"));
        }else selectAsset(el.dataset.assetIndex);
        return;
      }
      const vid=el.dataset.v, t=+el.dataset.t;
      if(vid && vid!==current){
        select(vid).then(()=>{
          if(current!==vid) return;
          pendingSeek={vid,t};
          consumePendingSeek(vid);
        }).catch(e=>toast("打开任务失败："+e.message,"warn"));
      }
      else seek(t);
    });
  });
  $("#sumState").textContent=`搜索“${(view.query||"").slice(0,20)}” · ${items.length} 条结果`;
  const sc=$("#searchCount");
  if(sc){ sc.textContent=`${items.length} 条`; sc.hidden=false; }
}
function renderPane(){
  if(!data)return;
  renderTaskWarnBanner();
  const vfBar=$("#visualFilterBar");
  if(vfBar)vfBar.hidden=(tab!=="ocr"||searchActive);
  const sc=$("#searchCount");
  if(sc&&!searchActive){ sc.hidden=true; sc.textContent=""; }
  if(tab!=="asr"||searchActive) $("#followCurrent").hidden=true;   // 「回到当前」只属于转写正文
  const view=viewState[tab];
  if(view&&view.active) return renderSearchResults();
  if(tab==="asr") renderTranscriptView();
  else if(tab==="ocr") renderVisualView();
  else renderEntityView();
}

/* ---- 实时转写流（SSE） ---- */
// 事件定序：快照携带当前 seq 后，早于它的「状态类」迟到事件绝不能覆盖新状态；
// 快照不覆盖 ready/speakers/extras/deleted 等一次性事件，握手补发的旧事件仍需放行。
const STREAM_STATE_EVENTS = new Set(["status","stage","summary"]);
// 其他标签页触发新一轮（暂停后继续、中断重试、重新处理）时，后端会清空本轮结果
// 并从 idx=0 重新写入。这些阶段一出现就作废本地旧段与游标，避免新旧两轮混排。
function isNewRoundStage(stage){
  return stage==="继续处理" || stage==="重试中" ||
    (typeof stage==="string" &&
      (stage.startsWith("重新处理中") || stage.endsWith("继续处理")));
}
function roundStageKey(stage){
  return typeof stage==="string"&&stage.startsWith("重新处理中")?"重新处理中":(stage||"");
}
// 这些状态都已停下；再次回到 processing 只能是另一个标签页开了新一轮。
// downloading/pending/processing 是同一轮内的正常推进，不能据此清空。
const ROUND_RESET_STATUSES = new Set(["done","failed","interrupted","awaiting_confirm","paused"]);
function restartRoundFromRemote(){
  const id=current;
  const round=++roundSeq;
  roundPending=!!id;
  stopIdlePoll();
  lastIdx=-1;
  resumeWaitId=null;
  // 新轮次与本地重新处理一致：旧总结、计时和实体都属于上一轮，不能留到新轮次。
  summary=null; summaryPhase="none"; summaryError=""; stopSummaryWatch(); abortSummaryStream();
  ++summarySeq;   // 在途的旧总结响应不得回填新轮次
  stopEntityLinks(); resetTranslationCache(); summaryStageHistory=[];
  hideSummaryElapsed(); setSummaryButtonLabel();
  if(data){
    data.segments=[]; data.ocr=[]; data.visual=[]; data.speakers=[]; data.llm_entities=[];
  }
  resetViewState();   // 旧搜索结果同样属于上一轮，不能留到新轮次
  speakerFilter=null; lastActiveIdx=null;
  followEnabled=true; followSuppressedUntil=0; pendingSeek=null;
  render();
  $("#sumBody").innerHTML='<div class="empty">新一轮处理中…</div>';
  $("#sumModel").textContent='';
  $("#sumState").textContent='';
  closeStream(); streamOn=false;
  if(id) restoreRoundTimeline(id,round);
}
// 新轮次结果用完整时间线恢复，不再依赖 /events?since=0 的 segments_since 1000 条上限。
// 拉取期间实时流保持关闭；恢复后从时间线末尾续流，期间产生的段由 since 补发，不会二次重连。
async function restoreRoundTimeline(id,round){
  let timeline=null;
  try{ timeline=await api(`/api/videos/${id}/timeline`); }catch(e){}
  if(round!==roundSeq||current!==id||!data||!data.video||data.video.id!==id) return;
  if(timeline){
    data.segments=timeline.segments||[];
    data.ocr=timeline.ocr||[];
    data.visual=timeline.visual||[];
    data.speakers=timeline.speakers||[];
    data.llm_entities=timeline.llm_entities||[];
    if(timeline.content_kind!==undefined)data.content_kind=timeline.content_kind;
    if(timeline.manifest!==undefined)data.manifest=timeline.manifest;
    if(timeline.assets!==undefined)data.assets=timeline.assets;
    lastIdx=data.segments.length
      ? Math.max(...data.segments.map(s=>s.idx!=null?s.idx:0)) : -1;
    render();   // 完整时间线立即落到窗格，不等补发
  }
  roundPending=false;
  if(current!==id) return;
  streamOn=true; openStream(id,lastIdx+1,lastSeq);
}
// 只在阶段/状态真正切换时开新轮次：重连快照/事件回放会重复同一阶段，不能反复清空。
function noteStreamStage(stage,status){
  if(!data||!data.video)return false;
  const prevStage=data.video.stage||"";
  const prevStatus=data.video.status||"";
  if(stage!==undefined&&stage!==null)data.video.stage=stage;
  // 时间线恢复期间同一新轮次的快照/阶段回放只更新阶段，不再触发第二次清空与重连。
  if(roundPending&&status==="processing")return false;
  const sameRound=roundStageKey(stage)===roundStageKey(prevStage) &&
    (status===undefined||status===prevStatus);
  const statusRestart=status==="processing"&&ROUND_RESET_STATUSES.has(prevStatus);
  if(!statusRestart&&(!isNewRoundStage(stage)||sameRound))return false;
  restartRoundFromRemote();
  return true;
}
function acceptStreamEvent(m){
  // 服务重启后 snapshot 的 stream_id 会变化，旧 seq 游标必须清零，
  // 否则新进程从低序号重新累计的事件会被当成迟到事件全部吞掉。
  if(m.type==="snapshot"&&m.stream_id!==undefined&&m.stream_id!==null){
    const streamId=String(m.stream_id);
    if(lastStreamId!==null&&lastStreamId!==streamId) lastSeq=0;
    lastStreamId=streamId;
  }
  if(m.seq===null||m.seq===undefined) return true;
  const seq=Number(m.seq);
  if(!Number.isFinite(seq)) return true;
  // 快照是本次连接的服务端当前状态：服务端在 after>current_seq 时会从 0 补发，
  // 快照序号可能低于本地旧游标，必须回退到快照序号，否则补发的新事件会被吞。
  if(m.type==="snapshot"){ lastSeq=seq; return true; }
  if(seq<=lastSeq) return !STREAM_STATE_EVENTS.has(m.type);
  lastSeq=seq;
  return true;
}
function setLive(state){
  const b=$("#liveBadge"); if(!b)return;
  b.hidden=(state==="off");
  b.dataset.state=state;
  b.textContent=state==="retry"?"重连中":state==="live"?"实时":"";
}
function closeStream(){
  if(es){ es.close(); es=null; }
  if(reconnectTimer){ clearTimeout(reconnectTimer); reconnectTimer=null; }
  setLive("off");
}
function updateProgress(pct){
  const bar=document.querySelector(`.job[data-id="${current}"] .bar i`);
  if(bar) bar.style.width=Math.min(100,Math.max(0,pct))+'%';
}
function appendSegmentRow(seg, idx){
  if(speakerFilter!==null&&String(seg.speaker)!==String(speakerFilter))return;
  // 当前轮播素材之外的实时字幕只进数据，不插进中间面板；切回对应素材时会随 renderPane 出现。
  if(!segmentInCurrentScope(seg))return;
  const p=$("#pane");
  const empty=p.querySelector('.empty'); if(empty) p.removeChild(empty);
  const row=document.createElement('div');
  row.className='row live-in'; row.dataset.i=idx;
  if(isDynamicSubtitle(seg)){
    // 实时到达的实况/动图字幕同样是图片来源：显示 动图N + 片段内 MM:SS，点击播放实况
    const asset=dynamicSubtitleAsset(seg);
    const label=String(seg.source_label||(asset&&asset.label)||"").trim();
    const ref=asset?asset.index:(seg.source_ref||seg.source_label||"");
    row.dataset.liveAsset=String(ref);
    row.dataset.liveStart=Number(seg.start)||0;
    row.setAttribute("data-live-asset",String(ref));
    row.setAttribute("data-live-start",Number(seg.start)||0);
    row.innerHTML=`<div class="ts"><span class="asset-ref">${esc(label)}</span><span class="seg-time">${fmt(seg.start)}</span></div><div class="txt">${esc(seg.text)}</div>`;
    row.onclick=()=>playLiveSubtitle(ref,seg.start);
  }else{
    row.dataset.t=seg.start;
    row.innerHTML=`<div class="ts">${fmt(seg.start)}</div><div class="txt">${seg.speaker!==null&&seg.speaker!==undefined?`<span class="spk">${esc(speakerLabel(seg.speaker))}</span>`:''}${esc(seg.text)}</div>`;
    row.onclick=()=>seek(seg.start);
  }
  const before=[...p.querySelectorAll('.row')].find(el=>+el.dataset.i>idx);
  const buffers=p.querySelectorAll('.pane-buffer'), bottom=buffers[buffers.length-1];
  if(before) p.insertBefore(row,before);
  else if(bottom) p.insertBefore(row,bottom);
  else p.appendChild(row);
  syncPaneBuffers();
}
function onSegment(m){
  if(modelDownloadNote) modelDownloadNote="";
  if(data&&data.video){
    if(m.progress!=null) data.video.progress=m.progress;
    if(m.stage!==undefined) data.video.stage=m.stage;
  }
  if(m.progress!=null) updateProgress(m.progress);   // 重复段也不能阻断进度条刷新
  updateCurrentTaskRowStatus({announce:false});
  if(!data) return;
  // idx=0 一定是新一轮的第一段（重新处理/重试/让出后从头继续）：旧段与游标全部作废。
  // 即使跨标签页的阶段事件没收到，也不会把旧段和新段混在一起。
  if(m.idx===0 && lastIdx>=0){
    data.segments=[]; lastIdx=-1; resumeWaitId=null; render();
  }else if(resumeWaitId===current){
    // 原地继续：idx>lastIdx 视为新一轮正常推进；旧段/重复事件继续等待，不误判
    if(m.idx>lastIdx){ resumeWaitId=null; }
    else { return; }
  }
  if(m.idx<=lastIdx) return;
  const seg=Object.assign({},m.segment,{idx:m.idx});
  if(!data.segments.some(s=>s.idx===m.idx)){
    const pos=data.segments.findIndex(s=>s.idx>m.idx);
    if(pos<0) data.segments.push(seg); else data.segments.splice(pos,0,seg);
  }
  lastIdx=Math.max(lastIdx,m.idx);
  // 搜索态 pane 归所属视图的搜索结果所有：只更新数据，不写计数、不插行
  if(!searchActive)updateCounts();
  if(tab==='asr'&&!searchActive) appendSegmentRow(seg,m.idx);
}
function onReady(id){
  if(current!==id)return;
  const p=$("#player");
  // 步骤3：SSE 补发可能重放 ready；若播放器已指向本任务则不再重载，避免视频回到 0 秒
  const want=`/api/videos/${id}/stream`;
  if(p.src && p.src.indexOf(want)>=0 && p.readyState>0){ showPlayerPh(null); return; }
  p.src=want; p.load(); showPlayerPh(null);   // ready=视频文件已就绪，撤掉占位层
  if(playerControlsSync)playerControlsSync();
  consumePendingSeek(id);
}
// 说话人到达时就地补标签：不重建 pane，保留滚动位置与当前行高亮
function syncPaneSpeakers(){
  if(!data||searchActive||tab!=='asr')return;
  $("#pane").querySelectorAll(".row").forEach(el=>{
    const idx=Number(el.dataset.i);
    const seg=data.segments.find(s=>s.idx===idx);
    const txt=el.querySelector(".txt"); if(!seg||!txt)return;
    let spk=txt.querySelector(".spk");
    if(seg.speaker===null||seg.speaker===undefined){ if(spk)spk.remove(); return; }
    if(!spk){ spk=document.createElement("span"); spk.className="spk"; txt.insertBefore(spk,txt.firstChild||null); }
    spk.textContent=speakerLabel(seg.speaker);
  });
}
function onSpeakers(m){
  if(!data)return;
  (m.speakers||[]).forEach((sp,i)=>{
    const s=data.segments.find(x=>x.idx===i);if(s)s.speaker=sp;
  });
  if(m.speaker_defs)data.speakers=m.speaker_defs;
  renderSpeakerTabs();syncPaneSpeakers();
  if(!searchActive)updateCounts();
}
async function onExtras(){
  const id=current; if(!id)return;
  try{
    const d=await api(`/api/videos/${id}/timeline`);
    if(current!==id||!data||data.video.id!==id)return;
    data.ocr=d.ocr; data.visual=d.visual||[]; render();
  }catch(e){}
}
function onSnapshot(m){
  if(current!==m.id)return;
  // 另一个标签页触发的新轮次会以快照阶段到达，同样要立即作废旧段。
  noteStreamStage(m.stage,m.status);
  if(data&&data.video){
    Object.assign(data.video,{status:m.status,stage:m.stage,progress:m.progress,error:m.error});
    if(m.ocr_status) data.video.ocr_status=m.ocr_status;
    if(m.ocr_error!==undefined) data.video.ocr_error=m.ocr_error;
    if(m.vision_status) data.video.vision_status=m.vision_status;
    if(m.vision_error!==undefined) data.video.vision_error=m.vision_error;
  }
  updateCurrentTaskRowStatus({announce:true});
  updateProgress(m.progress||0);
  renderTaskWarnBanner();
  if(m.status==='failed'||m.status==='interrupted'||m.status==='awaiting_confirm'){closeStream();streamOn=false;}
  loadList();
  if(m.summary&&m.summary.status&&m.summary.status!=='none')
    onSummary({id:m.id,...m.summary});
}
function onStatus(m){
  // 其他标签页触发的继续/重试/重新处理：先按新轮次清空旧段和游标，再更新状态。
  noteStreamStage(m.stage,m.status);
  if(m.status==='failed'||m.status==='done') modelDownloadNote="";
  if(data&&data.video){
    data.video.status=m.status;
    if(m.stage!==undefined)data.video.stage=m.stage;
    if(m.progress!=null)data.video.progress=m.progress;
    if(m.error!==undefined)data.video.error=m.error;
  }
  updateCurrentTaskRowStatus({announce:true});
  renderTaskWarnBanner();
  if(m.status==='failed'){
    closeStream(); streamOn=false;   // 终态不再重连，避免无意义的重试循环
    loadList(); }
  else if(m.status==='interrupted'||m.status==='awaiting_confirm'){
    closeStream(); streamOn=false;   // 终态改由低频探活感知其他标签页的新轮次
    loadList();
  }
  else if(m.status==='paused'){ loadList(); }
  else if(isNewRoundStage(m.stage)){ loadList(); }
}
function setSummaryElapsed(start){
  const el=$("#sumElapsed"); if(!el)return;
  const st=start instanceof Date?start:(_parseTs(String(start||""))||new Date());
  el.dataset.start=st.toISOString();
  el.hidden=false; el.className="chip-elapsed live";
  el.textContent=`⏱ ${fmtElapsed(Date.now()-st)}`;
}
function hideSummaryElapsed(){
  const el=$("#sumElapsed"); if(!el)return;
  el.hidden=true; el.className="chip-elapsed"; el.textContent=""; delete el.dataset.start;
}
function setSummaryTotal(s){
  const el=$("#sumElapsed"); if(!el)return;
  const total=Number(s&&s.scoring&&s.scoring.total_ms);
  if(Number.isFinite(total)&&total>=0){
    el.hidden=false; el.className="chip-elapsed";
    el.textContent=`总结耗时 ${(total/1000).toFixed(1)}s`;
    delete el.dataset.start;
  }else hideSummaryElapsed();
}
function summaryStart(){
  const finished=_parseTs(data&&data.video&&data.video.finished_at);
  const age=finished?Date.now()-finished.getTime():Infinity;
  // 自动总结紧跟任务完成；超过 10 分钟的旧完成时间不拿来冒充本轮总结起点
  return age>=0&&age<600000?finished:new Date();
}
function showSummaryPending(opts={}){
  summaryPhase="running"; summaryError="";
  $("#sumModel").textContent='生成中…';
  $("#sumBody").innerHTML=opts.manual
    ? '<div class="empty">正在生成总结…</div>'
    : '<div class="empty">视频分析完成，AI 正在生成总结…<br>完成后自动显示</div>';
  setSummaryElapsed(opts.since||summaryStart());
}
function showSummarySkipped(msg){
  summaryPhase="skipped"; summaryError=String(msg||"");
  hideSummaryElapsed();
  $("#sumModel").textContent='已跳过';
  const text=summaryError||"自动总结已跳过：已有总结正在生成，完成后会自动显示，无需重复点击";
  const body=/跳过/.test(text)?text:`自动总结已跳过：${text}`;
  $("#sumBody").innerHTML=`<div class="empty">${esc(body)}</div>`;
  setSummaryButtonLabel();
}
// step34 P2：错误文案拆分——主消息友好显示，技术详情折叠，不让英文 JSON 糊满界面
function errDetail(msg){
  const m=String(msg||'');
  const i=m.indexOf('｜详情：');
  return i<0 ? {main:m||'未知错误', detail:''}
             : {main:m.slice(0,i), detail:m.slice(i+4)};
}
function errHtml(msg){
  const {main,detail}=errDetail(msg);
  return `<div>${esc(main)}</div>`+(detail?`<details class="err-detail"><summary>查看详情</summary><pre>${esc(detail)}</pre></details>`:'');
}
function showSummaryError(msg){
  summaryPhase="failed"; summaryError=String(msg||"未知错误");
  hideSummaryElapsed();
  $("#sumModel").textContent='生成失败';
  $("#sumBody").innerHTML=`<div class="empty">${errHtml(msg)}<br>可点击右上角按钮重试</div>`;
  setSummaryButtonLabel();
}
function stopSummaryWatch(){
  if(summaryTimer){clearInterval(summaryTimer);summaryTimer=null;}
  summaryWatch++;   // 使在途轮询响应失效，切任务后不会再写回旧总结
}
function watchSummary(id){
  if(appShutdown)return;
  stopSummaryWatch();
  const watch=summaryWatch;   // 轮询代次：切任务/新总结后旧响应直接丢弃
  let tries=0;
  summaryTimer=setInterval(async()=>{
    if(appShutdown||watch!==summaryWatch||current!==id) return;
    if(++tries>60){
      stopSummaryWatch();
      showSummaryError("总结生成超时：后台可能仍在生成，可点击右上角「生成总结」重试，或稍后重新打开任务查看");
      return;
    }
    try{
      const s=await api(`/api/videos/${id}/summary`);
      if(appShutdown||watch!==summaryWatch||current!==id) return;
      if(s.status==='done'&&s.overview){ summary=s; summaryPhase="done";
        summaryError=s.error||""; renderSummary();
        if(data){ data.llm_entities=s.entities||[]; updateCounts();
          if(tab==='ent'&&!searchActive) renderPane(); }
        stopSummaryWatch();closeStream();streamOn=false; }
      else if(s.status==='failed'){ showSummaryError(s.error);
        stopSummaryWatch();closeStream();streamOn=false; }
      else if(s.status==='skipped'){ showSummarySkipped(s.error);
        stopSummaryWatch();closeStream();streamOn=false; }
    }catch(e){}
  },3000);
}
function onSummary(m){
  if(current!==m.id)return;
  if(m.status==='running'){ showSummaryPending({since:m.started_at||summaryStart()}); watchSummary(m.id); return; }
  stopSummaryWatch();
  if(m.status==='failed'){ showSummaryError(m.error); }
  else if(m.status==='done'){ loadSummary(); }
  else if(m.status==='skipped'){ showSummarySkipped(m.error); }
  closeStream(); streamOn=false;
  syncIdlePoll();   // 总结结束后终态任务继续低频探活，等待其他标签页新轮次
}
async function onDone(id){
  if(current!==id)return;
  modelDownloadNote="";
  // 不关闭流：自动总结由后台线程完成，稍后会推送 summary 终态
  try{ const d=await api(`/api/videos/${id}/timeline`); if(d.video.id===current){data=d;render();} }catch(e){}
  if(current!==id) return;   // 拉取期间已切走：不得改写当前任务的总结区
  if(autoSummaryEnabled){ showSummaryPending(); watchSummary(id); }
  else showSummarySkipped("已关闭自动总结，可在右侧手动点击生成");
  loadList();
}
function onDeleted(id){
  if(current!==id)return;
  clearDeletedTaskView('任务已删除');
  loadList();
}
function onOcrStatus(m){
  if(current!==m.id||!data)return;
  data.video.ocr_status=m.status;
  data.video.ocr_error=m.error||"";
  // 真实帧进度：事件带才落库；缺字段时清掉旧值，避免沿用上一轮或虚构 0/0
  ["frames_total","frames_done","frames_reused"].forEach(key=>{
    const raw=key==="frames_reused"&&m.frames_reused==null?m.reused:m[key];
    const n=Number(raw);
    if(raw!=null&&raw!==""&&Number.isFinite(n)) data.video[key]=n;
    else delete data.video[key];
  });
  updateCurrentTaskRowStatus({announce:false});
  if(tab==='ocr'&&!searchActive) renderPane();
}
// ocr_progress 只带帧数，不改变状态：沿用当前 ocr_status
function onOcrProgress(m){
  if(!data)return;
  onOcrStatus(Object.assign({},m,{status:(data.video&&data.video.ocr_status)||"running"}));
}
function onVisionStatus(m){
  if(current!==m.id||!data)return;
  data.video.vision_status=m.status;
  data.video.vision_error=m.error||"";
  updateCurrentTaskRowStatus({announce:true});
  if(tab==='ocr'&&!searchActive)renderPane();
}
function openStream(id, since, after){
  closeStream();
  // 带上上次的进程级 stream_id：服务重启后即使 after 看似有效，服务端也能识别
  // 旧进程游标并从 0 补发 ready/extras 等一次性事件。
  const streamId=lastStreamId?`&stream_id=${encodeURIComponent(lastStreamId)}`:"";
  const source=new EventSource(appTokenUrl(
    `/api/videos/${id}/events?since=${since}&after=${after}${streamId}`));
  es=source;
  setLive("live");
  es.onmessage=evt=>{
    // 任务已切换/旧连接残留：事件仍按发生时判断归属，绝不写进当前任务
    if(es!==source || !streamOn || current!==id) return;
    let m; try{m=JSON.parse(evt.data)}catch(e){return}
    if(!acceptStreamEvent(m)) return;
    switch(m.type){
      case 'snapshot': onSnapshot(m); break;
      case 'segment': onSegment(m); break;
      case 'ready': onReady(id); break;
      case 'stage':
      case 'progress':
                    if(m.stage!==undefined) noteStreamStage(m.stage);
                    if(data&&data.video){
                      if(m.stage!==undefined)data.video.stage=m.stage;
                      if(m.progress!=null)data.video.progress=m.progress;
                    }
                    updateCurrentTaskRowStatus({announce:m.type==='stage'});
                    if(m.progress!=null) updateProgress(m.progress); break;
      case 'speakers': onSpeakers(m); break;
      case 'speaker_names':
                    if(m.status==='failed'&&m.error){
                      if(data&&data.video)data.video.error=data.video.error?(data.video.error+"；"+m.error):m.error;
                      renderTaskWarnBanner();
                      updateCurrentTaskRowStatus({announce:true});
                      toast(m.error,'warn');
                    } break;
      case 'extras': if(m.progress!=null&&data&&data.video)data.video.progress=m.progress;
                     if(m.progress!=null)updateProgress(m.progress);
                     onExtras(); break;
      case 'ocr': loadList(); break;
      case 'ocr_status':onOcrStatus(m); break;
      case 'ocr_progress':onOcrProgress(m); break;
      case 'vision_status':onVisionStatus(m); break;
      case 'vision_progress':
                    if(m.phase==='batch'&&m.total>0&&data&&data.video){
                      data.video.vision_progress=`${m.current}/${m.total}`;
                      updateCurrentTaskRowStatus({announce:false});
                    } break;
      case 'status': onStatus(m); break;
      case 'summary': onSummary(m); break;
      case 'summary_stage': showSummaryStage(summaryEventStage(m)); break;
      case 'done': onDone(id); break;
      case 'cover': loadList(); break;
      case 'model_download': onModelDownload(m); break;
      case 'deleted': onDeleted(id); break;
    }
  };
  // 主动重建而非用浏览器自动重连：必须把最新 since/after 带上，否则会重复推送
  es.onerror=()=>{
    if(es!==source) return;          // 旧连接/已被新流替换：不得触发重连
    es.close(); es=null;
    if(streamOn && current===id){ setLive("retry"); }
    if(streamOn && current===id && !reconnectTimer){
      reconnectTimer=setTimeout(()=>{
        reconnectTimer=null;
        if(streamOn && current===id) openStream(id, Math.max(0,lastIdx+1), lastSeq);
      }, 1500);
    }
  };
}

/* ---- AI 总结 ---- */
const scoreCls=n=>n>=85?'high':(n>=70?'mid':'low');
const scoreHtml=n=>`<span class="score ${scoreCls(n)}" title="重要度 ${n}/100">${n}</span>`;
const SUMMARY_LABEL_IDLE="生成总结", SUMMARY_LABEL_REDO="重新生成总结";
function setSummaryButtonLabel(){
  const label=$("#sumRefreshLabel");
  if(label) label.textContent=(summary&&summary.overview)?SUMMARY_LABEL_REDO:SUMMARY_LABEL_IDLE;
}
async function loadSummary(pending=false){
  const id=current; if(!id)return;
  const seq=++summarySeq;   // 总结代次：晚到的旧总结不得覆盖当前任务
  if(!pending) $("#sumBody").innerHTML='<div class="empty">加载总结…</div>';
  try{
    const s=await api(`/api/videos/${id}/summary`);
    if(seq!==summarySeq||current!==id) return;
    if(s.status==="done"&&s.overview){
      summary=s; summaryPhase="done"; summaryError=s.error||""; renderSummary();
      // 总结完成：自动为没有官网链接的实体联网匹配链接（后台执行，结果按任务缓存）
      syncEntityLinks(id);
      // 同步中间「实体」tab 的数据源，保证两处实体分类一致
      if(data){ data.llm_entities=s.entities||[]; updateCounts();
        if(tab==='ent'&&!searchActive) renderPane(); }
    }
    else if(s.status==="running"){ showSummaryPending({since:s.started_at||summaryStart()}); watchSummary(id); }
    else if(s.status==="skipped"){ showSummarySkipped(s.error); }
    else if(pending) showSummaryPending();
    else if(s.status==="failed"){ summaryPhase="failed";
      summaryError=s.error||'未知错误'; showSummaryError(s.error||'未知错误'); }
    else { summaryPhase="none"; hideSummaryElapsed();
      $("#sumBody").innerHTML='<div class="empty">尚未生成总结<br>点击右上角「生成总结」由大模型总结</div>'; }
  }catch(e){
    if(seq!==summarySeq||current!==id) return;
    summaryPhase="none"; hideSummaryElapsed();
    $("#sumBody").innerHTML='<div class="empty">总结加载失败</div>';
  }
  setSummaryButtonLabel();
}
function renderSummary(animate){
  if(!summary)return;
  const s=summary;
  summaryPhase="done";
  summaryError=s.error||"";
  setSummaryTotal(s);
  $("#sumModel").textContent=(s.model||"大模型")+" · AI 生成";
  let html='<div class="sum-body'+(animate?" sum-enter":"")+'">';
  // 第1批-2：上次生成失败但保留了旧总结时，给出提示（不阻断查看旧结果）
  if(s.error && s.overview) html+=`<div class="sum-note" style="color:var(--warn)">上次生成失败：${errHtml(s.error)}（下方为之前成功的结果）</div>`;
  if(s.overview) html+=`<div class="sum-sec"><h4>全文概要</h4><div class="sum-overview">${esc(s.overview)}</div></div>`;
  if(s.chapters?.length) html+=`<div class="sum-sec"><h4>章节速览</h4>${s.chapters.map(c=>
    `<div class="sum-chapter" data-t="${c.t||0}"><b><span class="t" style="color:var(--accent-ink)">${fmt(c.t||0)}</span> ${esc(c.title||'')}</b>${scoreHtml(c.score||0)}<p>${esc(c.summary||'')}</p></div>`).join("")}</div>`;
  if(s.highlights?.length) html+=`<div class="sum-sec"><h4>要点速览</h4>${s.highlights.map(h=>{
    const o=typeof h==='string'?{text:h,t:0,score:0}:h;
    return `<div class="sum-item" data-t="${o.t||0}"><div class="body"><span class="t">${fmt(o.t||0)}</span>${esc(o.text||'')}</div>${scoreHtml(o.score||0)}</div>`;
  }).join("")}</div>`;
  if(s.entities?.length){
    html+='<div class="sum-sec"><h4>关键实体</h4>';
    html+='<div class="ent-legend" aria-hidden="true"><svg class="ent-ico ent-ext"><use href="#i-external"/></svg> 链接 · <svg class="ent-ico"><use href="#i-search"/></svg> 搜索 · <svg class="ent-ico ent-seek"><use href="#i-seek"/></svg> 播放</div>';
    for(const type of ENTITY_TYPES){
      const arr=s.entities.filter(e=>e.type===type); if(!arr.length)continue;
      html+=`<div style="font-size:var(--fs-aux);color:var(--text-3);margin:var(--s2) 0 var(--s1)">${label(type)} · ${arr.length}</div>`;
      html+=arr.map(e=>entityChip(e,'')).join("");
    }
    html+='</div>';
  }
  if(s.takeaways?.length) html+=`<div class="sum-sec"><h4>结论与行动项</h4>${s.takeaways.map(t=>
    `<div class="takeaway">${esc(t)}</div>`).join("")}</div>`;
  const sourceLinks=(s.sources||[]).filter(src=>safeUrl(src.url));
  if(sourceLinks.length) html+=`<div class="sum-sec"><h4>联网参考来源</h4>${sourceLinks.map(src=>
    `<a class="src-link" href="${esc(safeUrl(src.url))}" target="_blank" rel="noopener noreferrer"><svg class="ico sm" aria-hidden="true"><use href="#i-arrow-up-right"/></svg> ${esc(src.title||src.url)}</a>`).join("")}</div>`;
  const sc=s.scoring||{};
  html+=`<div class="sum-note">重要度 0–100（实体≥${sc.min_entity||50}、要点≥${sc.min_highlight||45}）：≥85 核心 · 70–84 重点 · 50–69 提及；未通过原文验证的结果已隐藏。</div>`;
  if(Number.isFinite(sc.total_ms)) html+=`<div class="sum-note">总结耗时 ${(sc.total_ms/1000).toFixed(1)}s · 检索 ${(sc.search_ms/1000).toFixed(1)}s · 分段 ${(sc.map_ms/1000).toFixed(1)}s · 汇总 ${(sc.reduce_ms/1000).toFixed(1)}s</div>`;
  if(sc.layered) html+=`<div class="sum-note">已对全部 ${sc.segments_total||0} 段做分层总结（覆盖开头/中间/结尾）${sc.degraded?'；部分分段分析失败，已自动降级为均匀采样':'；耗时与调用次数高于短视频'}。</div>`;
  const usage=sc.usage||{};
  const totalTokens=Number(usage.total_tokens)||0;
  if(totalTokens>0) html+=`<div class="sum-note">本次 Token：输入 ${Number(usage.prompt_tokens)||0} · 输出 ${Number(usage.completion_tokens)||0} · 合计 ${totalTokens}</div>`;
  html+='</div>';
  $("#sumBody").innerHTML=html;
  $("#sumBody").querySelectorAll("[data-t]").forEach(el=>{
    if(el.classList.contains("ent-play"))el.onclick=()=>playEntityFromButton(el);
    else bindRowAction(el,()=>seek(+el.dataset.t));
  });
  setSummaryButtonLabel();
}
const refreshBtn=$("#sumRefresh"), refreshHTML=refreshBtn.innerHTML;
// 总结流只展示服务端真实阶段；没有事件时保持通用等待文案，不伪造 token 或百分比
function abortSummaryStream(){
  if(summaryAbort){ try{ summaryAbort.abort(); }catch(e){} }
  summaryAbort=null;
}
const SUMMARY_PHASE_TEXT={prepare:"准备总结…",map_start:"开始分段分析…",map:"分段分析中…",
  map_done:"分段分析完成",reduce:"汇总生成总结…",receiving:"正在接收总结…",
  retry:"正在重试…",fallback:"服务端不支持流式，转为普通生成…",done:"总结完成"};
function summaryEventStage(evt){
  const phase=String(evt.phase||"").toLowerCase();
  let stage=String(evt.stage||evt.message||"").trim();
  if(!stage){
    if(phase==="map"&&Number(evt.total)>0&&Number(evt.current)>0)
      stage=`分段分析中（${evt.current}/${evt.total}）…`;
    else if(phase==="map_done"&&Number(evt.chunks_total)>0)
      stage=`分段分析完成（成功 ${Number(evt.chunks_ok)||0}/${evt.chunks_total}${evt.degraded?"，已降级采样":""}）`;
    else if(phase==="retry"&&evt.reason)
      stage=`正在重试（${String(evt.reason).slice(0,60)}）…`;
    else stage=SUMMARY_PHASE_TEXT[phase]||"";
  }
  if(stage&&phase==="receiving"){
    const chars=Number(evt.chars);
    if(Number.isFinite(chars)&&chars>0)stage+=`（${chars} 字）`;
  }
  return stage;
}
function showSummaryStage(stage){
  const text=String(stage||"").trim();
  if(!text)return;
  summaryStageHistory.push(text);
  if(summaryStageHistory.length>50)summaryStageHistory.shift();
  summaryPhase="running";
  const state=$("#sumState"); if(state)state.textContent=text;
  const model=$("#sumModel"); if(model)model.textContent="生成中…";
  const body=$("#sumBody"); if(body)body.innerHTML=`<div class="empty">${esc(text)}</div>`;
}
async function summarizeViaStream(id,seq){
  abortSummaryStream();
  const controller=typeof AbortController!=="undefined"?new AbortController():null;
  summaryAbort=controller;
  try{
    const response=await fetch(`/api/videos/${id}/summarize/stream?force=1`,{
      method:"POST",
      headers:withAppToken({"Content-Type":"application/json","Accept":"text/event-stream, application/x-ndjson"}),
      body:"{}",
      signal:controller?controller.signal:undefined
    });
    if(seq!==summarySeq||current!==id)return null;
    if(!response.ok)throw await responseError(response);
    let result=null, streamError="";
    const handleDone=evt=>{
      result=evt.summary||evt.result||evt.data||(evt.overview?evt:null);
      return false;
    };
    await readStreamResponse(response,evt=>{
      if(seq!==summarySeq||current!==id)return false;
      const type=String(evt.type||evt.event||"").toLowerCase();
      if(!type&&evt.status){
        const state=String(evt.status).toLowerCase();
        if(state==="done"||state==="completed")return handleDone(evt);
        if(state==="error"||state==="failed"){
          streamError=String(evt.message||evt.error||"总结失败");
          return false;
        }
      }
      if(type==="status"){
        const stage=summaryEventStage(evt);
        if(stage)showSummaryStage(stage);
        return true;
      }
      if(type==="delta")return true;   // 结构化总结不把 token 流当作进度
      if(type==="done")return handleDone(evt);
      if(type==="error"){
        streamError=String(evt.message||evt.error||"总结失败");
        return false;
      }
      if(evt.overview&&evt.status==="done")return handleDone(evt);
      return true;
    });
    if(seq!==summarySeq||current!==id)return null;
    if(streamError)throw new Error(streamError);
    if(result)return result;
    // 服务端只推送状态、总结已落库：按同一任务读取最终结果
    return await api(`/api/videos/${id}/summary`);
  }finally{
    if(summaryAbort===controller)summaryAbort=null;
  }
}
refreshBtn.onclick=async()=>{
  const id=current; if(!id)return;
  const seq=++summarySeq;   // 手动重新生成同样受代次保护
  summaryStageHistory=[];
  refreshBtn.disabled=true; refreshBtn.innerHTML='生成中…';
  showSummaryPending({manual:true, since:new Date()});
  try{
    const s=await summarizeViaStream(id,seq);
    if(seq!==summarySeq||current!==id) return;
    if(!s)return;
    summary=s; renderSummary(true);
    // 手动生成成功后同步中间「实体」面板（与 loadSummary/watchSummary 同一契约）
    if(data){ data.llm_entities=s.entities||[]; updateCounts();
      if(tab==='ent'&&!searchActive) renderPane(); }
    // 新实体同样需要联网匹配链接：右侧与中间面板都依赖这一步。
    syncEntityLinks(id); }
  catch(e){
    if(seq!==summarySeq||current!==id) return;
    // step34 P4：409=正在生成中（正常并发保护），不当成失败吓唬用户
    if(e.status===409 || /正在生成中/.test(e.message||'')){
      showSummarySkipped('总结正在生成中，请稍候…完成后会自动显示，无需重复点击');
      watchSummary(id);
    }else{
      showSummaryError(e.message);
    }
  }
  finally{ refreshBtn.disabled=false; refreshBtn.innerHTML=refreshHTML; setSummaryButtonLabel(); }
};

function centerActiveSubtitle(){
  const pane=$("#pane"), on=pane.querySelector(".row.on");
  if(!on)return;
  syncPaneBuffers();   // 视口变化后先按实际 clientHeight 校正缓冲
  const rowRect=on.getBoundingClientRect(), paneRect=pane.getBoundingClientRect();
  const top=pane.scrollTop+rowRect.top-paneRect.top+rowRect.height/2-pane.clientHeight/2;
  followScroll=true;
  pane.scrollTo({top,behavior:"auto"});
  requestAnimationFrame(()=>{followScroll=false;});
}
if(typeof window!=="undefined"&&window.addEventListener)window.addEventListener("resize",syncPaneBuffers);
if(typeof window!=="undefined"&&window.addEventListener)window.addEventListener("resize",refreshDescriptionToggle);
if(typeof window!=="undefined"&&window.addEventListener)window.addEventListener("resize",refreshFramePreview);
// 分栏拖拽不触发 window resize：观察视频卡宽度变化，重算简介是否需要展开按钮
(function initDescriptionResize(){
  if(typeof ResizeObserver!=="function")return;
  const card=document.querySelector(".video-card");
  if(!card)return;
  try{ new ResizeObserver(()=>refreshDescriptionToggle()).observe(card); }catch(e){}
})();
$("#player").addEventListener("seeking",()=>{followSuppressedUntil=Number.POSITIVE_INFINITY;});
$("#player").addEventListener("seeked",()=>{followSuppressedUntil=performance.now()+1000;});
function syncPlaybackFollow(opts={}){
  const player=$("#player");
  if(!player||(tab!=="asr"&&tab!=="ocr")||!data||searchActive)return;
  const t=Number(player.currentTime)||0;
  const force=!!opts.forceScroll;
  // 静态未播放（t=0 且暂停）切回标签时保留原浏览位置；只要已播放或正在播放，切回即同步到当前播放内容
  if(force&&t<=0&&player.paused)return;
  if(tab==="asr"){
    let activeIdx=null, fallbackIdx=null;
    // 动态字幕的 start/end 是附属视频片段内时间，不属于主视频时间轴
    (data.segments||[]).forEach((s,i)=>{
      if(isDynamicSubtitle(s))return;
      const idx=s.idx??i;
      if(s.start<=t&&t<=s.end+0.3) activeIdx=idx;
      if(s.start<=t+0.15) fallbackIdx=idx;
    });
    if(activeIdx===null&&force) activeIdx=fallbackIdx;
    document.querySelectorAll("#pane .row").forEach(el=>
      el.classList.toggle("on",activeIdx!==null&&Number(el.dataset.i)===activeIdx));
    if(force){
      followEnabled=true;
      const followBtn=$("#followCurrent"); if(followBtn)followBtn.hidden=true;
      lastActiveIdx=activeIdx;
      if(activeIdx!==null) centerActiveSubtitle();
      return;
    }
    if(player.paused||player.seeking||!followEnabled||
       performance.now()<followSuppressedUntil||activeIdx===lastActiveIdx)return;
    lastActiveIdx=activeIdx;
    centerActiveSubtitle();
    return;
  }
  // 画面转写（画面文字 / 画面语义 / 语音+画面融合）同步跟播高亮与自动居中滚动
  const rows=[...document.querySelectorAll("#pane .row[data-t]")];
  let activeEl=null;
  for(const el of rows){
    const start=Number(el.dataset.t);
    if(!Number.isFinite(start))continue;
    const endRaw=el.dataset.end??el.dataset.frameEnd;
    const end=endRaw!==undefined&&endRaw!==""?Number(endRaw):NaN;
    if(Number.isFinite(end)&&start<=t&&t<=end+0.3){ activeEl=el; }
  }
  if(!activeEl){
    for(const el of rows){
      const start=Number(el.dataset.t);
      if(Number.isFinite(start)&&start<=t+0.15) activeEl=el;
    }
  }
  document.querySelectorAll("#pane .row").forEach(el=>el.classList.toggle("on",el===activeEl));
  const activeKey=activeEl?`ocr:${rows.indexOf(activeEl)}:${activeEl.dataset.t}`:null;
  if(force){
    followEnabled=true;
    const followBtn=$("#followCurrent"); if(followBtn)followBtn.hidden=true;
    lastActiveIdx=activeKey;
    if(activeEl) centerActiveSubtitle();
    return;
  }
  if(player.paused||player.seeking||!followEnabled||
     performance.now()<followSuppressedUntil||activeKey===lastActiveIdx)return;
  lastActiveIdx=activeKey;
  centerActiveSubtitle();
}
$("#player").addEventListener("timeupdate",()=>syncPlaybackFollow());
$("#pane").addEventListener("scroll",()=>{
  refreshFramePreview();
  if(viewState[tab]) viewState[tab].scrollTop=$("#pane").scrollTop||0;
  if(followScroll)return;
  if((tab!=="asr"&&tab!=="ocr")||searchActive){ $("#followCurrent").hidden=true; return; }
  followEnabled=false; $("#followCurrent").hidden=false;
});
$("#followCurrent").onclick=()=>{
  followEnabled=true; $("#followCurrent").hidden=true; lastActiveIdx=null;
  syncPlaybackFollow({forceScroll:true});
};
// 默认视图的唯一落点：tab 变量 → 高亮/aria/roving tabindex/面板标签/搜索占位符。
// 打开任务（select）、用户切面板（switchTab）与任何重绘（render）都走这里，避免内容与高亮脱节。
function syncTabSelection(){
  const activeTab=document.querySelector(`.tab[data-tab="${tab}"]`);
  document.querySelectorAll(".tab").forEach(t=>{
    const active=t===activeTab;
    t.classList.toggle("on",active);
    t.setAttribute("aria-selected",String(active));
    t.tabIndex=active?0:-1;
  });
  const pane=$("#pane"); if(pane)pane.setAttribute("aria-labelledby","tab-"+tab);
  updateSearchPlaceholder();
}
function switchTab(el){
  savePaneScroll();                       // 离开前保存本视图滚动位置
  hideFramePreview();
  clearTimeout(searchTimer);              // 取消上一视图尚未触发的防抖搜索
  tab=el.dataset.tab; lastActiveIdx=null;
  syncTabSelection();
  const view=viewState[tab]||viewState.asr;
  searchActive=!!view.active;             // 每个视图保留自己的搜索态
  const input=$("#search");
  input.value=view.query||"";
  $("#followCurrent").hidden=true;        // 「回到当前」只属于转写，切面板绝不残留
  renderSpeakerTabs();
  renderPane();
  if((tab==="asr"||tab==="ocr")&&!searchActive) syncPlaybackFollow({forceScroll:true});
  if(tab==="ocr"&&current&&framesState.vid!==current)loadFrames(current);
  if(!searchActive) updateCounts();
}
$("#tabs").addEventListener("click",e=>{if(e.target.classList.contains("tab"))switchTab(e.target);});
$("#tabs").addEventListener("keydown",e=>{
  if(!e.target.classList.contains("tab"))return;
  const tabs=[...document.querySelectorAll(".tab")];
  const currentTab=tabs.indexOf(e.target);
  if(e.key==="ArrowLeft"||e.key==="ArrowRight"){
    e.preventDefault();
    const next=tabs[(currentTab+(e.key==="ArrowRight"?1:-1)+tabs.length)%tabs.length];
    switchTab(next); next.focus();
  }else if(e.key==="Home"){
    e.preventDefault(); switchTab(tabs[0]); tabs[0].focus();
  }else if(e.key==="End"){
    e.preventDefault(); switchTab(tabs[tabs.length-1]); tabs[tabs.length-1].focus();
  }else if(e.key==="Enter"||e.key===" "){e.preventDefault();switchTab(e.target);}
});
/* ---- 步骤7b：转写/画面文字/实体搜索，各自隔离 ---- */
async function doSearch(){
  const key=tab;
  const view=viewState[key]||viewState.asr;
  const q=$("#search").value.trim();
  view.query=q;
  if(!q){                                  // 清空只恢复当前视图，不影响其他视图
    view.seq++;                            // 使在途搜索响应失效
    view.active=false; view.items=[]; view.error=""; view.scrollTop=0;
    if(tab===key){ searchActive=false; renderSpeakerTabs(); renderPane(); updateCounts(); }
    return;
  }
  const seq=++view.seq;
  try{
    const src=(key==='asr'||key==='ocr'||key==='ent')?key:'asr';
    const url=`/api/search?q=${encodeURIComponent(q)}&src=${src}`+(current?`&vid=${encodeURIComponent(current)}`:'');
    const d=await api(url);
    if(seq!==view.seq) return;              // 该视图已有更新的搜索
    view.active=true; view.items=d.items||[]; view.error=""; view.scrollTop=0;
    if(tab===key){ searchActive=true; renderSpeakerTabs(); renderPane(); }
  }catch(e){
    if(seq!==view.seq) return;
    view.active=true; view.items=[]; view.error=e.message; view.scrollTop=0;
    if(tab===key){ searchActive=true; renderSpeakerTabs(); renderPane(); }
  }
}
$("#search").addEventListener("input",()=>{
  if(viewState[tab]) viewState[tab].query=$("#search").value.trim();
  clearTimeout(searchTimer);
  searchTimer=setTimeout(doSearch,300);   // 防抖
});
$("#search").addEventListener("keydown",e=>{
  if(isImeEnter(e))return;
  if(e.key!=="Enter")return;
  e.preventDefault();
  clearTimeout(searchTimer);
  doSearch();
});

$("#taskPreset").innerHTML=Object.entries(TASK_PRESETS).map(
  ([key,preset])=>`<option value="${key}">${preset.title}</option>`).join("");
$("#taskPreset").value="asr";
syncTaskOptionInputs(TASK_PRESETS.asr.options);
$("#taskPreset").addEventListener("change",()=>applyTaskPreset($("#taskPreset").value));
["#taskAsr","#taskOcr","#taskVision","#taskDiarization"].forEach(selector=>{
  $(selector).addEventListener("change",()=>{
    if(!$("#taskAsr").checked)$("#taskDiarization").checked=false;
    const value=taskOptionsFromInputs();
    $("#taskPreset").value=presetForOptions(value);
    updateTaskOptionSummary();
  });
});
updateTaskOptionSummary();

/* 顶部导入：空白使用模态校验，绝不发请求；失败保留输入，成功才清空 */
let urlErrorActive=false, goSubmitting=false;
function showImportDialog(message){
  const input=$("#url"), dialog=$("#importDialog"), box=$("#urlError");
  urlErrorActive=true;
  if(box){ box.textContent=""; box.hidden=true; }
  input.setAttribute("aria-invalid","true");
  input.setAttribute("aria-describedby","importDialogMessage");
  $("#importDialogMessage").textContent=message;
  if(!dialog.open)dialog.showModal();
}
$("#importDialogClose").onclick=()=>$("#importDialog").close();
function showUrlError(message){
  const input=$("#url"), box=$("#urlError");
  urlErrorActive=true;
  if(box){ box.hidden=false; box.textContent=message; }
  if(input){
    input.setAttribute("aria-invalid","true");
    input.setAttribute("aria-describedby","urlError");
  }
  if(!box)toast(message,'warn');
}
function clearUrlError(){
  if(!urlErrorActive)return;
  urlErrorActive=false;
  const input=$("#url"), box=$("#urlError");
  if(box){ box.textContent=""; box.hidden=true; }
  if(input){
    input.removeAttribute("aria-invalid");
    input.removeAttribute("aria-describedby");
  }
}
$("#url").addEventListener("input",clearUrlError);
/* 单条添加流程：顶栏 #go 与抖音批量导入共用同一入口，409 门禁与在途去重只写一份 */
async function submitVideoUrl(raw){
  const opts=(arguments[1]&&typeof arguments[1]==="object")?arguments[1]:{};
  const input=$("#url");
  const url=String(raw==null?(input?input.value:""):raw).trim();
  if(!url){
    showImportDialog("请输入本地视频文件路径或网络视频地址。");
    return {ok:false,error:"empty"};
  }
  if(goSubmitting)return {ok:false,error:"busy"};   // 在途提交：连点不重复创建
  goSubmitting=true;
  clearUrlError();
  const btn=$("#go");
  if(btn)btn.disabled=true;
  try{
    const r=await api("/api/videos",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({url})});
    if(input)input.value="";
    clearUrlError();
    if(!opts.skipList) await loadList();
    if(!opts.skipSelect) await select(r.id);
    // step34 P5：重复提交时后端返回 message，明确告知用户是复用而非失败
    if(r.reused && r.message && !opts.skipSelect) toast(r.message,'ok');
    return {ok:true,id:r.id};
  }
  catch(e){
    if(e.status===409)loadSetupWizardState();
    // 保留已输入内容，错误就地展示，便于用户修正后直接重试
    showUrlError("创建失败："+e.message+"；请检查链接或本地文件路径后重试。");
    toast("创建失败："+e.message,'warn');
    return {ok:false,error:e.message,status:e.status};
  }
  finally{ goSubmitting=false; if(btn)btn.disabled=false; }
}
$("#go").onclick=()=>submitVideoUrl();
$("#url").addEventListener("keydown",e=>{if(isImeEnter(e))return;if(e.key==="Enter")$("#go").click();});
/* ---- 抖音官方 CLI：扫码登录 + 作品/收藏双 tab（只读发现，导入仍走上面的单条创建流程） ---- */
let douyinItems=[], douyinWorksSeq=0;
let douyinStatus=null, douyinStatusTask=null, douyinStatusRefreshAttempts=0;
/* 下载浏览器（browser_profile）与官方 CLI 是两套独立会话，状态单独读取 */
let douyinBrowserStatus=null, douyinBrowserStatusTask=null;
/* 上一次确认的登录态：只在未登录→已登录时提示一次“已保存”，避免刷新反复弹窗 */
let douyinBrowserLastLoggedIn=null;
let douyinSource="own", douyinNextMaxTime=null, douyinHasMore=false;
let douyinLoadingMore=false, douyinImporting=false, douyinSelected=new Set();
let douyinImportSeq=0;
/* 每页 30 条（官方 CLI 上限），减少约 11 秒/次的设备同步往返 */
const DOUYIN_PAGE_SIZE=30;
/* 作业结果在本进程缓存 120 秒：切回已预取的 tab 直接渲染，不再启动 CLI。 */
const DOUYIN_CACHE_TTL_MS=120000;
const douyinCache={own:null,favorites:null};
let douyinCacheGen=0, douyinPrefetchTask=null;
const douyinInflight=new Map();
/* ---- 外部 CLI 发现作业：POST /api/cli-jobs + 1 秒轮询，UI 不再串行阻塞 ---- */
const CLI_JOB_POLL_MS=1000;
const CLI_JOB_TIMEOUT_MS=180000;
const CLI_JOB_STAGE_LABELS={queued:"排队中",calling:"读取中",done:"完成",error:"失败"};
let cliJobSeq=0;
const cliJobTasks=new Map();
function cliJobStageText(value){
  const raw=String(value||"").trim();
  return CLI_JOB_STAGE_LABELS[raw]||raw;
}
function cliJobElapsedSeconds(task,state){
  const server=Number(state&&state.elapsed_seconds);
  if(Number.isFinite(server)&&server>=0)return Math.floor(server);
  return Math.max(0,Math.floor((Date.now()-(task&&task.startedAt||Date.now()))/1000));
}
function cliJobCancel(task){
  if(!task||task.cancelled)return;
  task.cancelled=true;
  if(task.timer){clearTimeout(task.timer);task.timer=null;}
  cliJobTasks.delete(task.id);
  if(task.settle)task.settle(null);
}
function cliJobCancelPlatform(platform){
  [...cliJobTasks.values()].forEach(task=>{
    if(task.platform===platform)cliJobCancel(task);
  });
  discoveryBadgeReset(platform);
}
function cliJobCancelAll(){
  [...cliJobTasks.values()].forEach(cliJobCancel);
  discoveryBadgeReset("douyin");
  discoveryBadgeReset("bili");
}
/* ---- 发现列表后台更新徽标：按平台汇总在跑作业，切来源/收起/取消后立即清理 ---- */
const discoveryBadgeActive={douyin:new Set(),bili:new Set()};
function discoveryBadgeShow(platform,key){
  const active=discoveryBadgeActive[platform];
  if(!active)return;
  active.add(String(key));
  discoveryBadgeSync(platform);
}
function discoveryBadgeHide(platform,key){
  const active=discoveryBadgeActive[platform];
  if(!active)return;
  active.delete(String(key));
  discoveryBadgeSync(platform);
}
function discoveryBadgeReset(platform){
  const active=discoveryBadgeActive[platform];
  if(active)active.clear();
  const badge=$(`#${platform}JobBadge`);
  if(badge)badge.hidden=true;
}
function discoveryBadgeSync(platform){
  const badge=$(`#${platform}JobBadge`);
  if(!badge)return;
  const card=$(`#${platform}Card`);
  if(card&&!card.open){badge.hidden=true;return;}
  const source=platform==="douyin"?douyinSource:biliSource;
  const active=discoveryBadgeActive[platform]||new Set();
  badge.hidden=![...active].some(key=>key.startsWith(`${source}:`));
}
function closeOtherDiscoveryCard(keep){
  const other=keep==="douyin"?$("#biliCard"):$("#douyinCard");
  if(other&&other.open)other.open=false;
  discoveryBadgeSync(keep==="douyin"?"bili":"douyin");
}
function cliJobResult(state){
  if(!state||typeof state!=="object")return {};
  if(state.result&&typeof state.result==="object")return state.result;
  return state;
}
/* options: {platform,action,source,payload,onRunning,fallback} */
async function cliJobRun(options){
  const task={
    id:++cliJobSeq,
    platform:String(options.platform||""),
    action:String(options.action||"works"),
    source:String(options.source||""),
    startedAt:Date.now(),
    cancelled:false,
    timer:null,
    jobId:"",
    settle:null
  };
  cliJobTasks.set(task.id,task);
  let created=null, failure="", failureStatus=0;
  try{
    created=await api("/api/cli-jobs",{
      method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify(Object.assign({
        platform:task.platform, action:task.action, source:task.source
      },options.payload||{}))
    });
  }catch(e){
    failure=String(e&&e.message||"未知错误");
    failureStatus=Number(e&&e.status)||0;
  }
  if(task.cancelled)return null;
  const jobId=created&&created.job_id?String(created.job_id):"";
  if(!jobId){
    // 仅在端点缺失（旧后端 404/405 或空响应）时回退同步端点；真实业务错误照常上抛。
    const endpointMissing=failureStatus===404||failureStatus===405||!failure;
    if(options.fallback&&endpointMissing){
      try{
        const payload=await options.fallback();
        if(task.cancelled)return null;
        return {ok:true,result:payload,raw:payload,fallback:true};
      }finally{
        cliJobTasks.delete(task.id);
      }
    }
    cliJobTasks.delete(task.id);
    throw new Error(failure||"作业接口未返回 job_id");
  }
  task.jobId=jobId;
  // 后端缓存命中时 POST 直接返回终态快照，无需再等一轮 1 秒轮询。
  const initialState=String(created&&created.state||"");
  if(initialState==="done"){
    cliJobTasks.delete(task.id);
    return {ok:true,result:cliJobResult(created),raw:created,fromCache:!!(created.result&&created.result.from_cache)};
  }
  if(initialState==="error"){
    cliJobTasks.delete(task.id);
    return {ok:false,error:String(created&&created.error||"读取失败")};
  }
  return new Promise(resolve=>{
    let settled=false;
    const settle=result=>{
      if(settled)return;
      settled=true;
      task.settle=null;
      cliJobTasks.delete(task.id);
      resolve(result);
    };
    task.settle=settle;
    const fail=message=>{
      if(task.cancelled){ settle(null); return; }
      settle({ok:false,error:String(message||"读取失败")});
    };
    const tick=async()=>{
      if(task.cancelled){ settle(null); return; }
      if(Date.now()-task.startedAt>CLI_JOB_TIMEOUT_MS){
        fail("读取超时，请稍后重试");
        return;
      }
      let state=null, failureText="";
      try{ state=await api(`/api/cli-jobs/${encodeURIComponent(task.jobId)}`); }
      catch(e){ failureText=String(e&&e.message||"未知错误"); }
      if(task.cancelled){ settle(null); return; }
      if(failureText){ fail(failureText); return; }
      const status=String(state&&state.state||"running");
      if(status==="done"){ settle({ok:true,result:cliJobResult(state),raw:state}); return; }
      if(status==="error"){ fail(state&&state.error||"读取失败"); return; }
      if(options.onRunning)options.onRunning(state,task);
      task.timer=setTimeout(()=>{ task.timer=null; tick(); },CLI_JOB_POLL_MS);
    };
    // 首次轮询也等 1 秒，让“正在读取…（已用 0 秒）”先稳定呈现，不闪结果。
    task.timer=setTimeout(()=>{ task.timer=null; tick(); },CLI_JOB_POLL_MS);
  });
}
/* 统一账号登录组件：抖音/B站共用同一套二维码模态框与轮询，仅端点/文案按平台参数化 */
const ACCOUNT_PLATFORMS={
  douyin:{
    key:"douyin", name:"抖音", cli:"douyin-open-cli",
    status:"/api/douyin/official/status",
    begin:"/api/douyin/official/login/begin",
    complete:"/api/douyin/official/login/complete",
    logout:"/api/douyin/official/logout",
    install:"/api/douyin/official/install",
    installProgress:"/api/douyin/official/install/progress",
    scanHint:"请用抖音扫一扫扫描下方二维码完成登录",
    qrAlt:"抖音登录二维码",
    installUrl:"https://lf-aihub.douyinpic.com/obj/developer/douyin-open-cli/douyin-open-cli-installation-guide.md",
    installCmd:"",
    installLinkText:"官方安装文档"
  },
  bili:{
    key:"bili", name:"B站", cli:"bit",
    status:"/api/bili/status",
    begin:"/api/bili/login/begin",
    complete:"/api/bili/login/complete",
    logout:"/api/bili/logout",
    install:"/api/bili/install",
    installProgress:"/api/bili/install/progress",
    scanHint:"请用哔哩哔哩 App 扫一扫扫描下方二维码完成登录",
    qrAlt:"B站登录二维码",
    installUrl:"https://github.com/qwerprog/bili-tools/releases/latest",
    installCmd:"winget install QwerProg.bili-tools",
    installLinkText:"bili-tools Releases"
  }
};
const CLI_INCOMPATIBLE_TEXT="CLI 大版本不兼容，请等待软件更新或安装 1.x 版本；手动粘贴链接导入不受影响";
const accountLogin={platform:"",seq:0,timer:null,countdown:null,expiresAt:0,retryAfter:2,state:"idle",mode:"login"};
const accountAutoTried={douyin:false,bili:false};
const accountInstallOpen={douyin:false,bili:false};
/* 受控副本一键安装：每平台独立状态机，轮询串行且带代次守卫 */
const accountInstall={
  douyin:{state:"idle",version:"",downloaded:0,total:null,error:"",seq:0,timer:null,busy:false},
  bili:{state:"idle",version:"",downloaded:0,total:null,error:"",seq:0,timer:null,busy:false}
};
const CLI_SUPPORTED_FALLBACK={douyin:"1.0.12",bili:"1.0.4"};
let accountFlowSeq=0, accountConfirmResolve=null;
let biliStatus=null, biliStatusTask=null;
let cliUpdates=null, cliUpdatesLoaded=false, cliUpdatesTask=null;

function douyinItemKey(item){ return String(item&&(item.item_id||item.url)||""); }
function douyinItemUrl(item){ return String(item&&item.url||"").trim(); }
function douyinShowActions(show){
  const tabs=$("#douyinActions"), body=$("#douyinBody");
  if(tabs)tabs.hidden=!show;
  if(body)body.hidden=!show;
}
function douyinShowLogin(show){
  const button=$("#douyinLogin");
  if(button)button.hidden=!show;
}
function shortAccountId(value){
  const text=String(value===undefined||value===null?"":value).trim();
  if(!text)return "";
  return text.length>12?`${text.slice(0,8)}…${text.slice(-4)}`:text;
}
function douyinDisplayAccount(status){
  if(!status)return "";
  const display=String(status.display_account||"").trim();
  if(display)return display;
  const raw=status.account_id!==undefined&&status.account_id!==null
    ?status.account_id
    :(status.open_id!==undefined&&status.open_id!==null?status.open_id:"");
  return raw?`已授权账号（OpenID ${shortAccountId(raw)}）`:"";
}
function douyinShowAccount(show,status){
  const bar=$("#douyinAccountBar");
  if(bar)bar.hidden=!show;
  const label=$("#douyinAccountId");
  if(!label)return;
  const raw=status&&status.account_id!==undefined&&status.account_id!==null
    ?String(status.account_id)
    :(status&&status.open_id!==undefined&&status.open_id!==null?String(status.open_id):"");
  label.textContent=show
    ?(douyinDisplayAccount(status)||(raw?"已授权账号（OpenID …）":"已登录，可在设置页查看账号"))
    :"";
  label.title=show&&raw?`OpenID ${raw}`:"";
}
function douyinReadyText(){
  const version=douyinStatus&&douyinStatus.cli_version?`（v${douyinStatus.cli_version}）`:"";
  const account=douyinDisplayAccount(douyinStatus);
  return `抖音官方 CLI 已就绪${version}${account?` · ${account}`:""}。选择“我的作品”或“我的收藏”，勾选后批量导入或点击条目右侧“导入”。`;
}
function douyinCreatedAt(value){
  const n=Number(value);
  if(!Number.isFinite(n)||n<=0)return "";
  const ms=n>1e14?n/1000:(n>1e11?n:n*1000);
  const date=new Date(ms);
  if(Number.isNaN(date.getTime()))return "";
  const pad=v=>String(v).padStart(2,"0");
  return `${date.getFullYear()}-${pad(date.getMonth()+1)}-${pad(date.getDate())} `+
    `${pad(date.getHours())}:${pad(date.getMinutes())}`;
}
/* 下载浏览器登录态：与官方 CLI 授权分开显示，未登录时提供一次性登录入口 */
function douyinBrowserStateText(status){
  if(!status)return "下载浏览器：检测中…";
  if(status.error)return "下载浏览器：状态读取失败";
  return status.logged_in?"下载浏览器：已登录":"下载浏览器：未登录";
}
function renderDouyinBrowserStatus(){
  const status=douyinBrowserStatus;
  const text=douyinBrowserStateText(status);
  const stateClass=status&&status.logged_in?"ok":"warn";
  const hint=String(status&&status.hint||"").trim();
  [["#douyinBrowserState","douyin-browser-state"],
   ["#accountBrowserState-douyin","account-browser-state"]].forEach(([selector,base])=>{
    const el=$(selector);
    if(!el)return;
    el.textContent=text;
    el.className=`${base} ${stateClass}`;
    el.title=hint;
  });
  const showLogin=!(status&&status.logged_in);
  ["#douyinBrowserLogin","#accountBrowserLogin-douyin"].forEach(selector=>{
    const el=$(selector);
    if(el)el.hidden=!showLogin;
  });
  /* 检测到登录态为真：把“已保存登录状态”明确告诉用户；只在状态翻转时提示一次 */
  if(status&&!status.error){
    const loggedIn=!!status.logged_in;
    if(loggedIn&&douyinBrowserLastLoggedIn===false){
      toast("已保存登录状态到本机浏览器配置，后续下载自动生效","ok");
    }
    douyinBrowserLastLoggedIn=loggedIn;
  }
}
async function loadDouyinBrowserStatus(force=false){
  if(!force&&douyinBrowserStatus)return douyinBrowserStatus;
  if(douyinBrowserStatusTask)return douyinBrowserStatusTask;
  douyinBrowserStatusTask=(async()=>{
    let r=null, failure="";
    try{ r=await api("/api/douyin/browser/status"); }
    catch(e){ failure=String(e&&e.message||"未知错误"); }
    if(r&&typeof r==="object"){
      douyinBrowserStatus=r;
    }else{
      douyinBrowserStatus={profile_exists:false,logged_in:false,cookie_count:0,
        error:true,hint:`读取下载浏览器登录状态失败：${failure||"未知错误"}`};
    }
    renderDouyinBrowserStatus();
    return douyinBrowserStatus;
  })();
  try{ return await douyinBrowserStatusTask; }
  finally{ douyinBrowserStatusTask=null; }
}
async function douyinBrowserLogin(){
  const buttons=["#douyinBrowserLogin","#accountBrowserLogin-douyin"]
    .map(selector=>$(selector)).filter(Boolean);
  buttons.forEach(button=>{ button.disabled=true; });
  try{
    await api("/api/douyin/browser/login",{method:"POST"});
    toast("已在浏览器打开抖音，请完成登录；登录态保存在本机，无需重复登录","ok");
  }catch(e){
    toast(`打开下载浏览器失败：${String(e&&e.message||"未知错误")}`,"warn");
  }finally{
    buttons.forEach(button=>{ button.disabled=false; });
  }
}
async function loadDouyinStatus(force=false){
  const statusEl=$("#douyinStatus");
  if(!statusEl)return null;
  if(!force&&douyinStatus)return douyinStatus;
  if(douyinStatusTask)return douyinStatusTask;
  douyinStatusTask=(async()=>{
    statusEl.className="douyin-status";
    statusEl.textContent="正在检查抖音官方 CLI…";
    douyinShowActions(false);
    douyinShowLogin(false);
    douyinShowAccount(false);
    let r=null, failure="";
    try{ r=await api("/api/douyin/official/status"); }
    catch(e){ failure=String(e&&e.message||"未知错误"); }
    if(!r){
      if(/大版本不兼容/.test(failure)){
        douyinStatus={installed:false,logged_in:false,compatible:false,detail:failure};
        statusEl.className="douyin-status error";
        statusEl.textContent=failure;
      }else{
        douyinStatus=null;
        statusEl.className="douyin-status error";
        statusEl.textContent=`无法读取抖音官方 CLI 状态：${failure}。仍可直接粘贴作品链接导入。`;
      }
      renderAccountRow("douyin");
      return douyinStatus;
    }
    douyinStatus=r;
    if(r.refreshing){
      statusEl.className="douyin-status ready";
      statusEl.textContent=r.logged_in?douyinReadyText():"抖音官方 CLI 已安装，正在刷新账号状态…";
      douyinShowActions(!!r.logged_in);
      douyinShowLogin(!r.logged_in);
      douyinShowAccount(!!r.logged_in,r);
      renderAccountRow("douyin");
      if(douyinStatusRefreshAttempts<30){
        douyinStatusRefreshAttempts++;
        setTimeout(()=>loadDouyinStatus(true),1000);
      }
      return r;
    }
    douyinStatusRefreshAttempts=0;
    const hint=String(r.hint||"").trim();
    if(r.checking){
      statusEl.className="douyin-status";
      statusEl.textContent="正在检查抖音官方 CLI…";
      douyinShowActions(false);
      douyinShowLogin(false);
      douyinShowAccount(false);
      renderAccountRow("douyin");
      return douyinStatus;
    }
    if(r.compatible===false){
      statusEl.className="douyin-status error";
      statusEl.textContent=String(r.detail||"").trim()||CLI_INCOMPATIBLE_TEXT;
      renderAccountRow("douyin");
      return douyinStatus;
    }
    if(!r.installed){
      statusEl.textContent=hint||
        "未检测到抖音官方 CLI。请先安装 douyin-open-cli，安装后在终端运行 douyin-open-cli auth login 扫码授权。";
      renderAccountRow("douyin");
      return douyinStatus;
    }
    if(!r.logged_in){
      statusEl.textContent=hint||"抖音官方 CLI 尚未登录。展开本卡片即可扫码登录。";
      douyinShowLogin(true);
      renderAccountRow("douyin");
      return douyinStatus;
    }
    statusEl.className="douyin-status ready";
    statusEl.textContent=douyinReadyText();
    douyinShowActions(true);
    douyinShowAccount(true,r);
    renderAccountRow("douyin");
    return douyinStatus;
  })();
  try{ return await douyinStatusTask; }
  finally{ douyinStatusTask=null; }
}
/* 统一扫码登录：begin 取二维码，complete 串行轮询（绝不并发），expired 交给用户重新取码 */
function accountRetrySeconds(value){
  const n=Number(value);
  if(!Number.isFinite(n)||n<2)return 2;
  return Math.min(Math.round(n),600);
}
function accountExpiresAt(value){
  if(value===null||value===undefined||value==="")return 0;
  const text=String(value).trim();
  if(/^\d+(\.\d+)?$/.test(text)){
    const n=Number(text);
    if(!Number.isFinite(n)||n<=0)return 0;
    return n>1e11?Math.round(n):Math.round(n*1000);
  }
  const ms=Date.parse(text);
  return Number.isFinite(ms)?ms:0;
}
function accountLoginClearTimers(){
  const st=accountLogin;
  if(st.timer){clearTimeout(st.timer);st.timer=null;}
  if(st.countdown){clearInterval(st.countdown);st.countdown=null;}
}
function accountLoginSetError(text){
  const box=$("#accountLoginError");
  if(!box)return;
  box.textContent=text||"";
  box.hidden=!text;
}
function accountLoginShowRetry(show){
  const button=$("#accountLoginRetry");
  if(button)button.hidden=!show;
}
function accountLoginSetLoading(on){
  const box=$("#accountQrBox");
  const loading=$("#accountQrLoading");
  const img=$("#accountQrImage");
  if(box)box.classList.toggle("loading",!!on);
  if(loading)loading.hidden=!on;
  if(img&&on)img.removeAttribute("src");
  if(on){
    const hint=$("#accountLoginHint");
    if(hint)hint.textContent="正在获取登录二维码，请稍候…";
    const countdown=$("#accountLoginCountdown");
    if(countdown){countdown.className="account-login-countdown";countdown.textContent="";}
  }
}
function accountLoginOpen(platform){
  const p=ACCOUNT_PLATFORMS[platform];
  if(!p)return;
  const title=$("#accountLoginTitle");
  if(title)title.textContent=`扫码登录${p.name}`;
  const hint=$("#accountLoginHint");
  if(hint)hint.textContent=p.scanHint;
  const img=$("#accountQrImage");
  if(img)img.alt=p.qrAlt;
  const dialog=$("#accountLoginDialog");
  if(dialog&&!dialog.open)dialog.showModal();
}
function accountLoginUpdateCountdown(){
  const box=$("#accountLoginCountdown");
  if(!box)return;
  const st=accountLogin;
  if(st.state==="expired"){
    box.className="account-login-countdown expired";
    box.textContent="二维码已过期，请重新获取。";
    return;
  }
  if(!st.expiresAt){
    box.className="account-login-countdown";
    box.textContent="请尽快扫码，二维码有时效限制。";
    return;
  }
  const remain=Math.max(0,Math.ceil((st.expiresAt-Date.now())/1000));
  box.className=`account-login-countdown${remain>0?"":" expired"}`;
  box.textContent=remain>0?`二维码有效期剩余 ${remain} 秒`:"二维码已过期，正在确认登录状态…";
  if(remain<=0&&st.countdown){clearInterval(st.countdown);st.countdown=null;}
}
function accountLoginStartCountdown(){
  const st=accountLogin;
  if(st.countdown){clearInterval(st.countdown);st.countdown=null;}
  accountLoginUpdateCountdown();
  if(st.expiresAt)st.countdown=setInterval(accountLoginUpdateCountdown,1000);
}
function accountLoginSchedule(seq,ms){
  const st=accountLogin;
  if(seq!==st.seq)return;
  if(st.timer){clearTimeout(st.timer);st.timer=null;}
  const delay=Math.max(2000,Math.round(Number(ms)||0));
  st.timer=setTimeout(()=>{ st.timer=null; accountLoginPoll(seq); },delay);
}
function accountLoginStop(){
  const st=accountLogin;
  const wasPending=st.state==="pending";
  st.seq++;
  st.state="idle";
  accountLoginClearTimers();
  const dialog=$("#accountLoginDialog");
  if(dialog&&dialog.open)dialog.close();
  return wasPending;
}
function accountLoginCancel(){
  const platform=accountLogin.platform;
  const wasPending=accountLoginStop();
  if(platform==="douyin"){
    const statusEl=$("#douyinStatus");
    if(wasPending&&statusEl){
      statusEl.className="douyin-status";
      statusEl.textContent="已取消扫码登录。再次打开卡片或点击“扫码登录”即可重新获取二维码。";
    }
    douyinShowLogin(!!(douyinStatus&&douyinStatus.installed&&!douyinStatus.logged_in));
  }
}
function accountLoginHandleDialogClose(){
  if(accountLogin.state==="pending")accountLoginCancel();
}
async function accountLoginSuccess(seq){
  const st=accountLogin;
  if(seq!==undefined&&seq!==null&&seq!==st.seq)return;
  const platform=st.platform||"douyin";
  st.seq++;
  st.state="logged_in";
  accountLoginClearTimers();
  accountLoginSetLoading(false);
  accountLoginSetError("");
  accountLoginShowRetry(false);
  const dialog=$("#accountLoginDialog");
  if(dialog&&dialog.open)dialog.close();
  accountAutoTried[platform]=true;
  if(platform==="douyin"){
    douyinInvalidateCache();
    douyinStatus=Object.assign({},douyinStatus||{},
      {installed:true,logged_in:true,account_id:null,display_account:null});
    const statusEl=$("#douyinStatus");
    if(statusEl){ statusEl.className="douyin-status ready"; statusEl.textContent=douyinReadyText(); }
    douyinShowLogin(false);
    douyinShowActions(true);
    douyinShowAccount(true,douyinStatus);
    douyinSetTab(douyinSource);
    renderAccountRow("douyin");
    await douyinLoadInitial();
    await loadDouyinStatus(true);
  }else{
    biliStatus=Object.assign({},biliStatus||{},{installed:true,logged_in:true});
    biliInvalidateCache();
    biliRenderCard();
    renderAccountRow("bili");
    await biliLoadInitial();
    await loadBiliStatus(true);
  }
}
function accountLoginExpired(detail){
  const st=accountLogin;
  st.seq++;
  st.state="expired";
  accountLoginClearTimers();
  accountLoginSetLoading(false);
  const qr=$("#accountQrBox");
  if(qr)qr.classList.add("expired");
  accountLoginSetError(String(detail||"").trim()||"二维码已过期，请点击“重新获取二维码”。");
  accountLoginShowRetry(true);
  accountLoginUpdateCountdown();
  if(st.platform==="douyin"){
    const statusEl=$("#douyinStatus");
    if(statusEl){ statusEl.className="douyin-status error"; statusEl.textContent="抖音扫码登录已过期，请重新获取二维码。"; }
    douyinShowLogin(true);
  }
  accountLoginOpen(st.platform);
}
function accountLoginFail(message){
  const st=accountLogin;
  st.seq++;
  st.state="error";
  accountLoginClearTimers();
  accountLoginSetLoading(false);
  const text=String(message||"").trim()||"扫码登录失败，请重试。";
  accountLoginSetError(text);
  accountLoginShowRetry(true);
  if(st.platform==="douyin"){
    const statusEl=$("#douyinStatus");
    if(statusEl){ statusEl.className="douyin-status error"; statusEl.textContent=`抖音扫码登录失败：${text}`; }
    douyinShowLogin(true);
  }
  accountLoginOpen(st.platform);
}
async function accountLoginBegin(platform,opts={}){
  const p=ACCOUNT_PLATFORMS[platform];
  if(!p)return;
  const st=accountLogin;
  const seq=++st.seq;
  st.platform=platform;
  st.mode=opts.mode||"login";
  st.state="pending";
  st.expiresAt=0;
  st.retryAfter=2;
  accountLoginClearTimers();
  accountLoginSetError("");
  accountLoginShowRetry(false);
  const qr=$("#accountQrBox");
  if(qr)qr.classList.remove("expired");
  // begin 调用 CLI 约耗时 10 秒：立即弹窗并显示加载指示，二维码返回后再填充，
  // 不能让用户对着无反馈的界面干等。
  accountLoginOpen(platform);
  accountLoginSetLoading(true);
  if(platform==="douyin"){
    const statusEl=$("#douyinStatus");
    if(statusEl){ statusEl.className="douyin-status"; statusEl.textContent="正在获取扫码登录二维码…"; }
    douyinShowActions(false);
    douyinShowLogin(false);
    douyinShowAccount(false);
  }
  let r=null, failure="";
  try{ r=await api(p.begin,{method:"POST"}); }
  catch(e){ failure=String(e&&e.message||"未知错误"); }
  if(seq!==st.seq)return;
  if(failure){
    accountLoginFail(`获取登录二维码失败：${failure}`);
    return;
  }
  const state=String(r&&r.state||"");
  if(state==="logged_in"){
    await accountLoginSuccess(seq);
    return;
  }
  const dataUrl=String(r&&r.qr_data_url||"").replace(/\s+/g,"");
  if(state!=="pending"||!dataUrl.startsWith("data:image/")){
    accountLoginFail("登录接口未返回可用的二维码，请重试。");
    return;
  }
  st.retryAfter=accountRetrySeconds(r&&r.retry_after_seconds);
  st.expiresAt=accountExpiresAt(r&&r.expires_at);
  accountLoginSetLoading(false);
  const img=$("#accountQrImage");
  if(img)img.src=dataUrl;
  accountLoginStartCountdown();
  accountLoginOpen(platform);
  if(platform==="douyin"){
    const statusEl=$("#douyinStatus");
    if(statusEl){ statusEl.textContent="等待扫码登录…请用抖音扫一扫扫描弹出的二维码。"; }
  }
  accountLoginSchedule(seq,st.retryAfter*1000);
}
async function accountLoginPoll(seq){
  const st=accountLogin;
  if(seq!==st.seq)return;
  const p=ACCOUNT_PLATFORMS[st.platform];
  if(!p)return;
  let r=null, failure="";
  try{ r=await api(p.complete); }
  catch(e){ failure=String(e&&e.message||"未知错误"); }
  if(seq!==st.seq)return;
  if(failure){ accountLoginFail(`登录状态检查失败：${failure}`); return; }
  const state=String(r&&r.state||"pending");
  const detail=String(r&&r.detail||"").trim();
  if(state==="logged_in"){ await accountLoginSuccess(seq); return; }
  if(state==="pending"){
    st.retryAfter=accountRetrySeconds(r&&r.retry_after_seconds);
    accountLoginSchedule(seq,st.retryAfter*1000);
    return;
  }
  if(state==="expired"){ accountLoginExpired(detail); return; }
  accountLoginFail(detail||"扫码登录失败，请重新获取二维码。");
}
/* ---- 平台账号状态 / 版本提醒 / 切换与退出（前端统一流程） ---- */
function accountUpdatesFor(platform){
  const row=cliUpdates&&cliUpdates[platform];
  return row&&typeof row==="object"?row:{};
}
/* ---- 受控副本一键安装：仅操作 %LOCALAPPDATA%\\AIVideoStudio\\external-cli\\* ---- */
function accountInstallSupported(platform){
  const updates=accountUpdatesFor(platform);
  const raw=String(updates.supported_version||CLI_SUPPORTED_FALLBACK[platform]||"")
    .trim().replace(/^v/i,"");
  return raw;
}
function accountInstallManagedKnown(updates){
  return !!updates&&Object.prototype.hasOwnProperty.call(updates,"managed_version");
}
function accountInstallManaged(updates){
  if(!accountInstallManagedKnown(updates))return undefined;
  const raw=updates.managed_version;
  return raw===null||raw===undefined||raw===""?null:String(raw).replace(/^v/i,"");
}
function accountInstallNeeded(platform,installed,updates){
  if(!installed)return true;
  if(!accountInstallManagedKnown(updates))return false;
  const managed=accountInstallManaged(updates);
  const supported=accountInstallSupported(platform);
  if(managed===null){
    const external=String(updates.version||"").trim().replace(/^v/i,"");
    if(supported&&external===supported)return false;
    return true;
  }
  return !!(supported&&managed!==supported);
}
function accountInstallLabel(installed,updates,st){
  if(st&&st.state==="error")return "重试安装";
  if(!installed)return "一键安装";
  const managed=accountInstallManaged(updates);
  if(managed===null||managed===undefined)return "一键切换到支持版本";
  return "一键安装";
}
function accountInstallBytes(value){
  const n=Number(value);
  if(!Number.isFinite(n)||n<0)return "";
  if(n>=1024*1024)return `${(n/1024/1024).toFixed(1)} MB`;
  if(n>=1024)return `${(n/1024).toFixed(0)} KB`;
  return `${Math.round(n)} B`;
}
function accountInstallProgressText(platform,st){
  if(st.state==="idle"&&accountUpdatesFor(platform).install_in_progress)
    return "安装进行中…";
  if(st.state==="done")return `安装完成，已切换到 v${st.version||accountInstallSupported(platform)}`;
  if(st.state==="error")return `安装失败：${st.error||"请重试"}`;
  if(st.state==="installing")return `正在校验并安装 v${st.version||accountInstallSupported(platform)}…`;
  const version=st.version||accountInstallSupported(platform);
  const downloaded=accountInstallBytes(st.downloaded);
  if(st.total){
    return `正在下载 v${version}… ${downloaded} / ${accountInstallBytes(st.total)}`;
  }
  return `正在下载 v${version}…${downloaded?` 已下载 ${downloaded}`:""}`;
}
function renderAccountInstallStatus(platform,installed,updates){
  const st=accountInstall[platform];
  const supported=accountInstallSupported(platform);
  const managed=accountInstallManaged(updates);
  const known=accountInstallManagedKnown(updates);
  const installInProgress=!!(updates&&updates.install_in_progress);
  const busy=!!st.busy||st.state==="downloading"||st.state==="installing"||installInProgress;
  const needed=installed===false||(!installInProgress&&accountInstallNeeded(platform,installed,updates));
  const note=$(`#accountInstallNote-${platform}`);
  if(note){
    const show=needed&&!busy&&st.state!=="done";
    note.hidden=!show;
    if(show){
      const version=supported?`${supported}`:"受支持版本";
      if(installed&&known&&managed===null&&updates&&updates.version){
        note.textContent=`安装本软件支持版本 ${version}（当前外部安装 v${String(updates.version).replace(/^v/i,"")}，可一键切换）`;
      }else{
        note.textContent=`安装本软件支持版本 ${version}`;
      }
    }
  }
  const box=$(`#accountInstallProgress-${platform}`);
  const bar=$(`#accountInstallBar-${platform}`);
  const text=$(`#accountInstallText-${platform}`);
  if(text){
    text.textContent=accountInstallProgressText(platform,st);
    text.className=`account-install-progress-text${st.state==="error"?" error":""}`;
  }
  if(bar){
    let percent=0;
    if(st.state==="installing"||st.state==="done")percent=100;
    else if(st.total)percent=Math.max(0,Math.min(100,Math.round(st.downloaded/st.total*100)));
    if(st.state==="downloading"&&!st.total)bar.removeAttribute("value");
    else bar.setAttribute("value",String(percent));
    bar.setAttribute("aria-valuetext",text&&text.textContent?text.textContent:"");
  }
  if(box){
    if(st.state==="error"){
      box.hidden=false;
    }else if(busy){
      box.hidden=false;
    }else{
      box.hidden=true;
    }
  }
}
function accountInstallPoll(platform,seq){
  const st=accountInstall[platform];
  if(!st||seq!==st.seq)return;
  if(st.timer){clearTimeout(st.timer);st.timer=null;}
  st.timer=setTimeout(()=>{ st.timer=null; accountInstallTick(platform,seq); },500);
}
async function accountInstallRefresh(platform,seq){
  const st=accountInstall[platform];
  if(platform==="douyin")douyinInvalidateCache();
  else biliInvalidateCache();
  await loadCliUpdates(true);
  if(seq!==st.seq)return;
  if(platform==="douyin")await loadDouyinStatus(true);
  else await loadBiliStatus(true);
  if(seq!==st.seq)return;
  renderAccountRow(platform);
  toast(`${ACCOUNT_PLATFORMS[platform].name} CLI 已切换到支持版本 v${st.version||accountInstallSupported(platform)}`,"ok");
}
async function accountInstallTick(platform,seq){
  const p=ACCOUNT_PLATFORMS[platform];
  const st=accountInstall[platform];
  if(!p||seq!==st.seq)return;
  let r=null,failure="";
  try{ r=await api(p.installProgress); }
  catch(e){ failure=String(e&&e.message||"未知错误"); }
  if(seq!==st.seq)return;
  if(failure){
    st.busy=false; st.state="error"; st.error=failure;
    renderAccountRow(platform);
    toast(`安装${p.name} CLI 失败：${failure}`,"warn");
    return;
  }
  if(r&&r.version)st.version=String(r.version).replace(/^v/i,"");
  const downloaded=Number(r&&r.downloaded_bytes);
  if(Number.isFinite(downloaded)&&downloaded>=0)st.downloaded=downloaded;
  const total=r&&r.total_bytes;
  st.total=(total===null||total===undefined||!Number.isFinite(Number(total)))?null:Number(total);
  const state=String(r&&r.state||"idle");
  if(state==="done"){
    st.busy=false; st.state="done"; st.error="";
    renderAccountRow(platform);
    await accountInstallRefresh(platform,seq);
    return;
  }
  if(state==="error"){
    st.busy=false; st.state="error"; st.error=String(r&&r.error||"安装失败，请重试");
    renderAccountRow(platform);
    toast(`安装${p.name} CLI 失败：${st.error}`,"warn");
    return;
  }
  st.state=state==="installing"?"installing":"downloading";
  renderAccountRow(platform);
  accountInstallPoll(platform,seq);
}
async function accountInstallStart(platform){
  const p=ACCOUNT_PLATFORMS[platform];
  const st=accountInstall[platform];
  if(!p||!st||st.busy)return;
  const seq=++st.seq;
  st.busy=true; st.state="downloading"; st.error=""; st.downloaded=0; st.total=null;
  // 安装会替换 CLI 可执行文件：先作废发现缓存与在途作业，避免旧副本/旧结果串入新版本。
  if(platform==="douyin")douyinInvalidateCache();
  else biliInvalidateCache();
  renderAccountRow(platform);
  let r=null,failure="",status=0;
  try{ r=await api(p.install,{method:"POST"}); }
  catch(e){ failure=String(e&&e.message||"未知错误"); status=Number(e&&e.status)||0; }
  if(seq!==st.seq)return;
  if(failure&&status!==409){
    st.busy=false; st.state="error"; st.error=failure;
    renderAccountRow(platform);
    toast(`安装${p.name} CLI 失败：${failure}`,"warn");
    return;
  }
  if(r&&r.version)st.version=String(r.version).replace(/^v/i,"");
  if(r&&r.state==="installed"){
    st.busy=false; st.state="done"; st.error="";
    renderAccountRow(platform);
    await accountInstallRefresh(platform,seq);
    return;
  }
  st.state="downloading";
  renderAccountRow(platform);
  accountInstallPoll(platform,seq);
}
function accountInstallStopAll(){
  Object.keys(accountInstall).forEach(platform=>{
    const st=accountInstall[platform];
    st.seq++;
    if(st.timer){clearTimeout(st.timer);st.timer=null;}
    st.busy=false;
    if(st.state==="downloading"||st.state==="installing")st.state="idle";
  });
}
/* 应用启动时的自动更新或另一标签页触发的安装：接管进度轮询而非重复 POST */
function accountInstallAdopt(){
  Object.keys(accountInstall).forEach(platform=>{
    const row=cliUpdates&&cliUpdates[platform];
    const st=accountInstall[platform];
    if(!row||row.install_in_progress!==true)return;
    if(st.state!=="idle"||st.busy)return;
    const seq=++st.seq;
    accountInstallPoll(platform,seq);
  });
}
function renderAccountInstall(platform){
  const box=$(`#accountInstall-${platform}`);
  if(!box)return;
  const p=ACCOUNT_PLATFORMS[platform];
  if(!accountInstallOpen[platform]){
    box.hidden=true;
    box.innerHTML="";
    return;
  }
  const updates=accountUpdatesFor(platform);
  const url=String(updates.install_url||p.installUrl);
  const link=`<p>安装方式：<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(p.installLinkText)}</a></p>`;
  const cmd=p.installCmd
    ?`<p>或运行：<code>${esc(p.installCmd)}</code></p>`
    :`<p>该 CLI 暂无 winget 包，请按官方文档下载 Windows 版本（默认安装到 %LOCALAPPDATA%\\douyin-open-cli\\bin），安装后重新打开本页。</p>`;
  box.hidden=false;
  box.innerHTML=link+cmd;
}
function renderAccountRow(platform){
  const p=ACCOUNT_PLATFORMS[platform];
  if(!p)return;
  const status=platform==="douyin"?douyinStatus:biliStatus;
  const updates=accountUpdatesFor(platform);
  const installed=status?!!status.installed:updates.installed===true;
  const loggedIn=!!(status&&status.logged_in);
  const compatible=status&&status.compatible===false?false:updates.compatible!==false;
  const version=(status&&status.cli_version)||updates.version||"";
  const rawAccount=status&&status.account_id!==undefined&&status.account_id!==null
    ?status.account_id
    :(status&&status.uid!==undefined&&status.uid!==null?status.uid:status&&status.open_id);
  const accountId=rawAccount!==undefined&&rawAccount!==null?String(rawAccount):"";
  const displayAccount=status&&String(status.display_account||"").trim();
  const accountLabel=platform==="douyin"
    ?(displayAccount||(accountId?`已授权账号（OpenID ${shortAccountId(accountId)}）`:""))
    :(displayAccount||(accountId?`UID ${shortAccountId(accountId)}`:""));
  const latest=String(updates.latest||"");
  const updateAvailable=!!((updates.update_available||(status&&status.update_available))&&latest);
  const badge=$(`#accountBadge-${platform}`);
  if(badge){
    if(!compatible){ badge.textContent="版本不兼容"; badge.className="account-badge err"; }
    else if(status&&status.checking){ badge.textContent="检测中…"; badge.className="account-badge"; }
    else if(!status&&cliUpdates===null){ badge.textContent="检测中…"; badge.className="account-badge"; }
    else if(!installed){ badge.textContent="未安装"; badge.className="account-badge warn"; }
    else if(loggedIn){ badge.textContent="已登录"; badge.className="account-badge ok"; }
    else { badge.textContent="未登录"; badge.className="account-badge warn"; }
  }
  const update=$(`#accountUpdate-${platform}`);
  if(update){
    update.hidden=!updateAvailable;
    update.textContent=updateAvailable?`新版 ${latest} 可用`:"";
    update.className="account-update";
  }
  const incompat=$(`#accountIncompat-${platform}`);
  if(incompat){
    incompat.hidden=compatible;
    incompat.textContent=compatible?"":
      ((status&&status.compatible===false&&status.detail)||CLI_INCOMPATIBLE_TEXT);
  }
  const meta=$(`#accountMeta-${platform}`);
  if(meta){
    const parts=[];
    parts.push(installed?(version?`版本 v${version}`:"版本未知"):`未安装 · 需要 ${p.cli}`);
    if(loggedIn)parts.push(accountLabel||"账号已登录");
    if(status&&status.error&&status.detail)parts.push(status.detail);
    meta.textContent=parts.join(" · ");
    meta.title=loggedIn&&accountId
      ?(platform==="douyin"?`OpenID ${accountId}`:`UID ${accountId}`)
      :"";
  }
  const box=$(`#accountActions-${platform}`);
  if(box){
    const active=document.activeElement;
    const activeAction=active&&box.contains(active)&&active.dataset
      ?String(active.dataset.accountAction||""):"";
    const st=accountInstall[platform];
    const installBusy=!!st.busy||st.state==="downloading"||st.state==="installing"||
      (updates&&updates.install_in_progress===true);
    const installNeeded=compatible&&st.state!=="done"&&
      accountInstallNeeded(platform,installed,updates);
    const installLabel=accountInstallLabel(installed,updates,st);
    const actions=[];
    if(compatible&&!(status&&status.checking)){
      if(installNeeded)actions.push(["cli_install",installLabel]);
      if(!installed)actions.push(["install","安装指引"]);
      else if(!loggedIn)actions.push(["login","登录"]);
      else { actions.push(["switch","切换账号"]); actions.push(["logout","退出"]); }
    }
    box.innerHTML=actions.map(([action,label])=>{
      const primary=action==="login"||action==="cli_install";
      const disabled=action==="cli_install"&&installBusy;
      return `<button class="btn ${primary?"":"ghost"}" type="button" data-account-action="${action}"${disabled?" disabled":""}>${esc(label)}</button>`;
    }).join("");
    box.querySelectorAll("button[data-account-action]").forEach(btn=>{
      btn.onclick=(ev)=>{
        // 安装/登录会立刻重建这一行按钮：先阻止冒泡，避免 document 外侧点击判定
        // 拿着已脱离 DOM 的 target 把设置页关掉。
        if(ev&&typeof ev.stopPropagation==="function")ev.stopPropagation();
        try{ btn.focus({preventScroll:true}); }catch(e){}
        accountAction(platform,btn.dataset.accountAction);
      };
    });
    if(activeAction){
      const next=box.querySelector(`button[data-account-action="${activeAction}"]`);
      if(next&&typeof next.focus==="function"){
        try{ next.focus({preventScroll:true}); }catch(e){ next.focus(); }
      }
    }
  }
  renderAccountInstallStatus(platform,installed,updates);
  renderAccountInstall(platform);
}
function accountAction(platform,action){
  if(action==="cli_install"){ return accountInstallStart(platform); }
  if(action==="install"){ accountInstallOpen[platform]=!accountInstallOpen[platform]; renderAccountInstall(platform); return; }
  if(action==="login"){ accountLoginBegin(platform); return; }
  if(action==="switch"){ accountSwitch(platform); return; }
  if(action==="logout"){ accountLogout(platform); }
}
function accountConfirmAnswer(ok){
  const resolve=accountConfirmResolve;
  accountConfirmResolve=null;
  const dialog=$("#accountConfirmDialog");
  if(dialog&&dialog.open)dialog.close();
  if(resolve)resolve(!!ok);
}
function accountConfirmCancel(){
  if(accountConfirmResolve)accountConfirmAnswer(false);
}
function accountConfirmOpen(title,message,okLabel){
  const dialog=$("#accountConfirmDialog");
  if(!dialog)return Promise.resolve(false);
  if(accountConfirmResolve)accountConfirmAnswer(false);
  const titleEl=$("#accountConfirmTitle"); if(titleEl)titleEl.textContent=title;
  const messageEl=$("#accountConfirmMessage"); if(messageEl)messageEl.textContent=message;
  const okEl=$("#accountConfirmOk"); if(okEl)okEl.textContent=okLabel||"确认";
  if(!dialog.open)dialog.showModal();
  return new Promise(resolve=>{ accountConfirmResolve=resolve; });
}
async function accountLogoutRequest(platform,opts={}){
  const p=ACCOUNT_PLATFORMS[platform];
  if(!p)return false;
  try{
    await api(p.logout,{method:"POST"});
  }catch(e){
    toast(`退出${p.name}账号失败：${e.message}`,"warn");
    return false;
  }
  if(platform==="douyin"){
    douyinStatus=Object.assign({},douyinStatus||{},
      {logged_in:false,account_id:null,display_account:null});
    douyinInvalidateCache();
    douyinItems=[]; douyinSelected=new Set(); douyinWorksSeq++;
    const list=$("#douyinList"); if(list)list.innerHTML="";
    if(!opts.silent){
      const statusEl=$("#douyinStatus");
      if(statusEl){ statusEl.className="douyin-status"; statusEl.textContent="已退出抖音账号。再次登录请点击“扫码登录”。"; }
    }
    douyinShowActions(false);
    douyinShowAccount(false);
    douyinShowLogin(!!(douyinStatus&&douyinStatus.installed));
    renderAccountRow("douyin");
  }else{
    biliStatus=Object.assign({},biliStatus||{},{logged_in:false,account_id:null,display_account:null});
    biliInvalidateCache();
    biliItems=[]; biliSelected=new Set(); biliWorksSeq++;
    const list=$("#biliList"); if(list)list.innerHTML="";
    biliRenderCard();
    renderAccountRow("bili");
  }
  if(!opts.silent)toast(`已退出${p.name}账号`,"ok");
  return true;
}
async function accountSwitch(platform){
  const p=ACCOUNT_PLATFORMS[platform];
  if(!p)return;
  const flow=++accountFlowSeq;
  accountLoginStop();
  const ok=await accountConfirmOpen(`切换${p.name}账号`,
    "退出将清除本机该平台登录态；确认后将重新扫码登录。","继续切换");
  if(flow!==accountFlowSeq||!ok)return;
  const loggedOut=await accountLogoutRequest(platform,{silent:true});
  if(flow!==accountFlowSeq||!loggedOut)return;
  await accountLoginBegin(platform,{mode:"switch"});
}
async function accountLogout(platform){
  const p=ACCOUNT_PLATFORMS[platform];
  if(!p)return;
  const flow=++accountFlowSeq;
  accountLoginStop();
  const ok=await accountConfirmOpen(`退出${p.name}账号`,
    "退出将清除本机该平台登录态。","退出登录");
  if(flow!==accountFlowSeq||!ok)return;
  await accountLogoutRequest(platform);
}
function accountCancelAll(){
  accountFlowSeq++;
  accountConfirmCancel();
  accountLoginStop();
}
async function loadBiliStatus(force=false){
  if(!force&&biliStatus)return biliStatus;
  if(biliStatusTask)return biliStatusTask;
  biliStatusTask=(async()=>{
    try{
      const r=await api("/api/bili/status");
      biliStatus=r&&typeof r==="object"?r:{installed:false,logged_in:false};
    }catch(e){
      const detail=String(e&&e.message||"未知错误");
      biliStatus={installed:false,logged_in:false,compatible:!/大版本不兼容/.test(detail),error:true,detail};
    }
    biliRenderCard();
    renderAccountRow("bili");
    return biliStatus;
  })();
  try{ return await biliStatusTask; }
  finally{ biliStatusTask=null; }
}
async function loadCliUpdates(force=false){
  if(!force&&cliUpdatesLoaded)return cliUpdates;
  if(cliUpdatesTask)return cliUpdatesTask;
  cliUpdatesTask=(async()=>{
    try{
      const r=await api("/api/system/cli-updates");
      cliUpdates=r&&typeof r==="object"?r:null;
      cliUpdatesLoaded=!!cliUpdates;
    }catch(e){ cliUpdatesLoaded=false; }
    accountInstallAdopt();
    renderAccountRow("douyin");
    renderAccountRow("bili");
    return cliUpdates;
  })();
  try{ return await cliUpdatesTask; }
  finally{ cliUpdatesTask=null; }
}
/* 作品/收藏双 tab：每页 30 条，按 next_max_time 游标追加 */
function douyinEmptyRow(text,isError){
  return `<div class="douyin-empty${isError?" error":""}" role="status">${esc(text)}</div>`;
}
function douyinItemRow(item,index){
  const title=String(item&&item.title||"").trim()||"未命名作品";
  const time=douyinCreatedAt(item&&item.create_time);
  const key=douyinItemKey(item);
  const picked=douyinSelected.has(key);
  const url=douyinItemUrl(item);
  // 标题打开原内容：先确认是不是要导入的作品，再回到列表点“导入”。
  const titleHtml=url
    ?`<a class="douyin-item-title" href="${esc(url)}" target="_blank" rel="noopener noreferrer" title="${esc(title)}">${esc(title)}</a>`
    :`<span class="douyin-item-title" title="${esc(title)}">${esc(title)}</span>`;
  const badge=item&&item.kind==="images"
    ?'<span class="douyin-item-kind">图文</span>':"";
  return `<div class="douyin-item${picked?" selected":""}" data-index="${index}" data-key="${esc(key)}" role="listitem">`+
    `<label class="douyin-item-check"><input class="douyin-item-select" type="checkbox" data-index="${index}"${picked?" checked":""} aria-label="${esc("选择作品："+title)}" /></label>`+
    `<span class="douyin-item-main"><span class="douyin-item-title-row">${titleHtml}${badge}</span>`+
    `<span class="douyin-item-time">${esc(time||"发布时间未知")}</span></span>`+
    `<button class="btn ghost douyin-item-import" type="button" data-index="${index}" aria-label="${esc("导入作品："+title)}">导入</button>`+
    `</div>`;
}
function douyinCursor(payload){
  if(!payload)return null;
  const raw=payload.next_max_time;
  if(raw===null||raw===undefined||raw==="")return null;
  const n=Number(raw);
  return Number.isFinite(n)&&n>0?Math.trunc(n):null;
}
function douyinSetTab(source){
  douyinSource=source==="favorites"?"favorites":"own";
  const own=$("#douyinOwn"), fav=$("#douyinFav"), body=$("#douyinBody");
  if(own)own.setAttribute("aria-selected",String(douyinSource==="own"));
  if(fav)fav.setAttribute("aria-selected",String(douyinSource==="favorites"));
  if(body)body.setAttribute("aria-labelledby",douyinSource==="favorites"?"douyinFav":"douyinOwn");
  discoveryBadgeSync("douyin");
}
function douyinSyncMore(){
  const more=$("#douyinMore"), end=$("#douyinEnd");
  const showMore=!!douyinHasMore&&douyinItems.length>0;
  if(more){
    more.hidden=!showMore;
    more.disabled=douyinLoadingMore;
    more.textContent=douyinLoadingMore?"正在加载…":"加载更多";
  }
  if(end)end.hidden=!(douyinItems.length>0&&!douyinHasMore);
  const batch=$("#douyinBatch");
  if(batch)batch.hidden=!douyinItems.length;
}
function douyinUpdateSelectionUi(){
  const total=douyinItems.length;
  const count=douyinItems.filter(item=>douyinSelected.has(douyinItemKey(item))).length;
  const importBtn=$("#douyinImportSelected"), all=$("#douyinSelectAll");
  if(importBtn){
    importBtn.textContent=`导入所选 (${count})`;
    importBtn.disabled=count===0||douyinImporting;
  }
  if(all){
    all.disabled=total===0||douyinImporting;
    all.setAttribute("aria-pressed",String(total>0&&count===total));
    all.textContent=total>0&&count===total?"取消全选":"全选";
  }
}
function douyinSetProgress(text,isError){
  const box=$("#douyinProgress");
  if(!box)return;
  box.textContent=text||"";
  box.className=`douyin-progress${isError?" error":""}`;
  box.hidden=!text;
}
function douyinBindRows(nodes){
  nodes.forEach(node=>{
    const button=node.querySelector(".douyin-item-import");
    if(button)button.onclick=()=>importDouyinItem(douyinItems[Number(button.dataset.index)]);
    const box=node.querySelector(".douyin-item-select");
    if(box)box.addEventListener("change",()=>douyinToggleItem(Number(box.dataset.index),!!box.checked));
  });
}
function douyinAppendRows(items){
  const list=$("#douyinList");
  if(!list)return;
  const start=douyinItems.length;
  douyinItems=douyinItems.concat(items);
  const holder=document.createElement("div");
  holder.innerHTML=items.map((item,index)=>douyinItemRow(item,start+index)).join("");
  const nodes=[...holder.children];
  nodes.forEach(node=>list.appendChild(node));
  douyinBindRows(nodes);
}
function douyinToggleItem(index,checked){
  const item=douyinItems[index];
  if(!item)return;
  const key=douyinItemKey(item);
  if(!key)return;
  if(checked)douyinSelected.add(key); else douyinSelected.delete(key);
  const list=$("#douyinList");
  const row=list?[...list.querySelectorAll(".douyin-item")].find(el=>el.dataset.index===String(index)):null;
  if(row)row.classList.toggle("selected",checked);
  douyinUpdateSelectionUi();
}
function douyinSelectAll(){
  const total=douyinItems.length;
  const count=douyinItems.filter(item=>douyinSelected.has(douyinItemKey(item))).length;
  const want=count!==total;
  douyinItems.forEach(item=>{
    const key=douyinItemKey(item);
    if(!key)return;
    if(want)douyinSelected.add(key); else douyinSelected.delete(key);
  });
  const list=$("#douyinList");
  if(list)[...list.querySelectorAll(".douyin-item")].forEach(row=>{
    const box=row.querySelector(".douyin-item-select");
    if(box)box.checked=want;
    row.classList.toggle("selected",want);
  });
  douyinUpdateSelectionUi();
}
function douyinMarkItem(item,state){
  const key=douyinItemKey(item);
  const list=$("#douyinList");
  if(!key||!list)return;
  const row=[...list.querySelectorAll(".douyin-item")].find(el=>el.dataset.key===key);
  if(!row)return;
  row.classList.toggle("failed",state==="failed");
  row.dataset.state=state;
  let note=row.querySelector(".douyin-item-note");
  if(!note){
    note=document.createElement("span");
    note.className="douyin-item-note";
    row.appendChild(note);
  }
  note.textContent=state==="failed"?"导入失败":"已导入";
}
async function douyinImportSelected(){
  if(douyinImporting)return;
  const targets=douyinItems.filter(item=>douyinSelected.has(douyinItemKey(item)));
  if(!targets.length)return;
  const seq=++douyinImportSeq;
  const total=targets.length;
  let okCount=0, failCount=0;
  douyinImporting=true;
  douyinUpdateSelectionUi();
  douyinSetProgress(`正在导入 0/${total}…`);
  try{
    for(let i=0;i<total;i++){
      if(seq!==douyinImportSeq)return;
      const item=targets[i];
      douyinSetProgress(`正在导入 ${i+1}/${total}…`);
      const url=douyinItemUrl(item);
      let result={ok:false,error:"缺少链接"};
      if(url){
        if($("#url"))$("#url").value=url;
        if(typeof clearUrlError==="function")clearUrlError();
        result=await submitVideoUrl(url,{skipSelect:okCount>0,skipList:true});
      }
      if(seq!==douyinImportSeq)return;
      if(result&&result.ok){
        okCount++;
        douyinSelected.delete(douyinItemKey(item));
        douyinMarkItem(item,"ok");
      }else{
        failCount++;
        douyinMarkItem(item,"failed");
      }
    }
    if(okCount>0) await loadList();
    douyinSetProgress(failCount
      ?`导入完成：成功 ${okCount} 条，失败 ${failCount} 条`
      :`导入完成：共 ${okCount} 条`,failCount>0);
  }
  finally{
    douyinImporting=false;
    douyinUpdateSelectionUi();
  }
  if(failCount)toast(`有 ${failCount} 条导入失败，可在列表中重试`,'warn');
}
function douyinFailureText(kind,e){
  const message=String(e&&e.message||"未知错误");
  const guide=/auth login|安装|扫码|登录/i.test(message)?"":"请重新展开本卡片扫码登录，或在终端运行 douyin-open-cli auth login。";
  return `暂时无法读取${kind}：${message}${guide?`。${guide}`:""}`;
}
function douyinKind(source){ return source==="favorites"?"收藏":"作品"; }
function douyinLoadingText(source,task,state){
  const stage=cliJobStageText(state&&state.stage);
  const prefix=stage?`${stage}，`:"";
  return `正在读取${douyinKind(source)}…（${prefix}已用 ${cliJobElapsedSeconds(task,state)} 秒）`;
}
function douyinShowLoading(source,task,state){
  if(source!==douyinSource)return;
  const list=$("#douyinList");
  if(list&&!douyinItems.length)list.innerHTML=douyinEmptyRow(douyinLoadingText(source,task,state));
}
async function douyinFetchWorksSync(source,cursor=null){
  let url=`/api/douyin/official/works?source=${source}&count=${DOUYIN_PAGE_SIZE}`;
  if(cursor!==null&&cursor!==undefined)url+=`&max_time=${cursor}`;
  return api(url);
}
async function douyinFetchWorks(source,cursor=null){
  const wanted=source==="favorites"?"favorites":"own";
  const key=`${wanted}:${cursor===null||cursor===undefined?"":cursor}`;
  const running=douyinInflight.get(key);
  if(running)return running;
  const task=(async()=>{
    discoveryBadgeShow("douyin",key);
    try{
      const activeTask={startedAt:Date.now()};
      douyinShowLoading(wanted,activeTask);
      const result=await cliJobRun({
        platform:"douyin",
        action:"works",
        source:wanted,
        payload:Object.assign({count:DOUYIN_PAGE_SIZE},
          cursor===null||cursor===undefined?{}:{max_time:cursor}),
        onRunning:(state,runningTask)=>douyinShowLoading(wanted,runningTask,state),
        fallback:()=>douyinFetchWorksSync(wanted,cursor)
      });
      if(!result)return null;
      if(!result.ok)throw new Error(result.error||"读取失败");
      return douyinCacheState(result.result);
    }finally{
      discoveryBadgeHide("douyin",key);
    }
  })();
  douyinInflight.set(key,task);
  try{ return await task; }
  finally{ if(douyinInflight.get(key)===task)douyinInflight.delete(key); }
}
function douyinCacheState(payload,error){
  if(payload&&payload.nextMaxTime!==undefined){
    return {
      items:Array.isArray(payload.items)?payload.items:[],
      nextMaxTime:payload.nextMaxTime,
      hasMore:!!payload.hasMore&&payload.nextMaxTime!==null,
      error:error||null,
      at:Date.now(),
      fromCache:!!payload.fromCache
    };
  }
  const next=douyinCursor(payload);
  return {
    items:Array.isArray(payload&&payload.items)?payload.items:[],
    nextMaxTime:next,
    hasMore:!!(payload&&payload.has_more)&&next!==null,
    error:error||null,
    at:Date.now(),
    fromCache:!!(payload&&payload.from_cache)
  };
}
function douyinCacheFresh(state){
  return !!(state&&state.at&&Date.now()-state.at<DOUYIN_CACHE_TTL_MS);
}
function douyinInvalidateCache(){
  douyinCacheGen++;
  douyinCache.own=null;
  douyinCache.favorites=null;
  douyinPrefetchTask=null;
  douyinInflight.clear();
  discoveryBadgeReset("douyin");
  cliJobCancelPlatform("douyin");
}
function douyinResetList(source){
  douyinSetTab(source);
  douyinSource=source;
  douyinItems=[];
  douyinSelected=new Set();
  douyinNextMaxTime=null;
  douyinHasMore=false;
  douyinLoadingMore=false;
  douyinSetProgress("");
  douyinUpdateSelectionUi();
  douyinSyncMore();
}
function douyinRenderCached(source){
  const state=douyinCache[source];
  if(!state)return false;
  const list=$("#douyinList");
  if(!list)return false;
  const kind=douyinKind(source);
  douyinResetList(source);
  list.dataset.fromCache=state.fromCache?"1":"0";
  douyinNextMaxTime=state.nextMaxTime;
  douyinHasMore=state.hasMore;
  if(state.error){
    list.innerHTML=douyinEmptyRow(douyinFailureText(kind,state.error),true);
  }else if(!state.items.length){
    list.innerHTML=douyinEmptyRow(source==="favorites"
      ?"收藏列表为空，暂无可导入的作品。"
      :"暂无作品，暂无可导入的内容。");
  }else{
    list.innerHTML="";
    douyinAppendRows(state.items);
  }
  douyinSyncMore();
  douyinUpdateSelectionUi();
  return true;
}
async function douyinPrefetchBoth(){
  if(douyinPrefetchTask)return douyinPrefetchTask;
  const gen=douyinCacheGen;
  const seq=++douyinWorksSeq;
  const task=(async()=>{
    const sources=["own","favorites"];
    const results=await Promise.allSettled(
      sources.map(source=>douyinFetchWorks(source)));
    if(gen!==douyinCacheGen||seq!==douyinWorksSeq)return;
    results.forEach((result,index)=>{
      const source=sources[index];
      if(result.status!=="fulfilled") {
        douyinCache[source]=douyinCacheState(null,result.reason);
        return;
      }
      if(result.value===null)return;   // 任务切换/退出登录已取消，不写入半成品
      douyinCache[source]=douyinCacheState(result.value);
    });
  })();
  douyinPrefetchTask=task;
  task.finally(()=>{ if(douyinPrefetchTask===task)douyinPrefetchTask=null; });
  return task;
}
async function douyinLoadInitial(){
  const list=$("#douyinList");
  if(list&&!douyinCache[douyinSource])
    list.innerHTML=douyinEmptyRow(douyinLoadingText(douyinSource,{startedAt:Date.now()}));
  await douyinPrefetchBoth();
  if(douyinCache[douyinSource])douyinRenderCached(douyinSource);
}
function douyinSelectSource(source){
  const wanted=source==="favorites"?"favorites":"own";
  douyinSetTab(wanted);
  const cached=douyinCache[wanted];
  if(cached&&!cached.error&&douyinCacheFresh(cached)){ douyinRenderCached(wanted); return Promise.resolve(); }
  if(douyinPrefetchTask){
    return douyinPrefetchTask.then(()=>{
      const state=douyinCache[wanted];
      if(state&&!state.error)douyinRenderCached(wanted);
      else return loadDouyinWorks(wanted);
    });
  }
  return loadDouyinWorks(wanted);
}
async function loadDouyinWorks(source){
  const list=$("#douyinList");
  if(!list)return;
  const wanted=source==="favorites"?"favorites":"own";
  const kind=douyinKind(wanted);
  const seq=++douyinWorksSeq;
  const cached=douyinCache[wanted];
  if(cached&&!cached.error){
    douyinRenderCached(wanted);   // 旧缓存先上屏，作业完成后替换
  }else{
    douyinResetList(wanted);
    list.innerHTML=douyinEmptyRow(douyinLoadingText(wanted,{startedAt:Date.now()}));
  }
  try{
    const state=await douyinFetchWorks(wanted);
    if(state===null||seq!==douyinWorksSeq)return;
    douyinCache[wanted]=douyinCacheState(state);
    if(wanted!==douyinSource)return;
    douyinRenderCached(wanted);
  }catch(e){
    if(seq!==douyinWorksSeq)return;
    douyinCache[wanted]=douyinCacheState(null,e);
    if(wanted!==douyinSource)return;
    douyinRenderCached(wanted);
  }
}
async function douyinLoadMore(){
  if(douyinLoadingMore||!douyinHasMore||douyinNextMaxTime===null)return;
  const list=$("#douyinList");
  if(!list)return;
  const seq=douyinWorksSeq;
  const wanted=douyinSource;
  const cursor=douyinNextMaxTime;
  const kind=douyinKind(wanted);
  douyinLoadingMore=true;
  douyinSyncMore();
  douyinUpdateSelectionUi();
  try{
    const page=await douyinFetchWorks(wanted,cursor);
    if(seq!==douyinWorksSeq||wanted!==douyinSource||page===null)return;
    douyinNextMaxTime=page.nextMaxTime;
    douyinHasMore=page.hasMore;
    if(page.items.length)douyinAppendRows(page.items);
    const cached=douyinCache[wanted];
    if(cached){
      cached.items=douyinItems.slice();
      cached.nextMaxTime=douyinNextMaxTime;
      cached.hasMore=douyinHasMore;
      cached.at=Date.now();
    }
  }catch(e){
    if(seq!==douyinWorksSeq)return;
    douyinSetProgress(`加载更多${kind}失败：${String(e&&e.message||"未知错误")}`,true);
  }
  finally{
    if(seq===douyinWorksSeq){
      douyinLoadingMore=false;
      douyinSyncMore();
      douyinUpdateSelectionUi();
    }
  }
}
async function douyinOpenCard(){
  // 状态刷新与作品作业并行发起：展开即提交 works 作业，不再先等 status 返回。
  // 状态已知且确认未安装/不兼容时没有必要起 CLI，跳过作业提交。
  closeOtherDiscoveryCard("douyin");
  discoveryBadgeSync("douyin");
  const cached=douyinCache[douyinSource];
  if(cached&&!cached.error)douyinRenderCached(douyinSource);   // 有缓存先渲染，作业结果回来再替换
  const known=douyinStatus;
  const blocked=!!known&&!known.checking&&
    (!known.installed||known.compatible===false);
  const statusTask=loadDouyinStatus(true);
  const worksTask=(blocked||(cached&&!cached.error&&douyinCacheFresh(cached)))
    ?Promise.resolve()
    :douyinPrefetchBoth();
  await statusTask;
  const st=douyinStatus;
  if(!st||st.checking||!st.installed||st.compatible===false)return;
  if(st.logged_in){
    douyinShowActions(true);
    douyinShowAccount(true,st);
    await worksTask;
    if(douyinCache[douyinSource])douyinRenderCached(douyinSource);
    else if(blocked)await douyinLoadInitial();   // 状态刷新期间才转为已登录：补一次首屏读取
    return;
  }
  if(accountAutoTried.douyin)return;   // 首次展开才自动取码，之后由“扫码登录”/“重新获取二维码”触发
  accountAutoTried.douyin=true;
  await accountLoginBegin("douyin");
}
function importDouyinItem(item){
  const url=douyinItemUrl(item);
  if(!url){ toast("该作品缺少可导入的分享链接","warn"); return; }
  if(!$("#url")||!$("#go")){ toast("导入入口不可用，请刷新页面后重试","warn"); return; }
  $("#url").value=url;
  if(typeof clearUrlError==="function")clearUrlError();
  $("#go").click();
}
if($("#douyinOwn"))$("#douyinOwn").onclick=()=>douyinSelectSource("own");
if($("#douyinFav"))$("#douyinFav").onclick=()=>douyinSelectSource("favorites");
if($("#douyinMore"))$("#douyinMore").onclick=douyinLoadMore;
if($("#douyinSelectAll"))$("#douyinSelectAll").onclick=douyinSelectAll;
if($("#douyinImportSelected"))$("#douyinImportSelected").onclick=douyinImportSelected;
if($("#douyinLogin"))$("#douyinLogin").onclick=()=>accountLoginBegin("douyin");
if($("#douyinBrowserLogin"))$("#douyinBrowserLogin").onclick=douyinBrowserLogin;
if($("#accountBrowserLogin-douyin"))$("#accountBrowserLogin-douyin").onclick=douyinBrowserLogin;
if($("#douyinBrowserRefresh"))$("#douyinBrowserRefresh").onclick=()=>loadDouyinBrowserStatus(true);
if($("#accountBrowserRefresh-douyin"))$("#accountBrowserRefresh-douyin").onclick=()=>loadDouyinBrowserStatus(true);
if($("#douyinAccountSwitch"))$("#douyinAccountSwitch").onclick=()=>accountSwitch("douyin");
if($("#accountLoginCancel"))$("#accountLoginCancel").onclick=accountLoginCancel;
if($("#accountLoginRetry"))$("#accountLoginRetry").onclick=()=>accountLoginBegin(accountLogin.platform||"douyin");
if($("#accountLoginDialog"))$("#accountLoginDialog").addEventListener("close",accountLoginHandleDialogClose);
if($("#accountConfirmOk"))$("#accountConfirmOk").onclick=()=>accountConfirmAnswer(true);
if($("#accountConfirmCancel"))$("#accountConfirmCancel").onclick=()=>accountConfirmAnswer(false);
if($("#accountConfirmDialog"))$("#accountConfirmDialog").addEventListener("close",()=>{
  if(accountConfirmResolve)accountConfirmCancel();
});
if($("#douyinCard"))$("#douyinCard").addEventListener("toggle",()=>{
  discoveryBadgeSync("douyin");
  if($("#douyinCard").open)douyinOpenCard();
});
/* ---- B站发现列表：与抖音同构，作业端点 + 60 秒缓存（bit 每次调用约 10 秒） ---- */
let biliItems=[], biliWorksSeq=0;
let biliSource="own", biliHasMore=false;
let biliImporting=false, biliSelected=new Set();
let biliImportSeq=0;
let biliOwnPage=0, biliOwnNextPage=null, biliOwnLoading=false;
let biliFavFolderId="", biliFavPage=0, biliFavNextPage=null;
let biliFavLoading=false, biliFavFolders=null, biliFavFoldersTask=null;
const BILI_OWN_PAGE_SIZE=20;
const BILI_FAV_PAGE_SIZE=20;
const BILI_SOURCES=["own","fav"];
const BILI_SOURCE_LABELS={own:"作品",fav:"收藏"};
const BILI_CACHE_TTL_MS=60000;
const biliCache={own:null};
const biliFavCache=new Map();
let biliCacheGen=0, biliPrefetchTask=null;
const biliInflight=new Map();
function biliIdleText(){
  return "选择“我的作品 / 我的收藏”，勾选后批量导入或点击条目右侧“导入”。";
}
function biliDisplayAccount(status){
  if(!status)return "";
  const display=String(status.display_account||"").trim();
  if(display)return display;
  const raw=status.account_id!==undefined&&status.account_id!==null
    ?status.account_id
    :(status.uid!==undefined&&status.uid!==null?status.uid:"");
  return raw?`UID ${shortAccountId(raw)}`:"";
}
function biliShowActions(show){
  const tabs=$("#biliActions"), body=$("#biliBody");
  if(tabs)tabs.hidden=!show;
  if(body)body.hidden=!show;
}
function biliShowLogin(show){
  const button=$("#biliLogin");
  if(button)button.hidden=!show;
}
function biliShowAccount(show,status){
  const bar=$("#biliAccountBar");
  if(bar)bar.hidden=!show;
  const label=$("#biliAccountId");
  if(!label)return;
  const raw=status&&status.account_id!==undefined&&status.account_id!==null
    ?String(status.account_id)
    :(status&&status.uid!==undefined&&status.uid!==null?String(status.uid):"");
  label.textContent=show?(biliDisplayAccount(status)||(raw?"UID …":"已登录")):"";
  label.title=show&&raw?`UID ${raw}`:"";
}
function biliRenderCard(){
  const statusEl=$("#biliStatus");
  if(!statusEl)return;
  const st=biliStatus;
  const hint=st&&String(st.hint||"").trim();
  if(!st){
    statusEl.className="douyin-status error";
    statusEl.textContent="无法读取 B站 CLI 状态。仍可直接粘贴 B站视频链接导入。";
    biliShowActions(false); biliShowLogin(false); biliShowAccount(false);
    return;
  }
  if(st.compatible===false){
    statusEl.className="douyin-status error";
    statusEl.textContent=String(st.detail||"").trim()||CLI_INCOMPATIBLE_TEXT;
    biliShowActions(false); biliShowLogin(false); biliShowAccount(false);
    return;
  }
  if(st.checking){
    statusEl.className="douyin-status";
    statusEl.textContent="正在检查 B站 CLI（安装/更新可能正在进行）…";
    biliShowActions(false); biliShowLogin(false); biliShowAccount(false);
    return;
  }
  if(!st.installed){
    statusEl.className=st.error?"douyin-status error":"douyin-status";
    statusEl.textContent=st.error
      ?`无法读取 B站 CLI 状态：${String(st.detail||"未知错误")}。仍可直接粘贴 B站视频链接导入。`
      :(hint||"未检测到 B站命令行工具 bit（bili-tools）。请在设置页一键安装，或手动粘贴 B站链接导入。");
    biliShowActions(false); biliShowLogin(false); biliShowAccount(false);
    return;
  }
  if(!st.logged_in){
    statusEl.className="douyin-status";
    statusEl.textContent=hint||"B站通道尚未登录。展开本卡片即可扫码登录。";
    biliShowActions(false); biliShowLogin(true); biliShowAccount(false);
    return;
  }
  statusEl.className="douyin-status ready";
  const version=st.cli_version?`（v${st.cli_version}）`:"";
  const account=biliDisplayAccount(st);
  statusEl.textContent=`B站通道已就绪${version}${account?` · ${account}`:""}。${biliIdleText()}`;
  biliShowActions(true); biliShowLogin(false); biliShowAccount(true,st);
}
function biliItemKey(item){
  return String(item&&(item.bvid||item.url||item.id)||"");
}
function biliItemUrl(item){ return String(item&&item.url||"").trim(); }
function biliItemRow(item,index){
  const title=String(item&&item.title||"").trim()||"未命名视频";
  const duration=item&&item.duration;
  const durationText=duration===null||duration===undefined||duration===""
    ?"":fmtDurationSeconds(duration);
  const meta=[item&&item.author,durationText,
    douyinCreatedAt(item&&(item.pubdate||item.create_time))].filter(Boolean).join(" · ");
  const key=biliItemKey(item);
  const picked=biliSelected.has(key);
  const url=biliItemUrl(item);
  const titleHtml=url
    ?`<a class="douyin-item-title" href="${esc(url)}" target="_blank" rel="noopener noreferrer" title="${esc(title)}">${esc(title)}</a>`
    :`<span class="douyin-item-title" title="${esc(title)}">${esc(title)}</span>`;
  const badge=item&&item.kind==="images"
    ?'<span class="douyin-item-kind">图文</span>':"";
  return `<div class="douyin-item${picked?" selected":""}" data-index="${index}" data-key="${esc(key)}" role="listitem">`+
    `<label class="douyin-item-check"><input class="douyin-item-select" type="checkbox" data-index="${index}"${picked?" checked":""} aria-label="${esc("选择视频："+title)}" /></label>`+
    `<span class="douyin-item-main"><span class="douyin-item-title-row">${titleHtml}${badge}</span>`+
    `<span class="douyin-item-time">${esc(meta||"信息未知")}</span></span>`+
    `<button class="btn ghost douyin-item-import" type="button" data-index="${index}" aria-label="${esc("导入视频："+title)}">导入</button>`+
    `</div>`;
}
function biliCacheState(payload,error){
  const hasMore=payload&&(payload.has_more!==undefined?payload.has_more:payload.hasMore);
  const raw=payload&&(payload.next_page!==undefined?payload.next_page:payload.nextPage);
  const nextPage=hasMore&&raw!==null&&raw!==undefined&&Number(raw)>=1
    ?Number(raw):null;
  return {
    items:Array.isArray(payload&&payload.items)?payload.items:[],
    hasMore:!!hasMore,
    nextPage,
    error:error||null,
    at:Date.now(),
    fromCache:!!(payload&&(payload.from_cache!==undefined?payload.from_cache:payload.fromCache))
  };
}
function biliShowFolderBar(show){
  const bar=$("#biliFolderBar");
  if(bar)bar.hidden=!show;
}
function biliSetTab(source){
  biliSource=BILI_SOURCES.includes(source)?source:"own";
  const map={own:$("#biliOwn"),fav:$("#biliFav")};
  Object.keys(map).forEach(key=>{
    if(map[key])map[key].setAttribute("aria-selected",String(key===biliSource));
  });
  const body=$("#biliBody");
  if(body)body.setAttribute("aria-labelledby",`bili${biliSource[0].toUpperCase()}${biliSource.slice(1)}`);
  biliShowFolderBar(biliSource==="fav");
  discoveryBadgeSync("bili");
}
function biliSyncMore(){
  const end=$("#biliEnd"), more=$("#biliMore");
  const hasItems=biliItems.length>0;
  const loading=biliSource==="fav"?biliFavLoading:biliOwnLoading;
  if(more){
    more.hidden=!(biliHasMore&&hasItems);
    more.disabled=loading;
    more.textContent=loading?"正在加载…":"加载更多";
  }
  if(end){
    end.hidden=!(hasItems&&!biliHasMore);
    end.textContent="已全部加载";
  }
  const batch=$("#biliBatch");
  if(batch)batch.hidden=!biliItems.length;
}
function biliUpdateSelectionUi(){
  const total=biliItems.length;
  const count=biliItems.filter(item=>biliSelected.has(biliItemKey(item))).length;
  const importBtn=$("#biliImportSelected"), all=$("#biliSelectAll");
  if(importBtn){
    importBtn.textContent=`导入所选 (${count})`;
    importBtn.disabled=count===0||biliImporting;
  }
  if(all){
    all.disabled=total===0||biliImporting;
    all.setAttribute("aria-pressed",String(total>0&&count===total));
    all.textContent=total>0&&count===total?"取消全选":"全选";
  }
}
function biliSetProgress(text,isError){
  const box=$("#biliProgress");
  if(!box)return;
  box.textContent=text||"";
  box.className=`douyin-progress${isError?" error":""}`;
  box.hidden=!text;
}
function biliEmptyRow(text,isError){
  return `<div class="douyin-empty${isError?" error":""}" role="status">${esc(text)}</div>`;
}
function biliKind(source){ return BILI_SOURCE_LABELS[source]||"历史"; }
function biliLoadingText(source,task,state){
  const stage=cliJobStageText(state&&state.stage);
  const prefix=stage?`${stage}，`:"";
  return `正在读取${biliKind(source)}…（${prefix}已用 ${cliJobElapsedSeconds(task,state)} 秒）`;
}
function biliShowLoading(source,task,state){
  if(source!==biliSource)return;
  const list=$("#biliList");
  if(list&&!biliItems.length)list.innerHTML=biliEmptyRow(biliLoadingText(source,task,state));
}
function biliFailureText(kind,error){
  const message=String(error&&(error.message||error)||"未知错误");
  const guide=/auth login|安装|扫码|登录/i.test(message)?"":"请重新展开本卡片扫码登录，或在终端运行 bit auth login。";
  return `暂时无法读取B站${kind}：${message}${guide?`。${guide}`:""}`;
}
function biliCacheFresh(state){
  return !!(state&&state.at&&Date.now()-state.at<BILI_CACHE_TTL_MS);
}
function biliInvalidateCache(){
  biliCacheGen++;
  biliCache.own=null;
  biliOwnPage=0;
  biliOwnNextPage=null;
  biliOwnLoading=false;
  biliFavCache.clear();
  biliFavFolders=null;
  biliFavFoldersTask=null;
  biliFavFolderId="";
  biliFavPage=0;
  biliFavNextPage=null;
  biliFavLoading=false;
  biliPrefetchTask=null;
  biliInflight.clear();
  discoveryBadgeReset("bili");
  cliJobCancelPlatform("bili");
}
async function biliFetchOwnPage(page){
  const pageNo=Number(page);
  const key=`own:${pageNo}`;
  const running=biliInflight.get(key);
  if(running)return running;
  const task=(async()=>{
    discoveryBadgeShow("bili",key);
    try{
      biliShowLoading("own",{startedAt:Date.now()});
      const result=await cliJobRun({
        platform:"bili",
        action:"own",
        source:"own",
        payload:{page:pageNo,page_size:BILI_OWN_PAGE_SIZE},
        onRunning:(state,runningTask)=>biliShowLoading("own",runningTask,state)
      });
      if(!result)return null;
      if(!result.ok)throw new Error(result.error||"读取失败");
      const payload=result.result||{};
      const items=Array.isArray(payload.items)?payload.items:[];
      const hasMore=!!(payload.has_more!==undefined?payload.has_more:payload.hasMore);
      let nextPage=payload.next_page!==undefined&&payload.next_page!==null
        ?Number(payload.next_page):null;
      if(hasMore&&!(nextPage>=1))nextPage=pageNo+1;
      return {
        page:pageNo,
        items,
        has_more:hasMore,
        next_page:hasMore?nextPage:null,
        total:payload.total,
        from_cache:!!(payload.from_cache!==undefined?payload.from_cache:payload.fromCache)
      };
    }finally{
      discoveryBadgeHide("bili",key);
    }
  })();
  biliInflight.set(key,task);
  try{ return await task; }
  finally{ if(biliInflight.get(key)===task)biliInflight.delete(key); }
}
function biliFavCacheKey(folderId,page){
  return `${String(folderId)}:${Number(page)}`;
}
function biliFavCacheGet(folderId,page){
  const entry=biliFavCache.get(biliFavCacheKey(folderId,page));
  if(!entry||Date.now()-entry.at>=BILI_CACHE_TTL_MS)return null;
  return entry;
}
function biliSyncFolderSelect(){
  const select=$("#biliFolderSelect");
  if(!select||select.disabled)return;
  const value=String(biliFavFolderId||"");
  const found=[...select.querySelectorAll("option")].some(option=>option.value===value);
  if(found)select.value=value;
}
function biliRenderFolders(items){
  const select=$("#biliFolderSelect");
  if(!select)return;
  const list=Array.isArray(items)?items:[];
  if(!list.length){
    select.innerHTML='<option value="">暂无收藏夹</option>';
    select.disabled=true;
    return;
  }
  select.disabled=false;
  select.innerHTML=list.map(item=>{
    const id=String(item.media_id);
    const title=String(item.title||"").trim()||"未命名收藏夹";
    const count=item.count===null||item.count===undefined||item.count===""
      ?"" :`（${item.count}）`;
    return `<option value="${esc(id)}">${esc(title+count)}</option>`;
  }).join("");
  const ids=list.map(item=>String(item.media_id));
  const current=ids.includes(String(biliFavFolderId||""))
    ?String(biliFavFolderId):ids[0];
  select.value=current;
  biliFavFolderId=current;
}
async function biliLoadFavFolders(force=false){
  if(!force&&Array.isArray(biliFavFolders))return biliFavFolders;
  if(biliFavFoldersTask)return biliFavFoldersTask;
  const task=(async()=>{
    const payload=await api("/api/bili/folders");
    const items=Array.isArray(payload&&payload.items)
      ?payload.items.filter(item=>item&&item.media_id!==undefined&&
        item.media_id!==null&&String(item.media_id).trim())
      :[];
    biliFavFolders=items;
    biliRenderFolders(items);
    return items;
  })();
  biliFavFoldersTask=task;
  try{ return await task; }
  finally{ if(biliFavFoldersTask===task)biliFavFoldersTask=null; }
}
async function biliFetchFavPage(folderId,page){
  const badgeKey=`fav:${String(folderId)}:${Number(page)}`;
  discoveryBadgeShow("bili",badgeKey);
  try{
    biliShowLoading("fav",{startedAt:Date.now()});
    const result=await cliJobRun({
      platform:"bili",
      action:"fav",
      source:"fav",
      payload:{media_id:folderId,page,page_size:BILI_FAV_PAGE_SIZE},
      onRunning:(state,runningTask)=>biliShowLoading("fav",runningTask,state)
    });
    if(!result)return null;
    if(!result.ok)throw new Error(result.error||"读取失败");
    const payload=result.result||{};
    const items=Array.isArray(payload.items)?payload.items:[];
    const hasMore=!!(payload.has_more!==undefined?payload.has_more:payload.hasMore);
    let nextPage=payload.next_page!==undefined&&payload.next_page!==null
      ?Number(payload.next_page):null;
    if(hasMore&&!(nextPage>=1))nextPage=page+1;
    return {
      items,
      has_more:hasMore,
      next_page:hasMore?nextPage:null,
      from_cache:!!(payload.from_cache!==undefined?payload.from_cache:payload.fromCache)
    };
  }finally{
    discoveryBadgeHide("bili",badgeKey);
  }
}
function biliApplyFavPage(folderId,page,state,reset){
  const list=$("#biliList");
  if(!list)return;
  if(reset)biliResetList("fav");
  biliFavFolderId=String(folderId);
  biliSyncFolderSelect();
  biliFavPage=page;
  biliHasMore=!!state.has_more;
  biliFavNextPage=biliHasMore?(Number(state.next_page)||page+1):null;
  list.dataset.fromCache=state.from_cache?"1":"0";
  if(state.error){
    list.innerHTML=biliEmptyRow(biliFailureText("收藏",state.error),true);
  }else if(!biliItems.length&&!state.items.length){
    if(reset)list.innerHTML=biliEmptyRow("该收藏夹暂无内容，暂无可导入的视频。");
  }else if(state.items.length){
    if(reset)list.innerHTML="";
    const existing=new Set(biliItems.map(biliItemKey));
    const fresh=[];
    state.items.forEach(item=>{
      const key=biliItemKey(item);
      if(!key||existing.has(key))return;
      existing.add(key);
      fresh.push(item);
    });
    biliAppendRows(fresh);
  }
  biliSyncMore();
  biliUpdateSelectionUi();
}
async function biliLoadFavPage(folderId,page,opts={}){
  const id=String(folderId||"").trim();
  const pageNo=Number(page);
  if(!id||!Number.isInteger(pageNo)||pageNo<1)return;
  const reset=!!opts.reset;
  const cached=biliFavCacheGet(id,pageNo);
  if(cached){ biliApplyFavPage(id,pageNo,cached,reset); return; }
  if(!reset&&biliFavLoading)return;
  const seq=++biliWorksSeq;
  if(reset){
    biliResetList("fav");
    const list=$("#biliList");
    if(list)list.innerHTML=biliEmptyRow(biliLoadingText("fav",{startedAt:Date.now()}));
  }else{
    biliFavLoading=true;
    biliSyncMore();
  }
  try{
    const state=await biliFetchFavPage(id,pageNo);
    if(!state||seq!==biliWorksSeq)return;
    const entry={
      items:state.items,
      has_more:state.has_more,
      next_page:state.next_page,
      from_cache:state.from_cache,
      at:Date.now()
    };
    biliFavCache.set(biliFavCacheKey(id,pageNo),entry);
    if(biliFavFolderId&&String(biliFavFolderId)!==id)return;
    biliFavLoading=false;
    biliApplyFavPage(id,pageNo,entry,reset);
  }catch(e){
    if(seq!==biliWorksSeq)return;
    biliFavLoading=false;
    if(reset){
      biliResetList("fav");
      const list=$("#biliList");
      if(list)list.innerHTML=biliEmptyRow(biliFailureText("收藏",e),true);
    }else{
      biliSetProgress(`加载更多失败：${String(e&&e.message||e)}`,true);
      biliSyncMore();
    }
  }
}
function biliApplyOwnPage(page,state,reset){
  const list=$("#biliList");
  if(!list)return;
  if(reset)biliResetList("own");
  biliOwnPage=Number(page)||1;
  biliHasMore=!!state.has_more;
  biliOwnNextPage=biliHasMore?(Number(state.next_page)||biliOwnPage+1):null;
  list.dataset.fromCache=state.from_cache?"1":"0";
  if(state.error){
    list.innerHTML=biliEmptyRow(biliFailureText("作品",state.error),true);
  }else if(!biliItems.length&&!state.items.length){
    if(reset)list.innerHTML=biliEmptyRow("暂无作品，暂无可导入的视频。");
  }else if(state.items.length){
    if(reset)list.innerHTML="";
    const existing=new Set(biliItems.map(biliItemKey));
    const fresh=[];
    state.items.forEach(item=>{
      const key=biliItemKey(item);
      if(!key||existing.has(key))return;
      existing.add(key);
      fresh.push(item);
    });
    biliAppendRows(fresh);
  }
  biliSyncMore();
  biliUpdateSelectionUi();
}
async function biliLoadOwnPage(page,opts={}){
  const pageNo=Number(page);
  if(!Number.isInteger(pageNo)||pageNo<1)return;
  const reset=!!opts.reset;
  const seq=++biliWorksSeq;
  const list=$("#biliList");
  if(reset){
    const cached=biliCache.own;
    if(cached&&!cached.error){
      biliRenderCached("own");   // 有缓存先上屏，后台作业完成后替换
    }else{
      biliResetList("own");
      if(list)list.innerHTML=biliEmptyRow(biliLoadingText("own",{startedAt:Date.now()}));
    }
  }else{
    biliOwnLoading=true;
    biliSyncMore();
    biliUpdateSelectionUi();
  }
  try{
    const state=await biliFetchOwnPage(pageNo);
    if(!state||seq!==biliWorksSeq)return;
    biliApplyOwnPage(pageNo,state,reset);
    const cached=biliCache.own;
    if(reset||!cached){
      biliCache.own=biliCacheState({
        items:biliItems.slice(),
        has_more:biliHasMore,
        next_page:biliOwnNextPage,
        from_cache:state.from_cache
      });
    }else{
      cached.items=biliItems.slice();
      cached.hasMore=biliHasMore;
      cached.nextPage=biliOwnNextPage;
      cached.at=Date.now();
      cached.fromCache=!!state.from_cache;
    }
  }catch(e){
    if(seq!==biliWorksSeq)return;
    if(reset){
      biliResetList("own");
      if(list)list.innerHTML=biliEmptyRow(biliFailureText("作品",e),true);
    }else{
      biliSetProgress(`加载更多作品失败：${String(e&&e.message||e)}`,true);
    }
  }
  finally{
    if(seq===biliWorksSeq){
      biliOwnLoading=false;
      biliSyncMore();
      biliUpdateSelectionUi();
    }
  }
}
async function biliLoadFavTab(){
  const seq=++biliWorksSeq;
  biliSetTab("fav");
  biliShowFolderBar(true);
  const list=$("#biliList");
  if(!Array.isArray(biliFavFolders)&&list)
    list.innerHTML=biliEmptyRow("正在读取收藏夹…");
  try{
    const folders=await biliLoadFavFolders();
    if(seq!==biliWorksSeq)return;
    if(!folders.length){
      biliResetList("fav");
      if(list)list.innerHTML=biliEmptyRow("该账号下没有可用的收藏夹，暂无可导入的视频。");
      return;
    }
    const ids=folders.map(item=>String(item.media_id));
    let folderId=String(biliFavFolderId||"");
    if(!ids.includes(folderId))folderId=ids[0];
    biliFavFolderId=folderId;
    biliSyncFolderSelect();
    await biliLoadFavPage(folderId,1,{reset:true});
  }catch(e){
    if(seq!==biliWorksSeq)return;
    biliResetList("fav");
    if(list)list.innerHTML=biliEmptyRow(biliFailureText("收藏夹",e),true);
  }
}
function biliBindRows(nodes){
  nodes.forEach(node=>{
    const button=node.querySelector(".douyin-item-import");
    if(button)button.onclick=()=>importBiliItem(biliItems[Number(button.dataset.index)]);
    const box=node.querySelector(".douyin-item-select");
    if(box)box.addEventListener("change",()=>biliToggleItem(Number(box.dataset.index),!!box.checked));
  });
}
function biliAppendRows(items){
  const list=$("#biliList");
  if(!list)return;
  const start=biliItems.length;
  biliItems=biliItems.concat(items);
  const holder=document.createElement("div");
  holder.innerHTML=items.map((item,index)=>biliItemRow(item,start+index)).join("");
  const nodes=[...holder.children];
  nodes.forEach(node=>list.appendChild(node));
  biliBindRows(nodes);
}
function biliToggleItem(index,checked){
  const item=biliItems[index];
  if(!item)return;
  const key=biliItemKey(item);
  if(!key)return;
  if(checked)biliSelected.add(key); else biliSelected.delete(key);
  const list=$("#biliList");
  const row=list?[...list.querySelectorAll(".douyin-item")].find(el=>el.dataset.index===String(index)):null;
  if(row)row.classList.toggle("selected",checked);
  biliUpdateSelectionUi();
}
function biliSelectAll(){
  const total=biliItems.length;
  const count=biliItems.filter(item=>biliSelected.has(biliItemKey(item))).length;
  const want=count!==total;
  biliItems.forEach(item=>{
    const key=biliItemKey(item);
    if(!key)return;
    if(want)biliSelected.add(key); else biliSelected.delete(key);
  });
  const list=$("#biliList");
  if(list)[...list.querySelectorAll(".douyin-item")].forEach(row=>{
    const box=row.querySelector(".douyin-item-select");
    if(box)box.checked=want;
    row.classList.toggle("selected",want);
  });
  biliUpdateSelectionUi();
}
function biliMarkItem(item,state){
  const key=biliItemKey(item);
  const list=$("#biliList");
  if(!key||!list)return;
  const row=[...list.querySelectorAll(".douyin-item")].find(el=>el.dataset.key===key);
  if(!row)return;
  row.classList.toggle("failed",state==="failed");
  row.dataset.state=state;
  let note=row.querySelector(".douyin-item-note");
  if(!note){
    note=document.createElement("span");
    note.className="douyin-item-note";
    row.appendChild(note);
  }
  note.textContent=state==="failed"?"导入失败":"已导入";
}
async function biliImportSelected(){
  if(biliImporting)return;
  const targets=biliItems.filter(item=>biliSelected.has(biliItemKey(item)));
  if(!targets.length)return;
  const seq=++biliImportSeq;
  const total=targets.length;
  let okCount=0, failCount=0;
  biliImporting=true;
  biliUpdateSelectionUi();
  biliSetProgress(`正在导入 0/${total}…`);
  try{
    for(let i=0;i<total;i++){
      if(seq!==biliImportSeq)return;
      const item=targets[i];
      biliSetProgress(`正在导入 ${i+1}/${total}…`);
      const url=biliItemUrl(item);
      let result={ok:false,error:"缺少链接"};
      if(url){
        if($("#url"))$("#url").value=url;
        if(typeof clearUrlError==="function")clearUrlError();
        result=await submitVideoUrl(url,{skipSelect:okCount>0,skipList:true});
      }
      if(seq!==biliImportSeq)return;
      if(result&&result.ok){
        okCount++;
        biliSelected.delete(biliItemKey(item));
        biliMarkItem(item,"ok");
      }else{
        failCount++;
        biliMarkItem(item,"failed");
      }
    }
    if(okCount>0) await loadList();
    biliSetProgress(failCount
      ?`导入完成：成功 ${okCount} 条，失败 ${failCount} 条`
      :`导入完成：共 ${okCount} 条`,failCount>0);
  }
  finally{
    biliImporting=false;
    biliUpdateSelectionUi();
  }
  if(failCount)toast(`有 ${failCount} 条导入失败，可在列表中重试`,'warn');
}
function biliResetList(source){
  biliSetTab(source);
  biliItems=[];
  biliSelected=new Set();
  biliHasMore=false;
  if(source==="own"){
    biliOwnPage=0;
    biliOwnNextPage=null;
    biliOwnLoading=false;
  }
  biliSetProgress("");
  biliUpdateSelectionUi();
  biliSyncMore();
}
function biliRenderCached(source){
  const state=biliCache[source];
  if(!state)return false;
  const list=$("#biliList");
  if(!list)return false;
  const kind=biliKind(source);
  biliResetList(source);
  list.dataset.fromCache=state.fromCache?"1":"0";
  biliHasMore=state.hasMore;
  if(source==="own"){
    biliOwnPage=1;
    biliOwnNextPage=biliHasMore?(Number(state.nextPage)||2):null;
  }
  if(state.error){
    list.innerHTML=biliEmptyRow(biliFailureText(kind,state.error),true);
  }else if(!state.items.length){
    list.innerHTML=biliEmptyRow(`暂无${kind}内容，暂无可导入的视频。`);
  }else{
    list.innerHTML="";
    biliAppendRows(state.items);
  }
  biliSyncMore();
  biliUpdateSelectionUi();
  return true;
}
async function biliPrefetchBoth(){
  if(biliPrefetchTask)return biliPrefetchTask;
  const gen=biliCacheGen;
  const seq=++biliWorksSeq;
  const task=(async()=>{
    const sources=["own"];
    const results=await Promise.allSettled(
      sources.map(source=>biliFetchOwnPage(1)));
    if(gen!==biliCacheGen||seq!==biliWorksSeq)return;
    results.forEach((result,index)=>{
      const source=sources[index];
      if(result.status!=="fulfilled"){
        biliCache[source]=biliCacheState(null,result.reason);
        return;
      }
      if(result.value===null)return;
      biliCache[source]=biliCacheState(result.value);
    });
  })();
  biliPrefetchTask=task;
  task.finally(()=>{ if(biliPrefetchTask===task)biliPrefetchTask=null; });
  return task;
}
async function biliLoadInitial(){
  if(biliSource==="fav"){ await biliLoadFavTab(); return; }
  const list=$("#biliList");
  if(list&&!biliCache[biliSource])
    list.innerHTML=biliEmptyRow(biliLoadingText(biliSource,{startedAt:Date.now()}));
  await biliPrefetchBoth();
  if(biliCache[biliSource])biliRenderCached(biliSource);
}
function biliSelectSource(source){
  const wanted=BILI_SOURCES.includes(source)?source:"own";
  if(wanted==="fav")return biliLoadFavTab();
  if(biliSource==="fav"){
    biliWorksSeq++;
    biliFavLoading=false;
  }
  biliSetTab(wanted);
  biliShowFolderBar(false);
  const cached=biliCache.own;
  if(cached&&!cached.error&&biliCacheFresh(cached)){ biliRenderCached("own"); return Promise.resolve(); }
  if(biliPrefetchTask){
    return biliPrefetchTask.then(()=>{
      const state=biliCache.own;
      if(state&&!state.error)biliRenderCached("own");
      else return biliLoadOwnPage(1,{reset:true});
    });
  }
  return biliLoadOwnPage(1,{reset:true});
}
async function biliOpenCard(){
  closeOtherDiscoveryCard("bili");
  discoveryBadgeSync("bili");
  const cached=biliCache[biliSource];
  if(cached&&!cached.error)biliRenderCached(biliSource);   // 有缓存先渲染，后台作业完成再刷新
  if(!biliStatus||biliStatus.checking)await loadBiliStatus(true);
  const st=biliStatus;
  if(!st||st.checking||!st.installed||st.compatible===false)return;
  if(st.logged_in){
    biliShowActions(true);
    biliShowAccount(true,st);
    const state=biliCache[biliSource];
    if(state&&!state.error&&biliCacheFresh(state)){ biliRenderCached(biliSource); return; }
    await biliLoadInitial();
    return;
  }
  biliShowLogin(true);
  if(accountAutoTried.bili)return;
  accountAutoTried.bili=true;
  await accountLoginBegin("bili");
}
function importBiliItem(item){
  const url=biliItemUrl(item);
  if(!url){ toast("该视频缺少可导入的链接","warn"); return; }
  if(!$("#url")||!$("#go")){ toast("导入入口不可用，请刷新页面后重试","warn"); return; }
  $("#url").value=url;
  if(typeof clearUrlError==="function")clearUrlError();
  $("#go").click();
}
function biliLoadMore(){
  if(biliSource==="fav"){
    if(biliFavLoading||!biliHasMore||!biliFavNextPage)return;
    return biliLoadFavPage(biliFavFolderId,biliFavNextPage,{reset:false});
  }
  if(biliOwnLoading||!biliHasMore||!biliOwnNextPage)return;
  return biliLoadOwnPage(biliOwnNextPage,{reset:false});
}
if($("#biliOwn"))$("#biliOwn").onclick=()=>biliSelectSource("own");
if($("#biliFav"))$("#biliFav").onclick=()=>biliSelectSource("fav");
if($("#biliFolderSelect"))$("#biliFolderSelect").addEventListener("change",()=>{
  const select=$("#biliFolderSelect");
  const id=String(select&&select.value||"").trim();
  if(!id||id===biliFavFolderId)return;
  biliFavFolderId=id;
  biliFavPage=0;
  biliFavNextPage=null;
  biliSelected=new Set();
  biliLoadFavPage(id,1,{reset:true});
});
if($("#biliMore"))$("#biliMore").onclick=biliLoadMore;
if($("#biliSelectAll"))$("#biliSelectAll").onclick=biliSelectAll;
if($("#biliImportSelected"))$("#biliImportSelected").onclick=biliImportSelected;
if($("#biliLogin"))$("#biliLogin").onclick=()=>accountLoginBegin("bili");
if($("#biliAccountSwitch"))$("#biliAccountSwitch").onclick=()=>accountSwitch("bili");
if($("#biliCard"))$("#biliCard").addEventListener("toggle",()=>{
  discoveryBadgeSync("bili");
  if($("#biliCard").open)biliOpenCard();
});
/* 分享文案粘贴即解析：自动改成规范链接，标题/标签写入输入框提示，导入无需二次编辑 */
let previewSeq=0;
const previewCache=new Map();
function applyPreview(m,raw,rewrite){
  if($("#url").value.trim()!==raw)return;
  if(rewrite&&m.source&&m.source!==raw)$("#url").value=m.source;
  const tags=m.tags?.length?' · #'+m.tags.slice(0,2).join(' #'):'';
  $("#url").placeholder=m.title?`已识别：${m.title.slice(0,56)}${tags}`:'粘贴视频链接（B站 / 抖音 / YouTube / X），或本地文件路径';
  $("#url").title=m.title?`标题：${m.title}\n标签：${(m.tags||[]).join('、')||'无'}`:'';
}
async function previewLink(rewrite=true){
  const raw=$("#url").value.trim(); const seq=++previewSeq;
  if(!raw)return;
  // 本地文件路径：不做联网解析（也避免把 D:\... 误判为无效链接）
  if(/^[A-Za-z]:[\\/]/.test(raw)||raw.startsWith('/')||raw.startsWith('file:'))return;
  // step34 P7：明显不是链接/分享文案的纯文本，直接给提示，不叫后端（后端 parse 会原文回显导致误报"已识别"）
  const looksLikeLink=/https?:\/\/|\bwww\.|b23\.tv|youtu\.be|\.com\/|\.cn\//i.test(raw);
  if(!looksLikeLink){
    $("#url").placeholder='未识别为视频链接，请粘贴B站/抖音/YouTube/X 链接或本地文件路径';
    return;
  }
  // 粘贴与失焦会各触发一次；同一原始输入只请求一次 `/api/parse`。
  if(previewCache.has(raw)){
    if(seq===previewSeq) applyPreview(previewCache.get(raw),raw,rewrite);
    return;
  }
  try{
    const m=await api("/api/parse",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({url:raw})});
    if(seq!==previewSeq||$("#url").value.trim()!==raw)return;
    previewCache.set(raw,m);
    if(previewCache.size>20) previewCache.delete(previewCache.keys().next().value);
    applyPreview(m,raw,rewrite);
  }catch(e){
    // step34 P7：解析失败给温和提示，不静默。不覆盖已输入内容，用户可直接点导入由后端兜底报错。
    if(seq===previewSeq && $("#url").value.trim()===raw)
      $("#url").placeholder='未识别为视频链接，可仍点「导入」尝试，或改填本地文件路径';
  }
}
$("#url").addEventListener("paste",()=>setTimeout(()=>previewLink(true),80));
$("#url").addEventListener("change",()=>previewLink(false));
$("#continueBtn").onclick=async()=>{
  const id=current; if(!id)return;
  if($("#continueBtn").dataset.action==="reprocess"||(data&&data.video&&data.video.status==="failed")){
    await openReprocessDialog(id);
    return;
  }
  const wasInterrupted=!!(data&&data.video&&data.video.status==='interrupted');
  try{
    await api(`/api/videos/${id}/continue`,{method:"POST"});
  }catch(e){
    // 400/409：状态已变或已在处理中——温和提示并刷新列表，恢复按钮与任务状态
    toast('继续处理失败：'+e.message,'warn');
    await loadList();
    return;
  }
  if(current!==id) return;   // 请求期间已切走：不得改动当前任务
  // 本机从头重新处理（旧结果已备份、主表清空）：游标必须清零并重连 SSE。
  // 先记下本轮对应的阶段并预置 processing，避免服务端快照/阶段回放把刚清空的轮次再当成新轮次。
  roundSeq++; roundPending=false; stopIdlePoll();   // 作废可能在途的跨标签页时间线恢复
  if(data&&data.video){
    data.video.status='processing';
    data.video.stage=wasInterrupted?'重试中':'已确认，继续处理';
  }
  lastIdx=-1; lastSeq=0; resumeWaitId=null;
  resetViewState();
  speakerFilter=null; lastActiveIdx=null; followEnabled=true; followSuppressedUntil=0; pendingSeek=null;
  summary=null; summaryPhase="none"; summaryError=""; stopSummaryWatch(); abortSummaryStream();
  ++summarySeq;   // 在途的旧总结响应不得回填新轮次
  stopEntityLinks(); resetTranslationCache(); summaryStageHistory=[];
  hideSummaryElapsed(); setSummaryButtonLabel();
  if(data){ data.segments=[]; data.ocr=[]; data.visual=[]; data.speakers=[]; data.llm_entities=[]; }
  $("#followCurrent").hidden=true;
  render();   // 清空旧段落/OCR/视觉/说话人/实体，避免新段与旧行交错
  $("#sumBody").innerHTML='<div class="empty">继续处理中…</div>';
  $("#sumModel").textContent='';
  closeStream(); streamOn=false;
  openStream(id,0,0); streamOn=true;
  $("#banner").classList.remove("show");
  $("#sumState").textContent='继续处理中…';
  loadList();
};
$("#taskSearch").addEventListener("input",()=>{
  clearTimeout(taskFilterTimer);
  taskFilterTimer=setTimeout(()=>{taskQuery=$("#taskSearch").value.trim().toLowerCase();loadList();},200);
});
$("#taskSearch").addEventListener("keydown",e=>{
  if(isImeEnter(e))return;
  if(e.key!=="Enter")return;
  e.preventDefault();
  clearTimeout(taskFilterTimer);
  taskQuery=$("#taskSearch").value.trim().toLowerCase();
  loadList();
});
$("#platformFilter").addEventListener("change",e=>{taskPlatform=e.target.value;loadList();});
$("#statusFilter").addEventListener("change",e=>{taskStatus=e.target.value;loadList();});
/* ================= 二代商业桌面版：合规 / 检索 / Q&A / 批量 / 运行环境 ================= */
/* ---- 通用格式 ---- */
function fmtBytes(bytes){
  const value=Number(bytes)||0;
  if(value<1024) return `${Math.round(value)} B`;
  const units=["KB","MB","GB","TB"];
  let size=value/1024, unit=0;
  while(size>=1024&&unit<units.length-1){ size/=1024; unit++; }
  return `${size>=100?size.toFixed(0):size.toFixed(1)} ${units[unit]}`;
}
function escRegExp(text){ return String(text).replace(/[.*+?^${}()|[\]\\]/g,"\\$&"); }

/* ---- 多格式一键导出：顶部按钮 + role=menu 菜单，不依赖 Popover API ---- */
const EXPORT_FORMAT_KEYS=["md","srt","vtt","txt"];
const EXPORT_MENU_DEFAULT="md";
/* hover-intent：指针离开按钮/菜单约 200ms 后才收起，移回任一侧即取消。 */
const EXPORT_MENU_HOVER_DELAY=200;
let exportMenuOpen=false;
let exportHoverTimer=null;
function cancelExportHoverClose(){
  if(exportHoverTimer){clearTimeout(exportHoverTimer);exportHoverTimer=null;}
}
function scheduleExportHoverClose(){
  cancelExportHoverClose();
  if(!exportMenuOpen)return;
  exportHoverTimer=setTimeout(()=>{
    exportHoverTimer=null;
    if(exportMenuOpen)closeExportMenu(false);
  },EXPORT_MENU_HOVER_DELAY);
}
function exportUrl(fmt){ return current?`/api/videos/${current}/export?fmt=${fmt}`:""; }
function exportMenuEl(){ return $("#exportMenu"); }
function exportMenuItems(){
  const menu=exportMenuEl(); if(!menu)return [];
  return [...menu.querySelectorAll('[role="menuitem"]')];
}
// 菜单项格式：优先 data-fmt，同时兼容 data-format / 导出链接里的 fmt 参数
function exportFormatOf(item){
  if(!item)return EXPORT_MENU_DEFAULT;
  const raw=String(item.dataset.fmt||item.dataset.format||
    item.getAttribute("data-export-format")||"");
  if(EXPORT_FORMAT_KEYS.includes(raw))return raw;
  const href=String(item.getAttribute("href")||"");
  const matched=href.match(/[?&]fmt=([^&]+)/);
  if(matched&&EXPORT_FORMAT_KEYS.includes(matched[1]))return matched[1];
  const text=String(item.textContent||"").toLowerCase();
  for(const key of EXPORT_FORMAT_KEYS){ if(text.includes(key))return key; }
  return EXPORT_MENU_DEFAULT;
}
function exportReady(){ return !!(current&&data&&data.video&&data.video.id===current); }
function setExportMenuOpen(open,opts={}){
  const menu=exportMenuEl(), btn=$("#exportBtn");
  if(!menu||!btn)return;
  cancelExportHoverClose();
  const next=!!open&&exportReady()&&!btn.disabled;
  exportMenuOpen=next;
  menu.hidden=!next;
  menu.classList.toggle("show",next);
  btn.setAttribute("aria-expanded",String(next));
  if(next){
    const items=exportMenuItems();
    if(items.length)items[opts.last?items.length-1:0].focus();
  }else if(opts.restoreFocus){
    btn.focus();
  }
}
function closeExportMenu(restoreFocus=false){ setExportMenuOpen(false,{restoreFocus}); }
// 未选任务时按钮禁用；菜单打开期间任务被删除也要同步收起
function syncExportControls(){
  const btn=$("#exportBtn");
  if(!btn)return;
  const enabled=exportReady();
  btn.disabled=!enabled;
  btn.setAttribute("aria-disabled",String(!enabled));
  if(!enabled)closeExportMenu(false);
  const menu=$("#exportMenu");
  if(menu){
    const hasVideo=!(taskContentKind()==="image"&&!mainVideoPath());
    const hasSubs=Boolean(data&&Array.isArray(data.segments)&&data.segments.length>0);
    menu.querySelectorAll('[role="menuitem"]').forEach(item=>{
      const act=item.dataset.act||"";
      const fmt=exportFormatOf(item);
      const disabled=(act==="video"&&!hasVideo)||((fmt==="srt"||fmt==="vtt")&&!hasSubs);
      item.disabled=disabled;
      item.setAttribute("aria-disabled",String(disabled));
    });
  }
}
function exportSelected(format){
  if(!current)return;
  const fmt=EXPORT_FORMAT_KEYS.includes(format)?format:EXPORT_MENU_DEFAULT;
  const url=exportUrl(fmt);
  if(!url)return;
  window.location.href=url;
}
function exportVideo(){
  if(!current)return;
  window.location.href=`/api/videos/${current}/export-video`;
}
function exportMenuKeydown(e){
  if(!exportMenuOpen)return;
  const items=exportMenuItems(); if(!items.length)return;
  const index=items.indexOf(document.activeElement);
  const move=target=>{ e.preventDefault(); items[target].focus(); };
  if(e.key==="ArrowDown"){ move(index<0?0:(index+1)%items.length); return; }
  if(e.key==="ArrowUp"){ move(index<0?items.length-1:(index-1+items.length)%items.length); return; }
  if(e.key==="Home"){ move(0); return; }
  if(e.key==="End"){ move(items.length-1); return; }
  if(e.key==="Escape"){ e.preventDefault(); e.stopPropagation(); closeExportMenu(true); return; }
  // Tab 不困住焦点：先收起菜单把焦点交还按钮，再交给浏览器继续前后移动
  if(e.key==="Tab")closeExportMenu(true);
}
function exportMenuClick(e){
  const item=e.target&&e.target.closest?e.target.closest('[role="menuitem"]'):null;
  if(!item)return;
  e.preventDefault();
  if(item.dataset.act==="video")exportVideo();
  else exportSelected(exportFormatOf(item));
  closeExportMenu(true);
}
/* ---- 通用流式读取：兼容 SSE 与 NDJSON ---- */
async function responseError(response){
  let raw="";
  try{ raw=await response.text(); }catch(e){}
  let msg=raw;
  try{
    const d=JSON.parse(raw).detail;
    if(typeof d==="string"&&d) msg=d;
    else if(Array.isArray(d)) msg=d.map(x=>x&&x.msg?x.msg:JSON.stringify(x)).join("；");
  }catch(e){}
  const er=new Error(String(msg||`请求失败（${response.status}）`).slice(0,200));
  er.status=response.status;
  return er;
}
// 只消费服务端真实事件：SSE 按空行分帧，NDJSON 按行；回调返回 false 可提前结束
async function readStreamResponse(response,onEvent){
  if(!response)return;
  if(!response.body||typeof response.body.getReader!=="function"){
    let payload=null;
    try{ payload=await response.json(); }catch(e){}
    if(payload&&onEvent(payload)===false)return;
    return;
  }
  const contentType=String((response.headers&&response.headers.get&&response.headers.get("content-type"))||"").toLowerCase();
  const isSse=contentType.includes("text/event-stream");
  const reader=response.body.getReader();
  const decoder=typeof TextDecoder!=="undefined"?new TextDecoder():null;
  let buffer="";
  const dispatch=(frame)=>{
    let eventName="";
    const dataLines=[];
    String(frame||"").split(/\r?\n/).forEach(line=>{
      if(line.startsWith("data:")) dataLines.push(line.slice(5).replace(/^\s/,""));
      else if(line.startsWith("event:")) eventName=line.slice(6).trim();
    });
    let raw=dataLines.join("\n").trim();
    if(!raw) raw=String(frame||"").trim();   // NDJSON 单行
    if(!raw||raw==="[DONE]")return true;
    let payload=null;
    try{ payload=JSON.parse(raw); }catch(e){ return true; }
    if(eventName&&!payload.type&&!payload.event)payload.type=eventName;
    return onEvent(payload)!==false;
  };
  const stop=()=>{ try{ reader.cancel(); }catch(e){} };
  while(true){
    const {value,done}=await reader.read();
    if(done)break;
    buffer+=decoder?decoder.decode(value,{stream:true}):String(value||"");
    if(isSse){
      const frames=buffer.split(/\r?\n\r?\n/);
      buffer=frames.pop();
      for(const frame of frames){ if(!dispatch(frame)){ stop(); return; } }
    }else{
      const lines=buffer.split(/\r?\n/);
      buffer=lines.pop();
      for(const line of lines){ if(line.trim()&&!dispatch(line)){ stop(); return; } }
    }
  }
  if(decoder)buffer+=decoder.decode();
  if(buffer.trim())dispatch(buffer);
}

const QA_PHASE_TEXT={preparing:"准备上下文…",connecting:"正在连接模型…",receiving:"正在接收回答…",
  done:"回答完成",cancelled:"已取消",failed:"追问失败"};
// 旧进程没有 /qa/stream 路由时 FastAPI 只返回通用 Not Found，用户需要可执行的提示
const QA_STREAM_UNAVAILABLE="当前主程序尚未加载流式追问接口，请重启或升级主程序后重试";
function qaStreamErrorDetail(status,message){
  const text=String(message||"").trim();
  if(Number(status)===404&&(!text||/^not\s*found$/i.test(text)))return QA_STREAM_UNAVAILABLE;
  return text;
}
function setQaStatus(phase,text,opts={}){
  const box=$("#qaStatus"), label=$("#qaStatusText"), time=$("#qaStatusTime");
  const active=["preparing","connecting","receiving"].includes(phase);
  qaStatusHistory.push({phase,text:text||QA_PHASE_TEXT[phase]||phase});
  if(qaStatusHistory.length>50)qaStatusHistory.shift();
  if(!box)return;
  box.hidden=false;
  box.dataset.state=phase;
  if(label)label.textContent=text||QA_PHASE_TEXT[phase]||phase;
  if(time){
    const ms=Number(opts.elapsedMs);
    if(Number.isFinite(ms)&&ms>=0){
      time.hidden=false;
      time.textContent=`耗时 ${fmtDurationSeconds(ms/1000)}`;
    }else{
      time.hidden=true;
      time.textContent="";
    }
  }
  const cancel=$("#qaCancel"), retry=$("#qaRetry"), clear=$("#qaClearStatus");
  if(cancel)cancel.hidden=!active;
  if(retry)retry.hidden=phase!=="failed";
  if(clear)clear.hidden=active;
}
function hideQaStatus(){
  const box=$("#qaStatus");
  if(box){ box.hidden=true; box.dataset.state="idle"; }
  ["#qaCancel","#qaRetry","#qaClearStatus"].forEach(selector=>{
    const button=$(selector); if(button)button.hidden=true;
  });
  const time=$("#qaStatusTime"); if(time){ time.hidden=true; time.textContent=""; }
}
function clearQaStatus(){
  if(qaPending)return;
  qaStream=null;
  qaStatusHistory=[];
  hideQaStatus();
}
function qaCiteButton(label,t){
  return `<button type="button" class="qa-cite" data-t="${Number(t)||0}" title="播放 ${esc(label)}">${esc(label)}</button>`;
}
function qaImageCiteButton(label,ref){
  const asset=resolveAsset(label)||resolveAsset(ref);
  const index=asset?asset.index:(Number(ref)||1);
  const shown=asset?asset.label:label;
  return `<button type="button" class="qa-image-cite" data-asset-index="${index}" title="选择 ${esc(shown)}">${esc(shown)}</button>`;
}
function qaAnswerHtml(text){
  const safe=esc(text||"");
  return safe
    .replace(/\[动图\s*(\d{1,3})\]/g,(m,n)=>qaImageCiteButton(`动图${n}`,n))
    .replace(/\[图\s*(\d{1,3})\]/g,(m,n)=>qaImageCiteButton(`图${n}`,n))
    .replace(/\[(\d{1,2}):(\d{2}):(\d{2})\]/g,(m,h,mi,se)=>
      qaCiteButton(m,+h*3600+ +mi*60+ +se))
    .replace(/\[(\d{1,2}):(\d{2})\]/g,(m,mi,se)=>qaCiteButton(m,+mi*60+ +se))
    .replace(/\n/g,"<br>");
}
function qaMessageHtml(message,streaming,index){
  const role=message&&message.role==="assistant"?"assistant":"user";
  const name=role==="assistant"?"AI":"我";
  const body=role==="assistant"?qaAnswerHtml(message&&message.content):esc(message&&message.content||"");
  const cursor=streaming?'<span class="qa-cursor" aria-hidden="true"></span>':"";
  const copyBtn=(role==="assistant"&&!streaming&&index!==undefined)
    ?`<button type="button" class="qa-copy-btn" data-qa-copy="${index}" title="复制回答">复制</button>`:"";
  return `<div class="qa-msg ${role}${streaming?" streaming":""}"><div style="display:flex;align-items:center;gap:6px"><span class="qa-role">${name}</span>${copyBtn}</div>${body}${cursor}</div>`;
}
function renderQa(){
  const box=$("#qaBody"); if(!box)return;
  if(!current){ box.innerHTML='<div class="empty">选中任务后可追问</div>'; return; }
  const live=!!(qaStream&&qaStream.active);
  if(!qaMessages.length&&!live){ box.innerHTML='<div class="empty">尚无追问记录，向当前视频提一个问题即可</div>'; return; }
  let html=qaMessages.map((message,idx)=>qaMessageHtml(message,false,idx)).join("");
  if(live){
    html+=qaMessageHtml({role:"user",content:qaStream.question});
    html+=qaMessageHtml({role:"assistant",content:qaStream.answer||""},true);
  }
  box.innerHTML=html;
}
async function loadQa(){
  const id=current; if(!id||qaPending)return;
  const seq=++qaSeq;
  try{
    const d=await api(`/api/videos/${id}/qa`);
    if(seq!==qaSeq||current!==id||qaPending)return;
    qaMessages=Array.isArray(d&&d.messages)?d.messages:[];
    renderQa();
  }catch(e){
    if(seq!==qaSeq||current!==id||qaPending)return;
    qaMessages=[];
    renderQa();
  }
}
async function submitQa(){
  const id=current; if(!id||qaPending)return;
  const input=$("#qaInput");
  const question=input?(input.value||"").trim():"";
  if(!question){ toast("请输入要追问的问题","warn"); return; }
  const seq=++qaSeq;
  qaPending=true; qaCancelRequested=false; qaLastQuestion=question;
  const send=$("#qaSend"); if(send)send.disabled=true;
  qaStream={id,question,answer:"",active:true,startedAt:Date.now()};
  setQaStatus("preparing","准备上下文…");
  renderQa();
  const controller=typeof AbortController!=="undefined"?new AbortController():null;
  qaAbort=controller;
  let doneSeen=false, streamError="", answer="", citations=[], usage={}, model="", provider="";
  let serverElapsedMs=null;
  try{
    const response=await fetch(`/api/videos/${id}/qa/stream`,{
      method:"POST",
      headers:withAppToken({"Content-Type":"application/json","Accept":"text/event-stream, application/x-ndjson"}),
      body:JSON.stringify({question}),
      signal:controller?controller.signal:undefined
    });
    if(seq!==qaSeq||current!==id)return;
    if(!response.ok){
      const error=await responseError(response);
      const detail=qaStreamErrorDetail(response.status,error.message);
      if(detail!==error.message)error.message=detail;
      throw error;
    }
    setQaStatus("connecting","已连接，等待模型回答…");
    await readStreamResponse(response,evt=>{
      if(seq!==qaSeq||current!==id||!qaPending)return false;
      const type=String(evt.type||evt.event||"").toLowerCase();
      const handleDone=final=>{
        doneSeen=true;
        if(final.answer!==undefined)answer=String(final.answer||"");
        else if(final.content!==undefined)answer=String(final.content||"");
        if(Array.isArray(final.citations))citations=final.citations;
        if(final.usage&&typeof final.usage==="object")usage=final.usage;
        model=String(final.model||final.model_name||"");
        provider=String(final.provider||"");
        const ms=Number(final.elapsed_ms!==undefined?final.elapsed_ms:final.duration_ms);
        const seconds=Number(final.elapsed_s!==undefined?final.elapsed_s:final.elapsed);
        if(Number.isFinite(ms)&&ms>=0)serverElapsedMs=ms;
        else if(Number.isFinite(seconds)&&seconds>=0)serverElapsedMs=seconds*1000;
        return false;
      };
      const handleError=final=>{
        streamError=String(final.message||final.error||"追问失败");
        return false;
      };
      const handleDelta=part=>{
        const piece=part.delta!==undefined?part.delta:(part.text!==undefined?part.text:part.content);
        if(piece!==undefined&&piece!==null){
          answer+=String(piece);
          if(qaStream)qaStream.answer=answer;
          setQaStatus("receiving","正在接收回答…");
          renderQa();
        }
        return true;
      };
      if(!type&&evt.status){
        const state=String(evt.status).toLowerCase();
        if(state==="done"||state==="completed")return handleDone(evt);
        if(state==="error"||state==="failed")return handleError(evt);
        if(state==="delta"||state==="receiving")return handleDelta(evt);
      }
      if(type==="status"){
        const rawPhase=String(evt.phase||evt.status||"").toLowerCase();
        const stage=String(evt.stage||"").trim();
        const phase=/连接|connect/i.test(rawPhase||stage)?"connecting":
          /接收|stream|回答|receiving/i.test(rawPhase||stage)?"receiving":"preparing";
        let text=String(evt.message||evt.label||"").trim();
        if(!text){
          if(rawPhase==="context")text="准备上下文…";
          else if(rawPhase==="connecting")text=evt.model?`正在连接 ${evt.model}…`:"正在连接模型…";
          else if(rawPhase==="receiving"){
            const chars=Number(evt.chars);
            text=Number.isFinite(chars)&&chars>0?`正在接收回答…（${chars} 字）`:"正在接收回答…";
          }else if(rawPhase==="fallback")text="服务端不支持流式，切换为普通生成…";
        }
        setQaStatus(phase,text||stage||QA_PHASE_TEXT[phase]);
        return true;
      }
      if(type==="delta")return handleDelta(evt);
      if(type==="done")return handleDone(evt);
      if(type==="error")return handleError(evt);
      return true;
    });
    if(seq!==qaSeq||current!==id)return;
    if(streamError)throw new Error(streamError);
    answer=answer.trim();
    if(!answer)throw new Error(doneSeen?"模型未返回回答":"连接已结束，未收到回答");
    const elapsed=serverElapsedMs!==null?serverElapsedMs:
      Date.now()-(qaStream?qaStream.startedAt:Date.now());
    qaMessages.push({role:"user",content:question});
    qaMessages.push({role:"assistant",content:answer,citations,usage,model,provider});
    qaStream=null; qaPending=false;
    if(input&&input.value.trim()===question)input.value="";
    renderQa();
    setQaStatus("done","回答完成",{elapsedMs:elapsed});
  }catch(e){
    if(qaCancelRequested){ qaCancelRequested=false; return; }
    if(seq!==qaSeq||current!==id)return;
    qaStream=null; qaPending=false;
    if(input&&!input.value.trim())input.value=question;
    renderQa();
    setQaStatus("failed","追问失败："+(e.message||"未知错误"));
    toast("追问失败："+e.message,"warn");
  }finally{
    if(seq===qaSeq){
      qaPending=false;
      qaAbort=null;
      if(send)send.disabled=false;
    }
  }
}
function cancelQa(){
  if(!qaPending)return;
  qaCancelRequested=true;
  if(qaAbort){ try{ qaAbort.abort(); }catch(e){} }
  qaAbort=null;
  qaStream=null;
  qaPending=false;
  const send=$("#qaSend"); if(send)send.disabled=false;
  const input=$("#qaInput");
  if(input&&!input.value.trim()&&qaLastQuestion)input.value=qaLastQuestion;
  renderQa();
  setQaStatus("cancelled","已取消本次追问");
}
function resetQaRuntime(clearMessages){
  if(qaAbort){ try{ qaAbort.abort(); }catch(e){} }
  qaAbort=null;
  qaPending=false;
  qaStream=null;
  qaCancelRequested=false;
  qaLastQuestion="";
  qaSeq++;
  qaStatusHistory=[];
  hideQaStatus();
  // 切任务/删除任务时旧请求已作废：发送按钮必须恢复，不能永久禁用。
  const send=$("#qaSend"); if(send)send.disabled=false;
  if(clearMessages)qaMessages=[];
}
async function clearQa(){
  const id=current; if(!id)return;
  if(qaPending)cancelQa();
  const btn=$("#qaClear"); if(btn)btn.disabled=true;
  try{
    await api(`/api/videos/${id}/qa`,{method:"DELETE"});
    qaSeq++; qaMessages=[]; qaStatusHistory=[]; hideQaStatus(); renderQa();
    toast("已清空追问记录","ok");
  }catch(e){ toast("清空失败："+e.message,"warn"); }
  finally{ if(btn)btn.disabled=false; }
}
function setSumView(view){
  sumView=view==="qa"?"qa":"summary";
  const onSummary=sumView==="summary";
  const sumBody=$("#sumBody"), qaBody=$("#qaBody"), form=$("#qaForm");
  if(sumBody)sumBody.hidden=!onSummary;
  if(qaBody)qaBody.hidden=onSummary;
  if(form)form.hidden=onSummary;
  const copySum=$("#copySummaryBtn"), clearQaBtn=$("#qaClear");
  if(copySum)copySum.hidden=!onSummary;
  if(clearQaBtn)clearQaBtn.hidden=onSummary;
  const status=$("#qaStatus");
  if(status){
    if(onSummary)status.hidden=true;
    else if(qaStream||qaStatusHistory.length)status.hidden=false;
  }
  const sumBtn=$("#sumViewSummary"), qaBtn=$("#sumViewQa");
  if(sumBtn){ sumBtn.classList.toggle("on",onSummary); sumBtn.setAttribute("aria-selected",String(onSummary)); }
  if(qaBtn){ qaBtn.classList.toggle("on",!onSummary); qaBtn.setAttribute("aria-selected",String(!onSummary)); }
  if(!onSummary&&current) loadQa();
}

/* ---- 跨视频全局检索 ---- */
const GS_SRC_LABELS={asr:"字幕",ocr:"画面文字",visual:"画面语义",ent:"实体",all:"全部"};
let globalSearchSeq=0;
function openGlobalSearch(prefill){
  const dialog=$("#globalSearchDialog"); if(!dialog)return;
  const input=$("#globalSearchInput");
  if(prefill!==undefined&&prefill!==null&&input&&!input.value)input.value=String(prefill);
  if(!dialog.open&&typeof dialog.showModal==="function")dialog.showModal();
  if(input){ input.focus(); input.select(); }
}
function jumpToGlobalResult(item){
  if(!item)return;
  const dialog=$("#globalSearchDialog");
  if(dialog&&dialog.open)dialog.close();
  const hasStart=item.start!==null&&item.start!==undefined&&item.start!==""&&Number.isFinite(Number(item.start));
  const start=hasStart?Number(item.start):0;
  const assetRef=assetRefOf(item);
  if(item.video_id&&item.video_id!==current){
    select(item.video_id).then(()=>{
      if(current!==item.video_id)return;
      if(assetRef!==null){ selectAsset(assetRef); return; }
      if(!hasStart){ toast("未找到该结果对应的素材定位","warn"); return; }
      pendingSeek={vid:item.video_id,t:start};
      consumePendingSeek(item.video_id);
    }).catch(e=>toast("打开任务失败："+e.message,"warn"));
    return;
  }
  if(assetRef!==null){ selectAsset(assetRef); return; }
  if(!hasStart){ toast("未找到该结果对应的素材定位","warn"); return; }
  seek(start);
}
async function runGlobalSearch(){
  const q=($("#globalSearchInput").value||"").trim();
  const scope=($("#globalSearchScope").value||"all");
  const box=$("#globalSearchResults");
  if(!q){ box.innerHTML='<div class="empty">输入关键词后回车，可跨任务检索。</div>'; return; }
  const seq=++globalSearchSeq;
  box.innerHTML='<div class="empty">搜索中…</div>';
  try{
    const d=await api(`/api/search?q=${encodeURIComponent(q)}&src=${encodeURIComponent(scope)}`);
    if(seq!==globalSearchSeq)return;
    const items=Array.isArray(d&&d.items)?d.items:[];
    if(!items.length){ box.innerHTML=`<div class="empty">未找到“${esc(q)}”</div>`; return; }
    const pattern=new RegExp(escRegExp(esc(q)),"gi");
    const capped=items.length>50?`<div class="hintline" style="padding:4px 8px">显示前 50 / 共 ${items.length} 条结果，可输入更具体关键词缩小范围</div>`:"";
    box.innerHTML=capped+items.slice(0,50).map((item,index)=>{
      const text=esc(item.text||"").replace(pattern,m=>`<mark>${m}</mark>`);
      const ref=assetRefOf(item);
      const numeric=Number(ref);
      const labelMatch=String(item.source_label||"").trim().match(/^(图|动图)\s*(\d{1,3})$/);
      const imageIndex=ref!==null&&Number.isFinite(numeric)&&numeric>0
        ?Math.round(numeric):(labelMatch?Number(labelMatch[2]):null);
      let imageLabel=labelMatch?labelMatch[0]:(imageIndex!==null?`图${imageIndex}`:null);
      if(item.video_id&&item.video_id===current){
        const asset=resolveAsset(ref);
        if(asset)imageLabel=asset.label;
      }
      const hasStart=item.start!==null&&item.start!==undefined&&item.start!==""&&Number.isFinite(Number(item.start));
      const position=imageLabel!==null?imageLabel:(hasStart?fmt(item.start):"—");
      return `<button type="button" class="gs-item" data-i="${index}">
        <span class="gs-meta"><span class="gs-src">${esc(GS_SRC_LABELS[item.src]||"结果")}</span><span>${esc(position)}</span><span>${esc(item.video_title||"")}</span><span>${esc(platformLabel(item.platform))}</span></span>
        <span class="gs-text">${text}</span></button>`;
    }).join("");
    box.querySelectorAll(".gs-item").forEach(button=>{
      button.onclick=()=>jumpToGlobalResult(items[Number(button.dataset.i)]);
    });
  }catch(e){
    if(seq===globalSearchSeq)box.innerHTML=`<div class="empty">搜索失败：${esc(e.message)}</div>`;
  }
}

/* ---- 批量导入 / 分 P 合集 ---- */
let playlistItems=[];

/* ---- 自愿赞助：仅记录本机标记，不控制任何功能；插件配对对所有用户开放 ---- */
const DEFAULT_SPONSOR_TIER="19.9";
let sponsorAcknowledged=store.get("sponsorAcknowledged")==="1";
// ¥19.9 日常维护是推荐/默认档；确认后只在本机记下档位与标记，所有功能始终可用。
let sponsorTier=sponsorAcknowledged
  ?(store.get("sponsorTier")||DEFAULT_SPONSOR_TIER)
  :DEFAULT_SPONSOR_TIER;
function renderSponsorContact(){
  const box=$("#sponsorContact"), recorded=$("#sponsorContactText");
  const thanks=$("#sponsorContactThanks"), links=$("#sponsorContactLinks");
  if(!box)return;
  const top=sponsorAcknowledged&&Number(sponsorTier)>=49.9;
  box.hidden=!sponsorAcknowledged;
  if(recorded)recorded.hidden=top;
  if(thanks)thanks.hidden=!top;
  if(links)links.hidden=!top;
}
function renderSponsorFlow(){
  const qr=$("#sponsorQr"),actions=$("#sponsorActions"),amount=$("#sponsorAmount");
  const confirmBtn=$("#sponsorConfirm"),reset=$("#sponsorReset");
  document.querySelectorAll(".sponsor-tiers .tier").forEach(el=>{
    const on=String(el.dataset.amount)===String(sponsorTier);
    el.classList.toggle("on",on);
    el.setAttribute("aria-checked",String(on));
    el.disabled=sponsorAcknowledged;
  });
  const chosen=!sponsorAcknowledged;
  if(qr)qr.hidden=!chosen;
  if(amount){ amount.hidden=!chosen; amount.innerHTML="建议自愿赞助 <b>¥"+esc(String(sponsorTier))+"</b>（金额随意）"; }
  if(confirmBtn){ confirmBtn.hidden=!chosen; confirmBtn.disabled=false; }
  if(reset)reset.hidden=!sponsorAcknowledged;
  if(actions)actions.hidden=false;
  renderSponsorContact();
}
function applySponsorState(){
  const hint=$("#sponsorHint");
  if(!sponsorAcknowledged)sponsorTier=DEFAULT_SPONSOR_TIER;
  else sponsorTier=store.get("sponsorTier")||sponsorTier||DEFAULT_SPONSOR_TIER;
  if(hint)hint.textContent="";
  renderSponsorFlow();
}

/* ---- 官方搜索 API ---- */
// 搜索服务商只保留 DeepSeek Search API；旧服务商不在界面出现，也不再读取其选项。
const SEARCH_PROVIDER_OPTIONS=[{key:"deepseek",label:"DeepSeek"}];
function renderSearchProviderOptions(){
  const sel=$("#setSearchProvider"); if(!sel)return;
  sel.innerHTML=SEARCH_PROVIDER_OPTIONS.map(row=>
    `<option value="${esc(row.key)}">${esc(row.label)}</option>`).join("");
  sel.value="deepseek";
}
async function loadSearchProviders(){
  searchProvidersLoaded=true;
  renderSearchProviderOptions();
}
function updateSearchBox(){
  const box=$("#searchBox"); if(!box)return;
  box.hidden=!$("#setWeb").checked;
}
function searchDraft(){
  const values={search_provider:"deepseek"};
  const key=$("#setSearchKey").value.trim(); if(key)values.search_api_key=key;
  return values;
}

/* ---- 运行环境体检 / 存储清理 / 说话人模型 ---- */
let envLoaded=false, storageLoaded=false, diaLoaded=false, diaTimer=null;
let searchProvidersLoaded=false;
function envChipHtml(key,value,cls,titleText,extraCls){
  const tip=titleText?` title="${esc(titleText)}"`:"";
  const extra=extraCls?` ${extraCls}`:"";
  return `<div class="env-chip env-row ${cls||""}${extra}"${tip}><span class="env-chip-head"><i class="env-dot" aria-hidden="true"></i><span class="env-chip-k k">${esc(key)}</span></span><span class="env-chip-v v ${cls||""}">${value}</span></div>`;
}
function renderEnvironment(env){
  const box=$("#envStatus"); if(!box)return;
  if(!env||!Object.keys(env).length){
    box.innerHTML='<span class="env-err">环境检测结果不可用</span>';
    return;
  }
  let okCount=0, totalCount=0;
  const track=(cls)=>{ totalCount++; if(cls==="env-ok")okCount++; };

  const gpu=env.gpu||{};
  const gpuRequested=String(gpu.requested_device||"auto");
  const gpuEffective=String(gpu.effective_device||(gpu.cuda_available?"cuda":"cpu"));
  const gpuCompute=String(gpu.effective_compute||gpu.recommended_compute||(gpuEffective==="cuda"?"float16":"int8"));
  const gpuReason=String(gpu.fallback_reason||"");
  const gpuName=esc(gpu.device_name||"NVIDIA GPU");
  const gpuCount=Number(gpu.device_count)||1;
  let gpuValue, gpuCls, gpuTip="";
  if(!gpu.requested_device){
    gpuValue=gpu.cuda_available?`${gpuName}${gpuCount>1?`×${gpuCount}`:""}`:`使用 CPU/${esc(gpu.recommended_compute||"int8")}`;
    gpuCls=gpu.cuda_available?"env-ok":"env-warn";
    gpuTip=gpuReason;
  }else if(gpu.usable===false){
    gpuValue="已强制 GPU（不可用）";
    gpuCls="env-err";
    gpuTip=`已强制 GPU，转写将报错${gpuReason?`：${gpuReason}`:""}`;
  }else if(gpuEffective==="cuda"){
    gpuValue=`${gpuName} · 使用 GPU/${esc(gpuCompute)}`;
    gpuCls="env-ok";
  }else if(gpuRequested==="cpu"){
    gpuValue=`使用 CPU/${esc(gpuCompute)}`;
    gpuCls="env-ok";
    gpuTip=`已选择 CPU，使用 CPU/${esc(gpuCompute)}`;
  }else{
    gpuValue=`使用 CPU/${esc(gpuCompute)}`;
    gpuCls=gpu.status==="error"?"env-err":"env-warn";
    gpuTip=`不可用${gpuReason?`（${gpuReason}）`:""} · 使用 CPU/${esc(gpuCompute)}`;
  }
  track(gpuCls);

  const ocrEff=String(gpu.ocr_effective_device||(gpu.ocr_gpu_available&&gpuRequested!=="cpu"?"cuda":"cpu"));
  const ocrSide=Number(gpu.ocr_det_limit_side_len)||(ocrEff==="cuda"?1280:960);
  const ocrCls=ocrEff==="cuda"?"env-ok":"env-warn";
  const ocrVal=ocrEff==="cuda"?`GPU ${ocrSide}px`:`CPU ${ocrSide}px`;
  track(ocrCls);

  const ocrSub=$("#ocrRuntimeSub");
  if(ocrSub){
    ocrSub.dataset.device=ocrEff==="cuda"?`GPU ${ocrSide}px`:`CPU ${ocrSide}px`;
    ocrSub.textContent=`本地 ONNX · 当前 ${ocrSub.dataset.device}`;
  }
  updateSettingsSectionBadges();

  const hwChips=[
    envChipHtml("GPU / CUDA", gpuValue, gpuCls, gpuTip),
    envChipHtml("画面文字 OCR", ocrVal, ocrCls, ocrEff==="cuda"?"GPU 高清推理":"CPU 模式")
  ];

  const FFMPEG_NOTE=" · 音视频处理组件";
  const ffmpeg=env.ffmpeg||{};
  const ffCls=ffmpeg.ok?"env-ok":"env-warn";
  track(ffCls);
  const depChips=[
    envChipHtml("ffmpeg", ffmpeg.ok?`${esc(ffmpeg.version||"可用")}${FFMPEG_NOTE}`:"未找到", ffCls, "音视频处理组件", "span-full")
  ];
  [["ffprobe","ffprobe"],["curl","curl"],["yt_dlp","yt-dlp"],["edge","Edge"]].forEach(([key,name])=>{
    const item=env[key]||{};
    const cls=item.ok?"env-ok":"env-warn";
    track(cls);
    depChips.push(envChipHtml(name, item.ok?"可用":"未找到", cls));
  });

  const whisper=Array.isArray(env.whisper_models)?env.whisper_models:[];
  const whisperReady=whisper.length>0&&whisper.every(m=>m.complete);
  const wCls=whisperReady?"env-ok":"env-warn";
  track(wCls);
  const whisperVal=whisper.length
    ? whisper.map(m=>`${esc(m.name||"")}${m.complete?"":"（不完整）"}`).join(" · ")
    : "未下载";
  const diarization=Array.isArray(env.diarization_models)?env.diarization_models:[];
  const diaState=m=>{
    if(!m.exists)return "（缺失）";
    if(m.sha256_ok===false)return "（校验失败）";
    if(m.sha256_ok===true)return "（校验通过）";
    return "";
  };
  const diaCorrupt=diarization.some(m=>m.exists&&m.sha256_ok===false);
  const dCls=env.diarization_ready?"env-ok":(diaCorrupt?"env-err":"env-warn");
  track(dCls);
  const diaVal=env.diarization_ready?"已就绪":(diarization.length
    ? diarization.map(m=>`${esc(m.name||m.filename||"")}${diaState(m)}`).join(" · ")
    : "未下载");
  const modelChips=[
    envChipHtml("本地 Whisper", whisperVal, wCls, whisperVal),
    envChipHtml("说话人模型", diaVal, dCls, diaVal)
  ];

  const summaryPill=$("#envSummaryPill");
  if(summaryPill){
    summaryPill.textContent=`${okCount}/${totalCount} 就绪`;
    summaryPill.classList.toggle("warn",okCount<totalCount);
  }

  const paths=env.paths||{};
  const pathHtml=paths.models?`<div class="env-path-line">模型目录：${esc(paths.models)}</div>`:"";
  box.innerHTML=
    `<div class="env-grid">${hwChips.join("")}</div>`+
    `<div class="env-group-label">核心依赖组件</div><div class="env-grid deps">${depChips.join("")}</div>`+
    `<div class="env-group-label">本地模型</div><div class="env-grid">${modelChips.join("")}</div>`+
    pathHtml;
  envLoaded=true;
}
function renderStorage(storage){
  const box=$("#storageStats"); if(!box)return;
  if(!storage||typeof storage!=="object"){
    box.innerHTML='<span class="env-warn">磁盘统计不可用</span>';
    return;
  }
  const total=Math.max(1,Number(storage.total_bytes)||0);
  const models=Number(storage.models_bytes)||0;
  const videos=Number(storage.videos_bytes)||0;
  const media=(Number(storage.audio_bytes)||0)+(Number(storage.frames_bytes)||0);
  const other=(Number(storage.cover_bytes)||0)+(Number(storage.db_bytes)||0);
  const pct=v=>v>0?Math.max(2,Math.round((v/total)*100)):0;
  const barHtml=`<div class="storage-bar" aria-hidden="true">`+
    `<span class="storage-seg models" style="width:${pct(models)}%"></span>`+
    `<span class="storage-seg videos" style="width:${pct(videos)}%"></span>`+
    `<span class="storage-seg media" style="width:${pct(media)}%"></span>`+
    `<span class="storage-seg other" style="width:${pct(other)}%"></span>`+
    `</div>`;
  const chip=(k,v,cls)=>`<span class="storage-chip${cls?` ${cls}`:""}">${k} <b>${esc(v)}</b></span>`;
  const chips=[
    chip("合计",fmtBytes(storage.total_bytes)),
    chip("模型",fmtBytes(storage.models_bytes)),
    chip("原视频",fmtBytes(storage.videos_bytes)),
    chip("音频",fmtBytes(storage.audio_bytes)),
    chip("抽帧",fmtBytes(storage.frames_bytes)),
    chip("封面",fmtBytes(storage.cover_bytes)),
    chip("数据库",fmtBytes(storage.db_bytes))
  ];
  if(Number(storage.reclaimable_bytes)>0){
    chips.push(chip("可清理",`${fmtBytes(storage.reclaimable_bytes)}（${Number(storage.completed_tasks)||0} 个已完成任务）`,"reclaim"));
  }
  box.innerHTML=barHtml+`<div class="storage-chips">${chips.join("")}</div>`;
  storageLoaded=true;
}
async function loadEnvironment(){
  envLoaded=false;
  try{ renderEnvironment(await api("/api/system/environment")); }
  catch(e){ const box=$("#envStatus"); if(box)box.innerHTML='<span class="env-err">环境检测失败</span>'; }
}
async function loadStorage(){
  storageLoaded=false;
  try{ renderStorage(await api("/api/system/storage")); }
  catch(e){ const box=$("#storageStats"); if(box)box.innerHTML='<span class="env-warn">磁盘统计失败</span>'; }
}
async function cleanupStorage(){
  const btn=$("#storageCleanup"); if(btn)btn.disabled=true;
  try{
    const d=await api("/api/system/storage/cleanup",{method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({remove_video:true,remove_frames:true,remove_audio:true})});
    const freed=Number(d&&d.freed_bytes)||0;
    toast(`已清理 ${Number(d&&d.cleaned_tasks)||0} 个任务，释放 ${fmtBytes(freed)}`,"ok");
    if(Array.isArray(d&&d.errors)&&d.errors.length)
      toast(`清理完成，${d.errors.length} 个文件失败，可稍后重试`,"warn");
    loadStorage();
  }catch(e){ toast("清理失败："+e.message,"warn"); }
  finally{ if(btn)btn.disabled=false; }
}
async function reopenSetupWizard(){
  const btn=$("#setupWizardReopen"); if(btn)btn.disabled=true;
  try{
    let hasShell=true;
    try{
      const info=await api("/api/system/info");
      if(info&&info.desktop_shell===false) hasShell=false;
    }catch(e){}
    if(!hasShell){
      if(setupWizardState&&setupWizardState.completed===false){
        openSetupConfirm();
        return;
      }
      toast("当前为浏览器模式（无桌面壳窗口），所有配置可直接在当前设置页调整","ok");
      return;
    }
    await api("/api/system/setup-wizard/reopen",{method:"POST"});
    toast("已请求打开设置向导，请留意桌面窗口","ok");
  }catch(e){ toast("请求打开设置向导失败："+e.message,"warn"); }
  finally{ if(btn)btn.disabled=false; }
}
// web 首次确认：未完成隐私/版权声明时阻塞创建任务；确认状态与设置页共用同一接口。
let setupWizardState=null;
function renderSetupWizardStatus(){
  const el=$("#setupWizardStatus"); if(!el)return;
  if(setupWizardState&&setupWizardState.completed){
    el.textContent="已完成隐私与版权确认。";
  }else if(setupWizardState&&setupWizardState.completed===false){
    el.textContent="尚未完成隐私与版权确认：导入任务前请先在确认框中同意两项声明。";
  }else{
    el.textContent="确认状态暂不可用，可稍后重试或重新打开向导。";
  }
}
function syncSetupConfirmButton(){
  const btn=$("#setupConfirmSubmit");
  const privacy=$("#setupConfirmPrivacy"), copyright=$("#setupConfirmCopyright");
  if(btn)btn.disabled=!(privacy&&privacy.checked&&copyright&&copyright.checked);
}
function openSetupConfirm(){
  const dialog=$("#setupConfirmDialog"); if(!dialog||dialog.open)return;
  const error=$("#setupConfirmError"); if(error)error.textContent="";
  syncSetupConfirmButton();
  try{ dialog.showModal(); }catch(e){ dialog.setAttribute("open",""); }
}
async function loadSetupWizardState(){
  try{ setupWizardState=await api("/api/system/setup-wizard"); }
  catch(e){ setupWizardState=null; }
  renderSetupWizardStatus();
  if(setupWizardState&&setupWizardState.completed===false)openSetupConfirm();
  return setupWizardState;
}
async function confirmSetupWizard(){
  const btn=$("#setupConfirmSubmit");
  const privacy=$("#setupConfirmPrivacy"), copyright=$("#setupConfirmCopyright");
  const error=$("#setupConfirmError");
  if(!privacy||!copyright||!privacy.checked||!copyright.checked){
    if(error)error.textContent="请同时勾选两项声明。";
    syncSetupConfirmButton();
    return;
  }
  if(error)error.textContent="";
  if(btn){ btn.disabled=true; btn.textContent="正在确认…"; }
  try{
    setupWizardState=await api("/api/system/setup-wizard",{method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({privacy_accepted:true,copyright_accepted:true})});
    renderSetupWizardStatus();
    const dialog=$("#setupConfirmDialog"); if(dialog&&dialog.open)dialog.close();
    toast("已确认隐私与版权声明","ok");
  }catch(e){
    if(error)error.textContent="确认失败："+e.message;
  }finally{
    if(btn)btn.textContent="确认并继续";
    syncSetupConfirmButton();
  }
}
function renderDiarizationModels(payload){
  const box=$("#diaBox"), hint=$("#diaHint");
  if(!box)return;
  const models=Array.isArray(payload&&payload.models)?payload.models:[];
  const ready=!!(payload&&payload.ready);
  const corrupted=!!(payload&&payload.corrupted)||models.some(m=>m&&m.corrupted);
  box.hidden=ready;
  if(hint){
    if(ready) hint.textContent="说话人分离模型已就绪。";
    else if(corrupted) hint.textContent=`检测到模型文件校验失败（已损坏），请勾选许可后点击下方按钮重新下载修复：${models.filter(m=>m&&m.corrupted).map(m=>m.filename).join("、")}`;
    else hint.textContent=models.length
      ?`说话人分离模型尚未下载：${models.map(m=>`${m.filename}（${m.license||"许可待确认"}${m.installed?"，已安装":""}）`).join("、")}`
      :"说话人分离模型尚未下载。";
  }
}
let whisperDlTimer=null;
function renderLocalWhisperStatus(payload){
  const hint=$("#whisperHint"), dlBtn=$("#whisperDownload"), cancelBtn=$("#whisperCancel");
  const bar=$("#whisperProgressBar"), txt=$("#whisperProgressText");
  if(!hint)return;
  const ready=!!(payload&&payload.installed||payload&&payload.ready);
  const prog=(payload&&payload.progress)||{};
  const running=prog.status==="running";
  if(dlBtn){ dlBtn.hidden=ready||running; dlBtn.disabled=running; }
  if(cancelBtn) cancelBtn.hidden=!running;
  if(bar){
    bar.hidden=!running;
    if(running){
      const pct=Math.max(0,Math.min(100,Number(prog.percent)||0));
      if(Number(prog.total_bytes)>0)bar.setAttribute("value",String(pct));
      else bar.removeAttribute("value");
    }
  }
  if(running){
    const pct=Math.max(0,Math.min(100,Number(prog.percent)||0));
    hint.textContent="正在预下载本地 Whisper large-v3-turbo 模型…";
    if(txt)txt.textContent=`下载中 ${pct.toFixed(1)}%${prog.total_bytes?` · ${fmtBytes(prog.downloaded_bytes)} / ${fmtBytes(prog.total_bytes)}`:""}`;
    if(!whisperDlTimer) whisperDlTimer=setInterval(loadLocalWhisperStatus,1500);
  }else{
    if(whisperDlTimer){ clearInterval(whisperDlTimer); whisperDlTimer=null; }
    hint.textContent=ready?"本地 Whisper large-v3-turbo 模型已就绪（离线可用）。"
      :"尚未预下载本地 Whisper 模型（首次本地转写时会自动下载，也可提前点击预下载）。";
    if(txt)txt.textContent=prog.status==="failed"&&prog.error?`上次下载失败：${prog.error}`:prog.cancelled?"已取消下载":"";
  }
}
async function loadLocalWhisperStatus(){
  if(!$("#whisperBox"))return;
  try{ renderLocalWhisperStatus(await api("/api/models/local")); }
  catch(e){}
}
async function downloadLocalWhisperModel(){
  const btn=$("#whisperDownload"); if(btn)btn.disabled=true;
  try{
    await api("/api/models/local/download",{method:"POST"});
    toast("已开始预下载本地 Whisper 模型","ok");
    loadLocalWhisperStatus();
  }catch(e){ toast("启动预下载失败："+e.message,"warn"); if(btn)btn.disabled=false; }
}
async function cancelLocalWhisperModel(){
  try{
    await api("/api/models/local/cancel",{method:"POST"});
    toast("已请求取消本地模型下载","ok");
    loadLocalWhisperStatus();
  }catch(e){ toast("取消失败："+e.message,"warn"); }
}
async function loadDiarizationStatus(){
  diaLoaded=false;
  try{ renderDiarizationModels(await api("/api/models/diarization")); diaLoaded=true; }
  catch(e){}
}
function renderDiarizationProgress(progress){
  const bar=$("#diaProgressBar"), text=$("#diaProgressText");
  const percent=Math.max(0,Math.min(100,Number(progress&&progress.percent)||0));
  if(bar){
    const total=Number(progress&&progress.total_bytes)||0;
    if(progress&&progress.status==="running"&&!total)bar.removeAttribute("value");
    else bar.setAttribute("value",String(percent));
  }
  if(text){
    const status=progress&&progress.status;
    const total=Number(progress&&progress.total_bytes)||0;
    const label=status==="failed"?"下载失败":status==="done"?"下载完成":`下载中 ${percent.toFixed(1)}%`;
    text.textContent=`${label}${total?` · ${fmtBytes(progress.downloaded_bytes)} / ${fmtBytes(total)}`:""}${progress&&progress.error?` · ${progress.error}`:""}`;
    if(bar)bar.setAttribute("aria-valuetext",text.textContent);
  }
}
function pollDiarizationProgress(){
  if(appShutdown)return;
  if(diaTimer){ clearInterval(diaTimer); diaTimer=null; }
  let tries=0;
  diaTimer=setInterval(async()=>{
    if(++tries>180){ clearInterval(diaTimer); diaTimer=null; return; }
    try{
      const progress=await api("/api/models/diarization/progress");
      renderDiarizationProgress(progress);
      if(progress&&(progress.status==="done"||progress.status==="failed")){
        clearInterval(diaTimer); diaTimer=null;
        const btn=$("#diaDownload"); if(btn)btn.disabled=false;
        if(progress.status==="done"){ loadDiarizationStatus(); toast("说话人模型下载完成","ok"); }
      }
    }catch(e){}
  },1000);
}
async function downloadDiarizationModels(){
  const consent=$("#diaConsent");
  if(!consent||!consent.checked){ toast("请先阅读并勾选模型许可声明","warn"); return; }
  const btn=$("#diaDownload"); if(btn)btn.disabled=true;
  try{
    await api("/api/models/diarization/download",{method:"POST",
      headers:{"Content-Type":"application/json"},body:JSON.stringify({consent_accepted:true})});
    const text=$("#diaProgressText"); if(text)text.textContent="正在下载说话人模型…";
    pollDiarizationProgress();
  }catch(e){
    toast("下载失败："+e.message,"warn");
    if(btn)btn.disabled=false;
  }
}

/* ---- 应用自更新：检查更新 / 一键更新 / 下载进度 / 静默安装 ---- */
let appUpdateTimer=null, appUpdateInfo=null;
function renderAppUpdateProgress(prog){
  const bar=$("#appUpdateProgress"), text=$("#appUpdateProgressText");
  const total=Number(prog&&prog.total_bytes)||0;
  const downloaded=Number(prog&&prog.downloaded_bytes)||0;
  const percent=total?Math.max(0,Math.min(100,downloaded/total*100)):0;
  if(bar){
    if(prog&&prog.state==="downloading"&&!total)bar.removeAttribute("value");
    else bar.setAttribute("value",String(percent));
  }
  if(text){
    const labels={downloading:"下载中",ready:"下载完成，可安装",installing:"正在安装…",done:"安装完成",error:"失败"};
    const label=labels[prog&&prog.state]||"";
    text.textContent=label?`${label}${total?` · ${fmtBytes(downloaded)} / ${fmtBytes(total)}`:""}${prog&&prog.error?` · ${prog.error}`:""}`:"";
    if(bar)bar.setAttribute("aria-valuetext",text.textContent);
  }
}
function renderAppUpdate(status){
  appUpdateInfo=status||{};
  const cur=$("#appVersionCurrent"); if(cur)cur.textContent="v"+(status.current||"");
  const box=$("#appUpdateBox"), statusEl=$("#appUpdateStatus"), notes=$("#appUpdateNotes");
  const prog=status.progress||{};
  const busy=prog.state==="downloading"||prog.state==="installing";
  if(status.update_available){
    if(statusEl)statusEl.textContent=`发现新版本 v${status.latest}（当前 v${status.current}）。`;
    if(box)box.hidden=false;
    if(notes){ notes.hidden=!status.notes_url; notes.href=status.notes_url||"#"; }
  }else{
    if(box)box.hidden=true;
    if(statusEl)statusEl.textContent=status.error?`检查失败：${status.error}`
      :(status.latest?`已是最新版本 v${status.current}。`:"点击「检查更新」查询最新版本。");
  }
  renderAppUpdateProgress(prog);
  const btn=$("#appUpdateDownload");
  if(btn){
    btn.disabled=busy||!status.frozen;
    btn.textContent=prog.state==="ready"?"立即安装":prog.state==="installing"?"正在安装…":"一键更新";
    btn.title=status.frozen?"":"源码运行模式不支持安装包自更新，请 git pull 升级";
  }
}
async function loadAppUpdate(force){
  try{
    const status=await api(force?"/api/system/app-update/check":"/api/system/app-update",
      force?{method:"POST"}:undefined);
    renderAppUpdate(status);
    if(status.progress&&status.progress.state==="downloading")pollAppUpdateProgress();
  }catch(e){
    const el=$("#appUpdateStatus"); if(el)el.textContent="检查更新失败："+e.message;
  }
}
function pollAppUpdateProgress(){
  if(appUpdateTimer){clearInterval(appUpdateTimer);appUpdateTimer=null;}
  let tries=0;
  appUpdateTimer=setInterval(async()=>{
    if(appShutdown||++tries>600){clearInterval(appUpdateTimer);appUpdateTimer=null;return;}
    try{
      const status=await api("/api/system/app-update");
      renderAppUpdate(status);
      const st=status.progress&&status.progress.state;
      if(st==="ready"||st==="error"||st==="done"||st==="idle"){
        clearInterval(appUpdateTimer);appUpdateTimer=null;
      }
    }catch(e){}
  },1000);
}
async function installAppUpdate(){
  const ok=await accountConfirmOpen("立即更新",
    "将关闭应用并运行安装器静默升级，完成后自动重启。请确认已保存工作。","立即更新");
  if(!ok){const btn=$("#appUpdateDownload");if(btn)btn.disabled=false;return;}
  try{
    await api("/api/system/app-update/install",{method:"POST"});
    const text=$("#appUpdateProgressText");if(text)text.textContent="正在安装，应用即将关闭…";
  }catch(e){toast("安装失败："+e.message,"warn");}
}
async function downloadAppUpdate(){
  const btn=$("#appUpdateDownload");if(btn)btn.disabled=true;
  try{
    const prog=appUpdateInfo&&appUpdateInfo.progress;
    if(prog&&prog.state==="ready"){await installAppUpdate();return;}
    await api("/api/system/app-update/download",{method:"POST"});
    const text=$("#appUpdateProgressText");if(text)text.textContent="正在下载更新…";
    pollAppUpdateProgress();
  }catch(e){toast("更新失败："+e.message,"warn");if(btn)btn.disabled=false;}
}

/* ---- 热词表可视化编辑 ---- */
let termsLoaded=false;
function setTermsCount(count){
  const el=$("#termsCount"); if(el)el.textContent=`共 ${Number(count)||0} 条`;
}
async function loadTerms(){
  // 任意一次刷新失败都必须回到未加载状态：只有重新加载成功后才允许保存，
  // 否则会用旧编辑框或空列表覆盖服务器上的热词表。
  termsLoaded=false;
  try{
    const d=await api("/api/terms");
    const terms=Array.isArray(d&&d.terms)?d.terms:[];
    const area=$("#termsText"); if(area)area.value=terms.join("\n");
    setTermsCount(terms.length);
    termsLoaded=true;
  }catch(e){
    const count=$("#termsCount"); if(count)count.textContent="热词表加载失败";
  }
}
async function saveTerms(){
  // 加载失败时编辑框可能是空的/旧的：禁止保存，避免用空列表覆盖服务器上的热词表。
  if(!termsLoaded){
    toast("热词表尚未加载成功，已取消保存，避免覆盖现有词表","warn");
    return;
  }
  const area=$("#termsText");
  const terms=(area?area.value:"").split(/\r?\n/).map(line=>line.trim()).filter(Boolean);
  try{
    const d=await api("/api/terms",{method:"PUT",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({terms})});
    const count=Number(d&&d.count)||terms.length;
    setTermsCount(count);
    toast(`热词表已保存：${count} 条`,"ok");
  }catch(e){ toast("保存热词表失败："+e.message,"warn"); }
}
async function addVideoEntitiesToTerms(button){
  const id=current;
  if(!id){ toast("请先选择任务","warn"); return; }
  if(button)button.disabled=true;
  try{
    const d=await api("/api/terms/add",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({vid:id})});
    const added=Number(d&&d.added_count)||0;
    toast(added?`已把 ${added} 个实体加入热词库`:"这些实体已在热词表中","ok");
    if(termsLoaded)loadTerms();
  }catch(e){ toast("加入热词失败："+e.message,"warn"); }
  finally{ if(button)button.disabled=false; }
}

/* ---- 画面转写抽帧预览 ---- */
async function loadFrames(id){
  if(!id)return;
  try{
    const d=await api(`/api/videos/${id}/frames`);
    if(!data||data.video.id!==id)return;
    framesState={vid:id,items:Array.isArray(d&&d.items)?d.items:[]};
    if(tab==="ocr"&&!searchActive){ renderPane(); syncPlaybackFollow({forceScroll:true}); }
  }catch(e){
    if(data&&data.video.id===id)framesState={vid:id,items:[]};
  }
}
const FRAME_PREVIEW_MAX_W=240;
const FRAME_PREVIEW_MAX_H=150;
const FRAME_PREVIEW_GAP=8;
let framePreviewAnchor=null;
// 预览像任务封面一样固定在内容区最左侧；空间不足时等比缩小，绝不因碰撞而隐藏。
function positionFramePreview(anchor){
  const box=$("#framePreview");
  if(!box||!anchor)return;
  const pane=$("#pane"), card=$(".transcript-card");
  if(!pane)return;
  const rowRect=anchor.getBoundingClientRect();
  const paneRect=pane.getBoundingClientRect();
  const cardRect=(card||pane).getBoundingClientRect();
  const viewportW=Number(window.innerWidth)||Infinity;
  const viewportH=Number(window.innerHeight)||Infinity;
  const topBound=Math.max(cardRect.top||0,paneRect.top||0,FRAME_PREVIEW_GAP);
  const bottomBound=Math.min(cardRect.bottom||paneRect.bottom,paneRect.bottom||0,viewportH);
  const left=Math.max(FRAME_PREVIEW_GAP,(paneRect.left||0)+FRAME_PREVIEW_GAP);
  const right=Math.min(paneRect.right||viewportW,viewportW)-FRAME_PREVIEW_GAP;
  const maxWidth=Math.max(1,Math.min(FRAME_PREVIEW_MAX_W,right-left));
  const maxHeight=Math.max(1,Math.min(FRAME_PREVIEW_MAX_H,bottomBound-topBound-2*FRAME_PREVIEW_GAP));
  const img=$("#framePreviewImg"), video=$("#framePreviewVideo");
  const media=video&&!video.hidden?video:img;
  const mediaWidth=Number(media&&(media.videoWidth||media.naturalWidth))||0;
  const mediaHeight=Number(media&&(media.videoHeight||media.naturalHeight))||0;
  const ratio=mediaWidth>0&&mediaHeight>0?mediaWidth/mediaHeight:16/9;
  let width=maxWidth, height=width/ratio;
  if(height>maxHeight){ height=maxHeight; width=height*ratio; }
  const minTop=topBound+FRAME_PREVIEW_GAP;
  const maxTop=Math.max(minTop,bottomBound-FRAME_PREVIEW_GAP-height);
  // 优先避开悬停行正文：放在该行上方或下方，空间不足再退回居中
  const above=rowRect.top-FRAME_PREVIEW_GAP-height;
  const below=rowRect.bottom+FRAME_PREVIEW_GAP;
  let top;
  if(above>=minTop) top=above;
  else if(below<=maxTop) top=below;
  else top=Math.max(minTop,Math.min((rowRect.top+rowRect.bottom-height)/2,maxTop));
  box.style.left=Math.round(left)+"px";
  box.style.top=Math.round(top)+"px";
  box.style.width=width+"px";
  box.style.height=height+"px";
  box.dataset.placement="left";
  box.dataset.height=String(height);
}
function refreshFramePreview(){
  if(!framePreviewAnchor)return;
  positionFramePreview(framePreviewAnchor);
}
let framePreviewTimer=null;
function stopFramePreviewCycle(){
  if(framePreviewTimer!==null)clearInterval(framePreviewTimer);
  framePreviewTimer=null;
}
function startFramePreviewCycle(img,src,anchor){
  const items=framesState.items||[], end=Number(anchor&&anchor.dataset.frameEnd);
  if(!anchor||items.length<2||!Number.isFinite(end)||carouselReducedMotion())return;
  const first=items.findIndex(item=>item&&item.url===src);
  if(first<0)return;
  const urls=[];
  for(let i=first;i<items.length;i++){
    const item=items[i];
    if(!item||!item.url||Number(item.t||0)>=end)break;
    urls.push(item.url);
  }
  if(urls.length<2)return;
  let index=0;
  framePreviewTimer=setInterval(()=>{
    index=(index+1)%urls.length;
    img.setAttribute("src",urls[index]);
  },700);
}
function showFramePreview(src, anchor, kind){
  stopFramePreviewCycle();
  if(!src){ hideFramePreview(); return; }
  const box=$("#framePreview"), img=$("#framePreviewImg"), video=$("#framePreviewVideo");
  if(!box||!img)return;
  framePreviewAnchor=anchor||null;
  const motion=kind==="motion"&&video;
  if(motion){
    img.hidden=true;
    img.removeAttribute("src");
    video.hidden=false;
    video.setAttribute("src",src);
    try{ const played=video.play(); if(played&&played.catch)played.catch(()=>{}); }catch(e){}
  }else{
    if(video){ try{ video.pause(); }catch(e){} video.hidden=true; video.removeAttribute("src"); }
    img.hidden=false;
    img.setAttribute("src",src);
    startFramePreviewCycle(img,src,anchor);
  }
  box.hidden=false;
  positionFramePreview(anchor);
}
function hideFramePreview(){
  stopFramePreviewCycle();
  framePreviewAnchor=null;
  const box=$("#framePreview"); if(box)box.hidden=true;
  const video=$("#framePreviewVideo");
  if(video){ try{ video.pause(); }catch(e){} video.hidden=true; video.removeAttribute("src"); }
}
// 画面行采用左图右文固定排布，不再弹出悬停浮窗遮挡文字；点击左侧缩略图直接打开大图灯箱。
function bindFramePreview(pane){
  const thumbs=[...pane.querySelectorAll(".visual-thumb[data-lightbox-src]")];
  if(!thumbs.length)return;
  const items=thumbs.map(btn=>({
    src:btn.dataset.lightboxSrc||"",
    ts:btn.dataset.lightboxTs||"",
    caption:btn.dataset.lightboxCaption||""
  }));
  thumbs.forEach((btn,idx)=>{
    btn.onclick=e=>{
      if(e&&e.stopPropagation)e.stopPropagation();
      openFrameLightbox(items,idx);
    };
  });
}
if($("#framePreviewImg"))
  $("#framePreviewImg").addEventListener("load",refreshFramePreview);
if($("#framePreviewVideo")){
  $("#framePreviewVideo").addEventListener("loadedmetadata",refreshFramePreview);
  $("#framePreviewVideo").addEventListener("error",hideFramePreview);
}

/* ---- 模型下载进度（SSE model_download） ---- */
function onModelDownload(m){
  if(!m||current!==m.id)return;
  const percent=Math.max(0,Math.min(100,Number(m.percent)||0));
  const downloaded=Number(m.downloaded_bytes)||0;
  const expected=Number(m.expected_bytes)||0;
  const speed=Number(m.speed_bps)||0;
  if(percent>=100||(expected>0&&downloaded>=expected))modelDownloadNote="本地模型下载完成";
  else modelDownloadNote=`本地模型下载中 ${percent.toFixed(1)}% (${fmtBytes(downloaded)} / ${expected?fmtBytes(expected):"—"}${speed>0?` · ${fmtBytes(speed)}/s`:""})`;
  updateCurrentTaskRowStatus({announce:false});
}

/* ---- 播放器快捷键与倍速 ---- */
const PLAY_RATES=[0.75,1,1.25,1.5,1.75,2];
// 输入框、按钮、链接、分隔条与弹窗内的键盘操作都有自己的语义，全局快捷键让给它们
function isInteractiveTarget(target){
  if(!target||!target.tagName)return false;
  const tag=String(target.tagName).toUpperCase();
  if(tag==="INPUT"||tag==="TEXTAREA"||tag==="SELECT"||tag==="BUTTON"||tag==="A")return true;
  if(tag==="VIDEO"||tag==="AUDIO")return true;   // 原生媒体控件自己处理方向键与空格
  if(target.isContentEditable)return true;
  if(!target.closest)return false;
  return ['[role="separator"]','[role="tab"]','[role="slider"]','[role="button"]',
    '[contenteditable="true"]'].some(sel=>!!target.closest(sel));
}
function anyDialogOpen(){
  try{
    if(document.querySelector("dialog[open]"))return true;
    const setPanel=$("#settings");
    return !!(setPanel&&setPanel.classList&&setPanel.classList.contains("show"));
  }catch(e){ return false; }
}
function activeSegmentIndex(player){
  if(!data||!Array.isArray(data.segments)||!data.segments.length)return -1;
  const time=Number(player.currentTime)||0;
  for(let i=0;i<data.segments.length;i++){
    const segment=data.segments[i];
    if(Number(segment.start)<=time&&time<=Number(segment.end)+0.3)return i;
  }
  return -1;
}
// 悬浮字幕和中间面板共用素材隔离：主视频排除实况字幕，实况/动图页只取当前素材。
function activeSegmentIndexInScope(player,scope){
  if(!data||!Array.isArray(data.segments)||!data.segments.length)return -1;
  scope=scope||carouselScope();
  const time=Number(player&&player.currentTime)||0;
  for(let i=0;i<data.segments.length;i++){
    const segment=data.segments[i];
    if(!segmentInCurrentScope(segment,scope))continue;
    if(Number(segment.start)<=time&&time<=Number(segment.end)+0.3)return i;
  }
  return -1;
}
/* ---- 自定义播放器控件：玻璃风格控制条 + 暂停时的玻璃播放按钮 + 音量记忆 ----
   控制条由脚本创建（不改动播放器既有结构）。控制目标始终是“当前显示的媒体”：
   普通任务为主视频 #player；图片 / 混合任务的轮播里是当前这一张幻灯片内的视频（实况片段或主视频），
   当前是静态图片时不显示控制条。切换幻灯片时由 syncCarouselUi() 通知重新绑定。 */
let playerControlsSync=null;
(function initPlayerControls(){
  const player=$("#player");
  if(!player||typeof player.closest!=="function")return;
  const wrap=player.closest(".player-wrap");
  // 测试桩或极简环境没有完整的 DOM API 时直接跳过，不影响其它功能
  if(!wrap||typeof document.createElement!=="function"||typeof wrap.append!=="function"||typeof wrap.classList==="undefined")return;
  if(document.querySelector(".player-controls"))return;
  const volKey="playerVolume", muteKey="playerMuted";
  const savedVolume=Number(store.get(volKey));
  const readVolume=()=>{ const v=Number(store.get(volKey)); return Number.isFinite(v)&&v>=0&&v<=1?v:1; };
  const initialVolume=readVolume();
  player.volume=initialVolume;
  player.muted=store.get(muteKey)==="1";
  wrap.classList.add("paused");
  const bar=document.createElement("div");
  bar.className="player-controls";
  bar.innerHTML=
    '<button class="pc-btn pc-play" type="button" aria-label="播放">'
    + '<svg class="ico pp-play-ico" aria-hidden="true"><use href="#i-play"/></svg><svg class="ico pp-pause-ico" aria-hidden="true"><use href="#i-pause"/></svg></button>'
    + '<span class="pc-time" data-t="cur">0:00</span>'
    + '<div class="pb" role="slider" tabindex="0" aria-label="播放进度" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0">'
    + '<div class="pb-buf"></div><div class="pb-fill"></div><div class="pb-thumb"></div></div>'
    + '<span class="pc-time" data-t="dur">0:00</span>'
    + '<button class="pc-btn pc-vol" type="button" aria-label="静音"><svg class="ico vol-ico" aria-hidden="true"><use href="#i-volume-2"/></svg></button>'
    + '<input class="vol-range" type="range" min="0" max="1" step="0.01" aria-label="音量">'
    + '<button class="pc-btn pc-rate" type="button" aria-label="播放速度">1×</button>'
    + '<button class="pc-btn pc-toggle pc-trans" type="button" aria-pressed="false" aria-label="自动翻译字幕" data-tip="字幕语种与设置中的默认翻译语言不同时，在原文下方显示一行译文">译文</button>'
    + '<button class="pc-btn pc-toggle pc-subs" type="button" aria-pressed="false" aria-label="悬浮字幕" data-tip="在播放器底部显示当前字幕，全屏时同样可见">字幕</button>'
    + '<button class="pc-btn pc-fs" type="button" aria-label="全屏" data-tip="全屏播放"><svg class="ico" aria-hidden="true"><use href="#i-maximize"/></svg></button>';
  const center=document.createElement("button");
  center.type="button"; center.className="player-center"; center.setAttribute("aria-label","播放");
  center.innerHTML='<svg class="ico pp-play-ico" aria-hidden="true"><use href="#i-play"/></svg><svg class="ico pp-pause-ico" aria-hidden="true"><use href="#i-pause"/></svg>';
  wrap.append(bar,center);
  const q=s=>bar.querySelector(s);
  const playBtn=q(".pc-play"),cur=q('[data-t="cur"]'),dur=q('[data-t="dur"]'),pb=q(".pb"),fill=q(".pb-fill"),buf=q(".pb-buf"),
        thumb=q(".pb-thumb"),volBtn=q(".pc-vol"),volRange=q(".vol-range"),rateBtn=q(".pc-rate");
  const fmt=t=>{ t=Math.max(0,Math.floor(Number(t)||0)); const m=Math.floor(t/60),s2=t%60,h=Math.floor(m/60);
    return h?`${h}:${String(m%60).padStart(2,"0")}:${String(s2).padStart(2,"0")}`:`${m}:${String(s2).padStart(2,"0")}`; };
  let media=player;            // 当前受控的媒体元素
  const bound=new WeakMap();   // 已绑定事件的媒体元素
  const setPlayingLabel=playing=>{
    playBtn.setAttribute("aria-label",playing?"暂停":"播放");
    center.setAttribute("aria-label",playing?"暂停":"播放");
    wrap.classList.toggle("paused",!playing);
  };
  const render=ev=>{
    const src=ev&&ev.target&&ev.target.duration!==undefined?ev.target:media;
    if(!src)return;
    const d=Number(src.duration)||0,t=Number(src.currentTime)||0,p=d?Math.min(100,t/d*100):0;
    fill.style.width=p+"%"; thumb.style.left=p+"%";
    pb.setAttribute("aria-valuenow",String(Math.round(p)));
    pb.setAttribute("aria-valuetext",`${fmt(t)} / ${fmt(d)}`);
    cur.textContent=fmt(t); if(d)dur.textContent=fmt(d);
    try{ if(d&&src.buffered.length){ const end=src.buffered.end(src.buffered.length-1); buf.style.width=Math.min(100,end/d*100)+"%"; }else buf.style.width="0%"; }catch(e){}
  };
  const renderVolume=()=>{
    if(!media)return;
    const level=media.muted?0:media.volume;
    volRange.value=String(media.volume);
    syncRangeControl(volRange,Math.round(media.volume*100)+"%");
    volBtn.setAttribute("aria-label",media.muted||!media.volume?"取消静音":"静音");
    volBtn.classList.toggle("is-muted",media.muted||!media.volume);
    volBtn.querySelector("use").setAttribute("href",level?"#i-volume-"+(level<0.5?"1":"2"):"#i-volume-x");
  };
  const renderRate=()=>{ if(!media)return; rateBtn.textContent=`${Number(media.playbackRate)||1}×`.replace("1.0×","1×"); };
  const toggle=()=>{ if(!media||!media.src)return; if(media.paused)media.play().catch(()=>{}); else media.pause(); };
  const bind=m=>{
    if(!m||bound.has(m))return;
    bound.set(m,true);
    // 只有当前受控媒体的事件才能改播放器 UI：旧任务/旧幻灯片的迟到 metadata、play、pause
    // 不得把已隐藏的控制条重新点亮。
    const active=()=>m===media;
    m.addEventListener("click",e=>{
      // 单击画面切换播放 / 暂停；双击交给全屏按钮以外的逻辑处理时不应连切两次，这里用计时合并
      if(!active()||e.detail>1)return;
      setTimeout(()=>{ if(active()&&!m.__pcDbl)toggle(); },220);
    });
    // 双击画面进入 / 退出全屏（不再触发播放暂停）
    m.addEventListener("dblclick",()=>{
      if(!active())return;
      m.__pcDbl=true; setTimeout(()=>{ m.__pcDbl=false; },300);
      try{
        if(document.fullscreenElement)document.exitFullscreen();
        else if(wrap.requestFullscreen)wrap.requestFullscreen();
      }catch(e){}
    });
    m.addEventListener("play",()=>{ if(active())setPlayingLabel(true); });
    m.addEventListener("pause",()=>{ if(active())setPlayingLabel(false); });
    m.addEventListener("loadedmetadata",()=>{
      if(!active())return;
      wrap.classList.add("has-media"); setPlayingLabel(!m.paused); render(); fitMedia();
    });
    m.addEventListener("emptied",()=>{ if(active())setPlayingLabel(!m.paused); });
    m.addEventListener("durationchange",()=>{ if(active())render(); });
    m.addEventListener("timeupdate",()=>{ if(active())render(); });
    m.addEventListener("progress",()=>{ if(active())render(); });
    m.addEventListener("volumechange",()=>{
      if(!active())return;
      renderVolume(); store.set(volKey,String(m.volume)); store.set(muteKey,m.muted?"1":"0");
    });
    m.addEventListener("ratechange",()=>{ if(active())renderRate(); });
  };
  // 进度条：点击 / 拖动定位
  let dragging=false;
  const seekTo=event=>{
    if(!media)return;
    const r=pb.getBoundingClientRect(); if(!r.width)return;
    const x=(event.clientX!=null?event.clientX:0)-r.left;
    const ratio=Math.max(0,Math.min(1,x/r.width));
    if(Number(media.duration))media.currentTime=ratio*Number(media.duration);
  };
  // 细微调整：悬停 / 拖动时显示指针处的时间气泡；滚轮前后 5 秒（按住 Shift 30 秒）；
  // 键盘 ← → 5 秒、Shift+← → 30 秒、, . 1 秒、Home / End 到开头结尾
  const bubble=document.createElement("span");
  bubble.className="pb-bubble";bubble.hidden=true;
  pb.appendChild(bubble);
  const ratioAt=event=>{
    const r=pb.getBoundingClientRect(); if(!r.width)return 0;
    return Math.max(0,Math.min(1,((event.clientX!=null?event.clientX:0)-r.left)/r.width));
  };
  const showBubble=event=>{
    if(!media||!Number(media.duration)){ bubble.hidden=true; return; }
    const onSeg=Boolean(event.target&&event.target.closest&&event.target.closest(".pb-seg"));
    bubble.hidden=onSeg;
    if(onSeg)return;
    const ratio=ratioAt(event);
    bubble.textContent=fmt(ratio*Number(media.duration));
    bubble.style.left=(ratio*100)+"%";
  };
  pb.addEventListener("mousemove",showBubble);
  pb.addEventListener("mouseleave",()=>{ bubble.hidden=true; pb.classList.remove("dragging"); });
  const nudge=delta=>{
    if(!media||!Number(media.duration))return;
    media.currentTime=Math.max(0,Math.min(Number(media.duration),Number(media.currentTime)+delta));
  };
  pb.addEventListener("wheel",e=>{
    if(!media||!Number(media.duration))return;
    e.preventDefault();
    nudge((e.deltaY>0?-1:1)*(e.shiftKey?30:5));
    bubble.hidden=false;bubble.textContent=fmt(media.currentTime);
    bubble.style.left=(media.currentTime/media.duration*100)+"%";
  },{passive:false});
  pb.addEventListener("pointerdown",e=>{
    // 按在章节标记上时不按指针位置定位，交给章节标记自己的 click 跳到章节起点
    if(e.target&&e.target.closest&&e.target.closest(".pb-seg"))return;
    dragging=true; pb.classList.add("dragging"); pb.setPointerCapture&&pb.setPointerCapture(e.pointerId); seekTo(e); e.preventDefault();
  });
  pb.addEventListener("pointermove",e=>{ if(dragging){ seekTo(e); showBubble(e); } });
  pb.addEventListener("pointerup",()=>{ dragging=false; pb.classList.remove("dragging"); });
  pb.addEventListener("pointercancel",()=>{ dragging=false; pb.classList.remove("dragging"); });
  pb.addEventListener("keydown",e=>{
    if(!media)return;
    const step=e.shiftKey?30:5;
    if(e.key==="ArrowRight"||e.key==="ArrowUp"){ media.currentTime=Math.min(Number(media.duration)||0,media.currentTime+step); e.preventDefault(); }
    else if(e.key==="ArrowLeft"||e.key==="ArrowDown"){ media.currentTime=Math.max(0,media.currentTime-step); e.preventDefault(); }
    else if(e.key===","||e.key==="<"){ nudge(-1); e.preventDefault(); }
    else if(e.key==="."||e.key===">"){ nudge(1); e.preventDefault(); }
    else if(e.key==="Home"){ nudge(-Number(media.currentTime)); e.preventDefault(); }
    else if(e.key==="End"){ nudge(Number(media.duration)-Number(media.currentTime)); e.preventDefault(); }
    else if(e.key===" "||e.key==="Enter"){ toggle(); e.preventDefault(); }
  });
  volRange.addEventListener("input",()=>{ if(!media)return; media.muted=false; media.volume=Number(volRange.value); });
  volBtn.onclick=()=>{ if(media)media.muted=!media.muted; };
  // 倍速按钮循环切换：1 → 1.25 → 1.5 → 1.75 → 2 → 回到 1，不会卡在最高档
  const RATE_CYCLE=[1,1.25,1.5,1.75,2];
  rateBtn.onclick=()=>{
    if(!media)return;
    const i=RATE_CYCLE.indexOf(Number(media.playbackRate));
    media.playbackRate=RATE_CYCLE[(i+1)%RATE_CYCLE.length];
    if(media===$("#player")){ const chip=$("#rateChip"); if(chip){ chip.hidden=false; chip.textContent=`${media.playbackRate}×`; } }
    renderRate();
  };
  playBtn.onclick=toggle;
  center.onclick=toggle;
  // 视频与容器宽高比相差不到 6% 时改为铺满，消除 contain 留下的 1–2px 浅色边。
  // 只对主视频生效：轮播里的图片/实况一律 contain，绝不为消除留白而裁掉画面内容。
  const fitMedia=()=>{
    const w=Number(player.clientWidth),h=Number(player.clientHeight);
    if(w&&h){
      const vw=Number(player.videoWidth),vh=Number(player.videoHeight);
      player.classList.toggle("fit-cover",Boolean(vw&&vh&&Math.abs((w/h)/(vw/vh)-1)<=0.06));
    }
  };
  player.addEventListener("resize",fitMedia);
  if(typeof ResizeObserver==="function"){ try{ new ResizeObserver(fitMedia).observe(wrap); }catch(e){} }
  else if(typeof window!=="undefined"&&typeof window.addEventListener==="function")window.addEventListener("resize",fitMedia);
  // 重新确定受控媒体：轮播中取当前幻灯片里的视频；静态图片则没有可控制的媒体
  const syncTarget=()=>{
    let next=player;
    if(typeof carouselActive==="function"&&carouselActive()){
      const slide=document.querySelector(`#playerTrack .carousel-slide[data-slide-index="${carouselState.index}"]`);
      next=slide?slide.querySelector("video"):null;
    }
    if(next===media){
      // 幂等：目标未变时只校正可见性，绝不重设音量/进度或暂停播放。
      // 主视频尚未拿到 src 时保持隐藏；这也能清掉旧媒体迟到事件误加的 has-media。
      const ready=!!media&&(media!==player||
        !!String(media.getAttribute("src")||media.src||"").trim());
      if(ready)wrap.classList.add("has-media"); else wrap.classList.remove("has-media");
      renderRate();
      return;
    }
    media=next;
    if(!media){ wrap.classList.remove("has-media"); return; }
    bind(media);
    media.volume=readVolume();
    media.muted=store.get(muteKey)==="1";
    wrap.classList.add("has-media");
    setPlayingLabel(!media.paused);
    render(); renderVolume(); renderRate();
  };
  bind(player);
  // 主视频流加载失败：任务仍在下载/处理（或 timeline 尚未就绪）时只是“还没准备好”，
  // 只有任务已结束、本应可播放仍失败才使用“加载失败”，避免首次启动误报。
  player.addEventListener("error",()=>{
    if(media!==player)return;
    const src=String(player.getAttribute("src")||player.src||"").trim();
    if(!src)return;
    wrap.classList.remove("has-media");
    setPlayingLabel(true);
    const status=data&&data.video?String(data.video.status||""):"";
    const notReady=!status||ACTIVE.includes(status);
    showPlayerPh(notReady?VIDEO_NOT_READY_TEXT:
      "主视频加载失败：文件可能已被移动、删除，或服务暂不可用",
      {spinning:false,retry:true});
  });
  player.addEventListener("loadeddata",()=>{ if(media===player)showPlayerPh(null); });
  playerControlsSync=syncTarget;
  renderVolume(); renderRate(); setPlayingLabel(!player.paused); syncTarget();
  // 全屏时鼠标始终停在播放器上（:hover 一直成立），改为按“无操作时间”自动隐藏控制条
  let idleTimer=0;
  const wake=()=>{
    wrap.classList.remove("idle");
    if(typeof clearTimeout==="function")clearTimeout(idleTimer);
    if(!document.fullscreenElement)return;
    idleTimer=setTimeout(()=>{ if(media&&!media.paused)wrap.classList.add("idle"); },2500);
  };
  ["mousemove","pointerdown","pointerup","touchstart","keydown"].forEach(type=>{
    if(typeof wrap.addEventListener==="function")wrap.addEventListener(type,wake,{passive:true});
  });
  if(typeof document.addEventListener==="function"){
    document.addEventListener("fullscreenchange",()=>{ wake(); if(!document.fullscreenElement)wrap.classList.remove("idle"); });
    document.addEventListener("mousemove",()=>{ if(document.fullscreenElement)wake(); },{passive:true});
  }
  initChaptersAndSubs({wrap,media:()=>media,bar,store});
})();

/* ---- 实体联网匹配链接：总结完成后自动触发，在后台逐个搜索并打分，前端轮询结果 ---- */
const entityLinkState={vid:null,timer:null};
function stopEntityLinks(){
  if(entityLinkState.timer){ clearInterval(entityLinkState.timer); entityLinkState.timer=null; }
  entityLinkState.vid=null;
}
function applyEntityLinks(links){
  if(!links||!data||!Array.isArray(data.llm_entities))return 0;
  let applied=0;
  data.llm_entities.forEach(e=>{
    const key=`${e.type||""}|${e.name||e.value||""}`;
    const hit=links[key];
    if(hit&&hit.url&&!safeUrl(e.url)){ e.url=hit.url; e.linkSource=hit.source||"search"; e.linkTitle=hit.title||""; applied++; }
  });
  return applied;
}
async function syncEntityLinks(vid){
  if(!vid)return;
  if(entityLinkState.timer){ clearInterval(entityLinkState.timer); entityLinkState.timer=null; }
  const round=roundSeq, seq=summarySeq;   // 轮次/总结代次：切任务或开新轮次后旧响应作废
  const ents=Array.isArray(data&&data.llm_entities)?data.llm_entities:[];
  const missing=ents.some(e=>!safeUrl(e.url));
  let resp;
  try{ resp=await api(`/api/videos/${vid}/entity-links`); }catch(e){ return; }
  if(current!==vid||round!==roundSeq||seq!==summarySeq)return;
  try{
    if(resp.status==="none"&&missing)
      resp=await api(`/api/videos/${vid}/entity-links`,{method:"POST"});
  }catch(e){ return; }
  const paint=()=>{
    if(current!==vid||round!==roundSeq||seq!==summarySeq)return;
    const applied=applyEntityLinks(resp.links||{});
    if(applied){
      // 右侧总结与中间实体共用同一批对象；链接写入后右侧也要重绘才能看到可点击图标。
      if(summary&&Array.isArray(summary.entities))renderSummary();
      if(tab==='ent'&&!searchActive)renderPane();
    }
  };
  paint();
  if(resp.status!=="running"||appShutdown)return;
  let tries=0;
  entityLinkState.vid=vid;
  entityLinkState.timer=setInterval(async()=>{
    if(current!==vid||entityLinkState.vid!==vid||round!==roundSeq||seq!==summarySeq||tries++>=40){ clearInterval(entityLinkState.timer); entityLinkState.timer=null; return; }
    try{ resp=await api(`/api/videos/${vid}/entity-links`); }catch(e){ return; }
    if(resp.status!=="running"){ clearInterval(entityLinkState.timer); entityLinkState.timer=null; }
    paint();
  },3000);
}
async function openEntityOverview(){
  const dlg=$("#entityOverviewDialog"); if(!dlg)return;
  const body=$("#entityOverviewBody");
  body.innerHTML='<div class="empty">正在汇总…</div>';
  if(typeof dlg.showModal==="function"&&!dlg.open)dlg.showModal();
  try{
    const r=await api("/api/entity-overview");
    const types=r.types||{}, methods=r.jump_methods||{};
    const names=Object.keys(types);
    if(!names.length){ body.innerHTML='<div class="empty">还没有识别出任何实体：请先生成视频总结</div>'; return; }
    // 与关键实体页相同的类型顺序
    const order=ENTITY_TYPES.filter(t=>types[t]).concat(names.filter(t=>!ENTITY_TYPES.includes(t)));
    body.innerHTML=order.map(type=>{
      const rows=Object.values(types[type]).sort((a,b)=>b.videos.length-a.videos.length||a.name.localeCompare(b.name));
      const method=methods[type]?`<span class="eo-method">跳转方式：${esc(methods[type])}</span>`:"";
      const items=rows.map(row=>{
        const href=safeUrl(row.url);
        const link=href
          ?`<a class="ent-act ent-link" href="${esc(href)}" target="_blank" rel="noopener noreferrer" title="${esc("打开 "+row.name)}" aria-label="${esc("打开 "+row.name)}"><svg class="ico sm" aria-hidden="true"><use href="#i-external"/></svg></a>`
          :`<span class="ent-act ent-link is-disabled" aria-disabled="true" title="暂无匹配链接"><svg class="ico sm" aria-hidden="true"><use href="#i-external"/></svg></span>`;
        const vids=row.videos.slice(0,4).map(v=>`<button type="button" class="eo-video" data-vid="${esc(v.id)}" title="${esc("打开任务："+v.title)}">${esc(v.title||v.id)}</button>`).join("")
          +(row.videos.length>4?`<span class="eo-more">等 ${row.videos.length} 个视频</span>`:"");
        return `<div class="eo-row${href?"":" is-nolink"}">${link}<span class="eo-name">${esc(row.name)}</span><span class="eo-count">${row.videos.length}</span><span class="eo-videos">${vids}</span></div>`;
      }).join("");
      return `<section class="eo-type"><h3>${esc(label(type))}<span class="eo-n">${rows.length}</span></h3>${method}<div class="eo-list">${items}</div></section>`;
    }).join("");
    body.querySelectorAll(".eo-video[data-vid]").forEach(b=>{ b.onclick=()=>{ dlg.close(); select(b.dataset.vid); }; });
  }catch(e){
    body.innerHTML=`<div class="empty">${errHtml("实体总览加载失败："+(e.message||"未知错误"))}</div>`;
  }
}

/* ---- 章节标记 / 自动翻译 / 悬浮字幕 ---- */
// 章节数据来源：AI 总结结果 summary.chapters = [{title, summary, t(秒), score}]，按时间升序，
// 只有起点时间；区间终点取下一章的起点，最后一章到视频结尾。
function chapterList(){
  const s=summary;
  const raw=s&&Array.isArray(s.chapters)?s.chapters:[];
  const items=raw.map(c=>({title:String(c.title||"").trim()||"未命名章节",summary:String(c.summary||"").trim(),
    t:Math.max(0,Number(c.t)||0)})).filter(c=>Number.isFinite(c.t)).sort((a,b)=>a.t-b.t);
  const duration=Number(chapterState.duration)||0;
  return items.map((c,i)=>Object.assign({},c,{end:i+1<items.length?items[i+1].t:(duration||c.t)}));
}
// 悬浮字幕纯函数：字号、字宽、滚动方案、分段位移。只做纯计算，不碰 DOM，方便 Node 单测。
// 预览窗口字号即设置值（12-28px）；全屏字号独立（12-48px），都按设置值稳定显示。
function subsBaseFontPx(size){
  const base=Number(size);
  if(!Number.isFinite(base)||base<=0)return SUBS_DEFAULT_FONT_SIZE;
  return Math.max(12,Math.min(28,Math.round(base)));
}
// 全屏字幕字号独立于预览窗口：默认 25px，范围 12-48px。
function subsFullscreenFontPx(size){
  const base=Number(size);
  if(!Number.isFinite(base)||base<=0)return SUBS_DEFAULT_FULLSCREEN_FONT_SIZE;
  return Math.max(12,Math.min(48,Math.round(base)));
}
// 平均字宽估算：CJK 约 1em，拉丁字母约 0.55em，空白与窄字符约 0.3em。
// 真实浏览器优先用“内容宽 / 字数”实测值，这里只是拿不到布局时的兜底。
function subsCharWidth(text,font){
  const size=Math.max(1,Number(font)||SUBS_DEFAULT_FONT_SIZE);
  const chars=Array.from(String(text||""));
  if(!chars.length)return size;
  let width=0;
  for(const ch of chars){
    if(/[\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef\u3000-\u303f]/.test(ch))width+=size;
    else if(/\s/.test(ch)||/[iIlj.,'!|;:]/.test(ch))width+=size*0.3;
    else width+=size*0.55;
  }
  return width/chars.length;
}
// 单块最短停留时间：成人字幕单条最短 5/6 秒（Netflix Timed Text Style Guide）。
const SUBS_MIN_CHUNK_SECONDS=0.833;
// 三段式曲线：开头停留 clamp(0.25D,0.8,1.5)，结尾停留 clamp(0.15D,0.5,1.0)，中间 smoothstep 滚动。
function subsHoldTimes(duration){
  const d=Math.max(0,Number(duration)||0);
  return {
    holdIn:Math.min(1.5,Math.max(0.8,d*0.25)),
    holdOut:Math.min(1,Math.max(0.5,d*0.15))
  };
}
// 把文本按窗口容量切块：CJK 任意断行，拉丁优先在空格后断词；块数超限时合并相邻短块。
function subsSplitChunks(text,capacity,maxChunks){
  const chars=Array.from(String(text||""));
  if(!chars.length)return [];
  const limit=Math.max(1,Math.floor(Number(maxChunks)||1));
  let cap=Math.max(1,Math.floor(Number(capacity)||1));
  if(Math.ceil(chars.length/cap)>limit)cap=Math.ceil(chars.length/limit);
  const raw=[];
  let start=0;
  while(start<chars.length){
    let end=Math.min(chars.length,start+cap);
    if(end<chars.length&&/[A-Za-z0-9]/.test(chars[end-1])&&/[A-Za-z0-9]/.test(chars[end])){
      let cut=-1;
      for(let i=end-1;i>start;i--){ if(/\s/.test(chars[i])){ cut=i+1;break; } }
      if(cut>start)end=cut;
    }
    raw.push(chars.slice(start,end));
    start=end;
  }
  while(raw.length>limit){
    let best=0,bestLen=Infinity;
    for(let i=0;i+1<raw.length;i++){
      const len=raw[i].length+raw[i+1].length;
      if(len<bestLen){ bestLen=len;best=i; }
    }
    raw[best]=raw[best].concat(raw[best+1]);
    raw.splice(best+1,1);
  }
  return raw;
}
// 滚动方案：正常情况走“停留—滚动—停留”；若滚动速度超过 20 CPS 或滚动窗口过短，
// 降级为静态分段（块间硬切），保证每段文字都能被读完。
function subsScrollPlan(options){
  const opt=options||{};
  const text=String(opt.text||"");
  const start=Number(opt.start)||0;
  const duration=Math.max(0,Number(opt.duration)||0);
  const overflow=Math.max(0,Number(opt.overflow)||0);
  const windowPx=Math.max(0,Number(opt.windowPx)||0);
  const charPx=Number(opt.charPx)>0?Number(opt.charPx):subsCharWidth(text,opt.fontSize);
  const {holdIn,holdOut}=subsHoldTimes(duration);
  const scrollWindow=Math.max(0,duration-holdIn-holdOut);
  const maxSpeed=20*charPx;
  const plan={mode:"scroll",start,duration,overflow,charPx,windowPx,maxSpeed,
    holdIn,holdOut,scrollWindow,chunks:[],minChunkSeconds:SUBS_MIN_CHUNK_SECONDS};
  if(!(overflow>0)||!text||!(duration>0))return plan;
  const tooFast=scrollWindow>0?overflow/scrollWindow>maxSpeed:true;
  if(!tooFast&&scrollWindow>0.3)return plan;
  const chars=Array.from(text).length;
  const capacity=Math.max(1,Math.floor(windowPx>0?windowPx/charPx:chars));
  const maxChunks=Math.max(1,Math.floor(duration/SUBS_MIN_CHUNK_SECONDS));
  const blocks=subsSplitChunks(text,capacity,maxChunks);
  if(!blocks.length)return plan;
  const totalChars=blocks.reduce((n,block)=>n+block.length,0)||1;
  const minEach=Math.min(SUBS_MIN_CHUNK_SECONDS,duration/blocks.length);
  const spare=Math.max(0,duration-minEach*blocks.length);
  let cursor=start;
  plan.mode="chunks";
  plan.chunks=blocks.map(block=>{
    const span=minEach+spare*(block.length/totalChars);
    const chunk={text:block.join(""),start:cursor,end:cursor+span};
    cursor+=span;
    return chunk;
  });
  return plan;
}
// 当前位置的滚动位移：开头停留=0，smoothstep 两端速度为零，结尾停留=−溢出量。
function subsScrollOffset(plan,time){
  const p=plan||{};
  const total=Math.max(0,Number(p.overflow)||0);
  if(!(total>0)||p.mode!=="scroll")return 0;
  const start=Number(p.start)||0;
  const duration=Math.max(0,Number(p.duration)||0);
  const now=Number(time)||0;
  const local=now-start;
  if(!(duration>0)||local<=0)return 0;
  if(local>=duration)return -total;
  const holdIn=Math.max(0,Number(p.holdIn)||0);
  if(local<=holdIn)return 0;
  const windowSec=Math.max(0,Number(p.scrollWindow)||0);
  if(!(windowSec>0))return -total;
  const progress=Math.min(1,Math.max(0,(local-holdIn)/windowSec));
  const ease=progress*progress*(3-2*progress);
  return -total*ease;
}
// 分段模式下按时间选块：段内从第一块开始，最后一个块保持到段结束。
function subsChunkIndex(plan,time){
  const chunks=plan&&Array.isArray(plan.chunks)?plan.chunks:[];
  if(!chunks.length)return -1;
  const now=Number(time)||0;
  for(let i=0;i<chunks.length;i++)if(now<chunks[i].end)return i;
  return chunks.length-1;
}
let subsRafId=0,subsRafTick=null,subsRafInCall=false;
function stopSubsRaf(){
  subsRafTick=null;
  if(subsRafId&&typeof cancelAnimationFrame==="function")cancelAnimationFrame(subsRafId);
  subsRafId=0;
  subsRafInCall=false;
}
function scheduleSubsRaf(){
  if(subsRafId||!subsRafTick||subsRafInCall)return;
  if(typeof requestAnimationFrame!=="function")return;
  let sync=true;
  subsRafInCall=true;
  const id=requestAnimationFrame(()=>{
    if(!sync)subsRafInCall=false;
    subsRafId=0;
    const tick=subsRafTick;
    if(!tick)return;
    tick();
    if(!sync)scheduleSubsRaf();
  });
  sync=false;
  subsRafInCall=false;
  if(id)subsRafId=id;
}
function translateLineHtml(seg,fallbackIndex){
  if(!translateState.on||!translateState.items)return "";
  const key=String(seg.idx!=null?seg.idx:fallbackIndex);
  const text=translateState.items[key];
  return text?`<div class="txt-trans">${esc(text)}</div>`:"";
}
function renderChapters(){
  const layer=document.querySelector(".pb-chapters");
  if(!layer)return;
  const items=chapterList();
  layer.innerHTML="";
  layer.dataset.mode=items.length?"dots":"none";
  if(!items.length)return;
  const duration=Number(chapterState.duration)||Math.max(1,...items.map(c=>c.end||c.t));
  items.forEach((c,i)=>{
    const left=Math.min(99.5,c.t/duration*100);
    const el=document.createElement("button");
    el.type="button";
    el.setAttribute("type","button");
    el.className="pb-seg";
    el.dataset.t=String(c.t);
    el.dataset.tipTitle=`${fmt(c.t)} ${c.title}`;
    el.dataset.tipBody=c.summary;
    el.dataset.tipPlace="above";
    el.dataset.tip=c.title+(c.summary?" · "+c.summary:"");
    el.setAttribute("aria-label",`跳转到章节：${c.title}`);
    el.style.setProperty("--left",left+"%");
    layer.appendChild(el);
  });
}
function initChaptersAndSubs(ctx){
  const {wrap,bar}=ctx;
  if(!wrap||!bar||typeof document.createElement!=="function")return;
  const pb=bar.querySelector(".pb");
  if(pb&&!pb.querySelector(".pb-chapters")){
    const layer=document.createElement("div");
    layer.className="pb-chapters";layer.dataset.mode="none";
    pb.appendChild(layer);   // 位于进度填充与滑块之上：色带为半透明磨砂，已播放与未播放部分都能看到章节
  }
  // 悬浮字幕层：挂在播放器内部，全屏（对整个播放器区域全屏）时同样可见
  let subs=wrap.querySelector(".player-subs");
  if(!subs){
    subs=document.createElement("div");
    subs.className="player-subs";subs.setAttribute("aria-live","off");subs.hidden=true;
    wrap.appendChild(subs);
  }
  const transBtn=bar.querySelector(".pc-trans"),subsBtn=bar.querySelector(".pc-subs"),fsBtn=bar.querySelector(".pc-fs");
  if(transBtn&&!transBtn.dataset.defaultTip)transBtn.dataset.defaultTip=transBtn.getAttribute("data-tip")||TRANSLATE_TIP;
  translateState.on=Boolean(translateState.defaultOn);
  subsState.on=Boolean(subsState.defaultOn);
  const syncToggle=(el,on)=>{ if(el){ el.setAttribute("aria-pressed",String(on)); el.classList.toggle("on",on); } };
  const syncToggles=()=>{ syncToggle(transBtn,translateState.on); syncToggle(subsBtn,subsState.on); };
  syncToggles();
  syncTranslateBusy();
  const currentSeg=()=>{
    if(!data||!Array.isArray(data.segments)||!data.segments.length)return null;
    let i=-1,scope={kind:"all"};
    try{ scope=carouselScope(); i=activeSegmentIndexInScope(ctx.media()||$("#player"),scope); }catch(e){ i=-1; }
    if(i<0||!data.segments[i])return null;
    const seg=data.segments[i];
    return {seg,key:String(seg.idx!=null?seg.idx:i),index:i,scope};
  };
  // 第二行内容优先级：当前句译文 → 下一句原文 → 当前原文折行。
  // 下一句与当前句共用同一个素材 scope：主视频排除实况字幕，素材页只取当前素材。
  const nextSeg=hit=>{
    if(!hit||!data||!Array.isArray(data.segments))return null;
    const scope=hit.scope||{kind:"all"};
    for(let i=hit.index+1;i<data.segments.length;i++){
      const seg=data.segments[i];
      if(!seg||!segmentInCurrentScope(seg,scope))continue;
      return {seg,index:i};
    }
    return null;
  };
  // 悬浮字幕限制在“视频画面”范围内：按视频宽高比算出实际画面区域，
  // 字幕宽度取画面的 96%（左右各约 2% 边距）。预览窗口贴近进度条（bottom 8px），
  // 全屏回到标准字幕位（bottom 84px），两边各用自己的字号设置。
  const inFullscreen=()=>!!document.fullscreenElement;
  const activeSubsFontPx=()=>inFullscreen()
    ?subsFullscreenFontPx(subsState.fullscreenFontSize)
    :subsBaseFontPx(subsState.fontSize);
  let subsKey="",subsSegStart=0,subsSegEnd=0;
  const applySubsMetrics=font=>{
    const base=Math.max(1,Math.round(Number(font)||0));
    subs.style.setProperty("--subs-font-size",base+"px");
    subs.style.setProperty("--subs-trans-font-size",Math.round(base*0.85)+"px");
    subs.style.setProperty("--subs-line-box",Math.round(base*1.5)+"px");
    return base;
  };
  const layoutSubs=m=>{
    // 以播放器区域为基准（视频元素与轮播幻灯片都铺满该区域）
    const bw=Number(wrap.clientWidth)||0,bh=Number(wrap.clientHeight)||0;
    const bottom=inFullscreen()?"84px":"8px";
    if(!bw||!bh){
      subs.style.left="2%";subs.style.right="2%";subs.style.width="";
      subs.style.bottom=bottom;subs.style.fontSize="";
      applySubsMetrics(activeSubsFontPx());
      return;
    }
    const vw=Number(m.videoWidth)||0,vh=Number(m.videoHeight)||0;
    let cw=bw;
    if(vw&&vh){ const r=vw/vh; if(bw/bh>r)cw=bh*r; }
    const cwFinal=Math.round(cw);
    subs.style.left=((bw-cwFinal)/2+Math.round(cwFinal*0.02))+"px";
    subs.style.width=Math.round(cwFinal*0.96)+"px";subs.style.right="auto";
    subs.style.bottom=bottom;
    subs.style.fontSize="";
    applySubsMetrics(activeSubsFontPx());
  };
  let subsScrollMetrics=[];
  const measureSubsScroll=()=>{
    subsScrollMetrics=[];
    // 只有“既无译文也无下一句”才是单行组占满两行窗口的纵向滚动；
    // 译文行与下一句行都是各自一行，横向滚动。
    const vertical=subs.dataset.hasTrans!=="1"&&subs.dataset.subsNext!=="1";
    const rows=subs.querySelectorAll(".subs-row");
    for(let i=0;i<rows.length;i++){
      const row=rows[i],track=row.querySelector(".subs-track");
      if(!track)continue;
      // 分段模式会把轨道文本换成当前块；测算前先恢复完整原文，避免越切越短。
      const fullText=track.__subsFullText!=null
        ?String(track.__subsFullText):String(track.textContent||"");
      if(track.textContent!==fullText)track.textContent=fullText;
      const cw=Number(row.clientWidth)||0,sw=Number(track.scrollWidth)||0;
      const ch=Number(row.clientHeight)||0,sh=Number(track.scrollHeight)||0;
      const overflow=vertical
        ?(ch>0&&sh>ch?sh-ch:0)
        :(cw>0&&sw>cw?sw-cw:0);
      if(overflow>0){
        const chars=Array.from(fullText).length;
        const charPx=!vertical&&sw>0&&chars>0
          ?sw/chars
          :subsCharWidth(fullText,activeSubsFontPx());
        const plan=subsScrollPlan({
          start:subsSegStart,
          duration:subsSegEnd-subsSegStart,
          overflow,
          charPx,
          // 折行时是两行窗口，容量按两行算；译文行 / 下一句行各自独立。
          windowPx:vertical?cw*2:cw,
          text:fullText
        });
        subsScrollMetrics.push({track,plan,fullText,vertical,chunkIndex:-1});
      }else{
        track.style.transform="";
      }
    }
  };
  const applySubsChunk=(item,time)=>{
    const plan=item.plan;
    if(!plan||plan.mode!=="chunks")return;
    const index=subsChunkIndex(plan,time);
    if(index===item.chunkIndex)return;
    const chunk=plan.chunks[index];
    item.chunkIndex=index;
    // 只替换轨道文本，不重建字幕条，块间硬切不闪烁。
    item.track.textContent=chunk?chunk.text:"";
  };
  const applySubsScroll=()=>{
    if(!subsScrollMetrics.length)return;
    const media=ctx.media();
    const time=media?Number(media.currentTime)||0:0;
    subsScrollMetrics.forEach(item=>{
      if(item.plan.mode==="chunks"){
        item.track.style.transform="";
        applySubsChunk(item,time);
        return;
      }
      if(item.track.textContent!==item.fullText)item.track.textContent=item.fullText;
      const offset=Math.round(subsScrollOffset(item.plan,time));
      item.track.style.transform=
        `translate${item.vertical?"Y":"X"}(${offset}px)`;
    });
  };
  const syncSubsScroll=()=>{ measureSubsScroll(); applySubsScroll(); };
  const startSubsRaf=()=>{
    if(subsRafTick)return;
    subsRafTick=()=>{
      const media=ctx.media();
      if(subs.hidden||!media||media.paused){ stopSubsRaf(); return; }
      applySubsScroll();
    };
    scheduleSubsRaf();
  };
  const renderSubs=()=>{
    const media=ctx.media();
    const show=subsState.on&&!!media;
    if(!show){ subs.hidden=true; subsKey=""; stopSubsRaf(); return; }
    const hit=currentSeg();
    if(!hit){ subs.hidden=true; subsKey=""; stopSubsRaf(); return; }
    subs.hidden=false;
    const transText=translateState.on&&translateState.items
      ?String(translateState.items[hit.key]||""):"";
    const hasTrans=!!transText;
    const nextHit=hasTrans?null:nextSeg(hit);
    const nextText=nextHit?String(nextHit.seg.text||""):"";
    const hasNext=!!nextText.trim();
    subsSegStart=Number(hit.seg.start)||0;
    subsSegEnd=Number(hit.seg.end)||subsSegStart;
    const key=[hit.key,hit.seg.text||"",subsSegStart,subsSegEnd,transText,
      hasNext?nextText:"",hasNext?"1":"0",
      subsState.fontSize,subsState.fullscreenFontSize,subsState.bgOpacity,
      inFullscreen()?"1":"0"].join("\u0000");
    subs.dataset.hasTrans=hasTrans?"1":"0";
    subs.dataset.subsNext=hasNext?"1":"0";
    subs.style.background=`rgba(17,24,32,${(subsState.bgOpacity/100).toFixed(3)})`;
    if(key!==subsKey){
      subsKey=key;
      layoutSubs(media);
      subs.innerHTML=`<div class="subs-row subs-src"><span class="subs-track">${esc(hit.seg.text||"")}</span></div>`
        +(hasTrans?`<div class="subs-row subs-trans"><span class="subs-track">${esc(transText)}</span></div>`
          :(hasNext?`<div class="subs-row subs-next"><span class="subs-track">${esc(nextText)}</span></div>`:""));
      subs.querySelectorAll(".subs-track").forEach(track=>{
        track.__subsFullText=String(track.textContent||"");
      });
    }
    syncSubsScroll();
    if(!media.paused)startSubsRaf();
    else stopSubsRaf();
  };
  // 后台翻译作业：POST 立即返回当前快照，之后轮询 GET 拿部分译文与进度。
  const translateRefresh=()=>{
    if(typeof renderPane==="function")renderPane();
    renderSubs();
  };
  const applyTranslationSnapshot=payload=>{
    if(!payload)return;
    if(payload.detected!==undefined)translateState.detected=payload.detected||"";
    if(payload.items)translateState.items=payload.items;
    if(typeof payload.translating==="boolean")translateState.translating=payload.translating;
    translateState.progress=payload.progress||null;
    translateState.error=payload.error||null;
    syncTranslateBusy();
  };
  // 关闭译文开关时挂起：作业仍在后台跑，但不再轮询；重新打开时补一次查询再接着轮询。
  const suspendTranslationPoll=()=>{
    stopTranslationPoll();
    if(translateState.translating)translateState.pendingPoll=true;
    translateState.translating=false;
    translateState.progress=null;
    syncTranslateBusy();
  };
  const pollTranslation=async vid=>{
    if(translateState.pollBusy)return;
    translateState.pollBusy=true;
    const target=translateState.target;
    let payload=null;
    try{
      payload=await api(`/api/videos/${vid}/translate?target=${encodeURIComponent(target)}`);
    }catch(e){
      if(current!==vid||translateState.vid!==vid||translateState.target!==target)return;
      stopTranslationPoll();
      translateState.translating=false;
      translateState.progress=null;
      translateState.error=e.message||"未知错误";
      syncTranslateBusy();
      translateRefresh();
      toast("字幕翻译失败："+translateState.error,"warn");
      return;
    }finally{ translateState.pollBusy=false; }
    // 目标语言在请求期间变了：旧响应属于旧语言，直接丢弃。
    if(current!==vid||translateState.vid!==vid||translateState.target!==target)return;
    applyTranslationSnapshot(payload);
    if(payload.translating){
      // 请求在途时用户关掉了译文：挂起，别让加载态留在已关闭的按钮上。
      if(!translateState.on)suspendTranslationPoll();
      translateRefresh();
      return;
    }
    stopTranslationPoll();
    translateState.translating=false;
    syncTranslateBusy();
    if(payload.error){
      toast("字幕翻译失败："+payload.error,"warn");
    }else{
      const count=Object.keys(translateState.items||{}).length;
      toast(`字幕翻译完成（${count} 段）`,"ok");
    }
    translateRefresh();
  };
  const startTranslationPoll=vid=>{
    stopTranslationPoll();
    translateState.pollTimer=setInterval(()=>{ pollTranslation(vid); },TRANSLATE_POLL_MS);
  };
  const startTranslation=async(vid,force)=>{
    if(translateState.loading)return;
    translateState.loading=true;
    translateState.error=null;
    const target=translateState.target;
    toast("正在翻译字幕…","info");
    try{
      const made=await api(`/api/videos/${vid}/translate`,{method:"POST",headers:{"Content-Type":"application/json"},
        body:JSON.stringify(force?{target,force:true}:{target})});
      if(current!==vid||translateState.vid!==vid||translateState.target!==target)return;
      applyTranslationSnapshot(made);
      if(made&&typeof made.translating==="boolean"){
        if(translateState.translating){
          if(translateState.on)startTranslationPoll(vid);
          else suspendTranslationPoll();
        }
      }else{
        // 兼容同步返回的旧后端：没有作业可轮询，POST 返回即终态，同样要给出完成反馈。
        const count=Object.keys(translateState.items||{}).length;
        if(count)toast(`字幕翻译完成（${count} 段）`,"ok");
      }
      translateRefresh();
    }catch(e){
      if(current!==vid||translateState.vid!==vid||translateState.target!==target)return;
      translateState.translating=false;
      translateState.progress=null;
      translateState.error=e.message||"未知错误";
      syncTranslateBusy();
      translateRefresh();
      toast("字幕翻译失败："+translateState.error,"warn");
    }finally{ translateState.loading=false; }
  };
  // needed=false 有三种真实原因，逐个说清楚，不能静默什么都不做。
  const translationNotNeededNotice=(cached)=>{
    const name=cached.target_name||translateState.target;
    const segments=(data&&Array.isArray(data.segments))?data.segments:null;
    // 默认开启译文时时间线还没落地，无法区分「没有字幕」与「语种未识别」，只给总括说明。
    if(segments===null)return "字幕无需翻译";
    if(!segments.length)return "该任务还没有字幕";
    if(!cached.detected)return "未能识别字幕语种，暂不翻译";
    return `字幕已是${name}，无需翻译`;
  };
  async function ensureTranslation(){
    const vid=String(current||"");
    if(!vid)return;
    const target=translateState.target;
    if(translateState.vid===vid){
      // 关闭开关时挂起的作业：重新打开先补一次查询，仍在运行则接着轮询。
      if(translateState.pendingPoll){
        translateState.pendingPoll=false;
        translateState.translating=true;
        startTranslationPoll(vid);
        await pollTranslation(vid);
      }else if(translateState.on&&translateState.error&&!translateState.translating){
        // 上次失败后用户重新打开译文：按契约用 force 重开一次作业，而不是静默什么都不做。
        await startTranslation(vid,true);
      }
      return;
    }
    translateState.vid=vid;
    translateState.items={};
    translateState.translating=false;
    translateState.progress=null;
    translateState.error=null;
    translateState.pendingPoll=false;
    syncTranslateBusy();
    try{
      const cached=await api(`/api/videos/${vid}/translate?target=${encodeURIComponent(target)}`);
      if(current!==vid||translateState.vid!==vid||translateState.target!==target)return;
      applyTranslationSnapshot(cached);
      if(!cached.needed){
        toast(translationNotNeededNotice(cached),"info");
      }else if(cached.translating){
        // 作业已在后台运行（另一个标签页启动过 / 页面重开）：直接接管轮询并给出开始提示。
        toast("正在翻译字幕…","info");
        if(translateState.on)startTranslationPoll(vid);
        else suspendTranslationPoll();
      }else if(translateState.items&&Object.keys(translateState.items).length){
        toast("已加载本机缓存译文","info");
      }else{
        await startTranslation(vid,false);
      }
    }catch(e){
      if(current===vid&&translateState.vid===vid&&translateState.target===target){
        translateState.error=e.message||"未知错误";
        syncTranslateBusy();
        toast("字幕翻译失败："+translateState.error,"warn");
      }
    }
    if(current===vid&&translateState.vid===vid&&translateState.target===target)translateRefresh();
  }
  // 两个开关只在当次生效，不写入本地存储；下次打开任务按设置里的默认开关恢复
  const applyTranslate=async on=>{
    translateState.on=on;if(on)subsState.on=true;syncToggles();
    if(on)await ensureTranslation();
    else if(translateState.translating||translateState.pollTimer)suspendTranslationPoll();
    if(typeof renderPane==="function")renderPane();
    renderSubs();
  };
  const applySubs=on=>{
    subsState.on=on;syncToggles();renderSubs();
  };
  playerTogglesApply=async()=>{
    syncToggles();
    if(translateState.on)await ensureTranslation();
    if(typeof renderPane==="function")renderPane();
    renderSubs();
  };
  // 设置面板保存后：开关保持用户当次选择，只把新外观/新目标语言刷到当前视图。
  playerSettingsApply=async opts=>{
    const o=opts||{};
    if(o.translation&&translateState.on)await ensureTranslation();
    if(o.translation&&typeof renderPane==="function")renderPane();
    if(subsState.on){ subsKey=""; renderSubs(); }
  };
  if(transBtn)transBtn.onclick=()=>applyTranslate(!translateState.on);
  if(subsBtn)subsBtn.onclick=()=>applySubs(!subsState.on);
  if(fsBtn)fsBtn.onclick=()=>{
    try{
      if(document.fullscreenElement)document.exitFullscreen();
      else if(wrap.requestFullscreen)wrap.requestFullscreen();
      else toast("当前浏览器不支持全屏","warn");
    }catch(e){ toast("无法进入全屏："+(e.message||"未知错误"),"warn"); }
  };
  document.addEventListener("fullscreenchange",()=>{ if(fsBtn)fsBtn.setAttribute("aria-label",document.fullscreenElement?"退出全屏":"全屏"); });
  // 画面尺寸/全屏/跳转变化：先刷新必要的字幕内容，再重算位置、字号与滚动。
  // 内容键未变时不重建 DOM，避免丢失已测宽度导致滚动中断。
  const relayout=()=>{
    renderSubs();
    if(subs.hidden)return;
    const media=ctx.media();
    if(media)layoutSubs(media);
    syncSubsScroll();
  };
  if(typeof ResizeObserver==="function"){ try{ new ResizeObserver(relayout).observe(wrap); }catch(e){} }
  document.addEventListener("fullscreenchange",()=>{ relayout(); setTimeout(relayout,60); },true);
  document.addEventListener("loadedmetadata",()=>{ setTimeout(relayout,0); },true);
  // 时间更新时刷新悬浮字幕；播放 / 暂停时显示或隐藏
  const hook=()=>renderSubs();
  document.addEventListener("timeupdate",hook,true);
  document.addEventListener("play",hook,true);
  document.addEventListener("pause",hook,true);
  // 跳转后重新测量位置/字号，预览与全屏在 seek 时也按当前状态重算。
  document.addEventListener("seeked",relayout,true);
  // 章节标记：悬停复用全局提示浮层 #hintTooltip（与说明图标同一个组件、同一套出现与消失逻辑）
  const enter=el=>{
    if(hintTipTrigger&&hintTipTrigger!==el){ hintTipPinned=false; hintTipTrigger.classList.remove("tip-open"); }
    showHintTip(el);
  };
  const leave=el=>{ if(hintTipTrigger===el&&!hintTipPinned&&!hintTipFocused)hideHintTip(); };
  let activeSegEl=null;
  pb.addEventListener("mouseover",e=>{
    const seg=e.target.closest&&e.target.closest(".pb-seg");
    if(!seg||seg===activeSegEl)return;
    if(activeSegEl)leave(activeSegEl);
    activeSegEl=seg;enter(seg);
  });
  pb.addEventListener("mouseleave",()=>{ if(activeSegEl){ leave(activeSegEl); activeSegEl=null; } });
  pb.addEventListener("focusin",e=>{
    const seg=e.target.closest&&e.target.closest(".pb-seg");
    if(seg&&seg!==hintTipTrigger){ hintTipFocused=true; enter(seg); }
  });
  pb.addEventListener("focusout",e=>{
    const seg=e.target.closest&&e.target.closest(".pb-seg");
    if(seg){ hintTipFocused=false; if(hintTipTrigger===seg&&!hintTipPinned)hideHintTip(); }
  });
  // 点击 / 键盘触发：跳转到章节起点；跳转期间浮层隐藏、标记短暂高亮
  const jump=el=>{
    const m=ctx.media();const t=Number(el.dataset.t)||0;
    if(!m||!Number(m.duration))return;
    hintTipPinned=false;hintTipFocused=false;hideHintTip();
    m.currentTime=Math.min(t,Math.max(0,Number(m.duration)-0.05));
    el.classList.remove("jumping");void el.offsetWidth;el.classList.add("jumping");
    el.addEventListener("animationend",()=>el.classList.remove("jumping"),{once:true});
  };
  pb.addEventListener("click",e=>{
    const seg=e.target.closest&&e.target.closest(".pb-seg");
    if(!seg)return;
    e.stopPropagation();
    jump(seg);
  });
  pb.addEventListener("keydown",e=>{
    const seg=e.target.closest&&e.target.closest(".pb-seg");
    if(!seg)return;
    if(e.key==="Enter"||e.key===" "){ e.preventDefault(); jump(seg); }
  });
  // 章节来源变化：总结加载完成后重新渲染
  const refresh=()=>{ chapterState.duration=Number(ctx.media()&&ctx.media().duration)||chapterState.duration; renderChapters(); };
  if(typeof ResizeObserver==="function"){ try{ new ResizeObserver(()=>{ chapterState.duration=Number(ctx.media()&&ctx.media().duration)||chapterState.duration; renderChapters(); }).observe(pb); }catch(e){} }
  document.addEventListener("loadedmetadata",()=>{ chapterState.duration=Number(ctx.media()&&ctx.media().duration)||0; refresh(); },true);
  const origRender=typeof renderSummary==="function"?renderSummary:null;
  if(origRender){ renderSummary=function(animate){ origRender(animate); refresh(); }; }
  refresh();
}

function stepPlaybackRate(direction){
  const player=$("#player"); if(!player)return;
  const currentRate=Number(player.playbackRate)||1;
  let index=PLAY_RATES.indexOf(currentRate);
  if(index<0)index=1;
  index=Math.max(0,Math.min(PLAY_RATES.length-1,index+direction));
  player.playbackRate=PLAY_RATES[index];
  const chip=$("#rateChip");
  if(chip){ chip.hidden=false; chip.textContent=`${PLAY_RATES[index]}×`; }
  toast(`播放速度 ${PLAY_RATES[index]}×`,"ok");
}
function jumpAdjacentSegment(direction){
  const player=$("#player"); if(!player)return;
  if(!data||!Array.isArray(data.segments)||!data.segments.length)return;
  let index=activeSegmentIndex(player);
  if(index<0){
    const time=Number(player.currentTime)||0;
    index=0;
    data.segments.forEach((segment,i)=>{ if(Number(segment.start)<=time)index=i; });
  }
  const next=Math.max(0,Math.min(data.segments.length-1,index+direction));
  seek(Number(data.segments[next].start)||0);
}
function toggleMedia(el){
  if(!el)return;
  if(el.paused)el.play().catch(()=>{}); else el.pause();
}
function onGlobalShortcut(e){
  if(!e||!e.key)return;
  const key=e.key;
  if(key==="Escape"){
    const openPicker=["#douyinCard","#biliCard"].map(s=>$(s)).find(el=>el&&el.open);
    if(openPicker){ openPicker.open=false; return; }
  }
  if((e.ctrlKey||e.metaKey)&&String(key).toLowerCase()==="k"){
    if(anyDialogOpen())return;
    e.preventDefault(); openGlobalSearch(""); return;
  }
  if(isInteractiveTarget(e.target))return;
  if(anyDialogOpen()||!current)return;
  // 图片/混合素材：左右键翻页；纯视频任务继续走下方 5 秒 seek
  if((key==="ArrowLeft"||key==="ArrowRight")&&carouselActive()){
    e.preventDefault();
    carouselStep(key==="ArrowRight"?1:-1);
    return;
  }
  if(key===" "||key==="Spacebar"){
    e.preventDefault();
    if(carouselActive()){
      const slide=activeCarouselSlide();
      if(slide&&slide.type==="video"){ toggleMedia($("#player")); }
      else if(slide&&slide.type==="live"){
        const motion=document.querySelector(
          `#playerTrack .carousel-slide[data-slide-index="${carouselState.index}"] .carousel-motion`);
        toggleMedia(motion);
      }
      return;   // 静态图页：不播放隐藏的主视频
    }
    const player=$("#player");
    if(player&&player.src)toggleMedia(player);
    return;
  }
  if(key==="ArrowLeft"){
    e.preventDefault();
    const player=$("#player");
    if(player&&player.src)seek(Math.max(0,Number(player.currentTime||0)-5));
    return;
  }
  if(key==="ArrowRight"){
    e.preventDefault();
    const player=$("#player");
    if(player&&player.src)seek(Number(player.currentTime||0)+5);
    return;
  }
  if(key==="j"||key==="J"){ e.preventDefault(); jumpAdjacentSegment(-1); return; }
  if(key==="k"||key==="K"){ e.preventDefault(); jumpAdjacentSegment(1); return; }
  if(key==="["){ e.preventDefault(); stepPlaybackRate(-1); return; }
  if(key==="]"){ e.preventDefault(); stepPlaybackRate(1); return; }
}

/* ---- 批量导入 / 分 P 合集弹窗 ---- */
function renderLastDir(){
  const el=$("#batchLastDir"); if(!el)return;
  el.textContent=lastLocalDir?`上次目录：${lastLocalDir}`:"";
}
function batchLines(){
  const area=$("#batchUrls");
  return (area?area.value:"").split(/\r?\n/).map(line=>line.trim()).filter(Boolean);
}
function appendBatchLines(lines){
  const merged=batchLines();
  (lines||[]).forEach(line=>{ if(line&&!merged.includes(line))merged.push(line); });
  const area=$("#batchUrls"); if(area)area.value=merged.join("\n");
}
// 只接受真正的本机路径；绝不把 file.name 冒充成路径
function localPathValue(value){
  const text=String(value===undefined||value===null?"":value).trim();
  if(!text)return "";
  return /^(?:[A-Za-z]:[\\/]|\\\\|\/)/.test(text)?text:"";
}
function desktopBridgePath(file){
  const direct=localPathValue(file&&file.path);
  if(direct)return direct;
  const bridges=[];
  try{
    if(typeof window!=="undefined")
      bridges.push(window.desktopBridge,window.electronAPI,window.webUtils,
        window.pywebview&&window.pywebview.api);
  }catch(e){}
  for(const bridge of bridges){
    if(!bridge)continue;
    for(const method of ["getPathForFile","getFilePath","pathForFile"]){
      if(typeof bridge[method]!=="function")continue;
      try{
        const result=bridge[method](file);
        if(result&&typeof result.then!=="function"){
          const path=localPathValue(result);
          if(path)return path;
        }
      }catch(e){}
    }
  }
  return "";
}
const LOCAL_FILE_BATCH_MAX=50;
function capLocalFileBatch(list){
  const all=Array.from(list||[]);
  if(all.length<=LOCAL_FILE_BATCH_MAX)return all;
  toast(`单次最多 ${LOCAL_FILE_BATCH_MAX} 个本地文件，已忽略多出的 ${all.length-LOCAL_FILE_BATCH_MAX} 个；请分批添加`,"warn");
  return all.slice(0,LOCAL_FILE_BATCH_MAX);
}
function uploadedPath(payload){
  if(typeof payload==="string")return localPathValue(payload);
  if(!payload||typeof payload!=="object")return "";
  const pick=row=>row&&typeof row==="object"
    ? (row.path||row.file_path||row.local_path||row.saved_path||row.absolute_path)
    : row;
  const candidates=[pick(payload),payload.file&&pick(payload.file),
    Array.isArray(payload.items)&&pick(payload.items[0]),
    Array.isArray(payload.files)&&pick(payload.files[0])];
  for(const candidate of candidates){
    const path=localPathValue(candidate);
    if(path)return path;
  }
  return "";
}
function resetUploadStatus(){
  const box=$("#uploadStatus");
  if(box)box.innerHTML="";
}
function appendUploadRow(name,state,text){
  const box=$("#uploadStatus"); if(!box)return null;
  const row=document.createElement("div");
  row.className=`upload-row${state?" "+state:""}`;
  row.textContent=`${name}：${text}`;
  box.appendChild(row);
  return row;
}
function updateUploadRow(row,state,text){
  if(!row)return;
  row.className=`upload-row${state?" "+state:""}`;
  row.textContent=`${row.dataset.name||""}：${text}`;
}
async function uploadLocalFile(file){
  const name=(file&&file.name)||"本地文件";
  const response=await fetch(`/api/uploads?filename=${encodeURIComponent(name)}`,{
    method:"POST",
    headers:withAppToken({"Content-Type":"application/octet-stream","Accept":"application/json"}),
    body:file
  });
  if(!response.ok)throw await responseError(response);
  let payload=null;
  try{ payload=await response.json(); }catch(e){ payload=null; }
  const path=uploadedPath(payload);
  if(!path)throw new Error("上传接口未返回本机真实路径");
  return path;
}
// 拖拽/选择本地文件：桌面桥接直接拿绝对路径，浏览器环境经后端落盘后取回真实路径
async function addLocalFiles(files,opts={}){
  const list=capLocalFileBatch(files);
  if(!list.length)return [];
  const rows=list.map((file,index)=>{
    const row=appendUploadRow((file&&file.name)||`文件 ${index+1}`,"pending","等待处理");
    if(row)row.dataset.name=(file&&file.name)||`文件 ${index+1}`;
    return row;
  });
  const paths=[];
  for(let index=0;index<list.length;index++){
    const file=list[index], row=rows[index];
    const name=(file&&file.name)||`文件 ${index+1}`;
    const desktopPath=desktopBridgePath(file);
    if(desktopPath){
      updateUploadRow(row,"ok","已读取本机路径");
      paths.push(desktopPath);
      continue;
    }
    updateUploadRow(row,"busy","正在上传到本机…");
    try{
      const path=await uploadLocalFile(file);
      updateUploadRow(row,"ok","已上传并取得本机路径");
      paths.push(path);
    }catch(e){
      updateUploadRow(row,"error","上传失败："+(e.message||"未知错误"));
    }
  }
  if(paths.length){
    if(opts.append!==false)appendBatchLines(paths);
    if(opts.remember!==false)await rememberLocalDir(paths);
  }
  return paths;
}
function nativeFilePicker(){
  try{
    const api=typeof window!=="undefined"&&window.pywebview&&window.pywebview.api;
    return api&&typeof api.pick_media_files==="function"?api:null;
  }catch(e){ return null; }
}
// WebView2 桌面桥接可用时用系统对话框拿绝对路径；没有桥接才打开浏览器文件选择
async function pickLocalFiles(){
  const picker=nativeFilePicker();
  if(picker){
    try{
      const selected=await picker.pick_media_files();
      const list=typeof selected==="string"?[selected]:Array.from(selected||[]);
      const paths=capLocalFileBatch(list.map(localPathValue).filter(Boolean));
      if(!paths.length)return;   // 用户取消：不重复弹浏览器文件框
      resetUploadStatus();
      paths.forEach(path=>{
        const name=String(path).split(/[\\/]/).pop()||path;
        appendUploadRow(name,"ok","已读取本机路径");
      });
      appendBatchLines(paths);
      await rememberLocalDir(paths);
    }catch(e){ toast("本机文件选择失败："+e.message,"warn"); }
    return;
  }
  const input=$("#batchFiles"); if(input)input.click();
}
async function rememberLocalDir(paths){
  if(!paths||!paths.length)return;
  const raw=String(paths[0]);
  const parts=raw.split(/[\\/]/);
  if(parts.length<2)return;
  parts.pop();
  lastLocalDir=parts.join(raw.includes("\\")?"\\":"/");
  renderLastDir();
  try{
    await api("/api/settings",{method:"PUT",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({values:{last_local_dir:lastLocalDir}})});
  }catch(e){}
}
function renderBatchOptionsStrip(){
  const box=$("#batchOptionsStrip"); if(!box)return;
  const opts=taskOptionsFromInputs();
  const enabled=[opts.asr_enabled&&"字幕转写",opts.ocr_enabled&&"画面文字",
    opts.vision_enabled&&"画面语义（云端按帧计费）",opts.diarization_enabled&&"说话人分离"].filter(Boolean);
  const autoSum=$("#setAutoSummary")?$("#setAutoSummary").checked:autoSummaryEnabled;
  const warns=[];
  if(opts.vision_enabled)warns.push("已开启云端画面语义");
  if(autoSum)warns.push("完成后自动调用付费 AI 总结");
  box.className="batch-options-strip"+(warns.length?" warn":"");
  box.textContent=`当前默认处理：${enabled.join(" + ")||"未配置"}${warns.length?` · ⚠ ${warns.join("，")}（可在「设置 → 常规」关闭）`:" · 纯本地处理"}`;
}
function openBatchDialog(prefill){
  const dialog=$("#batchDialog"); if(!dialog)return;
  const area=$("#batchUrls");
  if(prefill&&area&&!area.value.trim())area.value=String(prefill);
  const error=$("#batchError"); if(error)error.textContent="";
  renderLastDir();
  resetUploadStatus();
  renderBatchOptionsStrip();
  if(!dialog.open&&typeof dialog.showModal==="function")dialog.showModal();
  if(area)area.focus();
}
function renderPlaylist(){
  const box=$("#playlistBox"); if(!box)return;
  box.hidden=!playlistItems.length;
  if(!playlistItems.length){ box.innerHTML=""; return; }
  box.innerHTML='<div class="playlist-actions"><label class="playlist-item"><input type="checkbox" id="playlistAll" checked /><span>全选</span></label></div>'
    +playlistItems.map((item,index)=>
      `<label class="playlist-item"><input type="checkbox" class="playlist-check" data-i="${index}" checked /><span>P${Number(item.index)||index+1} · ${esc(item.title||"")}${item.duration?` · ${fmt(item.duration)}`:""}</span></label>`).join("");
  const all=box.querySelector("#playlistAll");
  if(all)all.addEventListener("change",()=>{
    box.querySelectorAll(".playlist-check").forEach(check=>{ check.checked=all.checked; });
  });
}
function checkedPlaylistUrls(){
  const box=$("#playlistBox");
  if(!box||box.hidden)return [];
  const urls=[];
  box.querySelectorAll(".playlist-check").forEach(check=>{
    if(check.checked){
      const item=playlistItems[Number(check.dataset.i)];
      if(item&&item.url)urls.push(item.url);
    }
  });
  return urls;
}
async function parsePlaylist(){
  const url=batchLines()[0]||"";
  const error=$("#batchError");
  if(!url){ if(error)error.textContent="请先粘贴 B 站分 P 或合集链接"; return; }
  const btn=$("#batchPlaylist"); if(btn)btn.disabled=true;
  if(error)error.textContent="";
  try{
    const d=await api("/api/parse/playlist",{method:"POST",
      headers:{"Content-Type":"application/json"},body:JSON.stringify({url})});
    if(!d||!d.is_collection){
      playlistItems=[]; renderPlaylist();
      toast("该链接不是分 P 或合集，可继续按普通链接导入","warn");
      return;
    }
    playlistItems=Array.isArray(d.items)?d.items:[];
    renderPlaylist();
    toast(`已解析 ${playlistItems.length} 个分 P，可勾选后批量导入`,"ok");
  }catch(e){
    if(error)error.textContent="解析失败："+e.message;
    toast("解析分 P / 合集失败："+e.message,"warn");
  }finally{ if(btn)btn.disabled=false; }
}
async function submitBatch(){
  const hasPlaylist=playlistItems.length>0;
  const urls=hasPlaylist?checkedPlaylistUrls():batchLines();
  const error=$("#batchError");
  if(hasPlaylist&&!urls.length){ if(error)error.textContent="请至少勾选一个分 P 再导入"; return; }
  if(!urls.length){ if(error)error.textContent="请至少输入一条链接或选择本地文件"; return; }
  const btn=$("#batchSubmit"); if(btn)btn.disabled=true;
  if(error)error.textContent="";
  try{
    const d=await api("/api/videos/batch",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({urls})});
    const created=Number(d&&d.created)||0;
    const reused=Number(d&&d.reused)||0;
    const failedList=Array.isArray(d&&d.errors)?d.errors:[];
    const failed=failedList.length;
    toast(`批量导入：新建 ${created} · 复用 ${reused} · 失败 ${failed}`,failed?"warn":"ok");
    playlistItems=[]; renderPlaylist();
    await loadList();
    const firstOk=((d&&d.items)||[]).find(item=>item&&item.ok&&item.id);
    if(firstOk)await select(firstOk.id);
    if(failed>0){
      const lines=failedList.slice(0,8).map(item=>{
        if(typeof item==="string")return item;
        const u=String(item&&(item.url||item.source)||"").slice(0,60);
        const m=String(item&&(item.error||item.detail||item.message)||"导入失败");
        return u?`${u}：${m}`:m;
      });
      if(failed>8)lines.push(`…另有 ${failed-8} 条失败`);
      if(error)error.textContent=`部分失败（${failed} 条）：\n`+lines.join("\n");
    }else{
      const dialog=$("#batchDialog");
      if(dialog&&dialog.open)dialog.close();
    }
  }catch(e){
    if(e.status===409)loadSetupWizardState();
    if(error)error.textContent="批量导入失败："+e.message;
    toast("批量导入失败："+e.message,"warn");
  }finally{ if(btn)btn.disabled=false; }
}

/* ---- 二代控件绑定 ---- */
$("#setWeb").addEventListener("change",updateSearchBox);
$("#setSearchTest").onclick=()=>withDisabled("#setSearchTest",async()=>{
  toast("测试中…");
  try{
    const r=await api("/api/settings/test-search",{method:"POST",
      headers:{"Content-Type":"application/json"},body:JSON.stringify({values:searchDraft()})});
    if(r.ok) toast("搜索 API 可用："+(r.provider||$("#setSearchProvider").value),"ok");
    else toast("搜索 API 不可用："+(r.error||"请检查服务商与密钥"),"warn");
  }catch(e){ toast("搜索 API 测试失败："+e.message,"warn"); }
});
$("#setSearchKeyClear").onclick=e=>runWithTrustConfirm(e,"清除搜索 API 密钥","清除后将移除已保存的搜索 API Key（保留你的其他未保存设置）。","清除密钥",
  ()=>clearSecretField("search_api_key","#setSearchKey","搜索 API 密钥"));
$("#envRefresh").onclick=()=>{
  loadEnvironment(); loadStorage(); loadDiarizationStatus(); loadLocalWhisperStatus();
  loadDouyinStatus(true); loadDouyinBrowserStatus(true);
  loadBiliStatus(true); loadCliUpdates(true);
  toast("正在重新检测运行环境…");
};
$("#storageCleanup").onclick=e=>runWithTrustConfirm(
  e,"清理本地缓存","将删除所有已完成任务的原视频、音频与抽帧文件（字幕、OCR 文字与 AI 总结会完整保留），此操作不可恢复。","确认清理",
  cleanupStorage);
if($("#whisperDownload"))$("#whisperDownload").onclick=downloadLocalWhisperModel;
if($("#whisperCancel"))$("#whisperCancel").onclick=cancelLocalWhisperModel;
$("#setupWizardReopen").onclick=reopenSetupWizard;
$("#setupConfirmPrivacy").addEventListener("change",syncSetupConfirmButton);
$("#setupConfirmCopyright").addEventListener("change",syncSetupConfirmButton);
$("#setupConfirmSubmit").onclick=confirmSetupWizard;
$("#setupConfirmDialog").addEventListener("cancel",e=>e.preventDefault());
$("#diaDownload").onclick=downloadDiarizationModels;
$("#appUpdateCheck").onclick=()=>loadAppUpdate(true);
$("#appUpdateDownload").onclick=downloadAppUpdate;
$("#termsEditor").addEventListener("toggle",()=>{
  if($("#termsEditor").open&&!termsLoaded)loadTerms();
});
$("#termsSave").onclick=saveTerms;
$("#sumViewSummary").onclick=()=>setSumView("summary");
$("#sumViewQa").onclick=()=>setSumView("qa");
if($("#exportBtn")){
  $("#exportBtn").onclick=()=>{
    if($("#exportBtn").disabled)return;
    setExportMenuOpen(!exportMenuOpen);
  };
  $("#exportBtn").addEventListener("mouseenter",cancelExportHoverClose);
  $("#exportBtn").addEventListener("mouseleave",e=>{
    const menu=exportMenuEl();
    if(e&&e.relatedTarget&&menu&&menu.contains(e.relatedTarget)){
      cancelExportHoverClose();
      return;
    }
    scheduleExportHoverClose();
  });
  $("#exportBtn").addEventListener("keydown",e=>{
    if(e.key!=="ArrowDown"&&e.key!=="ArrowUp")return;
    if($("#exportBtn").disabled)return;
    e.preventDefault();
    if(!exportMenuOpen)setExportMenuOpen(true,{last:e.key==="ArrowUp"});
    else exportMenuKeydown(e);
  });
}
if($("#exportMenu")){
  $("#exportMenu").addEventListener("mouseenter",cancelExportHoverClose);
  $("#exportMenu").addEventListener("mouseleave",e=>{
    const trigger=$("#exportBtn");
    if(e&&e.relatedTarget&&trigger&&trigger.contains(e.relatedTarget)){
      cancelExportHoverClose();
      return;
    }
    scheduleExportHoverClose();
  });
  $("#exportMenu").addEventListener("keydown",exportMenuKeydown);
  $("#exportMenu").addEventListener("click",exportMenuClick);
}
// 点击菜单/按钮之外收起；不抢焦点，Tab 仍可正常离开菜单
document.addEventListener("click",e=>{
  if(!exportMenuOpen)return;
  const menu=exportMenuEl(), trigger=$("#exportBtn");
  if(menu&&menu.contains(e.target))return;
  if(trigger&&trigger.contains(e.target))return;
  closeExportMenu(false);
});
$("#qaForm").addEventListener("submit",e=>{e.preventDefault();submitQa();});
$("#qaClear").onclick=e=>runWithTrustConfirm(
  e,"清空追问记录","将永久清空当前视频的全部追问对话记录，此操作不可恢复。","确认清空",clearQa);
async function copyTextToClipboard(text, label){
  const str=String(text||"").trim();
  if(!str){ toast(`暂无可复制的${label||"内容"}`,"warn"); return; }
  try{
    if(navigator&&navigator.clipboard&&typeof navigator.clipboard.writeText==="function"){
      await navigator.clipboard.writeText(str);
      toast(`已复制${label||"内容"}`,"ok");
      return;
    }
  }catch(e){}
  try{
    const ta=document.createElement("textarea");
    ta.value=str; ta.style.position="fixed"; ta.style.opacity="0";
    document.body.appendChild(ta); ta.select();
    document.execCommand("copy"); document.body.removeChild(ta);
    toast(`已复制${label||"内容"}`,"ok");
  }catch(e){ toast("复制失败，请手动选中复制","warn"); }
}
if($("#copyPaneBtn"))$("#copyPaneBtn").onclick=()=>{
  if(!data){ toast("请先选择一个任务","warn"); return; }
  if(tab==="asr"){
    const lines=(data.segments||[]).map(s=>`[${fmt(s.start)}] ${s.speaker!=null?speakerLabel(s.speaker)+"：":""}${s.text||""}`);
    copyTextToClipboard(lines.join("\n"),"字幕正文");
  }else if(tab==="ocr"){
    const effScope=(carouselActive()&&visualScopeAll)?{kind:"all",key:"all"}:carouselScope();
    const items=visualFilterMode==="fused"?fusedTimeline(effScope):visualTimeline().filter(it=>visualInCurrentScope(it,effScope)&&(visualFilterMode==="all"||it._kind===visualFilterMode));
    const lines=items.map(b=>`[${b.start!=null?fmt(b.start):(b.source_label||"—")}] ${b.text||""}${b.verbatim?`（原文：${b.verbatim}）`:""}`);
    copyTextToClipboard(lines.join("\n"),"画面内容");
  }else{
    const lines=(data.llm_entities||[]).map(e=>`${label(e.type)}：${e.name||e.value||""}`);
    copyTextToClipboard(lines.join("\n"),"关键实体");
  }
};
if($("#copySummaryBtn"))$("#copySummaryBtn").onclick=()=>{
  if(!summary||!summary.overview){ toast("暂无可复制的 AI 总结","warn"); return; }
  const out=[summary.overview];
  if(summary.chapters?.length)out.push("\n## 章节速览\n"+summary.chapters.map(c=>`- [${fmt(c.t||0)}] ${c.title||""}：${c.summary||""}`).join("\n"));
  if(summary.highlights?.length)out.push("\n## 要点速览\n"+summary.highlights.map(h=>{const o=typeof h==="string"?{text:h,t:0}:h;return `- [${fmt(o.t||0)}] ${o.text||""}`;}).join("\n"));
  if(summary.takeaways?.length)out.push("\n## 结论与行动项\n"+summary.takeaways.map(t=>`- ${t}`).join("\n"));
  copyTextToClipboard(out.join("\n"),"AI 总结");
};
if($("#visualFilterBar"))$("#visualFilterBar").addEventListener("click",e=>{
  const btn=e.target&&e.target.closest?e.target.closest(".vf-pill"):null;
  if(!btn)return;
  if(btn.id==="visualScopeToggle"){
    visualScopeAll=!visualScopeAll;
    renderVisualView();
    return;
  }
  if(btn.id==="visualExpandAllBtn"){
    visualExpandAll=!visualExpandAll;
    if(!visualExpandAll) visualExpandedKeys.clear();
    renderVisualView();
    return;
  }
  visualFilterMode=btn.dataset.vf||"ocr";
  visualFilterManual=true;
  lastActiveIdx=null;
  renderVisualView();
  if(!searchActive) syncPlaybackFollow({forceScroll:true});
});
$("#pane").addEventListener("click",e=>{
  const expBtn=e.target&&e.target.closest?e.target.closest(".visual-expand-btn"):null;
  if(expBtn){
    e.stopPropagation();
    const key=expBtn.dataset.expandKey;
    if(key){
      if(visualExpandedKeys.has(key)) visualExpandedKeys.delete(key);
      else visualExpandedKeys.add(key);
      renderVisualView();
    }
    return;
  }
  const spk=e.target&&e.target.closest?e.target.closest(".spk[data-speaker-id]"):null;
  if(!spk)return;
  e.stopPropagation();
  openRenameDialog(spk.dataset.speakerId);
});
// 抖音/B站选片下拉面板：点击外部关闭 + 自动对齐防左侧溢出视口（模态框内点击不关闭）
document.addEventListener("click",e=>{
  if(e.target&&e.target.closest&&e.target.closest("dialog"))return;
  ["#douyinCard","#biliCard"].forEach(sel=>{
    const card=$(sel);
    if(card&&card.open&&!card.contains(e.target)) card.open=false;
  });
});
["#douyinCard","#biliCard"].forEach(sel=>{
  const card=$(sel); if(!card)return;
  card.addEventListener("toggle",()=>{
    if(!card.open)return;
    const panel=card.querySelector(".douyin-panel");
    if(!panel||typeof card.getBoundingClientRect!=="function")return;
    const rect=card.getBoundingClientRect();
    panel.classList.toggle("align-left",rect.right<430);
  });
});
$("#qaCancel").onclick=cancelQa;
$("#qaRetry").onclick=()=>{
  const input=$("#qaInput");
  if(input&&!input.value.trim()&&qaLastQuestion)input.value=qaLastQuestion;
  hideQaStatus();
  submitQa();
};
$("#qaClearStatus").onclick=clearQaStatus;
$("#qaBody").addEventListener("click",e=>{
  const copyBtn=e.target&&e.target.closest?e.target.closest("[data-qa-copy]"):null;
  if(copyBtn){
    const msg=qaMessages[Number(copyBtn.dataset.qaCopy)];
    copyTextToClipboard(msg&&msg.content,"AI 回答");
    return;
  }
  const imageTarget=e.target&&e.target.closest?e.target.closest(".qa-image-cite"):null;
  if(imageTarget){ selectAsset(imageTarget.dataset.assetIndex); return; }
  const target=e.target&&e.target.closest?e.target.closest(".qa-cite"):null;
  if(target)seek(Number(target.dataset.t)||0);
});
$("#qaInput").addEventListener("keydown",e=>{
  if(isImeEnter(e))return;
  if(e.key==="Enter"){ e.preventDefault(); submitQa(); }
});
$("#globalSearchBtn").onclick=()=>openGlobalSearch("");
$("#globalSearchForm").addEventListener("submit",e=>{e.preventDefault();runGlobalSearch();});
$("#globalSearchInput").addEventListener("keydown",e=>{
  if(isImeEnter(e))return;
  if(e.key==="Enter"){ e.preventDefault(); runGlobalSearch(); }
});
$("#globalSearchClose").onclick=()=>{
  const dialog=$("#globalSearchDialog"); if(dialog&&dialog.open)dialog.close();
};
$("#globalSearchScope").addEventListener("change",()=>{
  if(($("#globalSearchInput").value||"").trim())runGlobalSearch();
});
$("#batchBtn").onclick=()=>openBatchDialog($("#url").value.trim());
$("#batchForm").addEventListener("submit",e=>{e.preventDefault();submitBatch();});
$("#batchCancel").onclick=()=>{
  playlistItems=[]; renderPlaylist();
  const dialog=$("#batchDialog"); if(dialog&&dialog.open)dialog.close();
};
$("#batchPick").onclick=pickLocalFiles;
$("#batchFiles").addEventListener("change",async()=>{
  const input=$("#batchFiles");
  const files=input.files?Array.from(input.files):[];
  await addLocalFiles(files);
});
$("#batchPlaylist").onclick=parsePlaylist;
$("#batchDrop").addEventListener("dragover",e=>{
  e.preventDefault();
  $("#batchDrop").classList.add("drag");
});
$("#batchDrop").addEventListener("dragleave",()=>$("#batchDrop").classList.remove("drag"));
$("#batchDrop").addEventListener("drop",async e=>{
  e.preventDefault();
  $("#batchDrop").classList.remove("drag");
  const files=e.dataTransfer&&e.dataTransfer.files?Array.from(e.dataTransfer.files):[];
  await addLocalFiles(files);
});
// 顶部输入框也接受拖拽：单文件直接填入真实路径，多文件转交批量导入并逐项反馈
(function bindHeaderDrop(){
  const input=$("#url"); if(!input)return;
  input.addEventListener("dragover",e=>{
    if(!(e.dataTransfer&&e.dataTransfer.files&&e.dataTransfer.files.length))return;
    e.preventDefault(); input.classList.add("drag");
  });
  input.addEventListener("dragleave",()=>input.classList.remove("drag"));
  input.addEventListener("drop",async e=>{
    if(!(e.dataTransfer&&e.dataTransfer.files&&e.dataTransfer.files.length))return;
    e.preventDefault(); input.classList.remove("drag");
    const files=Array.from(e.dataTransfer.files);
    if(files.length===1){
      const paths=await addLocalFiles(files,{remember:true,append:false});
      if(paths[0]){ input.value=paths[0]; toast("已读取本地文件路径，可点击导入","ok"); }
      else toast("本地文件读取失败，请使用批量导入查看逐项原因","warn");
      return;
    }
    openBatchDialog();
    await addLocalFiles(files);
  });
})();

/* ---- 播放器帧预览错误兜底（CSP：不使用内联 onerror） ---- */
if($("#framePreviewImg")){
  $("#framePreviewImg").addEventListener("error",()=>hideFramePreview());
}
document.addEventListener("keydown",onGlobalShortcut);

/* ---- 素材翻页与简介控件 ---- */
if($("#carouselPrev"))$("#carouselPrev").onclick=()=>carouselStep(-1);
if($("#carouselNext"))$("#carouselNext").onclick=()=>carouselStep(1);
if($("#carouselDots"))$("#carouselDots").addEventListener("click",e=>{
  const button=e.target&&e.target.closest?e.target.closest("[data-dot-index]"):null;
  if(button)carouselGo(Number(button.dataset.dotIndex)||0);
});
if($("#playerTrack")){
  const track=$("#playerTrack");
  const syncFromScroll=()=>{
    if(!carouselActive())return;
    if(!carouselState.programmatic){
      const index=carouselIndexFromScroll();
      if(index!==carouselState.pendingIndex){
        carouselState.index=index;
        carouselState.pendingIndex=index;
        syncCarouselUi();
      }
    }
    armCarouselSettleTimer();
  };
  const settleFromScroll=()=>{
    if(!carouselActive())return;
    const target=carouselState.programmatic
      ?carouselState.pendingIndex:carouselIndexFromScroll();
    if(target===null||target===undefined)return;
    if(carouselAtTarget(target))settleCarouselAt(target,{activate:true});
  };
  track.addEventListener("scroll",syncFromScroll,{passive:true});
  track.addEventListener("scrollend",settleFromScroll);
  // 原生 scroll snap 事件提供 pending/settled 两阶段；不支持时由 scroll + 去抖兜底。
  track.addEventListener("scrollsnapchanging",e=>{
    if(!carouselActive()||carouselState.programmatic)return;
    const slide=e&&e.snapTargetInline;
    const index=slide&&slide.dataset?Number(slide.dataset.slideIndex):NaN;
    if(Number.isFinite(index)){
      carouselState.index=index;
      carouselState.pendingIndex=index;
      syncCarouselUi();
    }
  });
  track.addEventListener("scrollsnapchange",settleFromScroll);
}
if($("#videoDescriptionToggle"))$("#videoDescriptionToggle").onclick=toggleDescription;
if($("#mediaLightboxClose"))$("#mediaLightboxClose").onclick=()=>closeMediaLightbox();
if($("#mediaLightboxPrev"))$("#mediaLightboxPrev").onclick=()=>lightboxStep(-1);
if($("#mediaLightboxNext"))$("#mediaLightboxNext").onclick=()=>lightboxStep(1);
if($("#mediaLightbox")){
  const box=$("#mediaLightbox");
  box.addEventListener("click",e=>{
    if(e&&e.target===box)closeMediaLightbox();
  });
  box.addEventListener("cancel",e=>{
    if(e&&e.preventDefault)e.preventDefault();
    closeMediaLightbox();
  });
}
document.addEventListener("keydown",mediaLightboxKeydown);
if($("#playerRetry"))$("#playerRetry").onclick=retryMainVideo;

/* ---- 全局退出事件：服务关闭时停止所有轮询/重连，并替换为固定终态页 ---- */
const APP_EVENTS_URL="/api/app/events";
const APP_SHUTDOWN_TITLE="视频信息提取台已退出";
const APP_SHUTDOWN_TEXT="服务已停止，可手动关闭此标签页。";
let appEvents=null, appShutdown=false;
function stopAllAppActivity(){
  selectSeq++; summarySeq++; roundSeq++; listSeq++;
  streamOn=false;
  closeStream();
  if(timer){clearInterval(timer);timer=null;}
  stopIdlePoll();
  stopSummaryWatch();
  stopSubsRaf();
  if(diaTimer){clearInterval(diaTimer);diaTimer=null;}
  stopTranslationPoll();
  translateState.translating=false; translateState.progress=null; translateState.pendingPoll=false;
  if(entityLinkState.timer){clearInterval(entityLinkState.timer);entityLinkState.timer=null;}
  accountCancelAll();
  accountInstallStopAll();
  cliJobCancelAll();
  douyinImportSeq++; douyinImporting=false;
  biliImportSeq++; biliImporting=false;
  if(reconnectTimer){clearTimeout(reconnectTimer);reconnectTimer=null;}
  if(toastTimer){clearTimeout(toastTimer);toastTimer=null;}
  if(searchTimer){clearTimeout(searchTimer);searchTimer=null;}
  if(taskFilterTimer){clearTimeout(taskFilterTimer);taskFilterTimer=null;}
  if(carouselState.settleTimer){clearTimeout(carouselState.settleTimer);carouselState.settleTimer=null;}
  if(summaryAbort){ try{summaryAbort.abort();}catch(e){} summaryAbort=null; }
  if(appEvents){ try{appEvents.close();}catch(e){} appEvents=null; }
}
function paintShutdownTerminal(){
  document.title=APP_SHUTDOWN_TITLE;
  const page=document.createElement("main");
  page.className="shutdown-page";
  page.setAttribute("role","status");
  const title=document.createElement("h1");
  title.textContent=APP_SHUTDOWN_TITLE;
  const text=document.createElement("p");
  text.textContent=APP_SHUTDOWN_TEXT;
  page.appendChild(title);
  page.appendChild(text);
  const body=document.body;
  body.innerHTML="";
  body.appendChild(page);
}
function enterAppShutdown(reason){
  if(appShutdown)return;
  appShutdown=true;
  stopAllAppActivity();
  try{console.info("[app_shutdown]",String(reason||"").slice(0,120));}catch(e){}
  paintShutdownTerminal();
  try{ if(typeof window!=="undefined"&&typeof window.close==="function")window.close(); }catch(e){}
}
function openAppEvents(){
  if(appShutdown||typeof EventSource==="undefined"||appEvents)return;
  const source=new EventSource(appTokenUrl(APP_EVENTS_URL));
  appEvents=source;
  source.addEventListener("app_shutdown",evt=>{
    if(appShutdown||source!==appEvents)return;
    let reason="";
    try{
      const data=JSON.parse((evt&&evt.data)||"{}");
      reason=data&&data.reason?String(data.reason):"";
    }catch(e){}
    enterAppShutdown(reason);
  });
}
const appPageEvents=(typeof window!=="undefined"&&typeof window.addEventListener==="function")
  ?window:document;
appPageEvents.addEventListener("pageshow",()=>{ if(appShutdown)paintShutdownTerminal(); });
openAppEvents();

syncExportControls();
renderSearchProviderOptions();
setSumView("summary");
loadSetupWizardState();
loadList(); loadSettings(); loadDouyinStatus(); loadDouyinBrowserStatus();
loadBiliStatus(); loadCliUpdates();
