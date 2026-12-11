import tempfile
import unittest
from unittest.mock import Mock
from music_studio.workflows import Workflows
from music_studio.flux_graph import register_flux

class FluxVariantTests(unittest.TestCase):
    def test_missing_and_partial_variants(self):
        with tempfile.TemporaryDirectory() as root:
            registry=Workflows(root,Mock())
            models={"transformer":"flux-2-klein-4b.safetensors","encoder":"qwen_3_4b.safetensors","vae":"flux2-vae.safetensors"}
            base=register_flux(registry,models,"test",2)
            for count in range(5):
                version=registry.flux_variant(base,count,{"2":base})
                record=registry.load("flux",version)
                self.assertEqual(sum(k.startswith("reference_") for k in record["bindings"]),count)
                self.assertEqual(registry.flux_variant(base,count,{}),version)
                self.assertEqual(record["graph"]["1"]["inputs"]["unet_name"],models["transformer"])
            self.assertEqual(registry.flux_variant(base,2,{}),base)
            self.assertEqual(registry.flux_variant(base,0,{"0":base}),registry.flux_variant(base,0,{}))

    def test_reference_only_prompts_are_rejected(self):
        from music_studio.pipeline import require_scene_prompt
        for prompt in ("", "   ", "\nReference images in order: 1: original (face_front)"):
            with self.assertRaisesRegex(ValueError,"missing image scene direction"):
                require_scene_prompt({"id":"s0000","prompt":prompt},"image")
        require_scene_prompt({"id":"s0000","prompt":"Wide stage shot"},"image")
        require_scene_prompt({"id":"s0001","shot":{"framing":"wide"}},"image")
