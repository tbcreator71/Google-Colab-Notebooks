"""Opt-in real GPU smoke test. Uses an isolated local project and supplied identity references."""
import argparse
import json
import time
import shutil
import threading
from pathlib import Path
from .comfy import Comfy
from .workflows import Workflows
from .store import atomic_json, digest
from .telemetry import Telemetry
from .media import probe

def smoke(root,comfy_root,work,references,vocals,modes=("flux","i2v","a2v")):
    root,work=Path(root),Path(work)
    work.mkdir(parents=True,exist_ok=True)
    config=json.loads((root/"_generation_defaults.json").read_text())
    comfy=Comfy(comfy_root)
    registry=Workflows(root/"_workflows",comfy)
    if not comfy.idle(): raise RuntimeError("Stop Studio generation before running smoke test")
    cancel=threading.Event()
    telemetry=Telemetry(comfy_root,interval=0)
    report={"results":[],"status":"running","hardware_before":telemetry.read()}
    atomic_json(work/"report.json",report)
    image=Path(references[0])
    try:
        for mode in modes:
            report["active_mode"]=mode
            atomic_json(work/"report.json",report)
            started=time.monotonic()
            print("GPU smoke stage: "+mode,flush=True)
            record=registry.load(mode,config[mode])
            values={"prompt":"A woman facing the camera, natural expression, soft cinematic lighting, stable framing","seed":42,"width":640 if mode=="flux" else 320,"height":384 if mode=="flux" else 192,"frames":49,"fps":25}
            assets={}
            if mode=="flux":
                keys=sorted(k for k in record["bindings"] if k.startswith("reference_"))
                if len(references)<len(keys): raise ValueError("Supply all required identity references")
                assets=dict(zip(keys,map(Path,references)))
            else:
                assets["image"]=image
                if mode=="a2v":
                    from .media import vocal_clip
                    audio=work/"smoke-vocals.wav"
                    vocal_clip(Path(vocals),{"start_frame":0,"end_frame":49},audio,output_frames=49)
                    assets["audio"]=audio
            values={k:v for k,v in values.items() if k in record["bindings"]}
            graph,identity,node=registry.prepare(mode,config[mode],values,assets)
            comfy.unload()
            output=comfy.generate(graph,cancel,node,"image" if mode=="flux" else "video",timeout=1800)
            saved=work/(mode+output.suffix)
            shutil.copyfile(output,saved)
            if mode=="flux":
                from PIL import Image
                with Image.open(saved) as im:
                    dimensions=list(im.size)
                    im.verify()
                if dimensions!=[values["width"],values["height"]]: raise RuntimeError(f"Unexpected image dimensions: {dimensions}")
                image=saved
                media={"dimensions":dimensions}
            else:
                duration=probe(saved,"v")
                if abs(float(duration)-49/25)>2/25: raise RuntimeError(f"Unexpected video duration: {duration}")
                media={"duration_seconds":float(duration)}
            report["results"].append({"mode":mode,"file":str(saved),"sha256":digest(saved),"inputs":identity,"media":media,"elapsed_seconds":round(time.monotonic()-started,2),"hardware":telemetry.read()})
            atomic_json(work/"report.json",report)
        report["status"]="complete"
        report.pop("active_mode",None)
    except BaseException as exc:
        report.update(status="failed",error=str(exc))
        raise
    finally:
        atomic_json(work/"report.json",report)
    return report

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--root",required=True)
    parser.add_argument("--comfy",required=True)
    parser.add_argument("--work",required=True)
    parser.add_argument("--reference",action="append",required=True)
    parser.add_argument("--vocals",required=True)
    parser.add_argument("--modes",nargs="+",choices=["flux","i2v","a2v"],default=["flux","i2v","a2v"])
    args=parser.parse_args()
    print(json.dumps(smoke(args.root,args.comfy,args.work,args.reference,args.vocals,args.modes),indent=2))

if __name__=="__main__": main()
