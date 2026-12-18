"""Export / import of character tags as JSON ``anime-frame-studio/tags/v1`` (Qt-free).

Import validates the entire file first and only then commits in one transaction.
"""
from __future__ import annotations
import json
import os
from datetime import datetime
from pathlib import Path

import core
import tagging
from app_logging import OpResult, logger

FORMAT = 'anime-frame-studio/tags/v1'
MAX_BYTES = 32 * 1024 * 1024
APP_VERSION = '2.4.1'


def export_tags(root, path, video_ids=None):
    root = Path(root)
    chars = tagging.list_characters(root, True)
    tags = tagging.all_frame_tags(root)
    videos = [v for v in core.rows(root, 'SELECT * FROM videos') if not video_ids or v['id'] in set(video_ids)]
    videos.sort(key=lambda v: (core.natural_key(v['season'] or ''), core.natural_key(v['episode'] or ''), v['id']))
    crops = core.rows(root, 'SELECT id,video,n,path FROM crops')
    state = tagging.crop_tag_state(root, [c['id'] for c in crops]) if crops else {}
    custom = {}
    for c in crops:
        if state[c['id']][0]:
            custom.setdefault((c['video'], c['n']), []).append(dict(path=c['path'], tags=list(state[c['id']][1])))
    png = {(r['video'], r['n']): r['png'] for r in core.rows(root, 'SELECT video,n,png FROM frames WHERE png IS NOT NULL')}
    episodes, per, total = [], {}, 0
    for v in videos:
        items = []
        for (vid, n), ids in sorted(tags.items(), key=lambda kv: kv[0][1]):
            if vid != v['id']:
                continue
            item = dict(source_frame=n, display_frame=n + v['frame_offset'], png=png.get((vid, n)), tags=list(ids))
            if (vid, n) in custom:
                item['crops'] = custom[(vid, n)]
            items.append(item)
            total += 1
            for i in ids:
                per[i] = per.get(i, 0) + 1
        for (vid, n), lst in sorted(custom.items(), key=lambda kv: kv[0][1]):  # custom crop tags on untagged frames
            if vid == v['id'] and (vid, n) not in tags:
                items.append(dict(source_frame=n, display_frame=n + v['frame_offset'], png=png.get((vid, n)), tags=[], crops=lst))
        if items:
            episodes.append(dict(video_id=v['id'], season=v['season'], episode=v['episode'],
                                 source_name=Path(v['path']).name, offset=v['frame_offset'], items=items))
    title = core.rows(root, "SELECT value FROM meta WHERE key='title'")[0]['value']
    doc = dict(format=FORMAT, exported_at=datetime.now().astimezone().isoformat(timespec='seconds'),
               app_version=APP_VERSION, frame_index_base=0,
               index_note='source_frame is authoritative; display_frame = source_frame + offset',
               project=dict(title=title),
               characters=[dict(id=c['id'], name=c['name'], slug=c['slug'], hotkey=c['hotkey'], color=c['color'],
                                order=c['sort_order'], archived=bool(c['archived'])) for c in chars],
               episodes=episodes,
               summary=dict(episodes=len(episodes), items=total, per_character=per))
    tmp = Path(str(path) + '.tmp')
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=False), encoding='utf-8')
    os.replace(tmp, path)
    return doc['summary']


def export_profile(root, path):
    chars = tagging.list_characters(root)
    doc = dict(format=FORMAT + '-profile', characters=[dict(name=c['name'], hotkey=c['hotkey'], color=c['color']) for c in chars])
    Path(path).write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding='utf-8')
    return len(chars)


def import_profile(root, path):
    doc = _load(path, FORMAT + '-profile')
    made = 0
    existing = {c['name'].casefold() for c in tagging.list_characters(root, True)}
    for c in doc.get('characters', []):
        if str(c.get('name', '')).strip().casefold() in existing:
            continue
        try:
            tagging.add_character(root, c['name'], c.get('color'), c.get('hotkey') if c.get('hotkey') in tagging.HOTKEYS else 'auto')
        except ValueError as exc:
            logger().warning('AFS-TIO-003 Profile hotkey for %r not usable (%s); assigned automatically', c.get('name'), exc)
            tagging.add_character(root, c['name'], c.get('color'))
        made += 1
    return made


def _load(path, fmt):
    path = Path(path)
    if path.stat().st_size > MAX_BYTES:
        raise ValueError('File is larger than 32 MiB; refusing to read.')
    try:
        doc = json.loads(path.read_text(encoding='utf-8-sig'))
    except json.JSONDecodeError as exc:
        raise ValueError(f'Invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}') from exc
    if not isinstance(doc, dict) or doc.get('format') != fmt:
        raise ValueError(f'Unknown format {doc.get("format") if isinstance(doc, dict) else type(doc).__name__!r}; expected {fmt}.')
    return doc


def missing_characters(root, path):
    """Characters in the file that the project cannot match by id or name."""
    doc = _load(path, FORMAT)
    ids = {c['id'] for c in tagging.list_characters(root, True)}
    names = {c['name'].casefold() for c in tagging.list_characters(root, True)}
    return [c for c in doc.get('characters', []) if c.get('id') not in ids and str(c.get('name', '')).casefold() not in names]


def import_tags(root, path, mode='add', on_missing='error', dry_run=False):
    """mode: add | replace (only for episodes present in the file). on_missing: error | create | skip."""
    if mode not in ('add', 'replace') or on_missing not in ('error', 'create', 'skip'):
        raise ValueError('Invalid import options.')
    root = Path(root)
    doc = _load(path, FORMAT)
    errors = []
    local = tagging.list_characters(root, True)
    by_id = {c['id']: c for c in local}
    by_name = {c['name'].casefold(): c for c in local}
    cmap, to_create = {}, []
    for c in doc.get('characters', []):
        hit = by_id.get(c.get('id')) or by_name.get(str(c.get('name', '')).casefold())
        if hit:
            cmap[c['id']] = hit['id']
        elif on_missing == 'create':
            to_create.append(c)
        elif on_missing == 'error':
            errors.append(f'character not in project: {c.get("name")!r} ({c.get("id")})')
    videos = core.rows(root, 'SELECT id,season,episode FROM videos')
    frames = {(r['video'], r['n']) for r in core.rows(root, 'SELECT video,n FROM frames')}
    crops = {r['path']: r['id'] for r in core.rows(root, 'SELECT id,path FROM crops')}
    assign, crop_assign, scope, seen = {}, {}, set(), set()
    for ep in doc.get('episodes', []):
        match = next((v for v in videos if v['id'] == ep.get('video_id')), None)
        if match and (match['season'], match['episode']) != (ep.get('season'), ep.get('episode')):
            errors.append(f"episode id {ep.get('video_id')} matches but labels differ ({match['season']} E{match['episode']} vs {ep.get('season')} E{ep.get('episode')})")
            continue
        if not match:
            cand = [v for v in videos if (v['season'], v['episode']) == (ep.get('season'), ep.get('episode'))]
            if len(cand) != 1:
                errors.append(f"episode {ep.get('season')} E{ep.get('episode')} not found or ambiguous")
                continue
            match = cand[0]
        scope.add(match['id'])
        for it in ep.get('items', []):
            n = it.get('source_frame')
            if not isinstance(n, int) or n < 0 or (match['id'], n) not in frames:
                errors.append(f"{match['season']} E{match['episode']} frame {n!r}: not in this project")
                continue
            if (match['id'], n) in seen:
                errors.append(f"{match['season']} E{match['episode']} frame {n}: duplicate entry")
                continue
            seen.add((match['id'], n))
            ids = []
            for t in it.get('tags', []):
                if t in cmap:
                    ids.append(t)
                elif t in {c['id'] for c in to_create}:
                    ids.append(t)
                elif on_missing != 'skip':
                    errors.append(f"frame {n}: unknown character id {t!r}")
            assign[(match['id'], n)] = ids
            for cr in it.get('crops', []):
                cid = crops.get(cr.get('path'))
                if cid:
                    crop_assign[cid] = [t for t in cr.get('tags', []) if t in cmap or t in {c['id'] for c in to_create}]
    if errors:
        res = OpResult()
        for e in errors[:200]:
            res.fail('import', e, 'AFS-TIO-001')
        return res
    res = OpResult(ok=len(assign))
    res.notes.append(f'{len(assign)} frame, {len(crop_assign)} crop khusus, {len(to_create)} karakter baru, mode {mode}')
    if dry_run:
        return res
    core.backup_database(root, 'preimport')
    for ch in to_create:
        try:
            made = tagging.add_character(root, ch['name'], ch.get('color'))
        except ValueError as exc:
            raise ValueError(f"Could not create character {ch.get('name')!r}: {exc}") from exc
        cmap[ch['id']] = made['id']
    with core.connect(root) as c:
        if mode == 'replace' and scope:
            marks = ','.join('?' * len(scope))
            c.execute(f'DELETE FROM frame_tags WHERE video IN ({marks})', tuple(scope))
        merged = {}
        for key, ids in assign.items():
            new = {cmap[i] for i in ids if i in cmap}
            if mode == 'add':
                new |= {r[0] for r in c.execute('SELECT character FROM frame_tags WHERE video=? AND n=?', key)}
            merged[key] = new
        tagging.set_frame_tags_con(c, merged)
        for cid, ids in crop_assign.items():
            c.execute('INSERT OR IGNORE INTO crop_tag_custom(crop) VALUES(?)', (cid,))
            c.execute('DELETE FROM crop_tags WHERE crop=?', (cid,))
            c.executemany('INSERT INTO crop_tags(crop,character) VALUES(?,?)', [(cid, cmap[i]) for i in set(ids) if i in cmap])
    logger().info('AFS-TIO-002 Imported tags: %s', res.notes[0])
    return res
