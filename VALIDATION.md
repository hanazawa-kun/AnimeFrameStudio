# Validation for v2.3

In the v2.3 validation run, five pipeline tests and five frame-number tests passed. `python -m unittest -v tests_ram_capture` covered RAM-backed input, deferred publication, frame counts, resume, FFmpeg capture, RAM limits, cancellation, and mpv arguments and scheduling. Real FFmpeg/FFprobe were executed on synthetic 10-bit MKV input. The mpv tests used simulated PNG outputs because mpv was unavailable. PyQt6 was also unavailable, so the full prior GUI suite was not rerun. All Python files compiled successfully.

The source RAM endpoint was tested with concurrent byte ranges after the source file was removed. Proxy files were asserted to be published only after the decoding-complete event. Capture retry failures preserve the successfully committed frames and resume skips valid new-mechanism captures.

## v2.4 validation (run in a Linux sandbox, offscreen Qt, ffmpeg present, no mpv, no Windows)

* New suites: `test_tagging`, `test_migration`, `test_tag_export`, `test_tag_io`, `test_project_ops`, `test_logging_policy`, `test_gui_tagging` (50 tests, all passing).
* Nine tests inherited from v2.3 (`test_pipeline`/`test_v2`: message-language expectations, `Proxy RAM: n/n` log text, tab count 7, RAM-budget fixture) already failed on the unmodified v2.3 code in this sandbox and are unchanged.
* Not verifiable here: real mpv, Windows file locking / Recycle Bin via send2trash on Windows, junctions, MAX_PATH, IME and non-QWERTY layouts, very large projects.

## v2.4.1 validation (Linux sandbox, offscreen Qt, no Windows, no mpv)

* New suites: `test_multiselect` (12: drag paint, path-based drag, Shift range, Ctrl marks, select/deselect page, Selected-tab Delete/Z hotkeys, deselect episode/all, Capture table, Cropper multi-row, no hotkey conflicts) and `test_episode_labels` (29: filename patterns, UNK labels, `{ep}` rendering incl. legacy `E{episode}`, repair of `SRC…`/`TanpaEpisode`, GUI button).
* Full suite: 125 passed, 9 failed. The 9 failures are the same nine as before the change (stale `tabs.count()==7`, message-language expectations, `Proxy RAM: n/n` text, RAM fixture); they were reproduced on the unmodified v2.4 code. The sandbox's physical-RAM check was disabled with a temporary pytest plugin (not shipped) so the pipeline tests could run.
* The `uv` commands used by `Setup_First_Time.bat` (`uv venv --python ">=3.10,<3.14"`, `uv pip install --python …`) were run on Linux. **The `.bat` files themselves have not been executed on Windows.**
