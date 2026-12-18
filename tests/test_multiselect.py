"""Multi-select / deselect: drag paint, Shift range, Ctrl marks, batch buttons, undo, hotkeys (offscreen Qt)."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import pytest
from PyQt6.QtCore import Qt, QEvent, QPointF
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication
import core
from studio import Studio
from afs_helpers import make_project, fake_png

LEFT, NONE = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
NOMOD, CTRL, SHIFT = Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ControlModifier, Qt.KeyboardModifier.ShiftModifier


@pytest.fixture(scope='session')
def qt():
    return QApplication.instance() or QApplication([])


def wait(qt, win, ms=4000):
    t = 0
    while win.task and t < ms:
        qt.processEvents(); QTest.qWait(20); t += 20
    qt.processEvents()


def two_video_project(tmp_path, selected=()):
    """vid1 (E01, 6 frames, 4 with PNG) from make_project, plus vid2 (E02, 6 frames). Nothing selected unless listed."""
    root = make_project(tmp_path)
    with core.connect(root) as c:
        c.execute('UPDATE frames SET selected=0')
        c.execute("INSERT INTO videos(id,path,season,episode,size,mtime) VALUES('vid2',?,'S01','02',10,1)", (str(tmp_path / 'videos' / '02.mkv'),))
        for n in range(6):
            png = f'captures/Hyouka - S01 - E02/Hyouka_S01_E02_vid2_f{n:08}.png' if n < 3 else None
            if png:
                fake_png(root / png, extra=bytes([n, 2]))
            c.execute('INSERT INTO frames(video,n,proxy,png,depth,selected) VALUES(?,?,?,?,?,0)', ('vid2', n, f'proxies/vid2/p{n}.webp', png, 8 if png else None))
        for vid, n in selected:
            c.execute('UPDATE frames SET selected=1 WHERE video=? AND n=?', (vid, n))
    return root


def open_win(tmp_path, qt, selected=()):
    root = two_video_project(tmp_path, selected)
    w = Studio(); w.errors = []; w.warn = w.errors.append; w.confirm = lambda text: True
    w.attach_project(root); w.show(); wait(qt, w)
    return w


@pytest.fixture
def win(tmp_path, qt):
    w = open_win(tmp_path, qt)
    yield w
    if w.task: w.cancel_job(); wait(qt, w)
    if w.writer: w.writer.flush()
    if w.tag_writer: w.tag_writer.flush()
    w.close(); qt.processEvents()


def db_selected(win):
    win.writer.flush()
    return {(r['video'], r['n']) for r in core.rows(win.root, 'SELECT video,n FROM frames WHERE selected=1')}


def show_selection_tab(qt, win, vid='vid1'):
    win.tabs.setCurrentIndex(2)
    win.gallery_video.setCurrentIndex(win.gallery_video.findData(vid))
    win.load_gallery(0); wait(qt, win)
    assert len(win.gallery.entries) == 6
    win.gallery.resize(1000, 500); win.gallery.relayout(); qt.processEvents()


def mouse(gallery, kind, index, button=NONE, buttons=NONE, mods=NOMOD):
    pos = gallery.cell(index).center()
    p = QPointF(pos)
    QApplication.sendEvent(gallery.viewport(), QMouseEvent(kind, p, QPointF(gallery.viewport().mapToGlobal(pos)), button, buttons, mods))


def click(gallery, index, mods=NOMOD):
    mouse(gallery, QEvent.Type.MouseButtonPress, index, LEFT, LEFT, mods)
    mouse(gallery, QEvent.Type.MouseButtonRelease, index, LEFT, NONE, mods)


def keys(win, *items):
    for key, mod in items:
        QTest.keyClick(win, key, mod)


def test_no_hotkey_conflicts(win):
    assert win.hotkeys.conflicts == []


def test_drag_paints_same_state_and_is_one_undo_step(win, qt):
    show_selection_tab(qt, win)
    g = win.gallery
    assert g.columns == 4                                                    # cells 0-3 on row 0, 4-5 on row 1
    mouse(g, QEvent.Type.MouseButtonPress, 1, LEFT, LEFT)
    mouse(g, QEvent.Type.MouseMove, 3, NONE, LEFT)                           # one jump: cell 2 is filled along the path
    mouse(g, QEvent.Type.MouseButtonRelease, 3, LEFT, NONE)
    assert db_selected(win) == {('vid1', n) for n in (1, 2, 3)}
    win.undo_selection()
    assert db_selected(win) == set()                                       # the whole stroke is one undo step


def test_drag_follows_the_path_not_reading_order(win, qt):
    show_selection_tab(qt, win)
    g = win.gallery
    mouse(g, QEvent.Type.MouseButtonPress, 0, LEFT, LEFT)
    mouse(g, QEvent.Type.MouseMove, 4, NONE, LEFT)                           # straight down one column
    mouse(g, QEvent.Type.MouseButtonRelease, 4, LEFT, NONE)
    assert db_selected(win) == {('vid1', 0), ('vid1', 4)}


def test_shift_click_range_follows_anchor_state(win, qt):
    show_selection_tab(qt, win)
    g = win.gallery
    click(g, 1)                                                              # select 1 (anchor = selecting)
    click(g, 4, SHIFT)
    assert db_selected(win) == {('vid1', n) for n in (1, 2, 3, 4)}
    click(g, 2)                                                              # deselect 2 (anchor = deselecting)
    click(g, 4, SHIFT)
    assert db_selected(win) == {('vid1', 1)}


def test_ctrl_click_marks_only_then_select_marked(win, qt):
    show_selection_tab(qt, win)
    g = win.gallery
    click(g, 0, CTRL); click(g, 2, CTRL); click(g, 5, CTRL)
    assert len(g.marked) == 3 and db_selected(win) == set()
    assert win.sel_mark_info.text() == 'Marked: 3'
    click(g, 2, CTRL)                                                        # ctrl+click again unmarks
    assert len(g.marked) == 2
    win.select_marked()
    assert db_selected(win) == {('vid1', 0), ('vid1', 5)} and not g.marked
    win.undo_selection()
    assert db_selected(win) == set()


def test_shift_after_ctrl_click_marks_a_range_and_shift_arrows_too(win, qt):
    show_selection_tab(qt, win)
    g = win.gallery
    click(g, 1, CTRL); click(g, 3, SHIFT)
    assert {k[1] for k in g.marked} == {1, 2, 3} and db_selected(win) == set()
    g.clear_marks()
    g.setFocus(); g.ensure_index(0); g.anchor = 0; g.anchor_value = None
    QTest.keyClick(g, Qt.Key.Key_Right, SHIFT); QTest.keyClick(g, Qt.Key.Key_Right, SHIFT)
    assert {k[1] for k in g.marked} == {0, 1, 2}


def test_select_page_deselect_page_and_ctrl_a_hotkey(win, qt):
    show_selection_tab(qt, win)
    win.select_page()
    assert db_selected(win) == {('vid1', n) for n in range(6)}
    win.deselect_page()
    assert db_selected(win) == set()
    win.gallery.setFocus()
    keys(win, (Qt.Key.Key_A, CTRL))
    assert len(win.gallery.marked) == 6
    keys(win, (Qt.Key.Key_D, CTRL))
    assert not win.gallery.marked
    keys(win, (Qt.Key.Key_A, CTRL), (Qt.Key.Key_M, NOMOD))                  # M = Select marked
    assert db_selected(win) == {('vid1', n) for n in range(6)}


def test_selected_tab_deselect_marked_delete_key_and_undo(tmp_path, qt):
    win = open_win(tmp_path, qt, selected=[('vid1', n) for n in range(6)] + [('vid2', 0), ('vid2', 1)])
    try:
        win.tabs.setCurrentIndex(3); wait(qt, win)
        g = win.selected_gallery
        g.resize(1000, 700); g.relayout(); qt.processEvents()
        assert len(g.entries) == 8
        click(g, 0, CTRL); click(g, 2, CTRL)
        g.setFocus()
        keys(win, (Qt.Key.Key_Delete, NOMOD))
        qt.processEvents(); QTest.qWait(80); qt.processEvents()
        assert ('vid1', 0) not in db_selected(win) and ('vid1', 2) not in db_selected(win) and len(db_selected(win)) == 6
        assert len(g.entries) == 6 and not g.marked
        assert win.tabs.tabText(3) == '4  Selected (6)'
        keys(win, (Qt.Key.Key_Z, NOMOD))
        QTest.qWait(80); qt.processEvents()
        assert len(db_selected(win)) == 8 and len(g.entries) == 8
    finally:
        win.writer.flush(); win.close()


def test_selected_tab_drag_deselects_and_shift_range(tmp_path, qt):
    win = open_win(tmp_path, qt, selected=[('vid1', n) for n in range(6)])
    try:
        win.tabs.setCurrentIndex(3); wait(qt, win)
        g = win.selected_gallery
        g.resize(1000, 700); g.relayout(); qt.processEvents()
        mouse(g, QEvent.Type.MouseButtonPress, 1, LEFT, LEFT)
        mouse(g, QEvent.Type.MouseMove, 3, NONE, LEFT)
        mouse(g, QEvent.Type.MouseButtonRelease, 3, LEFT, NONE)
        assert db_selected(win) == {('vid1', 0), ('vid1', 4), ('vid1', 5)}
    finally:
        win.writer.flush(); win.close()


def test_deselect_episode_all_and_capture_table(tmp_path, qt):
    win = open_win(tmp_path, qt, selected=[('vid1', n) for n in range(6)] + [('vid2', n) for n in range(4)])
    try:
        win.tabs.setCurrentIndex(3); wait(qt, win)
        g = win.selected_gallery
        g.resize(1000, 900); g.relayout(); qt.processEvents()
        g.focus_index = 0                                                    # focused image belongs to vid1
        win.deselect_episode_action()
        assert db_selected(win) == {('vid2', n) for n in range(4)}
        # Capture tab: highlight the (only) remaining row, then Deselect episodes
        win.tabs.setCurrentIndex(4); qt.processEvents()
        assert win.capture_queue.rowCount() == 1
        win.capture_queue.selectRow(0)
        win.deselect_queue_episodes()
        assert db_selected(win) == set()
        win.undo_selection()
        assert len(db_selected(win)) == 4
        win.deselect_all()
        assert db_selected(win) == set()
        confirmations = []
        win.confirm = lambda text: confirmations.append(text) or False
        win.undo_selection()
        win.deselect_all()                                                   # declined: nothing changes
        assert confirmations and len(db_selected(win)) == 4
    finally:
        win.writer.flush(); win.close()


def test_cropper_multi_row_deselect(tmp_path, qt):
    win = open_win(tmp_path, qt, selected=[('vid1', n) for n in range(4)])   # vid1 frames 0-3 have PNGs
    try:
        win.tabs.setCurrentIndex(5); wait(qt, win)
        win.load_captures(0); wait(qt, win)
        assert win.capture_list.count() == 4
        win.capture_list.clearSelection()                                    # the current row is highlighted by default
        win.capture_list.item(1).setSelected(True); win.capture_list.item(2).setSelected(True)
        win.deselect_crop_frames(); wait(qt, win)
        assert db_selected(win) == {('vid1', 0), ('vid1', 3)}
        assert win.capture_list.count() == 2                                 # list reloaded without the deselected PNGs
        with core.connect(win.root) as c:                                    # PNG files and records stay
            assert c.execute('SELECT COUNT(*) FROM frames WHERE png IS NOT NULL AND video=?', ('vid1',)).fetchone()[0] == 4
    finally:
        win.writer.flush(); win.close()


def test_actions_ignored_while_a_task_runs_and_without_targets(win, qt):
    show_selection_tab(qt, win)
    win.deselect_marked()                                                    # nothing marked or focused: message only
    assert 'ditandai' in win.status.text()
    win.task = object()
    try:
        assert win.set_frames([win.gallery.entries[0]], True) == 0
    finally:
        win.task = None
    assert db_selected(win) == set()
