import base64
import threading
import unittest
from unittest.mock import patch
import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from music_studio.native_proxy import install_native

class NativeGatewayTests(unittest.TestCase):
    def setUp(self):
        self.app=FastAPI()
        self.operation=threading.Lock()
        install_native(self.app,"test-password-123456",self.operation,threading.Lock())
        self.client=TestClient(self.app)
        self.addCleanup(self.client.close)

    def test_busy_mutation(self):
        self.operation.acquire()
        try:
            self.assertEqual(self.client.post("/comfy/prompt",json={}).status_code,409)
        finally: self.operation.release()

    def test_forwarding(self):
        seen=[]
        def upstream(request):
            seen.append(request)
            return httpx.Response(200,content=b"native editor",headers={"content-type":"text/plain"})
        real_client=httpx.AsyncClient
        def factory(**kwargs):
            return real_client(transport=httpx.MockTransport(upstream),**kwargs)
        with patch("music_studio.native_proxy.httpx.AsyncClient",side_effect=factory):
            r=self.client.get("/comfy/assets/main.js?v=1",headers={"Authorization":"Basic secret","Cookie":"session=secret"})
            self.assertEqual(r.content,b"native editor")
            self.assertEqual(str(seen[0].url),"http://127.0.0.1:8188/assets/main.js?v=1")
            self.assertNotIn("authorization",seen[0].headers)
            self.assertNotIn("cookie",seen[0].headers)
            r=self.client.post("/comfy/prompt",json={"prompt":{}})
            self.assertEqual(r.status_code,200)
            self.assertFalse(self.operation.locked())

    def test_websocket_rejects_missing_credentials(self):
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/comfy/ws"): pass

    def test_websocket_rejects_cross_origin(self):
        auth="Basic "+base64.b64encode(b"studio:test-password-123456").decode()
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/comfy/ws",headers={"Authorization":auth,"Origin":"https://other.invalid"}): pass

if __name__=="__main__": unittest.main()
