"""CPU-only storyboard exchange. All imported material is inert data."""
import copy
import json
import time
import uuid
from .store import atomic_json, fingerprint, identifier, validate_timeline
from .media import master_frames, segment
from .production import Productions
from .shot_contract import validate_shot, coverage, instructions as shot_instructions
from .music_analysis import analyze, suggest_timeline, compact_summary

BRIEF_FIELDS={"concept","setting","wardrobe","hair_makeup","lighting","cast","props","camera","continuity","exclusions","emotional_arc","lyrics"}
SCENE_FIELDS={"id","start_frame","end_frame","mode","section","image_prompt","video_prompt","framing","camera_motion","emotion","performers","seed","references"}
HEADER_FIELDS={"schema_version","project_id","master_sha256","base_revision","fps","total_frames","scenes"}

class Conflict(ValueError): pass

def bounded_text(value,name,limit=8000):
    if not isinstance(value,str) or len(value)>limit: raise ValueError("Invalid text: "+name)
    return value

def effective_prompt(scene,kind):
    return scene.get("image_prompt" if kind=="image" else "video_prompt") or scene.get("prompt","")

def revision(data):
    fields={k:data.get(k) for k in ("id","assets","artist","scenes","visual_direction")}
    if data.get("production_revision"): fields["production_revision"]=data["production_revision"]
    return fingerprint(fields)

def roles(data):
    available={k for k,v in data.get("assets",{}).items() if v["file"].lower().endswith((".png",".jpg",".jpeg",".webp"))}
    available.update(data.get("artist",{}).get("references",{}))
    return sorted(available)

class Director:
    def __init__(self,project):
        self.project=project

    def brief(self,pid):
        return self.project.read(pid).get("visual_direction",{})

    def save_brief(self,pid,brief):
        if not isinstance(brief,dict) or set(brief)-BRIEF_FIELDS-{"schema_version"}:
            raise ValueError("Unknown creative brief fields")
        if brief.get("schema_version",1)!=1: raise ValueError("Unsupported brief schema")
        clean={k:bounded_text(v,k,40000 if k=="lyrics" else 8000) for k,v in brief.items() if k in BRIEF_FIELDS}
        clean["schema_version"]=1
        data=self.project.read(pid)
        data["visual_direction"]=clean
        atomic_json(self.project.project(pid)/"project.json",data)
        return clean

    def packet(self,pid,seconds=5):
        data=self.project.read(pid)
        if "master" not in data["assets"]: raise ValueError("Upload master song first")
        master=self.project.asset_path(pid,"master")
        total=master_frames(master)
        scenes=data["scenes"] or segment(master,seconds)
        if len(scenes)>1000: raise ValueError("Too many scenes; use longer scene durations")
        analysis=analyze(self.project,pid)
        summary=compact_summary(analysis,scenes)
        activity={"method":analysis["version"],"scenes":[{"scene":r["scene"],"activity":r["vocal_activity"],"suggested_mode":("unclassified" if r["vocal_activity"] is None else "singing" if r["vocal_activity"]>=.25 else "cinematic")} for r in summary["scenes"]]}
        packet={"schema_version":1,"project_id":pid,"master_sha256":data["assets"]["master"]["sha256"],
                "base_revision":revision(data),"fps":25,"total_frames":total,
                "creative_brief":self.brief(pid),"available_reference_roles":roles(data),
                "existing_timeline":scenes,"vocal_activity":activity,"music_analysis":summary,
                "instructions":"Return a JSON object with exactly schema_version, project_id, master_sha256, base_revision, fps, total_frames, scenes. Copy header values unchanged. Keep all existing scene IDs and frame boundaries. For every scene provide id,start_frame,end_frame,mode (singing or cinematic),section,image_prompt,video_prompt,framing,camera_motion,emotion,performers (list of names),seed (integer 0..2147483647),references (object mapping reference_1..reference_4 to available role names). Preserve locked scenes; they will be retained by Studio. Use the complete creative brief and adjacent scenes for continuity. Image prompts describe the still composition; video prompts describe movement and singing. Vocal activity is an estimate, not exact lyric alignment. Return JSON only. Do not invent timing evidence."}
        if data.get("production_revision"):
            production=Productions(self.project).current(pid)
            packet["schema_version"]=2
            packet["production_bible"]=production["bible"]
            packet["production_revision"]=production["revision"]
            packet["instructions"]+=" "+shot_instructions(production["bible"])
            packet["coverage_status"]=coverage(production["bible"],[s for s in scenes if s.get("production_revision")==production["revision"]])
        return packet

    def analyze(self,pid,target=5,minimum=3,maximum=7):
        data=self.project.read(pid)
        if "master" not in data["assets"]: raise ValueError("Upload master song first")
        analysis=analyze(self.project,pid)
        proposed=suggest_timeline(analysis,target,minimum,maximum)
        if len(proposed)>1000: raise ValueError("Too many scenes; increase duration")
        return {"base_revision":revision(data),"cache_key":analysis["cache_key"],"total_frames":analysis["total_frames"],"proposed":proposed,"summary":compact_summary(analysis,proposed),"existing_summary":compact_summary(analysis,data["scenes"])}

    def apply_analysis(self,pid,request):
        data=self.project.read(pid)
        if request.get("base_revision")!=revision(data): raise Conflict("Project changed; analyze again")
        if data["scenes"]: raise Conflict("Existing timeline preserved; restore an empty revision or use a new project for automatic segmentation")
        result=self.analyze(pid,request.get("target",5),request.get("minimum",3),request.get("maximum",7))
        if request.get("cache_key")!=result["cache_key"]: raise Conflict("Audio analysis changed; analyze again")
        self.snapshot(pid,data)
        return self.project.save_scenes(pid,result["proposed"])

    def validate(self,pid,plan):
        data=self.project.read(pid)
        if not isinstance(plan,dict) or set(plan)!=HEADER_FIELDS: raise ValueError("Invalid storyboard envelope")
        schema=2 if data.get("production_revision") else 1
        if type(plan["schema_version"]) is not int or plan["schema_version"]!=schema: raise ValueError("Unsupported storyboard schema")
        production=Productions(self.project).current(pid) if schema==2 else None
        if plan["project_id"]!=pid: raise ValueError("Storyboard belongs to another project")
        if plan["master_sha256"]!=data["assets"].get("master",{}).get("sha256"): raise ValueError("Master song mismatch")
        if plan["base_revision"]!=revision(data): raise Conflict("Project changed; export a fresh planning packet")
        total=master_frames(self.project.asset_path(pid,"master"))
        if type(plan["fps"]) is not int or plan["fps"]!=25 or type(plan["total_frames"]) is not int or plan["total_frames"]!=total: raise ValueError("Timeline header mismatch")
        scenes=plan["scenes"]
        if not isinstance(scenes,list) or not 1<=len(scenes)<=1000: raise ValueError("Invalid scene count")
        if len(json.dumps(plan,ensure_ascii=False).encode("utf-8"))>16*1024**2: raise ValueError("Storyboard exceeds 16 MiB")
        previous={s["id"]:s for s in data["scenes"]}
        allowed_roles=set(roles(data))
        clean=[]
        for row in scenes:
            expected=SCENE_FIELDS|({"shot"} if schema==2 else set())
            if not isinstance(row,dict) or set(row)!=expected: raise ValueError("Invalid scene fields")
            sid=identifier(row["id"])
            if row["mode"] not in ("singing","cinematic"): raise ValueError("Invalid scene mode: "+sid)
            if type(row["seed"]) is not int or not 0<=row["seed"]<=2147483647: raise ValueError("Invalid seed: "+sid)
            if type(row["start_frame"]) is not int or type(row["end_frame"]) is not int: raise ValueError("Frame indices must be integers")
            if not 1<=row["end_frame"]-row["start_frame"]<=1500: raise ValueError("Scene length exceeds limits")
            for key in ("section","image_prompt","video_prompt","framing","camera_motion","emotion"):
                bounded_text(row[key],key)
            if not row["image_prompt"].strip() or not row["video_prompt"].strip(): raise ValueError("Both prompts required: "+sid)
            performers=row["performers"]
            if not isinstance(performers,list) or len(performers)>32: raise ValueError("Invalid performers")
            for name in performers: bounded_text(name,"performer",200)
            refs=row["references"]
            if not isinstance(refs,dict): raise ValueError("Invalid reference map")
            for key,role in refs.items():
                if key not in {"reference_1","reference_2","reference_3","reference_4"} or not isinstance(role,str) or role not in allowed_roles: raise ValueError("Unknown reference role")
            old=previous.get(sid,{})
            if old.get("locked"): clean.append(copy.deepcopy(old))
            else:
                merged={**old,**copy.deepcopy(row),"prompt":row["image_prompt"]}
                if schema==2:
                    validate_shot(row["shot"],production["bible"],row["mode"])
                    merged["production_revision"]=production["revision"]
                clean.append(merged)
        validate_timeline(scenes,total)
        validate_timeline(clean,total)
        if previous and [(s["id"],s["start_frame"],s["end_frame"]) for s in scenes]!=[(s["id"],s["start_frame"],s["end_frame"]) for s in data["scenes"]]:
            raise ValueError("Import must preserve existing scene IDs and boundaries")
        return data,clean

    def preview(self,pid,plan):
        data,clean=self.validate(pid,plan)
        old={s["id"]:s for s in data["scenes"]}
        result={"scene_count":len(clean),"changed":[s["id"] for s in clean if s!=old.get(s["id"])],
                "locked":[s["id"] for s in clean if s.get("locked")],
                "singing":sum(s["mode"]=="singing" for s in clean),
                "cinematic":sum(s["mode"]=="cinematic" for s in clean),"scenes":clean}
        if data.get("production_revision"):
            production=Productions(self.project).current(pid)
            result["coverage"]=coverage(production["bible"],[s for s in clean if s.get("production_revision")==production["revision"]])
        return result

    def snapshot(self,pid,data):
        folder=self.project.project(pid)/"director-revisions"
        folder.mkdir(exist_ok=True)
        version=uuid.uuid4().hex
        atomic_json(folder/(version+".json"),{"id":version,"created_ns":time.time_ns(),"master":data["assets"].get("master"),"scenes":data["scenes"]})
        return version

    def apply(self,pid,plan):
        data,clean=self.validate(pid,plan)
        self.snapshot(pid,data)
        return self.project.save_scenes(pid,clean)

    def revisions(self,pid):
        self.project.read(pid)
        rows=[]
        for path in (self.project.project(pid)/"director-revisions").glob("*.json"):
            r=json.loads(path.read_text())
            rows.append({"id":r["id"],"created_ns":r["created_ns"],"scene_count":len(r["scenes"])})
        return sorted(rows,key=lambda r:r["created_ns"],reverse=True)

    def restore(self,pid,version,base_revision):
        data=self.project.read(pid)
        if base_revision!=revision(data): raise Conflict("Project changed; refresh before restoring")
        old=json.loads((self.project.project(pid)/"director-revisions"/(identifier(version)+".json")).read_text())
        if old["master"]!=data["assets"].get("master"): raise ValueError("Master song mismatch")
        if old["scenes"]: validate_timeline(old["scenes"],master_frames(self.project.asset_path(pid,"master")))
        self.snapshot(pid,data)
        data["scenes"]=old["scenes"]
        atomic_json(self.project.project(pid)/"project.json",data)
        return data["scenes"]
