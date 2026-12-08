"""Startup diagnostics for local installed models and registered workflows."""
import json
from pathlib import Path
from .store import digest
from .workflows import Workflows
from .comfy import Comfy

def readiness(root,comfy_root,inventory,verify_hashes=False,comfy=None):
    root,comfy_root=Path(root),Path(comfy_root).resolve()
    report={"models":[],"workflows":[],"ready":False}
    model_root=(comfy_root/"models").resolve()
    for family,rows in inventory.items():
        for row in rows:
            target=(model_root/row["target"]).resolve()
            entry={"family":family,"target":row["target"],"revision":row.get("resolved_revision"),"status":"ok"}
            if not target.is_relative_to(model_root):
                entry.update(status="error",error="Unsafe model path")
            elif not target.is_file() or target.stat().st_size!=row["size"]:
                entry.update(status="error",error="Missing or incomplete model")
            elif verify_hashes and digest(target)!=row.get("sha256"):
                entry.update(status="error",error="SHA256 mismatch")
            report["models"].append(entry)
    defaults_path=root/"_generation_defaults.json"
    if not defaults_path.exists():
        report["error"]="Generation defaults not registered"
        return report
    defaults=json.loads(defaults_path.read_text())
    registry=Workflows(root/"_workflows",comfy or Comfy(comfy_root))
    for mode in ("flux","a2v","i2v"):
        if mode not in defaults: continue
        entry={"mode":mode,"version":defaults[mode],"status":"ok"}
        try:
            record=registry.load(mode,defaults[mode])
            registry.comfy.validate(record["graph"],check_assets=False)
        except Exception as exc:
            entry.update(status="error",error=str(exc))
        report["workflows"].append(entry)
    if "flux" in defaults:
        for count in range(5):
            version=defaults.get("flux_variants",{}).get(str(count))
            entry={"mode":"flux","reference_count":count,"version":version,"status":"ok"}
            try:
                if not version: raise ValueError("Missing FLUX variant")
                record=registry.load("flux",version)
                if sum(k.startswith("reference_") for k in record["bindings"])!=count: raise ValueError("Incorrect FLUX reference bindings")
                registry.comfy.validate(record["graph"],check_assets=False)
            except Exception as exc: entry.update(status="error",error=str(exc))
            report["workflows"].append(entry)
    report["ready"]=bool(report["models"] and report["workflows"]) and all(x["status"]=="ok" for x in report["models"]+report["workflows"])
    return report
