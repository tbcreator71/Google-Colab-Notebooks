import io
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch
from music_studio.project import Project
from music_studio.music_analysis import analyze, suggest_timeline, tempo_estimate, compact_summary
from music_studio.director import Director, Conflict
from music_studio.store import validate_timeline

class MusicAnalysisTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        self.project=Project(root/"projects")
        self.pid=self.project.create("Analysis test")
        self.master=root/"song.wav"
        with wave.open(str(self.master),"wb") as w:
            w.setnchannels(1);w.setsampwidth(2);w.setframerate(8000)
            w.writeframes(bytes(8000*2*19))
        self.project.asset(self.pid,"master",self.master)

    def test_silence_and_cache(self):
        result=analyze(self.project,self.pid)
        self.assertEqual(result["total_frames"],475)
        self.assertIsNone(result["tempo"])
        self.assertIsNone(result["vocal_active"])
        self.assertEqual(max(result["rms"]),0)
        with patch("music_studio.music_analysis.frame_energy",side_effect=AssertionError("cache missed")):
            self.assertEqual(analyze(self.project,self.pid),result)
        self.project.asset(self.pid,"vocals",self.master)
        changed=analyze(self.project,self.pid)
        self.assertNotEqual(changed["cache_key"],result["cache_key"])
        self.assertEqual(sum(changed["vocal_active"]),0)

    def test_timeline_and_summary(self):
        a=analyze(self.project,self.pid)
        scenes=suggest_timeline(a)
        validate_timeline(scenes,475)
        self.assertTrue(all(75<=s["end_frame"]-s["start_frame"]<=175 for s in scenes))
        self.assertTrue(all(s["mode"]=="unclassified" for s in scenes))
        self.assertTrue(all(r["vocal_activity"] is None for r in compact_summary(a,scenes)["scenes"]))
        with self.assertRaises(ValueError): suggest_timeline(a,2,3,7)

    def test_periodic_onsets(self):
        pulses=[0.1 if i%12==0 else 0 for i in range(500)]
        estimate=tempo_estimate(pulses)
        self.assertIsNotNone(estimate)
        self.assertEqual(estimate["period_frames"],12)
        self.assertIsNone(tempo_estimate([0.0]*500))

    def test_director_apply_and_protection(self):
        d=Director(self.project)
        draft=d.analyze(self.pid)
        self.assertEqual(self.project.read(self.pid)["scenes"],[])
        request={k:draft[k] for k in ("base_revision","cache_key")}
        self.assertEqual(d.apply_analysis(self.pid,request),draft["proposed"])
        with self.assertRaises(Conflict): d.apply_analysis(self.pid,request)
        new=d.analyze(self.pid)
        with self.assertRaises(Conflict): d.apply_analysis(self.pid,{k:new[k] for k in ("base_revision","cache_key")})
        self.assertEqual(self.project.read(self.pid)["scenes"],draft["proposed"])
        packet=d.packet(self.pid)
        self.assertEqual(len(packet["music_analysis"]["scenes"]),len(draft["proposed"]))

if __name__=="__main__": unittest.main()
