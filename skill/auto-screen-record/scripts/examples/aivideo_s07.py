# -*- coding: utf-8 -*-
"""S07：视频链接导入（粘贴B站链接→识别→导入）"""
import argparse, json, os, sys, threading, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import win as W
import ctl as C
import cdp
RECT_JS = """
(sel) => { const el=document.querySelector(sel); if(!el) return null; const r=el.getBoundingClientRect();
  if(r.width<=1||r.height<=1) return null;
  return {vx:Math.round(r.left+r.width/2), vy:Math.round(r.top+r.height/2), vis:r.top>=0&&r.bottom<=window.innerHeight}; }
"""
def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--log",required=True); ap.add_argument("--result",default="")
    ap.add_argument("--hwnd",type=int,required=True)
    ap.add_argument("--target-file",default=os.path.join(os.environ.get("SCREENREC_LOG_DIR") or os.getcwd(),"S07_target.json"))
    ap.add_argument("--port",type=int,default=9222)
    ap.add_argument("--url",default="https://www.bilibili.com/video/BV1R3CwzREs6")
    a=ap.parse_args()
    log=C.CursorLog(a.log); c=C.Ctl(log); check,done=C.result_writer(a.result)
    _prog=os.path.join(os.path.dirname(os.path.abspath(a.result)),"S07_progress.log")
    try: open(_prog,"w",encoding="utf-8").close()
    except Exception: pass
    _oc=check
    def check(name,ok,detail=""):
        _oc(name,ok,detail)
        try:
            with open(_prog,"a",encoding="utf-8") as f: f.write("%d %s ok=%s %s\n"%(int(time.time()*1000),name,ok,str(detail)[:50]))
        except Exception: pass
    def set_target(h,pids):
        if a.target_file:
            with open(a.target_file,"w",encoding="utf-8") as f: json.dump({"hwnd":int(h),"pids":[int(p) for p in pids]},f)
    stop_ev=threading.Event()
    def keeper():
        while not stop_ev.is_set():
            try:
                if W.exists(a.hwnd): set_target(a.hwnd,{W.get_pid(a.hwnd)})
            except Exception: pass
            time.sleep(0.3)
    set_target(a.hwnd,{W.get_pid(a.hwnd)})
    threading.Thread(target=keeper,daemon=True).start()
    try: e=cdp.Edge(a.port)
    except Exception as ex:
        check("连接 CDP",False,repr(ex)[:120]); stop_ev.set(); done(False); log.close(); return
    check("连接 CDP",True,"port=%d"%a.port)
    app=None
    for p in e.pages():
        try:
            if "127.0.0.1" in (p.url or ""): app=p
        except Exception: pass
    if not app:
        check("找应用页",False,""); stop_ev.set(); done(); log.close(); return
    app.bring_to_front(); time.sleep(1.0)
    vp=e.calibrate(); check("视口标定",bool(vp),"vp=%s"%(vp,))
    def sel(s):
        try: return app.evaluate(RECT_JS,s)
        except Exception: return None
    def click(r,tag):
        if not r or not r.get("vis"): check(tag,False,"未找到"); return False
        c.move_click(vp[0]+r["vx"],vp[1]+r["vy"],0.25,150,tag); time.sleep(0.5); check(tag,True,""); return True
    if click(sel("#url"),"S07-点链接输入框"):
        c.type_text(a.url, delay_ms=25)
        check("S07-粘贴视频链接",True,a.url)
        time.sleep(2.5)
        click(sel("#go"),"S07-点导入")
        time.sleep(3.0)
        check("S07-导入已触发",True,"")
    try: e.close()
    except Exception: pass
    stop_ev.set(); done(); log.close()

if __name__=="__main__":
    main()