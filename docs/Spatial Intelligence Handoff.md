# Spatial Intelligence development handoff

Date: November 28, 2026
Branch: `feature/jarvis-spatial-intelligence`
Base: Command Center `6dd123e4e067ffdf174bc9f5e0c017334fae0ea6`

## Implemented first slice

The existing Command Center React HUD has an Intelligence Canvas view. Generated replies appear as summary cards labeled **assistant-response**, which does not verify their content. A bounded visual event decoder accepts summary, HTTPS source, comparison and progress cards. Other shapes are discarded. The provisional `visual` SSE event is displayed as **placeholder** regardless of model-supplied provenance; it cannot assert a verified finding. React renders fixed components and never evaluates event HTML or JavaScript. Users can reorder and remove cards, clear the canvas and export the cards as JSON. Up to 40 cards remain in memory by default. Explicit one-day or seven-day browser retention enables localStorage; malformed, oversized and expired entries are rejected. Stop clears captured stills. An explicit local OCR request sends one frame to the authenticated loopback Jarvis process; frames are not sent to cloud services or retained by the OCR path.

## Scope and security boundary

The authenticated backend now emits bounded visual results for measured local telemetry and stored citations. Citation cards label the existence of a record, not the truth of its contents. A minimal browser-local camera preview is now available in the existing Smart Home & Cameras workspace. It requests permission on Start, shows an activity badge, supports browser-reported devices and role/resolution/frame-rate choices, captures a temporary in-memory frame, and stops media tracks on Stop, workspace exit or Lockdown. A cancellation token closes tracks if a permission request resolves after Stop. Optional one-frame local Tesseract OCR now returns machine-observation cards. Object recognition, visual question answering, multi-camera orchestration, marker detection, gestures, independent source verification, backend workspace persistence and import remain open. External images and video URLs are intentionally excluded pending a server-side media authorization and privacy design. HTTPS source links only open when the user clicks them. Browser localStorage is specific to the profile, may be cleared by the browser, and is readable to scripts on the same origin. Do not put sensitive data on this canvas. The existing loopback authentication, approval and Lockdown flows remain responsible for real actions; visual events grant no authority.

## Verification

Three committed Node tests passed on CI (unsafe URLs/HTML, invalid progress/tables, corrupted saved data). The strict TypeScript/Vite production build passed and rebuilt the checked-in HUD assets. CI on the implementation branch: legacy HUD 73/73 and modern browser 32/32, including a synthetic canvas reload/reorder/export check; Linux Python 405 passed, 11 skipped; Rust policy tests and Windows installer passed. Windows Python 406 passed, 10 skipped. All six jobs passed in [CI run 46188663762](https://github.com/test3457890/Jarvis/actions/runs/46188663762) on code commit `475307d3`; later commits changed only this handoff and the screenshot. The optional camera path passed a synthetic browser MediaStream fixture test for start, Stop, late permission cancellation and Lockdown refusal. No hardware-dependent webcam, microphone, GPU, spatial measurement or gesture claim is made. The screenshot at `docs/screenshots/command-center-intelligence-canvas.png` was captured in an authenticated Playwright browser with visibly labeled synthetic fixture content.

## Next implementation milestones

1. Expand the authenticated visual-event producer to cited research, task identifiers, images, diagrams, document previews and chart data. Keep source records distinct from independently verified findings.
2. Validate real built-in/USB camera permission, disconnection and preview behavior on Windows. Extend the browser-local preview into separately authorized multi-camera pipelines with resource limits and synthetic frame analysis tests.
3. Add calibrated marker coordinates and uncertainty reporting, then opt-in gestures with cancellation and no sensitive-action authority.
4. Add workshop cards and safe local file previews, persist workspaces in the existing database with retention settings, and audit the frontend end to end.
5. Measure GPU/CPU budget on the named Windows workstation and preserve the Kokoro neural voice path.

Public repository metadata was inspected for Huw Prosser's Fury and ArUco projects, jarvis-mlx, web-whisper, clap-detection and God’s Eye View. Detailed code and license audits remain pending. No third-party source or media was copied.

## Try this branch on Windows

1. Download the source ZIP for `feature/jarvis-spatial-intelligence` from GitHub or check out that branch in a separate working directory. Do not overwrite a Command Center development checkout.
2. Follow `README.md` and run `install.ps1` in PowerShell for the existing Jarvis setup; preserve your existing user data and model settings.
3. Start Jarvis normally, open `http://127.0.0.1:8765/command-center`, and choose **Intelligence Canvas** in the top bar. Send a normal assistant message to add a response card. Use the card controls to move/remove it, **Export JSON** to download a copy, or **Clear canvas** to remove local cards.
4. Cards stay in memory unless you select a one-day or seven-day retention period. That choice stores the cards in this browser profile and may include your assistant replies. Use **This session only** to delete saved cards; export manually if needed. Avoid storing confidential content.

## Feature completion matrix

| Capability | Current state |
|---|---|
| Typed, bounded text/source/table/progress cards | Implemented and tested in browser/build CI |
| Browser-local card persistence, reordering and JSON export | Opt-in with 1/7-day expiry; tested with synthetic fixtures |
| Authenticated backend visual result producer | Local telemetry and saved citation records implemented; independent fact verification pending |
| Local OCR of one explicitly captured frame | Implemented behind optional Tesseract; synthetic tests only |
| Local browser camera preview and cancellation | Implemented; synthetic browser test passed; real hardware untested |
| Multi-camera orchestration, gesture control, marker tracking and physical measurements | Not implemented; requires hardware testing |
| Workshop, 3D assets, device adapters and cinematic sound effects | Not implemented |
| Windows host resource measurements and new hardware screenshots | Not measured in this branch |

## Local camera privacy and test boundary

Open **Smart Home & Cameras** in the Command Center and choose **Start camera**. Your browser asks for permission; browser-level permission settings remain authoritative. **Stop camera** stops local tracks immediately, including after a late permission response. Leaving that workspace or turning on Lockdown also stops the preview. **Capture frame** displays one still image only in browser memory; Stop clears it. Preview and Capture alone do not transmit a frame. **Analyze text locally** sends one chosen frame through the authenticated loopback route to the local Jarvis process; the temporary image is deleted after OCR. No cloud endpoint, assistant model, browser storage or GitHub upload receives that frame. Use the operating system's physical privacy switch when desired. Camera preview was tested using a generated browser MediaStream, so device enumeration, driver compatibility, actual capture quality and GPU impact remain unverified on the Windows workstation.

## Latest integrated verification

On code commit `05b7bc5060614c665cd94f6b1875fb80699d7826`, [CI run 46189596673](https://github.com/test3457890/Jarvis/actions/runs/46189596673) passed all six jobs: frontend TypeScript/Vite build and three visual-event tests; modern browser 33/33 and legacy HUD 73/73; Linux Python 405 passed, 11 skipped; Windows Python 406 passed, 10 skipped; Rust policy tests and Windows install. Synthetic media verified the browser lifecycle only. The user workstation's camera, microphone, GPU scheduling, real measurements and multidevice behavior remain untested.

## Continuation from reviewed commit 5259956 (November 28)

- Camera authorization and recurring Lockdown reads now have a three-second fail-closed timeout, even if the transport ignores abort. Synthetic browser cases cover stalled requests, backend loss after start, device-track termination, Stop during a permission prompt and Escape cancellation. The backend result is consulted before and after browser permission.
- SSE visual events use a bounded React queue so bursts are not collapsed by state batching. The canvas never persists content by default; explicit retention expires after one or seven days and switching back to session-only deletes the saved data. Older automatically saved cards are ignored and cleared on mounting the new canvas.
- A generated reply is **assistant-response**. CPU and memory cards are **measured** from local telemetry. Existing citations are **source-record**. OCR text is **machine-observation** and remains untrusted; it never triggers tool execution. No current card claims independent fact verification.
- Local OCR is an optional feature requiring the existing `ocr_enabled` setting, Pillow and an installed Tesseract executable. A single user-selected PNG/JPEG frame (at most 1 MB and two million pixels) goes from the browser to the authenticated loopback server only. The backend removes metadata, runs OCR for at most eight seconds in a temporary directory and supports the application Stop cancellation event. Empty text is reported honestly. Camera frames and OCR output are not stored by this feature.
- Synthetic OCR tests verify size and format rejection, temporary-file cleanup, cancellation and Lockdown. No real webcam, OCR quality, model performance or multi-camera GPU scheduling was measured on the Windows workstation.

## November 29 release-candidate continuation

The checked-in Command Center JavaScript and CSS now match the production Vite build. The detachable-card popup uses text DOM nodes, sets opener to null, and displays the original provenance label. Cards may be resized using browser-native handles. Detached windows are snapshots; close them separately when clearing a canvas or ending a session. The modern audit now verifies popup content, provenance, opener isolation, resize styling, reorder, JSON export, retention, two independently started synthetic camera previews, cancellation, backend timeout and visual events. The authentic screenshot is from CI run 46314458654, commit fb69b775f729fd050aa6f4ee8d59d078d6bb3e38, using explicitly labeled synthetic cards. That run's modern HUD audit passed 34/34, legacy HUD 73/73, Linux Python 413 passed and 11 skipped. The frontend drift check passed; Windows installation and Rust checks also passed. A subsequent packaging fix explicitly includes all three modern HUD files in the versioned ZIP and tests their byte-for-byte identity. No physical device or live model claim is made. Browser retention applies to canvas storage, not exported JSON files or separately opened snapshots. Real multi-camera analysis, object recognition, gesture tracking, hardware validation and the broader Command Center authorization audit remain open.
