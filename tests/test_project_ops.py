import shutil
import pytest
import core, tagging, project_ops
from afs_helpers import make_project, add_crop


class Bin:
    """Fake Recycle Bin that moves into a folder so tests can assert recoverability."""
    def __init__(self, folder, fail=()):
        self.folder, self.fail, self.calls = folder, set(fail), []
        folder.mkdir(exist_ok=True)
    def __call__(self, path):
        path = project_ops.Path(path)
        self.calls.append(path.name)
        if path.name in self.fail:
            raise PermissionError('locked by antivirus')
        shutil.move(str(path), str(self.folder / path.name))


def test_delete_goes_to_bin_database_last_and_videos_untouched(tmp_path):
    root = make_project(tmp_path); add_crop(root, 0)
    video = project_ops.source_videos(root)[0]
    (root / 'notes.txt').write_text('mine')
    bin_ = Bin(tmp_path / 'bin')
    res = project_ops.delete_project(root, trash=bin_)
    assert not res.failed and video.exists()
    assert bin_.calls[-1] == 'project.sqlite3'
    assert (tmp_path / 'bin' / 'captures').is_dir() and (tmp_path / 'bin' / 'project.sqlite3').is_file()   # recoverable
    assert (root / 'notes.txt').read_text() == 'mine'                                                     # unknown file kept
    assert root.exists() and any('not removed' in n for n in res.notes)


def test_empty_root_removed_and_inventory(tmp_path):
    root = make_project(tmp_path); add_crop(root, 1)
    tagging.add_character(root, 'A')
    info = project_ops.inventory(root)
    assert info['crops'] == 1 and info['characters'] == 1 and info['videos']
    assert any(f['name'] == 'captures' and f['files'] == 4 for f in info['folders'])
    project_ops.delete_project(root, trash=Bin(tmp_path / 'bin'))
    assert not root.exists()


def test_failure_is_reported_and_database_kept(tmp_path):
    root = make_project(tmp_path)
    res = project_ops.delete_project(root, trash=Bin(tmp_path / 'bin', fail={'captures'}))
    assert res.failed and res.failed[0].item == 'captures' and res.status.startswith('selesai dengan')
    assert (root / 'project.sqlite3').exists()                                    # can be retried
    res2 = project_ops.delete_project(root, trash=Bin(tmp_path / 'bin2'))
    assert not res2.failed and not root.exists()


def test_video_inside_project_folder_is_protected(tmp_path):
    root = make_project(tmp_path)
    inside = root / 'temp' / 'src.mkv'; inside.write_bytes(b'v')
    with core.connect(root) as c:
        c.execute('UPDATE videos SET path=? WHERE id=?', (str(inside), 'vid1'))
    info = project_ops.inventory(root)
    assert any(p['name'] == 'temp' for p in info['protected'])
    res = project_ops.delete_project(root, trash=Bin(tmp_path / 'bin'))
    assert inside.exists() and any('source video' in w for w in res.warnings)


def test_refuses_dangerous_roots_and_missing_trash(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        project_ops.validate_root(tmp_path)                                       # no project.sqlite3
    root = make_project(tmp_path)
    monkeypatch.setattr(project_ops, 'send_to_trash', lambda p: (_ for _ in ()).throw(project_ops.TrashUnavailable('x')))
    with pytest.raises(project_ops.TrashUnavailable):
        project_ops.delete_project(root, trash=project_ops.send_to_trash)
    assert (root / 'captures').exists()                                           # never permanent


def test_symlink_root_refused(tmp_path):
    root = make_project(tmp_path)
    link = tmp_path / 'link'
    try:
        link.symlink_to(root, target_is_directory=True)
    except OSError:
        pytest.skip('symlinks unavailable')
    with pytest.raises(ValueError, match='link'):
        project_ops.validate_root(link)
