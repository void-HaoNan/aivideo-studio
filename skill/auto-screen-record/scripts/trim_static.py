# -*- coding: utf-8 -*-
"""去除死时间：仅当「画面无显著变化 且 光标无活动」持续超过阈值才剪。
剪后把光标日志重映射到新时间轴并重标注，保证每帧坐标对齐。"""
import argparse, json, os, subprocess, sys
import numpy as np, cv2
sys.stdout.reconfigure(encoding="utf-8")

def load_log(path):
    ev=[]
    if os.path.exists(path):
        for line in open(path,encoding="utf-8",errors="replace"):
            line=line.strip()
            if line:
                try: ev.append(json.loads(line))
                except: pass
    ev.sort(key=lambda e:e["t"]); return ev

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--video",required=True)
    ap.add_argument("--backup-dir",default="",help="修剪前原片备份目录；默认 SCREENREC_LOG_DIR 或视频同级目录")
    ap.add_argument("--screen-frac",type=float,default=0.02,help="显著变化像素占比阈值")
    ap.add_argument("--min-dead-s",type=float,default=2.0,help="超过此时长的死时间才剪")
    ap.add_argument("--keep-s",type=float,default=0.4,help="长死时间段保留的开头时长")
    ap.add_argument("--pad-s",type=float,default=0.3,help="内容段前后保留的缓冲")
    ap.add_argument("--protect-target",default="",help="光标目标含此串的动作之后保护一窗口")
    ap.add_argument("--protect-s",type=float,default=8.0,help="保护窗口时长")
    ap.add_argument("--dry",action="store_true")
    a=ap.parse_args()
    base=os.path.splitext(a.video)[0]
    side=json.load(open(base+".sidecar.json",encoding="utf-8"))
    fps=side["fps"]; start=side["start_epoch_ms"]
    logpath=side.get("cursor_log","")
    ev=load_log(logpath)
    cap=cv2.VideoCapture(a.video)
    n=int(cap.get(cv2.CAP_PROP_FRAME_COUNT)); w=int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)); h=int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    # pass1: 画面显著变化占比
    frac=[]; prev=None
    while True:
        ok,fr=cap.read()
        if not ok: break
        small=cv2.resize(fr,(480,int(h*480/w)))
        if prev is None: f=1.0
        else:
            d=np.abs(small.astype(np.int16)-prev.astype(np.int16)).max(axis=2)
            f=float((d>15).mean())
        frac.append(f); prev=small
    cap.release()
    n=len(frac)
    # 光标活动：帧墙钟附近 ±120ms 内有任意光标事件
    evt=np.array([e["t"] for e in ev],dtype=np.int64) if ev else np.array([],dtype=np.int64)
    content=[]
    for i in range(n):
        t=start+i*1000.0/fps
        screen=frac[i]>a.screen_frac
        cur=False
        if evt.size:
            j=np.searchsorted(evt,t)
            for k in (j-1,j):
                if 0<=k<evt.size and abs(evt[k]-t)<120: cur=True; break
        content.append(screen or cur)
    # 内容段前后加缓冲
    prot=[False]*n
    pad=int(a.pad_s*fps)
    for i in range(n):
        if content[i]:
            for k in range(max(0,i-pad),min(n,i+pad+1)): prot[k]=True
    # 找非保护区的连续死时间并剪
    keep=[True]*n
    i=0; trimmed_runs=[]
    while i<n:
        if prot[i] or content[i]: i+=1; continue
        j=i
        while j<n and not prot[j] and not content[j]: j+=1
        runlen=(j-i)/fps
        if runlen>=a.min_dead_s:
            keepn=int(a.keep_s*fps)
            for k in range(i+keepn,j): keep[k]=False
            trimmed_runs.append(round(runlen,1))
        i=j
    if a.protect_target:
        pw=int(a.protect_s*fps)
        for e in ev:
            if a.protect_target in (e.get("target") or ""):
                fi=int((e["t"]-start)/1000.0*fps)
                for k in range(max(0,fi),min(n,fi+pw)): keep[k]=True
    kept=[i for i in range(n) if keep[i]]
    removed=n-len(kept)
    print("帧 %d -> %d  剪掉 %d 帧(%.1fs)  死时间段%s" % (n,len(kept),removed,removed/fps,trimmed_runs[:20]),flush=True)
    if a.dry: return
    if removed==0:
        print("无需修剪"); return
    # 备份原片
    bdir=a.backup_dir or os.environ.get("SCREENREC_LOG_DIR") or os.path.dirname(os.path.abspath(a.video))
    os.makedirs(bdir,exist_ok=True)
    bak=os.path.join(bdir, os.path.basename(base)+".修剪前.mp4")
    if not os.path.exists(bak):
        import shutil; shutil.copy2(a.video,bak)
    # pass2: 写剪后视频
    tmp=base+".trim.tmp.mp4"
    enc=subprocess.Popen(["ffmpeg","-v","error","-y","-f","rawvideo","-pix_fmt","bgr24","-s","%dx%d"%(w,h),"-r",str(fps),"-i","-","-c:v","libx264","-preset","veryfast","-crf","18","-pix_fmt","yuv420p","-movflags","+faststart",tmp],stdin=subprocess.PIPE)
    cap=cv2.VideoCapture(a.video); idx=0; kset=set(kept)
    while True:
        ok,fr=cap.read()
        if not ok: break
        if idx in kset: enc.stdin.write(fr.tobytes())
        idx+=1
    cap.release(); enc.stdin.close(); enc.wait()
    os.replace(tmp,a.video)
    # 重映射光标日志：原事件墙钟 -> 最近保留帧的新墙钟
    kept_orig_wall=np.array([start+oi*1000.0/fps for oi in kept])
    new_wall=np.array([start+j*1000.0/fps for j in range(len(kept))])
    remap=[]
    for e in ev:
        j=int(np.argmin(np.abs(kept_orig_wall-e["t"])))
        ne=dict(e); ne["t"]=int(new_wall[j]); remap.append(ne)
    remap.sort(key=lambda e:e["t"])
    newlog=base+".trimmed_cursor.jsonl"
    with open(newlog,"w",encoding="utf-8") as f:
        for e in remap: f.write(json.dumps(e,ensure_ascii=False)+"\n")
    side2=dict(side); side2["cursor_log"]=newlog; side2["trimmed_dead_s"]=round(removed/fps,2)
    json.dump(side2,open(base+".sidecar.json","w",encoding="utf-8"),ensure_ascii=False,indent=1)
    print("已剪并写重映射日志，交给 annotate",flush=True)

if __name__=="__main__":
    main()
