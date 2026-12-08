"""Persistent sequential generation queue; one active worker per Studio process."""
import threading
import time
from .store import atomic_json, identifier, fingerprint
import json

class Cancelled(Exception): pass

class GenerationQueue:
    def __init__(self,project):
        self.project=project
        self.lock=threading.Lock()
        self.cancel_event=threading.Event()

    def path(self,pid,kind):
        if kind not in ("image","video"): raise ValueError("Invalid queue kind")
        return self.project.project(pid)/("queue-"+kind+".json")

    def read(self,pid,kind):
        p=self.path(pid,kind)
        return json.loads(p.read_text()) if p.exists() else {"items":[]}

    def recover(self):
        """Reconcile interrupted queue manifests at startup without launching GPU work."""
        recovered=0
        for manifest in self.project.root.glob("*/queue-*.json"):
            pid=manifest.parent.name
            kind=manifest.stem.removeprefix("queue-")
            if kind not in ("image","video") or not (manifest.parent/"project.json").is_file(): continue
            state=self.read(pid,kind)
            changed=False
            for item in state["items"]:
                if item["status"] not in ("running","pending"): continue
                # A crash can happen after the result commit but before the queue update.
                existing=self.project.reusable(pid,item["scene"],kind,item["inputs"])
                if existing:
                    item.update(status="complete",version=existing[0]["version"],reused=True)
                else:
                    item.update(status="interrupted",error="Runtime stopped before completion; rerun to resume")
                item["finished"]=time.time()
                changed=True
                recovered+=1
            if changed: atomic_json(manifest,state)
        return recovered

    def cancel(self):
        self.cancel_event.set()

    def run(self,pid,kind,jobs,generate,force=False,reset_cancel=True):
        """generate(job, cancellation_event) returns a local media path.
        Caller supplies full immutable input fingerprints, including asset and workflow hashes."""
        if not self.lock.acquire(blocking=False): raise RuntimeError("Generation already active")
        try:
            if reset_cancel: self.cancel_event.clear()
            state={"kind":kind,"items":[{"scene":identifier(j["scene"]),"inputs":j["inputs"],"status":"pending"} for j in jobs]}
            if len({x["scene"] for x in state["items"]})!=len(jobs): raise ValueError("Duplicate queue scenes")
            path=self.path(pid,kind)
            atomic_json(path,state)
            for item,job in zip(state["items"],jobs):
                if self.cancel_event.is_set(): break
                existing=self.project.reusable(pid,item["scene"],kind,item["inputs"])
                if existing and not force:
                    item.update(status="complete",version=existing[0]["version"],reused=True)
                    atomic_json(path,state)
                    continue
                item.update(status="running",started=time.time())
                atomic_json(path,state)
                try:
                    output=generate(job,self.cancel_event)
                    record=self.project.commit_result(pid,item["scene"],kind,output,item["inputs"])
                    item.update(status="complete",version=record["version"],reused=False)
                except Cancelled:
                    item["status"]="cancelled"
                    self.cancel_event.set()
                except Exception as exc:
                    item.update(status="failed",error=str(exc))
                finally:
                    item["finished"]=time.time()
                    atomic_json(path,state)
            if self.cancel_event.is_set():
                for item in state["items"]:
                    if item["status"]=="pending": item["status"]="cancelled"
                atomic_json(path,state)
            return state
        finally:
            self.lock.release()
