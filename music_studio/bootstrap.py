"""Register bundled generation graphs against the actual installed model inventory."""
import json
from pathlib import Path
from .store import atomic_json
from .workflows import Workflows
from .comfy import Comfy
from .ltx_graph import register_a2v,register_i2v
from .flux_graph import register_flux

def bootstrap(root,comfy_root,inventory,provenance,reference_count=2):
    comfy_root=Path(comfy_root)
    registry=Workflows(Path(root)/"_workflows",Comfy(comfy_root))
    def model(family,prefix,contains):
        rows=[r for r in inventory.get(family,[]) if r["target"].startswith(prefix+"/") and contains in Path(r["target"]).name]
        if len(rows)!=1: raise ValueError(f"Expected one installed {family} {contains}, found {len(rows)}")
        r=rows[0]
        path=comfy_root/"models"/r["target"]
        if not path.is_file() or path.stat().st_size!=r["size"]: raise ValueError("Missing or incomplete model: "+str(path))
        return Path(r["target"]).name
    defaults={"model_inventory":inventory,"references":{f"reference_{i}":f"reference_{i}" for i in range(1,reference_count+1)},"settings":{}}
    if inventory.get("flux"):
        models={"transformer":model("flux","diffusion_models","flux-2-klein-4b"),"encoder":model("flux","text_encoders","qwen_3_4b"),"vae":model("flux","vae","flux2-vae")}
        defaults["flux_variants"]={str(count):register_flux(registry,models,provenance["flux"]["revision"],count) for count in range(5)}
        defaults["flux"]=defaults["flux_variants"][str(reference_count)]
        defaults["settings"]["flux"]={"width":1280,"height":720,"spatial_multiple":16}
    if inventory.get("ltx"):
        models={"transformer":model("ltx","diffusion_models","distilled-transformer"),"encoder":model("ltx","text_encoders","gemma4-12b"),"video_vae":model("ltx","vae","video-vae-conv"),"audio_vae":model("ltx","vae","audio-vae"),"upscaler":model("ltx","latent_upscale_models","spatial-upscaler")}
        defaults["a2v"]=register_a2v(registry,models,provenance["a2v"]["revision"])
        defaults["i2v"]=register_i2v(registry,models,provenance["i2v"]["revision"])
        for mode in ("a2v","i2v"): defaults["settings"][mode]={"width":1280,"height":720}
    if not any(k in defaults for k in ("flux","a2v","i2v")): raise ValueError("No installed generation models")
    atomic_json(Path(root)/"_generation_defaults.json",defaults)
    return defaults
