"""Authenticated project API. Single-process development server."""
import os
import secrets
import threading
import tempfile
import uuid
from pathlib import Path
from fastapi import FastAPI, UploadFile, File, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.security import HTTPBasic
from starlette.concurrency import run_in_threadpool
from .project import Project
from .queue import GenerationQueue
from .comfy import Comfy
from .workflows import Workflows
from .store import identifier

def create_app(root,work,comfy_root,password):
    if len(password)<16: raise ValueError("Require a password of at least 16 characters")
    project=Project(root)
    work=Path(work); work.mkdir(parents=True,exist_ok=True)
    queue=GenerationQueue(project)
    comfy=Comfy(comfy_root)
    workflows=Workflows(Path(root)/"_workflows",comfy)
    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
    lock=threading.Lock()
    basic=HTTPBasic(auto_error=False)

    @app.middleware("http")
    async def auth(request,call_next):
        try: credentials=await basic(request)
        except HTTPException: credentials=None
        if not credentials or not secrets.compare_digest(credentials.username.encode(),b"studio") or not secrets.compare_digest(credentials.password.encode(),password.encode()):
            return Response("Authentication required",401,headers={"WWW-Authenticate":'Basic realm="ALINA Studio"'})
        if request.method not in ("GET","HEAD","OPTIONS"):
            origin=request.headers.get("origin")
            if origin and origin.split("://",1)[-1]!=request.headers.get("host"):
                return Response("Cross-origin write denied",403)
            if request.headers.get("sec-fetch-site")=="cross-site": return Response("Cross-site write denied",403)
        response=await call_next(request)
        response.headers["X-Content-Type-Options"]="nosniff"
        response.headers["Cache-Control"]="no-store"
        return response

    @app.exception_handler(ValueError)
    async def invalid(request,exc):
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail":str(exc)},400)

    @app.exception_handler(FileNotFoundError)
    async def missing(request,exc):
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail":"Resource not found"},404)

    @app.get("/")
    def home():
        return HTMLResponse(Path(__file__).with_name("studio.html").read_text())

    @app.get("/api/projects")
    def projects():
        return [{"id":p.parent.name,"name":project.read(p.parent.name)["name"]} for p in project.root.glob("*/project.json")]

    @app.post("/api/projects")
    def create(data:dict):
        with lock:
            name=str(data.get("name","")).strip()
            if not name or len(name)>200: raise ValueError("Invalid project name")
            return project.read(project.create(name))

    @app.get("/api/projects/{pid}")
    def read(pid:str):
        return project.read(pid)

    @app.post("/api/projects/{pid}/assets/{role}")
    async def upload(pid:str,role:str,file:UploadFile=File(...)):
        identifier(role)
        suffix=Path(file.filename or "").suffix.lower()
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            path=Path(tmp)/("upload"+suffix)
            count=0
            with path.open("wb") as out:
                while chunk:=await file.read(1024*1024):
                    count+=len(chunk)
                    if count>1024**3: raise HTTPException(413,"Asset exceeds 1 GiB")
                    out.write(chunk)
            def persist():
                with lock: return project.asset(pid,role,path)
            return await run_in_threadpool(persist)

    @app.get("/api/projects/{pid}/assets/{role}")
    def asset(pid:str,role:str):
        return FileResponse(project.asset_path(pid,identifier(role)))

    @app.post("/api/projects/{pid}/timeline")
    def timeline(pid:str,data:dict):
        with lock:
            if "scenes" in data: return project.save_scenes(pid,data["scenes"])
            seconds=float(data.get("seconds",5))
            if not .5<=seconds<=60: raise ValueError("Scene length must be .5–60 seconds")
            return project.initialize_timeline(pid,seconds)

    @app.get("/api/projects/{pid}/queue/{kind}")
    def status(pid:str,kind:str):
        return queue.read(pid,kind)

    @app.post("/api/cancel")
    def cancel():
        queue.cancel()
        return {"requested":True}

    @app.get("/api/health")
    def health():
        return {"status":"ok","generation_active":queue.lock.locked(),"workflow_automation":"not connected"}

    return app

def main():
    import uvicorn
    app=create_app(os.environ["ALINA_PROJECT_ROOT"],os.environ.get("ALINA_WORK","/content/alina/work"),os.environ.get("ALINA_COMFY","/content/alina/ComfyUI"),os.environ["ALINA_PASSWORD"])
    uvicorn.run(app,host="127.0.0.1",port=7861)

if __name__=="__main__": main()
