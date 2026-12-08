"""Authenticated native ComfyUI gateway, using the existing Studio listener.
Native UI is mounted on the same origin at /comfy/. Only local upstream is allowed.
"""
import base64
import secrets
from urllib.parse import urlsplit
from fastapi import Request, WebSocket
from starlette.responses import Response, StreamingResponse
import asyncio
import httpx

HOP={"connection","keep-alive","proxy-authenticate","proxy-authorization","te","trailer","transfer-encoding","upgrade","host","authorization","content-length","accept-encoding","cookie"}
# Native ComfyUI's API and static assets are relative to its page in current frontends.
# Restrict execution and mutation to idle Studio operations.
def install_native(app,password,operation,lock,upstream="http://127.0.0.1:8188"):
    @app.api_route("/comfy/{path:path}",methods=["GET","HEAD","POST","PUT","PATCH","DELETE","OPTIONS"])
    async def proxy(request:Request,path:str):
        mutating=request.method not in ("GET","HEAD","OPTIONS")
        if mutating and not operation.acquire(blocking=False):
            return Response("Studio generation active",409)
        def release():
            if mutating: operation.release()
        if path.startswith("/") or ".." in path.split("/"):
            release()
            return Response("Invalid path",400)
        headers={k:v for k,v in request.headers.items() if k.lower() not in HOP and k.lower() not in ("origin","referer")}
        # Never forward credentials, external Origin, or redirects to another host.
        client=httpx.AsyncClient(timeout=httpx.Timeout(120,connect=5),trust_env=False,follow_redirects=False)
        try:
            target=upstream+"/"+path
            if request.url.query: target+="?"+request.url.query
            req=client.build_request(request.method,target,headers=headers,content=request.stream())
            upstream_response=await client.send(req,stream=True)
        except httpx.HTTPError:
            await client.aclose()
            release()
            return Response("ComfyUI unavailable",502)
        out={k:v for k,v in upstream_response.headers.items() if k.lower() not in HOP and k.lower() not in ("set-cookie","content-encoding","location")}
        location=upstream_response.headers.get("location")
        if location:
            parsed=urlsplit(location)
            if (parsed.scheme and parsed.scheme not in ("http","https")) or (parsed.netloc and parsed.netloc!="127.0.0.1:8188"):
                await upstream_response.aclose();await client.aclose()
                release()
                return Response("External redirect blocked",502)
            out["location"]="/comfy/"+parsed.path.lstrip("/")+(("?"+parsed.query) if parsed.query else "")
        async def chunks():
            try:
                async for chunk in upstream_response.aiter_bytes(): yield chunk
            finally:
                try:
                    await upstream_response.aclose();await client.aclose()
                finally: release()
        return StreamingResponse(chunks(),status_code=upstream_response.status_code,headers=out)

    @app.websocket("/comfy/ws")
    async def socket(ws:WebSocket):
        try:
            auth=ws.headers.get("authorization","")
            scheme,encoded=auth.split(" ",1)
            raw=base64.b64decode(encoded,validate=True)
            valid=scheme.lower()=="basic" and secrets.compare_digest(raw,("studio:"+password).encode())
        except (ValueError,TypeError): valid=False
        origin=ws.headers.get("origin","")
        if not valid or (origin and urlsplit(origin).netloc!=ws.headers.get("host")):
            await ws.close(code=1008);return
        import websockets
        query=ws.url.query
        target="ws://127.0.0.1:8188/ws"+(("?"+query) if query else "")
        try:
            async with websockets.connect(target,open_timeout=5,max_size=32*1024*1024) as remote:
                await ws.accept()
                async def to_remote():
                    while True:
                        msg=await ws.receive()
                        if msg["type"]=="websocket.disconnect": return
                        if msg.get("bytes") is not None: await remote.send(msg["bytes"])
                        elif msg.get("text") is not None: await remote.send(msg["text"])
                async def to_browser():
                    async for msg in remote:
                        if isinstance(msg,bytes): await ws.send_bytes(msg)
                        else: await ws.send_text(msg)
                tasks=[asyncio.create_task(to_remote()),asyncio.create_task(to_browser())]
                try:
                    await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in tasks: task.cancel()
                    await asyncio.gather(*tasks,return_exceptions=True)
        except Exception:
            pass
        try: await ws.close()
        except RuntimeError: pass
