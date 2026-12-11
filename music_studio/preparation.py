"""Production preparation services shared by unified runs and manual tools."""
from .store import fingerprint, validate_timeline
from .media import master_frames, probe
from .audio_tools import separate
from .queue import Cancelled
from .orchestrator import Blocked
from .pipeline import require_scene_prompt
from .prompt_compiler import resolve_production
from .gemini_director import recover_shot_checkpoints
from .production import Productions
from .director import effective_prompt
import json

def check_cancel(cancel):
    if cancel.is_set(): raise Cancelled()

def timeline_identity(scenes):
    return fingerprint([(s["id"],s["start_frame"],s["end_frame"]) for s in scenes])

def prepare_timeline(project,director,pid,cancel):
    check_cancel(cancel)
    current=project.read(pid)
    if "master" not in current["assets"]: raise Blocked("Upload the master song")
    total=master_frames(project.asset_path(pid,"master"))
    if not current["scenes"]:
        analysis=director.analyze(pid)
        check_cancel(cancel)
        director.apply_analysis(pid,analysis)
    scenes=project.read(pid)["scenes"]
    validate_timeline(scenes,total)
    return {"timeline":timeline_identity(scenes),"scene_count":len(scenes),"total_frames":total}

def verify_timeline(project,pid,output):
    if not isinstance(output,dict): return False
    scenes=project.read(pid)["scenes"]
    return bool(scenes) and output.get("timeline")==timeline_identity(scenes)

def missing_direction(project,pid):
    missing=[]
    for scene in project.read(pid)["scenes"]:
        try:
            if scene["mode"] not in ("singing","cinematic"):
                raise ValueError("Missing scene mode")
            require_scene_prompt(scene,"image")
            require_scene_prompt(scene,"video")
            if scene.get("shot"): resolve_production(project,pid,scene)
        except (ValueError,OSError,KeyError,TypeError) as exc:
            missing.append({"scene":scene["id"],"locked":bool(scene.get("locked")),"reason":str(exc)})
    return missing

def storyboard_identity(project,pid):
    return fingerprint(project.read(pid)["scenes"])

def prepare_production(project,pid,cancel,propose=None):
    check_cancel(cancel)
    service=Productions(project)
    current=service.current(pid)
    if current["revision"]:
        return {"revision":current["revision"],"source":"existing"}
    # A complete legacy storyboard remains usable without schema migration.
    if not missing_direction(project,pid):
        return {"revision":None,"source":"legacy"}
    # Retain legacy schema when any authored scene would otherwise require migration.
    scenes=project.read(pid)["scenes"]
    if any(effective_prompt(s,"image").strip() or effective_prompt(s,"video").strip() for s in scenes):
        return {"revision":None,"source":"legacy"}
    if propose is None: raise Blocked("Authorize creative planning to prepare the production")
    proposal=propose()
    check_cancel(cancel)
    saved=service.save(pid,proposal["bible"],proposal["base_revision"])
    return {"revision":saved["revision"],"source":"generated"}

def exact_drafts(project,director,pid,cancel):
    folder=project.project(pid)/"gemini-drafts"
    valid=[]
    for path in folder.glob("*.json"):
        check_cancel(cancel)
        if len(path.stem)!=64: continue
        try:
            row=json.loads(path.read_text())
            if row.get("cache_key")!=path.stem: continue
            director.validate(pid,row["plan"])
            valid.append(row)
        except (ValueError,OSError,KeyError,TypeError): continue
    return valid

def preserves_authored(project,pid,plan,missing):
    targets={r["scene"] for r in missing}
    previous={s["id"]:s for s in project.read(pid)["scenes"]}
    for row in plan["scenes"]:
        old=previous[row["id"]]
        if old.get("locked") or row["id"] in targets: continue
        if any(old.get(k)!=v for k,v in row.items()):
            return False
    return True

def prepare_storyboard(project,director,pid,cancel,generate=None,recovery=None):
    """Reuse complete authored scenes. Never silently apply provenance-free checkpoints."""
    check_cancel(cancel)
    missing=missing_direction(project,pid)
    if not missing:
        return {"storyboard":storyboard_identity(project,pid),"source":"existing"}
    if any(row["locked"] for row in missing):
        raise Blocked("Locked scenes have incomplete direction; review those scenes before continuing")
    drafts=[r for r in exact_drafts(project,director,pid,cancel) if preserves_authored(project,pid,r["plan"],missing)]
    chosen=next((r for r in drafts if r["cache_key"]==recovery),None) if recovery else (drafts[0] if len(drafts)==1 else None)
    if chosen:
        check_cancel(cancel)
        director.apply(pid,chosen["plan"])
        if missing_direction(project,pid): raise Blocked("Recovered draft still has incomplete scene direction")
        return {"storyboard":storyboard_identity(project,pid),"source":"saved_draft","draft":chosen["cache_key"]}
    if len(drafts)>1 and not recovery: raise Blocked("Multiple compatible completed drafts exist; choose the intended storyboard")
    current=project.read(pid)
    if current.get("production_revision"):
        candidates=recover_shot_checkpoints(director,pid)
        check_cancel(cancel)
        if candidates:
            if not recovery: raise Blocked("A completed saved shot plan is available. Review its original creative settings before applying.")
            result=recover_shot_checkpoints(director,pid,recovery)
            if not preserves_authored(project,pid,result["plan"],missing):
                raise Blocked("Recovered shot plan would replace existing authored scenes")
            check_cancel(cancel)
            director.apply(pid,result["plan"])
            if missing_direction(project,pid): raise Blocked("Recovered shot plan still has incomplete scene direction")
            return {"storyboard":storyboard_identity(project,pid),"source":"reviewed_checkpoint","draft":recovery}
    if recovery: raise Blocked("Reviewed storyboard is no longer available or compatible")
    if generate is None: raise Blocked("Storyboard required; authorize Gemini planning or import a saved plan")
    # Existing authored scenes must not be silently replaced to fill missing rows.
    ids=[row["scene"] for row in missing]
    result=generate(ids)
    check_cancel(cancel)
    director.validate(pid,result["plan"])
    if not preserves_authored(project,pid,result["plan"],missing):
        raise Blocked("Generated storyboard would replace existing authored scenes")
    director.apply(pid,result["plan"])
    remaining=missing_direction(project,pid)
    if remaining: raise Blocked("Storyboard still has incomplete direction: "+", ".join(row["scene"] for row in remaining))
    return {"storyboard":storyboard_identity(project,pid),"source":"generated","draft":result["cache_key"]}

def vocal_requirement(project,pid):
    return any(s["mode"]=="singing" for s in project.read(pid)["scenes"])

def vocal_identity(project,pid):
    data=project.read(pid)
    if not vocal_requirement(project,pid): return {"required":False}
    if "vocals" not in data["assets"]: return None
    master=project.asset_path(pid,"master")
    vocals=project.asset_path(pid,"vocals")
    difference=float(probe(vocals,"a")-probe(master,"a"))
    if abs(difference)>0.04:
        raise Blocked(f"Existing vocal stem differs from master by {difference:+.3f}s. Supply an aligned stem or explicitly authorize replacement.")
    return {"required":True,"master":data["assets"]["master"],"vocals":data["assets"]["vocals"]}

def prepare_vocals(project,pid,work,cancel,log=print):
    """Extract only when a validated storyboard needs singing. Never replace supplied vocals."""
    check_cancel(cancel)
    identity=vocal_identity(project,pid)
    if identity is not None: return identity
    log("Preparing isolated vocals for singing scenes")
    separate(project,pid,work,cancel,log,force=False)
    check_cancel(cancel)
    identity=vocal_identity(project,pid)
    if identity is None: raise RuntimeError("Vocal preparation did not produce an aligned stem")
    return identity

def verify_vocals(project,pid,output):
    try:
        return output is not None and output==vocal_identity(project,pid)
    except (OSError,ValueError,Blocked): return False
