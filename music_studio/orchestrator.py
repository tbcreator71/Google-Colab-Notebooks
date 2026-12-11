"""Persistent run engine. Stage services are injected; no HTTP or GPU dependencies."""
import copy
import json
import threading
import time
import uuid
from dataclasses import dataclass
from .store import atomic_json, fingerprint, identifier
from .queue import Cancelled

SCHEMA=1

class Blocked(Exception):
    """User input or review is required before proceeding."""

@dataclass(frozen=True)
class Stage:
    name: str
    inputs: object
    execute: object
    verify: object

class Runs:
    def __init__(self,project):
        self.project=project
        self.lock=threading.RLock()
        self.active={}

    def folder(self,pid):
        self.project.read(pid)
        folder=self.project.project(pid)/"production-runs"
        folder.mkdir(exist_ok=True)
        return folder

    def path(self,pid,rid):
        return self.folder(pid)/(identifier(rid)+".json")

    def read(self,pid,rid):
        with self.lock:
            row=json.loads(self.path(pid,rid).read_text())
            if row["schema"]!=SCHEMA or row["project"]!=pid or row["id"]!=rid:
                raise ValueError("Invalid production run manifest")
            return row

    def save(self,row):
        with self.lock:
            row["updated"]=time.time()
            row["revision"]+=1
            atomic_json(self.path(row["project"],row["id"]),row)

    def create(self,pid,options,anchor):
        # The caller constructs an allowlisted options/anchor object; never pass credentials.
        with self.lock:
            rid=uuid.uuid4().hex
            row=dict(schema=SCHEMA,id=rid,project=pid,options=copy.deepcopy(options),
                     anchor=copy.deepcopy(anchor),status="pending",stage=None,
                     stages={},attempts=[],created=time.time(),revision=0)
            self.save(row)
            return copy.deepcopy(row)

    def list(self,pid):
        rows=[self.read(pid,p.stem) for p in self.folder(pid).glob("*.json")]
        return sorted(rows,key=lambda r:r["created"],reverse=True)

    def recover(self):
        count=0
        for manifest in self.project.root.glob("*/production-runs/*.json"):
            pid=manifest.parent.parent.name
            row=self.read(pid,manifest.stem)
            if row["status"]=="running":
                row.update(status="interrupted",error="Runtime stopped; resume to verify completed work")
                if row["stage"] in row["stages"]:
                    entry=row["stages"][row["stage"]]
                    if entry["status"]=="running": entry["status"]="interrupted"
                if row["attempts"]:
                    row["attempts"][-1].update(status="interrupted",finished=time.time())
                self.save(row)
                count+=1
        return count

    def execute(self,pid,rid,stages,anchor,cancel,notify=lambda row:None):
        """Caller owns Studio's operation lock. Each stage verifies its persisted output.
        Stage inputs/verify must be read-only; execute must be idempotent on retry.
        """
        names=[identifier(s.name) for s in stages]
        if not names or len(set(names))!=len(names): raise ValueError("Invalid stages")
        key=(pid,rid)
        with self.lock:
            row=self.read(pid,rid)
            if key in self.active: raise RuntimeError("Run already active")
            if fingerprint(row["anchor"])!=fingerprint(anchor):
                raise Blocked("Production inputs changed; start a new run")
            self.active[key]=True
        def publish():
            self.save(row)
            notify(copy.deepcopy(row))
        try:
            row.update(status="running",error=None,stage=None)
            row["attempts"].append(dict(started=time.time(),status="running"))
            publish()
            outputs={}
            downstream_stale=False
            for stage in stages:
                if cancel.is_set(): raise Cancelled()
                row["stage"]=stage.name
                # Stage callbacks recompute identity from current verified dependencies.
                input_id=fingerprint(stage.inputs(copy.deepcopy(outputs)))
                previous=row["stages"].get(stage.name,{})
                if (not downstream_stale and previous.get("status")=="complete"
                    and previous.get("input")==input_id
                    and stage.verify(previous.get("output"))):
                    outputs[stage.name]=previous["output"]
                    continue
                downstream_stale=True
                entry=dict(status="running",input=input_id,started=time.time())
                row["stages"][stage.name]=entry
                publish()
                output=stage.execute(copy.deepcopy(outputs),cancel)
                if cancel.is_set(): raise Cancelled()
                if not stage.verify(output): raise RuntimeError("Stage output failed verification: "+stage.name)
                entry.update(status="complete",output=output,finished=time.time())
                outputs[stage.name]=output
                publish()
            row.update(status="complete",stage=None)
        except (Cancelled,Blocked,Exception) as exc:
            status="cancelled" if isinstance(exc,Cancelled) else "blocked" if isinstance(exc,Blocked) else "failed"
            row.update(status=status,error=str(exc) or status)
            entry=row["stages"].get(row["stage"])
            if entry and entry["status"]=="running": entry.update(status=status,finished=time.time(),error=row["error"])
        finally:
            try:
                row["attempts"][-1].update(status=row["status"],finished=time.time())
                publish()
            finally:
                with self.lock: self.active.pop(key,None)
        return copy.deepcopy(row)
