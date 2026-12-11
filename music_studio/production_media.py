"""Media stages for unified production; use the existing queue and immutable results."""
import tempfile
from .store import fingerprint
from .orchestrator import Blocked
from .queue import Cancelled

def media_snapshot(pipeline,pid,kind,config):
    """Plan all scenes and resolve the exact current effective candidates."""
    project=pipeline.project
    with tempfile.TemporaryDirectory(dir=pipeline.work) as tmp:
        jobs=pipeline.jobs(pid,kind,config,tmp)
        rows=[]
        selections=project.read(pid)["selections"]
        for job in jobs:
            if pipeline.queue.cancel_event.is_set(): raise Cancelled()
            sid=job["scene"]
            record=project.effective(pid,sid,kind,job["inputs"])
            selected=selections.get(sid+":"+kind)
            if selected and (record is None or record["version"]!=selected):
                raise Blocked(f"{sid}: selected {kind} is no longer compatible. Review or clear the selection explicitly.")
            rows.append({"scene":sid,"input":fingerprint(job["inputs"]),
                         "version":record["version"] if record else None,
                         "sha256":record["sha256"] if record else None})
    return {"kind":kind,"scenes":rows}

def complete(snapshot):
    return bool(snapshot["scenes"]) and all(row["version"] and row["sha256"] for row in snapshot["scenes"])

def prepare_media(pipeline,pid,kind,config,cancel,log=print):
    if cancel.is_set(): raise Cancelled()
    before=media_snapshot(pipeline,pid,kind,config)
    missing=[row["scene"] for row in before["scenes"] if not row["version"]]
    log(f"{kind}: {len(before['scenes'])-len(missing)}/{len(before['scenes'])} verified results reusable")
    if missing:
        result=pipeline.generate(pid,kind,config,selected=missing,force=False)
        if cancel.is_set(): raise Cancelled()
        failures=[item for item in result["items"] if item["status"]!="complete"]
        if failures:
            raise RuntimeError(f"{kind}: {len(failures)} unfinished scenes; {failures[0]['scene']}: {failures[0].get('error',failures[0]['status'])}")
    after=media_snapshot(pipeline,pid,kind,config)
    if not complete(after): raise RuntimeError("Missing verified "+kind+" results")
    if [(r["scene"],r["input"]) for r in before["scenes"]]!=[(r["scene"],r["input"]) for r in after["scenes"]]:
        raise RuntimeError("Generation inputs changed during "+kind+" stage")
    return after

def verify_media(pipeline,pid,kind,config,output):
    if not isinstance(output,dict): return False
    current=media_snapshot(pipeline,pid,kind,config)
    return complete(current) and current==output
