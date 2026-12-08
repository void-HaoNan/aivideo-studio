# -*- coding: utf-8 -*-
"""S04：首次运行向导（勾选启动→完成→录设置向导）"""
import argparse, json, os, sys, threading, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import win as W
import ctl as C
import uia
def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--log",required=True); ap.add_argument("--result",default="")
    ap.add_argument("--hwnd",type=int,required=True)
    ap.add_argument("--target-file",default=os.path.join(os.environ.get("SCREENREC_LOG_DIR") or os.getcwd(),"S04_target.json"))
    a=ap.parse_args()
    log=C.CursorLog(a.log); c=C.Ctl(log); check,done=C.result_writer(a.result)
    _prog=os.path.join(os.path.dirname(os.path.abspath(a.result)),"S04_progress.log")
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
    set_target(a.hwnd,{W.get_pid(a.hwnd)})
    w=uia.from_handle(a.hwnd)
    uia.focus(w)
    # 勾选 启动
    cb=uia.find(w,"启动",types=("CheckBox",))
    if cb:
        st=uia.toggle_state(cb["el"])
        if st!=1:
            c.move_click(cb["cx"],cb["cy"],0.3,150,"S04-勾选启动"); time.sleep(0.6)
        check("S04-勾选启动应用",True,"")
    # 点完成
    fb=uia.find(w,"完成",types=("Button",))
    if fb:
        c.move_click(fb["cx"],fb["cy"],0.3,150,"S04-点完成"); check("S04-点完成",True,"")
    time.sleep(6.0)
    # 找新启动的应用向导窗口
    wiz=None
    for _ in range(15):
        for ww in W.list_windows():
            t=(ww.get("title") or "")
            if not ww["iconic"] and ww["w"]>300 and ("设置" in t or "向导" in t or "视频信息提取台" in t) and ww["hwnd"]!=a.hwnd:
                wiz=ww; break
        if wiz: break
        time.sleep(1.0)
    if wiz:
        set_target(wiz["hwnd"],{W.get_pid(wiz["hwnd"])})
        check("S04-向导窗口出现",True,wiz.get("title","")[:40])
        w2=uia.from_handle(wiz["hwnd"]); uia.focus(w2)
        time.sleep(2.0)
        for i in range(6):
            nb=uia.find(w2,"下一步",types=("Button",)) or uia.find(w2,"继续",types=("Button",)) or uia.find(w2,"同意",types=("Button",))
            if not nb:
                fin=uia.find(w2,"完成",types=("Button",)) or uia.find(w2,"开始使用",types=("Button",))
                if fin:
                    c.move_click(fin["cx"],fin["cy"],0.3,150,"S04-向导完成"); check("S04-向导完成",True,""); break
                check("S04-向导下一步%d"%(i+1),False,"无按钮"); break
            c.move_click(nb["cx"],nb["cy"],0.3,150,"S04-向导下一步%d"%(i+1))
            check("S04-向导下一步%d"%(i+1),True,nb["name"][:20])
            time.sleep(1.5)
    else:
        check("S04-向导窗口出现",False,"未找到")
    stop_ev.set(); done(); log.close()

if __name__=="__main__":
    main()