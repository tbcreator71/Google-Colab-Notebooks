# Music Video Lip Sync Studio

**Notebook version: v2.1.0-beta.1 (2026-12-01)**

Active engine: TBDub Student V1.1. This is a development beta, not a production-ready release. The previous rc labels are historical; new versions follow Semantic Versioning, with prerelease suffixes until production acceptance.

[Open current beta in Colab](https://colab.research.google.com/github/tbcreator71/Google-Colab-Notebooks/blob/2c3417b0a41c6761cb9d5b6e3d74a4132e9cbbbf/TBDub_Student_v1_1.ipynb)

## Start

Use L4 and High RAM. Run cells 1–5. Enable password in cell 5 for persistent projects. Quick tests remain password-optional. Pretrained weights download directly to local SSD and are reused within the current VM, never cached in Drive.

## Workflow

1. Open a saved project or create one with the video, master song and optional isolated vocals. Large project uploads use resumable chunks. For a quick test, choose a reduced duration or resolution to compress in the browser before upload.
2. Upload a clear reference portrait containing only the target singer. Save photo & analyze scenes automatically starts detection or refreshes target annotations on existing boundaries.
3. Review annotated thumbnails, choose suggested scenes, and process the selected scenes. Detect again (replace boundaries) is separate from refreshing annotations. Uncertain matches require review; the detector does not establish whether the singer is actually singing.
4. Review the generated results and explicitly approve full-frame versions.
5. Export the master MKV and optional publishing MP4. Unprocessed shots retain original footage; the master song is continuous.

Project inputs, reference photo, timeline, annotations, queue, results and approvals persist on Drive. A changed reference invalidates old approvals and prevents resuming a queue associated with another reference. Existing outputs remain in history.

## Validation status

- Original TBDub quick sample quality accepted by the user.
- Earlier CPU smoke test (rc.2) passed with synthetic fixtures and mocked inference.
- Current beta browser JavaScript parsed successfully. Current Python API, reference matching, cropped-input generation, compositing, queue and export still need an end-to-end live test.
- Face detection and matching use YuNet/SFace; target verification is conservative and may reject shots with missed detections or overlapping faces.
- Persistent GPU model reuse and intermediate encoding quality improvements remain pending, as does commercial-license review.

Do not develop additional model notebooks unless requested. Superseded notebooks were removed from the active branch, not from Git history.

See AGENTS.md for engineering standards.
