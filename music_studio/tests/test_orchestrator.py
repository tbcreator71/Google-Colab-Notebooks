import tempfile
import threading
import unittest
from music_studio.store import Store
from music_studio.orchestrator import Runs,Stage,Blocked

class RunTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project=Store(tmp.name)
        self.pid=self.project.create("Test")
        self.runs=Runs(self.project)
        self.anchor={"master":"master-a"}
        self.row=self.runs.create(self.pid,{"target":"video"},self.anchor)
        self.cancel=threading.Event()
        self.calls=[]
        self.valid={}
        self.fail=False

    def stage(self,name,inputs):
        def execute(deps,cancel):
            self.calls.append(name)
            if name=="video" and self.fail: raise RuntimeError("GPU error")
            value={"name":name,"inputs":inputs(deps)}
            self.valid[name]=value
            return value
        return Stage(name,inputs,execute,lambda output:self.valid.get(name)==output and output is not None)

    def run_stages(self,stages):
        return self.runs.execute(self.pid,self.row["id"],stages,self.anchor,self.cancel)

    def test_resume_reuses_verified_stages(self):
        stages=[self.stage("image",lambda _:1),self.stage("video",lambda d:d["image"])]
        self.fail=True
        self.assertEqual(self.run_stages(stages)["status"],"failed")
        self.fail=False
        self.runs=Runs(self.project)
        self.assertEqual(self.run_stages(stages)["status"],"complete")
        self.assertEqual(self.calls,["image","video","video"])
        self.assertEqual(len(self.runs.read(self.pid,self.row["id"])["attempts"]),2)
        self.assertEqual(self.run_stages(stages)["status"],"complete")
        self.assertEqual(self.calls,["image","video","video"])

    def test_dependency_changes(self):
        stages=[self.stage("image",lambda _:1),self.stage("video",lambda d:d["image"])]
        self.run_stages(stages)
        self.calls.clear()
        stages[0]=self.stage("image",lambda _:2)
        self.assertEqual(self.run_stages(stages)["status"],"complete")
        self.assertEqual(self.calls,["image","video"])

    def test_corruption_and_independent_reuse(self):
        stages=[self.stage("image",lambda _:1),self.stage("video",lambda d:d["image"])]
        self.run_stages(stages)
        self.valid.pop("image")
        self.calls.clear()
        self.run_stages(stages)
        self.assertEqual(self.calls,["image"])

    def test_cancel_and_restart(self):
        self.cancel.set()
        self.assertEqual(self.run_stages([self.stage("image",lambda _:1)])["status"],"cancelled")
        self.assertEqual(self.calls,[])
        row=self.runs.read(self.pid,self.row["id"])
        row.update(status="running",stage="image",stages={"image":{"status":"running"}})
        self.runs.save(row)
        self.assertEqual(Runs(self.project).recover(),1)
        self.assertEqual(self.runs.read(self.pid,self.row["id"])["status"],"interrupted")
        self.cancel.clear()
        self.assertEqual(self.run_stages([self.stage("image",lambda _:1)])["status"],"complete")

    def test_changed_anchor_rejected(self):
        with self.assertRaises(Blocked):
            self.runs.execute(self.pid,self.row["id"],[self.stage("image",lambda _:1)],{"master":"other"},self.cancel)
        self.assertEqual(self.calls,[])
