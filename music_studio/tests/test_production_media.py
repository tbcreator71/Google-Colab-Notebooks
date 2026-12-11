import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from music_studio.store import Store,atomic_json
from music_studio.project import Project
from music_studio.queue import GenerationQueue
from music_studio.production_media import prepare_media,verify_media
from music_studio.orchestrator import Blocked

class MediaStageTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.project=Project(self.root/"projects")
        self.pid=self.project.create("Media")
        self.queue=GenerationQueue(self.project)
        self.pipeline=Mock(project=self.project,queue=self.queue,work=self.root)
        self.jobs=[{"scene":sid,"inputs":{"seed":i}} for i,sid in enumerate(("a","b"))]
        self.pipeline.jobs.return_value=self.jobs
        self.source=self.root/"image.png"
        self.source.write_bytes(b"synthetic immutable media")
        self.calls=[]
        self.fail=True
        def generate(pid,kind,config,selected,force):
            def render(job,cancel):
                self.calls.append(job["scene"])
                if job["scene"]=="b" and self.fail: raise RuntimeError("GPU error")
                return self.source
            return self.queue.run(pid,kind,[j for j in self.jobs if j["scene"] in selected],render,force,reset_cancel=False)
        self.pipeline.generate.side_effect=generate

    def prepare(self):
        return prepare_media(self.pipeline,self.pid,"image",{},self.queue.cancel_event,lambda _:None)

    def test_partial_failure_then_resume(self):
        with self.assertRaisesRegex(RuntimeError,"GPU error"): self.prepare()
        self.fail=False
        result=self.prepare()
        self.assertEqual(self.calls,["a","b","b"])
        self.assertTrue(verify_media(self.pipeline,self.pid,"image",{},result))
        self.assertEqual(self.prepare(),result)
        self.assertEqual(self.calls,["a","b","b"])

    def test_incompatible_selection_blocks_before_generation(self):
        row=self.project.commit_result(self.pid,"a","image",self.source,{"seed":999})
        data=self.project.read(self.pid)
        data["selections"]["a:image"]=row["version"]
        atomic_json(self.project.project(self.pid)/"project.json",data)
        with self.assertRaises(Blocked): self.prepare()
        self.assertEqual(self.calls,[])
