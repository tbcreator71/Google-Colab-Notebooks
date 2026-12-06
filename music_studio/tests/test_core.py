import tempfile
import unittest
from pathlib import Path
from music_studio.store import Store, validate_timeline
from music_studio.queue import GenerationQueue
from music_studio.comfy import bind
from music_studio.workflows import aligned_video_settings

class Core(unittest.TestCase):
    def test_timeline(self):
        validate_timeline([{"id":"a","start_frame":0,"end_frame":12},{"id":"b","start_frame":12,"end_frame":25}],25)
        with self.assertRaises(ValueError):
            validate_timeline([{"id":"a","start_frame":1,"end_frame":25}],25)
    def test_queue_reuse_and_corruption(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            store=Store(root/"projects")
            pid=store.create("test")
            source=root/"test.png"
            source.write_bytes(b"synthetic placeholder")
            calls=[]
            def generate(job,cancel):
                calls.append(job)
                return source
            jobs=[{"scene":"a","inputs":{"seed":42}}]
            q=GenerationQueue(store)
            first=q.run(pid,"image",jobs,generate)
            second=q.run(pid,"image",jobs,generate)
            self.assertEqual(len(calls),1)
            self.assertTrue(second["items"][0]["reused"])
            version=first["items"][0]["version"]
            (store.project(pid)/"results/a/image"/version/"media.png").write_bytes(b"corrupt")
            q.run(pid,"image",jobs,generate)
            self.assertEqual(len(calls),2)
            q.run(pid,"image",jobs,generate,force=True)
            self.assertEqual(len(calls),3)
    def test_bind(self):
        graph={"1":{"class_type":"Test","inputs":{"seed":0}}}
        changed=bind(graph,{"seed":[["1","seed"]]},{"seed":42})
        self.assertEqual(changed["1"]["inputs"]["seed"],42)
        self.assertEqual(graph["1"]["inputs"]["seed"],0)
        with self.assertRaises(ValueError):
            bind(graph,{"seed":[["1","unknown"]]},{"seed":42})
    def test_alignment(self):
        out=aligned_video_settings({"start_frame":0,"end_frame":125,"seed":42,"prompt":"test"})
        self.assertGreaterEqual(out["frames"],125)
        self.assertEqual((out["frames"]-1)%8,0)
        self.assertEqual(out["height"]%32,0)

if __name__=="__main__": unittest.main()
