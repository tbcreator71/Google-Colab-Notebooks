# Colab notebook engineering standards

Version 1.0.0 | 2026-12-01

Derived from ComfyUI_Notebooks (TK_Version_Of_comfyui_colab_with_manager.ipynb), Blender_Notebooks, and GDCA_OCR_Notebooks. Apply to new notebooks and all subsequent edits. Preserve working branches and existing user data.

- Put an Open in Colab badge, semantic notebook version, update date, runtime profile, run order, limitations and changelog at the top. Increment version for every notebook change. Clear saved execution outputs and widget state before publication.
- Set GPU type appropriate to workload and High RAM (machine_shape hm). For LipForcing 14B prefer A100 80 GB; verify actual GPU, VRAM and disk. Metadata is a preference, not a guarantee.
- Centralize configurable values in numbered Colab Forms (#@title, #@param). Provide explicit setup, model restore, launch, diagnostics and stop/recovery cells.
- Execute code, weights and inference intermediates on fast local VM storage. Drive is persistent archive and checkpoints, not the inference filesystem. Restore large files individually with size/hash checks and atomic partial-file renames; archive small source files together, excluding weights, secrets, environments and outputs. Reinstall runtime dependencies on a fresh VM; reuse completed setup within the same VM. Pin revisions where possible and record actual versions.
- Show commands and live subprocess output, elapsed time and heartbeat every 15 seconds during silent operations. Heartbeat is liveness, not measured progress. GPU telemetry every 30 seconds; report real progress only. Bound commands by appropriate timeout; allow cancellation/recovery without repeating completed steps.
- Save results independently with atomic completion records and input/config/version identity; verify integrity when resuming. Never silently overwrite approved results or mix projects. Store logs, manifests and outputs persistently. Reject incompatible source timing rather than silently drifting.
- For web apps, bind loopback, start one server and one tunnel, verify health before exposing the link, print the actual URL and return from launch cell. Stop old processes safely; provide explicit shutdown and separate diagnostics. Do not circumvent Colab restrictions or keep idle sessions alive.
- Use Colab Secrets or runtime-generated credentials; never commit secrets. Require authentication on public tunnels, validate file paths and avoid exposing unrelated Drive content. Do not publish user media or private logs.
- Test notebook JSON, Python syntax, configuration, and CPU-testable paths before release; distinguish static checks, CPU tests and live GPU integration. Document untested upstream dependencies and known limitations. Never claim GPU verification without execution.
- Preserve original media, frame order, audio and duration in video projects; require explicit review before using generated segments. Do not claim face isolation unless implemented and tested.

References: ComfyUI v1.1.1, Blender v1.0.4, GDCA OCR v1.2.5-GDCA. Existing branches may have additional project-specific constraints.