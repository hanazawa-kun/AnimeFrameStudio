import sqlite3
import pytest
import core, tagging
from afs_helpers import make_project, add_crop


def test_characters_hotkeys_and_validation(tmp_path):
    root = make_project(tmp_path)
    a = tagging.add_character(root, 'Oreki Houtarou')
    b = tagging.add_character(root, 'Chitanda Eru')
    assert (a['hotkey'], b['hotkey']) == ('1', '2') and a['slug'] == 'Oreki Houtarou'
    with pytest.raises(ValueError, match='already exists'):
        tagging.add_character(root, 'oreki houtarou')
    with pytest.raises(ValueError, match='already used'):
        tagging.update_character(root, b['id'], hotkey='1')
    with pytest.raises(ValueError, match='digit 1-9'):
        tagging.update_character(root, b['id'], hotkey='Q')
    tagging.update_character(root, b['id'], hotkey='9')
    tagging.set_archived(root, a['id'], True)       # frees hotkey 1
    c = tagging.add_character(root, 'Fukube Satoshi')
    assert c['hotkey'] == '1'
    # unsafe / reserved names get safe, unique slugs
    x = tagging.add_character(root, 'A/B'); y = tagging.add_character(root, 'A_B')
    assert x['slug'] == 'A_B' and y['slug'] == 'A_B-2'
    assert tagging.add_character(root, 'CON')['slug'] == 'CON_'


def test_multi_tag_idempotent_and_restrict(tmp_path):
    root = make_project(tmp_path)
    a = tagging.add_character(root, 'A'); b = tagging.add_character(root, 'B')
    key = ('vid1', 0)
    tagging.set_frame_tags(root, {key: [a['id'], b['id']]})
    tagging.set_frame_tags(root, {key: [a['id'], b['id']]})
    assert tagging.all_frame_tags(root)[key] == (a['id'], b['id'])
    tagging.set_frame_tags(root, {key: [b['id']]})
    assert tagging.all_frame_tags(root)[key] == (b['id'],)
    with pytest.raises(ValueError, match='Merge it'):
        tagging.delete_character(root, b['id'])
    tagging.merge_characters(root, b['id'], a['id'])
    assert tagging.all_frame_tags(root)[key] == (a['id'],)
    with pytest.raises(sqlite3.IntegrityError):
        tagging.set_frame_tags(root, {('vid1', 999): [a['id']]})   # unknown frame
    tagging.set_frame_tags(root, {key: []})
    tagging.delete_character(root, a['id'])


def test_tags_survive_proxy_rebuild_style_upsert(tmp_path):
    """proxy_stream updates frames with ON CONFLICT DO UPDATE; tags must remain."""
    root = make_project(tmp_path)
    a = tagging.add_character(root, 'A')
    tagging.set_frame_tags(root, {('vid1', 1): [a['id']]})
    with core.connect(root) as c:
        c.execute('INSERT INTO frames(video,n,proxy) VALUES(?,?,?) ON CONFLICT(video,n) DO UPDATE SET proxy=excluded.proxy', ('vid1', 1, 'new.webp'))
    assert tagging.all_frame_tags(root)[('vid1', 1)] == (a['id'],)


def test_guard_no_replace_or_delete_on_frames():
    """CASCADE on frame_tags is only safe while frames rows are never replaced/deleted."""
    from pathlib import Path
    import re
    for p in Path(core.__file__).parent.glob('*.py'):
        text = p.read_text(encoding='utf-8')
        assert not re.search(r'INSERT\s+OR\s+REPLACE\s+INTO\s+frames', text, re.I), p
        assert not re.search(r'DELETE\s+FROM\s+frames\b', text, re.I), p


def test_crop_inherit_override_reset_freeze(tmp_path):
    root = make_project(tmp_path)
    a = tagging.add_character(root, 'A'); b = tagging.add_character(root, 'B')
    cid, _ = add_crop(root, 0)
    tagging.set_frame_tags(root, {('vid1', 0): [a['id']]})
    assert tagging.crop_tag_state(root, [cid])[cid] == (False, (a['id'],))          # inherits
    tagging.set_crop_tags(root, cid, [b['id']])
    tagging.set_frame_tags(root, {('vid1', 0): [a['id'], b['id']]})
    assert tagging.crop_tag_state(root, [cid])[cid] == (True, (b['id'],))           # custom wins
    tagging.set_crop_tags(root, cid, [])
    assert tagging.crop_tag_state(root, [cid])[cid] == (True, ())                   # explicitly none
    tagging.reset_crop_tags(root, [cid])
    assert tagging.crop_tag_state(root, [cid])[cid] == (False, (a['id'], b['id']))
    assert tagging.freeze_crop_tags(root, 'vid1', 0) == 1
    tagging.set_frame_tags(root, {('vid1', 0): []})
    assert tagging.crop_tag_state(root, [cid])[cid] == (True, (a['id'], b['id']))


def test_offset_change_does_not_move_tags(tmp_path):
    root = make_project(tmp_path)
    a = tagging.add_character(root, 'A')
    tagging.set_frame_tags(root, {('vid1', 2): [a['id']]})
    with core.connect(root) as c:
        c.execute("UPDATE videos SET frame_offset=1000")
    assert ('vid1', 2) in tagging.all_frame_tags(root)
