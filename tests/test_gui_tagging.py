"""GUI behaviour of tagging hotkeys, crop tag dialog data flow and project deletion (offscreen Qt)."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication
import core, tagging, project_ops
from studio import Studio
from afs_helpers import make_project, add_crop


@pytest.fixture(scope='session')
def qt():
    return QApplication.instance() or QApplication([])


def wait(qt, win, ms=4000):
    t = 0
    while win.task and t < ms:
        qt.processEvents(); QTest.qWait(20); t += 20
    qt.processEvents()


@pytest.fixture
def win(tmp_path, qt):
    root = make_project(tmp_path)
    tagging.add_character(root, 'Oreki Houtarou'); tagging.add_character(root, 'Chitanda Eru')
    w = Studio(); w.errors = []; w.warn = w.errors.append
    w.attach_project(root); w.show(); wait(qt, w)
    yield w
    if w.task: w.cancel_job(); wait(qt, w)
    if w.writer: w.writer.flush()
    if w.tag_writer: w.tag_writer.flush()
    w.close(); qt.processEvents()


def press(win, key, mod=Qt.KeyboardModifier.NoModifier):
    QTest.keyClick(win, key, mod)


def test_digit_hotkeys_tag_in_selected_tab_and_still_switch_tabs_elsewhere(win, qt):
    win.tabs.setCurrentIndex(3); wait(qt, win)
    win.selected_gallery.setFocus(); win.selected_gallery.ensure_index(0); qt.processEvents()
    first = win.selected_gallery.current()
    key = (first['video'], first['n'])
    oreki, chitanda = [c['id'] for c in win.characters]
    press(win, Qt.Key.Key_1)
    assert win.tag_map[key] == (oreki,)
    press(win, Qt.Key.Key_2)
    assert win.tag_map[key] == (oreki, chitanda)                 # multi-tag
    press(win, Qt.Key.Key_1)
    assert win.tag_map[key] == (chitanda,)                       # toggle off
    press(win, Qt.Key.Key_1, Qt.KeyboardModifier.ShiftModifier)
    assert win.tag_map[key] == (oreki,)                          # exclusive
    press(win, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert win.tag_map[key] == (chitanda,)                       # undo
    press(win, Qt.Key.Key_0)
    assert key not in win.tag_map
    press(win, Qt.Key.Key_5)                                     # unassigned digit: message, no crash
    assert 'hotkey 5' in win.status.text()
    win.tag_writer.flush(); QTest.qWait(30)
    assert tagging.all_frame_tags(win.root) == {}
    press(win, Qt.Key.Key_2); win.tag_writer.flush()
    assert tagging.all_frame_tags(win.root)[key] == (chitanda,)  # persisted
    # Ctrl+digit always switches tabs; plain digit tags here
    press(win, Qt.Key.Key_7, Qt.KeyboardModifier.ControlModifier); assert win.tabs.currentIndex() == 6
    # outside tagging tabs the old plain-digit tab navigation still works
    win.tabs.setFocus(); press(win, Qt.Key.Key_3); assert win.tabs.currentIndex() == 2
    assert not win.errors, win.errors


def test_keypad_digits_and_typing_pause(win, qt):
    win.tabs.setCurrentIndex(2); wait(qt, win)
    win.gallery.setFocus(); win.gallery.ensure_index(1); qt.processEvents()
    f = win.gallery.current(); key = (f['video'], f['n'])
    QTest.keyClick(win, Qt.Key.Key_1, Qt.KeyboardModifier.KeypadModifier)
    assert key in win.tag_map                                    # numpad == number row
    win.jump_frame.setFocus(); qt.processEvents()
    assert 'DIJEDA' in win.hotkey_state_text()
    before = dict(win.tag_map)
    QTest.keyClicks(win.jump_frame, '2')
    assert win.tag_map == before and '2' in win.jump_frame.text()  # typing never tags


def test_copy_previous_and_auto_advance(win, qt):
    win.tabs.setCurrentIndex(2); wait(qt, win)
    win.gallery.setFocus(); win.gallery.ensure_index(0)
    oreki = win.characters[0]['id']
    press(win, Qt.Key.Key_1)
    win.tag_auto_set(True)
    win.gallery.ensure_index(1); press(win, Qt.Key.Key_D)
    assert win.gallery.focus_index == 2                           # auto-advance moved on
    assert win.tag_map[('vid1', 1)] == (oreki,)
    assert win.tag_map[('vid1', 0)] == (oreki,)


def test_hotkey_conflicts_never_raise_and_tab_wins(win):
    hk = win.hotkeys
    n = len(hk.bindings)
    assert hk.add('F8', 'dup', lambda: None) is False and len(hk.bindings) == n and hk.conflicts
    assert hk.add('R', 'again', lambda: None, tab=1) is False       # same tab, same key
    assert hk.add('1', 'tab override', lambda: None, tab=4, override=True) is True


def test_crop_dialog_state_and_label(win, qt):
    root = win.root
    cid, _ = add_crop(root, 0)
    a, b = [c['id'] for c in win.characters]
    tagging.set_frame_tags(root, {('vid1', 0): [a]}); win.tags_reload_all()
    from tagging_ui import CropTagDialog
    d = CropTagDialog(win, {'video': 'vid1', 'n': 0, 'frame_offset': 0})
    assert d.table.rowCount() == 1 and d.table.item(0, 1).checkState() == Qt.CheckState.Checked
    d.table.item(0, 1).setCheckState(Qt.CheckState.Unchecked)
    d.table.item(0, 3).setCheckState(Qt.CheckState.Checked)       # add Chitanda to the custom set
    d.table.item(0, 2).setCheckState(Qt.CheckState.Unchecked)
    d.save()
    assert tagging.crop_tag_state(root, [cid])[cid] == (True, (b,))


def test_delete_project_flow_releases_and_goes_to_bin(win, qt, tmp_path, monkeypatch):
    root = win.root
    moved = []
    def fake_trash(path):
        import shutil
        dest = tmp_path / 'bin'; dest.mkdir(exist_ok=True)
        shutil.move(str(path), str(dest / project_ops.Path(path).name)); moved.append(project_ops.Path(path).name)
    real_delete = project_ops.delete_project
    monkeypatch.setattr(project_ops, 'trash_available', lambda: True)
    monkeypatch.setattr(project_ops, 'delete_project',
                        lambda r, trash=fake_trash, check=lambda: None, progress=lambda t: None: real_delete(r, trash=fake_trash, check=check))
    from PyQt6.QtWidgets import QMessageBox
    monkeypatch.setattr(QMessageBox, 'exec', lambda self: None)
    monkeypatch.setattr(QMessageBox, 'clickedButton', lambda self: next(b for b in self.buttons() if 'Recycle' in b.text()))
    win.delete_project_action()
    for _ in range(5): wait(qt, win)
    assert 'captures' in moved and moved[-1] == 'project.sqlite3'
    assert win.root is None and not root.exists()
    assert not win.errors, win.errors


def test_forget_only_keeps_files(win, qt, monkeypatch):
    root = win.root
    from PyQt6.QtWidgets import QMessageBox
    monkeypatch.setattr(project_ops, 'trash_available', lambda: True)
    monkeypatch.setattr(QMessageBox, 'exec', lambda self: None)
    monkeypatch.setattr(QMessageBox, 'clickedButton', lambda self: next(b for b in self.buttons() if 'daftar' in b.text()))
    win.delete_project_action()
    for _ in range(5): wait(qt, win)
    assert (root / 'project.sqlite3').exists() and win.root == root


def test_tag_json_round_trip_through_gui(win, qt, tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QFileDialog, QMessageBox
    a = win.characters[0]['id']
    tagging.set_frame_tags(win.root, {('vid1', 0): [a]}); win.tags_reload_all()
    out = tmp_path / 'tags.json'
    monkeypatch.setattr(QFileDialog, 'getSaveFileName', staticmethod(lambda *a, **k: (str(out), '')))
    win.tag_json_export(); wait(qt, win)
    assert out.exists()
    tagging.set_frame_tags(win.root, {('vid1', 0): []}); win.tags_reload_all()
    monkeypatch.setattr(QFileDialog, 'getOpenFileName', staticmethod(lambda *a, **k: (str(out), '')))
    monkeypatch.setattr(QMessageBox, 'exec', lambda self: None)
    monkeypatch.setattr(QMessageBox, 'clickedButton', lambda self: next(b for b in self.buttons() if b.text().startswith('Add')))
    win.tag_json_import()
    for _ in range(4): wait(qt, win)
    assert win.tag_map.get(('vid1', 0)) == (a,)
    assert not win.errors, win.errors
