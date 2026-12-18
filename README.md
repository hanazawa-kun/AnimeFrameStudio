# Anime Frame Studio

Anime Frame Studio is a Windows desktop app for finding and saving still images from anime episodes. Browse smaller preview images, select the frames you want, and save them as full-resolution PNGs. You can then crop the images, tag characters, and export the results into folders by character.

## Installation

1. Install [Git for Windows](https://git-scm.com/install/windows) if needed. In PowerShell, clone the repository and enter the new folder:

   ```powershell
   git clone https://github.com/hanazawa-kun/AnimeFrameStudio.git
   cd AnimeFrameStudio
   ```

   This checks out the repository's default branch.
2. Install [FFmpeg](https://ffmpeg.org/download.html), including `ffmpeg.exe` and `ffprobe.exe`. Install [mpv](https://mpv.io/installation/) if you want to use the default capture engine. You can use FFmpeg for capture instead.
3. Double-click `Setup_First_Time.bat`. With an internet connection, the script installs uv if needed, sets up Python and the app's dependencies, and checks whether Windows can find the video tools.
4. Double-click `Start_Windows.bat` to open the app. If a video tool is missing from Windows' `PATH`, open **Settings**, browse to its `.exe` file, and save your settings.

## Your first project

1. **Create a project.** Click **Create project** and choose where to save it. In **Project**, click **Add video folder** and check the season and episode labels. Keep the seasons of one series in the same project.
2. **Generate previews.** In **Project**, check **Use** for the episodes you want to browse. In **Proxy**, click **Generate / resume proxies**. A *proxy* is a smaller preview image used for browsing.
3. **Choose frames.** In **Selection**, pick an episode and click the thumbnails you want. A green border means the frame is selected. The **Selected** tab shows your choices from all episodes.
4. **Save full-resolution PNGs.** In **mpv / Capture**, choose **mpv** or **FFmpeg** and click **Capture all Selected**. Use **Open Capture folder** to find the files.
5. **Crop or tag your images.** In **Cropper**, open a captured PNG, draw a rectangle, and click **Save crop**. To tag a character, first add the character with **Manage…** in the character bar. In **Selection**, **Selected**, or **Cropper**, use the character's shortcut to tag the focused image. Use **Export by character…** to organize copies of tagged images.

## Features

| Feature | What you can do |
| --- | --- |
| Episode organization | Import videos by folder, extract episode labels from filenames, and edit labels in bulk. |
| Preview generation | Generate and resume lightweight WebP previews with configurable memory and worker limits. |
| Batch selection | Drag across thumbnails or use **Shift+click** to change a range. **Ctrl+click** marks frames in blue for batch actions. Deselecting frames leaves existing PNGs and crops on disk. |
| Full-resolution capture | Save 8-bit or 16-bit PNGs with mpv or FFmpeg. Resuming skips valid captures made with the same engine and bit depth. |
| Cropping | Save multiple crops from one frame and reuse a crop rectangle on other images. |
| Character tagging and export | Assign multiple characters to a frame with keyboard shortcuts. Crops inherit the frame's tags by default. Export tagged PNGs and crops into character folders without moving the originals. |
| Selection and tag exchange | Import or export frame selections as JSON or TXT and character tags as JSON. Change displayed frame numbers without changing which frames are captured. |
| Project management | Customize output folders and naming, export a CSV manifest, or send project data to the Windows Recycle Bin while keeping the source videos. |

## Help and reference

- [Keyboard shortcuts](docs/HOTKEYS.md) — press **F1** in the app to see the shortcut list.
- [Opening or moving older projects](docs/IMPORT_PROJECT_TUTORIAL.md) — back up your project folder before opening it in a newer version.
- [Changelog](CHANGELOG.md) — version history, upgrade notes, and release validation.

If mpv captures a nearby frame on a variable-frame-rate video, try **FFmpeg • frame index** in the capture tab. For other errors, see `%LOCALAPPDATA%\AnimeFrameStudio\logs\app.log`.
