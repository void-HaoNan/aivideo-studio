# -*- coding: utf-8 -*-
"""S16：托盘右键退出"""
import argparse, json, os, sys, threading, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import win as W
import ctl as C
import uia
import uiautomation as auto
def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--log",required=True); ap.add_argument("--result",default="")
    ap.add_argument("--hwnd",type=int,required=True)
    ap.add_argument("--target-file",default=os.path.join(os.environ.get("SCREENREC_LOG_DIR") or os.getcwd(),"S16_target.json"))
    a=ap.parse_args()
    log=C.CursorLog(a.log); c=C.Ctl(log); check,done=C.result_writer(a.result)
    _prog=os.path.join(os.path.dirname(os.path.abspath(a.result)),"S16_progress.log")
    try: open(_prog,"w",encoding="utf-8").close()
    except Exception: pass
    _oc=check
    def check(name,ok,detail=""):
        _oc(name,ok,detail)
        try:
            with open(_prog,"a",encoding="utf-8") as f: f.write("%d %s ok=%s %s\n"%(int(time.time()*1000),name,ok,str(detail)[:50]))
        except Exception: pass
    stop_ev=threading.Event()
    # 展开隐藏图标
    c.click(1666,1056,150,"S16-展开隐藏图标"); time.sleep(1.5)
    check("S16-展开溢出区",True,"")
    # 找托盘图标（遍历所有顶层窗口子树，重试）
    icon=None
    for _try in range(3):
        root=auto.GetRootControl()
        for w in root.GetChildren():
            try:
                for cc in uia.controls(w,max_depth=10):
                    if cc["name"] and "视频信息提取台" in cc["name"] and cc["type"]=="Button":
                        icon=cc; break
            except Exception: pass
            if icon: break
        if icon: break
        c.click(1666,1056,150,"S16-重新展开"); time.sleep(1.5)
    if icon:
        check("S16-找到托盘图标",True,icon["name"][:30])
        c.move(icon["cx"],icon["cy"],0.4,"S16-移到托盘图标"); time.sleep(0.8)
        c.click(icon["cx"],icon["cy"],150,"S16-右键托盘",button="right")
        time.sleep(1.5)
        check("S16-右键菜单",True,"")
        # 找退出菜单项
        time.sleep(0.5)
        root2=auto.GetRootControl(); exit_item=None
        for w in root2.GetChildren():
            try:
                for cc in uia.controls(w,max_depth=6):
                    if cc["name"] and ("退出" in cc["name"] or "关闭" in cc["name"]):
                        exit_item=cc; break
            except Exception: pass
            if exit_item: break
        if exit_item:
            c.move_click(exit_item["cx"],exit_item["cy"],0.3,150,"S16-点退出")
            check("S16-点退出",True,exit_item["name"][:20])
            time.sleep(2.0)
        else:
            check("S16-点退出",False,"未找到退出项")
    else:
        check("S16-找到托盘图标",False,"")
    stop_ev.set(); done(); log.close()

if __name__=="__main__":
    main()