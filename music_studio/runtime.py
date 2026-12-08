"""Local-only model installation with pinned HF revisions and size preflight."""
import os
import shutil
import subprocess
from pathlib import Path
import json

def preflight(root, require_l4=True):
    root=Path(root).resolve()
    root.mkdir(parents=True,exist_ok=True)
    if not root.is_relative_to(Path("/content")) or root.is_relative_to(Path("/content/drive")):
        raise ValueError("Model workspace must be local Colab SSD")
    rows=subprocess.check_output(["nvidia-smi","--query-gpu=name,memory.total","--format=csv,noheader,nounits"],text=True,timeout=20).strip().splitlines()
    if not rows: raise RuntimeError("No GPU")
    name, vram=rows[0].rsplit(",",1)
    ram=int(next(x.split()[1] for x in Path("/proc/meminfo").read_text().splitlines() if x.startswith("MemTotal:")))*1024
    report={"gpu":name.strip(),"vram_mib":int(vram),"ram_gib":round(ram/2**30,2),"free_gib":round(shutil.disk_usage(root).free/2**30,2)}
    print(json.dumps(report),flush=True)
    if require_l4 and ("L4" not in name or int(vram)<22000): raise RuntimeError("Select L4 runtime")
    return report

def local_caches(root):
    root=Path(root).resolve()
    if not root.is_relative_to(Path("/content")) or root.is_relative_to(Path("/content/drive")): raise ValueError("Local SSD required")
    for key,sub in {"HF_HOME":"hf","HF_HUB_CACHE":"hf/hub","TORCH_HOME":"torch","XDG_CACHE_HOME":"xdg","MODELSCOPE_CACHE":"modelscope"}.items():
        os.environ[key]=str(root/sub)

def install_models(entries,comfy,token=None,reserve_gib=12,on_verified=None):
    from huggingface_hub import HfApi, hf_hub_download, hf_hub_url, get_hf_file_metadata
    import hashlib
    comfy=Path(comfy).resolve()
    if not comfy.is_relative_to(Path("/content")) or comfy.is_relative_to(Path("/content/drive")): raise ValueError("Local SSD required")
    api=HfApi()
    inventory=[]
    def checksum(p):
        h=hashlib.sha256()
        with p.open("rb") as f:
            for chunk in iter(lambda:f.read(8*1024*1024),b""): h.update(chunk)
        return h.hexdigest()
    revisions={}
    targets=set()
    for entry in entries:
        revision=entry["revision"]
        key=(entry["repo"],revision)
        if key not in revisions:
            revisions[key]=api.model_info(entry["repo"],revision=revision,token=token).sha
        sha=revisions[key]
        metadata=get_hf_file_metadata(hf_hub_url(entry["repo"],entry["file"],revision=sha),token=token)
        if metadata.size is None: raise ValueError("Unknown upstream size")
        dest=(comfy/"models"/entry["target"]).resolve()
        if not dest.is_relative_to(comfy/"models"): raise ValueError("Unsafe model target")
        if dest in targets: raise ValueError("Duplicate model target: "+str(dest))
        targets.add(dest)
        etag=metadata.etag.strip('"') if metadata.etag else ""
        expected=etag if len(etag)==64 and all(c in "0123456789abcdef" for c in etag) else None
        valid=dest.is_file() and dest.stat().st_size==metadata.size and expected is not None and checksum(dest)==expected
        inventory.append((entry,sha,metadata.size,dest,expected,valid))
    # Download directly into the model directory, avoiding a second full HF cache copy.
    required=sum(size for _,_,size,_,_,valid in inventory if not valid)+reserve_gib*2**30
    print(f"Model installation requires {required/2**30:.1f} GiB including {reserve_gib} GiB reserve",flush=True)
    if shutil.disk_usage(comfy).free<required: raise RuntimeError(f"Insufficient local disk: conservative requirement {required/2**30:.1f} GiB")
    records=[]
    for e,sha,size,dest,expected,valid in inventory:
        print(("Reusing " if valid else "Downloading ")+e["repo"]+"/"+e["file"],flush=True)
        if not valid:
            staging=comfy/".model-downloads"/sha
            staging.mkdir(parents=True,exist_ok=True)
            src=Path(hf_hub_download(e["repo"],e["file"],revision=sha,token=token,local_dir=staging))
            if src.stat().st_size!=size or (expected and checksum(src)!=expected): raise IOError("Model verification failed")
            dest.parent.mkdir(parents=True,exist_ok=True)
            os.replace(src,dest)
        record=dict(e,resolved_revision=sha,size=size,sha256=expected or checksum(dest))
        records.append(record)
        if on_verified is not None: on_verified(record)
    return records
