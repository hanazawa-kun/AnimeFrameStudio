"""Episode labels and folder names: no more 'ESRC54DFA3FA' / 'ETanpaEpisode'."""
import pytest
import core
from afs_helpers import make_project


def add_video(root, vid, name, season='S01', episode=''):
    with core.connect(root) as c:
        c.execute('INSERT INTO videos(id,path,season,episode,size,mtime) VALUES(?,?,?,?,1,1)',
                  (vid, f'/videos/{name}', season, episode))


@pytest.mark.parametrize('name,expected', [
    ('[Group] Hyouka - 05 [BD 1080p].mkv', '05'),
    ('hyouka.s01e03.mkv', '03'),
    ('Hyouka_E05_1080p.mkv', '05'),
    ('Hyouka Ep.07.mkv', '07'),
    ('Hyouka Episode 12.mkv', '12'),
    ('Hyouka 第3話.mkv', '03'),
    ('Hyouka NCOP1.mkv', 'NCOP01'),
    ('Hyouka NCED.mkv', 'NCED'),
    ('Hyouka OVA 2.mkv', 'OVA02'),
    ('Hyouka [Special].mkv', 'SP'),
    ('Hyouka_BD_Vol.1_Ch.2.mkv', ''),
    ('Hyouka [BDRip 1080p x265 E-AC3].mkv', ''),       # audio codec 'E-AC3' is not an episode
    ('Hyouka [1080p x264 AAC].mkv', ''),
])
def test_guess_episode(name, expected):
    assert core.guess_episode(name)[1] == expected


@pytest.mark.parametrize('label,shown', [('05', 'E05'), ('05NC', 'E05NC'), ('5.5', 'E5.5'), ('12v2', 'E12v2'),
                                         ('UNK01', 'UNK01'), ('NCOP', 'NCOP'), ('OVA02', 'OVA02'), ('', 'UNK')])
def test_episode_display(label, shown):
    assert core.episode_display(label) == shown


def test_unrecognised_files_get_readable_unique_labels(tmp_path):
    root = make_project(tmp_path)
    add_video(root, 'a1', 'Hyouka_BD_Vol.1_Ch.2.mkv')
    add_video(root, 'a2', 'Hyouka_BD_Vol.1_Ch.3.mkv')
    add_video(root, 'a3', 'Hyouka - 02.mkv')
    videos = core.rows(root, "SELECT * FROM videos WHERE id IN ('a1','a2','a3') ORDER BY id")
    resolved = core.ensure_episode_labels(root, videos)
    labels = {core.rows(root, 'SELECT episode FROM videos WHERE id=?', (i,))[0]['episode'] for i in ('a1', 'a2', 'a3')}
    assert labels == {'UNK01', 'UNK02', '02'}
    assert len(resolved) == 3 and not any('SRC' in new for _, new in resolved)


def test_guessed_label_that_is_already_used_falls_back_instead_of_duplicating(tmp_path):
    root = make_project(tmp_path)                        # vid1 already is S01 / 01
    add_video(root, 'b1', 'Hyouka - 01 [alt].mkv')
    core.ensure_episode_labels(root, core.rows(root, "SELECT * FROM videos WHERE id='b1'"))
    assert core.rows(root, "SELECT episode FROM videos WHERE id='b1'")[0]['episode'] == 'UNK01'


def test_unknown_numbering_is_per_season(tmp_path):
    root = make_project(tmp_path)
    add_video(root, 'c1', 'x.mkv', season='S01'); add_video(root, 'c2', 'y.mkv', season='S02')
    core.ensure_episode_labels(root, core.rows(root, "SELECT * FROM videos WHERE id IN ('c1','c2')"))
    got = {r['id']: r['episode'] for r in core.rows(root, "SELECT id,episode FROM videos WHERE id IN ('c1','c2')")}
    assert got == {'c1': 'UNK01', 'c2': 'UNK01'}


def test_folder_names_numeric_unchanged_and_names_lose_the_stray_E(tmp_path):
    root = make_project(tmp_path)
    add_video(root, 'd1', 'x.mkv', episode='UNK01')
    add_video(root, 'd2', 'y.mkv', episode='')           # old projects: proxy stage used 'TanpaEpisode'
    folders = core.episode_folders(root, 'captures')
    assert folders['vid1'] == 'Hyouka - S01 - E01'        # existing numeric folders keep their names
    assert folders['d1'] == 'Hyouka - S01 - UNK01'
    assert folders['d2'] == 'Hyouka - S01 - UNK'


def test_legacy_saved_template_is_rendered_the_same_way(tmp_path):
    root = make_project(tmp_path)
    add_video(root, 'e1', 'x.mkv', episode='NCOP')
    core.save_episode_templates(root, {k: '{project} - {season} - E{episode}' for k in core.OUTPUT_DEFAULTS})
    folders = core.episode_folders(root, 'proxies')
    assert folders['vid1'] == 'Hyouka - S01 - E01' and folders['e1'] == 'Hyouka - S01 - NCOP'


def test_custom_templates_still_validate_and_ep_is_available():
    core.validate_episode_template('{project}_{ep}')
    core.validate_episode_template('{project} {season} E{episode}')
    with pytest.raises(ValueError):
        core.validate_episode_template('{project} {nonsense}')
    assert core.template_sample('{project} - {ep}', episode='07') == 'Anime - E07'


def test_repair_replaces_only_old_automatic_labels(tmp_path):
    root = make_project(tmp_path)
    add_video(root, 'f1', 'Hyouka - 05 [BD].mkv', episode='SRC54DFA3FA')       # the reported 'ESRC54DFA3FA'
    add_video(root, 'f2', 'Weird_Name.mkv', episode='SRCAB12CD34')
    add_video(root, 'f3', 'Other.mkv', episode='TanpaEpisode')
    add_video(root, 'f4', 'Keep.mkv', episode='Final Episode')                  # edited by the user: untouched
    changes = core.repair_auto_labels(root)
    got = {r['id']: r['episode'] for r in core.rows(root, 'SELECT id,episode FROM videos')}
    # unknown files are numbered in filename order: Other.mkv before Weird_Name.mkv
    assert got['f1'] == '05' and got['f3'] == 'UNK01' and got['f2'] == 'UNK02' and got['f4'] == 'Final Episode'
    assert got['vid1'] == '01' and len(changes) == 3
    assert core.repair_auto_labels(root) == []                                   # idempotent
    assert core.episode_folders(root, 'captures')['f1'] == 'Hyouka - S01 - E05'


def test_gui_fix_auto_labels_button(tmp_path):
    import os
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    from PyQt6.QtWidgets import QApplication
    from studio import Studio
    qt = QApplication.instance() or QApplication([])
    root = make_project(tmp_path)
    add_video(root, 'g1', 'Hyouka - 09.mkv', episode='SRC11223344')
    win = Studio(); win.errors = []; win.warn = win.errors.append
    try:
        win.attach_project(root); win.show()
        for _ in range(100):
            qt.processEvents()
            if not win.task: break
        assert any('label episode lama' in win.log.toPlainText() for _ in [0])
        win.fix_auto_labels()
        assert core.rows(root, "SELECT episode FROM videos WHERE id='g1'")[0]['episode'] == '09'
        assert 'Reorganize' in win.status.text() and not win.errors
    finally:
        win.close()
