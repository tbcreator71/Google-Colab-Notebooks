"""Fetch official editor workflows at resolved Git revisions; never treat editor JSON as API graphs."""
import json
import subprocess
from pathlib import Path
from .store import atomic_json,digest

SOURCES=[
 ("ltx","https://github.com/Lightricks/ComfyUI-LTXVideo.git","master",{
 "a2v":"example_workflows/2.5/LTX-2.5_A2V_Two_Stage_Distilled.json",
 "i2v":"example_workflows/2.5/LTX-2.5_T2V_I2V_Two_Stage_Distilled.json"}),
 ("flux","https://github.com/Comfy-Org/workflow_templates.git","main",{
 "flux":"templates/image_flux2_fp8.json"})
]

def install_templates(work,comfy):
    import requests
    work=Path(work); comfy=Path(comfy)
    dest=comfy/"user/default/workflows/ALINA"
    dest.mkdir(parents=True,exist_ok=True)
    records={}
    for family,url,ref,paths in SOURCES:
        result=subprocess.check_output(["git","ls-remote",url,"refs/heads/"+ref],text=True,timeout=60).strip()
        sha=result.split()[0]
        if len(sha)!=40: raise RuntimeError("Cannot resolve upstream revision")
        raw=url.removesuffix(".git").replace("https://github.com/","https://raw.githubusercontent.com/")
        for mode,path in paths.items():
            source=f"{raw}/{sha}/{path}"
            response=requests.get(source,timeout=60)
            response.raise_for_status()
            graph=response.json()
            if not isinstance(graph,dict) or not isinstance(graph.get("nodes"),list):
                raise ValueError("Unexpected editor workflow format: "+mode)
            target=dest/(mode+"-"+sha[:12]+".json")
            atomic_json(target,graph)
            records[mode]={"source":source,"revision":sha,"file":str(target),"sha256":digest(target),"format":"editor","api_ready":False}
    atomic_json(work/"upstream-workflows.json",records)
    return records
