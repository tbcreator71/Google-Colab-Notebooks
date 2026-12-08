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

if __name__=="__main__": unittest.main()
