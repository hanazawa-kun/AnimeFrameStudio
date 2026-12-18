import json
import pytest
import core, tagging, tag_io
from afs_helpers import make_project, add_crop


def setup(tmp_path):
    root = make_project(tmp_path)
    a = tagging.add_character(root, 'Oreki Houtarou'); b = tagging.add_character(root, 'Chitanda Eru')
    tagging.set_frame_tags(root, {('vid1', 0): [a['id']], ('vid1', 1): [a['id'], b['id']]})
    return root, a, b


def test_round_trip_into_fresh_project(tmp_path):
    root, a, b = setup(tmp_path)
    cid, rel = add_crop(root, 0); tagging.set_crop_tags(root, cid, [b['id']])
    out = tmp_path / 'tags.json'
    summary = tag_io.export_tags(root, out)
    assert summary['items'] == 2 and summary['per_character'][a['id']] == 2
    doc = json.loads(out.read_text(encoding='utf-8'))
    assert doc['format'] == tag_io.FORMAT and not out.read_bytes().startswith(b'\xef\xbb\xbf')
    other = make_project(tmp_path / 'second')
    # same ids for video; characters unknown there
    res = tag_io.import_tags(other, out)
    assert res.failed and 'character not in project' in res.failed[0].reason
    assert tagging.all_frame_tags(other) == {}                                  # nothing committed
    missing = tag_io.missing_characters(other, out)
    assert {m['name'] for m in missing} == {'Oreki Houtarou', 'Chitanda Eru'}
    add_crop(other, 0)
    res = tag_io.import_tags(other, out, on_missing='create')
    assert not res.failed
    names = {c['id']: c['name'] for c in tagging.list_characters(other)}
    got = {k: sorted(names[i] for i in v) for k, v in tagging.all_frame_tags(other).items()}
    assert got == {('vid1', 0): ['Oreki Houtarou'], ('vid1', 1): ['Chitanda Eru', 'Oreki Houtarou']}
    st = tagging.crop_tag_state(other, ['crop0'])['crop0']
    assert st[0] and [names[i] for i in st[1]] == ['Chitanda Eru']
    assert list(other.glob('project.sqlite3.bak-preimport-*'))


def test_replace_vs_add_and_dry_run(tmp_path):
    root, a, b = setup(tmp_path)
    out = tmp_path / 'tags.json'; tag_io.export_tags(root, out)
    tagging.set_frame_tags(root, {('vid1', 2): [b['id']]})
    tag_io.import_tags(root, out, mode='add')
    assert ('vid1', 2) in tagging.all_frame_tags(root)
    dry = tag_io.import_tags(root, out, mode='replace', dry_run=True)
    assert ('vid1', 2) in tagging.all_frame_tags(root) and not dry.failed
    tag_io.import_tags(root, out, mode='replace')
    assert ('vid1', 2) not in tagging.all_frame_tags(root)


@pytest.mark.parametrize('mutate,message', [
    (lambda d: d.update(format='other/v9'), 'Unknown format'),
    (lambda d: d['episodes'][0]['items'][0].update(source_frame=999), 'not in this project'),
    (lambda d: d['episodes'][0]['items'].append(dict(d['episodes'][0]['items'][0])), 'duplicate'),
    (lambda d: d['episodes'][0].update(season='S09'), 'labels differ'),
    (lambda d: d['episodes'][0]['items'][0].update(tags=['nope']), 'unknown character'),
])
def test_invalid_files_rejected_atomically(tmp_path, mutate, message):
    root, a, b = setup(tmp_path)
    out = tmp_path / 'tags.json'; tag_io.export_tags(root, out)
    doc = json.loads(out.read_text(encoding='utf-8')); mutate(doc)
    out.write_text(json.dumps(doc), encoding='utf-8')
    before = tagging.all_frame_tags(root)
    try:
        res = tag_io.import_tags(root, out, mode='replace')
    except ValueError as exc:
        assert message in str(exc)
    else:
        assert res.failed and any(message in f.reason for f in res.failed)
    assert tagging.all_frame_tags(root) == before


def test_bad_json_and_size(tmp_path, monkeypatch):
    root, *_ = setup(tmp_path)
    bad = tmp_path / 'bad.json'; bad.write_text('{"format": ', encoding='utf-8')
    with pytest.raises(ValueError, match='line 1'):
        tag_io.import_tags(root, bad)
    monkeypatch.setattr(tag_io, 'MAX_BYTES', 5)
    with pytest.raises(ValueError, match='32 MiB'):
        tag_io.import_tags(root, bad)


def test_profile_round_trip(tmp_path):
    root, a, b = setup(tmp_path)
    p = tmp_path / 'profile.json'; assert tag_io.export_profile(root, p) == 2
    other = make_project(tmp_path / 'x')
    assert tag_io.import_profile(other, p) == 2 and tag_io.import_profile(other, p) == 0
    assert [c['hotkey'] for c in tagging.list_characters(other)] == ['1', '2']
