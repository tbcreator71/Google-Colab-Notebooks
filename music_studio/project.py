"""Persistent project editing and verified local asset staging."""
import json
import shutil
import uuid
import os
from pathlib import Path
from .store import Store, atomic_json, digest, identifier, fingerprint, validate_timeline
from .media import master_frames, segment, probe, assemble, check_cancel

class Project(Store):
    def asset(self, pid, role, source):
        identifier(role)
        source=Path(source)
        if not source.is_file(): raise FileNotFoundError(source)
        if role in ("master","vocals"): probe(source,"a")
        p=self.project(pid)
        data=self.read(pid)
        key=digest(source)
        suffix=source.suffix.lower()
        if suffix not in (".wav",".mp3",".flac",".m4a",".ogg",".aac",".png",".jpg",".jpeg",".webp"):
            raise ValueError("Unsupported asset format")
        directory=p/"assets"
        directory.mkdir(exist_ok=True)
        dest=directory/(key+suffix)
        if not dest.exists() or digest(dest)!=key:
            tmp=directory/(uuid.uuid4().hex+".partial")
            shutil.copyfile(source,tmp)
            if digest(tmp)!=key: raise IOError("Asset verification failed")
            os.replace(tmp,dest)
        entry={"file":dest.name,"sha256":key}
        if role=="master" and data["scenes"] and data["assets"].get(role)!=entry:
            raise ValueError("Create a new project to replace a master with an existing timeline")
        data["assets"][role]=entry
        atomic_json(p/"project.json",data)
        return entry

    def asset_path(self,pid,role):
        entry=self.read(pid)["assets"][role]
        name=entry["file"]
        if Path(name).name!=name: raise ValueError("Unsafe asset")
        path=self.project(pid)/"assets"/name
        if digest(path)!=entry["sha256"]: raise IOError("Corrupt asset")
        return path

    def save_scenes(self,pid,scenes):
        p=self.project(pid)
        data=self.read(pid)
        validate_timeline(scenes,master_frames(self.asset_path(pid,"master")))
        for s in scenes:
            if s.get("mode") not in ("unclassified","singing","cinematic"):
                raise ValueError("Invalid scene mode")
            if not isinstance(s.get("prompt"),str): raise ValueError("Missing prompt")
            if type(s.get("seed")) is not int or not 0<=s["seed"]<2**63: raise ValueError("Invalid seed")
        data["scenes"]=scenes
        atomic_json(p/"project.json",data)
        return scenes

    def initialize_timeline(self,pid,seconds=5):
        if self.read(pid)["scenes"]: raise ValueError("Timeline already exists")
        return self.save_scenes(pid,segment(self.asset_path(pid,"master"),seconds))

    def select(self,pid,sid,kind,inputs,version=None):
        data=self.read(pid)
        candidates=self.reusable(pid,sid,kind,inputs)
        if version is not None and not any(r["version"]==version for r in candidates):
            raise ValueError("Cannot select an invalid or outdated result")
        key=identifier(sid)+":"+kind
        if version is None: data["selections"].pop(key,None)
        else: data["selections"][key]=version
        atomic_json(self.project(pid)/"project.json",data)

    def effective(self,pid,sid,kind,inputs):
        candidates=self.reusable(pid,sid,kind,inputs)
        selected=self.read(pid)["selections"].get(sid+":"+kind)
        return next((r for r in candidates if r["version"]==selected),candidates[0] if candidates else None)

    def result_path(self,pid,record):
        return self.project(pid)/"results"/identifier(record["scene"])/identifier(record["kind"])/identifier(record["version"])/Path(record["file"]).name

    def export(self,pid,inputs_by_scene,work,height=1080,cancel=None,log=print):
        check_cancel(cancel)
        data=self.read(pid)
        self.asset_path(pid,"master")
        if not data["scenes"]: raise ValueError("No scenes to export")
        clips={}
        versions={}
        for s in data["scenes"]:
            sid=s["id"]
            r=self.effective(pid,sid,"video",inputs_by_scene[sid])
            if r is not None:
                clips[sid]=self.result_path(pid,r)
                versions[sid]=r["version"]
        if len(versions)!=len(data["scenes"]): raise ValueError("Missing compatible video clips")
        expected={"height":height,"versions":versions,"master":data["assets"]["master"],"timeline":fingerprint(data["scenes"])}
        for manifest in sorted((self.project(pid)/"exports").glob("*/complete.json")):
            if cancel is not None and cancel.is_set():
                from .queue import Cancelled
                raise Cancelled()
            try:
                saved=json.loads(manifest.read_text())
                if any(saved.get(k)!=v for k,v in expected.items()): continue
                if saved["file"]!="music_video.mp4": continue
                path=manifest.parent/saved["file"]
                if digest(path)==saved["sha256"]: 
                    log("Reusing verified final export")
                    return path
            except (OSError,ValueError,TypeError,KeyError): continue
        dest=self.project(pid)/"exports"/uuid.uuid4().hex
        dest.mkdir(parents=True)
        out=dest/"music_video.mp4"
        try:
            adjustments=assemble(self.asset_path(pid,"master"),data["scenes"],clips,out,work,height,cancel=cancel,log=log)
        except BaseException:
            shutil.rmtree(dest)
            raise
        record={"file":out.name,"sha256":digest(out),"height":height,"versions":versions,"adjustments":adjustments,"master":data["assets"]["master"],"timeline":fingerprint(data["scenes"])}
        atomic_json(dest/"complete.json",record)
        return out
