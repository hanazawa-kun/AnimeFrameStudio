"""Project lifecycle operations that must be testable without Qt: inventory and delete-to-Recycle-Bin."""
from __future__ import annotations
import os
import time
from pathlib import Path

import core
from app_logging import OpResult, logger

DB_FILES = ['project.sqlite3', 'project.sqlite3-journal', 'project.sqlite3-wal', 'project.sqlite3-shm']
LOCK_FILE = 'studio.lock'
EXTRA_FOLDERS = ['by_character', 'logs', 'temp']


class TrashUnavailable(RuntimeError):
    pass


def trash_available():
    try:
        import send2trash  # noqa: F401
        return True
    except ImportError as exc:
        logger().warning('AFS-DEL-006 send2trash is not installed: %s', exc)
        return False


def send_to_trash(path):
    """Move to the Recycle Bin. Never falls back to permanent deletion."""
    try:
        from send2trash import send2trash
    except ImportError as exc:
        raise TrashUnavailable('The Recycle Bin needs the send2trash package: pip install send2trash') from exc
    send2trash(str(path))


def is_reparse(path):
    p = Path(path)
    if p.is_symlink():
        return True
    try:
        return bool(getattr(p.lstat(), 'st_file_attributes', 0) & 0x400)
    except OSError as exc:
        logger().warning('AFS-DEL-007 Cannot inspect %s: %s', p, exc)
        return False


def validate_root(root):
    root = Path(root)
    if not (root / 'project.sqlite3').is_file():
        raise ValueError('Not a project folder (project.sqlite3 not found): ' + str(root))
    resolved = root.resolve()
    if resolved == Path(resolved.anchor) or resolved == Path.home().resolve() or len(resolved.parts) < 3:
        raise ValueError('Refusing to delete a drive root or home folder: ' + str(resolved))
    if is_reparse(root):
        raise ValueError('Project folder is a link/junction; refusing: ' + str(root))
    return resolved


def _tree_stats(path):
    files = size = 0
    for base, dirs, names in os.walk(path):
        dirs[:] = [d for d in dirs if not is_reparse(Path(base) / d)]
        for n in names:
            files += 1
            try:
                size += (Path(base) / n).stat().st_size
            except OSError as exc:
                logger().debug('AFS-DEL-005 stat failed %s: %s', n, exc)
    return files, size


def known_folder_names(root):
    names = list(core.output_names(root).values())
    return list(dict.fromkeys([*names, 'proxies', 'captures', 'crops', *EXTRA_FOLDERS]))


def build_targets(root):
    """Explicit list of what the app created. Unknown items are never touched."""
    root = Path(root)
    folders = [root / n for n in known_folder_names(root) if (root / n).exists()]
    files = [root / n for n in DB_FILES if (root / n).exists()]
    files += sorted(root.glob('project.sqlite3.bak-*'))
    return folders, files


def source_videos(root):
    return [Path(r['path']) for r in core.rows(root, 'SELECT path FROM videos')]


def _inside(path, folder):
    try:
        Path(path).resolve().relative_to(Path(folder).resolve())
        return True
    except ValueError:
        return False  # intentional: relative_to raises ValueError when path is outside folder
    except OSError as exc:
        logger().warning('AFS-DEL-008 Cannot resolve %s: %s', path, exc)
        return True   # unknown location: treat as protected rather than risk deleting a source video


def inventory(root):
    root = validate_root(root)
    folders, files = build_targets(root)
    videos = source_videos(root)
    info = dict(root=str(root), folders=[], protected=[], videos=[str(v) for v in videos])
    for f in folders:
        count, size = _tree_stats(f)
        guarded = [str(v) for v in videos if _inside(v, f)]
        (info['protected'] if guarded else info['folders']).append(dict(name=f.name, files=count, bytes=size, videos=guarded))
    info['db_bytes'] = sum(p.stat().st_size for p in files)
    known = {f.name.casefold() for f in folders} | {p.name.casefold() for p in files} | {LOCK_FILE}
    info['unknown'] = sorted(p.name for p in root.iterdir() if p.name.casefold() not in known)
    info['characters'] = core.rows(root, 'SELECT COUNT(*) c FROM characters')[0]['c']
    info['tagged_frames'] = core.rows(root, 'SELECT COUNT(DISTINCT video||":"||n) c FROM frame_tags')[0]['c']
    info['crops'] = core.rows(root, 'SELECT COUNT(*) c FROM crops')[0]['c']
    return info


def _trash_with_retry(path, trash, attempts=3):
    last = None
    for k in range(attempts):
        try:
            trash(path)
            return
        except TrashUnavailable:
            raise
        except OSError as exc:
            last = exc
            logger().warning('AFS-DEL-009 Attempt %d/%d to trash %s failed: %s', k + 1, attempts, path, exc)
            time.sleep(0.2 * (k + 1))
    raise last


def delete_project(root, trash=send_to_trash, check=lambda: None, progress=lambda text: None):
    """Send every app-created item to the Recycle Bin: data folders first, database last.

    Interrupted runs can simply be repeated (the database goes last).
    Video sources are never touched; folders that contain one are kept and reported.
    """
    root = validate_root(root)
    result = OpResult()
    folders, files = build_targets(root)
    videos = source_videos(root)
    if not folders and not files:
        raise ValueError('Nothing to delete.')
    ordered = []
    for f in folders:
        guarded = [v for v in videos if _inside(v, f)]
        if guarded:
            result.warn(f'Folder kept because it contains a source video: {f.name} ({guarded[0].name})')
            result.skipped += 1
        else:
            ordered.append(f)
    ordered += [p for p in files if not p.name.startswith('project.sqlite3') or p.name.startswith('project.sqlite3.bak')]
    ordered += [p for p in files if p.name in DB_FILES]
    lock = root / LOCK_FILE
    for target in ordered:
        check()
        progress(f'Recycle Bin: {target.name}')
        try:
            if target.name == 'project.sqlite3' and result.failed:
                result.warn('Database kept because earlier items failed; run delete again after fixing them.')
                result.skipped += 1
                continue
            _trash_with_retry(target, trash)
            result.ok += 1
            logger().info('AFS-DEL-001 Trashed %s', target)
        except TrashUnavailable:
            raise
        except OSError as exc:
            result.fail(target.name, exc, 'AFS-DEL-002')
        except Exception as exc:  # send2trash raises its own error types
            result.fail(target.name, f'{type(exc).__name__}: {exc}', 'AFS-DEL-003')
    if lock.exists():
        try:
            lock.unlink()
        except OSError as exc:
            result.warn(f'Lock file could not be removed: {exc}')
    try:
        if not any(root.iterdir()):
            root.rmdir()
            result.notes.append('Empty project folder removed.')
        else:
            result.notes.append('Folder not removed (items left): ' + ', '.join(sorted(p.name for p in root.iterdir())[:8]))
    except OSError as exc:
        result.warn(f'Project folder could not be removed: {exc}')
    return result
