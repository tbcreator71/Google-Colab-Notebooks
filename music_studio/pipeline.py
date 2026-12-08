"""Orchestrates project, registered workflows, generation and export."""
import tempfile
from pathlib import Path
from .media import vocal_clip
from .workflows import aligned_video_settings
from .store import digest
from .queue import Cancelled
from .artists import Artists
from .director import effective_prompt

class Pipeline:
    def __init__(self,project,workflows,queue,work):
        self.project=project
        self.workflows=workflows
        self.queue=queue
        self.work=Path(work)

    def plan(self,pid,scene,kind,config,tmp):
        if self.queue.lock.locked() and self.queue.cancel_event.is_set(): raise Cancelled()
        if kind=="video" and scene["mode"] not in ("singing","cinematic"): raise ValueError("Classify scene "+scene["id"]+" first")
        mode="flux" if kind=="image" else {"singing":"a2v","cinematic":"i2v"}[scene["mode"]]
        if mode not in config: raise ValueError("Missing registered workflow: "+mode)
        version=config[mode]
        record=self.workflows.load(mode,version)
        settings=config.get("settings",{}).get(mode,{})
        settings=dict(settings)
        two_stage=record["provenance"].get("adaptation","").endswith("stage-one dimensions")
        if two_stage:
            settings["spatial_multiple"]=64
        values=aligned_video_settings(scene,**settings)
        values['prompt']=effective_prompt(scene,kind)
        if two_stage:
            values["width"]//=2
            values["height"]//=2
        assets={}
        if kind=="image":
            refs=config.get("references",{})
            for key in record["bindings"]:
                if key.startswith("reference_"):
                    role=scene.get("references",{}).get(key,refs.get(key))
                    if not role: raise ValueError("Missing reference "+key)
                    project_data=self.project.read(pid)
                    artist=project_data.get("artist",{})
                    if role in project_data["assets"]:
                        assets[key]=self.project.asset_path(pid,role)
                    elif role in artist.get("references",{}):
                        assets[key]=Artists(self.project.root).reference(artist["id"],artist["references"][role],role)
                    else: raise ValueError("Missing project or artist reference: "+role)
        else:
            if scene.get("keyframe_role"):
                assets["image"]=self.project.asset_path(pid,scene["keyframe_role"])
            else:
                image=self.plan(pid,scene,"image",config,tmp)
                result=self.project.effective(pid,scene["id"],"image",image["inputs"])
                if not result: raise ValueError("Generate keyframe first: "+scene["id"])
                assets["image"]=self.project.result_path(pid,result)
            if mode=="a2v":
                path=Path(tmp)/(scene["id"]+".wav")
                if not path.exists(): vocal_clip(self.project.asset_path(pid,"vocals"),scene,path,output_frames=values["frames"])
                assets["audio"]=path
        values={k:v for k,v in values.items() if k in record["bindings"]}
        for k,v in config.get("extra",{}).get(mode,{}).items():
            if k in values or k in assets: raise ValueError("Extra binding conflicts: "+k)
            values[k]=v
        graph,identity,node=self.workflows.prepare(mode,version,values,assets)
        inventory=config["model_inventory"]
        identity["model_inventory"]=inventory.get("flux" if mode=="flux" else "ltx",inventory) if isinstance(inventory,dict) else inventory
        identity["timeline_interval"]=[scene["start_frame"],scene["end_frame"]] if kind=="video" else None
        return {"scene":scene["id"],"inputs":identity,"graph":graph,"node":node}

    def jobs(self,pid,kind,config,tmp,selected=None):
        scenes=self.project.read(pid)["scenes"]
        if not scenes: raise ValueError("Initialize timeline first")
        if selected is not None:
            if not selected or not set(selected).issubset({s["id"] for s in scenes}): raise ValueError("Unknown scene selection")
            scenes=[s for s in scenes if s["id"] in selected]
        if not config.get("model_inventory"): raise ValueError("Record installed model inventory")
        jobs=[]
        for scene in scenes:
            if self.queue.cancel_event.is_set(): raise Cancelled()
            jobs.append(self.plan(pid,scene,kind,config,tmp))
        return jobs

    def generate(self,pid,kind,config,selected=None,force=False):
        with tempfile.TemporaryDirectory(dir=self.work) as tmp:
            jobs=self.jobs(pid,kind,config,tmp,selected)
            def run(job,cancel):
                if cancel.is_set(): raise Cancelled()
                return self.workflows.comfy.generate(job["graph"],cancel,job["node"],kind)
            # ComfyUI manages its own model residency. Avoid evicting warm weights on every batch.
            if not self.workflows.comfy.idle(): raise RuntimeError("ComfyUI must be idle before generation")
            return self.queue.run(pid,kind,jobs,run,force,reset_cancel=False)

    def export(self,pid,config,height):
        with tempfile.TemporaryDirectory(dir=self.work) as tmp:
            jobs=self.jobs(pid,"video",config,tmp)
            if self.queue.cancel_event.is_set(): raise Cancelled()
            return self.project.export(pid,{j["scene"]:j["inputs"] for j in jobs},self.work,height,cancel=self.queue.cancel_event,log=self.workflows.comfy.log)
