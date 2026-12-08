import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from PIL import Image
from music_studio.artists import Artists
from music_studio.project import Project
from music_studio.identity import enrollment_face
from music_studio.identity_refs import IdentityProfiles

class EnrollmentTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.artists=Artists(self.root)
        self.artist=self.artists.create("ALINA")["id"]
        for role,color in (("reference_1","red"),("reference_2","blue")):
            path=self.root/(role+".png")
            Image.new("RGB",(400,400),color).save(path)
            self.artists.upload(self.artist,role,path)
        self.face={"box":[.25,.25,.75,.75],"pixels":200,"confidence":.99,"sharpness":100,"feature":[1.,0.]}
        self.engine=Mock()
        self.engine.inspect.return_value=[self.face]
        self.profiles=IdentityProfiles(self.artists,self.engine)

    def test_enrollment_snapshot_and_cache(self):
        public=self.profiles.enroll(self.artist,"reference_1",["reference_2"])
        self.assertNotIn("feature",public["faces"][0])
        self.assertFalse(public["thresholds_calibrated"])
        self.assertEqual(self.profiles.enroll(self.artist,"reference_1",["reference_2"])["id"],public["id"])
        self.assertEqual(self.engine.inspect.call_count,2)
        project=Project(self.root)
        pid=project.create("song")
        self.artists.attach(project,pid,self.artist)
        self.assertEqual(project.read(pid)["artist"]["identity_profile"],public["id"])
        path=self.root/"new.png"
        Image.new("RGB",(400,400),"green").save(path)
        self.artists.upload(self.artist,"reference_1",path)
        self.assertTrue(self.profiles.status(self.artist)["stale"])
        self.assertFalse(self.profiles.status(self.artist,project.read(pid)["artist"]["references"],public["id"])["stale"])

    def test_ambiguous_enrollment(self):
        for faces in ([],[self.face,self.face],[{**self.face,"pixels":30}],[{**self.face,"sharpness":1}]):
            with self.assertRaises(ValueError): enrollment_face(faces)

    def test_inconsistent_alternate(self):
        self.engine.inspect.side_effect=[[self.face],[{**self.face,"feature":[0.,1.]}]]
        with self.assertRaisesRegex(ValueError,"Alternate portrait"):
            self.profiles.enroll(self.artist,"reference_1",["reference_2"])
        self.assertIsNone(self.profiles.current(self.artist))

    def test_scene_conditioning(self):
        from music_studio.identity_policy import resolve
        self.profiles.enroll(self.artist,"reference_1",purposes={"reference_2":"body"})
        project=Project(self.root)
        pid=project.create("song")
        self.artists.attach(project,pid,self.artist)
        config={"references":{"reference_1":"reference_1","reference_2":"reference_2"}}
        scene={"mode":"singing","framing":"extreme close-up","image_prompt":"Stage portrait"}
        close=resolve(project,pid,scene,config)
        self.assertEqual(close["framing"],"extreme_closeup")
        self.assertEqual([(e["role"],e["kind"]) for e in close["entries"]],[("reference_1","face crop")])
        self.assertEqual(scene["image_prompt"],"Stage portrait")
        wide=resolve(project,pid,{**scene,"framing":"wide"},config)
        self.assertEqual([e["role"] for e in wide["entries"]],["reference_1","reference_2"])
        band={**scene,"mode":"cinematic","performers":["guitarist"],"image_prompt":"Guitarist on ALINA's stage"}
        self.assertEqual(resolve(project,pid,band,config)["entries"],[])
        with self.assertRaisesRegex(ValueError,"Lead-absent"):
            resolve(project,pid,{**band,"identity_reference_override":True,"references":{"reference_1":"reference_1"}},config)
        self.assertIsNone(resolve(project,pid,{**scene,"identity_conditioning":"legacy"},config))

    def test_graph_variants(self):
        from music_studio.flux_graph import flux_graph
        for count in range(5):
            graph,bindings,node=flux_graph({"transformer":"t","encoder":"e","vae":"v"},count)
            self.assertEqual(sum(n["class_type"]=="ReferenceLatent" for n in graph.values()),count)
            self.assertEqual(sum(k.startswith("reference_") for k in bindings),count)
            self.assertEqual(graph["8"]["inputs"]["steps"],4)
            self.assertIn(node,graph)

    def test_advisory_identity_assessment(self):
        from music_studio.identity_assessment import evaluate,Assessments
        from music_studio.store import atomic_json
        self.profiles.enroll(self.artist,"reference_1")
        project=Project(self.root)
        pid=project.create("song")
        self.artists.attach(project,pid,self.artist)
        scene={"id":"s0000","mode":"singing","framing":"close-up"}
        data=project.read(pid)
        data["scenes"]=[scene]
        atomic_json(project.project(pid)/"project.json",data)
        record=project.commit_result(pid,"s0000","image",self.root/"reference_1.png",{"test":True})
        service=Assessments(project,self.engine,lambda _:None)
        context=service.context(pid,scene)
        a=service.assess(pid,scene,record,context)
        self.assertEqual(a["status"],"UNCERTAIN")
        self.assertEqual(a["best_score"],1.)
        self.assertNotIn("feature",a["faces"][0])
        calls=self.engine.inspect.call_count
        self.assertEqual(service.assess(pid,scene,record,context),a)
        self.assertEqual(self.engine.inspect.call_count,calls)
        profile,decision=context
        self.assertEqual(evaluate([],profile,decision)["reason"],"no_assessable_face")
        self.assertEqual(evaluate([self.face,self.face],profile,decision)["reason"],"ambiguous_face_match")
        self.assertEqual(evaluate([self.face],profile,{**decision,"expectation":"lead_absent"})["status"],"NOT_APPLICABLE")
        self.assertEqual(evaluate([{**self.face,"feature":[0.,1.]}],profile,decision)["similarity_band"],"lower")

if __name__=="__main__": unittest.main()
