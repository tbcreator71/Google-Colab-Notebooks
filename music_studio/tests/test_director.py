"""CPU-only end-to-end director API tests."""
import copy
import threading
import time
import json
from unittest.mock import patch, Mock
import requests
import io
import tempfile
import unittest
import wave
from pathlib import Path
from fastapi.testclient import TestClient
from music_studio.server import create_app
from music_studio.director import effective_prompt

class DirectorTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        self.root=root
        self.client=TestClient(create_app(root/"projects",root/"work",root/"comfy","director-test-password",gemini_key="mock-key"))
        self.addCleanup(self.client.close)
        self.auth=("studio","director-test-password")
        p=self.post("/api/projects",{"name":"Director test"})
        self.base="/api/projects/"+p["id"]
        b=io.BytesIO()
        with wave.open(b,"wb") as w:
            w.setnchannels(1);w.setsampwidth(2);w.setframerate(8000)
            w.writeframes(bytes(32000))
        for role in ("master","vocals"):
            r=self.client.post(self.base+"/assets/"+role,auth=self.auth,files={"file":("song.wav",b.getvalue(),"audio/wav")})
            self.assertEqual(r.status_code,200,r.text)
        self.original=self.post(self.base+"/timeline",{"seconds":1})

    def post(self,path,data,status=200):
        r=self.client.post(path,auth=self.auth,json=data)
        self.assertEqual(r.status_code,status,r.text[:600])
        return r.json()

    def get(self,path):
        r=self.client.get(path,auth=self.auth)
        self.assertEqual(r.status_code,200,r.text[:600])
        return r.json()

    def plan(self):
        p=self.get(self.base+"/director/packet")
        result={k:p[k] for k in ("schema_version","project_id","master_sha256","base_revision","fps","total_frames")}
        result["scenes"]=[dict(id=s["id"],start_frame=s["start_frame"],end_frame=s["end_frame"],
            mode="singing" if i else "cinematic",section="verse",image_prompt="Stage portrait",
            video_prompt="Slow camera movement",framing="medium",camera_motion="slow",
            emotion="longing",performers=["ALINA"],seed=i+42,references={})
            for i,s in enumerate(p["existing_timeline"])]
        return result

    def test_roundtrip_restore_and_stale(self):
        lyrics="رَغْمَ الفِرَاقِ"
        self.post(self.base+"/creative-brief",{"concept":"Arena rock","lyrics":lyrics})
        self.assertEqual(self.get(self.base+"/creative-brief")["lyrics"],lyrics)
        plan=self.plan()
        self.assertEqual(self.get(self.base+"/director/packet")["total_frames"],50)
        preview=self.post(self.base+"/director/import-preview",plan)
        self.assertEqual(preview["scene_count"],2)
        self.assertEqual(self.get(self.base)["scenes"],self.original)
        result=self.post(self.base+"/director/import-apply",plan)
        scene=result["scenes"][0]
        self.assertEqual(effective_prompt(scene,"image"),"Stage portrait")
        self.assertEqual(effective_prompt(scene,"video"),"Slow camera movement")
        self.post(self.base+"/director/import-apply",plan,409)
        revisions=self.get(self.base+"/director/revisions")
        self.post(self.base+"/director/restore",{"version":revisions["revisions"][0]["id"],"base_revision":revisions["base_revision"]})
        self.assertEqual(self.get(self.base)["scenes"],self.original)

    def test_invalid_is_atomic(self):
        plan=self.plan()
        for change in (
            lambda p:p.update(master_sha256="wrong"),
            lambda p:p.update(project_id="other"),
            lambda p:p["scenes"][1].update(start_frame=24),
            lambda p:p["scenes"][0].update(references={"reference_1":"missing"}),
            lambda p:p["scenes"][0].update(video_prompt=""),
            lambda p:p["scenes"][0].update(graph={}),
            lambda p:p["scenes"][0].update(seed=True),
        ):
            bad=copy.deepcopy(plan);change(bad)
            self.post(self.base+"/director/import-apply",bad,400)
        self.assertEqual(self.get(self.base)["scenes"],self.original)
        self.assertEqual(self.get(self.base+"/director/revisions")["revisions"],[])

    def test_locked_and_legacy(self):
        scenes=copy.deepcopy(self.original)
        scenes[0].update(locked=True,prompt="Keep me",mode="cinematic")
        self.post(self.base+"/timeline",{"scenes":scenes})
        result=self.post(self.base+"/director/import-apply",self.plan())["scenes"]
        self.assertEqual(result[0],scenes[0])
        self.assertEqual(effective_prompt(result[0],"image"),"Keep me")
        self.assertEqual(effective_prompt(result[0],"video"),"Keep me")
        self.assertEqual(result[1]["video_prompt"],"Slow camera movement")

    def test_gemini_generation_and_cache(self):
        self.post(self.base+"/creative-brief",self.get("/api/director/presets/concert"))
        plan=self.plan()
        response=Mock(status_code=200)
        response.json.return_value={"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":json.dumps(plan)}]}}]}
        with patch("music_studio.gemini_director.requests.post",return_value=response) as call:
            draft=self.post(self.base+"/director/generate",{"consent":True})
            self.assertEqual(draft["plan"],plan)
            self.assertEqual(self.get(self.base)["scenes"],self.original)
            self.assertEqual(self.post(self.base+"/director/generate",{"consent":True})["plan"],plan)
            self.assertEqual(call.call_count,1)
            self.assertEqual(call.call_args.kwargs["headers"]["x-goog-api-key"],"mock-key")
            self.assertNotIn("mock-key",json.dumps(draft))
            self.assertEqual(len(call.call_args.kwargs["json"]["contents"][0]["parts"]),1)
        self.post(self.base+"/director/import-apply",draft["plan"])

    def test_gemini_invalid_requests(self):
        with patch("music_studio.gemini_director.requests.post") as call:
            for settings in ({},{"consent":True,"variation":-1},{"consent":True,"model":"bad/url"},{"consent":True,"selected":["unknown"]},{"consent":True,"send_audio":"yes"},{"unexpected":1}):
                self.post(self.base+"/director/generate",settings,400)
            call.assert_not_called()
        self.assertEqual(self.get(self.base)["scenes"],self.original)

    def test_gemini_provider_errors(self):
        for response in (Mock(status_code=429),Mock(status_code=403),Mock(status_code=200)):
            response.json.return_value={"candidates":[]}
            with patch("music_studio.gemini_director.requests.post",return_value=response):
                self.post(self.base+"/director/generate",{"consent":True},400)
        with patch("music_studio.gemini_director.requests.post",side_effect=requests.Timeout("private detail")):
            result=self.post(self.base+"/director/generate",{"consent":True},400)
            self.assertNotIn("private detail",str(result))
        self.assertEqual(self.get(self.base)["scenes"],self.original)

    def test_gemini_media_consent(self):
        from PIL import Image
        import base64
        artist=self.post("/api/artists",{"name":"ALINA"})
        image=io.BytesIO()
        Image.new("RGB",(1600,800),"purple").save(image,format="PNG")
        response=self.client.post("/api/artists/"+artist["id"]+"/references/reference_1",auth=self.auth,files={"file":("ref.png",image.getvalue(),"image/png")})
        self.assertEqual(response.status_code,200,response.text)
        self.post(self.base+"/artist",{"artist":artist["id"]})
        plan=self.plan()
        response=Mock(status_code=200)
        response.json.return_value={"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":json.dumps(plan)}]}}]}
        with patch("music_studio.gemini_director.requests.post",return_value=response) as call:
            self.post(self.base+"/director/generate",{"send_audio":True,"send_references":True},400)
            call.assert_not_called()
            self.post(self.base+"/director/generate",{"consent":True})
            self.assertEqual(len(call.call_args.kwargs["json"]["contents"][0]["parts"]),1)
            draft=self.post(self.base+"/director/generate",{"consent":True,"send_audio":True,"send_references":True})
            parts=call.call_args.kwargs["json"]["contents"][0]["parts"]
            media=[p["inlineData"] for p in parts if "inlineData" in p]
            self.assertEqual([p["mimeType"] for p in media],["audio/mp3","image/jpeg"])
            with Image.open(io.BytesIO(base64.b64decode(media[1]["data"]))) as decoded:
                self.assertEqual(decoded.size,(1024,512))
            self.assertEqual(draft["reference_roles_sent"],["reference_1"])
            self.assertTrue(draft["audio_sent"])
            self.assertEqual(call.call_count,2)

    def test_gemini_selected_merge(self):
        initial=self.post(self.base+"/director/import-apply",self.plan())["scenes"]
        plan=self.plan()
        target=initial[1]["id"]
        plan["scenes"]=[plan["scenes"][1]]
        plan["scenes"][0]["image_prompt"]="New close-up"
        response=Mock(status_code=200)
        response.json.return_value={"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":json.dumps(plan)}]}}]}
        with patch("music_studio.gemini_director.requests.post",return_value=response):
            draft=self.post(self.base+"/director/generate",{"consent":True,"selected":[target]})
            self.assertEqual(draft["preview"]["changed"],[target])
            self.assertEqual(draft["preview"]["scenes"][0],initial[0])
            self.assertEqual(self.get(self.base)["scenes"],initial)
            self.post(self.base+"/director/import-apply",draft["plan"])
        self.assertEqual(self.get(self.base)["scenes"][1]["image_prompt"],"New close-up")

    def test_gemini_rejects_unexpected_targets(self):
        initial=self.post(self.base+"/director/import-apply",self.plan())["scenes"]
        plan=self.plan()
        response=Mock(status_code=200)
        response.json.return_value={"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":json.dumps(plan)}]}}]}
        with patch("music_studio.gemini_director.requests.post",return_value=response):
            self.post(self.base+"/director/generate",{"consent":True,"selected":[initial[1]["id"]]},400)
        self.assertEqual(self.get(self.base)["scenes"],initial)

    def test_gemini_batch_resume_after_quota(self):
        plan=self.plan()
        def response_for(row,tokens):
            part={**plan,"scenes":[row]}
            response=Mock(status_code=200)
            response.json.return_value={"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":json.dumps(part)}]}}],"usageMetadata":{"totalTokenCount":tokens}}
            return response
        first=response_for(plan["scenes"][0],100)
        second=response_for(plan["scenes"][1],200)
        with patch("music_studio.gemini_director.BATCH_SIZE",1):
            with patch("music_studio.gemini_director.requests.post",side_effect=[first,Mock(status_code=429)]) as call:
                self.post(self.base+"/director/generate",{"consent":True},400)
                self.assertEqual(call.call_count,2)
            self.assertEqual(self.get(self.base)["scenes"],self.original)
            with patch("music_studio.gemini_director.requests.post",return_value=second) as call:
                draft=self.post(self.base+"/director/generate",{"consent":True})
                self.assertEqual(call.call_count,1)
                self.assertIn(plan["scenes"][1]["id"],call.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"])
                self.assertEqual(draft["plan"],plan)
                self.assertEqual(draft["usage"]["totalTokenCount"],300)
                self.post(self.base+"/director/generate",{"consent":True})
                self.assertEqual(call.call_count,1)

    def test_gemini_rejects_bad_batch_boundary(self):
        plan=self.plan()
        plan["scenes"][0]["end_frame"]-=1
        response=Mock(status_code=200)
        response.json.return_value={"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":json.dumps(plan)}]}}]}
        with patch("music_studio.gemini_director.requests.post",return_value=response):
            self.post(self.base+"/director/generate",{"consent":True},400)
        self.assertEqual(self.get(self.base)["scenes"],self.original)

    def wait_director(self):
        deadline=time.monotonic()+15
        while time.monotonic()<deadline:
            state=self.get("/api/operation")
            if state["status"]!="running" and not self.get("/api/health")["operation_active"]:
                return state
            time.sleep(.025)
        self.fail("Director worker did not finish")

    def test_async_draft_recovery(self):
        plan=self.plan()
        response=Mock(status_code=200)
        response.json.return_value={"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":json.dumps(plan)}]}}]}
        entered=threading.Event()
        release=threading.Event()
        def remote(*args,**kwargs):
            entered.set()
            if not release.wait(10): raise RuntimeError("Test release timed out")
            return response
        with patch("music_studio.gemini_director.requests.post",side_effect=remote):
            try:
                state=self.post(self.base+"/director/start",{"consent":True})
                self.assertEqual(state["kind"],"director")
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.get("/api/operation")["status"],"running")
                self.post(self.base+"/director/start",{"consent":True},409)
                self.post(self.base+"/creative-brief",{"concept":"Conflict"},409)
            finally:
                release.set()
            finished=self.wait_director()
        self.assertEqual(finished["status"],"complete",finished)
        drafts=self.get(self.base+"/director/drafts")
        self.assertEqual(len(drafts),1)
        self.assertEqual(drafts[0]["cache_key"],finished["draft"])
        recovered=self.get(self.base+"/director/drafts/"+finished["draft"])
        self.assertEqual(recovered["plan"],plan)
        self.assertEqual(self.get(self.base)["scenes"],self.original)
        self.post(self.base+"/director/import-apply",recovered["plan"])
        self.assertEqual(self.get(self.base+"/director/drafts"),[])

    def test_async_cancel_retains_checkpoint(self):
        plan=self.plan()
        entered=threading.Event()
        release=threading.Event()
        def response_for(row):
            response=Mock(status_code=200)
            response.json.return_value={"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":json.dumps({**plan,"scenes":[row]})}]}}]}
            return response
        def remote(*args,**kwargs):
            entered.set()
            if not release.wait(10): raise RuntimeError("Test release timed out")
            return response_for(plan["scenes"][0])
        with patch("music_studio.gemini_director.BATCH_SIZE",1):
            with patch("music_studio.gemini_director.requests.post",side_effect=remote) as call:
                try:
                    self.post(self.base+"/director/start",{"consent":True})
                    self.assertTrue(entered.wait(5))
                    self.post("/api/cancel",{})
                finally:
                    release.set()
                finished=self.wait_director()
                self.assertEqual(finished["status"],"cancelled",finished)
                self.assertEqual(call.call_count,1)
            self.assertEqual(self.get(self.base+"/director/drafts"),[])
            with patch("music_studio.gemini_director.requests.post",return_value=response_for(plan["scenes"][1])) as call:
                self.post(self.base+"/director/start",{"consent":True})
                finished=self.wait_director()
                self.assertEqual(finished["status"],"complete",finished)
                self.assertEqual(call.call_count,1)
            self.assertEqual(self.get(self.base+"/director/drafts/"+finished["draft"])["plan"],plan)
        self.assertEqual(self.get(self.base)["scenes"],self.original)

    def test_auth(self):
        self.assertEqual(self.client.get(self.base+"/director/packet").status_code,401)
        self.assertEqual(self.client.post(self.base+"/director/import-apply",json={}).status_code,401)

    def wait_run(self,path):
        deadline=time.monotonic()+8
        while time.monotonic()<deadline:
            row=self.get(path)
            if row["status"] in ("complete","failed","blocked","cancelled","interrupted") and not self.get("/api/health")["operation_active"]:
                return row
            time.sleep(.025)
        self.fail("Unified run did not finish")

    def test_unified_preparation_reuses_complete_storyboard(self):
        plan=self.plan()
        self.post(self.base+"/director/import-apply",plan)
        before=self.get(self.base)
        with patch("music_studio.server.generate_gemini") as generate, patch("music_studio.server.propose_production") as propose, patch("music_studio.preparation.separate") as separate:
            start=self.post(self.base+"/runs",{"target":"storyboard"})
            path=self.base+"/runs/"+start["run"]
            row=self.wait_run(path)
            self.assertEqual(row["status"],"complete",str(row))
            self.assertEqual(row["stages"]["storyboard"]["output"]["source"],"existing")
            self.assertTrue(row["stages"]["vocals"]["output"]["required"])
            self.post(path+"/resume",{})
            self.assertEqual(self.wait_run(path)["status"],"complete")
            generate.assert_not_called()
            propose.assert_not_called()
            separate.assert_not_called()
        self.assertEqual(self.get(self.base)["scenes"],before["scenes"])

    def test_unified_preparation_blocks_without_consent(self):
        with patch("music_studio.server.propose_production") as propose, patch("music_studio.server.generate_gemini") as generate:
            start=self.post(self.base+"/runs",{"target":"storyboard"})
            row=self.wait_run(self.base+"/runs/"+start["run"])
            self.assertEqual(row["status"],"blocked",str(row))
            self.assertEqual(row["stage"],"production")
            propose.assert_not_called()
            generate.assert_not_called()
        self.assertEqual(self.get(self.base)["scenes"],self.original)

    def test_unified_export_requires_exact_review(self):
        from music_studio.pipeline import Pipeline
        from music_studio.store import digest
        from unittest.mock import patch
        self.post(self.base+"/director/import-apply",self.plan())
        def jobs(pipe,pid,kind,config,tmp,selected=None):
            return [{"scene":s["id"],"inputs":{"seed":s["seed"],"kind":kind}}
                    for s in pipe.project.read(pid)["scenes"] if selected is None or s["id"] in selected]
        generated=[]
        def generate(pipe,pid,kind,config,selected=None,force=False):
            generated.append(kind)
            source=self.root/("mock.png" if kind=="image" else "mock.mp4")
            source.write_bytes(kind.encode())
            return pipe.queue.run(pid,kind,jobs(pipe,pid,kind,config,None,selected),
                                  lambda job,cancel:source,force,reset_cancel=False)
        def export(pipe,pid,config,height):
            from music_studio.store import atomic_json,fingerprint
            project=pipe.project
            data=project.read(pid)
            folder=project.project(pid)/"exports"/"mock-export"
            folder.mkdir(parents=True,exist_ok=True)
            out=folder/"music_video.mp4";out.write_bytes(b"mock final")
            versions={j["scene"]:project.effective(pid,j["scene"],"video",j["inputs"])["version"]
                      for j in jobs(pipe,pid,"video",config,None)}
            atomic_json(folder/"complete.json",{"file":out.name,"sha256":digest(out),"height":height,
                "versions":versions,"master":data["assets"]["master"],"timeline":fingerprint(data["scenes"])})
            return out
        with patch.object(Pipeline,"jobs",jobs),patch.object(Pipeline,"generate",generate),patch.object(Pipeline,"export",export) as assemble:
            started=self.post(self.base+"/runs",{"target":"export"})
            path=self.base+"/runs/"+started["run"]
            row=self.wait_run(path)
            self.assertEqual((row["status"],row["stage"]),("blocked","review"),str(row))
            self.assertEqual(generated,["image","video"])
            review=self.get(path+"/review")
            self.assertEqual(len(review["media"]["videos"]["scenes"]),2)
            self.post(path+"/resume",{"approved_media":"wrong"},409)
            self.post(path+"/resume",{})
            self.assertEqual(self.wait_run(path)["stage"],"review")
            self.post(path+"/resume",{"approved_media":review["approval"]})
            row=self.wait_run(path)
            self.assertEqual(row["status"],"complete",str(row))
            self.assertEqual(row["stages"]["export"]["output"]["id"],"mock-export")
            self.assertEqual(generated,["image","video"])

    def test_unified_consent_expansion_preserves_scope(self):
        from music_studio.orchestrator import Blocked
        with patch("music_studio.server.propose_production",side_effect=Blocked("Test provider blocked")) as propose:
            started=self.post(self.base+"/runs",{"target":"storyboard"})
            path=self.base+"/runs/"+started["run"]
            self.assertEqual(self.wait_run(path)["stage"],"production")
            propose.assert_not_called()
            self.post(path+"/resume",{"authorize_gemini":False},400)
            self.post(path+"/resume",{"authorize_gemini":True})
            row=self.wait_run(path)
            self.assertTrue(row["options"]["consent"])
            self.assertFalse(row["options"]["send_audio"])
            self.assertFalse(row["options"]["send_references"])
            self.assertEqual(len(row["authorization_history"]),1)
            propose.assert_called_once()

    def test_unified_vocal_preparation_skip_and_alignment(self):
        from music_studio.preparation import prepare_vocals
        from music_studio.project import Project
        from music_studio.orchestrator import Blocked
        project=Project(self.root/"projects")
        pid=self.base.rsplit("/",1)[1]
        plan=self.plan()
        for row in plan["scenes"]: row["mode"]="cinematic"
        self.post(self.base+"/director/import-apply",plan)
        cancel=threading.Event()
        with patch("music_studio.preparation.separate") as separate:
            self.assertEqual(prepare_vocals(project,pid,self.root/"work",cancel),{"required":False})
            scenes=project.read(pid)["scenes"]
            scenes[0]["mode"]="singing"
            project.save_scenes(pid,scenes)
            bad=self.root/"bad.wav"
            with wave.open(str(bad),"wb") as w:
                w.setnchannels(1);w.setsampwidth(2);w.setframerate(8000)
                w.writeframes(bytes(8000))
            old=project.asset(pid,"vocals",bad)
            with self.assertRaisesRegex(Blocked,"differs from master"):
                prepare_vocals(project,pid,self.root/"work",cancel)
            self.assertEqual(project.read(pid)["assets"]["vocals"],old)
            separate.assert_not_called()

if __name__=="__main__": unittest.main()
