# ALINA Music Video Studio
Development release 0.1.0, 2026-12-06. L4 24 GB / High RAM is the acceptance target, not a measured benchmark.

## Production design
Drive stores project assets, immutable result versions and manifests; local SSD holds all weights, caches and temporary inference. The master song defines a contiguous integer-frame timeline at 25 fps (ceil of audio duration); last frame may extend by less than one frame. Preserve the full master audio. Separate permanent artist references from project visual direction. Each scene has its own prompt, references, seed, framing, mode and exact frame interval. No approval gate: select newest valid result unless explicitly overridden. Fingerprint actual asset hashes, workflow revision and settings; changing an input invalidates only dependent results. Commit media before completion manifest. Interrupted or corrupt results are not reusable.

## Backend candidates
Official LTX workflow: https://github.com/Lightricks/ComfyUI-LTXVideo/tree/master/example_workflows/2.5 ; A2V two-stage distilled supports fixed input audio and optional first image (https://docs.ltx.io/open-source-model/getting-started/quick-start/). Candidate transformer: ltx-2.5-22b-distilled-transformer-comfy-int8-convrot.safetensors. Confirm exact repository paths, encoder, VAE and node requirements before downloading. NVFP4 is not the L4 default. FLUX.2 dev official mixed FP8 candidate: https://huggingface.co/Comfy-Org/Flux-2-Dev ; offload and sequential loading required; host RAM/disk feasibility must be measured. FLUX dev has noncommercial model terms; review output rights and commercial inference separately before production. LTX license review also pending. No commercial clearance implied.

## Interfaces
Dedicated authenticated studio plus protected native ComfyUI access via one tunnel. API-format workflows must be validated against backend object_info; UI-format graphs are not API prompts. Bind explicit image, audio, prompt, frame count, dimensions and seed inputs; record graph digest. Never substitute generated audio for supplied vocals. Start with short preview shots, then HD. Internal spatial/temporal alignment must be derived from actual graph; final output 1280x720 at 25 fps, Lanczos delivery 720p/1080p/4K, H.264 CRF17. Use original song, not generated audio. Report missing clips and explicit duration adjustments.

## Milestones
0.1: durable project/result primitives and architecture. Next: CPU tests, timeline/export, authenticated interface, model inventory/preflight, official workflow adapters, persistent queues and GPU acceptance. No GPU or Arabic singing validation yet. Existing branches remain unchanged.
