"""CPU integration tests using synthetic media; no model downloads or GPU."""
import tempfile
import unittest
import shutil
import subprocess
from pathlib import Path
from fractions import Fraction
from music_studio.project import Project
from music_studio.media import vocal_clip,probe,assemble
from music_studio.audio_tools import waveform,suggest_modes
from music_studio.queue import GenerationQueue
from music_studio.artists import Artists

@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"FFmpeg required")
class MediaIntegration(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.master=self.root/"master.wav"
        subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","sine=frequency=440:sample_rate=48000:duration=1","-f","lavfi","-i","anullsrc=r=48000:cl=mono:d=1","-filter_complex","[0:a][1:a]concat=n=2:v=0:a=1","-c:a","pcm_s16le",str(self.master)],check=True,timeout=30)
        self.project=Project(self.root/"projects")
        self.pid=self.project.create("Synthetic")
        self.project.asset(self.pid,"master",self.master)
        self.project.asset(self.pid,"vocals",self.master)
        self.scenes=self.project.initialize_timeline(self.pid,1)

    def test_waveform_and_classification(self):
        wave=waveform(self.master,100)
        self.assertEqual(len(wave["peaks"]),100)
        self.assertGreater(max(wave["peaks"][:50]),0.05)
        # Resampling filters can ring across the abrupt tone/silence boundary.
        self.assertLess(max(wave["peaks"][50:51]),0.04)
        self.assertLess(max(wave["peaks"][51:]),0.001)
        rows=suggest_modes(self.master,self.master,self.scenes)["scenes"]
        self.assertEqual([x["suggested_mode"] for x in rows],["singing","cinematic"])

    def test_aligned_clip(self):
        out=self.root/"clip.wav"
        vocal_clip(self.master,self.scenes[0],out,output_frames=33)
        self.assertEqual(probe(out,"a"),Fraction(33,25))

    def test_export(self):
        clip=self.root/"source.mp4"
        subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","color=c=blue:s=320x180:r=25:d=1","-c:v","libx264","-pix_fmt","yuv420p",str(clip)],check=True,timeout=30)
        output=self.root/"final.mp4"
        assemble(self.master,self.scenes,{s["id"]:clip for s in self.scenes},output,self.root,height=720)
        self.assertEqual(probe(output,"v"),Fraction(2))
        self.assertLessEqual(abs(probe(output,"a")-Fraction(2)),Fraction(1,20))

    def test_project_export_reuses_verified_output(self):
        clip=self.root/"source.mp4"
        subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","color=c=blue:s=320x180:r=25:d=1","-c:v","libx264","-pix_fmt","yuv420p",str(clip)],check=True,timeout=30)
        inputs={s["id"]:{"seed":i} for i,s in enumerate(self.scenes)}
        for sid,identity in inputs.items():
            self.project.commit_result(self.pid,sid,"video",clip,identity)
        first=self.project.export(self.pid,inputs,self.root,height=720)
        self.assertEqual(self.project.export(self.pid,inputs,self.root,height=720),first)
        first.write_bytes(b"corrupt")
        repaired=self.project.export(self.pid,inputs,self.root,height=720)
        self.assertNotEqual(first,repaired)
        self.assertEqual(probe(repaired,"v"),Fraction(2))

class PersistenceIntegration(unittest.TestCase):
    def test_artist_snapshot(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            project=Project(root/"projects")
            pid=project.create("Song")
            library=Artists(project.root)
            artist=library.create("ALINA")["id"]
            source=root/"ref.png"
            Image.new("RGB",(16,16),"red").save(source)
            first=library.upload(artist,"reference_1",source)
            library.attach(project,pid,artist)
            Image.new("RGB",(16,16),"blue").save(source)
            second=library.upload(artist,"reference_1",source)
            self.assertNotEqual(first,second)
            self.assertEqual(project.read(pid)["artist"]["references"]["reference_1"],first)
            self.assertTrue(library.reference(artist,first).exists())

    def test_cancel_before_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            project=Project(tmp)
            pid=project.create("Cancel")
            q=GenerationQueue(project)
            q.cancel()
            def never(*args): self.fail("Generation must not start")
            state=q.run(pid,"image",[{"scene":"a","inputs":{"seed":1}}],never,reset_cancel=False)
            self.assertEqual(state["items"][0]["status"],"cancelled")
            self.assertEqual(q.read(pid,"image"),state)

    def test_restart_recovery(self):
        from music_studio.store import atomic_json
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            project=Project(root/"projects")
            pid=project.create("Recovery")
            source=root/"image.png"
            source.write_bytes(b"synthetic result")
            inputs={"seed":42}
            record=project.commit_result(pid,"a","image",source,inputs)
            q=GenerationQueue(project)
            atomic_json(q.path(pid,"image"),{"kind":"image","items":[{"scene":"a","inputs":inputs,"status":"running"},{"scene":"b","inputs":inputs,"status":"pending"}]})
            self.assertEqual(q.recover(),2)
            items=q.read(pid,"image")["items"]
            self.assertEqual(items[0]["version"],record["version"])
            self.assertEqual(items[0]["status"],"complete")
            self.assertEqual(items[1]["status"],"interrupted")
            self.assertEqual(q.recover(),0)
            calls=[]
            def generate(job,cancel):
                calls.append(job["scene"])
                return source
            q.run(pid,"image",[{"scene":"a","inputs":inputs},{"scene":"b","inputs":inputs}],generate)
            self.assertEqual(calls,["b"])

if __name__=="__main__": unittest.main()
