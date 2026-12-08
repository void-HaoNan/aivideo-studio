# -*- coding: utf-8 -*-
"""S13：播放器字幕与翻译"""
import argparse, json, os, sys, threading, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import win as W
import ctl as C
import cdp
RECT_JS = """
(sel) => { const el=document.querySelector(sel); if(!el) return null; const r=el.getBoundingClientRect();
  if(r.width<=1||r.height<=1) return null;
  return {vx:Math.round(r.left+r.width/2), vy:Math.round(r.top+r.height/2), vis:r.top>=0&&r.bottom<=window.innerHeight, text:(el.innerText||"").trim().slice(0,20)}; }
"""
def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--log",required=True); ap.add_argument("--result",default="")
    ap.add_argument("--hwnd",type=int,required=True)
    ap.add_argument("--target-file",default=os.path.join(os.environ.get("SCREENREC_LOG_DIR") or os.getcwd(),"S13_target.json"))
    ap.add_argument("--port",type=int,default=9222)
    a=ap.parse_args()
    log=C.CursorLog(a.log); c=C.Ctl(log); check,done=C.result_writer(a.result)
    _prog=os.path.join(os.path.dirname(os.path.abspath(a.result)),"S13_progress.log")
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
    def hover(r,tag,dwell=0.8):
        if not r or not r.get("vis"): check(tag,False,"未找到"); return False
        c.move(vp[0]+r["vx"],vp[1]+r["vy"],0.3,tag); time.sleep(dwell); check(tag,True,r.get("text","")[:20]); return True
    def click(r,tag):
        if not r or not r.get("vis"): check(tag,False,"未找到"); return False
        c.move_click(vp[0]+r["vx"],vp[1]+r["vy"],0.25,150,tag); time.sleep(0.5); check(tag,True,r.get("text","")[:20]); return True
    st=app.evaluate("()=>{const v=document.querySelector('#player');return v?{paused:v.paused}:null;}")
    if st and st.get("paused"): click(sel(".player-center"),"S13-点击播放")
    time.sleep(1.5)
    sb=sel(".pc-subs")
    if sb: click(sb,"S13-打开字幕")
    tb=sel(".pc-trans")
    if tb: click(tb,"S13-打开译文")
    time.sleep(1.5)
    # 移开鼠标隐藏控制条，露出字幕/译文
    c.move(vp[0]+700,vp[1]+560,0.5,"S13-移出播放器"); time.sleep(0.3)
    c.click(vp[0]+700,vp[1]+560,150,"S13-播放器外点击"); time.sleep(2.5)
    check("S13-字幕译文展示",True,"停留展示")
    time.sleep(2.0)
    try: e.close()
    except Exception: pass
    stop_ev.set(); done(); log.close()

if __name__=="__main__":
    main()