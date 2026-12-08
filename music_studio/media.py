"""Frame-based audio timeline and local FFmpeg processing."""
import json
import math
import subprocess
import tempfile
import time
from .queue import Cancelled
from pathlib import Path
from fractions import Fraction
from .store import validate_timeline, identifier

FPS = 25
RESOLUTIONS = {720:(1280,720),1080:(1920,1080),2160:(3840,2160)}

def check_cancel(cancel):
    if cancel is not None and cancel.is_set(): raise Cancelled()

def run(*args, timeout=3600, cancel=None, log=print):
    command=list(map(str,args))
    check_cancel(cancel)
    if cancel is None:
        return subprocess.run(command,check=True,timeout=timeout)
    started=time.monotonic()
    with subprocess.Popen(command) as process:
        try:
            next_log=started+15
            while True:
                check_cancel(cancel)
                if time.monotonic()-started>=timeout:
                    raise subprocess.TimeoutExpired(command,timeout)
                try:
                    code=process.wait(timeout=.25)
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic()>=next_log:
                        log(f"Media processing: {time.monotonic()-started:.0f}s elapsed")
                        next_log=time.monotonic()+15
            check_cancel(cancel)
            if code: raise subprocess.CalledProcessError(code,command)
            return subprocess.CompletedProcess(command,code)
        finally:
            if process.poll() is None:
                process.terminate()
                try: process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()

def probe(path, kind):
    data=json.loads(subprocess.check_output(["ffprobe","-v","error","-select_streams",kind+":0","-show_streams","-show_format","-of","json",str(path)],timeout=60))
    if not data["streams"]:
        raise ValueError(f"No {kind} stream: {path}")
    s=data["streams"][0]
    if s.get("duration_ts") not in (None,"N/A") and s.get("time_base"):
        duration=Fraction(int(s["duration_ts"]))*Fraction(s["time_base"])
    else:
        raw=s.get("duration")
        if raw in (None,"N/A"): raw=data["format"].get("duration")
        duration=Fraction(raw)
    if duration<=0: raise ValueError("Invalid media duration")
    return duration

def master_frames(master):
    return math.ceil(probe(master,"a")*FPS)

def segment(master, seconds=5):
    step=round(seconds*FPS)
    if step<1: raise ValueError("Scene length must be positive")
    total=master_frames(master)
    scenes=[{"id":f"s{i:04d}","start_frame":start,"end_frame":min(start+step,total),"mode":"unclassified","prompt":"","seed":42+i} for i,start in enumerate(range(0,total,step))]
    validate_timeline(scenes,total)
    return scenes

def vocal_clip(vocals, scene, output, output_frames=None):
    start,end=scene["start_frame"],scene["end_frame"]
    if not 0<=start<end: raise ValueError("Invalid scene bounds")
    if probe(vocals,"a")+Fraction(1,FPS)<Fraction(end,FPS):
        raise ValueError("Vocal stem does not cover scene")
    wanted=end-start
    frames=wanted if output_frames is None else output_frames
    if type(frames) is not int or frames<wanted or frames>wanted+8: raise ValueError("Invalid aligned audio length")
    # Trim at the actual scene boundary before padding; never borrow the next scene’s vocals.
    filt=f"atrim=start={start/FPS:.8f}:end={end/FPS:.8f},asetpts=PTS-STARTPTS,apad"
    run("ffmpeg","-nostdin","-v","error","-n","-i",vocals,"-t",f"{frames/FPS:.8f}","-vn","-af",filt,"-ac",1,"-ar",48000,"-c:a","pcm_s16le",output)
    return Path(output)

def assemble(master, scenes, clips, output, work, height=1080, crf=17, max_shortfall_frames=2, cancel=None, log=print):
    """No implicit missing scenes. Trim excess; freeze at most two missing frames by default.
    Returns explicit duration adjustments. Audio is never shortened to match video."""
    check_cancel(cancel)
    total=master_frames(master)
    validate_timeline(scenes,total)
    missing=[s["id"] for s in scenes if s["id"] not in clips or not Path(clips[s["id"]]).is_file()]
    if missing: raise ValueError("Missing video scenes: "+", ".join(missing))
    w,h=RESOLUTIONS[height]
    output=Path(output).resolve()
    if output.exists(): raise FileExistsError(output)
    adjustments=[]
    with tempfile.TemporaryDirectory(prefix="assemble-",dir=work) as tmp:
        tmp=Path(tmp)
        names=[]
        for i,s in enumerate(scenes):
            check_cancel(cancel)
            sid=identifier(s["id"])
            log(f"Conforming scene {i+1}/{len(scenes)}: {sid}")
            source=clips[sid]
            wanted=s["end_frame"]-s["start_frame"]
            available=math.floor(probe(source,"v")*FPS+Fraction(1,1000))
            if wanted-available>max_shortfall_frames:
                raise ValueError(f"{sid}: clip too short ({available}/{wanted} frames)")
            adjustments.append({"scene":sid,"source_frames_estimate":available,"target_frames":wanted,"trim_or_pad":wanted-available})
            name=f"{i:06d}.mp4"
            filt=f"fps={FPS},scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,tpad=stop_mode=clone:stop_duration={max_shortfall_frames/FPS},format=yuv420p"
            run("ffmpeg","-nostdin","-v","error","-n","-i",source,"-map","0:v:0","-an","-vf",filt,"-frames:v",wanted,"-c:v","libx264","-crf",crf,tmp/name,cancel=cancel,log=log)
            count=int(subprocess.check_output(["ffprobe","-v","error","-select_streams","v:0","-count_frames","-show_entries","stream=nb_read_frames","-of","csv=p=0",str(tmp/name)],timeout=120))
            if count!=wanted: raise ValueError(f"{sid}: conformed frame count {count}, expected {wanted}")
            check_cancel(cancel)
            names.append(name)
        listing=tmp/"concat.txt"
        listing.write_text("".join("file '"+n+"'\n" for n in names))
        check_cancel(cancel)
        stage=tmp/"master.mp4"
        log("Muxing original master audio")
        run("ffmpeg","-nostdin","-v","error","-n","-f","concat","-safe","1","-i",listing,"-i",master,"-map","0:v:0","-map","1:a:0","-c:v","copy","-c:a","aac","-b:a","320k","-movflags","+faststart",stage,cancel=cancel,log=log)
        if abs(probe(stage,"a")-probe(master,"a"))>Fraction(1,20):
            raise ValueError("Export audio duration mismatch")
        if abs(probe(stage,"v")-Fraction(total,FPS))>Fraction(1,1000):
            raise ValueError("Export video duration mismatch")
        import shutil, os, uuid
        partial=output.with_name(output.name+"."+uuid.uuid4().hex+".partial")
        try:
            check_cancel(cancel)
            with stage.open("rb") as src, partial.open("wb") as dst:
                while chunk:=src.read(8*1024*1024):
                    check_cancel(cancel)
                    dst.write(chunk)
            from .store import digest
            if digest(stage)!=digest(partial): raise IOError("Export checksum mismatch")
            check_cancel(cancel)
            os.replace(partial,output)
        finally:
            partial.unlink(missing_ok=True)
    return adjustments
