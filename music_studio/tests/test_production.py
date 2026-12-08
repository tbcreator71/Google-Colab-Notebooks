import tempfile
import unittest
from pathlib import Path
from PIL import Image
from music_studio.project import Project
from music_studio.artists import Artists
from music_studio.production import Productions,template
from music_studio.store import atomic_json
from music_studio.director import revision

class ProductionTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.project=Project(self.root)
        self.artists=Artists(self.root)
        self.production=Productions(self.project)
        self.a=self.artists.create("Artist One")["id"]
        self.b=self.artists.create("Artist Two")["id"]
        for aid,color in ((self.a,"red"),(self.b,"blue")):
            path=self.root/(aid+".png")
            Image.new("RGB",(32,32),color).save(path)
            self.artists.upload(aid,"portrait",path)
        self.pid=self.project.create("Song")
        self.artists.attach(self.project,self.pid,self.a)

    def test_multi_artist_and_snapshot(self):
        b=self.production.draft(self.pid,"duet")
        b["cast"][1].update(name="Artist Two",artist_id=self.b,reference_roles=["portrait"])
        old=revision(self.project.read(self.pid))
        saved=self.production.save(self.pid,b,None)
        self.assertEqual(set(saved["artist_snapshots"]),{self.a,self.b})
        self.assertNotEqual(old,revision(self.project.read(self.pid)))
        path=self.root/"changed.png"
        Image.new("RGB",(32,32),"green").save(path)
        self.artists.upload(self.b,"portrait",path)
        b["continuity"]="New continuity"
        new=self.production.save(self.pid,b,saved["revision"])
        self.assertEqual(saved["artist_snapshots"],new["artist_snapshots"])
        self.assertEqual(self.production.load(self.pid,saved["revision"]),saved)
        with self.assertRaises(ValueError): self.production.save(self.pid,b,None)

    def test_templates_independent(self):
        p2=self.project.create("Second song")
        self.artists.attach(self.project,p2,self.b)
        a=self.production.draft(self.pid,"ensemble")
        b=self.production.draft(p2,"ensemble")
        self.assertEqual(a["cast"][0]["artist_id"],self.a)
        self.assertEqual(b["cast"][0]["artist_id"],self.b)
        self.assertNotIn(self.a,str(b))
        self.assertEqual(len(template("solo")["cast"]),1)
        self.assertEqual(template("custom")["cast"],[])
        self.assertTrue(all("artist_id" not in m for m in template("narrative")["cast"]))

    def test_group_and_coverage_validation(self):
        b=self.production.draft(self.pid,"ensemble")
        b["groups"]=[{"id":"dancers","name":"Dancers","count_min":6,"count_max":6}]
        b["coverage"].append({"section":"*","subjects":["dancers"],"shot_type":"wide","minimum":2})
        row=self.production.save(self.pid,b,None)
        b["groups"][0]["members"]=["guitarist"]
        with self.assertRaises(ValueError): self.production.save(self.pid,b,row["revision"])
        b["groups"][0]["members"]=[]
        b["coverage"][0]["subjects"]=["missing"]
        with self.assertRaises(ValueError): self.production.save(self.pid,b,row["revision"])
        self.assertEqual(self.production.current(self.pid),row)

    def test_ensemble_compilation_and_cutaway(self):
        from music_studio.prompt_compiler import resolve_production
        from music_studio.shot_contract import coverage,validate_global_plan
        b=self.production.draft(self.pid,"ensemble")
        b["groups"]=[{"id":"dancers","name":"Dancers","count_min":6,"count_max":6,"role":"ensemble"}]
        b["coverage"].append({"section":"*","subjects":["vocalist_a","dancers"],"shot_type":"wide","minimum":1})
        saved=self.production.save(self.pid,b,None)
        def slot(subject,count=1):
            return dict(subject=subject,count=count,presence="required",position="center" if subject=="vocalist_a" else "stage sides",plane="midground",action="performing",visibility="full_body")
        shot=dict(framing="wide",environment="performance_space",focus=["vocalist_a"],visible_cast=[slot(m["id"]) for m in b["cast"]]+[slot("dancers",6)],camera="eye level",depth_of_field="deep focus",motion="slow track",lip_sync_target="vocalist_a")
        scene=dict(id="s1",start_frame=0,end_frame=125,mode="singing",shot=shot,production_revision=saved["revision"],image_prompt="Solo portrait")
        compiled=resolve_production(self.project,self.pid,scene)
        self.assertEqual(compiled["required_count"],11)
        self.assertIn("6 Dancers",compiled["prompt"])
        self.assertIn("Guitarist",compiled["prompt"])
        self.assertNotIn("Solo portrait",compiled["prompt"])
        self.assertEqual([e["subject"] for e in compiled["entries"]],["vocalist_a"])
        self.assertEqual(coverage(saved["bible"],[scene])[-1]["deficit"],0)
        cut={**scene,"mode":"cinematic","shot":{**shot,"focus":["drummer"],"visible_cast":[slot("drummer")],"lip_sync_target":None}}
        result=resolve_production(self.project,self.pid,cut)
        self.assertEqual(result["entries"],[])
        self.assertNotIn("Artist One",result["prompt"])
        self.assertIn("Drummer",result["prompt"])
        plan={"visual_arc":"performance","shots":[{"id":"s1","mode":"singing","section":"chorus","shot":shot}]}
        self.assertEqual(validate_global_plan(plan,saved["bible"],[scene],{"s1"})["s1"]["end_frame"],125)
        plan["shots"][0]["shot"]={**shot,"framing":"extreme_closeup"}
        with self.assertRaises(ValueError): validate_global_plan(plan,saved["bible"],[scene],{"s1"})

    def test_duet_references_are_distinct(self):
        from music_studio.prompt_compiler import resolve_production
        b=self.production.draft(self.pid,"duet")
        b["cast"][1].update(name="Artist Two",artist_id=self.b)
        saved=self.production.save(self.pid,b,None)
        shot=dict(framing="medium",environment=None,focus=["vocalist_a","vocalist_b"],camera="two shot",depth_of_field="deep",motion="steady",lip_sync_target=None,
          visible_cast=[dict(subject=sid,presence="required",count=1,position=pos,plane="foreground",action="standing",visibility="upper_body") for sid,pos in (("vocalist_a","left"),("vocalist_b","right"))])
        result=resolve_production(self.project,self.pid,dict(mode="cinematic",shot=shot,production_revision=saved["revision"]))
        self.assertEqual(len(result["entries"]),2)
        self.assertEqual(len({e["sha256"] for e in result["entries"]}),2)
        self.assertIn("image 2 depicts Artist Two",result["prompt"])

    def test_proposal_is_not_applied_and_cache_reused(self):
        import json
        from unittest.mock import patch,Mock
        from music_studio.production_proposal import propose
        b=self.production.draft(self.pid,"ensemble")
        response=Mock(status_code=200)
        response.json.return_value={"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":json.dumps(b)}]}}]}
        with patch("music_studio.production_proposal.request_with_retry",return_value=response) as request:
            with self.assertRaises(ValueError): propose(self.project,self.pid,"key","gemini-test",{},False)
            first=propose(self.project,self.pid,"key","gemini-test",{"concept":"Concert","lyrics":"PRIVATE_LYRICS"},True,log=lambda _:None)
            second=propose(self.project,self.pid,"key","gemini-test",{"concept":"Concert","lyrics":"PRIVATE_LYRICS"},True,log=lambda _:None)
            self.assertEqual(first,second)
            self.assertEqual(request.call_count,1)
            self.assertNotIn("PRIVATE_LYRICS",json.dumps(request.call_args.kwargs["json"]))
            self.assertIsNone(self.production.current(self.pid)["revision"])

    def test_global_direction_has_independent_response_schema(self):
        from music_studio.gemini_director import global_direction_payload
        b=self.production.draft(self.pid,"ensemble")
        packet={"existing_timeline":[{"id":"s1","start_frame":0,"end_frame":125,"mode":"cinematic"},{"id":"s2","start_frame":125,"end_frame":250,"mode":"cinematic"}],
                "production_bible":b,"creative_brief":{"concept":"Ensemble performance"},
                "instructions":"LEGACY_CONFLICTING_ENVELOPE"}
        payload=global_direction_payload(packet,{"s2"},0,[])
        prompt=payload["contents"][0]["parts"][0]["text"]
        self.assertNotIn("LEGACY_CONFLICTING_ENVELOPE",prompt)
        schema=payload["generationConfig"]["responseSchema"]
        self.assertEqual(set(schema["required"]),{"visual_arc","shots"})
        self.assertEqual(schema["properties"]["shots"]["items"]["properties"]["id"]["enum"],["s2"])
        self.assertEqual(set(schema["properties"]["shots"]["items"]["required"]),{"id","mode","section","shot"})
        self.assertEqual(payload["generationConfig"]["responseMimeType"],"application/json")

    def test_proposal_state_initialized_before_catalog(self):
        html=(Path(__file__).resolve().parents[1]/"studio.html").read_text()
        self.assertLess(html.index("let proposalRunning="),html.index("loadGeminiProvider();"))

    def test_structured_finalizer_uses_validated_shots_not_llm_envelope(self):
        from music_studio.gemini_director import assemble_structured_storyboard
        from music_studio.director import HEADER_FIELDS,SCENE_FIELDS
        b=self.production.draft(self.pid,"ensemble")
        original={"id":"s1","start_frame":0,"end_frame":125,"seed":123}
        shot={"framing":"medium","environment":"performance_space","focus":["drummer"],"visible_cast":[{"subject":"drummer","presence":"required","count":1,"position":"center","plane":"foreground","action":"playing drums","visibility":"upper_body"}],"camera":"stationary","depth_of_field":"deep","motion":"drumming","lip_sync_target":None}
        packet={"schema_version":2,"project_id":self.pid,"master_sha256":"test","base_revision":"test","fps":25,"total_frames":125,"production_bible":b,"existing_timeline":[original]}
        plan=assemble_structured_storyboard(packet,{"s1":{"id":"s1","mode":"cinematic","section":"verse","shot":shot}},{"s1"},{},0)
        self.assertEqual(set(plan),HEADER_FIELDS)
        row=plan["scenes"][0]
        self.assertEqual(set(row),SCENE_FIELDS|{"shot"})
        self.assertEqual(row["shot"],shot)
        self.assertEqual(row["seed"],123)
        self.assertEqual(row["end_frame"],125)
        self.assertEqual(row["performers"],["Drummer"])
        self.assertIn("Drummer",row["image_prompt"])
        self.assertNotIn("Artist One",row["image_prompt"])
        self.assertEqual(row["references"],{})

    def test_explicit_artist_refresh_preserves_old_revision(self):
        bible=self.production.draft(self.pid,"solo")
        old=self.production.save(self.pid,bible,None)
        path=self.root/"replacement.png"
        Image.new("RGB",(32,32),"green").save(path)
        newref=self.artists.upload(self.a,"portrait",path)
        result=self.production.refresh_artist(self.pid,self.a)
        self.assertNotEqual(old["revision"],result["production_revision"])
        self.assertEqual(self.production.current(self.pid)["artist_snapshots"][self.a]["references"]["portrait"],newref)
        self.assertEqual(self.project.read(self.pid)["artist"]["references"]["portrait"],newref)
        self.assertEqual(self.production.load(self.pid,old["revision"]),old)

if __name__=="__main__": unittest.main()
