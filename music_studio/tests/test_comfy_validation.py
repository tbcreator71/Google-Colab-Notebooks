import unittest
from music_studio.comfy import Comfy

class SchemaTests(unittest.TestCase):
    def setUp(self):
        self.comfy=Comfy("/tmp")
        self.comfy.info=lambda:{
            "Loader":{"input":{"required":{"model":[["installed.safetensors"]]}},"output":["MODEL"]},
            "Consumer":{"input":{"required":{"model":["MODEL"],"seed":["INT"]}},"output":[]},
            "LoadImage":{"input":{"required":{"image":[["actual.png"]]}},"output":["IMAGE"]},
        }

    def test_graph(self):
        graph={"1":{"class_type":"Loader","inputs":{"model":"installed.safetensors"}},"2":{"class_type":"Consumer","inputs":{"model":["1",0],"seed":42}}}
        self.comfy.validate(graph)
        graph["2"]["inputs"]["model"]=["1",1]
        with self.assertRaisesRegex(ValueError,"invalid output index"): self.comfy.validate(graph)
        graph["2"]["inputs"]["model"]=["1",0]
        del graph["2"]["inputs"]["seed"]
        with self.assertRaisesRegex(ValueError,"missing required"): self.comfy.validate(graph)
        graph["2"]["inputs"]["seed"]=42
        graph["1"]["inputs"]["model"]="missing.safetensors"
        with self.assertRaisesRegex(ValueError,"unavailable choice"): self.comfy.validate(graph)

    def test_placeholder(self):
        graph={"1":{"class_type":"LoadImage","inputs":{"image":"placeholder.png"}}}
        self.comfy.validate(graph,check_assets=False)
        with self.assertRaises(ValueError): self.comfy.validate(graph)

if __name__=="__main__": unittest.main()
