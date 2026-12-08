"""Consent-gated text-only production proposals. Never modifies project state."""
import json
import re
import requests
from .production import Productions
from .gemini_director import BASE,MAX_BYTES,request_with_retry,provider_error
from .store import fingerprint,atomic_json
from .queue import Cancelled

VERSION="production-proposal-v1"

def propose(project,pid,key,model,brief,consent,cancel=None,log=print):
    if consent is not True: raise ValueError("Explicit consent to Gemini text processing required")
    if not key: raise ValueError("Configure GEMINI_API_KEY")
    if not isinstance(model,str) or not re.fullmatch(r"gemini-[a-zA-Z0-9.-]{1,80}",model): raise ValueError("Invalid Gemini model")
    service=Productions(project)
    data=project.read(pid)
    current=service.current(pid)
    artist=data.get("artist",{})
    # Deliberately omit asset bytes, filenames, library roster, biometric data and lyrics.
    context={"brief":{k:v for k,v in brief.items() if k not in ("lyrics","schema_version")},
             "artist":{"id":artist["id"],"name":artist["name"]} if artist else None,
             "existing_bible":current["bible"],
             "timeline":[{k:s.get(k) for k in ("id","start_frame","end_frame","section")} for s in data["scenes"]]}
    instruction="""Propose a reusable production bible using the provided creative brief. Return exactly one JSON object with schema_version=2,title,cast,groups,looks,environments,sections,coverage,continuity,exclusions. Collections are arrays. Cast rows: id,name,role, optional artist_id,appearance,look,props,reference_roles. Use vocalist for singing roles. Assign the supplied artist ID to their intended role only; do not invent artist IDs or reference roles. Supporting people may be text-only. Groups: id,name,role,appearance,count_min,count_max, optional members (cast IDs),look. For fixed membership counts equal membership size. Looks: id,wardrobe,hair_makeup,accessories. Environments: id,name,description,layout,lighting. Sections: id,label,start_frame,end_frame,provenance; use existing timeline evidence only, no guessed exact chorus boundaries. Leave sections empty when unknown. Coverage: section (existing section ID or *),subjects (cast/group IDs),shot_type (any,wide,medium,closeup,full_body,detail),minimum. Use explicit requested ensemble counts and roles; include separate instrumentalist coverage and group-wide coverage when appropriate, without forcing a singer into every shot. When chorus timing is unknown, describe conditional chorus placement in continuity and require at least one group-wide shot globally; never claim exact timestamps. Honor the brief; no invented band for solo or narrative concepts. Use distinct stable ASCII IDs. Preserve approved identity assignments and existing intentional cast details. This is a proposal for user review, not permission to change the project. Return JSON only."""
    identity={"version":VERSION,"model":model,"context":context,"base_revision":current["revision"]}
    cache_key=fingerprint(identity)
    folder=project.project(pid)/"production-proposals"
    path=folder/(cache_key+".json")
    if cancel is not None and cancel.is_set(): raise Cancelled()
    if path.is_file():
        saved=json.loads(path.read_text())
        service.validate(pid,saved["bible"])
        if saved.get("cache_key")!=cache_key: raise ValueError("Proposal cache mismatch")
        return saved
    payload={"contents":[{"role":"user","parts":[{"text":instruction+"\n"+json.dumps(context,ensure_ascii=False)}]}],"generationConfig":{"responseMimeType":"application/json","maxOutputTokens":16384}}
    if len(json.dumps(payload).encode())>MAX_BYTES: raise ValueError("Production proposal request too large")
    log("Gemini: proposing reusable cast, looks, environments and coverage (text only)")
    response=request_with_retry(requests.post,BASE+model+":generateContent",headers={"x-goog-api-key":key},json=payload,timeout=(10,180),allow_redirects=False,cancel=cancel,log=log)
    if response.status_code!=200: raise ValueError(provider_error(response,model))
    try:
        body=response.json()
        candidate=body["candidates"][0]
        if candidate.get("finishReason")!="STOP": raise ValueError()
        bible=json.loads("".join(p.get("text","") for p in candidate["content"]["parts"] if not p.get("thought")))
    except (ValueError,TypeError,KeyError,IndexError):
        raise ValueError("Gemini did not return a complete production proposal") from None
    if cancel is not None and cancel.is_set(): raise Cancelled()
    allowed={m.get("artist_id") for m in current["bible"]["cast"] if m.get("artist_id")}
    if artist: allowed.add(artist["id"])
    if not isinstance(bible,dict) or not isinstance(bible.get("cast"),list): raise ValueError("Invalid proposal cast")
    for m in bible["cast"]:
        if not isinstance(m,dict) or (m.get("artist_id") is not None and m["artist_id"] not in allowed): raise ValueError("Proposal invented an artist identity")
    bible,_,_=service.validate(pid,bible)
    record={"cache_key":cache_key,"base_revision":current["revision"],"bible":bible,"model":model,"method":VERSION}
    folder.mkdir(exist_ok=True)
    atomic_json(path,record)
    log("Production proposal validated and saved; project unchanged")
    return record
