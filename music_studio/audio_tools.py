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
