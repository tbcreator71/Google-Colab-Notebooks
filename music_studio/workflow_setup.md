# Workflow onboarding
Do not use the editor JSON directly as an API prompt. Install the upstream nodes and open the official workflow in native ComfyUI. Select the verified local weights, disable unrelated prompt enhancement if necessary, and save in API format. Register the graph with explicit bindings using Workflows.register. The registry checks node types and input names against the running backend; this is structural validation, not proof of audio conditioning.

Required paths: FLUX reference-conditioned keyframe; LTX distilled image-to-video; LTX distilled audio-to-video with fixed audio AND first-frame image. Inspect connections from the audio loader through the audio encoder to the video sampling path before registering A2V. Test with two different vocal clips on the same image and seed. Confirm output duration, mouth motion, identity, VRAM and RAM. Do not mark the candidate temporal/spatial multiples as verified until the chosen graph runs.

Run lightweight tests from repository root: python -m unittest discover -s music_studio/tests -v. These use synthetic placeholder files and do not test model inference or media decoding.
