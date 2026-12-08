"""Local audio preparation: bounded waveform extraction and optional Demucs separation."""
import array
import math
import subprocess
import sys
import time
import tempfile
from pathlib import Path
from .media import probe
from .store import atomic_json
from .queue import Cancelled

def waveform(source,bins=1200):
    if not 64<=bins<=4096: raise ValueError("Invalid waveform bin count")
    duration=float(probe(source,"a"))
    if duration>3600: raise ValueError("Audio exceeds one hour")
    raw=subprocess.check_output(["ffmpeg","-nostdin","-v","error","-i",str(source),"-vn","-ac","1","-ar","2000","-f","s16le","-"],timeout=120)
    samples=array.array("h")
    samples.frombytes(raw)
    if sys.byteorder!="little": samples.byteswap()
    peaks=[]
    for i in range(bins):
        start=i*len(samples)//bins
        end=(i+1)*len(samples)//bins
        peaks.append(round(max((abs(x) for x in samples[start:end]),default=0)/32768,4))
    return {"duration":duration,"peaks":peaks}

def separate(project,pid,work,cancel,log=print,force=False):
    data=project.read(pid)
    if "vocals" in data["assets"] and not force:
        project.asset_path(pid,"vocals")
        return {"items":[{"status":"complete","reused":True}]}
    master=project.asset_path(pid,"master")
    with tempfile.TemporaryDirectory(prefix="demucs-",dir=work) as tmp:
        tmp=Path(tmp)
        local=tmp/"master.wav"
        subprocess.run(["ffmpeg","-nostdin","-v","error","-i",str(master),"-vn","-c:a","pcm_s16le",str(local)],check=True,timeout=120)
        if cancel.is_set(): raise Cancelled()
        cmd=[sys.executable,"-m","demucs","-n","htdemucs","--two-stems","vocals","-d","cpu","-o",str(tmp/"out"),str(local)]
        # CPU separation avoids competing with resident video models for VRAM.
        logfile=tmp/"demucs.log"
        with logfile.open("w") as stream:
            p=subprocess.Popen(cmd,stdout=stream,stderr=subprocess.STDOUT)
            deadline=time.monotonic()+3600
            try:
                while p.poll() is None:
                    if cancel.wait(2): raise Cancelled()
                    if time.monotonic()>deadline: raise TimeoutError("Demucs timed out")
                    if int(time.monotonic())%15<2: log("Demucs running on CPU")
            finally:
                if p.poll() is None:
                    p.terminate()
                    try: p.wait(timeout=10)
                    except subprocess.TimeoutExpired: p.kill(); p.wait()
        log(logfile.read_text(errors="replace")[-6000:])
        if p.returncode: raise RuntimeError("Demucs failed; install optional dependency and inspect console")
        stem=tmp/"out"/"htdemucs"/"master"/"vocals.wav"
        if abs(probe(stem,"a")-probe(master,"a"))>0.04: raise ValueError("Separated vocal duration differs from master")
        if cancel.is_set(): raise Cancelled()
        entry=project.asset(pid,"vocals",stem)
        atomic_json(project.project(pid)/"vocal-separation.json",{"method":"htdemucs","master":data["assets"]["master"],"vocals":entry})
        return {"items":[{"status":"complete","reused":False}]}

def suggest_modes(master,vocals,scenes,threshold_db=-35.0,min_activity=0.25):
    """Energy-based suggestions only, not a linguistic singing detector."""
    if not -70<=threshold_db<=-10 or not 0<=min_activity<=1:
        raise ValueError("Invalid activity threshold")
    duration=probe(master,"a")
    if duration>3600: raise ValueError("Audio exceeds one hour")
    vocal_duration=probe(vocals,"a")
    if abs(vocal_duration-duration)>0.04:
        raise ValueError(f"Vocal stem must align with master: master {duration:.3f}s, vocals {vocal_duration:.3f}s, difference {vocal_duration-duration:+.3f}s. Re-extract vocals from the current master (enable Replace existing vocals).")
    rate=8000
    raw=subprocess.check_output(["ffmpeg","-nostdin","-v","error","-i",str(vocals),"-vn","-ac","1","-ar",str(rate),"-f","s16le","-"],timeout=120)
    samples=array.array("h")
    samples.frombytes(raw)
    if sys.byteorder!="little": samples.byteswap()
    # One RMS measurement per video frame, using the original 25 fps timeline.
    step=rate//25
    energies=[math.sqrt(sum(x*x for x in samples[i:i+step])/step)/32768 for i in range(0,len(samples),step)]
    peak=max(energies,default=0)
    threshold=max(0.003,peak*10**(threshold_db/20))
    rows=[]
    for scene in scenes:
        start,end=scene["start_frame"],scene["end_frame"]
        count=sum(x>=threshold for x in energies[start:end])
        activity=count/(end-start)
        rows.append({"scene":scene["id"],"activity":round(activity,4),"suggested_mode":"singing" if activity>=min_activity and count>0 else "cinematic"})
    return {"method":"frame-rms-v1","threshold":threshold,"threshold_db":threshold_db,"min_activity":min_activity,"scenes":rows}
