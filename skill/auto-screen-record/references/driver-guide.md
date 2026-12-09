# 演示驱动编写指南（通用 · 现写）

具体项目的演示驱动由 agent 现写。目标：**首次正式录制即校准质量**。遵循 Discover→Rehearse→Record。

## 一、Discover 探测（写驱动前必做）
- Web：用 CDP/Playwright 读目标页，dump 可交互元素与**真实选择器**：
  `Array.from(document.querySelectorAll("button,a,input,select,[role=button]")).map(e=>({tag:e.tagName,id:e.id,role:e.getAttribute("role"),text:(e.innerText||"").trim().slice(0,30),testid:e.getAttribute("data-testid")}))`
- 桌面：用 uia.controls(win) dump 控件 name/type/AutomationId。
- 读软件真实状态（任务列表/总结是否就绪/设置），确定演示对象；动态对象运行时取，不写死 ID。
- 选择器优先级：**稳定 id / role+名称 / 可见文本 / data-testid**，脆弱 CSS/nth-child 兜底。全部来自实测。

## 二、驱动骨架（通用模板，按项目填操作序列）
```python
# -*- coding: utf-8 -*-
import argparse, json, os, sys, threading, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import win as W, ctl as C, cdp   # 桌面场景改用 uia

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--log",required=True); ap.add_argument("--result",default="")
    ap.add_argument("--hwnd",type=int,required=True)
    ap.add_argument("--target-file",default=os.path.join(os.environ.get("SCREENREC_LOG_DIR") or os.getcwd(),"drv_target.json"))
    ap.add_argument("--port",type=int,default=9222)
    ap.add_argument("--dry",action="store_true")   # 排练：不触发付费/破坏性操作
    a=ap.parse_args()
    log=C.CursorLog(a.log); c=C.Ctl(log); check,done=C.result_writer(a.result)
    # 实时进度日志（录制中可监控）
    _prog=os.path.join(os.path.dirname(os.path.abspath(a.result)),"drv_progress.log")
    try: open(_prog,"w",encoding="utf-8").close()
    except Exception: pass
    _oc=check
    def check(name,ok,detail=""):
        _oc(name,ok,detail)
        try:
            with open(_prog,"a",encoding="utf-8") as f: f.write("%d %s ok=%s %s\n"%(int(time.time()*1000),name,ok,str(detail)[:50]))
        except Exception: pass
    stop_ev=threading.Event()
    def set_target(h,pids):
        if a.target_file:
            with open(a.target_file,"w",encoding="utf-8") as f: json.dump({"hwnd":int(h),"pids":[int(p) for p in pids]},f)
    def keeper():
        while not stop_ev.is_set():
            try:
                if W.exists(a.hwnd): set_target(a.hwnd,{W.get_pid(a.hwnd)})
            except Exception: pass
            time.sleep(0.3)
    set_target(a.hwnd,{W.get_pid(a.hwnd)})
    threading.Thread(target=keeper,daemon=True).start()
    e=cdp.Edge(a.port); app=e.page(); app.bring_to_front(); time.sleep(1.0)
    vp=e.calibrate(); check("视口标定",bool(vp),"vp=%s"%(vp,))
    # —— 定位助手：选择器来自 Discover 实测 ——
    def loc(selr):
        return app.evaluate("(s)=>{const el=document.querySelector(s);if(!el)return null;const b=el.getBoundingClientRect();return{vx:Math.round(b.left+b.width/2),vy:Math.round(b.top+b.height/2),vis:b.width>1&&b.height>1};}",selr)
    def click(selr,tag):
        r=loc(selr)
        if not r or not r.get("vis"): check(tag,False,"未找到/不可见"); return False
        c.move_click(vp[0]+r["vx"],vp[1]+r["vy"],0.25,150,tag); time.sleep(0.35); check(tag,True,""); return True
    def hover(selr,tag,dwell=0.8):
        r=loc(selr)
        if not r or not r.get("vis"): check(tag,False,"未找到"); return False
        c.move(vp[0]+r["vx"],vp[1]+r["vy"],0.3,tag); time.sleep(dwell); check(tag,True,""); return True
    def wait_state(js,cond,tag,timeout=30):
        dl=time.time()+timeout
        while time.time()<dl:
            v=app.evaluate(js)
            if cond(v): check(tag,True,str(v)[:40]); return True
            time.sleep(0.5)
        check(tag,False,"超时"); return False
    # —— 预载免导航：已在目标页则跳过 goto ——
    # if "目标URL片段" not in (app.url or ""): app.goto("目标URL"); 等就绪
    # —— 操作序列（按项目填；操作快、展示停1-2s；巡览一遍过）——
    # click("#stableId","步骤1") ; hover("#area","展示",dwell=1.5)
    # wait_state("()=>document.querySelectorAll('.item').length", lambda v:v>0, "等内容就绪")
    # AI 流式：等长度稳定再判完成（见 lessons）
    try: e.close()
    except Exception: pass
    stop_ev.set(); done(); log.close()

if __name__=="__main__": main()
```

## 三、Rehearse 排练（正式录前必做）
- 用 `--dry` 跑一遍：付费/破坏性操作只定位不提交；逐步 check 全绿才算过。
- 校验每个选择器命中、每个状态到达、时序合理；修正到全绿再正式录。
- 排练不过就改驱动，**不要带着问题正式录**。

## 四、关键模式
- **等真实状态**：`wait_state` 等元素/接口/内容就绪，不硬 sleep 赌时序。
- **AI 流式回答**：轮询文本长度，连续 N 次（≥5）不增长才判完成，再停留 1–2s；避免半截。
- **异步预缓存**：翻译等先预缓存，录时秒开。
- **免导航**：预载目标页，驱动检测已在则跳过 goto（免开头整页刷新闪烁）。
- **节奏**：操作 move≈0.25s/点击后 wait≈0.35s；展示 dwell 1–2s；巡览一遍过不重复。
- **桌面/安装器/托盘**：用 uia 找按钮；托盘图标可能在隐藏溢出区；托盘段全屏画框、不用 --auto-front。

## 五、双路径选择（先判目标类型）
- **Web 应用（浏览器可开）→ Web 路径**：`record_web.py`（Playwright 内置录屏+光标 overlay+locator 驱动）。
  天然无视口污染、无 gdigrab 光标闪烁、自动等待。驱动用 Playwright page，提供 `run(page, args)`。
- **桌面软件/安装器/托盘 → 桌面路径**：`record_window.py --capture wgc`（WGC 单窗口捕获：被遮挡/移动也能抓、无需置前铺满、无非目标入镜污染）+ ctl 真实输入 + uia 定位。
  需 windows-capture 库；无则回退 `--capture ddagrab`（DXGI 全屏低CPU无光标闪烁，需目标置前铺满），旧系统无 ffmpeg6 再回退 `--capture gdigrab`。

## 六、Web 驱动模板（run(page, args)）
```python
# -*- coding: utf-8 -*-
import time
def run(page, args):
    page.wait_for_load_state("domcontentloaded")
    # 选择器来自 Discover 实测；getByRole/getByText 优先，自动等待
    page.get_by_role("button", name="导入").hover(); time.sleep(0.8)
    page.get_by_role("button", name="导入").click(); time.sleep(0.5)
    # 等真实状态：等元素/内容就绪，不硬 sleep
    page.get_by_text("某结果").wait_for(state="visible", timeout=15000)
    time.sleep(1.5)  # 展示停留
    # 光标由 record_web 注入的 overlay 自动跟随 page.mouse
```
运行：`record_web.py --url <URL> --out <视频目录> --driver <web驱动.py> [--profile <独立Profile>]`。
产出 .webm（context 关闭收尾），ffmpeg 转 mp4：`ffmpeg -i in.webm -c:v libx264 -crf 18 -pix_fmt yuv420p out.mp4`。

## 七、桌面路径采集后端
- `--capture wgc`（**单窗口首选**）：WGC 按 hwnd 抓目标窗口，被遮挡/移动也能抓、无需置前铺满、无非目标入镜污染；自动跳过前台预检与污染监控。需 `pip install windows-capture`。
  WGC 只在内容变化时送帧：capture_wgc 用**持帧恒速发送**（回调更新最新帧＋独立线程按 fps 恒速写帧、静止补上一帧），保证连续 CFR、时长≈墙钟（**勿按固定 -r 拉伸、勿节流丢帧、勿只靠墙钟时间戳——静止段会丢帧**）。**最小化窗口无法捕获**（预检会拦）。
  光标：`--draw-mouse`（默认1）抓真实光标入镜，与 ddagrab 一致；cursor_tracks 供剪辑推导跟随镜头/缩放，**不是再画一个光标**。若剪辑端要自绘光标 overlay，须 `--draw-mouse 0` 防双光标重影。驱动失败/超时也会发 q 及时停采。
- `--capture ddagrab`：DXGI 桌面复制（全屏），GPU 纹理零拷贝、无 gdigrab SetCursorPos 光标闪烁；命令自动加 `hwdownload,format=bgra`。需 ffmpeg6+、目标置前铺满。
- `--capture gdigrab`：GDI 兼容回退；多屏光标闪烁可 `--draw-mouse 0`。