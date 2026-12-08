# Storyboard Director: implementation roadmap

Status: M1 and M2 implemented; M3 Gemini director implemented and CPU-tested (38 tests at df2f9cc). v0.5.1 preview. Live Gemini, browser, GPU acceptance and M4 remain open. Local template generation retired from API/UI by explicit user decision.

## 1. Objective and workflow

The user should describe a music video once rather than type a prompt for every five-second scene. Upload master song and isolated vocals, attach artist identity, provide lyrics and creative direction, analyze the song, create a coherent storyboard in one operation, review the entire sequence, generate keyframes, generate clips, and export the original master audio with the video. Manual editing remains optional. No mandatory approval gate for generated media. Storyboard import or generation must never start GPU generation itself.

Two supported routes:
- External director: export a compact JSON planning packet and a ready-to-copy instruction for ChatGPT; import its complete storyboard in one paste/upload. No API key, additional GPU or paid LLM service needed. Implement first.
- Automatic director: generate a complete storyboard in Studio using deterministic local analysis and an optional configured LLM provider. A local template-based fallback must be explicitly identified as such, not presented as lyric-aware AI. No paid API requirement for core workflow.

## 2. Current baseline and gaps

Project.save_scenes currently validates a contiguous timeline and basic prompt/seed/mode fields. Pipeline.plan uses a single prompt for FLUX and LTX. Studio cards currently require per-scene editing, and classification uses vocal energy rather than musical understanding. Project manifests already contain visual_direction but do not expose a complete director UI. Existing immutable result manifests, checksums, queue recovery, manual selection, artist snapshots, authentication and master-audio export must survive this change. Live FLUX/LTX GPU behavior has not been established by the CPU tests.

## 3. Persistent creative brief

Separate the artist's permanent visual identity from the song-specific creative brief. Add versioned project visual direction with concept, setting/stage layout, performer wardrobe, hair/makeup, lighting palette, band/supporting cast, props, shot language, continuity constraints, exclusions and emotional arc. Store original lyrics as UTF-8 text, optionally timed lyrics with explicit source and confidence. Preserve user-approved descriptions verbatim; do not infer permanent appearance from temporary wardrobe.

Example preset, editable and not global default: the existing رغم الفراق arena-rock concert concept. Multi-level stage, raised drum/synth platforms, guitar and bass positions, electric blue/purple/crimson lighting, white beams and fog, burgundy/black leather wardrobe, chestnut waves with honey highlights, audience, coordinated jazz-rock dancers during appropriate chorus moments. Prior exact shot timing must be imported from the original storyboard if available; do not invent that it was recovered. Stage layout, performer count and outfit must remain consistent across scenes unless intentionally changed. Never reuse this concert direction automatically for unrelated songs.

Supporting performer identities and optional stage/wardrobe reference assets are project-scoped. Reference roles must resolve to verified project assets or attached artist snapshots. Do not promise arbitrary multi-character identity locking: current FLUX graphs support a configured count of ordered reference slots.

## 4. Planning packet and storyboard contract (schema v1)

Use UTF-8 JSON, integer frame indices at 25 fps, half-open intervals [start_frame,end_frame). Master duration is ceil(audio seconds * 25). Export a planning packet with schema_version, project_id, master_sha256, total_frames, fps, base_revision (hash of relevant project state), creative brief, lyrics/timed lyrics, available reference role names, analysis summary, existing timeline and existing manual locks. Do not include credentials, absolute paths, raw media or unrelated user files. Export a JSON file and a copyable director prompt that specifies the exact response schema and requires all frames to be covered. Do not claim the external LLM heard the audio just because it received the packet.

Illustrative response shape (two scenes covering a hypothetical 250-frame song, not actual ALINA timings):

```json
{
  "schema_version": 1,
  "project_id": "<packet project_id>",
  "master_sha256": "<packet master_sha256>",
  "base_revision": "<packet base_revision>",
  "fps": 25,
  "total_frames": 250,
  "scenes": [
    {
      "id": "s0000",
      "start_frame": 0,
      "end_frame": 125,
      "mode": "cinematic",
      "section": "intro",
      "image_prompt": "Wide view of the established concert stage before the vocal entrance.",
      "video_prompt": "Slow camera push toward the stage, moving spotlights and atmospheric fog.",
      "framing": "wide",
      "camera_motion": "slow push-in",
      "emotion": "anticipation",
      "performers": ["band"],
      "seed": 42,
      "references": {}
    },
    {
      "id": "s0001",
      "start_frame": 125,
      "end_frame": 250,
      "mode": "singing",
      "section": "verse",
      "image_prompt": "ALINA in the established wardrobe, frontal medium close-up, unobstructed lips.",
      "video_prompt": "Emotionally restrained singing to supplied vocals, stable face framing and subtle head movement.",
      "framing": "medium close-up",
      "camera_motion": "steady",
      "emotion": "longing",
      "performers": ["ALINA"],
      "seed": 43,
      "references": {}
    }
  ]
}
```

All required fields validated server-side; reject unknown schema versions, wrong project/master/revision, duplicate IDs, gaps/overlaps, invalid modes, empty prompts, invalid reference roles, noninteger frames/seeds, excessive file size or scene count. Limit text lengths and forbid executable graph/config fields. Existing legacy prompt maps to both prompts when no explicit split exists. Keep existing scene IDs and boundaries by default; resegmentation is a separate explicit operation. No model/provider output can change master assets, workflow bindings, model inventory or file paths. Preserve existing manual locks, support explicit selected-scene replacement. Preview import diff before atomic apply; stale revision conflict returns 409. Save previous storyboard snapshot, allow undo, keep all result versions. Imported content is data, never executed.

## 5. Prompt composition and dependency tracking

Use a deterministic composer: relevant structured creative brief plus image composition for FLUX, relevant continuity/motion instructions plus video prompt for LTX. Store and display the effective prompts before generation. Avoid appending irrelevant artist appearance to audience-only or instrumental shots; do not silently force ALINA into every composition. Current reference-conditioned FLUX graph may still bias artist-free shots; support a suitable separate graph later and label limitation now. Singing shots prioritize unobstructed mouth/jaw, stable face framing, natural motion and actual vocal conditioning. Video movement instructions must not unnecessarily change the established keyframe composition. No generated soundtrack replaces the master.

Fingerprint actual effective prompt, asset hashes, graph, model inventory, settings and relevant timeline interval using existing pipeline. An image prompt edit invalidates its image and dependent clip when the effective keyframe changes; a video-only edit invalidates only video. Unrelated notes/lyrics metadata should not invalidate existing renders unless they change effective inputs. Preserve legacy prompt behavior until user opts into new director features. Do not use global brief hash indiscriminately for every scene; derive actual dependencies. Update result history to distinguish compatible latest results from historical/stale results rather than silently presenting stale media as current.

## 6. Audio analysis and segmentation

CPU-first, cache by master/vocal hashes plus analysis version/settings. Existing vocal activity is a baseline heuristic; add time-aligned RMS/energy, onset strength, beat estimates and section candidates using suitable CPU libraries. Prefer robust behavior on silence, rubato and noisy stems. Record confidence/source, never fabricate BPM, chorus boundaries or lyrics alignment. Optional timed lyrics from user or alignment tool; untimed Arabic lyrics are not exact timestamps. Use Unicode-safe text storage. Avoid mandatory transcription or network calls.

Suggest variable scene durations (initial target 3–7 seconds, configurable), align cuts near beats/phrase transitions where reliable, retain exact master frame coverage and account for LTX 8n+1 internal frame padding separately from edit boundaries. Avoid cuts mid-phrase where possible. Singing/cinematic mode suggestions based on activity and creative pacing; an instrumental cutaway during vocals is valid. Provide fixed-duration fallback and explicit manual boundary edits. Do not overwrite an existing timeline automatically.

## 7. Director orchestration

Generate whole-song shot plan first (sections, emotional arc, recurring motifs and visual continuity), then expand into per-scene prompts with shared brief and adjacent-shot context. For long songs use bounded batches with consistent continuity ledger; validate complete coverage after merge. Offer regenerate selected unlocked scenes, not entire storyboard by default. Allow an optional provider adapter configured via secrets/environment, explicit consent before transmitting lyrics/brief/analysis, request timeout, token/cost bounds, bounded retry and cancellation. Never transmit audio or reference images without separate explicit consent. Treat provider response as untrusted JSON; no tool execution, automatic code changes or hidden paid requests. Persist draft provenance (provider/model, prompt version, packet hash, settings and time), report errors without altering current storyboard. Do not require a local large LLM alongside FLUX/LTX on L4.

## 8. API and UI

Planned authenticated endpoints under /api/projects/{pid}: GET/POST /creative-brief, GET /director/packet, POST /director/import-preview, POST /director/import-apply, GET /director/revisions, POST /director/restore, POST /director/analyze, POST /director/generate. Apply existing idle/operation locks, atomic writes, stale revision checks and bounded request sizes. Analysis/generation are cancellable background operations inside the running Studio, not automatically started when opening a project. No raw path parameters or secrets in JSON.

Add Director panel before Storyboard: creative brief and lyrics, Analyze song, Export planning packet, Copy ChatGPT instructions, Paste/upload storyboard, Preview changes, Apply storyboard, Undo. Later add Generate storyboard and Regenerate selected scenes with provider status. Show scene count, duration, singing/cinematic distribution, unresolved reference roles, warnings and effective prompts. Add select all/none and selected-scene filters; preserve selection across refreshes and avoid reloading media on every poll. Existing projects open unchanged. No manual copying per scene.

## 9. Ordered implementation milestones

M1 (first): versioned schema/validation, creative brief persistence, split prompts with legacy compatibility, external planning packet, JSON import preview/apply, revision snapshots and undo. Add UI and tests; no provider dependency. Deliver one-paste workflow on existing projects.
M2: local audio analysis packet, cached metrics and optional suggested segmentation, human-readable confidence, fixed-duration fallback and tests.
M3: deterministic concert/other preset director and optional LLM provider, whole-song planning, selective regeneration, continuity ledger, bounded requests and privacy controls.
M4: production integration: effective-prompt preview, compatible-result history, selective invalidation tests, reference-role resolution, shot diversity and optional non-artist workflow support. Validate browser UX and real GPU generation.
Each milestone commits code and tests on Music_Video_Notebooks, updates this plan with actual status, and releases a versioned notebook only after relevant CPU checks. Do not describe a proposed feature as implemented. GPU validation requires actual runtime access and separate reporting.

## 10. Acceptance criteria

- Existing project with N scenes exports a complete packet; a valid N-scene response imports in one operation without manual scene-by-scene input.
- Arabic lyrics round-trip unchanged; user brief persists after restart.
- Malformed, stale, wrong-project, wrong-master, incomplete and overlapping plans fail atomically with actionable errors; no partial mutation.
- Undo restores previous storyboard; old results remain available. Manual locks and unchanged IDs are preserved.
- Image and video prompts bind to their intended workflows; video-only changes preserve reusable keyframes. Legacy projects produce unchanged effective prompts.
- Analysis preserves exact frame coverage, survives silence and missing vocals, and clearly distinguishes estimated musical features from known annotations.
- No network provider call or GPU generation occurs during bulk import. No paid API needed for external route.
- CPU tests include schema, API/auth, persistence, invalidation, analysis and mocked provider errors. Browser tests cover import, preview, undo, selection and refresh. Actual L4 smoke test checks first singing and cinematic clips and identity/continuity qualitatively; Arabic lip-sync quality is not certified by CPU checks.

## Implementation checkpoint, 2026-12-08

M1: director.py, API/UI exchange, split prompt bindings, revisions and tests. M2: music_analysis.py, cached RMS/onsets, conservative autocorrelation and suggested cuts; no exact beat or chorus detection. Analysis is bounded synchronous CPU work, not yet cancellable. M3: local_director.py and opt-in concert preset, draft preview/apply and selected-shot variation. Current FLUX graph still conditions on artist references for all shots. Existing timeline replacement is deliberately disabled in automatic segmentation. Optional LLM provider not implemented. Next: preserve legacy scene values exactly during selective regeneration, add effective prompt dependency tests, then optional provider with explicit consent and bounded requests.

## Gemini migration checkpoint, 2026-12-08

User selected Gemini as the sole automatic director, replacing local template generation. Local acoustic analysis and external JSON import remain. Configure GEMINI_API_KEY in Colab Secrets with notebook access. The secret is passed only to Studio through its process environment. Model defaults to gemini-2.5-flash, editable in UI; availability and free quota depend on the account and are not guaranteed. Explicit consent required for metadata/lyrics, with separate audio and reference image opt-ins. Inline request cap 18 MiB, up to eight compressed references, 24 target scenes per batch and 240 per job. Validated batch checkpoints persist; cancellation stops further batches, not an already submitted Google request. Completed compatible drafts can be recovered after restarting Studio. No automatic retry or model fallback. Tests use mocked provider responses, not live API calls. Full-song creative context and prior four shots are sent with each batch; dedicated whole-song continuity ledger and exact lyric alignment remain deferred. The old template module is retained only for preset data and historical compatibility, not exposed as a generation provider.

## 11. Scope decisions

The first milestone deliberately uses ChatGPT outside Colab as director, minimizing new dependencies and avoiding API charges. The actual song's exact shot list and lyrics timing are not supplied by this document. The optional provider, audio analysis libraries, and non-artist FLUX graph are deferred until compatibility and resource constraints are evaluated. Existing v0.4.6 startup and generation issues, if reported, remain independent blockers and must be fixed without discarding user uploads.
