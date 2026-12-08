"""Deterministic scene-aware identity conditioning, separate from authored prompts."""
import re
from .artists import Artists
from .identity_refs import IdentityProfiles
from .store import digest

VERSION="scene-identity-v1"

def normalize(value):
    return re.sub(r"[^\w]+"," ",str(value).casefold()).strip()

def classify(scene,artist_name):
    explicit=scene.get("lead_expectation","auto")
    if explicit not in ("auto","lead_required","lead_optional","lead_absent","unknown"):
        raise ValueError("Invalid lead expectation")
    prompt=scene.get("image_prompt") or scene.get("prompt","")
    name=normalize(artist_name)
    names={name,name.split()[0]} if name else set()
    def mentions(value):
        return any(re.search(r"(?<!\w)"+re.escape(n)+r"(?!\w)",normalize(value)) for n in names)
    performers=scene.get("performers",[])
    if explicit!="auto": expectation,reason=explicit,"manual override"
    elif scene.get("mode")=="singing": expectation,reason="lead_required","singing scene"
    elif any(mentions(x) for x in performers): expectation,reason="lead_required","artist listed"
    elif performers: expectation,reason="lead_absent","other performers listed"
    elif mentions(prompt): expectation,reason="lead_required","artist named in prompt"
    else: expectation,reason="unknown","no explicit lead evidence"
    framing=normalize(scene.get("framing",""))
    if not framing: framing=normalize(prompt)
    shot="unknown"
    for pattern,label in ((r"extreme close up|extreme closeup","extreme_closeup"),(r"medium close up|medium closeup","closeup"),(r"close up|closeup|portrait","closeup"),(r"full body|full length","full_body"),(r"wide|establishing","wide"),(r"medium","medium"),(r"detail|insert","detail")):
        if re.search(pattern,framing):
            shot=label
            break
    return {"expectation":expectation,"reason":reason,"framing":shot}

def resolve(project,pid,scene,config):
    data=project.read(pid)
    artist=data.get("artist",{})
    key=artist.get("identity_profile")
    if not key or scene.get("identity_conditioning")=="legacy": return None
    library=Artists(project.root)
    profiles=IdentityProfiles(library,None)
    profile=profiles.read(artist["id"],key)
    if profile["references"]!=artist["references"]: raise ValueError("Enrolled identity snapshot is stale; refresh artist enrollment")
    decision=classify(scene,artist.get("name",""))
    faces={f["role"]:f for f in profile["faces"]}
    purposes=profile["purposes"]
    def original(role):
        if role in data["assets"]: return project.asset_path(pid,role)
        if role in artist["references"]: return library.reference(artist["id"],artist["references"][role],role)
        raise ValueError("Unknown reference role: "+role)
    def crop(role):
        f=faces[role]
        library.reference(artist["id"],artist["references"][role],role)
        path=profiles.directory(artist["id"])/f["crop"]
        if path.name!=f["crop"] or digest(path)!=f["crop_sha256"]: raise ValueError("Identity crop integrity mismatch: "+role)
        return path
    entries=[]
    seen=set()
    def add(role,kind):
        path=crop(role) if kind=="face crop" else original(role)
        sha=digest(path)
        if sha not in seen:
            seen.add(sha)
            entries.append({"role":role,"kind":kind,"path":path,"sha256":sha})
    expectation=decision["expectation"]
    close=decision["framing"] in ("closeup","extreme_closeup")
    overrides=scene.get("references",{})
    # Explicit non-profile overrides remain authoritative; familiar default slot mappings
    # are treated as legacy director suggestions rather than deliberate custom overrides.
    defaults=config.get("references",{})
    custom=[role for slot,role in sorted(overrides.items()) if scene.get("identity_reference_override") or role!=defaults.get(slot)]
    for role in custom:
        if expectation=="lead_absent" and purposes.get(role) not in ("environment","supporting_performer"):
            raise ValueError("Lead-absent scene has explicit artist reference override: "+role)
        add(role,"original")
    if expectation in ("lead_required","lead_optional"):
        primary=profile["primary"]
        add(primary,"face crop")
        if close:
            for role in faces:
                if role!=primary and len(entries)<2: add(role,"face crop")
        else:
            body=next((r for r,p in purposes.items() if p in ("body","wardrobe") and r!=primary),None)
            if body: add(body,"original")
            elif len(entries)<2:
                # Preserve the existing full-body/default reference when its purpose is unknown.
                fallback=next((r for r in defaults.values() if r!=primary and r in artist["references"] and r not in faces and purposes.get(r,"unknown")=="unknown"),primary)
                add(fallback,"original")
    elif expectation=="lead_absent":
        for role,purpose in purposes.items():
            if purpose in ("environment","supporting_performer") and len(entries)<2: add(role,"original")
    else:
        # Uncertain scenes retain existing original references; do not invent lead presence.
        for slot,role in sorted(defaults.items()):
            if slot.startswith("reference_") and len(entries)<2: add(overrides.get(slot,role),"original")
    if len(entries)>4: raise ValueError("Too many distinct scene references")
    prompt=scene.get("image_prompt") or scene.get("prompt","")
    if expectation in ("lead_required","lead_optional"):
        prompt+="\nPreserve the same facial identity, facial structure, eye shape and proportions as the enrolled artist reference. Keep the requested pose, expression, wardrobe and scene lighting."
    if entries:
        prompt+="\nReference images in order: "+", ".join(f"{i+1}: {e['kind']} ({purposes.get(e['role'],'reference')})" for i,e in enumerate(entries))+"."
    return {**decision,"version":VERSION,"profile":key if expectation!="lead_absent" else None,"entries":entries,"prompt":prompt}
