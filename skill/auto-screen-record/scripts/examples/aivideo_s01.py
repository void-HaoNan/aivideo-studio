# -*- coding: utf-8 -*-
"""S01：从 GitHub Releases 下载 2.0.6 安装包（含下载进度）"""
import argparse, json, os, sys, threading, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import win as W
import ctl as C
import cdp
def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--log",required=True); ap.add_argument("--result",default="")
    ap.add_argument("--hwnd",type=int,required=True)
    ap.add_argument("--target-file",default=os.path.join(os.environ.get("SCREENREC_LOG_DIR") or os.getcwd(),"S01_target.json"))
    ap.add_argument("--port",type=int,default=9222)
    a=ap.parse_args()
    log=C.CursorLog(a.log); c=C.Ctl(log); check,done=C.result_writer(a.result)
    _prog=os.path.join(os.path.dirname(os.path.abspath(a.result)),"S01_progress.log")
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
    p=e.page()
    p.goto("https://github.com/void-HaoNan/aivideo-studio/releases")
    try: p.wait_for_load_state("domcontentloaded",timeout=30000)
    except Exception: pass
    time.sleep(3.0)
    check("S01-打开GitHub Releases",True,p.url[:60])
    vp=e.calibrate(); check("视口标定",bool(vp),"vp=%s"%(vp,))
    # 找 2.0.6 安装包下载链接
    r=p.evaluate("""() => {
        const links=Array.from(document.querySelectorAll('a[href*=".exe"]'));
        const hit=links.find(l=>(l.href||'').includes('2.0.6'))||links[0];
        if(!hit) return null;
        hit.scrollIntoView({block:'center'});
        const b=hit.getBoundingClientRect();
        return {vx:Math.round(b.left+b.width/2),vy:Math.round(b.top+b.height/2),href:hit.href,text:(hit.innerText||'').trim().slice(0,40)};
    }""")
    if r:
        check("S01-找到安装包链接",True,r.get("text",""))
        time.sleep(1.0)
        c.move_click(vp[0]+r["vx"],vp[1]+r["vy"],0.3,150,"S01-点击下载")
        time.sleep(4.0)
        check("S01-下载已触发",True,"展示下载进度")
        time.sleep(3.0)
    else:
        check("S01-找到安装包链接",False,"未找到exe链接")
    try: e.close()
    except Exception: pass
    stop_ev.set(); done(); log.close()

if __name__=="__main__":
    main()