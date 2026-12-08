"""Advisory, local identity assessment. Uncalibrated scores never reject media."""
import math
import time
import json
from .store import atomic_json,digest,fingerprint,identifier
from .identity import VERSION as ENGINE_VERSION,cosine
from .identity_policy import classify
from .identity_refs import IdentityProfiles
from .artists import Artists
from .queue import Cancelled

VERSION="identity-assessment-v1"

def evaluate(faces,profile,decision,calibration=None):
    expectation=decision["expectation"]
    rows=[]
    for face in faces:
        scores=[cosine(face["feature"],ref["feature"]) for ref in profile["faces"]]
        flags=[]
        if face["pixels"]<64: flags.append("small_face")
        if face["sharpness"]<35: flags.append("low_sharpness")
        if face["confidence"]<.90: flags.append("low_detection_confidence")
        rows.append({"box":face["box"],"pixels":face["pixels"],"confidence":face["confidence"],"sharpness":face["sharpness"],
                     "score":max(scores),"quality_flags":flags})
    ranked=sorted((r for r in rows if not r["quality_flags"]),key=lambda r:r["score"],reverse=True)
    best=ranked[0]["score"] if ranked else None
    margin=best-ranked[1]["score"] if len(ranked)>1 else None
    result={"faces":rows,"best_score":best,"margin":margin,"expectation":expectation,"framing":decision["framing"],
            "status":"UNCERTAIN","reason":"uncalibrated_similarity","advisory":True}
    if expectation=="lead_absent":
        result.update(status="NOT_APPLICABLE",reason="lead_not_requested")
        if best is not None and best>=.5: result["warning"]="possible_unexpected_lead"
    elif expectation=="unknown":
        result.update(reason="unknown_lead_expectation")
    elif not ranked:
        result.update(reason="no_assessable_face")
    elif margin is not None and margin<.10:
        result.update(reason="ambiguous_face_match")
    else:
        # Descriptive bands only, inherited from prior LipSync experiment.
        # No PASS/FAIL until project-specific calibration is accepted.
        result["similarity_band"]="higher" if best>=.50 else "lower" if best<.42 else "borderline"
    if calibration and result["reason"]=="uncalibrated_similarity" and expectation=="lead_required":
        if best>=calibration["pass_score"]:
            result.update(status="PASS",reason="calibrated_match",advisory=False)
        elif best<calibration["fail_score"] and len(rows)==1 and decision["framing"] in ("closeup","extreme_closeup","medium"):
            result.update(status="FAIL",reason="calibrated_mismatch",advisory=False)
        else:
            result.update(reason="calibrated_uncertain")
    return result

class Assessments:
    def __init__(self,project,engine,log=print):
        self.project=project
        self.engine=engine
        self.log=log
        self.profiles=IdentityProfiles(Artists(project.root),engine)

    def context(self,pid,scene):
        artist=self.project.read(pid).get("artist",{})
        key=artist.get("identity_profile")
        if not key: return None
        profile=self.profiles.read(artist["id"],key)
        if profile["references"]!=artist["references"] or profile["engine"]!=ENGINE_VERSION:
            raise ValueError("Identity profile stale; refresh enrollment")
        return profile,classify(scene,artist["name"])

    def location(self,pid,record,context):
        profile,decision=context
        identity={"version":VERSION,"profile":profile["id"],"media_sha256":record["sha256"],"decision":decision}
        key=fingerprint(identity)
        folder=self.project.result_path(pid,record).parent/"identity-assessments"
        return folder/(key+".json"),identity

    def cached(self,pid,record,context):
        if context is None: return {"status":"LEGACY_UNVERIFIED","reason":"no_enrolled_profile"}
        path,key=self.location(pid,record,context)
        if not path.is_file(): return {"status":"LEGACY_UNVERIFIED","reason":"not_assessed"}
        row=json.loads(path.read_text())
        if row.get("key")!=key: raise ValueError("Identity assessment key mismatch")
        return row

    def assess(self,pid,scene,record,context=None):
        context=context or self.context(pid,scene)
        if context is None: raise ValueError("Enroll and attach an artist face before assessment")
        path=self.project.result_path(pid,record)
        if digest(path)!=record["sha256"]: raise ValueError("Keyframe checksum mismatch")
        existing=self.cached(pid,record,context)
        if existing["status"]!="LEGACY_UNVERIFIED": return existing
        start=time.monotonic()
        profile,decision=context
        result=evaluate(self.engine.inspect(path),profile,decision)
        target,key=self.location(pid,record,context)
        result.update(key=key,elapsed_seconds=round(time.monotonic()-start,3))
        target.parent.mkdir(exist_ok=True)
        atomic_json(target,result)
        self.log(f"Identity {scene['id']} {record['version'][:8]}: {result['status']} ({result['reason']})")
        return result

    def run(self,pid,selected,cancel):
        scenes=self.project.read(pid)["scenes"]
        if selected is not None:
            if not isinstance(selected,list) or not selected or not set(selected).issubset({s["id"] for s in scenes}): raise ValueError("Invalid scene selection")
            scenes=[s for s in scenes if s["id"] in selected]
        items=[]
        for scene in scenes:
            context=self.context(pid,scene)
            if context is None: raise ValueError("Enroll and attach an artist face before assessment")
            folder=self.project.project(pid)/"results"/identifier(scene["id"])/"image"
            for manifest in sorted(folder.glob("*/complete.json")):
                if cancel.is_set(): raise Cancelled()
                item={"scene":scene["id"],"version":manifest.parent.name}
                try:
                    record=json.loads(manifest.read_text())
                    if record["scene"]!=scene["id"] or record["kind"]!="image" or record["version"]!=manifest.parent.name:
                        raise ValueError("Invalid keyframe manifest")
                    result=self.assess(pid,scene,record,context)
                    item.update(status="complete",assessment=result["status"])
                except Exception as exc:
                    item.update(status="failed",error=str(exc))
                    self.log("Identity assessment failed: "+str(exc))
                items.append(item)
        return {"items":items}
