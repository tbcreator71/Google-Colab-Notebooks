"""Local ComfyUI API adapter. Requires reviewed API-format graphs and binding maps."""
import copy
import json
import shutil
import time
import uuid
from pathlib import Path
import requests
from .queue import Cancelled
from .store import digest, fingerprint

def bind(graph, bindings, values):
    graph=copy.deepcopy(graph)
    if not graph or any(not isinstance(n,dict) or "class_type" not in n or "inputs" not in n for n in graph.values()):
        raise ValueError("Expected API-format ComfyUI graph, not editor workflow")
    if set(values)!=set(bindings):
        raise ValueError("Workflow binding values must match declared bindings")
    for name,value in values.items():
        targets=bindings[name]
        if not targets: raise ValueError("Empty binding: "+name)
        for node,field in targets:
            inputs=graph[str(node)]["inputs"]
            if field not in inputs: raise ValueError(f"Unknown binding {node}.{field}")
            inputs[field]=value
    return graph

class Comfy:
    def __init__(self,root,port=8188,log=print):
        self.root=Path(root).resolve()
        self.base=f"http://127.0.0.1:{int(port)}"
        self.http=requests.Session()
        self.http.trust_env=False
        self.log=log

    def request(self,method,path,**kwargs):
        r=self.http.request(method,self.base+path,timeout=30,**kwargs)
        r.raise_for_status()
        return r

    def info(self):
        return self.request("GET","/object_info").json()

    def validate(self,graph):
        info=self.info()
        missing={n["class_type"] for n in graph.values()}-set(info)
        if missing: raise ValueError("Missing ComfyUI nodes: "+", ".join(sorted(missing)))
        for key,node in graph.items():
            schema=info[node["class_type"]]["input"]
            allowed=set(schema.get("required",{}))|set(schema.get("optional",{}))
            unknown=set(node["inputs"])-allowed
            if unknown: raise ValueError(f"Node {key}: unknown inputs {unknown}")

    def stage(self,source):
        source=Path(source)
        suffix=source.suffix.lower()
        if suffix not in (".png",".jpg",".jpeg",".webp",".wav",".flac",".mp3"):
            raise ValueError("Unsupported input type")
        name="alina/"+digest(source)+suffix
        target=self.root/"input"/name
        target.parent.mkdir(parents=True,exist_ok=True)
        if not target.exists() or digest(target)!=digest(source):
            tmp=target.with_name(uuid.uuid4().hex+".partial")
            shutil.copyfile(source,tmp)
            if digest(tmp)!=digest(source): raise IOError("Staging checksum mismatch")
            tmp.replace(target)
        return name

    def idle(self):
        q=self.request("GET","/queue").json()
        return not q["queue_running"] and not q["queue_pending"]

    def unload(self):
        if not self.idle(): raise RuntimeError("ComfyUI busy")
        self.request("POST","/free",json={"unload_models":True,"free_memory":True})

    def cancel(self,pid):
        self.request("POST","/queue",json={"delete":[pid]})
        q=self.request("GET","/queue").json()
        if any(len(x)>1 and x[1]==pid for x in q["queue_running"]):
            self.request("POST","/interrupt",json={"prompt_id":pid})
        deadline=time.monotonic()+120
        while time.monotonic()<deadline:
            q=self.request("GET","/queue").json()
            if not any(len(x)>1 and x[1]==pid for x in q["queue_running"]+q["queue_pending"]): return
            time.sleep(1)
        raise TimeoutError("ComfyUI cancellation not confirmed")

    def generate(self,graph,cancel,output_node,kind,timeout=3600):
        self.validate(graph)
        if cancel.is_set(): raise Cancelled()
        if not self.idle(): raise RuntimeError("ComfyUI must be idle before Studio submission")
        client=uuid.uuid4().hex
        result=self.request("POST","/prompt",json={"prompt":graph,"client_id":client}).json()
        pid=result["prompt_id"]
        self.log(f"Submitted {pid}, graph {fingerprint(graph)}")
        deadline=time.monotonic()+timeout
        last=0
        while time.monotonic()<deadline:
            if cancel.is_set():
                self.cancel(pid)
                raise Cancelled()
            history=self.request("GET","/history/"+pid).json().get(pid)
            if history:
                status=history.get("status",{})
                if status.get("status_str")!="success":
                    raise RuntimeError("ComfyUI execution failed: "+str(status))
                return self.output(history,output_node,kind)
            if time.monotonic()-last>=15:
                self.log("Waiting for ComfyUI prompt "+pid)
                last=time.monotonic()
            cancel.wait(2)
        self.cancel(pid)
        raise TimeoutError("Generation timed out")

    def output(self,history,node,kind):
        suffixes={ "image":{".png",".jpg",".jpeg",".webp"}, "video":{".mp4",".mkv",".webm"} }[kind]
        entries=history["outputs"][str(node)]
        found=[]
        for items in entries.values():
            if not isinstance(items,list): continue
            for item in items:
                if not isinstance(item,dict) or item.get("type")!="output" or "filename" not in item: continue
                root=(self.root/"output").resolve()
                p=(root/item.get("subfolder","")/item["filename"]).resolve()
                if not p.is_relative_to(root): raise ValueError("Unsafe output path")
                if p.suffix.lower() in suffixes and p.is_file(): found.append(p)
        if len(found)!=1: raise ValueError(f"Expected one {kind} output, got {len(found)}")
        return found[0]
