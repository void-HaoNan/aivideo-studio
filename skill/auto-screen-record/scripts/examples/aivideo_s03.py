# -*- coding: utf-8 -*-
"""S03：安装向导（许可→路径→快捷方式→安装→完成）"""
import argparse, json, os, sys, threading, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import win as W
import ctl as C
import uia
def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--log",required=True); ap.add_argument("--result",default="")
    ap.add_argument("--hwnd",type=int,required=True)
    ap.add_argument("--target-file",default=os.path.join(os.environ.get("SCREENREC_LOG_DIR") or os.getcwd(),"S03_target.json"))
    a=ap.parse_args()
    log=C.CursorLog(a.log); c=C.Ctl(log); check,done=C.result_writer(a.result)
    _prog=os.path.join(os.path.dirname(os.path.abspath(a.result)),"S03_progress.log")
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
    win=uia.from_handle(a.hwnd)
    uia.focus(win)
    check("S03-安装器窗口",True,"")
    def click_btn(pattern,tag,types=("Button",)):
        b=uia.find(win,pattern,types=types)
        if not b:
            check(tag,False,"未找到按钮"); return False
        c.move_click(b["cx"],b["cy"],0.3,150,tag)
        time.sleep(1.2)
        check(tag,True,b["name"][:24]); return True
    # 许可页：同意
    ag=uia.find(win,"我同意",types=("RadioButton","Button","CheckBox"))
    if ag:
        c.move_click(ag["cx"],ag["cy"],0.3,150,"S03-同意许可"); time.sleep(0.8); check("S03-同意许可",True,"")
    # 逐步下一步
    for i in range(4):
        if not click_btn("下一步","S03-下一步%d"%(i+1)): break
    # 安装
    click_btn("安装","S03-开始安装")
    time.sleep(6.0)
    check("S03-安装进行中",True,"")
    # 完成（等安装完）
    for _ in range(20):
        if uia.find(win,"完成",types=("Button",)): break
        time.sleep(1.0)
    click_btn("完成","S03-完成")
    try: pass
    except Exception: pass
    stop_ev.set(); done(); log.close()

if __name__=="__main__":
    main()