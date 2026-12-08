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

if __name__=="__main__": unittest.main()
