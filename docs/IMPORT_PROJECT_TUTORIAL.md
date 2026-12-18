# Open or move an older project

An Anime Frame Studio project lives in its own folder. It contains `project.sqlite3` and output folders such as `proxies/`, `captures/`, `crops/`, `logs/`, and `temp/`. Install the new app separately, then open the existing project folder. The app migrates the database automatically when needed.

| Option | When to use it |
| --- | --- |
| **A. Open the existing project** | The database still opens and you want to retain selections, PNGs, crops, and any character tags. |
| **B. Create a project and import frame selections** | You want a fresh project or only need the selected frames. If the old database is damaged, you need a selection export or a backup you can open to make one. |
| **C. Import a legacy selection** | You have a folder of images with numeric filenames from the old `proxy.py` script. |

## Before you start

1. Close the old app completely. Only one instance can hold the project lock (`studio.lock`).
2. Back up the entire project folder. If the captures are too large to copy, save at least `project.sqlite3`. A database-only backup does not include PNGs or crops. The app creates an automatic database backup only when upgrading schema 1.
3. Keep the source videos in place. The database stores absolute paths and checks each file's size and modification time.

## A. Open the existing project

1. Follow the [installation instructions](../README.md#installation) to clone the app into a new folder. Keep your previous installation until you have verified the project in the new version.
2. Press **F3** (**Open project**) and select the folder that directly contains `project.sqlite3`. The project may already appear under **Recent projects** if both installations use the same Windows settings.
3. On open, the app checks database integrity and stops if the check fails. For schema 1, it creates a `project.sqlite3.bak-v1-<time>` backup, keeps the three newest backups, and upgrades to schema 2 in a single transaction. Existing episodes without a frame shift start at `0`.
4. In **Project**, verify the episode count and labels. Check the frame count in **Selected**, the thumbnails in **Selection**, and the PNGs and crops in **Cropper**. If something goes wrong, check `%LOCALAPPDATA%\AnimeFrameStudio\logs\app.log`.

### After migration

- **Generate / resume proxies** rebuilds older proxy profiles once and preserves your selections.
- Older mpv captures are regenerated once if you request those frames again. The new capture method uses the `mpv-seek-v1` marker.
- If episode folders have old automatic names such as `Hyouka - S01 - ESRC54DFA3FA`, use **Project → Fix auto labels** (`L`), then **Settings → Reorganize existing outputs** (`X`). The app stops rather than overwrite existing files if it finds a conflict.

### Return to an older version

Version 2.3 and earlier cannot open a schema 2 database. Close the app, rename `project.sqlite3` to `project.sqlite3.migrated`, then copy your schema 1 backup to `project.sqlite3`. The restored database will not contain selections or character tags added after the backup. Restore the full project backup if you also need its original output folders and files.

## B. Create a project and import frame selections

1. In the old app, open **Frame Numbers**, select **All episodes**, and use **Export frames**. Choose JSON (recommended) or TXT. The export contains displayed frame numbers, which include each episode's frame shift.
2. In the new app, use **Create project** (**F8**) and **Add video folder** to import the same source videos. The paths may differ, but the video contents must match.
3. Match the old project's season and episode labels. The importer uses those labels because internal episode IDs differ between projects.
4. In **Frame Numbers**, match the old project's frame shifts. The importer subtracts the receiving project's shift from each displayed frame number to recover the source frame index.
5. Generate proxies for the episodes you want to import. Then go to **Frame Numbers → Import frames**, choose the export, and select **Add** or **Replace**. **Replace** only changes selections for episodes listed in the file. The app validates the entire file before applying any changes.
6. Frame selection files do not carry PNGs, crops, or character tags. Capture PNGs again if needed. If the old app supports tag exchange (v2.4 or later), export those tags separately and use **Manage… → Import tags (.json)…** in the new project. A pre-import backup is created automatically when applying the tag import. The English export button in the current version is **Manage… → Export tags (.json)…**; older versions may show translated labels.

## C. Import a legacy selection

Generate proxies for the episode first. In **Selection**, choose the episode and click **Import legacy selection** (`I`). Select the folder of images whose filenames are numbers. Use an offset of `0` for the original `proxy.py` output or `-1` if the filenames start at `1`. Repeat for each episode.

## Move a project to another computer or drive

Copy the entire project folder. Proxy, capture, and crop paths are relative to that folder and move with it.

Source video paths are absolute. Keep the same drive letter and path, and preserve the file size and modification time. You can use `robocopy /COPY:DAT` to preserve modification times. The app has no relink command. If the paths must change, the simplest supported option is to create a new project and import selections using option B.

For an advanced move that preserves the existing project, update the stored paths in a **backup copy** of the project with the app closed. The example updates only paths under the specified old folder. Use the exact prefix and keep the trailing `\\` in the Python string so paths for similarly named folders are left alone.

```python
import sqlite3

old_prefix = "E:\\Anime\\"
new_prefix = "F:\\Anime\\"
with sqlite3.connect("file:D:/Projects/Hyouka/project.sqlite3?mode=rw", uri=True) as db:
    db.execute(
        "UPDATE videos SET path = ? || substr(path, ?) WHERE substr(path, 1, ?) = ?",
        (new_prefix, len(old_prefix) + 1, len(old_prefix), old_prefix),
    )
```

The app still checks the video size and modification time. If they differ, use option B for identical content at the new location.

## Common errors

| Message | What to do |
| --- | --- |
| `Another instance has this project open.` | Close the other instance, including any older version, and try again. |
| `Project schema N is newer…` | Open the project with a newer version of the app. |
| `AFS-DB-001 … failed its integrity check` | Restore a database backup, or create a new project using a previously exported selection. |
| `Source video is not reachable` | Reconnect the drive or restore the video to its original path. |
| `Video changed after import` | Restore the original file or create a new project. Import old selections only if the video contents are identical. |
