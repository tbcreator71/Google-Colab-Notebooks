"""Conservative CPU musical analysis; no transcription or external service."""
import array
import math
import statistics
import subprocess
import sys
import json
from .media import master_frames, probe
from .store import atomic_json, fingerprint, validate_timeline

VERSION="energy-onset-v1"
FPS=25

def frame_energy(path,total):
    if probe(path,"a")>3600: raise ValueError("Audio exceeds one hour")
    raw=subprocess.check_output(["ffmpeg","-nostdin","-v","error","-i",str(path),"-vn","-ac","1","-ar","8000","-f","s16le","-"],timeout=120)
    samples=array.array("h");samples.frombytes(raw)
    if sys.byteorder!="little": samples.byteswap()
    step=320
    values=[math.sqrt(sum(x*x for x in samples[i:i+step])/step)/32768 for i in range(0,len(samples),step)]
    return (values+[0.0]*max(0,total-len(values)))[:total]

def tempo_estimate(onsets):
    # Envelope autocorrelation, intentionally conservative; not a beat tracker.
    if len(onsets)<FPS*8 or max(onsets,default=0)<0.002: return None
    mean=statistics.mean(onsets)
    centered=[x-mean for x in onsets]
    power=sum(x*x for x in centered)
    if power<=0: return None
    scores={}
    for lag in range(8,26):
        scores[lag]=sum(a*b for a,b in zip(centered[lag:],centered))/power
    lag=max(scores,key=scores.get)
    score=scores[lag]
    if score<0.25: return None
    return {"bpm":round(60*FPS/lag,1),"period_frames":lag,"correlation":round(score,3),"method":"envelope autocorrelation; octave ambiguity possible"}

def analyze(project,pid):
    data=project.read(pid)
    master=project.asset_path(pid,"master")
    total=master_frames(master)
    if total>3600*FPS: raise ValueError("Audio exceeds one hour")
    vocal=project.asset_path(pid,"vocals") if "vocals" in data["assets"] else None
    key=fingerprint({"version":VERSION,"master":data["assets"]["master"],"vocals":data["assets"].get("vocals")})
    path=project.project(pid)/("analysis-"+key+".json")
    if path.exists(): return json.loads(path.read_text(encoding="utf-8"))
    rms=frame_energy(master,total)
    onset=[0.0]+[max(0,b-a) for a,b in zip(rms,rms[1:])]
    vrms=None
    warnings=["Energy/onset estimates are not lyric alignment or verified musical sections."]
    if vocal is not None:
        if abs(probe(vocal,"a")-probe(master,"a"))<=0.04: vrms=frame_energy(vocal,total)
        else: warnings.append("Vocal stem duration mismatch; vocal activity unavailable.")
    else: warnings.append("No isolated vocals; singing mode cannot be inferred reliably.")
    threshold=max(.003,max(vrms,default=0)*10**(-35/20)) if vrms is not None else None
    active=[int(x>=threshold) for x in vrms] if vrms is not None else None
    result={"version":VERSION,"fps":FPS,"total_frames":total,"cache_key":key,"tempo":tempo_estimate(onset),"warnings":warnings,
            "rms":[round(x,5) for x in rms],"onset":[round(x,5) for x in onset],"vocal_active":active}
    atomic_json(path,result)
    return result

def suggest_timeline(analysis,target=5,minimum=3,maximum=7):
    if not 0.5<=minimum<=target<=maximum<=60: raise ValueError("Invalid scene duration limits")
    low,ideal,high=[round(x*FPS) for x in (minimum,target,maximum)]
    total=analysis["total_frames"]
    onsets=analysis["onset"]
    active=analysis["vocal_active"]
    scale=max(max(onsets,default=0),.001)
    scenes=[];start=0
    while start<total:
        remaining=total-start
        if remaining<=high: end=total
        else:
            left=start+low;right=min(start+high,total-low)
            if right<left: end=min(start+ideal,total)
            else:
                def score(f):
                    transition=0
                    if active is not None:
                        transition=.45 if active[f-1]!=active[f] else (-.25 if active[f-1] and active[f] else .15)
                    return onsets[f]/scale+transition-abs(f-start-ideal)/max(ideal,1)
                end=max(range(left,right+1),key=score)
        fraction=sum(active[start:end])/(end-start) if active is not None else None
        scenes.append({"id":f"s{len(scenes):04d}","start_frame":start,"end_frame":end,
                       "mode":"unclassified" if fraction is None else ("singing" if fraction>=.25 else "cinematic"),
                       "prompt":"","seed":42+len(scenes)})
        start=end
    validate_timeline(scenes,total)
    return scenes

def compact_summary(analysis,scenes):
    rows=[]
    for s in scenes:
        a,b=s["start_frame"],s["end_frame"]
        active=analysis["vocal_active"]
        rows.append({"scene":s["id"],"mean_energy":round(statistics.mean(analysis["rms"][a:b]),5),
                     "peak_onset":max(analysis["onset"][a:b]),
                     "vocal_activity":None if active is None else round(sum(active[a:b])/(b-a),4)})
    return {"version":analysis["version"],"tempo":analysis["tempo"],"warnings":analysis["warnings"],"scenes":rows}
