"""Immutable artist enrollment profiles and contextual face crops."""
import json
from pathlib import Path
from .store import atomic_json,digest,fingerprint,identifier
from .identity import VERSION,MODELS,enrollment_face,cosine

PURPOSES={"face_front","face_three_quarter","body","wardrobe","environment","supporting_performer","unknown"}
PROFILE_SCHEMA=1

def public_profile(profile):
    if not profile: return None
    return {**{k:v for k,v in profile.items() if k!="faces"},"faces":[{k:v for k,v in f.items() if k!="feature"} for f in profile["faces"]]}

class IdentityProfiles:
    def __init__(self,artists,engine):
        self.artists=artists
        self.engine=engine

    def directory(self,artist):
        return self.artists.folder(artist)/"identity-profiles"

    def read(self,artist,key):
        key=identifier(key)
        p=json.loads((self.directory(artist)/(key+".json")).read_text())
        if p.get("id")!=key or fingerprint({k:v for k,v in p.items() if k!="id"})!=key:
            raise ValueError("Identity profile integrity mismatch")
        return p

    def current(self,artist):
        record=self.artists.read(artist)
        key=record.get("identity_profile")
        if not key: return None
        return self.read(artist,key)

    def enroll(self,artist,primary,alternates=(),purposes=None):
        from PIL import Image,ImageOps
        record=self.artists.read(artist)
        roles=[primary,*alternates]
        if len(roles)>4 or len(set(roles))!=len(roles): raise ValueError("Choose one primary portrait and up to three distinct alternate portraits")
        if any(role not in record["references"] for role in roles): raise ValueError("Unknown enrollment reference")
        purposes=dict(purposes or {})
        if any(k not in record["references"] or v not in PURPOSES for k,v in purposes.items()): raise ValueError("Invalid reference purpose")
        purposes.setdefault(primary,"face_front")
        for role in alternates: purposes.setdefault(role,"face_three_quarter")
        # Reuse an identical previously enrolled profile rather than recomputing embeddings.
        previous=self.current(artist)
        if previous and previous["engine"]==VERSION and previous["references"]==record["references"] and previous["primary"]==primary and previous["purposes"]==purposes and [f["role"] for f in previous["faces"]]==roles:
            if all((self.directory(artist)/f["crop"]).is_file() and digest(self.directory(artist)/f["crop"])==f["crop_sha256"] for f in previous["faces"]):
                return public_profile(previous)
        directory=self.directory(artist)
        directory.mkdir(exist_ok=True)
        faces=[]
        for role in roles:
            entry=record["references"][role]
            source=self.artists.reference(artist,entry,role)
            face=enrollment_face(self.engine.inspect(source))
            # Contextual generation crop, distinct from SFace aligned embedding crop.
            with Image.open(source) as original:
                image=ImageOps.exif_transpose(original).convert("RGB")
                w,h=image.size
                x1,y1,x2,y2=face["box"]
                bw,bh=(x2-x1)*w,(y2-y1)*h
                box=(max(0,int(x1*w-.45*bw)),max(0,int(y1*h-.65*bh)),min(w,int(x2*w+.45*bw)),min(h,int(y2*h+.35*bh)))
                crop=image.crop(box)
                crop.thumbnail((1024,1024))
                import io
                stream=io.BytesIO()
                crop.save(stream,format="PNG")
            import hashlib,os,uuid
            payload=stream.getvalue()
            checksum=hashlib.sha256(payload).hexdigest()
            target=directory/(checksum+".png")
            if not target.is_file() or digest(target)!=checksum:
                tmp=directory/(uuid.uuid4().hex+".partial")
                tmp.write_bytes(payload)
                os.replace(tmp,target)
            if digest(target)!=checksum: raise ValueError("Identity crop verification failed")
            row={**face,"role":role,"source_sha256":entry["sha256"],"crop":target.name,"crop_sha256":checksum}
            if faces:
                row["primary_similarity"]=cosine(faces[0]["feature"],row["feature"])
                # Conservative enrollment guard; not a calibrated generated-image pass threshold.
                if row["primary_similarity"]<.42: raise ValueError("Alternate portrait does not sufficiently match primary; review references")
            faces.append(row)
        profile={"schema":PROFILE_SCHEMA,"engine":VERSION,"weights":{n:v[2] for n,v in MODELS.items()},
                 "artist":artist,"primary":primary,"references":record["references"],"purposes":purposes,"faces":faces,
                 "thresholds_calibrated":False}
        key=fingerprint(profile)
        profile["id"]=key
        atomic_json(directory/(key+".json"),profile)
        record["identity_profile"]=key
        atomic_json(self.artists.folder(artist)/"artist.json",record)
        return public_profile(profile)

    def status(self,artist,references=None,key=None):
        profile=self.read(artist,key) if key else self.current(artist)
        if profile is None:
            record=self.artists.read(artist)
            return {"configured":False,"stale":bool(record.get("stale_identity_profile"))}
        current=references if references is not None else self.artists.read(artist)["references"]
        return {"configured":True,"stale":current!=profile["references"],"profile":public_profile(profile)}
