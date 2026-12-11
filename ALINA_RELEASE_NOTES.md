[![Open in Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/tbcreator71/Google-Colab-Notebooks/blob/Music_Video_Notebooks/ALINA_Music_Video_Studio.ipynb)
# ALINA Music Video Studio v0.6.0
Updated 2026-12-08. Gemini Storyboard Director replaces the local template generator. All 38 CPU tests passed at df2f9cc; live Gemini, browser and GPU acceptance remain pending.

Keep the existing PROJECT_ROOT to preserve uploaded assets and projects. Enable notebook access to GEMINI_API_KEY in Colab Secrets. Open your project, enter a creative brief or load the concert preset, select the desired Gemini model, consent to processing and optionally include song audio and reference images. Generate storyboard, then review and apply the draft. Gemini uses your API quota; charges depend on your account. No automatic provider/model fallback. Identical requests reuse validated batches; use a different variation to request alternatives. Completed drafts can be recovered after restart if the project revision is unchanged.

Authentication: ALINA_PASSWORD is a required Colab Secret with notebook access enabled. Any nonblank password is accepted; a long unique password is recommended. No generated fallback password. This authentication update has new regression tests pending CI verification.

Gemini model selection now uses the live API catalog, preferring gemini-3.5-flash-lite when listed. Studio performs a small synthetic JSON generation check before submitting project media. Availability and quota still depend on your account. No automatic fallback. See https://ai.google.dev/gemini-api/docs/models and https://ai.google.dev/api/models. New changes pending runtime verification.

## v0.5.4
Numbered production workflow, visible live Gemini model dropdown with preferred gemini-3.5-flash-lite, explicit model-discovery status, bounded transient HTTP retries with Retry-After and cancellation, and running backend revision in the Studio header. Prior UI/backend commit 0f07d9c passed CPU CI; live browser and Gemini testing remain pending.

## v0.5.5
One-click Copy diagnostic log and Download diagnostic log at the top of Studio. Reports include active build, selected model, operation status, recent browser and API failures with endpoint and HTTP status, and bounded server logs. Review reports before sharing. Previous v0.5.4 CPU CI passed; new diagnostics tests pending. No new model downloads required.

## v0.5.6
Completed draft retrieval recovery: retain validated worker result in memory, restore missing draft file where possible, report saved batch count when no completed draft can be found, and allow explicit recovery or identical-settings resume. The underlying cause of the reported missing file has not been reproduced in Colab.

## v0.6.0
Artist reference integrity checks, destination checksum verification, exact failing reference role, project snapshot versus library comparison, and repair guidance. Re-upload original references and explicitly refresh identity when needed; never bypass checksums. Existing storyboard retained.

## v0.6.0
Fix ComfyUI image/audio staging: use top-level content-addressed input files instead of nested input paths, verify destination bytes, distinguish file validation from dynamic widget choice lists, preserve strict model choice validation and report actual /prompt rejection. Existing storyboard and models retained. GPU generation still requires live acceptance.

## v0.6.0
ComfyUI uses automatic VRAM management by default, rather than forced low-VRAM mode; opt into low-VRAM mode if needed. Keep model weights warm across batches and display ComfyUI process progress and diagnostic tail. Model weights and generation quality settings unchanged. Performance improvements require live L4 measurement.

## v0.6.0
Default image model is FLUX.2 Klein 4B distilled, with Qwen3 4B encoder and four-step sampling. Existing FLUX Dev files and prior results are retained. Run model installation (cell 4, profile both or flux) before launch. LTX models are unchanged. Live GPU acceptance remains pending.

## v0.6.2 — M1 identity enrollment
CPU YuNet/SFace enrollment; verified upstream LFS sizes and SHA256; immutable profiles and contextual face crops; project snapshot pinning; basic enrollment UI and mocked regression tests. YuNet directory license MIT, SFace directory Apache-2.0. No automatic generated-image scoring or retries yet. Live enrollment and threshold calibration pending.

## v0.6.3 — M2 scene-aware conditioning
Enrolled facial crops for close-ups, body references for wider shots, zero-reference band cutaways, semantic role editor and per-scene preview. Reference scaling 0.75 MP each; output geometry and four steps unchanged. Previous M2 backend/UI CPU CI passed; new targeted regression tests and live ComfyUI acceptance pending. Existing media retained; new conditioning fingerprints may require regenerating selected keyframes.

## v0.6.4 — M3 advisory assessment
CPU evaluation of existing image versions, cached evidence and history status. Automatic rejection/retries remain disabled until calibrated. Live inference not yet verified.

## v0.7.0 — Multi-artist production (C1–C4 initial release)
Reusable production templates, cast and group editor, immutable identity snapshots, text-only Gemini production proposals, whole-song structured direction, cast-aware prompt compilation and reference selection. Legacy scenes retain their existing route; a saved production and newly generated structured storyboard activate the new pipeline. Prior UI/backend CI passed. Dedicated new ensemble/duet/proposal regression tests and live browser/GPU acceptance pending. Supporting text-only cast and exact performer counts are not yet visually verified. C5/C6 remain pending.

## v0.7.1 — Global direction hotfix
Separate global planning request from scene-prose response instructions, enforce Gemini responseSchema for visual_arc/shots, report malformed response shape without dumping content, initialize proposal flags before model discovery. Previous fix commit passed CPU CI; dedicated regression tests added. Live Gemini validation pending. Existing production snapshots, media, model downloads and timings are unchanged. Reuse runtime with cells 8 (old), 1, 2, 7 (new).

## v0.7.2 — Smaller planning requests and collapsible Studio
Compact whole-song arc, six-scene shot checkpoints and six-scene prose batches. Optional media is sent once in the arc pass for structured productions, not repeated for each batch. Shared arc and cumulative coverage deficits guide shot batches. All main sections and scene cards are collapsible, with selection and edits retained. Smaller requests mitigate overload but cannot guarantee provider availability. Existing project media and production revisions are retained. Live validation pending.

## v0.7.3 — Deterministic storyboard finalization
Structured shots already contain the generation contract. Remove the redundant Gemini prose pass that failed after 51/51 validated shots. Construct storyboard headers, scene IDs, timing, seeds, cast names and compiled prompts locally. Retain the v4 planning cache identity so identical project/model/variation/media settings reuse completed arc and shot checkpoints. Legacy storyboard generation remains unchanged. Live recovery not yet verified.

## v0.7.4 — Offline recovery
Find completed structured shot checkpoint sets without a Gemini key, model probe or matching original cache settings. Revalidate against current production and unlocked scene IDs, assemble a reviewable draft; never auto-apply. Older checkpoint files do not contain original timing or production metadata; recovery uses current timeline and requires explicit review. Disable redundant timeline creation and explain exact vocal duration mismatch and safe re-extraction. Live recovery and final CI pending.

## v0.7.5 — Reference repair propagation
Explicit Assign / refresh updates verified library references in the project and creates replacement production revisions for unlocked scenes, preserving shot contracts, original revisions and generated media. Changed reference uploads invalidate stale enrollment pointers. Locked scenes retain their pinned references. No checksum bypass. Live Drive repair remains unverified.

## v0.7.6 — Automatic FLUX reference variants
Resolve reference-count variants directly from the selected verified bundled base graph. Missing or incorrect entries in older project configurations no longer block generation. Keep selected model filenames and settings; reject incompatible custom graphs rather than silently substitute them. Check all five variants at startup. Add regression tests for missing and incorrect variant mappings. Live GPU validation pending.

## v0.7.7 — Release-pinned startup
Preserve stale enrollment diagnostics after reference replacement. Prior correction passed CPU CI (run 48106216222). Pin notebook source checkout to the exact backend release commit, verify checkout SHA and authenticated /api/build before exposing a tunnel, and import fresh code in a subprocess for bootstrap/readiness. Existing model files and project data are unchanged.

## v0.7.8 — Prevent reference-only keyframes
The supplied result manifests revealed missing scene-specific visual prompts. Reject empty/reference-only legacy prompts before GPU work. Display storyboard readiness, expose offline recovery beside keyframe generation, and require explicit review/apply. Existing media remains immutable; corrected prompts produce new result fingerprints. Reference-only regression passed CPU CI in run 48841610899 before release packaging. Actual Drive checkpoint recovery and GPU composition remain unverified.
