"""Persistent project primitives. No model or web dependencies."""
import hashlib
import json
import os
import re
import shutil
import uuid
from pathlib import Path

def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()

def atomic_json(path, value):
    path = Path(path)
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".partial")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)

def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", value):
        raise ValueError("Invalid identifier")
    return value

def validate_timeline(scenes, total_frames):
    if type(total_frames) is not int or total_frames < 1:
        raise ValueError("Invalid total frames")
    cursor = 0
    seen = set()
    for scene in scenes:
        sid = identifier(scene["id"])
        start, end = scene["start_frame"], scene["end_frame"]
        if sid in seen or type(start) is not int or type(end) is not int or start != cursor or end <= start:
            raise ValueError("Timeline must be contiguous with unique IDs")
        seen.add(sid)
        cursor = end
    if cursor != total_frames:
        raise ValueError("Timeline must cover master song")

class Store:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def project(self, pid):
        p = self.root / identifier(pid)
        if p.resolve().parent != self.root:
            raise ValueError("Unsafe project path")
        return p

    def create(self, name):
        pid = uuid.uuid4().hex
        p = self.project(pid)
        p.mkdir()
        atomic_json(p / "project.json", {"schema": 1, "id": pid, "name": name, "fps": 25, "assets": {}, "scenes": [], "visual_direction": {}, "selections": {}})
        return pid

    def read(self, pid):
        return json.loads((self.project(pid) / "project.json").read_text(encoding="utf-8"))

    def commit_result(self, pid, sid, kind, source, inputs):
        if kind not in ("image", "video"):
            raise ValueError("Invalid result kind")
        p = self.project(pid)
        self.read(pid)
        version = uuid.uuid4().hex
        dest = p / "results" / identifier(sid) / kind / version
        source = Path(source)
        suffix = source.suffix.lower()
        allowed={"image":{".png",".jpg",".jpeg",".webp"},"video":{".mp4",".mkv",".webm"}}
        if suffix not in allowed[kind]:
            raise ValueError("Unsupported media suffix for "+kind)
        dest.mkdir(parents=True)
        output = dest / ("media" + suffix)
        partial = dest / "media.partial"
        expected = digest(source)
        shutil.copyfile(source, partial)
        if digest(partial) != expected or not partial.stat().st_size:
            raise IOError("Copy verification failed")
        os.replace(partial, output)
        record = {"version": version, "scene": sid, "kind": kind, "inputs": inputs, "fingerprint": fingerprint(inputs), "file": output.name, "sha256": expected, "created_ns": __import__("time").time_ns()}
        atomic_json(dest / "complete.json", record)
        return record

    def reusable(self, pid, sid, kind, inputs):
        if kind not in ("image", "video"):
            raise ValueError("Invalid result kind")
        root = self.project(pid) / "results" / identifier(sid) / kind
        key = fingerprint(inputs)
        valid = []
        for manifest in root.glob("*/complete.json"):
            try:
                r = json.loads(manifest.read_text())
                if r["fingerprint"] != key or r["version"] != manifest.parent.name or r["scene"] != sid or r["kind"] != kind:
                    continue
                if Path(r["file"]).name != r["file"]:
                    continue
                if digest(manifest.parent / r["file"]) == r["sha256"]:
                    valid.append(r)
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return sorted(valid, key=lambda r: (r["created_ns"], r["version"]), reverse=True)
