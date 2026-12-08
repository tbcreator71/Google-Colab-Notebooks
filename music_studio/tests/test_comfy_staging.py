import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from music_studio.comfy import Comfy
from music_studio.store import digest

class StagingTests(unittest.TestCase):
    def test_stage_and_validate_when_catalog_omits_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/"comfy"
            source=Path(tmp)/"ref.png"
            source.write_bytes(b"reference bytes")
            comfy=Comfy(root)
            comfy.info=Mock(return_value={"LoadImage":{"input":{"required":{"image":[["other.png"]]}},"output":["IMAGE"]}})
            name=comfy.stage(source)
            self.assertEqual(name,"alina_"+digest(source)+".png")
            self.assertEqual((root/"input"/name).read_bytes(),source.read_bytes())
            graph={"20":{"class_type":"LoadImage","inputs":{"image":name}}}
            comfy.validate(graph)
            (root/"input"/name).unlink()
            with self.assertRaisesRegex(ValueError,"staged input missing"):
                comfy.validate(graph)

    def test_unrelated_combo_still_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            comfy=Comfy(tmp)
            comfy.info=Mock(return_value={"Loader":{"input":{"required":{"model":[["valid"]]}},"output":[]}})
            with self.assertRaisesRegex(ValueError,"unavailable choice"):
                comfy.validate({"1":{"class_type":"Loader","inputs":{"model":"bad"}}})

if __name__=="__main__": unittest.main()
