"""Production preparation services shared by unified runs and manual tools."""
from .store import fingerprint, validate_timeline
from .media import master_frames
from .queue import Cancelled
from .orchestrator import Blocked
from .pipeline import require_scene_prompt
from .prompt_compiler import resolve_production
from .gemini_director import recover_shot_checkpoints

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

def prepare_storyboard(project,director,pid,cancel,generate=None):
    """Reuse complete authored scenes. Never silently apply provenance-free checkpoints."""
    check_cancel(cancel)
    missing=missing_direction(project,pid)
    if not missing:
        return {"storyboard":storyboard_identity(project,pid),"source":"existing"}
    if any(row["locked"] for row in missing):
        raise Blocked("Locked scenes have incomplete direction; review those scenes before continuing")
    current=project.read(pid)
    if current.get("production_revision"):
        candidates=recover_shot_checkpoints(director,pid)
        check_cancel(cancel)
        if candidates:
            raise Blocked("A completed saved shot plan is available. Review its original creative settings before applying.")
    if generate is None: raise Blocked("Storyboard required; authorize Gemini planning or import a saved plan")
    # Existing authored scenes must not be silently replaced to fill missing rows.
    ids=[row["scene"] for row in missing]
    result=generate(ids)
    check_cancel(cancel)
    director.validate(pid,result["plan"])
    director.apply(pid,result["plan"])
    remaining=missing_direction(project,pid)
    if remaining: raise Blocked("Storyboard still has incomplete direction: "+", ".join(row["scene"] for row in remaining))
    return {"storyboard":storyboard_identity(project,pid),"source":"generated","draft":result["cache_key"]}
