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

    def flux_variant(self,version,count,variants=None):
        """Resolve missing variants from the registered base graph, not stale project defaults."""
        if type(count) is not int or not 0<=count<=4: raise ValueError("FLUX reference count must be 0–4")
        base=self.load("flux",version)
        from .flux_graph import flux_graph,register_flux
        def model_names(record):
            graph=record["graph"]
            return {key:graph[node]["inputs"][field] for key,node,field in (
                ("transformer","1","unet_name"),("encoder","2","clip_name"),("vae","3","vae_name"))}
        try:
            models=model_names(base)
            expected,bindings,node=flux_graph(models,sum(k.startswith("reference_") for k in base["bindings"]))
        except (KeyError,TypeError,ValueError) as exc:
            raise ValueError("Selected FLUX graph is not a supported bundled workflow; choose a compatible registered FLUX workflow") from exc
        # Do not silently substitute a different model or a custom graph.
        if base["graph"]!=expected or base["bindings"]!=bindings or base["output_node"]!=node:
            raise ValueError("Selected FLUX graph differs from the bundled graph; cannot safely derive reference variants")
        target_graph,target_bindings,target_node=flux_graph(models,count)
        for candidate in (version,(variants or {}).get(str(count))):
            if not candidate: continue
            try:
                row=self.load("flux",candidate)
                if row["graph"]==target_graph and row["bindings"]==target_bindings and row["output_node"]==target_node:
                    return candidate
            except (OSError,ValueError,KeyError,TypeError): pass
        resolved=register_flux(self,models,base["provenance"]["revision"],count)
        self.comfy.log(f"Registered missing FLUX variant: {count} references, {resolved[:12]}")
        return resolved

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
