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
        entry={"file":name,"sha256":checksum}
        record["references"][role]=entry
        atomic_json(self.folder(artist)/"artist.json",record)
        return entry

    def reference(self,artist,entry):
        name=entry["file"]
        if Path(name).name!=name: raise ValueError("Invalid reference filename")
        path=self.folder(artist)/"references"/name
        if digest(path)!=entry["sha256"]: raise IOError("Corrupt artist reference")
        return path

    def attach(self,project,pid,artist):
        # Snapshot the identity; later artist edits must not silently change existing projects.
        record=self.read(artist)
        if not record["references"]: raise ValueError("Artist has no references")
        for entry in record["references"].values(): self.reference(artist,entry)
        data=project.read(pid)
        data["artist"]={"id":artist,"name":record["name"],"references":record["references"]}
        atomic_json(project.project(pid)/"project.json",data)
        return data["artist"]
