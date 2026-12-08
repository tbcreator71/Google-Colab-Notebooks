"""Versioned production bibles independent of any particular artist or genre."""
import copy
import json
from .store import atomic_json, fingerprint, identifier
from .artists import Artists
from .identity_refs import IdentityProfiles

SCHEMA=2
FIELDS={"schema_version","title","cast","groups","looks","environments","sections","coverage","continuity","exclusions"}
MEMBER={"id","name","role","artist_id","appearance","look","props","reference_roles"}
GROUP={"id","name","members","count_min","count_max","appearance","role","look"}
LOOK={"id","wardrobe","hair_makeup","accessories"}
WORLD={"id","name","description","layout","lighting"}
SECTION={"id","label","start_frame","end_frame","provenance"}
COVERAGE={"section","subjects","shot_type","minimum"}

def string(value,limit=4000):
    if not isinstance(value,str) or len(value)>limit: raise ValueError("Invalid production text")
    return value

def rows(value,fields,limit=128):
    if not isinstance(value,list) or len(value)>limit: raise ValueError("Invalid production collection")
    seen=set()
    for row in value:
        if not isinstance(row,dict) or set(row)-fields or "id" not in row: raise ValueError("Invalid production row")
        key=identifier(row["id"])
        if key in seen: raise ValueError("Duplicate production ID: "+key)
        seen.add(key)
    return seen

def ids(value,allowed):
    if not isinstance(value,list) or len(value)>128 or any(not isinstance(x,str) or x not in allowed for x in value) or len(set(value))!=len(value):
        raise ValueError("Invalid production cross-reference")
    return value

def integer(value,lo,hi):
    if type(value) is not int or not lo<=value<=hi: raise ValueError("Invalid production count or frame")
    return value

def blank(title=""):
    return {"schema_version":SCHEMA,"title":title,"cast":[],"groups":[],"looks":[],"environments":[],"sections":[],"coverage":[],"continuity":"","exclusions":""}

def template(name):
    b=blank()
    def member(key,name,role,props=""):
        return {"id":key,"name":name,"role":role,"props":props}
    if name=="custom": return b
    if name not in ("solo","duet","ensemble","narrative"): raise ValueError("Unknown production template")
    if name=="narrative":
        b["cast"]=[member("actor_a","Character A","actor"),member("actor_b","Character B","actor")]
    else:
        b["cast"]=[member("vocalist_a","Lead vocalist","vocalist","microphone")]
        if name=="duet": b["cast"].append(member("vocalist_b","Second vocalist","vocalist","microphone"))
        if name=="ensemble":
            b["cast"] += [member("guitarist","Guitarist","instrumentalist","guitar"),member("bassist","Bassist","instrumentalist","bass guitar"),member("drummer","Drummer","instrumentalist","drum kit"),member("keyboardist","Keyboardist","instrumentalist","keyboards")]
            b["environments"]=[{"id":"performance_space","name":"Performance space","layout":"Lead center; instrumentalists in distinct visible positions"}]
            b["coverage"]=[{"section":"*","subjects":[r["id"]],"shot_type":"any","minimum":1} for r in b["cast"]]
    return b

class Productions:
    def __init__(self,project):
        self.project=project
        self.artists=Artists(project.root)

    def draft(self,pid,name="custom"):
        data=self.project.read(pid)
        b=template(name)
        artist=data.get("artist")
        if artist:
            if name=="custom": b["cast"]=[{"id":"vocalist_a","role":"vocalist"}]
            if name!="narrative":
                b["cast"][0].update(name=artist["name"],artist_id=artist["id"])
        b["title"]=data["name"]
        return b

    def validate(self,pid,b,refresh_artists=()):
        data=self.project.read(pid)
        if not isinstance(b,dict) or set(b)!=FIELDS or type(b["schema_version"]) is not int or b["schema_version"]!=SCHEMA: raise ValueError("Invalid production bible schema")
        b=copy.deepcopy(b)
        for k in ("title","continuity","exclusions"): string(b[k])
        cast=rows(b["cast"],MEMBER)
        groups=rows(b["groups"],GROUP)
        looks=rows(b["looks"],LOOK)
        worlds=rows(b["environments"],WORLD)
        sections=rows(b["sections"],SECTION,1000)
        if cast & groups: raise ValueError("Cast and group IDs must be distinct")
        snapshots={}
        project_references={}
        previous=self.current(pid)["artist_snapshots"] if data.get("production_revision") else {}
        for m in b["cast"]:
            for k in ("name","role","appearance","props"): string(m.get(k,""))
            if not m.get("name") or not m.get("role"): raise ValueError("Cast member requires name and role")
            if m.get("look") is not None and m["look"] not in looks: raise ValueError("Unknown cast look")
            aid=m.get("artist_id")
            if aid is not None:
                identifier(aid)
                if aid not in snapshots:
                    # Preserve the already attached artist snapshot rather than silently updating it.
                    record=self.artists.read(aid) if aid in refresh_artists else previous.get(aid) or (data.get("artist") if (data.get("artist") or {}).get("id")==aid else self.artists.read(aid))
                    refs=record["references"]
                    for role,entry in refs.items(): self.artists.reference(aid,entry,role)
                    snapshot={"id":aid,"name":record["name"],"references":refs}
                    if record.get("identity_profile"):
                        profile=IdentityProfiles(self.artists,None).read(aid,record["identity_profile"])
                        if profile["references"]!=refs: raise ValueError("Stale artist identity profile: "+aid)
                        snapshot["identity_profile"]=record["identity_profile"]
                    snapshots[aid]=snapshot
                ids(m.get("reference_roles",[]),set(snapshots[aid]["references"]))
            else:
                ids(m.get("reference_roles",[]),{k for k,v in data["assets"].items() if v["file"].lower().endswith((".png",".jpg",".jpeg",".webp"))})
                for role in m.get("reference_roles",[]):
                    self.project.asset_path(pid,role)
                    project_references[role]=data["assets"][role]
        for g in b["groups"]:
            for k in ("name","appearance","role"): string(g.get(k,""))
            if not g.get("name"): raise ValueError("Group name required")
            members=ids(g.get("members",[]),cast)
            lo=integer(g.get("count_min",len(members)),1,10000)
            hi=integer(g.get("count_max",lo),lo,10000)
            if members and (lo!=len(members) or hi!=len(members)): raise ValueError("Fixed group count must match membership")
            if g.get("look") is not None and g["look"] not in looks: raise ValueError("Unknown group look")
            g.update(count_min=lo,count_max=hi)
        for row in b["looks"]+b["environments"]:
            for k,v in row.items():
                if k!="id": string(v)
        end=0
        total=data["scenes"][-1]["end_frame"] if data["scenes"] else 0
        for s in b["sections"]:
            string(s.get("label",""))
            string(s.get("provenance",""))
            start=integer(s.get("start_frame"),0,total)
            stop=integer(s.get("end_frame"),start+1,total)
            if start<end: raise ValueError("Overlapping or unordered music sections")
            end=stop
        if not isinstance(b["coverage"],list) or len(b["coverage"])>1000: raise ValueError("Invalid coverage rules")
        for rule in b["coverage"]:
            if not isinstance(rule,dict) or set(rule)!=COVERAGE: raise ValueError("Invalid coverage rule")
            if rule["section"]!="*" and rule["section"] not in sections: raise ValueError("Unknown coverage section")
            if not ids(rule["subjects"],cast|groups): raise ValueError("Coverage subjects required")
            string(rule["shot_type"],100)
            integer(rule["minimum"],1,1000)
        return b,snapshots,project_references

    def current(self,pid):
        data=self.project.read(pid)
        key=data.get("production_revision")
        if not key: return {"revision":None,"bible":self.draft(pid),"artist_snapshots":{}}
        return self.load(pid,key)

    def load(self,pid,key):
        row=json.loads((self.project.project(pid)/"production-revisions"/(identifier(key)+".json")).read_text())
        if row.get("revision")!=key or fingerprint({k:v for k,v in row.items() if k!="revision"})!=key: raise ValueError("Production revision integrity mismatch")
        return row

    def save(self,pid,bible,base_revision,refresh_artists=()):
        data=self.project.read(pid)
        if base_revision!=data.get("production_revision"): raise ValueError("Production changed; reload before saving")
        b,snapshots,project_references=self.validate(pid,bible,refresh_artists)
        row={"bible":b,"artist_snapshots":snapshots,"project_references":project_references}
        key=fingerprint(row)
        row["revision"]=key
        folder=self.project.project(pid)/"production-revisions"
        folder.mkdir(exist_ok=True)
        atomic_json(folder/(key+".json"),row)
        data["production_revision"]=key
        atomic_json(self.project.project(pid)/"project.json",data)
        return row


    def refresh_artist(self,pid,aid):
        """Explicitly refresh artist identity without replanning or rewriting old revisions."""
        from .shot_contract import validate_shot
        from .director import Director
        data=self.project.read(pid)
        record=self.artists.read(aid)
        refs=record["references"]
        if not refs: raise ValueError("Artist has no references")
        for role,entry in refs.items(): self.artists.reference(aid,entry,role)
        snapshot={"id":aid,"name":record["name"],"references":refs}
        if record.get("identity_profile"):
            profile=IdentityProfiles(self.artists,None).read(aid,record["identity_profile"])
            if profile["references"]!=refs: raise ValueError("Re-enroll artist after replacing references")
            snapshot["identity_profile"]=record["identity_profile"]
        revisions={s["production_revision"] for s in data["scenes"] if s.get("production_revision") and not s.get("locked")}
        if data.get("production_revision"): revisions.add(data["production_revision"])
        mapping={}
        pending={}
        for key in revisions:
            old=self.load(pid,key)
            if aid not in old["artist_snapshots"]: continue
            new=copy.deepcopy(old)
            new.pop("revision")
            new["artist_snapshots"][aid]=copy.deepcopy(snapshot)
            for m in new["bible"]["cast"]:
                if m.get("artist_id")==aid: ids(m.get("reference_roles",[]),set(refs))
            replacement=fingerprint(new)
            new["revision"]=replacement
            pending[replacement]=new
            mapping[key]=replacement
        scenes=copy.deepcopy(data["scenes"])
        changed=[]
        for scene in scenes:
            key=scene.get("production_revision")
            if scene.get("locked") or key not in mapping: continue
            replacement=mapping[key]
            validate_shot(scene["shot"],pending[replacement]["bible"],scene["mode"])
            if key!=replacement:
                scene["production_revision"]=replacement
                changed.append(scene["id"])
        attached=data.get("artist")
        if attached and attached["id"]!=aid and not mapping: raise ValueError("Artist is not used by this project")
        Director(self.project).snapshot(pid,data)
        folder=self.project.project(pid)/"production-revisions"
        folder.mkdir(exist_ok=True)
        for key,row in pending.items(): atomic_json(folder/(key+".json"),row)
        if not attached or attached["id"]==aid: data["artist"]=snapshot
        if data.get("production_revision") in mapping: data["production_revision"]=mapping[data["production_revision"]]
        data["scenes"]=scenes
        atomic_json(self.project.project(pid)/"project.json",data)
        return {"artist":snapshot,"production_revision":data.get("production_revision"),"updated_scenes":changed,"locked_scenes":[s["id"] for s in scenes if s.get("locked")],"revisions":mapping}
