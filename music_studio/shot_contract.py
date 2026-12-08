"""Structured shot contracts and global coverage accounting; no model dependencies."""
from .store import identifier
from .production import string,integer

VERSION="shot-contract-v1"
FRAMINGS={"extreme_closeup","closeup","medium","full_body","wide","detail"}
FIELDS={"framing","environment","focus","visible_cast","camera","depth_of_field","motion","lip_sync_target"}
SLOT={"subject","presence","count","position","plane","action","visibility"}

def validate_shot(shot,bible,mode):
    if not isinstance(shot,dict) or set(shot)!=FIELDS: raise ValueError("Invalid shot contract fields")
    members={m["id"]:m for m in bible["cast"]}
    groups={g["id"]:g for g in bible["groups"]}
    subjects={**members,**groups}
    worlds={w["id"] for w in bible["environments"]}
    if shot["framing"] not in FRAMINGS: raise ValueError("Invalid shot framing")
    if shot["environment"] is not None and (not isinstance(shot["environment"],str) or shot["environment"] not in worlds): raise ValueError("Unknown shot environment")
    for k in ("camera","depth_of_field","motion"): string(shot[k],2000)
    if not isinstance(shot["visible_cast"],list) or len(shot["visible_cast"])>128: raise ValueError("Invalid visible cast")
    seen=set()
    required=set()
    visible=set()
    for slot in shot["visible_cast"]:
        if not isinstance(slot,dict) or set(slot)!=SLOT: raise ValueError("Invalid cast slot")
        sid=identifier(slot["subject"])
        if sid not in subjects or sid in seen: raise ValueError("Unknown or duplicate shot subject: "+sid)
        seen.add(sid)
        presence=slot["presence"]
        if presence not in ("required","optional","excluded"): raise ValueError("Invalid presence")
        count=integer(slot["count"],0,10000)
        if presence=="excluded":
            if count!=0: raise ValueError("Excluded subject count must be zero")
        else:
            lo,hi=(groups[sid]["count_min"],groups[sid]["count_max"]) if sid in groups else (1,1)
            integer(count,lo,hi)
            visible.add(sid)
            if presence=="required": required.add(sid)
        if slot["plane"] not in ("foreground","midground","background"): raise ValueError("Invalid depth plane")
        if slot["visibility"] not in ("face","full_body","upper_body","hands","silhouette","partial"): raise ValueError("Invalid visibility")
        for k in ("position","action"): string(slot[k],2000)
    for sid in visible & groups.keys():
        if set(groups[sid].get("members",[])) & visible: raise ValueError("Group members cannot also occupy separate cast slots")
    focus=shot["focus"]
    if not isinstance(focus,list) or any(not isinstance(x,str) or x not in visible for x in focus) or len(set(focus))!=len(focus):
        raise ValueError("Focus must name visible subjects")
    target=shot["lip_sync_target"]
    if target is not None and not isinstance(target,str): raise ValueError("Invalid lip-sync target")
    if mode=="singing":
        if target not in required or target not in members or members[target]["role"]!="vocalist": raise ValueError("Singing shot needs one required vocalist target")
        slot=next(s for s in shot["visible_cast"] if s["subject"]==target)
        if slot["visibility"] not in ("face","upper_body","full_body"): raise ValueError("Singing target face must be visible")
    elif target is not None: raise ValueError("Cinematic shot cannot specify a lip-sync target")
    count=sum(s["count"] for s in shot["visible_cast"] if s["presence"]=="required" and s["visibility"] in ("face","full_body","upper_body"))
    if shot["framing"]=="extreme_closeup" and count>1: raise ValueError("Extreme close-up cannot require multiple clearly visible people")
    return shot

def coverage(bible,scenes):
    sections={s["id"]:s for s in bible["sections"]}
    groups={g["id"]:g for g in bible["groups"]}
    report=[]
    for rule in bible["coverage"]:
        matched=[]
        for scene in scenes:
            shot=scene.get("shot")
            if not shot: continue
            if rule["section"]!="*":
                section=sections[rule["section"]]
                if not (section["start_frame"]<=scene["start_frame"] and scene["end_frame"]<=section["end_frame"]): continue
            if rule["shot_type"] not in ("any",shot["framing"]): continue
            visible=set()
            for slot in shot["visible_cast"]:
                if slot["presence"]!="required": continue
                visible.add(slot["subject"])
                visible.update(groups.get(slot["subject"],{}).get("members",[]))
            if set(rule["subjects"]).issubset(visible): matched.append(scene["id"])
        report.append({"rule":rule,"matched":matched,"deficit":max(0,rule["minimum"]-len(matched))})
    return report

def instructions(bible):
    return """Use the production bible as the authoritative cast and environment registry. Before composing each prompt, choose a shot that contributes to whole-song coverage. Do not put the lead singer in every scene. Instrumentalists and dancers must receive explicit visible positions and actions whenever required. Vocal activity does not require a visible singer: use cinematic mode for instrumentalist or narrative cutaways even while vocals continue. Return the usual scene fields plus shot, with exactly framing (extreme_closeup, closeup, medium, full_body, wide, detail), environment (registered ID or null), focus (visible subject IDs), visible_cast (array of objects with subject ID, presence required/optional/excluded, count integer, position text, plane foreground/midground/background, action text, visibility face/full_body/upper_body/hands/silhouette/partial), camera text, depth_of_field text, motion text, lip_sync_target (one required vocalist ID for singing, null otherwise). Use registered IDs only; do not invent people or groups. Excluded slots have count zero. Group counts must match the bible. Use wide or medium framing and adequate depth of field when several people must be visible. The image prompt describes the frozen composition; video prompt animates only visible subjects. No new performer appears solely through video motion. The performers list must describe the visible cast, not the entire roster."""


def validate_global_plan(plan,bible,timeline,targets):
    """Validate compact whole-song direction before requesting expensive scene prose."""
    if not isinstance(plan,dict) or set(plan)!={"shots","visual_arc"}: raise ValueError("Invalid global direction envelope")
    string(plan["visual_arc"],8000)
    if not isinstance(plan["shots"],list) or len(plan["shots"])!=len(targets): raise ValueError("Global direction must cover every requested scene")
    originals={s["id"]:s for s in timeline}
    result={}
    for row in plan["shots"]:
        if not isinstance(row,dict) or set(row)!={"id","mode","section","shot"}: raise ValueError("Invalid global shot row")
        sid=identifier(row["id"])
        if sid not in targets or sid in result: raise ValueError("Unexpected or duplicate global shot")
        if row["mode"] not in ("singing","cinematic"): raise ValueError("Invalid global shot mode")
        string(row["section"],200)
        validate_shot(row["shot"],bible,row["mode"])
        result[sid]={**row,"start_frame":originals[sid]["start_frame"],"end_frame":originals[sid]["end_frame"]}
    if set(result)!=set(targets): raise ValueError("Global direction omitted scenes")
    return result
