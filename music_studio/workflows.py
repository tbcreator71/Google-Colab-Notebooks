"""Reviewed API workflow registration and deterministic scene input binding."""
import json
from pathlib import Path
from .store import fingerprint, identifier, atomic_json, digest
from .comfy import bind
from .media import vocal_clip

REQUIRED={
    "flux":{"prompt","seed","width","height"},
    "a2v":{"prompt","seed","width","height","frames","fps","image","audio"},
    "i2v":{"prompt","seed","width","height","frames","fps","image"},
}

class Workflows:
    def __init__(self,root,comfy):
        self.root=Path(root)
        self.root.mkdir(parents=True,exist_ok=True)
        self.comfy=comfy

    def register(self,mode,graph,bindings,output_node,provenance):
        if mode not in REQUIRED: raise ValueError("Unknown workflow mode")
        if not REQUIRED[mode].issubset(bindings): raise ValueError("Missing required bindings")
        if mode=="flux" and not any(k.startswith("reference_") for k in bindings) and provenance.get("reference_count")!=0:
            raise ValueError("FLUX workflow must support reference conditioning")
        if str(output_node) not in graph: raise ValueError("Missing output node")
        defaults={}
        for name,targets in bindings.items():
            if not targets: raise ValueError("Empty binding")
            node,field=targets[0]
            defaults[name]=graph[str(node)]["inputs"][field]
        bind(graph,bindings,defaults)
        self.comfy.validate(graph,check_assets=False)
        if not provenance.get("source") or not provenance.get("revision"):
            raise ValueError("Record upstream source and revision")
        record={"mode":mode,"graph":graph,"bindings":bindings,"output_node":str(output_node),"provenance":provenance}
        version=fingerprint(record)
        path=self.root/(mode+"-"+version+".json")
        if not path.exists(): atomic_json(path,record)
        return version

    def load(self,mode,version):
        if mode not in REQUIRED: raise ValueError("Unknown mode")
        record=json.loads((self.root/(mode+"-"+identifier(version)+".json")).read_text())
        if fingerprint(record)!=version: raise IOError("Workflow integrity mismatch")
        return record

    def prepare(self,mode,version,values,assets):
        record=self.load(mode,version)
        values=dict(values)
        asset_hashes={}
        for key,path in assets.items():
            if key in values: raise ValueError("Asset conflicts with scalar binding")
            asset_hashes[key]=digest(path)
            values[key]=self.comfy.stage(path)
        graph=bind(record["graph"],record["bindings"],values)
        self.comfy.validate(graph)
        identity={"workflow":version,"mode":mode,"values":{k:v for k,v in values.items() if k not in assets},"assets":asset_hashes,"graph":fingerprint(graph)}
        return graph,identity,record["output_node"]

def aligned_video_settings(scene,width=1280,height=720,spatial_multiple=32,temporal_multiple=8):
    """Candidate alignment; override using the actual reviewed graph's constraints."""
    if min(width,height,spatial_multiple,temporal_multiple)<1: raise ValueError("Invalid dimensions")
    wanted=scene["end_frame"]-scene["start_frame"]
    if wanted<1: raise ValueError("Empty scene")
    return {"width":((width+spatial_multiple-1)//spatial_multiple)*spatial_multiple,
            "height":((height+spatial_multiple-1)//spatial_multiple)*spatial_multiple,
            "frames":((wanted-1+temporal_multiple-1)//temporal_multiple)*temporal_multiple+1,
            "fps":25,"seed":scene["seed"],"prompt":scene["prompt"]}
