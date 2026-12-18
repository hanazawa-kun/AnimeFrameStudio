"""Character tagging model (Qt-free). Tags belong to a frame key (video, n) and
never depend on proxies, PNG names, or frame offsets. Crops inherit the frame's
tags unless the user customizes them."""
from __future__ import annotations
import re
import uuid
from datetime import datetime

import core

HOTKEYS = tuple('123456789')
PALETTE = ['#60a5fa', '#f472b6', '#34d399', '#fbbf24', '#a78bfa', '#fb7185', '#2dd4bf', '#f97316', '#94a3b8']
RESERVED_SLUGS = {'_multi', 'by_character'}
_DEVICE = {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(1, 10)), *(f'LPT{i}' for i in range(1, 10))}


def _now():
    return datetime.now().isoformat(timespec='seconds')


def _clean_name(name):
    name = re.sub(r'\s+', ' ', str(name)).strip()
    if not name or len(name) > 100:
        raise ValueError('Character name must be 1-100 characters.')
    return name


def _slug(c, name, exclude=None):
    base = core.safe_name(name)
    if base.upper().split('.')[0] in _DEVICE or base.casefold() in RESERVED_SLUGS:
        base += '_'
    taken = {r[0].casefold() for r in c.execute('SELECT slug FROM characters WHERE id IS NOT ?', (exclude,))}
    slug, k = base, 1
    while slug.casefold() in taken:
        k += 1
        slug = f'{base}-{k}'
    return slug


def list_characters(root, include_archived=False):
    sql = 'SELECT * FROM characters' + ('' if include_archived else ' WHERE archived=0') + ' ORDER BY sort_order,created,id'
    return core.rows(root, sql)


def _check_hotkey(c, hotkey, exclude=None):
    if hotkey in (None, ''):
        return None
    if hotkey not in HOTKEYS:
        raise ValueError('Hotkey must be a digit 1-9 (or empty).')
    other = c.execute('SELECT name FROM characters WHERE hotkey=? AND archived=0 AND id IS NOT ?', (hotkey, exclude)).fetchone()
    if other:
        raise ValueError(f'Hotkey {hotkey} is already used by {other[0]}.')
    return hotkey


def add_character(root, name, color=None, hotkey='auto'):
    name = _clean_name(name)
    with core.connect(root) as c:
        if c.execute('SELECT 1 FROM characters WHERE lower(name)=lower(?)', (name,)).fetchone():
            raise ValueError(f'Character "{name}" already exists.')
        if hotkey == 'auto':
            used = {r[0] for r in c.execute('SELECT hotkey FROM characters WHERE archived=0 AND hotkey IS NOT NULL')}
            hotkey = next((k for k in HOTKEYS if k not in used), None)
        else:
            hotkey = _check_hotkey(c, hotkey)
        count = c.execute('SELECT COUNT(*), COALESCE(MAX(sort_order),0) FROM characters').fetchone()
        cid = uuid.uuid4().hex[:12]
        c.execute('INSERT INTO characters(id,name,slug,hotkey,color,sort_order,archived,created) VALUES(?,?,?,?,?,?,0,?)',
                  (cid, name, _slug(c, name), hotkey, color or PALETTE[count[0] % len(PALETTE)], count[1] + 1, _now()))
    return next(x for x in list_characters(root, True) if x['id'] == cid)


def update_character(root, cid, name=None, color=None, hotkey='keep'):
    with core.connect(root) as c:
        row = c.execute('SELECT * FROM characters WHERE id=?', (cid,)).fetchone()
        if not row:
            raise ValueError('Character not found.')
        if name is not None:
            name = _clean_name(name)
            if c.execute('SELECT 1 FROM characters WHERE lower(name)=lower(?) AND id!=?', (name, cid)).fetchone():
                raise ValueError(f'Character "{name}" already exists.')
            c.execute('UPDATE characters SET name=?,slug=? WHERE id=?', (name, _slug(c, name, cid), cid))
        if color:
            c.execute('UPDATE characters SET color=? WHERE id=?', (color, cid))
        if hotkey != 'keep':
            c.execute('UPDATE characters SET hotkey=? WHERE id=?', (_check_hotkey(c, hotkey or None, cid), cid))


def set_archived(root, cid, archived):
    """Archived characters keep their tags (and are still exported) but free their hotkey."""
    with core.connect(root) as c:
        if archived:
            c.execute('UPDATE characters SET archived=1,hotkey=NULL WHERE id=?', (cid,))
        else:
            used = {r[0] for r in c.execute('SELECT hotkey FROM characters WHERE archived=0 AND hotkey IS NOT NULL')}
            c.execute('UPDATE characters SET archived=0,hotkey=? WHERE id=?', (next((k for k in HOTKEYS if k not in used), None), cid))


def character_counts(root):
    return {r['character']: r['cnt'] for r in core.rows(root, 'SELECT character,COUNT(*) AS cnt FROM frame_tags GROUP BY character')}


def delete_character(root, cid):
    with core.connect(root) as c:
        used = c.execute('SELECT (SELECT COUNT(*) FROM frame_tags WHERE character=?)+(SELECT COUNT(*) FROM crop_tags WHERE character=?)', (cid, cid)).fetchone()[0]
        if used:
            raise ValueError(f'This character still has {used} tag(s). Merge it into another character or archive it.')
        c.execute('DELETE FROM characters WHERE id=?', (cid,))


def merge_characters(root, source, target):
    if source == target:
        raise ValueError('Choose two different characters.')
    with core.connect(root) as c:
        for cid in (source, target):
            if not c.execute('SELECT 1 FROM characters WHERE id=?', (cid,)).fetchone():
                raise ValueError('Character not found.')
        now = _now()
        c.execute('INSERT OR IGNORE INTO frame_tags(video,n,character,created) SELECT video,n,?,? FROM frame_tags WHERE character=?', (target, now, source))
        c.execute('DELETE FROM frame_tags WHERE character=?', (source,))
        c.execute('INSERT OR IGNORE INTO crop_tags(crop,character) SELECT crop,? FROM crop_tags WHERE character=?', (target, source))
        c.execute('DELETE FROM crop_tags WHERE character=?', (source,))
        c.execute('DELETE FROM characters WHERE id=?', (source,))


def _order(c):
    return {r[0]: (r[1], r[2]) for r in c.execute('SELECT id,sort_order,created FROM characters')}


def all_frame_tags(root):
    """{(video,n): tuple(character ids in display order)} for every tagged frame."""
    with core.connect(root) as c:
        order = _order(c)
        out = {}
        for r in c.execute('SELECT video,n,character FROM frame_tags'):
            out.setdefault((r[0], r[1]), []).append(r[2])
    return {k: tuple(sorted(v, key=lambda x: order.get(x, (0, ''), ))) for k, v in out.items()}


def set_frame_tags_con(c, assignments):
    """Absolute state per frame: {(video,n): iterable(character ids)}. Idempotent."""
    now = _now()
    for (video, n), ids in assignments.items():
        ids = set(ids)
        have = {r[0] for r in c.execute('SELECT character FROM frame_tags WHERE video=? AND n=?', (video, n))}
        for cid in have - ids:
            c.execute('DELETE FROM frame_tags WHERE video=? AND n=? AND character=?', (video, n, cid))
        for cid in ids - have:
            c.execute('INSERT INTO frame_tags(video,n,character,created) VALUES(?,?,?,?)', (video, n, cid, now))


def set_frame_tags(root, assignments):
    with core.connect(root) as c:
        set_frame_tags_con(c, assignments)


# ---- crops: inherit the frame's tags unless customized -------------------------------------------
def crop_tag_state(root, crop_ids):
    """{crop id: (custom?, tuple(ids))}; inherited crops report the frame's tags."""
    out = {}
    with core.connect(root) as c:
        order = _order(c)
        for cid in crop_ids:
            row = c.execute('SELECT video,n FROM crops WHERE id=?', (cid,)).fetchone()
            if not row:
                raise ValueError('Crop not found: ' + str(cid))
            if c.execute('SELECT 1 FROM crop_tag_custom WHERE crop=?', (cid,)).fetchone():
                ids = [r[0] for r in c.execute('SELECT character FROM crop_tags WHERE crop=?', (cid,))]
                custom = True
            else:
                ids = [r[0] for r in c.execute('SELECT character FROM frame_tags WHERE video=? AND n=?', tuple(row))]
                custom = False
            out[cid] = (custom, tuple(sorted(ids, key=lambda x: order.get(x, (0, '')))))
    return out


def set_crop_tags(root, crop_id, ids):
    with core.connect(root) as c:
        if not c.execute('SELECT 1 FROM crops WHERE id=?', (crop_id,)).fetchone():
            raise ValueError('Crop not found.')
        c.execute('INSERT OR IGNORE INTO crop_tag_custom(crop) VALUES(?)', (crop_id,))
        c.execute('DELETE FROM crop_tags WHERE crop=?', (crop_id,))
        c.executemany('INSERT INTO crop_tags(crop,character) VALUES(?,?)', [(crop_id, x) for x in set(ids)])


def reset_crop_tags(root, crop_ids):
    """Back to 'follow the frame'."""
    with core.connect(root) as c:
        for cid in crop_ids:
            c.execute('DELETE FROM crop_tags WHERE crop=?', (cid,))
            c.execute('DELETE FROM crop_tag_custom WHERE crop=?', (cid,))


def freeze_crop_tags(root, video, n):
    """Snapshot the frame's current tags onto all its crops (they stop following the frame)."""
    with core.connect(root) as c:
        ids = [r[0] for r in c.execute('SELECT character FROM frame_tags WHERE video=? AND n=?', (video, n))]
        crops = [r[0] for r in c.execute('SELECT id FROM crops WHERE video=? AND n=?', (video, n))]
        for crop in crops:
            c.execute('INSERT OR IGNORE INTO crop_tag_custom(crop) VALUES(?)', (crop,))
            c.execute('DELETE FROM crop_tags WHERE crop=?', (crop,))
            c.executemany('INSERT INTO crop_tags(crop,character) VALUES(?,?)', [(crop, x) for x in ids])
    return len(crops)


def crops_of_frame(root, video, n):
    return core.rows(root, 'SELECT id,path,box FROM crops WHERE video=? AND n=? ORDER BY created,id', (video, n))
