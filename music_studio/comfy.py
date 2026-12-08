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
        if not r.ok and path=="/prompt":
            raise RuntimeError(f"ComfyUI prompt rejected (HTTP {r.status_code}): {r.text[:3000]}")
        r.raise_for_status()
        return r

    def info(self):
        return self.request("GET","/object_info").json()

    def validate(self,graph,check_assets=True):
        info=self.info()
        missing={n["class_type"] for n in graph.values()}-set(info)
        if missing: raise ValueError("Missing ComfyUI nodes: "+", ".join(sorted(missing)))
        for key,node in graph.items():
            schema=info[node["class_type"]]["input"]
            allowed=set(schema.get("required",{}))|set(schema.get("optional",{}))
            unknown=set(node["inputs"])-allowed
            if unknown: raise ValueError(f"Node {key}: unknown inputs {unknown}")
            absent=set(schema.get("required",{}))-set(node["inputs"])
            if absent: raise ValueError(f"Node {key}: missing required inputs {absent}")
            fields={**schema.get("required",{}),**schema.get("optional",{})}
            for field,value in node["inputs"].items():
                spec=fields[field]
                if not isinstance(spec,(list,tuple)) or not spec: continue
                expected=spec[0]
                if isinstance(value,list) and len(value)==2 and isinstance(value[0],str) and type(value[1]) is int:
                    source,index=value
                    if source not in graph: raise ValueError(f"Node {key}.{field}: missing source {source}")
                    outputs=info[graph[source]["class_type"]].get("output",[])
                    if not 0<=index<len(outputs): raise ValueError(f"Node {key}.{field}: invalid output index {index}")
                elif isinstance(expected,list):
                    if node["class_type"] in ("LoadImage","LoadAudio") and field in ("image","audio"):
                        if not check_assets: continue
                        # ComfyUI's dynamic choices can omit subfolders or be cached.
                        # Verify the actual input file, not the UI dropdown enumeration.
                        if isinstance(value,str) and value.startswith(("alina/","alina_")):
                            root=(self.root/"input").resolve()
                            path=(root/value).resolve()
                            if not path.is_relative_to(root) or not path.is_file():
                                raise ValueError(f"Node {key}.{field}: staged input missing: {value}")
                            if not path.stat().st_size:
                                raise ValueError(f"Node {key}.{field}: staged input empty: {value}")
                            if value not in expected:
                                self.log(f"Node {key}.{field}: staged file verified but omitted from ComfyUI choice list: {value}")
                            continue
                    if value not in expected: raise ValueError(f"Node {key}.{field}: unavailable choice {value!r}")

    def stage(self,source):
        source=Path(source)
        suffix=source.suffix.lower()
        if suffix not in (".png",".jpg",".jpeg",".webp",".wav",".flac",".mp3"):
            raise ValueError("Unsupported input type")
        checksum=digest(source)
        # Built-in LoadImage enumerates top-level input files in some ComfyUI revisions.
        name="alina_"+checksum+suffix
        target=self.root/"input"/name
        target.parent.mkdir(parents=True,exist_ok=True)
        if not target.exists() or digest(target)!=checksum:
            tmp=target.with_name(uuid.uuid4().hex+".partial")
            shutil.copyfile(source,tmp)
            if digest(tmp)!=checksum: raise IOError("Staging checksum mismatch")
            tmp.replace(target)
        if not target.is_file() or digest(target)!=checksum:
            raise IOError("Staged input verification failed: "+name)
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
        started=time.monotonic()
        deadline=started+timeout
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
                self.log(f"ComfyUI prompt {pid}: elapsed {time.monotonic()-started:.0f}s; awaiting execution result")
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
