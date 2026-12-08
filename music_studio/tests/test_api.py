"""Authenticated HTTP integration tests, independent of GPU and ComfyUI."""
import io
import tempfile
import unittest
import wave
from pathlib import Path
from fastapi.testclient import TestClient
from PIL import Image
from music_studio.server import create_app

class ApiTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        self.app=create_app(root/"projects",root/"work",root/"comfy","test-password-123456")
        self.client=TestClient(self.app)
        self.addCleanup(self.client.close)
        self.auth=("studio","test-password-123456")

    def get(self,path):
        r=self.client.get(path,auth=self.auth)
        self.assertEqual(r.status_code,200,r.text[:500])
        return r.json()

    def post(self,path,**kwargs):
        r=self.client.post(path,auth=self.auth,**kwargs)
        self.assertEqual(r.status_code,200,r.text[:500])
        return r.json()

    def test_authentication(self):
        self.assertEqual(self.client.get("/api/projects").status_code,401)
        self.assertEqual(self.client.get("/api/projects",auth=("studio","wrong")).status_code,401)
        self.assertEqual(self.client.post("/api/projects",auth=self.auth,headers={"Origin":"https://other.invalid"},json={"name":"bad"}).status_code,403)
        self.assertEqual(self.get("/api/health")["status"],"ok")
        self.assertIn("disk_free",self.get("/api/telemetry"))

    def test_diagnostic_report(self):
        missing="/api/projects/nonexistent"
        response=self.client.get(missing,auth=self.auth)
        self.assertEqual(response.status_code,404)
        self.assertEqual(response.json()["endpoint"],missing)
        report=self.get("/api/diagnostics")
        self.assertEqual(report["version"],self.get("/api/build")["version"])
        self.assertTrue(any(r["path"]==missing and r["status"]==404 for r in report["requests"]))
        self.assertNotIn("test-password-123456",str(report))
        self.assertEqual(self.client.get("/api/diagnostics").status_code,401)

    def test_configured_short_password(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with TestClient(create_app(root/"projects",root/"work",root/"comfy","test123")) as client:
                self.assertEqual(client.get("/api/projects",auth=("studio","test123")).status_code,200)
                self.assertEqual(client.get("/api/projects",auth=("studio","wrong")).status_code,401)
                self.assertEqual(client.get("/api/projects").status_code,401)
            for value in ("","   ",None):
                with self.assertRaises(ValueError):
                    create_app(root/"projects",root/"work",root/"comfy",value)

    def test_project_audio_artist_and_timeline(self):
        p=self.post("/api/projects",json={"name":"Test song"})
        base="/api/projects/"+p["id"]
        b=io.BytesIO()
        with wave.open(b,"wb") as w:
            w.setnchannels(1);w.setsampwidth(2);w.setframerate(8000)
            w.writeframes(bytes(32000))
        for role in ("master","vocals"):
            self.post(base+"/assets/"+role,files={"file":("test.wav",b.getvalue(),"audio/wav")})
        scenes=self.post(base+"/timeline",json={"seconds":1})
        self.assertEqual(len(scenes),2)
        self.assertEqual(scenes[-1]["end_frame"],50)
        self.assertEqual(len(self.get(base+"/waveform/master")["peaks"]),1200)
        self.post(base+"/suggest-modes",json={"apply":True})
        self.assertTrue(all(s["mode"]=="cinematic" for s in self.get(base)["scenes"]))
        a=self.post("/api/artists",json={"name":"ALINA"})
        image=io.BytesIO()
        Image.new("RGB",(16,16),"red").save(image,format="PNG")
        self.post("/api/artists/"+a["id"]+"/references/reference_1",files={"file":("ref.png",image.getvalue(),"image/png")})
        self.post(base+"/artist",json={"artist":a["id"]})
        self.assertEqual(self.get(base)["artist"]["id"],a["id"])
        self.assertEqual(len(self.get(base+"/history")),4)
        self.assertEqual(self.get(base+"/exports"),[])
        self.assertEqual(self.get(base+"/queue/video")["items"],[])
        self.assertEqual(self.client.get(base+"/assets/master",auth=self.auth).content,b.getvalue())

if __name__=="__main__": unittest.main()
