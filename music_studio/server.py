"""Authenticated project API. Single-process development server."""
import os
import subprocess
import time
import re
import secrets
import threading
import tempfile
import uuid
from pathlib import Path
from fastapi import FastAPI, UploadFile, File, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.security import HTTPBasic
from starlette.concurrency import run_in_threadpool
from .project import Project
from .queue import GenerationQueue
from .comfy import Comfy
from .workflows import Workflows
from .store import identifier, atomic_json, digest
from .pipeline import Pipeline, require_scene_prompt
from .orchestrator import Runs, Stage, Blocked
from .production_media import prepare_media, verify_media, media_snapshot
from .preparation import prepare_timeline, verify_timeline, prepare_storyboard, prepare_production, missing_direction, storyboard_identity, exact_drafts, preserves_authored, prepare_vocals, verify_vocals
from .store import fingerprint
from fastapi.responses import StreamingResponse
import asyncio
from .director import Director, Conflict, revision
from .local_director import preset
from .gemini_director import generate as generate_gemini, DEFAULT_MODEL, list_models, probe_model, recover_shot_checkpoints
from .audio_tools import waveform, separate, suggest_modes
from .artists import Artists
from .production import Productions
from .production_proposal import propose as propose_production
from .prompt_compiler import resolve_production
from .identity import FaceEngine
from .identity_refs import IdentityProfiles
from .identity_assessment import Assessments
from .identity_policy import resolve as resolve_identity, classify as classify_identity
from .telemetry import Telemetry
from .native_proxy import install_native
from .queue import Cancelled
import json
from collections import deque

def create_app(root,work,comfy_root,password,gemini_key=None):
    if not isinstance(password,str) or not password.strip(): raise ValueError("ALINA_PASSWORD must be a nonempty password")
    gemini_key=gemini_key if gemini_key is not None else os.environ.get("GEMINI_API_KEY","")
    project=Project(root)
    director=Director(project)
    artists=Artists(root)
    productions=Productions(project)
    work=Path(work); work.mkdir(parents=True,exist_ok=True)
    telemetry=Telemetry(work)
    queue=GenerationQueue(project)
    comfy=Comfy(comfy_root)
    workflows=Workflows(Path(root)/"_workflows",comfy)
    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
    lock=threading.Lock()
    basic=HTTPBasic(auto_error=False)
    pipeline=Pipeline(project,workflows,queue,work)
    operation=threading.Lock()
    state={"status":"idle"}
    completed_draft=None
    completed_proposal=None
    logs=deque(maxlen=400)
    request_logs=deque(maxlen=200)
    def safe_log(value):
        value=str(value)
        for secret in (password,gemini_key):
            if secret: value=value.replace(secret,"[REDACTED]")
        return re.sub(r"(?i)(authorization|x-goog-api-key|api_key|token|password)\s*[:=]\s*[^\s,;]+",r"\1=[REDACTED]",value)[:1200]
    def record_request(request,status,detail=""):
        route=request.url.path[:500]
        if route.startswith("/api/") and (status>=400 or request.method!="GET"):
            request_logs.append({"time":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime()),"method":request.method,"path":route,"status":status,"detail":safe_log(detail)})
    runs=Runs(project)
    interrupted_runs=runs.recover()
    if interrupted_runs: logs.append(f'Recovered {interrupted_runs} interrupted production runs.')
    recovered=queue.recover()
    if recovered: logs.append(f"Recovered {recovered} interrupted queue items; rerun unfinished scenes to resume.")
    comfy.log=lambda message: logs.append(str(message))
    face_engine=FaceEngine(work/"identity-models",comfy.log)
    profiles=IdentityProfiles(artists,face_engine)
    assessments=Assessments(project,face_engine,comfy.log)

    def config(pid):
        local=project.project(pid)/'generation.json'
        defaults=Path(root)/'_generation_defaults.json'
        if local.exists():
            saved=json.loads(local.read_text())
            # New variants are compatible only when the saved model inventory agrees.
            if defaults.exists():
                current=json.loads(defaults.read_text())
                old_inventory=saved.get('model_inventory')
                new_inventory=current.get('model_inventory')
                if isinstance(old_inventory,dict) and isinstance(new_inventory,dict) and old_inventory.get('flux')==new_inventory.get('flux'):
                    saved['flux_variants']={**current.get('flux_variants',{}),**saved.get('flux_variants',{})}
            # Derive variants on demand from the selected registered graph even
            # when old inventory metadata differs. Never change selected models.
            return saved
        if defaults.exists(): return json.loads(defaults.read_text())
        return {}

    def launch(pid,kind,fn,run_id=None):
        nonlocal completed_draft,completed_proposal
        if not operation.acquire(blocking=False): raise HTTPException(409,'Operation already active')
        queue.cancel_event.clear()
        state.clear(); state.update(status='running',project=pid,kind=kind)
        if run_id is not None: state['run']=run_id
        def worker():
            nonlocal completed_draft,completed_proposal
            try:
                result=fn()
                if kind=='unified':
                    state.update(status=result['status'],run=result['id'],stage=result.get('stage'),error=result.get('error'))
                elif kind=='director':
                    # Retain the validated result in memory as well as on Drive.
                    key=result["cache_key"]
                    completed_draft=(pid,key,result)
                    path=project.project(pid)/"gemini-drafts"/(key+".json")
                    if not path.is_file():
                        logs.append("Director draft file not visible after save; restoring from completed result")
                        atomic_json(path,result)
                    state.update(status='complete',draft=key)
                elif kind=="production":
                    key=result["cache_key"]
                    completed_proposal=(pid,key,result)
                    path=project.project(pid)/"production-proposals"/(key+".json")
                    if not path.is_file(): atomic_json(path,result)
                    state.update(status="complete",proposal=key)
                elif isinstance(result,dict):
                    statuses=[i['status'] for i in result['items']]
                    state.update(status='complete' if all(x=='complete' for x in statuses) else 'incomplete')
                else: state.update(status='complete',export=result.parent.name)
            except Cancelled:
                state.update(status='cancelled')
            except Exception as exc:
                logs.append(str(exc)); state.update(status='failed',error=str(exc))
            finally: operation.release()
        accepted=dict(state)
        try: threading.Thread(target=worker,daemon=True).start()
        except Exception:
            operation.release()
            state.update(status='failed',error='Unable to start worker')
            raise
        return accepted

    def ensure_idle():
        if operation.locked(): raise HTTPException(409,'Wait for active operation to finish')

    @app.middleware("http")
    async def auth(request,call_next):
        try: credentials=await basic(request)
        except HTTPException: credentials=None
        if not credentials or not secrets.compare_digest(credentials.username.encode(),b"studio") or not secrets.compare_digest(credentials.password.encode(),password.encode()):
            return Response("Authentication required",401,headers={"WWW-Authenticate":'Basic realm="ALINA Studio"'})
        if request.method not in ("GET","HEAD","OPTIONS"):
            origin=request.headers.get("origin")
            if origin and origin.split("://",1)[-1]!=request.headers.get("host"):
                return Response("Cross-origin write denied",403)
            if request.headers.get("sec-fetch-site")=="cross-site": return Response("Cross-site write denied",403)
        try:
            response=await call_next(request)
        except Exception as exc:
            record_request(request,500,type(exc).__name__)
            raise
        record_request(request,response.status_code)
        response.headers["X-Content-Type-Options"]="nosniff"
        response.headers["Cache-Control"]="no-store"
        return response

    @app.exception_handler(Conflict)
    async def stale(request,exc):
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail":str(exc)},409)

    @app.exception_handler(ValueError)
    async def invalid(request,exc):
        from fastapi.responses import JSONResponse
        record_request(request,400,str(exc))
        return JSONResponse({"detail":safe_log(exc)},400)

    @app.exception_handler(FileNotFoundError)
    async def missing(request,exc):
        from fastapi.responses import JSONResponse
        record_request(request,404,"Missing file: "+Path(exc.filename or str(exc)).name)
        return JSONResponse({"detail":"Resource not found","endpoint":request.url.path},404)

    @app.get("/")
    def home():
        return HTMLResponse(Path(__file__).with_name("studio.html").read_text())

    @app.get("/api/artists")
    def list_artists():
        return artists.list()

    @app.post("/api/artists")
    def create_artist(data:dict):
        with lock:
            ensure_idle()
            return artists.create(data.get("name",""))

    @app.post("/api/artists/{artist}/references/{role}")
    async def artist_upload(artist:str,role:str,file:UploadFile=File(...)):
        identifier(role)
        suffix=Path(file.filename or "").suffix.lower()
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            path=Path(tmp)/("reference"+suffix)
            count=0
            with path.open("wb") as stream:
                while chunk:=await file.read(1024*1024):
                    count+=len(chunk)
                    if count>32*1024**2: raise HTTPException(413,"Reference exceeds 32 MiB")
                    stream.write(chunk)
            def persist():
                with lock:
                    ensure_idle()
                    return artists.upload(artist,role,path)
            return await run_in_threadpool(persist)

    @app.get("/api/artists/{artist}/references/{role}")
    def artist_reference(artist:str,role:str):
        entry=artists.read(artist)["references"].get(identifier(role))
        if not entry: raise HTTPException(404,"Reference not found")
        return FileResponse(artists.reference(artist,entry,role))

    @app.get("/api/artists/{artist}/identity")
    def artist_identity(artist:str):
        with lock:
            return profiles.status(artist)

    @app.post("/api/artists/{artist}/identity")
    def enroll_identity(artist:str,data:dict):
        with lock:
            ensure_idle()
            if set(data)-{"primary","alternates","purposes"}: raise ValueError("Unknown enrollment fields")
            primary=data.get("primary")
            alternates=data.get("alternates",[])
            purposes=data.get("purposes",{})
            if not isinstance(primary,str) or not isinstance(alternates,list) or not all(isinstance(x,str) for x in alternates) or not isinstance(purposes,dict) or not all(isinstance(x,str) for x in purposes.values()):
                raise ValueError("Invalid enrollment request")
            return profiles.enroll(artist,primary,alternates,purposes)

    @app.get("/api/projects/{pid}/identity/conditioning")
    def conditioning_preview(pid:str):
        data=project.read(pid)
        settings=config(pid)
        rows=[]
        for scene in data["scenes"]:
            try:
                result=resolve_production(project,pid,scene) or resolve_identity(project,pid,scene,settings)
                if result is None:
                    rows.append({"scene":scene["id"],"status":"legacy",**classify_identity(scene,data.get("artist",{}).get("name",""))})
                else:
                    rows.append({"scene":scene["id"],"status":"ready","framing":result["framing"],"expectation":result["expectation"],"reason":result.get("reason","structured cast"),"references":[{k:v for k,v in e.items() if k!="path"} for e in result["entries"]]})
            except (ValueError,OSError) as exc:
                rows.append({"scene":scene["id"],"status":"error","error":str(exc)})
        return rows

    @app.get("/api/projects/{pid}/artist/status")
    def artist_status(pid:str):
        data=project.read(pid)
        identity=data.get("artist")
        if not identity: return {"attached":False,"references":[],"library_changed":False}
        current=artists.read(identity["id"])
        return {"attached":True,"references":artists.status(identity["id"],identity["references"]),
                "library_changed":current["references"]!=identity["references"] or current.get("identity_profile")!=identity.get("identity_profile"),
                "identity_profile":profiles.status(identity["id"],identity["references"],identity["identity_profile"]) if identity.get("identity_profile") else {"configured":False},
                "library_references":artists.status(identity["id"],current["references"])}

    @app.post("/api/projects/{pid}/artist")
    def attach_artist(pid:str,data:dict):
        with lock:
            ensure_idle()
            return productions.refresh_artist(pid,data["artist"])["artist"]

    @app.get("/api/projects")
    def projects():
        return [{"id":p.parent.name,"name":project.read(p.parent.name)["name"]} for p in project.root.glob("*/project.json")]

    @app.post("/api/projects")
    def create(data:dict):
        with lock:
            name=str(data.get("name","")).strip()
            if not name or len(name)>200: raise ValueError("Invalid project name")
            return project.read(project.create(name))

    @app.get("/api/projects/{pid}")
    def read(pid:str):
        return project.read(pid)

    @app.post("/api/projects/{pid}/assets/{role}")
    async def upload(pid:str,role:str,file:UploadFile=File(...)):
        identifier(role)
        suffix=Path(file.filename or "").suffix.lower()
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            path=Path(tmp)/("upload"+suffix)
            count=0
            with path.open("wb") as out:
                while chunk:=await file.read(1024*1024):
                    count+=len(chunk)
                    if count>1024**3: raise HTTPException(413,"Asset exceeds 1 GiB")
                    out.write(chunk)
            def persist():
                with lock:
                    ensure_idle()
                    return project.asset(pid,role,path)
            return await run_in_threadpool(persist)

    @app.get("/api/projects/{pid}/assets/{role}")
    def asset(pid:str,role:str):
        return FileResponse(project.asset_path(pid,identifier(role)))

    @app.get("/api/projects/{pid}/waveform/{role}")
    def audio_waveform(pid:str,role:str):
        if role not in ("master","vocals"): raise ValueError("Invalid audio role")
        data=project.read(pid)
        if role not in data["assets"]: raise HTTPException(404,"Audio not uploaded")
        entry=data["assets"][role]
        cache=project.project(pid)/("waveform-"+role+"-"+entry["sha256"]+".json")
        if cache.exists(): return json.loads(cache.read_text())
        result=waveform(project.asset_path(pid,role))
        atomic_json(cache,result)
        return result

    @app.post("/api/projects/{pid}/separate")
    def separate_vocals(pid:str,data:dict):
        with lock:
            project.asset_path(pid,"master")
            return launch(pid,"vocals",lambda:separate(project,pid,work,queue.cancel_event,comfy.log,data.get("force") is True))

    @app.post("/api/projects/{pid}/suggest-modes")
    def classify_scenes(pid:str,data:dict):
        with lock:
            ensure_idle()
            current=project.read(pid)
            if not current["scenes"]: raise ValueError("Create timeline first")
            if "vocals" not in current["assets"]: raise ValueError("Upload or extract isolated vocals first")
            result=suggest_modes(project.asset_path(pid,"master"),project.asset_path(pid,"vocals"),current["scenes"],float(data.get("threshold_db",-35)),float(data.get("min_activity",.25)))
            if data.get("apply") is True:
                suggestions={r["scene"]:r["suggested_mode"] for r in result["scenes"]}
                for scene in current["scenes"]:
                    if scene["mode"]=="unclassified": scene["mode"]=suggestions[scene["id"]]
                project.save_scenes(pid,current["scenes"])
            return result

    @app.post("/api/projects/{pid}/timeline")
    def timeline(pid:str,data:dict):
        with lock:
            ensure_idle()
            if "scenes" in data: return project.save_scenes(pid,data["scenes"])
            seconds=float(data.get("seconds",5))
            if not .5<=seconds<=60: raise ValueError("Scene length must be .5–60 seconds")
            return project.initialize_timeline(pid,seconds)

    @app.post("/api/projects/{pid}/production/propose")
    def production_propose(pid:str,data:dict):
        with lock:
            ensure_idle()
            if set(data)!={"model","consent","brief"}: raise ValueError("Invalid production proposal settings")
            if data["consent"] is not True: raise ValueError("Explicit Gemini consent required")
            brief=data["brief"]
            from .director import BRIEF_FIELDS,bounded_text
            if not isinstance(brief,dict) or set(brief)-BRIEF_FIELDS-{"schema_version"}: raise ValueError("Invalid proposal brief")
            brief={k:bounded_text(v,k,40000 if k=="lyrics" else 8000) for k,v in brief.items() if k in BRIEF_FIELDS}
            project.read(pid)
            return launch(pid,"production",lambda:propose_production(project,pid,gemini_key,data["model"],brief,True,queue.cancel_event,comfy.log))

    @app.get("/api/projects/{pid}/production/proposals/{key}")
    def production_proposal(pid:str,key:str):
        data=project.read(pid)
        key=identifier(key)
        path=project.project(pid)/"production-proposals"/(key+".json")
        if path.is_file(): result=json.loads(path.read_text())
        elif completed_proposal and completed_proposal[:2]==(pid,key): result=completed_proposal[2]
        else: raise HTTPException(404,"Production proposal not found")
        if result.get("cache_key")!=key: raise ValueError("Proposal cache mismatch")
        if result["base_revision"]!=data.get("production_revision"): raise Conflict("Production changed; request a fresh proposal")
        return result

    @app.get("/api/projects/{pid}/production/prompts")
    def production_prompts(pid:str):
        data=project.read(pid)
        result=[]
        for scene in data["scenes"]:
            try:
                compiled=resolve_production(project,pid,scene)
                if compiled is None:
                    result.append({"scene":scene["id"],"status":"legacy"})
                    continue
                result.append({"scene":scene["id"],"status":"ready",**{k:v for k,v in compiled.items() if k!="entries"},
                               "references":[{k:v for k,v in e.items() if k!="path"} for e in compiled["entries"]]})
            except (ValueError,OSError,KeyError) as exc:
                result.append({"scene":scene["id"],"status":"error","error":str(exc)})
        return result

    @app.get("/api/projects/{pid}/production")
    def production_read(pid:str):
        return productions.current(pid)

    @app.get("/api/projects/{pid}/production/template/{name}")
    def production_template(pid:str,name:str):
        return productions.draft(pid,name)

    @app.post("/api/projects/{pid}/production")
    def production_save(pid:str,data:dict):
        with lock:
            ensure_idle()
            if set(data)!={"bible","base_revision"}: raise ValueError("Invalid production save request")
            return productions.save(pid,data["bible"],data["base_revision"])

    @app.get("/api/projects/{pid}/creative-brief")
    def creative_brief(pid:str):
        return director.brief(pid)

    @app.post("/api/projects/{pid}/creative-brief")
    def save_creative_brief(pid:str,data:dict):
        with lock:
            ensure_idle()
            return director.save_brief(pid,data)

    @app.post("/api/projects/{pid}/director/analyze")
    def analyze_music(pid:str,data:dict):
        with lock:
            ensure_idle()
            return director.analyze(pid,float(data.get("target",5)),float(data.get("minimum",3)),float(data.get("maximum",7)))

    @app.post("/api/projects/{pid}/director/apply-analysis")
    def apply_music_analysis(pid:str,data:dict):
        with lock:
            ensure_idle()
            return director.apply_analysis(pid,data)

    @app.get("/api/director/presets/{name}")
    def director_preset(name:str):
        return preset(name)

    @app.get("/api/build")
    def build_info():
        return {"version":"0.7.8","revision":os.environ.get("ALINA_SOURCE_REVISION","unknown")}

    @app.get("/api/director/provider")
    def director_provider():
        return {"configured":bool(gemini_key),"default_model":DEFAULT_MODEL,"provider":"gemini"}

    @app.get("/api/director/models")
    def available_director_models():
        return list_models(gemini_key)

    @app.post("/api/director/probe")
    def check_director_model(data:dict):
        with lock:
            ensure_idle()
            if not gemini_key: raise ValueError("Configure GEMINI_API_KEY")
            if data.get("consent") is not True: raise ValueError("Consent to a small API test required")
            model=data.get("model")
            if model not in {m["id"] for m in list_models(gemini_key)}: raise ValueError("Select an available Gemini model")
            probe_model(gemini_key,model)
            return {"verified":True,"model":model}

    @app.post("/api/projects/{pid}/director/generate")
    def generate_storyboard(pid:str,data:dict):
        with lock:
            ensure_idle()
            if set(data)-{"selected","variation","model","consent","send_audio","send_references"}: raise ValueError("Unknown director settings")
            result=generate_gemini(director,pid,gemini_key,model=data.get("model",DEFAULT_MODEL),
                selected=data.get("selected"),variation=data.get("variation",0),
                consent=data.get("consent",False),send_audio=data.get("send_audio",False),send_references=data.get("send_references",False))
            return {**result,"preview":director.preview(pid,result["plan"]),
                    "warning":"Gemini creative interpretation; verify scene timing and visual continuity."}

    @app.post("/api/projects/{pid}/director/start")
    def start_storyboard(pid:str,data:dict):
        with lock:
            ensure_idle()
            if set(data)-{"selected","variation","model","consent","send_audio","send_references"}: raise ValueError("Unknown director settings")
            if not gemini_key: raise ValueError("Configure GEMINI_API_KEY in Colab Secrets")
            if data.get("consent") is not True: raise ValueError("Explicit Gemini consent required")
            project.read(pid)
            return launch(pid,"director",lambda:generate_gemini(director,pid,gemini_key,
                model=data.get("model",DEFAULT_MODEL),selected=data.get("selected"),variation=data.get("variation",0),
                consent=True,send_audio=data.get("send_audio",False),send_references=data.get("send_references",False),
                cancel=queue.cancel_event,log=comfy.log))

    @app.get("/api/projects/{pid}/director/checkpoints")
    def list_checkpoints(pid:str):
        with lock:
            ensure_idle()
            return recover_shot_checkpoints(director,pid)

    @app.get("/api/projects/{pid}/director/checkpoints/{key}")
    def recover_checkpoint(pid:str,key:str):
        with lock:
            ensure_idle()
            return recover_shot_checkpoints(director,pid,identifier(key))

    @app.get("/api/projects/{pid}/director/drafts")
    def list_director_drafts(pid:str):
        with lock:
            current=project.read(pid)
            current_revision=revision(current)
            rows=[]
            for path in (project.project(pid)/"gemini-drafts").glob("*.json"):
                key=path.stem
                if len(key)!=64 or any(c not in "0123456789abcdef" for c in key): continue
                try:
                    record=json.loads(path.read_text())
                    plan=record["plan"]
                    if record.get("cache_key")!=key or plan.get("base_revision")!=current_revision: continue
                    if plan.get("project_id")!=pid or plan.get("master_sha256")!=current["assets"].get("master",{}).get("sha256"): continue
                    director.validate(pid,plan)
                    rows.append({"cache_key":key,"model":record["model"],"scene_count":len(plan["scenes"]),"created_ns":path.stat().st_mtime_ns})
                except (OSError,ValueError,KeyError,TypeError): continue
            return sorted(rows,key=lambda r:r["created_ns"],reverse=True)

    @app.get("/api/projects/{pid}/director/drafts/{draft}")
    def read_director_draft(pid:str,draft:str):
        with lock:
            project.read(pid)
            path=project.project(pid)/"gemini-drafts"/(identifier(draft)+".json")
            try:
                record=json.loads(path.read_text())
            except FileNotFoundError:
                if completed_draft is not None and completed_draft[:2]==(pid,draft):
                    record=completed_draft[2]
                    director.validate(pid,record["plan"])
                    path.parent.mkdir(parents=True,exist_ok=True)
                    atomic_json(path,record)
                    logs.append("Recovered completed Gemini draft from live worker memory")
                else:
                    batches=len(list(path.parent.glob(identifier(draft)+"-batch-*.json")))
                    raise HTTPException(404,detail=f"Completed draft unavailable; {batches} saved batches found. Use Recover latest draft or retry identical generation settings. No existing storyboard was changed.")
            if record.get("cache_key")!=draft: raise ValueError("Invalid completed draft")
            return {**record,"preview":director.preview(pid,record["plan"]),
                    "warning":"Gemini creative interpretation; verify scene timing and visual continuity."}

    @app.get("/api/projects/{pid}/director/packet")
    def planning_packet(pid:str):
        with lock:
            ensure_idle()
            return director.packet(pid)

    @app.post("/api/projects/{pid}/director/import-preview")
    def preview_storyboard(pid:str,data:dict):
        with lock:
            ensure_idle()
            return director.preview(pid,data)

    @app.post("/api/projects/{pid}/director/import-apply")
    def apply_storyboard(pid:str,data:dict):
        with lock:
            ensure_idle()
            scenes=director.apply(pid,data)
            return {"scenes":scenes,"base_revision":revision(project.read(pid))}

    @app.get("/api/projects/{pid}/director/revisions")
    def storyboard_revisions(pid:str):
        with lock:
            return {"base_revision":revision(project.read(pid)),"revisions":director.revisions(pid)}

    @app.post("/api/projects/{pid}/director/restore")
    def restore_storyboard(pid:str,data:dict):
        with lock:
            ensure_idle()
            if set(data)!={"version","base_revision"}: raise ValueError("Invalid restore request")
            scenes=director.restore(pid,data["version"],data["base_revision"])
            return {"scenes":scenes,"base_revision":revision(project.read(pid))}

    @app.get("/api/projects/{pid}/queue/{kind}")
    def status(pid:str,kind:str):
        return queue.read(pid,kind)

    @app.post("/api/cancel")
    def cancel():
        queue.cancel()
        return {"requested":True}

    @app.post("/api/workflows")
    def register(data:dict):
        with lock:
            ensure_idle()
            return {"version":workflows.register(data["mode"],data["graph"],data["bindings"],data["output_node"],data["provenance"])}

    @app.get("/api/projects/{pid}/config")
    def get_config(pid:str):
        p=project.project(pid)/"generation.json"
        return config(pid)

    @app.post("/api/projects/{pid}/config")
    def save_config(pid:str,data:dict):
        with lock:
            ensure_idle()
            project.read(pid)
            for mode in ("flux","a2v","i2v"):
                if mode in data: workflows.load(mode,data[mode])
            atomic_json(project.project(pid)/"generation.json",data)
            return data

    @app.post("/api/projects/{pid}/generate/{kind}")
    def generate(pid:str,kind:str,data:dict):
        if kind not in ("image","video"): raise ValueError("Invalid generation kind")
        with lock:
            project.read(pid)
            c=config(pid)
            return launch(pid,kind,lambda:pipeline.generate(pid,kind,c,data.get("scenes"),data.get("force",False) is True))

    @app.post("/api/projects/{pid}/export")
    def export(pid:str,data:dict):
        height=int(data.get("height",1080))
        if height not in (720,1080,2160): raise ValueError("Invalid resolution")
        with lock:
            c=config(pid)
            return launch(pid,"export",lambda:pipeline.export(pid,c,height))

    @app.post("/api/projects/{pid}/identity/assess")
    def assess_keyframes(pid:str,data:dict):
        with lock:
            project.read(pid)
            return launch(pid,"identity",lambda:assessments.run(pid,data.get("scenes"),queue.cancel_event))

    @app.get("/api/projects/{pid}/history")
    def result_history(pid:str):
        data=project.read(pid)
        rows=[]
        for scene in data["scenes"]:
            sid=identifier(scene["id"])
            try:
                assessment_context=assessments.context(pid,scene)
                assessment_error=None
            except (ValueError,OSError,KeyError) as exc:
                assessment_context=None
                assessment_error=str(exc)
            for kind in ("image","video"):
                folder=project.project(pid)/"results"/sid/kind
                versions=[]
                for manifest in folder.glob("*/complete.json"):
                    try:
                        record=json.loads(manifest.read_text())
                        if record["scene"]!=sid or record["kind"]!=kind or record["version"]!=manifest.parent.name: continue
                        if Path(record["file"]).name!=record["file"]: continue
                        if not (manifest.parent/record["file"]).is_file(): continue
                        row={"version":record["version"],"created_ns":record["created_ns"]}
                        if kind=="image":
                            try:
                                row["identity"]=assessments.cached(pid,record,assessment_context) if not assessment_error else {"status":"LEGACY_UNVERIFIED","reason":assessment_error}
                            except (OSError,ValueError,KeyError) as exc:
                                row["identity"]={"status":"LEGACY_UNVERIFIED","reason":str(exc)}
                        versions.append(row)
                    except (OSError,ValueError,KeyError,TypeError): continue
                versions.sort(key=lambda v:(v["created_ns"],v["version"]),reverse=True)
                rows.append({"scene":sid,"kind":kind,"versions":versions,"override":data["selections"].get(sid+":"+kind)})
        return rows

    @app.post("/api/projects/{pid}/selection/{sid}/{kind}")
    def select_result(pid:str,sid:str,kind:str,data:dict):
        if kind not in ("image","video"): raise ValueError("Invalid media kind")
        with lock:
            ensure_idle()
            scene=next((s for s in project.read(pid)["scenes"] if s["id"]==sid),None)
            if scene is None: raise HTTPException(404,"Scene not found")
            version=data.get("version")
            if version is None:
                project.select(pid,sid,kind,{},None)
            else:
                with tempfile.TemporaryDirectory(dir=work) as tmp:
                    job=pipeline.plan(pid,scene,kind,config(pid),tmp)
                    project.select(pid,sid,kind,job["inputs"],identifier(version))
            return {"override":version}

    @app.get("/api/projects/{pid}/results/{sid}/{kind}/{version}")
    def result_media(pid:str,sid:str,kind:str,version:str):
        if kind not in ("image","video"): raise ValueError("Invalid media kind")
        folder=project.project(pid)/"results"/identifier(sid)/kind/identifier(version)
        record=json.loads((folder/"complete.json").read_text())
        if record["scene"]!=sid or record["kind"]!=kind or record["version"]!=version:
            raise ValueError("Invalid result record")
        name=record["file"]
        if Path(name).name!=name: raise ValueError("Invalid media filename")
        path=folder/name
        if not path.is_file(): raise FileNotFoundError(path)
        # Integrity is verified when committing or selecting for reuse/export.
        response=FileResponse(path)
        return response

    @app.get("/api/projects/{pid}/exports")
    def list_exports(pid:str):
        project.read(pid)
        rows=[]
        for manifest in (project.project(pid)/"exports").glob("*/complete.json"):
            try:
                record=json.loads(manifest.read_text())
                if (manifest.parent/"music_video.mp4").is_file():
                    rows.append({"id":manifest.parent.name,"height":record["height"]})
            except (OSError,ValueError,KeyError): continue
        return sorted(rows,key=lambda x:x["id"])

    @app.get("/api/projects/{pid}/exports/{eid}")
    def download(pid:str,eid:str):
        folder=project.project(pid)/"exports"/identifier(eid)
        record=json.loads((folder/"complete.json").read_text())
        path=folder/"music_video.mp4"
        if digest(path)!=record["sha256"]: raise ValueError("Corrupt export")
        return FileResponse(path,media_type="video/mp4")

    def comfy_log_tail():
        path=work.parent/"COMFY_PROCESS.log"
        try:
            with path.open("rb") as stream:
                stream.seek(max(0,path.stat().st_size-16000))
                raw=stream.read().decode("utf-8",errors="replace")
            return [safe_log(line) for line in raw.replace("\\r","\\n").splitlines()[-80:]]
        except OSError: return []

    @app.get("/api/diagnostics")
    def diagnostic_report():
        return {"version":"0.7.8","revision":os.environ.get("ALINA_SOURCE_REVISION","unknown"),"operation":{k:safe_log(v) if isinstance(v,str) else v for k,v in state.copy().items()},"requests":list(request_logs),"comfy_process_tail":comfy_log_tail(),"logs":[safe_log(x) for x in list(logs)]}

    @app.get("/api/comfy-progress")
    def comfy_progress():
        return {"lines":comfy_log_tail()[-12:]}

    def run_anchor(pid,target='validate'):
        current=project.read(pid)
        anchor={"master":current["assets"].get("master"),"artist":current.get("artist"),
                "production_revision":current.get("production_revision"),
                "direction":current.get("visual_direction"),
                "config":fingerprint(config(pid))}
        if target=="validate": anchor["scenes"]=fingerprint(current["scenes"])
        else:
            anchor["assets"]={k:v for k,v in current["assets"].items() if k!="vocals"}
            # The production stage may create its own immutable bible revision.
            anchor.pop("production_revision")
        return anchor

    def validation_stages(pid):
        # U1 exposes a real, read-only validation target. Later milestones add
        # preparation, planning and media stages to this same service.
        def inputs(_): return run_anchor(pid)
        def execute(_,cancel):
            current=project.read(pid)
            if "master" not in current["assets"]: raise Blocked("Upload the master song")
            project.asset_path(pid,"master")
            if not current["scenes"]: raise Blocked("Timeline is missing")
            for scene in current["scenes"]:
                if cancel.is_set(): raise Cancelled()
                require_scene_prompt(scene,"image")
                require_scene_prompt(scene,"video")
                if scene["mode"] not in ("singing","cinematic"):
                    raise Blocked("Scene mode is missing: "+scene["id"])
            return {"anchor":fingerprint(run_anchor(pid)),"scene_count":len(current["scenes"])}
        def verify(output):
            return isinstance(output,dict) and output.get("anchor")==fingerprint(run_anchor(pid))
        return [Stage("validate",inputs,execute,verify)]

    def preparation_stages(pid,row):
        options=row["options"]
        def generate(ids):
            if not options.get("consent"): raise Blocked("Authorize Gemini planning to complete the storyboard")
            if not gemini_key: raise Blocked("Configure GEMINI_API_KEY in Colab Secrets")
            return generate_gemini(director,pid,gemini_key,model=options["model"],selected=ids,
                consent=True,send_audio=options["send_audio"],send_references=options["send_references"],
                cancel=queue.cancel_event,log=comfy.log)
        def propose():
            if not options.get("consent"): raise Blocked("Authorize Gemini planning to prepare the production")
            if not gemini_key: raise Blocked("Configure GEMINI_API_KEY in Colab Secrets")
            return propose_production(project,pid,gemini_key,options["model"],director.brief(pid),True,
                cancel=queue.cancel_event,log=comfy.log)
        def storyboard(_,cancel):
            return prepare_storyboard(project,director,pid,cancel,generate, row.get("recovery"))
        def verify_production(output):
            return isinstance(output,dict) and output.get("revision")==productions.current(pid)["revision"]
        def verify_storyboard(output):
            return isinstance(output,dict) and output.get("storyboard")==storyboard_identity(project,pid) and not missing_direction(project,pid)
        return [
            Stage("timeline",lambda _:project.read(pid)["assets"].get("master"),
                  lambda _,cancel:prepare_timeline(project,director,pid,cancel),
                  lambda output:verify_timeline(project,pid,output)),
            Stage("production",lambda deps:{"timeline":deps["timeline"],"anchor":run_anchor(pid,"storyboard")},
                  lambda _,cancel:prepare_production(project,pid,cancel,propose),verify_production),
            Stage("storyboard",lambda deps:{"timeline":deps["timeline"],"production":deps["production"],"anchor":run_anchor(pid,"storyboard"),"options":options,"recovery":row.get("recovery")},
                  storyboard,verify_storyboard),
        ]+validation_stages(pid)+[
            Stage("vocals",lambda deps:{"storyboard":deps["storyboard"]["storyboard"],
                "master":project.read(pid)["assets"].get("master")},
                lambda _,cancel:prepare_vocals(project,pid,work,cancel,comfy.log),
                lambda output:verify_vocals(project,pid,output))
        ]

    def media_stages(pid,row):
        target=row["options"]["target"]
        def stage(kind):
            def inputs(deps):
                return {"storyboard":deps["storyboard"]["storyboard"],"config":fingerprint(config(pid)),
                        "keyframes":deps.get("image") if kind=="video" else None,
                        "vocals":deps.get("vocals") if kind=="video" else None,
                        "selections":project.read(pid)["selections"]}
            return Stage(kind,inputs,
                lambda _,cancel:prepare_media(pipeline,pid,kind,config(pid),cancel,comfy.log),
                lambda output:verify_media(pipeline,pid,kind,config(pid),output))
        result=[stage("image")]
        if target in ("video","export"): result.append(stage("video"))
        if target=="export":
            height=row["options"].get("height",1080)
            def review_inputs(deps):
                return {"images":deps["image"],"videos":deps["video"]}
            def review(deps,cancel):
                expected=fingerprint(review_inputs(deps))
                if row.get("approved_media")!=expected:
                    raise Blocked("Review the generated media before final assembly")
                return {"approval":expected}
            result.append(Stage("review",review_inputs,review,
                lambda output:isinstance(output,dict) and output.get("approval")==row.get("approved_media")))
            def export(deps,cancel):
                path=pipeline.export(pid,config(pid),height)
                return {"id":path.parent.name,"sha256":digest(path),
                        "versions":{r["scene"]:r["version"] for r in deps["video"]["scenes"]}}
            def verify_export(output):
                if not isinstance(output,dict): return False
                try:
                    path=project.project(pid)/"exports"/identifier(output["id"])
                    manifest=json.loads((path/"complete.json").read_text())
                    return (manifest["file"]=="music_video.mp4" and manifest["height"]==height
                        and manifest["versions"]==output["versions"]
                        and manifest["master"]==project.read(pid)["assets"]["master"]
                        and manifest["timeline"]==fingerprint(project.read(pid)["scenes"])
                        and digest(path/"music_video.mp4")==manifest["sha256"]==output["sha256"])
                except (OSError,ValueError,KeyError,TypeError): return False
            result.append(Stage("export",lambda deps:{"review":deps["review"],"video":deps["video"],"height":height},
                export,verify_export))
        return result

    def launch_run(pid,row):
        rid=row["id"]
        def notify(updated):
            state.update(run=rid,stage=updated.get("stage"))
        target=row["options"]["target"]
        stages=validation_stages(pid) if target=="validate" else preparation_stages(pid,row)
        if target in ("image","video","export"): stages+=media_stages(pid,row)
        result=launch(pid,"unified",lambda:runs.execute(pid,rid,stages,
            run_anchor(pid,target),queue.cancel_event,notify),run_id=rid)
        return {**result,"run":rid}

    @app.post("/api/projects/{pid}/runs")
    def start_run(pid:str,data:dict):
        with lock:
            ensure_idle()
            target=data.get("target")
            if target=="validate" and data=={"target":"validate"}:
                options={"target":"validate"}
            elif target in ("storyboard","image","video","export") and not set(data)-{"target","model","consent","send_audio","send_references","height"}:
                options={"target":target,"model":data.get("model",DEFAULT_MODEL)}
                if target=="export":
                    height=data.get("height",1080)
                    if type(height) is not int or height not in (720,1080,2160): raise ValueError("Invalid export resolution")
                    options["height"]=height
                if not isinstance(options["model"],str) or not re.fullmatch(r"gemini-[a-zA-Z0-9.-]{1,80}",options["model"]): raise ValueError("Invalid Gemini model")
                for name in ("consent","send_audio","send_references"):
                    value=data.get(name,False)
                    if type(value) is not bool: raise ValueError("Invalid consent option: "+name)
                    options[name]=value
                if not options["consent"] and (options["send_audio"] or options["send_references"]): raise ValueError("Media transmission requires Gemini consent")
            else: raise ValueError("Supported development targets: validate, storyboard, image, video, export")
            row=runs.create(pid,options,run_anchor(pid,target))
            return launch_run(pid,row)

    @app.get("/api/projects/{pid}/runs")
    def list_runs(pid:str):
        return runs.list(pid)

    @app.get("/api/projects/{pid}/runs/{rid}")
    def read_run(pid:str,rid:str):
        return runs.read(pid,rid)

    @app.get("/api/projects/{pid}/runs/{rid}/recovery")
    def run_recovery(pid:str,rid:str):
        row=runs.read(pid,rid)
        if row["status"]!="blocked" or row["stage"]!="storyboard": return []
        missing=missing_direction(project,pid)
        candidates=[]
        for draft in exact_drafts(project,director,pid,threading.Event()):
            if preserves_authored(project,pid,draft["plan"],missing):
                candidates.append({"id":draft["cache_key"],"type":"draft","preview":director.preview(pid,draft["plan"])})
        if project.read(pid).get("production_revision"):
            for checkpoint in recover_shot_checkpoints(director,pid):
                recovered=recover_shot_checkpoints(director,pid,checkpoint["checkpoint"])
                if preserves_authored(project,pid,recovered["plan"],missing):
                    candidates.append({"id":checkpoint["checkpoint"],"type":"checkpoint","preview":recovered["preview"]})
        return candidates

    @app.get("/api/projects/{pid}/runs/{rid}/review")
    def run_review(pid:str,rid:str):
        row=runs.read(pid,rid)
        if row["status"]!="blocked" or row["stage"]!="review": raise Conflict("Run is not awaiting media review")
        media={"images":row["stages"]["image"]["output"],"videos":row["stages"]["video"]["output"]}
        return {"media":media,"approval":fingerprint(media)}

    @app.post("/api/projects/{pid}/runs/{rid}/resume")
    def resume_run(pid:str,rid:str,data:dict=None):
        with lock:
            ensure_idle()
            row=runs.read(pid,rid)
            if row["anchor"]!=run_anchor(pid,row["options"]["target"]): raise Conflict("Production inputs changed; start a new run")
            # Completed creative stages pin the authored state, while a stage
            # interrupted before publishing may reconcile its own saved work.
            stages=row["stages"]
            def completed(name):
                entry=stages.get(name,{})
                return entry.get("output") if entry.get("status")=="complete" else None
            storyboard=completed("storyboard")
            production=completed("production")
            current=project.read(pid)
            if storyboard and storyboard["storyboard"]!=storyboard_identity(project,pid):
                raise Conflict("Storyboard changed; start a new run to use edited scenes")
            if production and production["revision"]!=current.get("production_revision"):
                raise Conflict("Production cast changed; start a new run")
            vocals=completed("vocals")
            if vocals and vocals.get("required") and vocals.get("vocals")!=current["assets"].get("vocals"):
                raise Conflict("Vocal source changed; start a new run")
            data=data or {}
            if set(data)-{"recovery","approved_media","authorize_gemini"}: raise ValueError("Unknown resume options")
            if len(data)>1: raise ValueError("Resolve one review or consent request at a time")
            if "authorize_gemini" in data:
                if data["authorize_gemini"] is not True: raise ValueError("Explicit consent required")
                if row["status"]!="blocked" or row["stage"] not in ("production","storyboard") or row["options"].get("consent"): raise Conflict("Run is not awaiting Gemini consent")
                # Explicit expansion of text-only authorization; media scope and model remain pinned.
                row["options"]["consent"]=True
                row.setdefault("authorization_history",[]).append({"scope":"text","at":time.time()})
                runs.save(row)
            if "approved_media" in data:
                if row["status"]!="blocked" or row["stage"]!="review": raise Conflict("Run is not awaiting media review")
                expected=fingerprint({"images":row["stages"]["image"]["output"],"videos":row["stages"]["video"]["output"]})
                if data["approved_media"]!=expected: raise Conflict("Media approval does not match reviewed results")
                row["approved_media"]=expected
                runs.save(row)
            if "recovery" in data:
                if row["status"]!="blocked" or row["stage"]!="storyboard": raise Conflict("Run is not awaiting storyboard review")
                choice=identifier(data["recovery"])
                if not any(item["id"]==choice for item in run_recovery(pid,rid)): raise Conflict("Recovery choice is no longer compatible")
                row["recovery"]=choice
                runs.save(row)
            return launch_run(pid,row)

    @app.post("/api/projects/{pid}/runs/{rid}/cancel")
    def cancel_run(pid:str,rid:str):
        if not operation.locked() or state.get("project")!=pid or state.get("run")!=rid:
            raise HTTPException(409,"This production run is not active")
        queue.cancel()
        return {"requested":True,"run":rid}

    @app.get("/api/projects/{pid}/runs/{rid}/events")
    async def run_events(pid:str,rid:str,request:Request):
        # Snapshot stream: every revision is authoritative, so reconnects
        # need no replay buffer. Polling remains the fallback for buffered tunnels.
        await run_in_threadpool(runs.read,pid,rid)
        async def stream():
            last=None
            heartbeat=time.monotonic()
            while not await request.is_disconnected():
                row=await run_in_threadpool(runs.read,pid,rid)
                if row["revision"]!=last:
                    last=row["revision"]
                    yield "id: "+str(last)+"\n"+"event: state\n"+"data: "+json.dumps(row,ensure_ascii=True)+"\n\n"
                    heartbeat=time.monotonic()
                elif time.monotonic()-heartbeat>=15:
                    yield ": heartbeat\n\n"
                    heartbeat=time.monotonic()
                if row["status"] in ("complete","failed","blocked","cancelled","interrupted"): break
                await asyncio.sleep(.5)
        return StreamingResponse(stream(),media_type="text/event-stream",
                                 headers={"X-Accel-Buffering":"no","Cache-Control":"no-cache"})

    @app.get("/api/operation")
    def operation_status():
        return {**state,"logs":list(logs)}

    @app.get("/api/telemetry")
    def hardware():
        return telemetry.read()

    @app.get("/api/health")
    def health():
        return {"status":"ok","generation_active":queue.lock.locked(),"workflow_automation":"registered graphs required","operation_active":operation.locked()}

    install_native(app,password,operation,lock)
    return app

def main():
    import uvicorn
    app=create_app(os.environ["ALINA_PROJECT_ROOT"],os.environ.get("ALINA_WORK","/content/alina/work"),os.environ.get("ALINA_COMFY","/content/alina/ComfyUI"),os.environ["ALINA_PASSWORD"])
    uvicorn.run(app,host="127.0.0.1",port=7861)

if __name__=="__main__": main()
