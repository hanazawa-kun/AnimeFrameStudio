# Changelog

This file records the changes documented for Anime Frame Studio. The repository's Git history starts with a single initial commit containing v2.4.1, so earlier release entries are based on the version notes shipped with it.

## Unreleased

- Rewrote the README as an English quick-start guide covering installation, the basic workflow, and the app's features.
- Moved release and upgrade notes into this changelog.
- Removed Python comments from the application and tests, and made the logging-policy test independent of inline comments.
- Moved the keyboard shortcut and project migration guides to `docs/`, updated Windows installation to use `git clone`, and translated the remaining Indonesian guides, interface text, and diagnostics into English. Older project data remains compatible.
- Moved the RAM capture tests into `tests/` and consolidated historical validation notes here.

### Validation

- On Windows, the full suite reported 136 passes, two failures, and one skip. Both failures also occurred before this change: a SQLite file remained locked during migration test cleanup, and a RAM-budget test expected blocking where the current code raises `MemoryError`. The symlink test was skipped because symlinks were unavailable.
- First-time setup completed in a temporary Windows folder, and the launcher invoked a test `studio.py`. Real mpv capture was not tested.

## v2.4.1

### Frame selection

- Added drag-to-select and drag-to-deselect, Shift+click ranges, and blue marks for batch actions. Ctrl+click toggles marks, Shift+Arrow extends them, Ctrl+A marks all items, and Ctrl+D clears the marks. After a Ctrl+click, Shift+click marks a range instead of changing the selection.
- Added actions to select or deselect marked frames, select or deselect the current gallery page, and deselect an episode or the entire selection. The app asks for confirmation before deselecting more than 20 frames by episode or clearing the entire selection. Deselecting never deletes PNGs or crops.
- Added up to 100 bulk selection undo steps (`Z`). History resets when switching projects or refreshing the Selected tab. Tag undo remains on `Ctrl+Z`.
- Added batch deselection by episode from the capture queue and by frame from the Cropper list. **Include deselected PNGs** shows captures that are no longer selected.

### Episode labels and folders

- Recognized more filename patterns, including `E05`, `Ep.05`, `Episode 5`, `第5話`, `NCOP`, `NCED`, `OVA`, and `SP`.
- Replaced legacy `SRC…` and `TanpaEpisode` fallbacks with unique labels such as `UNK01` and `UNK02`, assigned per season in filename order before proxy generation or capture.
- Changed the default output folder template to `{project} - {season} - {ep}`. Numeric labels keep their `E` prefix, while labels such as `UNK01` and `NCOP` appear as written. Saved templates using `E{episode}` follow the same rule.
- Added **Fix auto labels** in **Project** to repair old automatic labels without changing manually edited ones. A project with legacy labels shows a hint on open. Use **Settings → Reorganize existing outputs** afterward to rename existing folders.

### Windows setup

- Added `Setup_First_Time.bat` to install uv when needed, create a virtual environment with Python 3.10–3.13, install dependencies, and check for FFmpeg, FFprobe, and mpv. Run it with `/recreate` to rebuild the environment from scratch.
- Updated `Start_Windows.bat` to run setup automatically when the environment or its dependencies are missing.

### Release validation

- The Linux run with offscreen Qt reported 125 passes and nine failures. The nine failures also occurred on unmodified v2.4 and involved outdated message and log expectations, the tab count, and a RAM-budget fixture. A temporary pytest plugin disabled the host physical-memory check for that run; the plugin was not shipped.
- Added 12 tests for multi-selection and 29 for episode labels, including legacy label repair. The uv environment and installation commands ran on Linux; the Windows batch files and real mpv were not tested in that run.

## v2.4

- Added frame-level character tagging to **Selection**, **Selected**, and **Cropper**, with multi-character tags, keyboard shortcuts, undo, and optional automatic advance. Tags follow source frame indices across preview rebuilds, frame-number shifts, and recaptures.
- Added project-level character management: names, colors, shortcuts, archiving, merging, deletion of unused characters, and reusable character profiles.
- Added inherited crop tags with per-crop overrides and bulk reset or freeze actions.
- Added per-character export for tagged PNGs and optional crops. By default, images with several tags go into one folder under `_multi/`. Export can also place them in each character's folder, use hard links instead of copies, preview changes, or remove stale copies created by the app. The export manifest tracks outputs so existing user files are protected.
- Added versioned tag JSON import and export, with Add and Replace modes, optional creation of missing characters, full-file validation, and a pre-import backup.
- Added **Delete project…**, which previews affected files and sends app-created folders and the database to the Recycle Bin. It preserves source videos and unknown files. A separate option only removes the project from the recent list.
- Centralized application and background-task logging in a rotating `app.log`. Added an error dialog with copy and open-log actions, and itemized failures in batch operations and video imports.
- Added a database integrity check on open and a transactional upgrade from schema 1 to 2. The upgrade first creates a `project.sqlite3.bak-v1-<time>` backup and keeps the three newest backups. Restore a schema 1 backup to reopen the project in v2.3.

### Release validation

- All 50 tests in the new tagging, migration, export, project management, logging, and GUI suites passed on Linux with offscreen Qt and FFmpeg. Nine inherited pipeline and GUI failures also occurred on unmodified v2.3 in the same environment.
- Real mpv, Windows file locking and Recycle Bin behavior, junctions and `MAX_PATH`, input methods and non-QWERTY layouts, and very large projects were outside that run's coverage.

## v2.3

- Moved proxy generation to RAM: FFmpeg workers share one in-memory copy of the episode through a private local endpoint, and a single writer publishes WebP images and commits records in batches of 512 once decoding finishes. The app checks source files before and after processing and can regenerate missing proxies on a later run.
- Added configurable proxy worker and memory limits. The default RAM budget is 16,384 MiB for the episode and encoded previews, with a separate physical-memory check that leaves 512 MiB of headroom. Decoder overhead is additional. If the source or output will not fit, the run stops instead of falling back to disk.
- Made mpv the default capture engine, with one process per frame, parallel capture, and precise timestamp seeking based on the source frame index and frame rate. FFmpeg's frame-index capture remains available for variable-frame-rate sources or unusual timestamps.
- Added configurable capture concurrency. New installations default to the logical CPU count, capped at 64; existing saved settings are retained.
- Improved capture recovery with per-frame temporary folders, a 120-second timeout, one retry, PNG dimension and bit-depth checks, and independent commits for successful frames. Cancellation stops active processes and cleans temporary files.
- Introduced the `mpv-seek-v1` capture marker. Older mpv captures are regenerated once when requested again, with existing crops retained. The updated proxy profile also rebuilds older proxies once while preserving selections.

### Release validation

- Five pipeline tests and five frame-number tests passed, and all Python files compiled. RAM capture tests used FFmpeg and FFprobe on synthetic 10-bit MKV input and covered concurrent reads after source removal, deferred proxy publication, resume, RAM limits, cancellation, and retry recovery.
- mpv outputs were simulated, and the full GUI suite was not rerun because PyQt6 was unavailable.

## Earlier versions

- Added frame-number shifts for individual episodes, seasons, or the whole project. Shifts change displayed numbers only; source indices continue to identify frames. Older projects without a shift are assigned zero on migration.
- Added JSON and TXT frame-selection exchange, separate from the legacy numeric-filename importer. Imports require matching proxies and use the receiving project's current shifts. The app validates the entire file before applying changes. **Add** keeps existing selections; **Replace** changes only the episodes listed in the file, including empty sections.
- Separate v2.1 and v2.2 release notes are not available in this repository.
