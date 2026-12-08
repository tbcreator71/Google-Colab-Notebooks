"""Persistent versioned artist reference collections, independent of song projects."""
import json
import shutil
import uuid
from pathlib import Path
from .store import atomic_json,digest,identifier

class Artists:
    def __init__(self,root):
        self.root=Path(root)/"_artists"
        self.root.mkdir(parents=True,exist_ok=True)

    def folder(self,artist):
        return self.root/identifier(artist)

    def read(self,artist):
        return json.loads((self.folder(artist)/"artist.json").read_text())

    def create(self,name):
        name=str(name).strip()
        if not name or len(name)>200: raise ValueError("Invalid artist name")
        artist=uuid.uuid4().hex
        folder=self.folder(artist)
        folder.mkdir()
        record={"id":artist,"name":name,"references":{}}
        atomic_json(folder/"artist.json",record)
        return record

    def list(self):
        return [self.read(p.parent.name) for p in sorted(self.root.glob("*/artist.json"))]

    def upload(self,artist,role,source):
        role=identifier(role)
        source=Path(source)
        suffix=source.suffix.lower()
        if suffix not in (".png",".jpg",".jpeg",".webp"): raise ValueError("Expected reference image")
        from PIL import Image
        with Image.open(source) as image:
            image.verify()
        record=self.read(artist)
        folder=self.folder(artist)/"references"
        folder.mkdir(exist_ok=True)
        checksum=digest(source)
        name=checksum+suffix
        target=folder/name
        if not target.is_file() or digest(target)!=checksum:
            partial=folder/(uuid.uuid4().hex+".partial")
            shutil.copyfile(source,partial)
            if digest(partial)!=checksum: raise IOError("Reference copy mismatch")
            partial.replace(target)
        if not target.is_file() or digest(target)!=checksum:
            raise IOError("Artist reference destination verification failed for "+role+"; retry upload")
        entry={"file":name,"sha256":checksum}
        if record["references"].get(role)!=entry:
            previous=record.pop("identity_profile",None)
            if previous: record["stale_identity_profile"]=previous
        record["references"][role]=entry
        atomic_json(self.folder(artist)/"artist.json",record)
        return entry

    def reference(self,artist,entry,role="unknown"):
        name=entry["file"]
        if Path(name).name!=name: raise ValueError("Invalid reference filename")
        path=self.folder(artist)/"references"/name
        try:
            actual=digest(path)
        except OSError as exc:
            raise ValueError(f"Artist reference {role} missing or unreadable; re-upload the original image and refresh project identity. Expected {entry['sha256'][:12]}") from exc
        if actual!=entry["sha256"]:
            raise ValueError(f"Artist reference {role} checksum mismatch (expected {entry['sha256'][:12]}, actual {actual[:12]}); re-upload image and refresh project identity")
        return path

    def status(self,artist,references):
        rows=[]
        for role,entry in references.items():
            try:
                self.reference(artist,entry,role)
                rows.append({"role":role,"sha256":entry["sha256"],"valid":True})
            except (ValueError,OSError) as exc:
                rows.append({"role":role,"sha256":entry["sha256"],"valid":False,"error":str(exc)})
        return rows

    def attach(self,project,pid,artist):
        # Snapshot the identity; later artist edits must not silently change existing projects.
        record=self.read(artist)
        if not record["references"]: raise ValueError("Artist has no references")
        for role,entry in record["references"].items(): self.reference(artist,entry,role)
        data=project.read(pid)
        data["artist"]={"id":artist,"name":record["name"],"references":record["references"]}
        if record.get("identity_profile"):
            data["artist"]["identity_profile"]=record["identity_profile"]
        atomic_json(project.project(pid)/"project.json",data)
        return data["artist"]
