"""Deterministic production-shot compiler. Structured composition outranks legacy prose."""
from pathlib import Path
from .production import Productions
from .shot_contract import validate_shot
from .artists import Artists
from .identity_refs import IdentityProfiles
from .store import digest

VERSION="cast-prompt-v1"

def compile_shot(bible,scene):
    shot=validate_shot(scene["shot"],bible,scene["mode"])
    members={m["id"]:m for m in bible["cast"]}
    groups={g["id"]:g for g in bible["groups"]}
    subjects={**members,**groups}
    looks={m["id"]:m for m in bible["looks"]}
    worlds={m["id"]:m for m in bible["environments"]}
    required=[s for s in shot["visible_cast"] if s["presence"]=="required"]
    optional=[s for s in shot["visible_cast"] if s["presence"]=="optional"]
    visible=required+optional
    count=sum(s["count"] for s in required)
    framing=shot["framing"].replace("_"," ")
    clauses=[f"{framing.capitalize()} cinematic composition. {count} required visible people" if count else f"{framing.capitalize()} cinematic composition with no required people"]
    def describe(m):
        look=looks.get(m.get("look"),{})
        return ", ".join(x for x in [m["name"],m.get("role"),m.get("appearance"),look.get("wardrobe"),look.get("hair_makeup"),look.get("accessories"),m.get("props")] if x)
    for slot in visible:
        m=subjects[slot["subject"]]
        desc=describe(m)
        if slot["subject"] in groups and m.get("members"):
            desc+="; distinct members: "+"; ".join(describe(members[k]) for k in m["members"])
        clauses.append(f"{slot['presence'].capitalize()}: {slot['count']} {desc}, {slot['position']}, {slot['plane']}, {slot['visibility'].replace('_',' ')} visible, {slot['action']}")
    if shot["focus"]: clauses.append("Visual focus: "+", ".join(subjects[k]["name"] for k in shot["focus"]))
    world=worlds.get(shot["environment"],{})
    # Global layout may mention absent cast; only visible slots determine people.
    if world: clauses.append("Environment: "+", ".join(world[k] for k in ("name","description","layout","lighting") if world.get(k))+". Only the listed cast is visible in this shot")
    clauses.extend(x for x in (shot["camera"],shot["depth_of_field"],scene.get("emotion",""),bible["continuity"]) if x)
    excluded=[subjects[s["subject"]]["name"] for s in shot["visible_cast"] if s["presence"]=="excluded"]
    if excluded: clauses.append("Outside the frame: "+", ".join(excluded))
    if bible["exclusions"]: clauses.append("Avoid: "+bible["exclusions"])
    if count>1: clauses.append("Keep each required person distinct and visible in the specified position; do not turn this composition into a single-person portrait")
    if scene["mode"]=="singing": clauses.append("Singing target: "+members[shot["lip_sync_target"]]["name"]+" with visible unobstructed lips")
    image=". ".join(c.rstrip(". ") for c in clauses)+"."
    video_parts=[f"Maintain the keyframe composition, cast, individual appearances and environment. {shot['motion']}"]
    for s in visible: video_parts.append(subjects[s["subject"]]["name"]+": "+s["action"])
    if scene["mode"]=="singing": video_parts.append("Synchronize only "+members[shot["lip_sync_target"]]["name"]+" to the supplied vocal audio; other performers continue their specified actions")
    else: video_parts.append("Natural movement; no new performers or singing target")
    return {"image":image,"video":". ".join(video_parts)+".","required_count":count}

def resolve_production(project,pid,scene):
    if not scene.get("shot"): return None
    key=scene.get("production_revision")
    if not key: raise ValueError("Structured shot has no pinned production revision")
    production=Productions(project).load(pid,key)
    bible=production["bible"]
    compiled=compile_shot(bible,scene)
    shot=scene["shot"]
    members={m["id"]:m for m in bible["cast"]}
    groups={g["id"]:g for g in bible["groups"]}
    library=Artists(project.root)
    profiles=IdentityProfiles(library,None)
    entries=[]
    seen=set()
    warnings=[]
    order=[]
    for slot in sorted(shot["visible_cast"],key=lambda s:(s["presence"]!="required",s["subject"] not in shot["focus"])):
        if slot["presence"]=="excluded": continue
        for sid in groups.get(slot["subject"],{}).get("members",[slot["subject"]]):
            if sid in members and sid not in order: order.append(sid)
    def add(sid,role,path,kind):
        sha=digest(path)
        if sha in seen:
            if not any(e["subject"]==sid and e["sha256"]==sha for e in entries):
                raise ValueError("Same reference image assigned to distinct cast members")
            return
        if len(entries)>=4:
            raise ValueError("Shot exceeds four distinct cast references; simplify shot or use an approved shared composition reference")
        seen.add(sha)
        entries.append({"subject":sid,"role":role,"path":path,"kind":kind,"sha256":sha})
    for sid in order:
        m=members[sid]
        aid=m.get("artist_id")
        if aid:
            snapshot=production["artist_snapshots"][aid]
            roles=m.get("reference_roles",[])
            profile=profiles.read(aid,snapshot["identity_profile"]) if snapshot.get("identity_profile") else None
            if profile and profile["references"]!=snapshot["references"]: raise ValueError("Pinned artist profile mismatch")
            if profile and not roles: roles=[profile["primary"]]
            elif not roles and snapshot["references"]: roles=[next(iter(sorted(snapshot["references"])))]
            for role in roles:
                path=library.reference(aid,snapshot["references"][role],role)
                face=next((f for f in profile["faces"] if f["role"]==role),None) if profile else None
                close=shot["framing"] in ("closeup","extreme_closeup") and compiled["required_count"]<=1
                kind="original"
                if face and close:
                    path=profiles.directory(aid)/Path(face["crop"]).name
                    if digest(path)!=face["crop_sha256"]: raise ValueError("Face crop checksum mismatch")
                    kind="face crop"
                add(sid,role,path,kind)
        else:
            for role in m.get("reference_roles",[]):
                ref=production["project_references"][role]
                path=project.project(pid)/"assets"/Path(ref["file"]).name
                if digest(path)!=ref["sha256"]: raise ValueError("Pinned cast reference checksum mismatch")
                add(sid,role,path,"original")
        if not any(e["subject"]==sid for e in entries): warnings.append("Text-only cast member: "+m["name"])
    for slot in shot["visible_cast"]:
        if slot["presence"]!="excluded" and slot["subject"] in groups and not groups[slot["subject"]].get("members"):
            warnings.append("Text-only anonymous group: "+groups[slot["subject"]]["name"])
    if scene.get("identity_reference_override") and scene.get("references"):
        raise ValueError("Legacy reference override conflicts with structured cast routing; assign references in the production bible")
    prompt=compiled["image"]
    if entries:
        prompt+=" Reference assignments: "+"; ".join(f"image {i+1} depicts {members[e['subject']]['name']} ({e['kind']}); use only for that person" for i,e in enumerate(entries))+"."
    return {"version":VERSION,"production_revision":key,"entries":entries,"prompt":prompt,"video_prompt":compiled["video"],"required_count":compiled["required_count"],"warnings":warnings,"framing":shot["framing"],"expectation":"structured_cast"}
