import threading
import pytest
import core, tagging, tag_export
from app_logging import OpResult
from afs_helpers import make_project, add_crop


class J:
    cancel = threading.Event()
    def check(self): pass
    def log(self, m): pass


def setup(tmp_path):
    root = make_project(tmp_path)
    a = tagging.add_character(root, 'Oreki Houtarou'); b = tagging.add_character(root, 'Chitanda Eru')
    tagging.set_frame_tags(root, {('vid1', 0): [a['id']], ('vid1', 1): [b['id'], a['id']], ('vid1', 2): [b['id']]})
    return root, a, b


def files(dest):
    return sorted(p.relative_to(dest).as_posix() for p in dest.rglob('*') if p.is_file() and p.name != tag_export.MANIFEST)


def test_solo_multi_untagged_and_no_duplicates(tmp_path):
    root, a, b = setup(tmp_path)
    dest = tag_export.default_destination(root)
    plan = tag_export.plan_export(root, dest)
    assert plan['stats']['untagged'] == 1                      # frame 3 captured but untagged
    res = tag_export.run_export(J(), root, plan)
    assert res.ok == 3 and not res.failed
    got = files(dest)
    assert len(got) == 3 and len(set(p.split('/')[-1] for p in got)) == 3        # one location per image
    assert any(p.startswith('Oreki Houtarou/') for p in got)
    assert any(p.startswith('Chitanda Eru/') for p in got)
    assert any(p.startswith('_multi/Oreki Houtarou + Chitanda Eru/') or p.startswith('_multi/Chitanda Eru + Oreki Houtarou/') for p in got)
    # originals untouched, untagged stays in the normal location
    assert all((root / f['png']).exists() for f in core.rows(root, 'SELECT png FROM frames WHERE png IS NOT NULL'))
    assert not any('f00000003' in p for p in got)


def test_combo_key_is_canonical():
    a = dict(id='a', slug='A', sort_order=1); b = dict(id='b', slug='B', sort_order=2)
    assert tag_export.combo_folder([b, a]) == tag_export.combo_folder([a, b]) == ('_multi/A + B', 'a+b')
    many = [dict(id=str(i), slug=f'C{i}', sort_order=i) for i in range(5)]
    assert tag_export.combo_folder(many)[0].startswith('_multi/combo-')


def test_copy_each_option(tmp_path):
    root, a, b = setup(tmp_path)
    dest = tmp_path / 'out'
    res = tag_export.run_export(J(), root, tag_export.plan_export(root, dest, copy_each=True))
    assert res.ok == 4 and len(files(dest)) == 4


def test_idempotent_and_sync_prune_and_user_files_safe(tmp_path):
    root, a, b = setup(tmp_path)
    dest = tmp_path / 'out'
    tag_export.run_export(J(), root, tag_export.plan_export(root, dest))
    again = tag_export.run_export(J(), root, tag_export.plan_export(root, dest))
    assert again.ok == 0 and again.skipped == 3
    (dest / 'mine.txt').write_text('keep')
    tagging.set_frame_tags(root, {('vid1', 0): [a['id'], b['id']]})            # solo -> multi
    res = tag_export.run_export(J(), root, tag_export.plan_export(root, dest))
    assert res.ok == 1 and any('dibersihkan' in n for n in res.notes)
    got = files(dest)
    assert not any(p.startswith('Oreki Houtarou/') for p in got) and 'mine.txt' in got and len(got) == 4


def test_existing_foreign_file_is_never_overwritten(tmp_path):
    root, a, b = setup(tmp_path)
    dest = tmp_path / 'out'
    plan = tag_export.plan_export(root, dest)
    target = plan['items'][0]['dest']
    target.parent.mkdir(parents=True); target.write_text('user file')
    res = tag_export.run_export(J(), root, plan)
    assert len(res.failed) == 1 and res.failed[0].code == 'AFS-EXP-002'
    assert target.read_text() == 'user file' and res.status.startswith('selesai dengan 1')


def test_crops_inherit_and_override(tmp_path):
    root, a, b = setup(tmp_path)
    c0, _ = add_crop(root, 0); c1, _ = add_crop(root, 1); c3, _ = add_crop(root, 3)
    tagging.set_crop_tags(root, c1, [b['id']])                                   # custom: only Chitanda
    dest = tmp_path / 'out'
    plan = tag_export.plan_export(root, dest)
    by = {i['crop']: i for i in plan['items'] if i['crop']}
    assert by[c0]['folder'] == 'Oreki Houtarou'                                  # inherited
    assert by[c1]['folder'] == 'Chitanda Eru'                                    # overridden
    assert c3 not in by                                                          # untagged frame, no override
    off = tag_export.plan_export(root, dest, include_crops=False)
    assert not any(i['crop'] for i in off['items'])


def test_unsafe_destination_and_bad_source(tmp_path):
    root, a, b = setup(tmp_path)
    with pytest.raises(ValueError, match='inside'):
        tag_export.run_export(J(), root, tag_export.plan_export(root, root / 'captures' / 'x'))
    (root / core.rows(root, 'SELECT png FROM frames WHERE n=0')[0]['png']).write_bytes(b'garbage')
    res = tag_export.run_export(J(), root, tag_export.plan_export(root, tmp_path / 'out'))
    assert len(res.failed) == 1 and res.failed[0].code == 'AFS-EXP-001'
    assert not list((tmp_path / 'out').rglob('*.part'))


def test_hardlink_and_scope(tmp_path):
    root, a, b = setup(tmp_path)
    dest = tmp_path / 'out'
    res = tag_export.run_export(J(), root, tag_export.plan_export(root, dest, video_ids=['vid1']), action='hardlink')
    assert res.ok == 3
    none = tag_export.plan_export(root, dest, video_ids=['other'])
    assert none['items'] == []
