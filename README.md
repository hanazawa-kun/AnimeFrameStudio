# Anime Frame Studio v2.4.1 — RAM Proxy, Reference Capture & Character Tagging

A Windows desktop workflow for generating anime frame proxies, selecting frames across episodes, capturing source-resolution PNGs, and cropping them. Requires Python 3.10+, FFmpeg, FFprobe, and mpv for the default capture engine.

## Start

Extract the complete ZIP into one directory, run **`Setup_First_Time.bat`** once, then start the app with **`Start_Windows.bat`**.

`Setup_First_Time.bat` installs [uv](https://docs.astral.sh/uv/) if it is missing, creates `.venv` with `uv venv` (Python 3.10–3.13; uv downloads one if none is installed), installs `requirements.txt` with `uv pip`, verifies the imports, and reports whether `ffmpeg`, `ffprobe` and `mpv` are on `PATH`. It is safe to run again; `Setup_First_Time.bat /recreate` rebuilds `.venv` from scratch. `Start_Windows.bat` runs the setup automatically when `.venv` is missing or incomplete. Manual equivalent:

```bat
uv venv .venv --python ">=3.10,<3.14"
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
.venv\Scripts\python.exe studio.py
```

Moving a project from an older version: see **[IMPORT_PROJECT_TUTORIAL.md](IMPORT_PROJECT_TUTORIAL.md)**.

Create a project inside a chosen parent folder, then import episode videos. Multiple seasons of the same title belong in one project. Existing v2.1 projects migrate automatically when opened; the new `frame_offset` field defaults to zero. Keep a backup of `project.sqlite3` before editing an irreplaceable project.

## Workflow

1. **Project:** Import folders, verify season and episode labels, or edit multiple episodes at once. Episode names can be extracted from filenames using literal prefix/suffix stripping or a regular expression. The `Use` checkboxes select videos for proxy creation.
2. **Proxy:** Generate quarter-resolution WebP proxies by default at quality 70. Each episode is fully copied from storage to RAM before probing/decoding. All FFmpeg segment workers seek into the same RAM source. Encoded WebPs stay in RAM until all decoders finish; one writer then publishes files sequentially and commits SQLite records in batches of 512. The process count and total RAM budget (source plus encoded results) are configurable. The sample interval locks after proxy generation; the proxy engine preserves the segment arithmetic of the supplied script.
3. **Selection:** Click to add or remove frames, or drag across thumbnails to give them all the same state; Shift+click applies a range; Ctrl+click marks images for the batch buttons (see v2.4.1 below). The selection is saved asynchronously. The Selected tab groups all selected frames across episodes; Capture always processes the full selection.
4. **Capture:** Choose mpv (default) or FFmpeg and PNG bit depth. Existing valid captures with matching engine and bit depth are skipped. mpv follows the attached reference: timestamp = source frame / FPS, `--hr-seek=yes`, `--start` to six decimal places, `--frames=1`, PNG compression 9 by default, and `rgb24` / `rgb48`. Independent mpv processes run concurrently; the Python thread pool orchestrates those OS processes. FFmpeg retains sequential frame-index capture. Displayed frame shifts never affect capture timestamps.
5. **Cropper:** Crop captured PNGs, optionally snap dimensions, align to edges, remember a rectangle, and save multiple crops per frame. The optional duplicate check rejects only identical rectangles.
6. **Settings:** Configure executable paths, output folders, episode templates, theme, gallery scrolling, and Capture concurrency. Reorganization of existing output folders checks for missing files and name collisions.
7. **Frame Numbers:** Set the scope to one episode, one season, or all episodes; enter a signed number and click **Shift frames**. Export selections as JSON or TXT, or import them in Add or Replace mode.

## Frame-number model

Source indices are zero-based and remain the authoritative keys for proxies, selection, Capture and Cropper. The displayed number is `source index + episode shift`. Shifting episode 01 by `+10` changes displayed frame 0 to 10. Shifting by `-10` afterward restores it to 0. A shift cannot make any existing or future source frame negative; valid displayed numbers range from 0 to 999,999,999. Shifts never rename previously generated files or change their image content. The Project table shows each episode's current shift. Selection and Cropper show displayed numbers; Preview shows both displayed and source numbers. Gallery search accepts displayed numbers. The CSV manifest contains both indices.

### Export and import

**Export frames** writes all selected displayed numbers for the chosen scope. It includes empty episode sections so a subsequent Replace can clear them. JSON has a format marker, a zero-based index declaration, and episode ID/season/label/shift metadata. TXT is plain UTF-8:

```text
# Anime Frame Studio selection v1; displayed frame numbers, zero-based
[S01|01|episode_id]
10
20

[S01|02|another_episode_id]
```

Each number must be on its own line. The episode ID is matched first; when that ID does not exist in the destination project, a unique matching season and episode label is required. An ID match with a different season/episode label is rejected to prevent misapplication. The receiving project's **current** shift maps the imported displayed number back to its source index. Import requires corresponding proxies in the destination project. It rejects duplicate entries, unsupported JSON schema, ambiguous episodes, missing proxy frames, and negative or out-of-range numbers. Validation covers the entire file before any selection is changed. **Add** preserves existing selections; **Replace** clears selections only in the episodes present in the file, including empty sections. A failed import leaves every episode untouched.

These are selection lists, not media exports. An offset changes labels only. To capture a different physical moment in a video, select a different source frame.

## Limits and recovery

A project uses one SQLite database and a single-instance lock. Do not edit the database while the app is running. If source media changes after import, the app rejects it; reimport into a new project. HDR PQ/HLG tone mapping is not provided. The legacy numeric-filename importer uses source indices and is separate from the JSON/TXT exchange. The source's segment-based numbering can differ from full decode order on some VFR videos; verify a sample capture before processing a whole season. Selection lists larger than 32 MiB are rejected. The GUI limits editing to one task at a time and waits for pending selection writes before imports and exports.

## Suggested next improvements

- Provide a side-by-side video and proxy comparison at selected indices to detect VFR drift before batch Capture.
- Add a preview of import counts and episode matches before committing very large selection lists.
- Offer search by timecode with an explicit frame-rate interpretation, and a per-episode capture completion filter.
- Display disk-space estimates before Capture and optional integrity checks for external image edits.

## v2.3 settings and recovery

- Proxy RAM budget defaults to 16384 MiB and includes the entire episode plus encoded images. RAM is allocated as needed. A physical-memory check leaves 512 MiB headroom outside the budget; FFmpeg decoder/process overhead is additional. If the source or all WebPs do not fit, the run fails explicitly without disk fallback. Increase the budget and rerun. A new run can safely regenerate missing proxies.
- RAM staging is a Python bytearray exposed only through a private loopback HTTP endpoint supporting byte-range seeks. No RAM disk driver or temporary episode file is needed. This is ordinary process memory; the OS can still page memory under pressure. Only one Proxy episode is staged at a time. The original source is checked before and after processing.
- For your 20-thread CPU, start with 16 Proxy processes, 16384 MiB RAM, one Capture episode, and 16 Capture parallel processes. Settings retains a previously saved Capture process value; change it manually if it is still 4. The new default for installations without saved settings is the logical CPU count (capped at 64).
- Each Capture frame has a unique temporary directory, a 120-second timeout and one retry. Dimensions and bit depth are checked before atomic publication. Every successful frame is committed separately; failures list their frame numbers and preserve other results. Cancel stops active subprocesses and cleans temporary directories.
- Old mpv batch captures are regenerated once when selected again; new captures store `mpv-seek-v1` as their mechanism marker for reliable resume. Existing crops remain recorded. The updated Proxy profile also rebuilds old-profile proxies once, preserving selections.
- Timestamp seeking reproduces the reference script's behavior. It assumes a stable frame rate; VFR or unusual timestamp offsets can produce a different decoded frame than an integer frame-index scan. FFmpeg capture remains available for that case.

## Validation of this revision

`python -m unittest -v tests_ram_capture` covers real FFmpeg RAM input, deferred publication, frame counts, resume, FFmpeg capture, parallel byte ranges after deleting the original source, RAM limits and cancellation, exact mpv arguments, and simulated mpv concurrency/retry/failure persistence. The existing frame-number tests also pass. The mpv executable and PyQt6 GUI were unavailable in the test environment; actual Windows mpv output, GUI operation, and HDD speed have not been benchmarked here.


## v2.4 — Character tagging, per-character export, safer delete, centralized log

**Upgrade note.** Opening a v2.3 project in v2.4 upgrades its schema `1 → 2` in one transaction and first writes `project.sqlite3.bak-v1-<time>` (newest 3 kept). v2.3 cannot open an upgraded project; to go back, restore the `-v1-` backup. The integrity of the database is checked on every open.

**Tagging (tabs Selection, Selected, Cropper).** A character bar sits above the images. Press `1`–`9` (number row or numpad) to toggle the character with that hotkey on the focused image; several characters can be on one image. `Shift+1–9` = only that character, `0` = clear, `D` = copy tags from the previous image (Selection/Selected), `Ctrl+Z` = undo. There are no confirmation dialogs; the optional *Auto-lanjut* box moves to the next image after each tag. Digits tag only on these three tabs; use `Ctrl+1–8` to switch tabs there (plain digits still switch tabs everywhere else). The bar shows `Hotkey tag: AKTIF` or `DIJEDA` (typing in a field / task running). Characters live inside the project (one project can hold many characters) and can be managed with **Kelola…** (name, colour, hotkey, archive, merge, delete-if-unused) and exported/imported as a profile for other projects.

Tags belong to the source-frame key, not to a proxy or PNG file name. They survive proxy rebuilds, frame-offset changes and re-captures. Because tagging is also possible on the proxy during Selection, remember that on variable-frame-rate sources the PNG captured by mpv can differ slightly from its proxy; re-check tags in the Cropper if that matters.

**Crops inherit tags.** A crop follows its frame's tags until you customize it in **Tag crop…** (Cropper, key `Y`): untick *Ikuti frame*, pick characters, or use *Semua ikuti frame* / *Bekukan tag frame ke semua crop*.

**Export per character.** **Ekspor per karakter…** copies tagged PNGs (and crops, optional) into `<project>/by_character` (or any folder outside the tracked output folders):

```
Oreki Houtarou/                  frames tagged only with that character
_multi/Chitanda Eru + Oreki Houtarou/   frames with several characters (one location, no duplicates)
_export_manifest.json
```

Untagged images are not exported and stay where the original behaviour puts them (episode/project folders). Originals are copied (or hard-linked), never moved or renamed, so Cropper, Capture and *Reorganize* keep working. Options: copy each multi-character image into every character folder; hardlink; skip crops; clean stale copies the app created when tags change. Re-running is idempotent; a pre-existing file the app did not create is never overwritten. A *Pratinjau* button lists the result without writing.

**Tag JSON.** `anime-frame-studio/tags/v1` export/import (Kelola… → Ekspor/Impor tag). Import validates the whole file first, supports Add and Replace, offers to create missing characters, and makes a `-preimport-` backup before writing.

**Delete project.** Header button *Delete project…* (`Ctrl+Shift+Delete`) shows folder sizes, counts and the source-video paths, then moves the app-created folders and the database to the **Recycle Bin** (database last; nothing is permanently deleted; needs `send2trash`). Source videos and unknown files in the project folder are never touched; *Lepas dari daftar saja* only forgets the project.

**Logging and errors.** `app.log` (rotating) lives in `%LOCALAPPDATA%\AnimeFrameStudio\logs`; uncaught exceptions open a dialog with *Copy details* / *Open logs folder*, and quiet background tasks now write to the same log. Batch operations report *selesai dengan N error* with the failing items; failed video imports are listed by file name.

## v2.4.1 — Multi-select / deselect, readable episode names, uv setup

**Multi-select (tabs Selection and Selected; also Capture and Cropper).** A *mark* is a blue highlight used for batch actions; it never changes the selection by itself.

| Action | Result |
|---|---|
| Click | Toggle one frame (unchanged). |
| Drag over thumbnails | Every thumbnail on the path gets the same state as the first one (select or deselect). One undo step per drag. |
| Shift+click | Range from the last clicked image to this one, using the state the last click produced. After a Ctrl+click it marks the range instead. |
| Ctrl+click, Shift+arrows, Ctrl+A | Mark / unmark, extend marks, mark everything in the list. `Ctrl+D` clears marks. |
| Select marked `M` / Deselect marked `Delete` | Apply to all marked images (or the focused one when nothing is marked). |
| Select page `A` / Deselect page `U` | Everything in the current Selection list (the page, or the whole episode with *Show entire episode*). |
| Deselect episode (`E` on Selected) | All selected frames of the episode (Selection tab: the episode in the dropdown; Selected tab: episodes of the marked or focused images). Asks first above 20 frames. |
| Deselect all (Selected) | Every selected frame, after a confirmation. |
| Undo selection `Z` | Reverts the last bulk step (100 steps; cleared on project switch or Refresh Selected). `Ctrl+Z` still undoes tags. |
| Capture tab → Deselect episodes `D` | Ctrl/Shift-click rows of the queue table, then deselect every frame of those episodes. |
| Cropper → Deselect frames `Delete` | Ctrl/Shift-click PNGs in the list; the frames leave Selected and the list reloads. PNGs and crops stay on disk (*Include deselected PNGs* shows them). |

Deselecting never deletes PNGs or crops. Tag hotkeys still act on the focused image only.

**Episode names.** The odd folder `Hyouka - S01 - ESRC54DFA3FA` came from two things: a fallback label `SRC<random id>` (and `TanpaEpisode` during Proxy) for videos whose filename was not recognised, and the template `E{episode}` that put an `E` in front of it. Now: more filename patterns are recognised (`E05`, `Ep.05`, `Episode 5`, `第5話`, `NCOP`/`NCED`/`OVA`/`SP`); the fallback is `UNK01`, `UNK02`… (numbered per season in filename order, never a duplicate of an existing label) and is assigned before Proxy as well as Capture; the default folder template is `{project} - {season} - {ep}`, where `{ep}` is `E05` for labels that start with a digit and the label itself otherwise (`UNK01`, `NCOP`). Saved `E{episode}` templates behave the same way, so numeric folders keep their names. For projects made earlier, Project → **Fix auto labels** `[L]` replaces old `SRC…` / `TanpaEpisode` labels (labels you edited yourself are never touched); then Settings → **Reorganize existing outputs** renames the folders. Opening a project that still has such labels shows a hint.

**Setup.** `Setup_First_Time.bat` (uv + venv) as described under Start. `Start_Windows.bat` now uses it.

Not part of v2.4 (from the plan): per-crop bounding-box tagging, progress ETA, disk-space preflight for Capture, natural episode sort in the Cropper, split `proxy_status`/`capture_status`, centralized UI strings.
